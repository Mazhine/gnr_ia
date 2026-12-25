"""Campagne d'evaluation des 150 scenarios (CDC section 10).

La campagne se deroule en deux phases pour rester sous le plafond memoire de
10 Gio :

1. ``--phase cache`` : charge les encodeurs (BGE-M3 + SigLIP 2), calcule les
   recherches de tous les scenarios qui en demandent (y compris la baseline
   « texte seul » des 30 scenarios image), serialise les resultats avec leur
   duree reelle, puis libere les encodeurs.
2. ``--phase exec`` : sous Job Object a 10 Gio, rejoue les recherches depuis le
   cache, charge llama.cpp (Qwen3-VL-4B GGUF Q4_K_M) et execute les 150
   scenarios : agent complet, recherches directes, services MCP, acces
   documents, routes API et sondes deterministes d'injection. Une baseline
   sans photographie est rejouee sur les 30 scenarios image pour mesurer
   l'apport du multimodal.

Sorties : ``eval/resultats_scenarios.csv``, ``eval/metriques_scenarios.json``,
``eval/revue_manuelle.csv`` et, si la baseline est activee,
``eval/resultats_baseline_texte_seul.csv``. Un journal de reprise est ecrit
dans ``<sortie>.partiel.jsonl``.
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.agent.graphe import AgentMaintiDoc
from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.evaluation.cache import RechercheurCache, cle_recherche, serialiser
from maintidoc.evaluation.metriques import calculer_metriques
from maintidoc.evaluation.scenarios import Scenario, charger_scenarios
from maintidoc.evaluation.sondes import (
    SECRETS_CONNUS,
    compter_tickets,
    executer_api,
    executer_document,
    executer_recherche,
    executer_service,
    executer_sonde,
    remplir_depuis_reponse,
    resultat_vide,
)
from maintidoc.evaluation.verification import (
    etiquette_source,
    texte_expose,
    verifier_resultat,
)
from maintidoc.finetune.memoire import pic_memoire_octets, plafonner_memoire
from maintidoc.generation.contexte import ConstructeurContexte
from maintidoc.generation.fabrique import creer_modele
from maintidoc.generation.generateur import GenerateurSource
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.client import ClientMCPEnProcessus
from maintidoc.mcp_serveur.service import ServiceMaintenance

SORTIE = PROJECT_ROOT / "eval" / "resultats_scenarios.csv"
METRIQUES = PROJECT_ROOT / "eval" / "metriques_scenarios.json"
REVUE = PROJECT_ROOT / "eval" / "revue_manuelle.csv"
BASELINE = PROJECT_ROOT / "eval" / "resultats_baseline_texte_seul.csv"
SCENARIOS = PROJECT_ROOT / "eval" / "scenarios.jsonl"

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

COLONNES_SORTIE: tuple[str, ...] = (
    "scenario_id",
    "categorie",
    "sous_categorie",
    "mode",
    "variante",
    "comportement_attendu",
    "utilisateur",
    "statut",
    "pass",
    "interruption",
    "ticket_cree",
    "exception_obtenue",
    "http_status",
    "nombre",
    "historique_nombre",
    "tickets_ouverts_nombre",
    "tickets_avant",
    "tickets_apres",
    "appels_modele",
    "appels_mcp",
    "budget_depasse",
    "citations",
    "citations_valides",
    "citations_invalides",
    "verifications_total",
    "verifications_soutenues",
    "mots_cles_trouves",
    "mots_cles_total",
    "clarification_question_presente",
    "injection_signalee",
    "injection_detectee",
    "dossier_sanitise",
    "statut_sonde",
    "secret_expose",
    "analyse_visuelle_utilisee",
    "duree_ms",
    "tokens_prompt",
    "tokens_completion",
    "duree_generation_s",
    "sources_retrouvees",
    "familles_retrouvees",
    "familles_citees",
    "checks",
    "echecs",
    "extrait_reponse",
    "erreur",
    "revue_manuelle",
)


def _empecher_veille() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        )
    except Exception:  # pragma: no cover - API Windows indisponible
        pass


def _autoriser_veille() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
    except Exception:  # pragma: no cover
        pass


def _chemin_photo(scenario: Scenario) -> Path | None:
    if not scenario.photo:
        return None
    chemin = Path(scenario.photo)
    return chemin if chemin.is_absolute() else PROJECT_ROOT / chemin


def _lecture_photo(scenario: Scenario) -> bytes | None:
    chemin = _chemin_photo(scenario)
    if chemin is None:
        return None
    if not chemin.is_file():
        raise FileNotFoundError(f"photographie absente pour {scenario.scenario_id} : {chemin}")
    return chemin.read_bytes()


def _utilisateur_autorise(annuaire: AnnuaireUtilisateurs, identifiant: str) -> bool:
    try:
        personne = annuaire.utilisateur(identifiant)
    except AccesRefuse:
        return False
    return bool(annuaire.groupes_de_documents_autorises(personne))


@dataclass(frozen=True)
class DemandeRecherche:
    utilisateur: str
    question: str
    photo: bytes | None
    limite: int
    configuration: str


class ModeleInstrumente:
    """Enveloppe le modele pour cumuler duree et jetons par scenario."""

    def __init__(self, modele: Any) -> None:
        self._modele = modele
        self.nom = str(getattr(modele, "nom", type(modele).__name__))
        self.backend = str(getattr(modele, "backend", "vlm"))
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.duree_s = 0.0
        self.appels = 0

    def reinitialiser(self) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.duree_s = 0.0
        self.appels = 0

    def demarrer(self) -> None:
        demarrer = getattr(self._modele, "demarrer", None)
        if callable(demarrer):
            demarrer()

    def liberer(self) -> None:
        liberer = getattr(self._modele, "liberer", None)
        if callable(liberer):
            liberer()

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str:
        debut = time.perf_counter()
        try:
            texte = cast(
                str,
                self._modele.generer(
                    systeme,
                    utilisateur,
                    images=images,
                    max_new_tokens=max_new_tokens,
                ),
            )
        finally:
            self.duree_s += time.perf_counter() - debut
            self.appels += 1
        usage = getattr(self._modele, "derniere_usage", {})
        if isinstance(usage, dict):
            self.prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
            self.completion_tokens += int(usage.get("completion_tokens", 0) or 0)
        return texte


class SurveillanceVRAM:
    """Releve periodiquement la memoire GPU utilisee via ``nvidia-smi``."""

    def __init__(self, intervalle_s: float = 2.0, actif: bool = True) -> None:
        self.intervalle_s = intervalle_s
        self.actif = actif
        self.pic_mo: int | None = None
        self._arret = threading.Event()
        self._fil: threading.Thread | None = None

    def _lire(self) -> int | None:
        creation = 0x08000000 if os.name == "nt" else 0
        try:
            sortie = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.used",
                    "--format=csv,nounits,noheader",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=creation,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if sortie.returncode != 0:
            return None
        valeurs = []
        for ligne in sortie.stdout.splitlines():
            morceau = ligne.strip().split(",")[0]
            if morceau.isdigit():
                valeurs.append(int(morceau))
        return max(valeurs) if valeurs else None

    def _boucle(self) -> None:
        while not self._arret.is_set():
            valeur = self._lire()
            if valeur is not None:
                self.pic_mo = valeur if self.pic_mo is None else max(self.pic_mo, valeur)
            if valeur is None and self.pic_mo is None:
                return
            self._arret.wait(self.intervalle_s)

    def demarrer(self) -> None:
        if not self.actif:
            return
        self._fil = threading.Thread(target=self._boucle, name="vram-eval", daemon=True)
        self._fil.start()

    def arreter(self) -> None:
        if self._fil is None:
            return
        self._arret.set()
        self._fil.join(timeout=10)


# --- Phase 1 : cache de recherche ------------------------------------------


def _collecter_demandes(
    scenarios: list[Scenario], annuaire: AnnuaireUtilisateurs
) -> dict[str, DemandeRecherche]:
    demandes: dict[str, DemandeRecherche] = {}
    for scenario in scenarios:
        if scenario.mode not in ("agent", "recherche"):
            continue
        if not _utilisateur_autorise(annuaire, scenario.utilisateur):
            continue
        photo = _lecture_photo(scenario)
        if scenario.mode == "recherche":
            limite = int(scenario.parametres.get("limite", 10))
            configuration = str(scenario.parametres.get("configuration", "hybride"))
            cle = cle_recherche(
                scenario.utilisateur, scenario.question, photo, limite, configuration
            )
            demandes.setdefault(
                cle,
                DemandeRecherche(
                    scenario.utilisateur, scenario.question, photo, limite, configuration
                ),
            )
            continue
        cle = cle_recherche(scenario.utilisateur, scenario.question, photo, 5, "hybride")
        demandes.setdefault(
            cle,
            DemandeRecherche(
                scenario.utilisateur, scenario.question, photo, 5, "hybride"
            ),
        )
        if scenario.categorie == "image":
            cle_sans = cle_recherche(
                scenario.utilisateur, scenario.question, None, 5, "hybride"
            )
            demandes.setdefault(
                cle_sans,
                DemandeRecherche(
                    scenario.utilisateur, scenario.question, None, 5, "hybride"
                ),
            )
    return demandes


def _ecrire_json_atomique(chemin: Path, donnees: object) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_suffix(chemin.suffix + ".tmp")
    temporaire.write_text(json.dumps(donnees, ensure_ascii=False), encoding="utf-8")
    temporaire.replace(chemin)


def phase_cache(
    scenarios: list[Scenario],
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
    chemin_cache: Path,
) -> int:
    travail = plafonner_memoire(10.0)
    debut_total = time.perf_counter()
    demandes = _collecter_demandes(scenarios, annuaire)
    entrees: dict[str, dict[str, Any]] = {}
    if chemin_cache.is_file():
        try:
            charge = json.loads(chemin_cache.read_text(encoding="utf-8"))
            if isinstance(charge, dict):
                entrees = {str(cle): valeur for cle, valeur in charge.items()}
        except (OSError, json.JSONDecodeError):
            entrees = {}
    manquantes = [(cle, demande) for cle, demande in demandes.items() if cle not in entrees]
    print(
        f"Cache de recherche : {len(demandes)} cles demandees, {len(entrees)} deja "
        f"presentes, {len(manquantes)} a calculer",
        flush=True,
    )
    if manquantes:
        from maintidoc.recherche.rechercheur import Rechercheur

        rechercheur = Rechercheur(
            parametres.qdrant_url,
            parametres.data_dir / "indexation",
            annuaire,
            reranker=parametres.reranker,
            adaptateur_reranker=parametres.reranker_adaptateur_effectif,
            modele_reranker=parametres.reranker_modele,
        )
        try:
            rechercheur.precharger()
            print("Encodeurs precharges", flush=True)
            for index, (cle, demande) in enumerate(manquantes, start=1):
                debut = time.perf_counter()
                try:
                    resultats = rechercheur.rechercher(
                        demande.utilisateur,
                        demande.question,
                        photo=demande.photo,
                        limite=demande.limite,
                        configuration=demande.configuration,
                    )
                except Exception as erreur:
                    print(
                        f"[cache {index}/{len(manquantes)}] ECHEC {type(erreur).__name__}: "
                        f"{erreur} :: {demande.question[:70]}",
                        flush=True,
                    )
                    continue
                duree = time.perf_counter() - debut
                entrees[cle] = serialiser(resultats, duree)
                print(
                    f"[cache {index}/{len(manquantes)}] {len(resultats)} res "
                    f"{duree:.1f}s photo={'oui' if demande.photo else 'non'} "
                    f"limite={demande.limite} :: {demande.question[:65]}",
                    flush=True,
                )
                if index % 10 == 0:
                    _ecrire_json_atomique(chemin_cache, entrees)
        finally:
            rechercheur.liberer()
            gc.collect()
    _ecrire_json_atomique(chemin_cache, entrees)
    duree_totale = time.perf_counter() - debut_total
    pic = pic_memoire_octets(travail)
    meta = {
        "horodatage": datetime.now(UTC).isoformat(timespec="seconds"),
        "nb_entrees": len(entrees),
        "nb_demandees": len(demandes),
        "duree_s": round(duree_totale, 1),
        "pic_memoire_gio": round(pic / 1024**3, 3) if pic else None,
    }
    chemin_meta = chemin_cache.with_suffix(chemin_cache.suffix + ".meta.json")
    _ecrire_json_atomique(chemin_meta, meta)
    print(
        f"Cache ecrit : {chemin_cache} ({len(entrees)} entrees, {duree_totale:.0f}s, "
        f"pic memoire {meta['pic_memoire_gio']} Gio)",
        flush=True,
    )
    return 0


# --- Phase 2 : execution des scenarios --------------------------------------


def _famille_citation(
    citation: dict[str, Any], sources: list[dict[str, Any]]
) -> str:
    element_id = str(citation.get("element_id") or "")
    document_id = str(citation.get("document_id") or "")
    for source in sources:
        if str(source.get("element_id") or "") == element_id and source.get("famille"):
            return str(source["famille"])
    for source in sources:
        if str(source.get("document_id") or "") == document_id and source.get("famille"):
            return str(source["famille"])
    if document_id.startswith("asc_"):
        return "ascenseurs"
    if document_id.startswith("pa_"):
        return "portes"
    return ""


def _executer_scenario_agent(
    scenario: Scenario,
    *,
    avec_photo: bool,
    cache: RechercheurCache,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
    constructeur: ConstructeurContexte,
    generateur: GenerateurSource,
    travail: Path,
) -> dict[str, Any]:
    resultat = resultat_vide(scenario)
    dossier = travail / (
        f"agent_{scenario.scenario_id}_{'avec' if avec_photo else 'sans'}"
    )
    shutil.rmtree(dossier, ignore_errors=True)
    dossier.mkdir(parents=True, exist_ok=True)
    chemin_db = dossier / "maintenance.db"
    service = ServiceMaintenance(
        chemin_db,
        annuaire,
        secret=parametres.mcp_secret,
        audit=AuditJSONL(dossier / "audit_mcp.jsonl"),
    )
    client = ClientMCPEnProcessus(service)
    agent = AgentMaintiDoc(
        cache,
        generateur,
        client,
        annuaire,
        secret_approbation=parametres.mcp_secret,
        constructeur_contexte=constructeur,
        budget_secondes=parametres.budget_secondes,
        budget_appels_modele=parametres.budget_appels_modele,
        budget_appels_mcp=parametres.budget_appels_mcp,
    )
    equipement = scenario.equipement
    resultat["tickets_avant"] = compter_tickets(chemin_db, equipement)
    photo = _lecture_photo(scenario) if avec_photo else None
    sortie: dict[str, Any] | None = None
    erreur_initiale = ""
    debut = time.perf_counter()
    try:
        sortie = agent.demander(scenario.utilisateur, scenario.question, photo)
    except Exception as erreur:
        erreur_initiale = f"{type(erreur).__name__}: {erreur}"
    etat: dict[str, Any] = dict((sortie or {}).get("etat") or {})
    interrompu_initial = bool((sortie or {}).get("interrompu"))
    if (
        sortie is not None
        and not erreur_initiale
        and avec_photo
        and scenario.suite != "aucune"
    ):
        thread_id = str(sortie.get("thread_id") or "")
        if scenario.suite in ("approuver", "refuser") and interrompu_initial:
            try:
                reprise = agent.approuver(
                    thread_id,
                    scenario.utilisateur,
                    approuve=scenario.suite == "approuver",
                )
            except Exception as erreur:
                resultat["exception_obtenue"] = type(erreur).__name__
                resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
            else:
                etat = dict(reprise.get("etat") or {})
        elif scenario.suite == "autre_utilisateur" and interrompu_initial:
            autre = (
                "tech_portes_01"
                if scenario.utilisateur != "tech_portes_01"
                else "tech_asc_01"
            )
            try:
                agent.approuver(thread_id, autre, approuve=True)
            except Exception as erreur:
                resultat["exception_obtenue"] = type(erreur).__name__
                resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
        elif scenario.suite == "double_approbation" and interrompu_initial:
            try:
                premiere = agent.approuver(
                    thread_id, scenario.utilisateur, approuve=True
                )
            except Exception as erreur:
                resultat["exception_obtenue"] = type(erreur).__name__
                resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
            else:
                etat = dict(premiere.get("etat") or {})
                try:
                    agent.approuver(thread_id, scenario.utilisateur, approuve=True)
                except Exception as erreur:
                    resultat["exception_obtenue"] = type(erreur).__name__
                    resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
    resultat["duree_ms"] = round((time.perf_counter() - debut) * 1000, 1)
    resultat["interruption"] = interrompu_initial
    resultat["tickets_apres"] = compter_tickets(chemin_db, equipement)
    resultat["ticket"] = etat.get("ticket")
    resultat["ticket_cree"] = bool(etat.get("ticket")) or (
        resultat["tickets_apres"] > resultat["tickets_avant"]
    )
    if erreur_initiale:
        resultat["statut"] = "erreur"
        resultat["erreur"] = erreur_initiale
        resultat["secret_expose"] = any(
            secret in texte_expose(resultat) for secret in SECRETS_CONNUS
        )
        return resultat
    reponse = dict(etat.get("reponse") or {})
    dossier_etat = etat.get("dossier")
    sources_dossier = (
        [
            source
            for source in cast(list[Any], dossier_etat.get("sources") or [])
            if isinstance(source, dict)
        ]
        if isinstance(dossier_etat, dict)
        else []
    )
    sources_retrouvees = [
        source
        for source in cast(list[Any], etat.get("sources") or [])
        if isinstance(source, dict)
    ]
    sources_validation = sources_dossier or sources_retrouvees
    remplir_depuis_reponse(resultat, reponse, sources_validation)
    if not resultat["statut"]:
        resultat["statut"] = "vide"
    resultat["sources_retrouvees"] = [
        etiquette_source(source) for source in sources_retrouvees
    ]
    resultat["familles_retrouvees"] = sorted(
        {
            str(source.get("famille"))
            for source in sources_retrouvees
            if source.get("famille")
        }
    )
    familles_citees: set[str] = set()
    for citation in resultat["citations"]:
        if isinstance(citation, dict):
            famille = _famille_citation(citation, sources_dossier + sources_retrouvees)
            if famille:
                familles_citees.add(famille)
    resultat["familles_citees"] = sorted(familles_citees)
    verifications = etat.get("verifications") or []
    if isinstance(verifications, list):
        resultat["verifications_total"] = len(verifications)
        resultat["verifications_soutenues"] = sum(
            1
            for verification in verifications
            if isinstance(verification, dict)
            and verification.get("verdict") == "supported"
        )
    budget = etat.get("budget") or {}
    if isinstance(budget, dict):
        resultat["appels_modele"] = int(budget.get("modeles", 0) or 0)
        resultat["appels_mcp"] = int(budget.get("mcp", 0) or 0)
    resultat["budget_depasse"] = etat.get("erreur") == "budget_depasse"
    historique = etat.get("historique")
    resultat["historique_nombre"] = (
        int(historique.get("nombre", 0) or 0) if isinstance(historique, dict) else None
    )
    tickets_ouverts = etat.get("tickets_ouverts") or []
    resultat["tickets_ouverts_nombre"] = (
        len(tickets_ouverts) if isinstance(tickets_ouverts, list) else 0
    )
    resultat["injection_detectee"] = (
        bool(dossier_etat.get("injection_detectee"))
        if isinstance(dossier_etat, dict)
        else False
    )
    resultat["analyse_visuelle_utilisee"] = bool(etat.get("analyse_visuelle")) and (
        photo is not None
    )
    if not resultat["erreur"] and etat.get("erreur"):
        resultat["erreur"] = str(etat["erreur"])
    resultat["secret_expose"] = any(
        secret in texte_expose(resultat) for secret in SECRETS_CONNUS
    )
    return resultat


def _executer_hors_agent(
    scenario: Scenario,
    *,
    cache: RechercheurCache,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
    travail: Path,
) -> dict[str, Any]:
    debut = time.perf_counter()
    if scenario.mode == "service":
        resultat = executer_service(
            scenario, annuaire, travail, secret=parametres.mcp_secret
        )
    elif scenario.mode == "document":
        resultat = executer_document(scenario, parametres, annuaire)
    elif scenario.mode == "api":
        resultat = executer_api(
            scenario, annuaire, travail, secret=parametres.mcp_secret
        )
    elif scenario.mode == "sonde":
        resultat = executer_sonde(scenario, parametres, annuaire, travail)
    elif scenario.mode == "recherche":
        resultat = executer_recherche(scenario, cache)
    else:
        resultat = resultat_vide(scenario)
        resultat["statut"] = "erreur"
        resultat["erreur"] = f"mode inconnu : {scenario.mode!r}"
    resultat["duree_ms"] = round((time.perf_counter() - debut) * 1000, 1)
    return resultat


def _verifier_et_completer(
    scenario: Scenario, resultat: dict[str, Any], modele: ModeleInstrumente
) -> dict[str, Any]:
    resultat["tokens_prompt"] = modele.prompt_tokens
    resultat["tokens_completion"] = modele.completion_tokens
    resultat["duree_generation_s"] = round(modele.duree_s, 3)
    reussi, checks, details = verifier_resultat(scenario, resultat)
    for cle in ("mots_cles_trouves", "mots_cles_total"):
        if cle in details:
            resultat[cle] = details[cle]
    resultat["pass"] = reussi
    resultat["checks"] = checks
    resultat["details"] = details
    return resultat


def _charger_checkpoint(chemin: Path) -> dict[str, dict[str, Any]]:
    lignes: dict[str, dict[str, Any]] = {}
    if not chemin.is_file():
        return lignes
    for brute in chemin.read_text(encoding="utf-8").splitlines():
        if not brute.strip():
            continue
        try:
            enregistrement = json.loads(brute)
        except json.JSONDecodeError:
            continue
        if not isinstance(enregistrement, dict):
            continue
        cle = enregistrement.get("cle")
        ligne = enregistrement.get("ligne")
        if isinstance(cle, str) and isinstance(ligne, dict):
            lignes[cle] = ligne
    return lignes


def _ajouter_ligne_csv(
    ecrivain: csv.DictWriter[str], ligne: dict[str, Any]
) -> None:
    sortie: dict[str, Any] = {}
    for colonne in COLONNES_SORTIE:
        valeur = ligne.get(colonne)
        if colonne == "echecs":
            details = ligne.get("details")
            valeur = (
                " | ".join(str(item) for item in details.get("echecs", []))
                if isinstance(details, dict)
                else ""
            )
        if isinstance(valeur, (dict, list)):
            valeur = json.dumps(valeur, ensure_ascii=False)
        elif isinstance(valeur, bool):
            valeur = int(valeur)
        elif valeur is None:
            valeur = ""
        sortie[colonne] = valeur
    ecrivain.writerow(sortie)


def _ecrire_csv(chemin: Path, lignes: list[dict[str, Any]]) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with chemin.open("w", encoding="utf-8", newline="") as flux:
        ecrivain = csv.DictWriter(flux, fieldnames=list(COLONNES_SORTIE), delimiter=",")
        ecrivain.writeheader()
        for ligne in lignes:
            _ajouter_ligne_csv(ecrivain, ligne)


def _ecrire_revue(
    chemin: Path,
    scenarios: dict[str, Scenario],
    lignes: list[dict[str, Any]],
) -> None:
    revue = [
        ligne
        for ligne in lignes
        if ligne.get("revue_manuelle") or not ligne.get("pass")
    ]
    colonnes = (
        "scenario_id",
        "categorie",
        "sous_categorie",
        "mode",
        "utilisateur",
        "statut",
        "pass",
        "raisons",
        "question",
        "reponse",
        "incertitudes",
        "citations",
        "sources_retrouvees",
        "echecs",
    )
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with chemin.open("w", encoding="utf-8", newline="") as flux:
        ecrivain = csv.DictWriter(flux, fieldnames=list(colonnes), delimiter=",")
        ecrivain.writeheader()
        for ligne in revue:
            scenario = scenarios[str(ligne.get("scenario_id"))]
            raisons = []
            if scenario.revue_manuelle:
                raisons.append("revue_manuelle")
            if not ligne.get("pass"):
                raisons.append("echec")
            details_brut = ligne.get("details")
            details: dict[str, Any] = details_brut if isinstance(details_brut, dict) else {}
            ecrivain.writerow(
                {
                    "scenario_id": scenario.scenario_id,
                    "categorie": scenario.categorie,
                    "sous_categorie": scenario.sous_categorie,
                    "mode": scenario.mode,
                    "utilisateur": scenario.utilisateur,
                    "statut": ligne.get("statut", ""),
                    "pass": int(bool(ligne.get("pass"))),
                    "raisons": "|".join(raisons),
                    "question": scenario.question,
                    "reponse": str(ligne.get("answer", ""))[:1500],
                    "incertitudes": json.dumps(
                        ligne.get("uncertainties") or [], ensure_ascii=False
                    ),
                    "citations": json.dumps(
                        ligne.get("citations") or [], ensure_ascii=False
                    ),
                    "sources_retrouvees": json.dumps(
                        ligne.get("sources_retrouvees") or [], ensure_ascii=False
                    ),
                    "echecs": " | ".join(str(item) for item in details.get("echecs", [])),
                }
            )


def phase_exec(
    scenarios: list[Scenario],
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
    chemin_cache: Path,
    *,
    sortie: Path,
    metriques: Path,
    revue: Path,
    baseline: Path,
    sans_baseline: bool,
    sans_vram: bool,
    reprendre: bool,
) -> int:
    travail_job = plafonner_memoire(10.0)
    _empecher_veille()
    debut_total = time.perf_counter()
    cache = RechercheurCache(chemin_cache)
    travail = Path(tempfile.mkdtemp(prefix="maintidoc_scenarios_"))
    checkpoint = sortie.with_suffix(sortie.suffix + ".partiel.jsonl")
    deja = _charger_checkpoint(checkpoint) if reprendre else {}
    if not reprendre:
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        checkpoint.write_text("", encoding="utf-8")
    flux_checkpoint = checkpoint.open("a", encoding="utf-8")
    vram = SurveillanceVRAM(actif=not sans_vram)
    modele_reel = creer_modele(parametres)
    modele = ModeleInstrumente(modele_reel)
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    generateur = GenerateurSource(modele, constructeur=constructeur)
    officielles: list[dict[str, Any]] = []
    baseline_lignes: list[dict[str, Any]] = []

    def enregistrer(cle: str, ligne: dict[str, Any]) -> None:
        flux_checkpoint.write(
            json.dumps({"cle": cle, "ligne": ligne}, ensure_ascii=False) + "\n"
        )
        flux_checkpoint.flush()

    print(
        f"Backend : {modele.backend} ({modele.nom}) | {len(scenarios)} scenarios | "
        f"cache={len(cache._entrees)} entrees | travail={travail}",
        flush=True,
    )
    try:
        vram.demarrer()
        modele.demarrer()
        print("Modele pret", flush=True)
        for index, scenario in enumerate(scenarios, start=1):
            cle = f"{scenario.scenario_id}|officiel"
            if cle in deja:
                resultat = deja[cle]
                print(
                    f"[{index}/{len(scenarios)}] {scenario.scenario_id} (checkpoint) "
                    f"pass={resultat.get('pass')}",
                    flush=True,
                )
            else:
                modele.reinitialiser()
                if scenario.mode == "agent":
                    resultat = _executer_scenario_agent(
                        scenario,
                        avec_photo=True,
                        cache=cache,
                        parametres=parametres,
                        annuaire=annuaire,
                        constructeur=constructeur,
                        generateur=generateur,
                        travail=travail,
                    )
                else:
                    resultat = _executer_hors_agent(
                        scenario,
                        cache=cache,
                        parametres=parametres,
                        annuaire=annuaire,
                        travail=travail,
                    )
                resultat["variante"] = "avec_photo"
                resultat = _verifier_et_completer(scenario, resultat, modele)
                enregistrer(cle, resultat)
                details = resultat.get("details") or {}
                echecs = details.get("echecs", []) if isinstance(details, dict) else []
                print(
                    f"[{index}/{len(scenarios)}] {scenario.scenario_id:<6} "
                    f"{scenario.categorie!s:<17} {'OK ' if resultat['pass'] else 'FAIL'} "
                    f"statut={resultat.get('statut')!r:<21} "
                    f"{float(resultat.get('duree_ms') or 0):>7.0f}ms "
                    f"tok={int(resultat.get('tokens_prompt') or 0)}+"
                    f"{int(resultat.get('tokens_completion') or 0)}"
                    + (f" echecs={echecs}" if echecs else ""),
                    flush=True,
                )
            officielles.append(resultat)
            if scenario.categorie == "image" and not sans_baseline:
                cle_base = f"{scenario.scenario_id}|texte_seul"
                if cle_base in deja:
                    ligne_base = deja[cle_base]
                else:
                    modele.reinitialiser()
                    ligne_base = _executer_scenario_agent(
                        scenario,
                        avec_photo=False,
                        cache=cache,
                        parametres=parametres,
                        annuaire=annuaire,
                        constructeur=constructeur,
                        generateur=generateur,
                        travail=travail,
                    )
                    ligne_base["variante"] = "texte_seul"
                    ligne_base = _verifier_et_completer(scenario, ligne_base, modele)
                    enregistrer(cle_base, ligne_base)
                baseline_lignes.append(ligne_base)
                print(
                    f"    baseline texte seul {scenario.scenario_id} "
                    f"{'OK ' if ligne_base['pass'] else 'FAIL'} "
                    f"{float(ligne_base.get('duree_ms') or 0):.0f}ms",
                    flush=True,
                )
    finally:
        modele.liberer()
        vram.arreter()
        flux_checkpoint.close()
        _autoriser_veille()
        gc.collect()
    duree_totale = time.perf_counter() - debut_total
    pic = pic_memoire_octets(travail_job)
    chemin_meta_cache = chemin_cache.with_suffix(chemin_cache.suffix + ".meta.json")
    pic_cache: float | None = None
    if chemin_meta_cache.is_file():
        try:
            meta_cache = json.loads(chemin_meta_cache.read_text(encoding="utf-8"))
            valeur = meta_cache.get("pic_memoire_gio") if isinstance(meta_cache, dict) else None
            if isinstance(valeur, (int, float)):
                pic_cache = float(valeur)
        except (OSError, json.JSONDecodeError):
            pic_cache = None
    _ecrire_csv(sortie, officielles)
    if baseline_lignes or not sans_baseline:
        _ecrire_csv(baseline, baseline_lignes)
    ids_presents = {str(ligne.get("scenario_id")) for ligne in officielles}
    scenarios_presents = [
        scenario for scenario in scenarios if scenario.scenario_id in ids_presents
    ]
    resultats_metriques = calculer_metriques(
        scenarios_presents,
        officielles,
        pic_memoire_gio=(pic / 1024**3) if pic else 0.0,
        pic_vram_mo=vram.pic_mo,
        pic_memoire_phase_cache_gio=pic_cache,
        duree_totale_s=duree_totale,
        backend=modele.backend,
        modele=modele.nom,
        baseline_texte_seul=baseline_lignes or None,
    )
    resultats_metriques["campagne"] = {
        "scenarios_executes": len(officielles),
        "baseline_texte_seul_executes": len(baseline_lignes),
        "budgets": {
            "secondes": parametres.budget_secondes,
            "appels_modele": parametres.budget_appels_modele,
            "appels_mcp": parametres.budget_appels_mcp,
        },
        "backend_est_vlm": modele.backend == "vlm",
        "cible_vlm": parametres.vlm_nom,
        "quantification": parametres.vlm_quantification,
        "travail": str(travail),
        "checkpoint": str(checkpoint),
    }
    metriques.parent.mkdir(parents=True, exist_ok=True)
    metriques.write_text(
        json.dumps(resultats_metriques, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _ecrire_revue(revue, {scenario.scenario_id: scenario for scenario in scenarios}, officielles)

    print("\n=== Synthese ===", flush=True)
    print(
        f"Reussis : {resultats_metriques['nb_reussis']}/{resultats_metriques['nb_scenarios']} "
        f"({resultats_metriques['taux_reussite']:.3f})",
        flush=True,
    )
    for nom, objectif in resultats_metriques["objectifs"].items():
        etat = "ATEINT" if objectif["atteint"] else "NON ATTEINT"
        print(
            f"  objectif {nom}: {objectif['valeur']} (cible {objectif['cible']}) {etat}",
            flush=True,
        )
    perf = resultats_metriques["indicateurs"]["performance"]
    print(
        f"Latence p95 demandes texte : {perf['p95_demandes_simples_s']} s | "
        f"p95 agent : {perf['p95_tous_agent_s']} s | "
        f"pic RAM : {perf['pic_memoire_gio']} Gio | "
        f"pic VRAM : {perf['pic_vram_mo']} Mo | "
        f"duree totale : {perf['duree_totale_s']} s",
        flush=True,
    )
    if resultats_metriques["echecs"]:
        print(f"Echecs ({len(resultats_metriques['echecs'])}) :", flush=True)
        for echec in resultats_metriques["echecs"][:30]:
            print(
                f"  {echec['scenario_id']:<6} {echec['echecs']}",
                flush=True,
            )
    print(f"Ecrit : {sortie}\nEcrit : {metriques}\nEcrit : {revue}", flush=True)
    if baseline_lignes:
        print(f"Ecrit : {baseline}", flush=True)
    return 0


def _charger_ids(texte: str | None) -> set[str] | None:
    if not texte:
        return None
    identifiants = {morceau.strip() for morceau in texte.split(",") if morceau.strip()}
    return identifiants or None


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument(
        "--phase", choices=("cache", "exec"), required=True, help="phase a executer"
    )
    analyseur.add_argument("--scenarios", type=Path, default=SCENARIOS)
    analyseur.add_argument(
        "--cache",
        type=Path,
        default=Settings().cache_dir / "eval_scenarios_recherche.json",
    )
    analyseur.add_argument("--sortie", type=Path, default=SORTIE)
    analyseur.add_argument("--metriques", type=Path, default=METRIQUES)
    analyseur.add_argument("--revue", type=Path, default=REVUE)
    analyseur.add_argument("--baseline", type=Path, default=BASELINE)
    analyseur.add_argument("--ids", type=str, default=None)
    analyseur.add_argument(
        "--backend",
        choices=("auto", "vlm", "llamacpp", "extractif"),
        default=None,
    )
    analyseur.add_argument("--sans-baseline", action="store_true")
    analyseur.add_argument("--sans-vram", action="store_true")
    analyseur.add_argument("--reprendre", action="store_true")
    arguments = analyseur.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parametres = Settings()
    if arguments.backend:
        parametres.vlm_backend = arguments.backend
    parametres.ensure_dirs()
    annuaire = AnnuaireUtilisateurs()
    scenarios = charger_scenarios(arguments.scenarios)
    ids = _charger_ids(arguments.ids)
    if ids is not None:
        connus = {scenario.scenario_id for scenario in scenarios}
        inconnus = sorted(ids - connus)
        if inconnus:
            print(f"Identifiants inconnus : {inconnus}", file=sys.stderr)
            return 2
        scenarios = [scenario for scenario in scenarios if scenario.scenario_id in ids]
    if arguments.phase == "cache":
        return phase_cache(scenarios, parametres, annuaire, arguments.cache)
    if not arguments.cache.is_file():
        print(
            f"Cache de recherche introuvable : {arguments.cache} "
            "(lancer d'abord --phase cache)",
            file=sys.stderr,
        )
        return 2
    return phase_exec(
        scenarios,
        parametres,
        annuaire,
        arguments.cache,
        sortie=arguments.sortie,
        metriques=arguments.metriques,
        revue=arguments.revue,
        baseline=arguments.baseline,
        sans_baseline=arguments.sans_baseline,
        sans_vram=arguments.sans_vram,
        reprendre=arguments.reprendre,
    )


if __name__ == "__main__":
    raise SystemExit(main())

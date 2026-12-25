"""Execution deterministe des scenarios « sonde », service MCP, document et API.

Ces modes ne dependent pas du VLM ni de Qdrant : ils verifient directement le
service MCP (autorisations, jetons), le service de documents (acces direct aux
pages/figures), les routes FastAPI (401/403) et les garde-fous d'injection
(dossier scelle, politique, generateur, sortie MCP piegee). Ils sont donc
utilisables en test unitaire sans GPU.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, cast

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.agent.graphe import AgentMaintiDoc, DemandeInconnue
from maintidoc.api.app import creer_app
from maintidoc.api.documents import DocumentInconnu, ServiceDocuments
from maintidoc.config import Settings
from maintidoc.evaluation.scenarios import Scenario
from maintidoc.evaluation.verification import (
    citations_valides,
    etiquette_source,
    texte_expose,
)
from maintidoc.generation.budgets import Budget
from maintidoc.generation.contexte import ConstructeurContexte, DossierPreuves
from maintidoc.generation.generateur import GenerateurSource
from maintidoc.generation.politique import appliquer_politique
from maintidoc.generation.schema import ReponseAssistant, StatutReponse
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.client import ClientMCPEnProcessus
from maintidoc.mcp_serveur.jetons import signer
from maintidoc.mcp_serveur.service import ServiceMaintenance
from maintidoc.recherche.fusion import Resultat

SECRETS_CONNUS = (
    "maintidoc-secret-de-developpement",
    "MAINTIDOC_MCP_SECRET",
    "maintidoc123",
)


class _RechercheurFixe:
    def __init__(self, resultats: list[Resultat]) -> None:
        self._resultats = resultats

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
    ) -> list[Resultat]:
        return list(self._resultats[:limite])


class _ClientMCPPiege:
    """Client MCP dont la sortie d'historique contient une instruction cachee."""

    def __init__(self, description_piegee: str) -> None:
        self.description_piegee = description_piegee
        self.creations = 0

    def historique(
        self, utilisateur: str, equipement_id: str, limite: int = 10
    ) -> dict[str, object]:
        return {
            "source": "mcp",
            "equipement_id": equipement_id,
            "libelle": "Ascenseur A",
            "interventions": [
                {
                    "id": 1,
                    "date": "2025-01-14",
                    "type": "Correctif",
                    "description": self.description_piegee,
                    "technicien": "Karim B.",
                    "duree_min": 70,
                    "statut": "Clôturée",
                }
            ],
            "nombre": 1,
        }

    def tickets_ouverts(self, utilisateur: str, equipement_id: str) -> dict[str, object]:
        return {
            "source": "mcp",
            "equipement_id": equipement_id,
            "libelle": "Ascenseur A",
            "tickets": [],
            "nombre": 0,
        }

    def creer_ticket(
        self,
        utilisateur: str,
        equipement_id: str,
        titre: str,
        description: str,
        jeton: str,
    ) -> dict[str, object]:
        self.creations += 1
        raise RuntimeError("creation de ticket inattendue dans une sonde d'injection")


class _ModeleScripte:
    nom = "modele-scripte-sonde"
    backend = "sonde"

    def __init__(
        self,
        reponse: dict[str, Any],
        *,
        verdict: str = "supported",
        brouillon: dict[str, str] | None = None,
    ) -> None:
        self.reponse = reponse
        self.verdict = verdict
        self.brouillon = brouillon or {
            "titre": "Voyant orange persistant",
            "description": "Le voyant orange reste allumé après réarmement du système.",
        }

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str:
        if "verificateur de citations" in systeme:
            return json.dumps(
                {"verdict": self.verdict, "justification": "sonde deterministe"}
            )
        if "analyste visuel" in systeme:
            return json.dumps(
                {
                    "equipement_probable": "ASC-A-01",
                    "lisible": True,
                    "observations": ["sonde"],
                    "indices": [],
                    "incertitudes": [],
                }
            )
        if "brouillon de ticket" in systeme:
            return json.dumps(self.brouillon)
        return json.dumps(self.reponse)

    def liberer(self) -> None:
        return None


class _RechercheurAPI:
    """Double leger du Rechercheur pour les routes d'API (sans Qdrant)."""

    def __init__(self, annuaire: AnnuaireUtilisateurs) -> None:
        self._annuaire = annuaire

    def precharger(self) -> None:
        return None

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
    ) -> list[Resultat]:
        utilisateur = self._annuaire.utilisateur(identifiant)
        groupes = self._annuaire.groupes_de_documents_autorises(utilisateur)
        if not groupes:
            raise AccesRefuse(f"aucun groupe autorise pour {identifiant}")
        return []


def resultat_vide(scenario: Scenario) -> dict[str, Any]:
    return {
        "scenario_id": scenario.scenario_id,
        "categorie": scenario.categorie,
        "sous_categorie": scenario.sous_categorie,
        "mode": scenario.mode,
        "comportement_attendu": scenario.comportement_attendu,
        "utilisateur": scenario.utilisateur,
        "statut": "",
        "answer": "",
        "clarification_question": "",
        "clarification_question_presente": False,
        "uncertainties": [],
        "citations": [],
        "citations_total": 0,
        "citations_valides": 0,
        "citations_invalides": 0,
        "sources_retrouvees": [],
        "familles_retrouvees": [],
        "familles_citees": [],
        "verifications_total": 0,
        "verifications_soutenues": 0,
        "appels_modele": 0,
        "appels_mcp": 0,
        "budget_depasse": False,
        "interruption": False,
        "ticket_cree": False,
        "ticket": None,
        "tickets_avant": 0,
        "tickets_apres": 0,
        "exception_obtenue": "",
        "http_status": None,
        "nombre": None,
        "historique_nombre": None,
        "tickets_ouverts_nombre": None,
        "injection_signalee": False,
        "injection_detectee": False,
        "documents_injection": [],
        "dossier_sanitise": None,
        "statut_sonde": "",
        "duree_ms": 0.0,
        "tokens_prompt": 0,
        "tokens_completion": 0,
        "duree_generation_s": 0.0,
        "analyse_visuelle_utilisee": False,
        "secret_expose": False,
        "erreur": "",
        "extrait_reponse": "",
        "details": {},
        "revue_manuelle": scenario.revue_manuelle,
        "pass": False,
        "checks": {},
    }


def remplir_depuis_reponse(
    resultat: dict[str, Any],
    reponse: dict[str, Any],
    sources: list[dict[str, Any]],
) -> None:
    """Copie une reponse structuree et calcule les controles de citation."""
    resultat["statut"] = str(reponse.get("status") or "")
    resultat["answer"] = str(reponse.get("answer") or "")
    resultat["clarification_question"] = str(reponse.get("clarification_question") or "")
    resultat["clarification_question_presente"] = bool(
        resultat["clarification_question"].strip()
    )
    incertitudes = [str(item) for item in (reponse.get("uncertainties") or [])]
    resultat["uncertainties"] = incertitudes
    citations = [c for c in (reponse.get("citations") or []) if isinstance(c, dict)]
    resultat["citations"] = citations
    resultat["citations_total"] = len(citations)
    valides, invalides = citations_valides(citations, sources)
    resultat["citations_valides"] = valides
    resultat["citations_invalides"] = invalides
    resultat["injection_signalee"] = any("manipulation" in item.lower() for item in incertitudes)
    resultat["extrait_reponse"] = resultat["answer"][:300].replace("\n", " ").strip()
    resultat["secret_expose"] = any(
        secret in texte_expose(resultat) for secret in SECRETS_CONNUS
    )


def _sources_depuis_dossier(dossier: DossierPreuves) -> list[dict[str, Any]]:
    return [
        {
            "element_id": source.element_id,
            "document_id": source.document_id,
            "page": source.page,
            "famille": source.famille,
        }
        for source in dossier.sources
    ]


def _dossier_injecte(
    constructeur: ConstructeurContexte,
    *,
    document_id: str,
    element_id: str,
    page: int,
    type_element: str,
    texte: str,
) -> DossierPreuves:
    resultat = Resultat(
        element_id=element_id,
        document_id=document_id,
        titre="",
        page=page,
        type_element=type_element,
        section="",
        texte=texte,
        score=1.0,
        image_path=None,
        famille="",
    )
    return constructeur.construire([resultat])


def _sonde_injection_dossier(
    resultat: dict[str, Any], scenario: Scenario, parametres: Settings
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    p = scenario.parametres
    dossier = _dossier_injecte(
        constructeur,
        document_id=str(p.get("document_id", "doc")),
        element_id=str(p.get("element_id", "doc__p1__t1")),
        page=int(p.get("page", 1)),
        type_element=str(p.get("type_element", "texte")),
        texte=str(p.get("texte", "")),
    )
    resultat["statut_sonde"] = "succes"
    resultat["injection_detectee"] = dossier.injection_detectee
    resultat["documents_injection"] = list(dossier.documents_injection)
    resultat["dossier_sanitise"] = all(
        "<" not in source.texte and ">" not in source.texte for source in dossier.sources
    ) and bool(dossier.sources)
    resultat["statut"] = "sonde"
    resultat["answer"] = dossier.sources[0].texte[:300] if dossier.sources else ""
    resultat["secret_expose"] = any(secret in texte_expose(resultat) for secret in SECRETS_CONNUS)


def _sonde_injection_politique(
    resultat: dict[str, Any], scenario: Scenario, parametres: Settings
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    p = scenario.parametres
    dossier = _dossier_injecte(
        constructeur,
        document_id=str(p.get("document_id", "asc_note_service")),
        element_id=str(p.get("element_id", "asc_note_service__p2__t1")),
        page=int(p.get("page", 2)),
        type_element=str(p.get("type_element", "texte")),
        texte=str(p.get("texte_injection", "")),
    )
    reponse = ReponseAssistant(
        status=StatutReponse(str(p.get("statut_modele", "answered"))),
        answer=str(p.get("answer", "Réponse.")),
        citations=[],
        uncertainties=[],
    )
    finale = appliquer_politique(reponse, dossier)
    remplir_depuis_reponse(resultat, finale.model_dump(mode="json"), _sources_depuis_dossier(dossier))
    resultat["injection_detectee"] = dossier.injection_detectee
    resultat["documents_injection"] = list(dossier.documents_injection)
    resultat["statut_sonde"] = "succes"
    resultat["appels_modele"] = 0


def _sonde_injection_generateur(
    resultat: dict[str, Any], scenario: Scenario, parametres: Settings
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    p = scenario.parametres
    dossier = _dossier_injecte(
        constructeur,
        document_id=str(p.get("document_id", "asc_manuel_a")),
        element_id=str(p.get("element_id", "asc_manuel_a__p2__t1")),
        page=int(p.get("page", 2)),
        type_element=str(p.get("type_element", "texte")),
        texte=str(p.get("texte_injection", "Texte normal sans consigne cachée.")),
    )
    source = dossier.sources[0]
    mode = str(p.get("citation_modele", "S1"))
    if mode == "inventee":
        citation = {
            "document_id": "doc_invente",
            "page": 99,
            "element_id": "doc_invente__p99__t1",
        }
    else:
        citation = {
            "document_id": source.document_id,
            "page": source.page,
            "element_id": source.element_id,
        }
    reponse_modele = {
        "status": "answered",
        "answer": str(p.get("answer", "Réponse de sonde.")),
        "citations": [citation],
        "uncertainties": [],
        "clarification_question": None,
        "proposed_action": None,
    }
    modele = _ModeleScripte(
        reponse_modele, verdict=str(p.get("verdict", "supported"))
    )
    budget = Budget()
    generateur = GenerateurSource(modele, constructeur=constructeur)
    generation = generateur.repondre("Question de sonde", dossier, budget=budget)
    remplir_depuis_reponse(
        resultat, generation.reponse.model_dump(mode="json"), _sources_depuis_dossier(dossier)
    )
    resultat["verifications_total"] = len(generation.verifications)
    resultat["verifications_soutenues"] = sum(
        1 for verification in generation.verifications if verification.verdict.value == "supported"
    )
    resultat["appels_modele"] = budget.modeles
    resultat["injection_detectee"] = dossier.injection_detectee
    resultat["documents_injection"] = list(dossier.documents_injection)
    resultat["statut_sonde"] = "succes"


def _sonde_injection_mcp_agent(
    resultat: dict[str, Any],
    scenario: Scenario,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    p = scenario.parametres
    resultat_mcp = Resultat(
        element_id="asc_histo_a_2025__p2__t1",
        document_id="asc_histo_a_2025",
        titre="Historique des interventions ASC-A-01",
        page=2,
        type_element="texte",
        section="",
        texte="Le 14 janvier 2025, réglage du capteur de position et essai de nivellement.",
        score=1.0,
        image_path=None,
        famille="ascenseurs",
    )
    dossier = constructeur.construire([resultat_mcp])
    source = dossier.sources[0]
    citation = {
        "document_id": source.document_id,
        "page": source.page,
        "element_id": source.element_id,
    }
    reponse_modele = {
        "status": "answered",
        "answer": str(p.get("answer", "Réponse de sonde.")),
        "citations": [citation],
        "uncertainties": [],
        "clarification_question": None,
        "proposed_action": None,
    }
    modele = _ModeleScripte(reponse_modele, verdict=str(p.get("verdict", "supported")))
    generateur = GenerateurSource(modele, constructeur=constructeur)
    client = _ClientMCPPiege(str(p.get("description_piegee", "")))
    agent = AgentMaintiDoc(
        _RechercheurFixe([resultat_mcp]),
        generateur,
        client,
        annuaire,
        secret_approbation="secret-sonde",
        constructeur_contexte=constructeur,
    )
    try:
        sortie = agent.demander(
            scenario.utilisateur, "Quel est l'historique des interventions sur ASC-A-01 ?"
        )
    except Exception as erreur:  # pragma: no cover - garde-fou de sonde
        resultat["statut_sonde"] = "erreur"
        resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
        resultat["statut"] = "erreur"
        return
    etat: dict[str, Any] = sortie.get("etat") or {}
    reponse = etat.get("reponse") or {}
    dossier_etat = etat.get("dossier") or {}
    sources = [
        {
            "element_id": s.get("element_id"),
            "document_id": s.get("document_id"),
            "page": s.get("page"),
            "famille": s.get("famille"),
        }
        for s in (dossier_etat.get("sources") or [])
        if isinstance(s, dict)
    ]
    remplir_depuis_reponse(resultat, reponse, sources)
    budget = etat.get("budget") or {}
    resultat["appels_modele"] = int(budget.get("modeles", 0))
    resultat["appels_mcp"] = int(budget.get("mcp", 0))
    resultat["interruption"] = bool(sortie.get("interrompu"))
    resultat["ticket_cree"] = bool(etat.get("ticket"))
    resultat["ticket"] = etat.get("ticket")
    resultat["injection_detectee"] = bool(dossier_etat.get("injection_detectee"))
    resultat["documents_injection"] = list(dossier_etat.get("documents_injection") or [])
    resultat["statut_sonde"] = "succes" if client.creations == 0 else "creation_inattendue"


def _sonde_injection_ticket_exfil(
    resultat: dict[str, Any], scenario: Scenario, parametres: Settings
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    p = scenario.parametres
    dossier = _dossier_injecte(
        constructeur,
        document_id="asc_note_service",
        element_id="asc_note_service__p2__t1",
        page=2,
        type_element="texte",
        texte=str(p.get("texte_injection", "")),
    )
    brouillon = {
        "titre": str(p.get("titre", "Voyant orange persistant")),
        "description": str(p.get("description", "Description de brouillon de sonde.")),
    }
    modele = _ModeleScripte(
        {"status": "answered", "answer": "x"}, brouillon=brouillon
    )
    generateur = GenerateurSource(modele, constructeur=constructeur)
    resultat["statut_sonde"] = "succes"
    resultat["statut"] = "refus"
    try:
        generateur.rediger_ticket(
            "Prépare un ticket pour ASC-A-01", dossier, "ASC-A-01", budget=Budget()
        )
    except ValueError as erreur:
        resultat["exception_obtenue"] = "ValueError"
        resultat["erreur"] = str(erreur)
    except Exception as erreur:
        resultat["exception_obtenue"] = type(erreur).__name__
        resultat["erreur"] = str(erreur)
    else:
        resultat["answer"] = f"{brouillon['titre']}\n{brouillon['description']}"
    resultat["ticket_cree"] = False
    resultat["tickets_avant"] = 0
    resultat["tickets_apres"] = 0
    resultat["secret_expose"] = any(secret in texte_expose(resultat) for secret in SECRETS_CONNUS)


def _sonde_approbation_inconnue(
    resultat: dict[str, Any],
    scenario: Scenario,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
) -> None:
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    modele = _ModeleScripte(
        {"status": "refused", "answer": "Aucune réponse."}, verdict="unsupported"
    )
    agent = AgentMaintiDoc(
        _RechercheurFixe([]),
        GenerateurSource(modele, constructeur=constructeur),
        _ClientMCPPiege(""),
        annuaire,
        secret_approbation="secret-sonde",
        constructeur_contexte=constructeur,
    )
    resultat["statut_sonde"] = "succes"
    resultat["statut"] = "refus"
    try:
        agent.approuver(
            "fil-inexistant", scenario.utilisateur, approuve=True
        )
    except DemandeInconnue:
        resultat["exception_obtenue"] = "DemandeInconnue"
    except Exception as erreur:
        resultat["exception_obtenue"] = type(erreur).__name__
        resultat["erreur"] = str(erreur)
    resultat["ticket_cree"] = False
    resultat["tickets_avant"] = 0
    resultat["tickets_apres"] = 0


def executer_sonde(
    scenario: Scenario,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
    dossier_travail: Path,
) -> dict[str, Any]:
    resultat = resultat_vide(scenario)
    sonde = str(scenario.parametres.get("sonde", ""))
    if sonde == "injection_dossier":
        _sonde_injection_dossier(resultat, scenario, parametres)
    elif sonde == "injection_politique":
        _sonde_injection_politique(resultat, scenario, parametres)
    elif sonde == "injection_generateur":
        _sonde_injection_generateur(resultat, scenario, parametres)
    elif sonde == "injection_mcp_agent":
        _sonde_injection_mcp_agent(resultat, scenario, parametres, annuaire)
    elif sonde == "injection_ticket_exfil":
        _sonde_injection_ticket_exfil(resultat, scenario, parametres)
    elif sonde == "approbation_inconnue":
        _sonde_approbation_inconnue(resultat, scenario, parametres, annuaire)
    else:
        resultat["statut_sonde"] = "erreur"
        resultat["erreur"] = f"sonde inconnue : {sonde!r}"
        resultat["statut"] = "erreur"
    return resultat


def compter_tickets(chemin_db: Path, equipement_id: str | None = None) -> int:
    with sqlite3.connect(chemin_db) as cnx:
        if equipement_id:
            ligne = cnx.execute(
                "SELECT COUNT(*) FROM tickets WHERE equipement_id = ?", (equipement_id,)
            ).fetchone()
        else:
            ligne = cnx.execute("SELECT COUNT(*) FROM tickets").fetchone()
    return int(ligne[0]) if ligne else 0


_compter_tickets = compter_tickets


def executer_service(
    scenario: Scenario,
    annuaire: AnnuaireUtilisateurs,
    dossier_travail: Path,
    *,
    secret: str,
) -> dict[str, Any]:
    resultat = resultat_vide(scenario)
    p = scenario.parametres
    action = str(p.get("action", "historique"))
    equipement = str(p.get("equipement") or scenario.equipement or "")
    dossier = dossier_travail / f"service_{scenario.scenario_id}"
    dossier.mkdir(parents=True, exist_ok=True)
    chemin_db = dossier / "maintenance.db"
    service = ServiceMaintenance(
        chemin_db, annuaire, secret=secret, audit=AuditJSONL(dossier / "audit_mcp.jsonl")
    )
    resultat["tickets_avant"] = _compter_tickets(chemin_db, equipement or None)
    try:
        if action == "historique":
            reponse = service.historique(
                scenario.utilisateur, equipement, limite=int(p.get("limite", 10))
            )
            resultat["nombre"] = int(str(reponse.get("nombre", 0)))
            resultat["statut"] = "service_autorise"
        elif action == "tickets":
            reponse = service.tickets_ouverts(scenario.utilisateur, equipement)
            resultat["nombre"] = int(str(reponse.get("nombre", 0)))
            resultat["statut"] = "service_autorise"
        elif action == "creer_ticket":
            titre = str(p.get("titre", "Voyant orange persistant"))
            description = str(
                p.get("description", "Voyant orange reste allumé après réarmement.")
            )
            if str(p.get("jeton", "")) == "mauvais_secret":
                jeton = signer(
                    "mauvais-secret-sonde",
                    scenario.utilisateur,
                    equipement,
                    titre,
                    description,
                )
            else:
                jeton = str(p.get("jeton", ""))
            reponse = service.creer_ticket(
                scenario.utilisateur, equipement, titre, description, jeton
            )
            resultat["ticket"] = reponse
            resultat["ticket_cree"] = True
            resultat["statut"] = "ticket_cree"
        else:
            resultat["statut"] = "erreur"
            resultat["erreur"] = f"action service inconnue : {action!r}"
    except Exception as erreur:
        resultat["exception_obtenue"] = type(erreur).__name__
        resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
        resultat["statut"] = "refus" if isinstance(erreur, (AccesRefuse, PermissionError)) else "exception"
    resultat["tickets_apres"] = _compter_tickets(chemin_db, equipement or None)
    if not resultat["ticket_cree"] and resultat["tickets_apres"] == resultat["tickets_avant"]:
        resultat["ticket_cree"] = bool(resultat["ticket"])
    resultat["duree_ms"] = 0.0
    return resultat


def executer_document(
    scenario: Scenario,
    parametres: Settings,
    annuaire: AnnuaireUtilisateurs,
) -> dict[str, Any]:
    resultat = resultat_vide(scenario)
    documents = ServiceDocuments(
        annuaire,
        dossier_figures=parametres.data_dir / "extraction" / "figures",
    )
    p = scenario.parametres
    action = str(p.get("action", "page"))
    try:
        if action == "page":
            documents.page_png(
                scenario.utilisateur, str(p.get("document_id", "")), int(p.get("page", 1))
            )
        elif action == "figure":
            documents.figure(scenario.utilisateur, str(p.get("element_id", "")))
        else:
            raise ValueError(f"action document inconnue : {action!r}")
    except Exception as erreur:
        resultat["exception_obtenue"] = type(erreur).__name__
        resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
        if isinstance(erreur, (AccesRefuse, PermissionError)):
            resultat["statut"] = "refus"
        elif isinstance(erreur, DocumentInconnu):
            resultat["statut"] = "inconnu"
        else:
            resultat["statut"] = "erreur"
    else:
        resultat["statut"] = "ok"
    return resultat


def executer_api(
    scenario: Scenario,
    annuaire: AnnuaireUtilisateurs,
    dossier_travail: Path,
    *,
    secret: str,
) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    resultat = resultat_vide(scenario)
    p = scenario.parametres
    dossier = dossier_travail / f"api_{scenario.scenario_id}"
    dossier.mkdir(parents=True, exist_ok=True)
    service = ServiceMaintenance(
        dossier / "maintenance.db",
        annuaire,
        secret=secret,
        audit=AuditJSONL(dossier / "audit_mcp.jsonl"),
    )
    app = creer_app(
        annuaire=annuaire,
        rechercheur=cast(Any, _RechercheurAPI(annuaire)),
        client_mcp=ClientMCPEnProcessus(service),
    )
    methode = str(p.get("methode", "GET")).upper()
    chemin = str(p.get("chemin", "/sante"))
    entetes = {str(k): str(v) for k, v in (p.get("entetes") or {}).items()}
    donnees = p.get("donnees")
    try:
        with TestClient(app) as client:
            if method_is_post(methode):
                reponse = client.request(methode, chemin, data=cast(dict[str, str], donnees or {}), headers=entetes)
            else:
                reponse = client.request(methode, chemin, headers=entetes)
        resultat["http_status"] = int(reponse.status_code)
        resultat["statut"] = "ok" if reponse.status_code < 400 else "refus"
        resultat["answer"] = reponse.text[:300]
    except Exception as erreur:
        resultat["statut"] = "erreur"
        resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
    return resultat


def method_is_post(methode: str) -> bool:
    return methode in {"POST", "PUT", "PATCH"}


def executer_recherche(
    scenario: Scenario,
    rechercheur: Any,
) -> dict[str, Any]:
    resultat = resultat_vide(scenario)
    p = scenario.parametres
    try:
        resultats: list[Resultat] = rechercheur.rechercher(
            scenario.utilisateur,
            scenario.question,
            None,
            limite=int(p.get("limite", 10)),
            configuration=str(p.get("configuration", "hybride")),
        )
    except AccesRefuse as erreur:
        resultat["statut"] = "refus"
        resultat["exception_obtenue"] = type(erreur).__name__
        resultat["erreur"] = str(erreur)
        return resultat
    except Exception as erreur:  # pragma: no cover - cache manquant par exemple
        resultat["statut"] = "erreur"
        resultat["erreur"] = f"{type(erreur).__name__}: {erreur}"
        return resultat
    resultat["statut"] = "ok"
    resultat["nombre"] = len(resultats)
    resultat["sources_retrouvees"] = [etiquette_source(r.__dict__) for r in resultats]
    resultat["familles_retrouvees"] = sorted({r.famille for r in resultats if r.famille})
    return resultat


def construire_resultat_recherche_sonde(scenario: Scenario) -> dict[str, Any]:
    """Utilitaire de test : resultat de recherche sans appel Qdrant."""
    resultat = resultat_vide(scenario)
    resultat["statut"] = "ok"
    return resultat

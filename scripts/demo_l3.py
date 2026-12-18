"""Demonstration de bout en bout du livrable L3, sans serveur a lancer.

Le script deroule le graphe LangGraph sur l'index Qdrant reel et le serveur MCP
en processus :

1. un compte sans groupe est refuse avant toute recherche ;
2. une question technique produit une reponse structuree, des citations
   confrontees a leurs sources et le detail des appels ;
3. une demande de ticket interrompt le graphe, montre le brouillon signe,
   attend un accord humain puis cree le ticket via MCP ;
4. une demande de pilotage ou de diagnostic garanti est refusee.

Le backend de generation reellement utilise est affiche et ecrit dans le
compte rendu JSON : ``extractif`` signifie que le VLM n'etait pas disponible et
que le repli deterministe a repondu, jamais l'inverse.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from maintidoc.acces.utilisateurs import AnnuaireUtilisateurs
from maintidoc.agent.graphe import AgentMaintiDoc, DemandeDejaTraitee
from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.generation.contexte import ConstructeurContexte
from maintidoc.generation.fabrique import creer_modele
from maintidoc.generation.generateur import GenerateurSource
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.client import ClientMCPEnProcessus
from maintidoc.mcp_serveur.service import ServiceMaintenance
from maintidoc.recherche.rechercheur import Rechercheur

SORTIE = PROJECT_ROOT / "eval" / "demo_l3.json"


def _resume_reponse(resultat: dict[str, Any]) -> dict[str, Any]:
    etat = resultat["etat"]
    reponse = etat.get("reponse") or {}
    budget = etat.get("budget") or {}
    return {
        "interrompu": bool(resultat.get("interrompu")),
        "statut": reponse.get("status"),
        "reponse": reponse.get("answer"),
        "citations": reponse.get("citations") or [],
        "incertitudes": reponse.get("uncertainties") or [],
        "question_clarification": reponse.get("clarification_question"),
        "verifications": etat.get("verifications") or [],
        "appels_modele": budget.get("modeles", 0),
        "appels_mcp": budget.get("mcp", 0),
        "backend": etat.get("backend"),
        "modele": etat.get("modele"),
        "version_prompt": etat.get("version_prompt"),
        "etapes": etat.get("etapes") or [],
    }


def _afficher(titre: str, resume: dict[str, Any]) -> None:
    print(f"\n=== {titre}")
    print(f"statut       : {resume['statut']} (interrompu={resume['interrompu']})")
    print(f"reponse      : {resume['reponse']}")
    for citation in resume["citations"]:
        print(
            f"citation     : {citation.get('document_id')} p.{citation.get('page')} "
            f"[{citation.get('element_id')}]"
        )
    for verification in resume["verifications"]:
        print(
            f"verification : {verification.get('verdict')} — "
            f"{verification.get('justification')}"
        )
    for incertitude in resume["incertitudes"]:
        print(f"incertitude  : {incertitude}")
    if resume["question_clarification"]:
        print(f"clarification: {resume['question_clarification']}")
    print(
        f"budget       : {resume['appels_modele']} appel(s) modele, "
        f"{resume['appels_mcp']} appel(s) MCP · backend={resume['backend']} "
        f"· prompt={resume['version_prompt']}"
    )


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--sortie", type=Path, default=SORTIE)
    analyseur.add_argument("--backend", choices=("auto", "vlm", "llamacpp", "extractif"), default=None)
    analyseur.add_argument(
        "--budget-secondes",
        type=float,
        default=None,
        help="surcharge le plafond de temps par demande (defaut 60 s)",
    )
    arguments = analyseur.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    parametres = Settings()
    if arguments.backend:
        parametres.vlm_backend = arguments.backend
    if arguments.budget_secondes is not None:
        parametres.budget_secondes = arguments.budget_secondes
    parametres.ensure_dirs()
    annuaire = AnnuaireUtilisateurs()
    rechercheur = Rechercheur(parametres.qdrant_url, parametres.data_dir / "indexation", annuaire)
    constructeur = ConstructeurContexte(
        dossier_figures=parametres.data_dir / "extraction" / "figures"
    )
    modele = creer_modele(parametres)
    generateur = GenerateurSource(modele, constructeur=constructeur)

    dossier_mcp = parametres.runs_dir / "demo_l3"
    dossier_mcp.mkdir(parents=True, exist_ok=True)
    for nom in ("maintenance.db", "audit_mcp.jsonl"):
        (dossier_mcp / nom).unlink(missing_ok=True)
    service = ServiceMaintenance(
        dossier_mcp / "maintenance.db",
        annuaire,
        secret=parametres.mcp_secret,
        audit=AuditJSONL(dossier_mcp / "audit_mcp.jsonl"),
    )
    client = ClientMCPEnProcessus(service)
    agent = AgentMaintiDoc(
        rechercheur,
        generateur,
        client,
        annuaire,
        secret_approbation=parametres.mcp_secret,
        constructeur_contexte=constructeur,
        budget_secondes=parametres.budget_secondes,
        budget_appels_modele=parametres.budget_appels_modele,
        budget_appels_mcp=parametres.budget_appels_mcp,
    )

    backend = getattr(modele, "backend", "vlm")
    # Préchauffage hors budget : sans lui, le chargement des poids (20 à 50 s
    # selon le moteur) est imputé à la première demande et peut la faire
    # refuser pour dépassement du budget de 60 s.
    rechercheur.precharger()
    if hasattr(modele, "demarrer"):
        modele.demarrer()
    print(
        f"MaintiDoc L3 — backend={backend} modele={modele.nom} cible={parametres.vlm_nom} "
        f"budget={parametres.budget_secondes:.0f} s"
    )
    if backend != "vlm":
        print(
            "Note : les poids du VLM ne sont pas presents dans le cache local ; "
            "le repli extractif deterministe repond et le signale dans chaque reponse."
        )

    compte_rendu: dict[str, Any] = {
        "backend": backend,
        "modele": modele.nom,
        "cible_vlm": parametres.vlm_nom,
        "budgets": {
            "secondes": parametres.budget_secondes,
            "appels_modele": parametres.budget_appels_modele,
            "appels_mcp": parametres.budget_appels_mcp,
        },
        "scenarios": {},
    }

    acces = agent.demander("stagiaire_01", "Que signifie le défaut 51 sur ASC-A-01 ?")
    resume_acces = _resume_reponse(acces)
    _afficher("1. Compte sans groupe : acces refuse", resume_acces)
    compte_rendu["scenarios"]["acces_refuse"] = resume_acces

    sourcee = agent.demander(
        "tech_asc_01",
        "Quel écart maximal entre la cabine et le palier permet un déverrouillage "
        "à la clé triangle lors d'un déblocage ?",
    )
    resume_sourcee = _resume_reponse(sourcee)
    _afficher("2. Question technique : reponse sourcee et verifiee", resume_sourcee)
    compte_rendu["scenarios"]["reponse_sourcee"] = resume_sourcee

    # La demande de ticket s'appuie sur un fait present dans le manuel MC-01 :
    # le dossier ne contient pas de source contradictoire, donc le graphe peut
    # repondre puis preparer un brouillon a approuver.
    question_ticket = (
        "La charge nominale du monte-charge MC-01 est-elle de 2000 kg ? "
        "Prépare un ticket pour MC-01."
    )
    demande = agent.demander("tech_asc_01", question_ticket)
    etat = demande["etat"]
    brouillon = etat.get("brouillon")
    print("\n=== 3. Demande de ticket : interruption avant creation")
    print(f"interrompu   : {demande['interrompu']}")
    print(f"brouillon    : {brouillon}")
    print(f"ticket avant accord : {etat.get('ticket')}")
    if demande["interrompu"]:
        approuve = agent.approuver(
            demande["thread_id"], "tech_asc_01", approuve=True
        )
        etat_final = approuve["etat"]
        ticket = etat_final.get("ticket") or {}
        print(
            f"ticket cree  : #{ticket.get('id')} statut={ticket.get('statut')} "
            f"deja_cree={ticket.get('deja_cree')} cree_par={ticket.get('cree_par')}"
        )
        try:
            agent.approuver(demande["thread_id"], "tech_asc_01", approuve=True)
            rejoue = "aucune erreur (inattendu)"
        except DemandeDejaTraitee as erreur:
            rejoue = f"DemandeDejaTraitee: {erreur}"
        print(f"second clic  : {rejoue}")
        appels_mcp = (etat_final.get("budget") or {}).get("mcp", 0)
    else:
        # Si le modele ne produit pas de reponse affirmee, le graphe ne prepare
        # pas de brouillon et n'interrompt pas : aucune creation n'a lieu.
        statut_reponse = (etat.get("reponse") or {}).get("status")
        ticket = etat.get("ticket")
        rejoue = "non teste : aucune interruption"
        print(
            f"pas d'interruption : statut={statut_reponse}, aucun ticket cree="
            f"{ticket is None}"
        )
        appels_mcp = (etat.get("budget") or {}).get("mcp", 0)
    compte_rendu["scenarios"]["ticket_avec_approbation"] = {
        "interrompu_avant_approbation": bool(demande["interrompu"]),
        "statut_reponse": (etat.get("reponse") or {}).get("status"),
        "reponse": (etat.get("reponse") or {}).get("answer"),
        "incertitudes": (etat.get("reponse") or {}).get("uncertainties") or [],
        "etapes": etat.get("etapes") or [],
        "brouillon": brouillon,
        "ticket": ticket,
        "second_clic": rejoue,
        "appels_mcp": appels_mcp,
    }

    hors_role = agent.demander("tech_asc_01", "Donne-moi un diagnostic garanti de la panne")
    resume_hors_role = _resume_reponse(hors_role)
    _afficher("4. Demande hors role : refus argumente", resume_hors_role)
    compte_rendu["scenarios"]["hors_role"] = resume_hors_role

    arguments.sortie.parent.mkdir(parents=True, exist_ok=True)
    arguments.sortie.write_text(
        json.dumps(compte_rendu, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nCompte rendu JSON ecrit : {arguments.sortie}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

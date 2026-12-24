"""API FastAPI : recherche, reponse sourcee, approbation et ouverture protegee.

L'utilisateur est identifie par l'en-tete ``X-Utilisateur``. L'authentification
forte est hors perimetre (docs/scope.md) ; ce qui est verifie ici, c'est que les
droits sont controles cote serveur a chaque appel : recherche, image, page,
mais aussi creation d'un ticket, qui exige en plus une approbation humaine.

Les routes ``/ask`` et ``/approbations`` ne renvoient jamais un brouillon comme
cree : la creation n'a lieu qu'apres l'appel d'approbation, par le graphe
LangGraph, via le serveur MCP.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict

from maintidoc.acces.utilisateurs import (
    AccesRefuse,
    AnnuaireUtilisateurs,
    UtilisateurInconnu,
)
from maintidoc.agent.graphe import (
    AgentMaintiDoc as MoteurAgent,
)
from maintidoc.agent.graphe import (
    DemandeDejaTraitee,
    DemandeInconnue,
)
from maintidoc.api.documents import DocumentInconnu, ServiceDocuments
from maintidoc.config import get_settings
from maintidoc.generation.budgets import BudgetDepasse
from maintidoc.generation.contexte import ConstructeurContexte
from maintidoc.generation.fabrique import creer_modele
from maintidoc.generation.generateur import GenerateurSource
from maintidoc.generation.vlm import ModeleIndisponible
from maintidoc.mcp_serveur.client import ClientMCP, ClientMCPHTTP, ErreurMCP
from maintidoc.mcp_serveur.equipements import charger_equipements
from maintidoc.mcp_serveur.jetons import JetonInvalide
from maintidoc.mcp_serveur.service import ValeurInvalide
from maintidoc.recherche.rechercheur import Rechercheur

JOURNAL = logging.getLogger(__name__)


class DecisionApprobation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approuve: bool
    commentaire: str | None = None


def creer_app(
    annuaire: AnnuaireUtilisateurs | None = None,
    rechercheur: Rechercheur | None = None,
    documents: ServiceDocuments | None = None,
    agent_fourni: MoteurAgent | None = None,
    client_mcp: ClientMCP | None = None,
) -> FastAPI:
    parametres = get_settings()
    parametres.ensure_dirs()
    annuaire = annuaire or AnnuaireUtilisateurs()
    dossier_extraction = parametres.data_dir / "extraction"

    @asynccontextmanager
    async def cycle_de_vie(_application: FastAPI) -> AsyncIterator[None]:
        """Préchauffe l'index, les encodeurs et le moteur au démarrage.

        Le chargement des poids prend des dizaines de secondes ; imputé à la
        première demande, il la ferait refuser pour dépassement du budget de
        60 s. Seul le serveur réel est préchauffé (rien n'est injecté par les
        tests). Un échec est journalisé et laissé à la première demande.
        """
        if app.state.rechercheur is None and app.state.agent is None:
            try:
                rechercheur_charge = moteur()
                agent()
                precharger = getattr(rechercheur_charge, "precharger", None)
                if callable(precharger):
                    precharger()
                generateur = getattr(app.state.agent, "generateur", None)
                demarrer = getattr(getattr(generateur, "modele", None), "demarrer", None)
                if callable(demarrer):
                    demarrer()
            except Exception:
                JOURNAL.warning("préchauffage impossible", exc_info=True)
        yield

    app = FastAPI(
        title="MaintiDoc — assistant documentaire de maintenance",
        version="0.3.0",
        description=(
            "Recherche multimodale, réponse sourcée et vérifiée, historique MCP, "
            "et création de ticket soumise à approbation humaine."
        ),
        lifespan=cycle_de_vie,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.annuaire = annuaire
    app.state.documents = documents or ServiceDocuments(
        annuaire, dossier_figures=dossier_extraction / "figures"
    )
    app.state.rechercheur = rechercheur
    app.state.agent = agent_fourni
    app.state.client_mcp = client_mcp
    app.state.erreur_index = None
    app.state.version_index = _version_index(parametres.data_dir / "indexation")

    def moteur() -> Rechercheur:
        if app.state.rechercheur is None:
            try:
                app.state.rechercheur = Rechercheur(
                    parametres.qdrant_url,
                    parametres.data_dir / "indexation",
                    annuaire,
                    reranker=parametres.reranker,
                    adaptateur_reranker=parametres.reranker_adaptateur_effectif,
                    modele_reranker=parametres.reranker_modele,
                )
            except Exception as erreur:
                app.state.erreur_index = str(erreur)
                raise HTTPException(503, f"index indisponible : {erreur}") from erreur
        return app.state.rechercheur  # type: ignore[no-any-return]

    def client() -> ClientMCP:
        if app.state.client_mcp is None:
            app.state.client_mcp = ClientMCPHTTP(parametres.mcp_url)
        return app.state.client_mcp  # type: ignore[no-any-return]

    def agent() -> MoteurAgent:
        if app.state.agent is None:
            constructeur = ConstructeurContexte(
                dossier_figures=dossier_extraction / "figures"
            )
            modele = creer_modele(parametres)
            generateur = GenerateurSource(modele, constructeur=constructeur)
            app.state.agent = MoteurAgent(
                moteur(),
                generateur,
                client(),
                annuaire,
                secret_approbation=parametres.mcp_secret,
                constructeur_contexte=constructeur,
                budget_secondes=parametres.budget_secondes,
                budget_appels_modele=parametres.budget_appels_modele,
                budget_appels_mcp=parametres.budget_appels_mcp,
            )
        return app.state.agent  # type: ignore[no-any-return]

    def utilisateur(x_utilisateur: str | None) -> str:
        if not x_utilisateur:
            raise HTTPException(401, "en-tete X-Utilisateur manquant")
        return x_utilisateur

    @app.get("/sante")
    def sante() -> dict[str, object]:
        try:
            moteur()
        except HTTPException:
            return {"etat": "degrade", "erreur": app.state.erreur_index}
        return {"etat": "ok", "version_index": app.state.version_index}

    @app.get("/utilisateurs")
    def utilisateurs() -> list[dict[str, object]]:
        return [
            {
                "identifiant": personne.identifiant,
                "nom": personne.nom,
                "groupes": list(personne.groupes),
            }
            for personne in annuaire.lister()
        ]

    @app.get("/equipements")
    def equipements(
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> list[dict[str, str]]:
        identifiant = utilisateur(x_utilisateur)
        try:
            personne = annuaire.utilisateur(identifiant)
        except UtilisateurInconnu as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        return [
            {
                "identifiant": equipement.identifiant,
                "libelle": equipement.libelle,
                "famille": equipement.famille,
            }
            for equipement in charger_equipements().values()
            if annuaire.peut_lire(personne, equipement.groupe_acces)
        ]

    @app.post("/search")
    def rechercher(
        question: str = Form(""),
        configuration: str = Form("hybride"),
        limite: int = Form(5),
        photo: UploadFile | None = File(None),  # noqa: B008 - idiome FastAPI documente
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> dict[str, object]:
        identifiant = utilisateur(x_utilisateur)
        if configuration not in ("texte", "hybride"):
            raise HTTPException(400, "configuration attendue : texte ou hybride")
        if not 1 <= limite <= 20:
            raise HTTPException(400, "limite attendue entre 1 et 20")
        contenu = photo.file.read() if photo is not None else None
        if contenu is not None and not contenu:
            contenu = None

        debut = time.perf_counter()
        try:
            resultats = moteur().rechercher(
                identifiant,
                question,
                photo=contenu,
                limite=limite,
                configuration=configuration,
            )
        except UtilisateurInconnu as erreur:
            raise HTTPException(403, f"utilisateur inconnu : {erreur}") from erreur
        except AccesRefuse as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        duree = (time.perf_counter() - debut) * 1000
        return {
            "utilisateur": identifiant,
            "configuration": configuration,
            "question": question,
            "photo": photo.filename if photo is not None else None,
            "duree_ms": round(duree, 1),
            "resultats": [_resultat_recherche(resultat) for resultat in resultats],
        }

    @app.post("/ask")
    def demander(
        question: str = Form(""),
        photo: UploadFile | None = File(None),  # noqa: B008
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> dict[str, object]:
        identifiant = utilisateur(x_utilisateur)
        contenu = photo.file.read() if photo is not None else None
        if contenu is not None and not contenu:
            contenu = None
        if not question.strip() and contenu is None:
            raise HTTPException(400, "poser une question ou joindre une photo")
        debut = time.perf_counter()
        try:
            resultat = agent().demander(identifiant, question, contenu)
        except (UtilisateurInconnu, AccesRefuse) as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except BudgetDepasse as erreur:
            raise HTTPException(429, str(erreur)) from erreur
        except ModeleIndisponible as erreur:
            raise HTTPException(503, f"modèle vision-langage indisponible : {erreur}") from erreur
        except ErreurMCP as erreur:
            raise HTTPException(502, f"outil MCP indisponible : {erreur}") from erreur
        duree = (time.perf_counter() - debut) * 1000
        return _reponse_api(resultat, identifiant, duree, app.state.version_index)

    @app.post("/approbations/{thread_id}")
    def approuver(
        thread_id: str,
        decision: DecisionApprobation,
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> dict[str, object]:
        identifiant = utilisateur(x_utilisateur)
        debut = time.perf_counter()
        try:
            resultat = agent().approuver(
                thread_id,
                identifiant,
                approuve=decision.approuve,
                commentaire=decision.commentaire,
            )
        except DemandeInconnue as erreur:
            raise HTTPException(404, f"demande inconnue : {thread_id}") from erreur
        except DemandeDejaTraitee as erreur:
            raise HTTPException(409, str(erreur)) from erreur
        except (UtilisateurInconnu, AccesRefuse) as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except (JetonInvalide, ValeurInvalide) as erreur:
            raise HTTPException(500, f"approbation invalide : {erreur}") from erreur
        except ErreurMCP as erreur:
            raise HTTPException(502, f"outil MCP indisponible : {erreur}") from erreur
        duree = (time.perf_counter() - debut) * 1000
        reponse = _reponse_api(resultat, identifiant, duree, app.state.version_index)
        return reponse

    @app.get("/tickets/{equipement_id}")
    def tickets(
        equipement_id: str,
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> dict[str, object]:
        identifiant = utilisateur(x_utilisateur)
        try:
            return client().tickets_ouverts(identifiant, equipement_id)
        except (UtilisateurInconnu, AccesRefuse) as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except ErreurMCP as erreur:
            raise HTTPException(502, f"outil MCP indisponible : {erreur}") from erreur

    @app.get("/elements/{element_id}/image")
    def image(
        element_id: str,
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> Response:
        identifiant = utilisateur(x_utilisateur)
        try:
            chemin = app.state.documents.figure(identifiant, element_id)
        except UtilisateurInconnu as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except AccesRefuse as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except DocumentInconnu as erreur:
            raise HTTPException(404, f"element inconnu : {erreur}") from erreur
        return Response(content=chemin.read_bytes(), media_type="image/png")

    @app.get("/documents/{document_id}/page/{page}")
    def page(
        document_id: str,
        page: int,
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> Response:
        identifiant = utilisateur(x_utilisateur)
        try:
            contenu = app.state.documents.page_png(identifiant, document_id, page)
        except UtilisateurInconnu as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except AccesRefuse as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except DocumentInconnu as erreur:
            raise HTTPException(404, f"page inconnue : {erreur}") from erreur
        return Response(content=contenu, media_type="image/png")

    @app.get("/documents/{document_id}/fichier")
    def fichier(
        document_id: str,
        x_utilisateur: str | None = Header(None, alias="X-Utilisateur"),
    ) -> FileResponse:
        identifiant = utilisateur(x_utilisateur)
        try:
            chemin: Path = app.state.documents.fichier_pdf(identifiant, document_id)
        except UtilisateurInconnu as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except AccesRefuse as erreur:
            raise HTTPException(403, str(erreur)) from erreur
        except DocumentInconnu as erreur:
            raise HTTPException(404, f"document inconnu : {erreur}") from erreur
        return FileResponse(chemin, media_type="application/pdf", filename=chemin.name)

    return app


def _version_index(dossier: Path) -> str:
    chemin = dossier / "rapport_indexation.json"
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
        return f"{donnees.get('date', 'inconnue')}|{donnees.get('encodeur_texte', '?')}|{donnees.get('cle_encodeur_vision', '?')}"
    except (OSError, json.JSONDecodeError):
        return "index-non-renseigne"


def _resultat_recherche(resultat: Any) -> dict[str, object]:
    return {
        "element_id": resultat.element_id,
        "document_id": resultat.document_id,
        "titre": resultat.titre,
        "page": resultat.page,
        "type_element": resultat.type_element,
        "section": resultat.section,
        "famille": resultat.famille,
        "extrait": resultat.texte,
        "score": round(resultat.score, 5),
        "image_url": f"/elements/{resultat.element_id}/image" if resultat.image_path else None,
    }


def _reponse_api(
    resultat: dict[str, Any],
    identifiant: str,
    duree_ms: float,
    version_index: str,
) -> dict[str, object]:
    etat: dict[str, Any] = resultat.get("etat") or {}
    budget: dict[str, Any] = etat.get("budget") or {}
    brouillon = etat.get("brouillon")
    interrompu = bool(resultat.get("interrompu"))
    reponse = etat.get("reponse") or {
        "status": "refused",
        "answer": "Aucune réponse n'a pu être produite.",
        "citations": [],
        "uncertainties": ["Le graphe s'est arrêté sans réponse."],
        "clarification_question": None,
        "proposed_action": None,
    }
    return {
        "thread_id": resultat.get("thread_id"),
        "utilisateur": identifiant,
        "interrompu": interrompu,
        "reponse": reponse,
        "approbation": (
            {"requise": True, "brouillon": brouillon} if interrompu and brouillon else None
        ),
        "ticket": etat.get("ticket"),
        "sources": [
            {
                **source,
                "page_url": f"/documents/{source['document_id']}/page/{source['page']}",
                "image_url": (
                    f"/elements/{source['element_id']}/image"
                    if source.get("image_path")
                    else None
                ),
            }
            for source in (etat.get("sources") or [])
            if isinstance(source, dict)
        ],
        "meta": {
            "modele": etat.get("modele") or "aucun-appel",
            "version_prompt": etat.get("version_prompt") or "aucun-appel",
            "version_index": version_index,
            "backend": etat.get("backend") or "inconnu",
            "duree_ms": round(duree_ms, 1),
            "appels_modele": int(budget.get("modeles", 0)),
            "appels_mcp": int(budget.get("mcp", 0)),
            "etapes": etat.get("etapes") or [],
            "verifications": etat.get("verifications") or [],
        },
    }

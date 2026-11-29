"""API FastAPI : recherche multimodale et acces protege aux documents.

L'utilisateur est identifie par l'en-tete ``X-Utilisateur``. Il n'y a pas de
mot de passe : l'authentification est hors perimetre (docs/scope.md). Le point
important n'est pas la maniere dont l'identite est affirmee, c'est que les
droits soient verifies cote serveur a chaque appel, jamais dans l'interface.
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response

from maintidoc.acces.utilisateurs import (
    AccesRefuse,
    AnnuaireUtilisateurs,
    UtilisateurInconnu,
)
from maintidoc.api.documents import DocumentInconnu, ServiceDocuments
from maintidoc.config import get_settings
from maintidoc.recherche.rechercheur import Rechercheur


def creer_app(
    annuaire: AnnuaireUtilisateurs | None = None,
    rechercheur: Rechercheur | None = None,
    documents: ServiceDocuments | None = None,
) -> FastAPI:
    parametres = get_settings()
    parametres.ensure_dirs()
    annuaire = annuaire or AnnuaireUtilisateurs()
    dossier_extraction = parametres.data_dir / "extraction"

    app = FastAPI(
        title="MaintiDoc — recherche documentaire",
        version="0.2.0",
        description="Recherche texte, image et photo avec filtrage d'acces.",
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
    app.state.erreur_index = None

    def moteur() -> Rechercheur:
        if app.state.rechercheur is None:
            try:
                app.state.rechercheur = Rechercheur(
                    parametres.qdrant_url, parametres.data_dir / "indexation", annuaire
                )
            except Exception as erreur:
                app.state.erreur_index = str(erreur)
                raise HTTPException(503, f"index indisponible : {erreur}") from erreur
        return app.state.rechercheur  # type: ignore[no-any-return]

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
        return {"etat": "ok"}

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
            "resultats": [
                {
                    "element_id": resultat.element_id,
                    "document_id": resultat.document_id,
                    "titre": resultat.titre,
                    "page": resultat.page,
                    "type_element": resultat.type_element,
                    "section": resultat.section,
                    "famille": resultat.famille,
                    "extrait": resultat.texte,
                    "score": round(resultat.score, 5),
                    "image_url": (
                        f"/elements/{resultat.element_id}/image" if resultat.image_path else None
                    ),
                }
                for resultat in resultats
            ],
        }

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

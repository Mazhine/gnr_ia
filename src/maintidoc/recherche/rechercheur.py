"""Recherche multimodale avec filtrage d'acces.

La chaine est volontairement explicite : deux listes texte (dense et BM25), puis
au plus trois listes image (texte -> image, texte -> legende, photo -> image).
Chaque liste est produite avec le meme filtre Qdrant, construit a partir des
droits de l'utilisateur. La fusion RRF ne voit donc jamais un element interdit.

Une liste vide n'est pas une erreur : c'est le resultat normal d'un utilisateur
sans droit ou d'une question hors corpus. L'API la traduit en reponse vide ou
en refus explicite selon le cas.
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path

from qdrant_client import models

from maintidoc.acces.filtres import filtre_groupes
from maintidoc.acces.utilisateurs import AnnuaireUtilisateurs
from maintidoc.indexation import qdrant as depot
from maintidoc.indexation.modeles import EncodeurTexte, EncodeurVision, creer_encodeur_vision
from maintidoc.indexation.sparse import ModeleBM25, jetons
from maintidoc.recherche.fusion import Resultat, fusion_rrf

CONFIGURATIONS = ("texte", "hybride")
PROFONDEUR_LISTE = 20
# Les listes image sont utiles pour retrouver une figure, mais elles polluent
# une question purement textuelle : une legende qui reprend un mot de la
# question peut passer devant le passage attendu. Le poids reduit leur
# influence sans les supprimer. Il est fixe une fois, pas regle par question.
POIDS_LISTES_IMAGES = 0.5


class IndexAbsent(RuntimeError):
    """Les collections ou le modele BM25 ne sont pas disponibles."""


class Rechercheur:
    def __init__(
        self,
        qdrant_url: str,
        dossier_indexation: Path,
        annuaire: AnnuaireUtilisateurs | None = None,
        encodeur_vision: str | None = None,
        appareil: str = "cuda",
    ) -> None:
        self._annuaire = annuaire or AnnuaireUtilisateurs()
        self._cnx = depot.client(qdrant_url)
        self._dossier = dossier_indexation
        self._appareil = appareil

        chemin_bm25 = dossier_indexation / "bm25.json"
        if not chemin_bm25.is_file():
            raise IndexAbsent(f"modele BM25 absent : {chemin_bm25}")
        try:
            self._bm25 = ModeleBM25.depuis_dict(
                json.loads(chemin_bm25.read_text(encoding="utf-8"))
            )
        except ValueError as erreur:
            raise IndexAbsent(str(erreur)) from erreur

        chemin_rapport = dossier_indexation / "rapport_indexation.json"
        if chemin_rapport.is_file():
            rapport = json.loads(chemin_rapport.read_text(encoding="utf-8"))
            self._cle_vision = encodeur_vision or str(rapport.get("cle_encodeur_vision", "siglip2"))
        else:
            self._cle_vision = encodeur_vision or "siglip2"

        if not self._cnx.collection_exists(depot.COLLECTION_TEXTE):
            raise IndexAbsent(f"collection absente : {depot.COLLECTION_TEXTE}")

        self._texte = EncodeurTexte(appareil)
        self._vision: EncodeurVision | None = None
        # L'API est servie par plusieurs threads : un seul encodage a la fois
        # evite deux allocations CUDA concurrentes sur 8 Go.
        self._verrou = threading.Lock()

    @property
    def encodeur_vision(self) -> EncodeurVision:
        if self._vision is None:
            self._vision = creer_encodeur_vision(self._cle_vision, appareil=self._appareil)
        return self._vision

    def precharger(self) -> None:
        """Charge les encodeurs texte et vision hors d'une demande.

        Le chargement initial des poids prend des dizaines de secondes. Le
        faire au demarrage evite que la premiere question, chronometree sur
        un budget de 60 s, soit refusee pour depassement.
        """
        with self._verrou:
            self._texte.encoder([" "])
            self.encodeur_vision.preparer()

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
    ) -> list[Resultat]:
        if configuration not in CONFIGURATIONS:
            raise ValueError(f"configuration inconnue : {configuration}")
        if not question.strip() and photo is None:
            return []

        utilisateur = self._annuaire.utilisateur(identifiant)
        groupes = self._annuaire.groupes_de_documents_autorises(utilisateur)
        filtre = filtre_groupes(groupes)

        with self._verrou:
            listes = self._listes_texte(question, filtre)
            poids = [1.0] * len(listes)
            if configuration == "hybride":
                listes_images = self._listes_images(question, photo, filtre)
                listes.extend(listes_images)
                poids.extend([POIDS_LISTES_IMAGES] * len(listes_images))
            fusion = fusion_rrf(listes, poids=poids)
        return fusion[:limite]

    def _listes_texte(self, question: str, filtre: models.Filter) -> list[list[Resultat]]:
        vecteur = self._texte.encoder([question])[0]
        dense = self._cnx.query_points(
            depot.COLLECTION_TEXTE,
            query=vecteur.tolist(),
            using=depot.VECTEUR_DENSE,
            query_filter=filtre,
            limit=PROFONDEUR_LISTE,
            with_payload=True,
        ).points
        indices, valeurs = self._bm25.vecteur_requete(
            jetons(question, vocabulaire=self._bm25.idf)
        )
        listes = [_convertir(dense)]
        if indices:
            sparse = self._cnx.query_points(
                depot.COLLECTION_TEXTE,
                query=models.SparseVector(indices=indices, values=valeurs),
                using=depot.VECTEUR_SPARSE,
                query_filter=filtre,
                limit=PROFONDEUR_LISTE,
                with_payload=True,
            ).points
            listes.append(_convertir(sparse))
        return listes

    def _listes_images(
        self, question: str, photo: bytes | None, filtre: models.Filter
    ) -> list[list[Resultat]]:
        if not self._cnx.collection_exists(depot.COLLECTION_IMAGES):
            return []
        listes: list[list[Resultat]] = []
        vecteur_texte = self.encodeur_vision.encoder_textes([question])[0]
        for vecteur_nom in (depot.VECTEUR_IMAGE, depot.VECTEUR_LEGENDE):
            points = self._cnx.query_points(
                depot.COLLECTION_IMAGES,
                query=vecteur_texte.tolist(),
                using=vecteur_nom,
                query_filter=filtre,
                limit=PROFONDEUR_LISTE,
                with_payload=True,
            ).points
            listes.append(_convertir(points))

        if photo is not None:
            listes.append(self._chercher_photo(photo, filtre))
        return listes

    def _chercher_photo(self, photo: bytes, filtre: models.Filter) -> list[Resultat]:
        # L'encodeur visuel attend un chemin : la photo de requete est ecrite
        # dans le cache, puis supprimee. Aucun fichier utilisateur n'est
        # conserve au-dela de la requete.
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as flux:
            flux.write(photo)
            chemin = Path(flux.name)
        try:
            vecteur = self.encodeur_vision.encoder_images([chemin])[0]
            points = self._cnx.query_points(
                depot.COLLECTION_IMAGES,
                query=vecteur.tolist(),
                using=depot.VECTEUR_IMAGE,
                query_filter=filtre,
                limit=PROFONDEUR_LISTE,
                with_payload=True,
            ).points
            return _convertir(points)
        finally:
            chemin.unlink(missing_ok=True)


def _convertir(points: list[models.ScoredPoint]) -> list[Resultat]:
    return [
        Resultat.depuis_charge_utile(dict(point.payload or {}), float(point.score))
        for point in points
    ]

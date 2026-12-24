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
from maintidoc.recherche.reranker import MODES as MODES_RERANKER
from maintidoc.recherche.reranker import NOM_MODELE, Reranker

CONFIGURATIONS = ("texte", "hybride")
PROFONDEUR_LISTE = 20
# Les listes image sont utiles pour retrouver une figure, mais elles polluent
# une question purement textuelle : une legende qui reprend un mot de la
# question peut passer devant le passage attendu. Le poids reduit leur
# influence sans les supprimer. Il est fixe une fois, pas regle par question.
POIDS_LISTES_IMAGES = 0.5
# Nombre de candidats issus de la fusion RRF soumis au reranker. 50 couvre
# les rangs mines (5 a 50) et toute la profondeur utile pour une limite de 5.
PROFONDEUR_RERANKING = 50
PROFONDEUR_MINAGE = 50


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
        reranker: str = "aucun",
        adaptateur_reranker: Path | None = None,
        modele_reranker: str = NOM_MODELE,
    ) -> None:
        if reranker not in MODES_RERANKER:
            raise ValueError(f"mode de reranker inconnu : {reranker}")
        self._annuaire = annuaire or AnnuaireUtilisateurs()
        self._cnx = depot.client(qdrant_url)
        self._dossier = dossier_indexation
        self._appareil = appareil
        self._mode_reranker = reranker
        self._adaptateur_reranker = adaptateur_reranker
        self._modele_reranker = modele_reranker
        self._reranker: Reranker | None = None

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

    def liberer(self) -> None:
        """Libere les encodeurs et le reranker charges (fin de campagne)."""
        with self._verrou:
            self._texte.liberer()
            if self._vision is not None:
                self._vision.liberer()
                self._vision = None
            if self._reranker is not None:
                self._reranker.liberer()
                self._reranker = None

    @property
    def encodeur_vision(self) -> EncodeurVision:
        if self._vision is None:
            self._vision = creer_encodeur_vision(self._cle_vision, appareil=self._appareil)
        return self._vision

    @property
    def mode_reranker(self) -> str:
        return self._mode_reranker

    def _obtenir_reranker(self, mode: str) -> Reranker:
        """Charge le reranker demande, en liberant le precedent.

        On ne garde qu'un seul cross-encoder a la fois : basculer entre
        ``origine`` et ``adapte`` pendant l'evaluation ne doit pas empiler
        deux bases de 1,1 Go sur la carte.
        """
        if self._reranker is not None and self._reranker.mode == mode:
            return self._reranker
        if self._reranker is not None:
            self._reranker.liberer()
            self._reranker = None
        self._reranker = Reranker(
            mode=mode,
            adaptateur=self._adaptateur_reranker,
            modele=self._modele_reranker,
            appareil=self._appareil,
        )
        return self._reranker

    def precharger(self) -> None:
        """Charge les encodeurs (et le reranker actif) hors d'une demande.

        Le chargement initial des poids prend des dizaines de secondes. Le
        faire au demarrage evite que la premiere question, chronometree sur
        un budget de 60 s, soit refusee pour depassement.
        """
        with self._verrou:
            self._texte.encoder([" "])
            self.encodeur_vision.preparer()
            if self._mode_reranker != "aucun":
                self._obtenir_reranker(self._mode_reranker)._charger()

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
        *,
        mode_reranker: str | None = None,
    ) -> list[Resultat]:
        if configuration not in CONFIGURATIONS:
            raise ValueError(f"configuration inconnue : {configuration}")
        mode = self._mode_reranker if mode_reranker is None else mode_reranker
        if mode not in MODES_RERANKER:
            raise ValueError(f"mode de reranker inconnu : {mode}")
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
            if mode != "aucun" and question.strip():
                candidats = fusion[:PROFONDEUR_RERANKING]
                fusion = self._obtenir_reranker(mode).reclasser(question, candidats)
        return fusion[:limite]

    def rechercher_pour_minage(
        self,
        question: str,
        documents: set[str],
        profondeur: int = PROFONDEUR_MINAGE,
    ) -> list[Resultat]:
        """Recherche hybride texte restreinte a un ensemble de documents.

        Reserve a la construction hors ligne du jeu de paires : les negatifs
        d'un ensemble ne doivent jamais provenir d'un autre ensemble. La
        recherche est la meme que celle de production (dense BGE-M3 + BM25,
        fusion RRF, sans listes image ni reranker) mais filtree sur les seuls
        documents de l'ensemble et montee a ``profondeur`` resultats.
        """
        if not question.strip() or not documents:
            return []
        filtre = models.Filter(
            must=[
                models.FieldCondition(
                    key="document_id",
                    match=models.MatchAny(any=sorted(documents)),
                )
            ]
        )
        with self._verrou:
            listes = self._listes_texte(question, filtre, profondeur=profondeur)
            return fusion_rrf(listes)[:profondeur]

    def _listes_texte(
        self,
        question: str,
        filtre: models.Filter,
        profondeur: int = PROFONDEUR_LISTE,
    ) -> list[list[Resultat]]:
        vecteur = self._texte.encoder([question])[0]
        dense = self._cnx.query_points(
            depot.COLLECTION_TEXTE,
            query=vecteur.tolist(),
            using=depot.VECTEUR_DENSE,
            query_filter=filtre,
            limit=profondeur,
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
                limit=profondeur,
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

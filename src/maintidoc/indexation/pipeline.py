"""Construction des deux index Qdrant a partir des elements extraits.

L'index texte contient tous les elements, figures comprises : une legende
explicite (« chaine de securite : les contacts sont en serie ») est souvent plus
discriminante qu'un vecteur visuel, et elle permet a la configuration « texte
seul » de retrouver une figure. L'index image ne contient que les figures.

Les deux index sont independants : on peut reconstruire l'un sans l'autre, et
la comparaison d'evaluation porte sur des listes reellement separees.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from qdrant_client import models

from maintidoc.indexation import qdrant as depot
from maintidoc.indexation.modeles import EncodeurTexte, creer_encodeur_vision
from maintidoc.indexation.sparse import ModeleBM25, jetons
from maintidoc.ingestion.stockage import lire_elements

NOM_MODELE_BM25 = "bm25.json"
NOM_RAPPORT = "rapport_indexation.json"


@dataclass(frozen=True)
class RapportIndexation:
    collection_texte: int
    collection_images: int
    dimension_texte: int
    dimension_vision: int
    encodeur_texte: str
    encodeur_vision: str
    cle_encodeur_vision: str
    duree_texte_s: float
    duree_images_s: float
    taille_vocabulaire: int
    date: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    @property
    def duree_totale_s(self) -> float:
        return self.duree_texte_s + self.duree_images_s

    def en_dict(self) -> dict[str, object]:
        return {
            "collection_texte": self.collection_texte,
            "collection_images": self.collection_images,
            "dimension_texte": self.dimension_texte,
            "dimension_vision": self.dimension_vision,
            "encodeur_texte": self.encodeur_texte,
            "encodeur_vision": self.encodeur_vision,
            "cle_encodeur_vision": self.cle_encodeur_vision,
            "duree_texte_s": round(self.duree_texte_s, 2),
            "duree_images_s": round(self.duree_images_s, 2),
            "duree_totale_s": round(self.duree_totale_s, 2),
            "taille_vocabulaire": self.taille_vocabulaire,
            "date": self.date,
        }


def construire_index(
    dossier_extraction: Path,
    dossier_indexation: Path,
    qdrant_url: str,
    encodeur_vision: str = "siglip2",
    verbeux: bool = True,
) -> RapportIndexation:
    elements = lire_elements(dossier_extraction / "elements.jsonl")
    if not elements:
        raise RuntimeError("aucun element a indexer : relancer l'ingestion")
    dossier_indexation.mkdir(parents=True, exist_ok=True)
    figures = dossier_extraction / "figures"
    cnx = depot.client(qdrant_url)

    encodeur = EncodeurTexte()
    tokens_base = [jetons(element.texte_indexe) for element in elements]
    vocabulaire_reference = {token for document in tokens_base for token in document}
    tokens_documents = [
        jetons(element.texte_indexe, vocabulaire=vocabulaire_reference)
        for element in elements
    ]
    vocabulaire = ModeleBM25.entrainer(tokens_documents)
    (dossier_indexation / NOM_MODELE_BM25).write_text(
        json.dumps(vocabulaire.en_dict(), ensure_ascii=False) + "\n", encoding="utf-8"
    )

    if verbeux:
        print(f"== index texte : {len(elements)} elements, {len(vocabulaire.idf)} tokens")
    debut = time.perf_counter()
    depot.recreer_collection_texte(cnx, encodeur.dimension)
    vecteurs = encodeur.encoder([element.texte_indexe for element in elements])
    points_texte: list[models.PointStruct] = []
    for element, vecteur, tokens_document in zip(
        elements, vecteurs, tokens_documents, strict=True
    ):
        indices, valeurs = vocabulaire.vecteur_document(
            tokens_document,
            jetons(element.titre_document, vocabulaire=vocabulaire_reference),
        )
        points_texte.append(
            models.PointStruct(
                id=element.point_id,
                vector={
                    depot.VECTEUR_DENSE: vecteur.tolist(),
                    depot.VECTEUR_SPARSE: models.SparseVector(indices=indices, values=valeurs),
                },
                payload=element.en_charge_utile(),
            )
        )
    depot.ecrire_points(cnx, depot.COLLECTION_TEXTE, points_texte)
    duree_texte = time.perf_counter() - debut
    encodeur.liberer()

    figures_elements = [element for element in elements if element.type_element == "figure"]
    if verbeux:
        print(f"== index image : {len(figures_elements)} figures ({encodeur_vision})")
    debut = time.perf_counter()
    modele_vision = creer_encodeur_vision(encodeur_vision)
    chemins = [figures / str(element.image_path) for element in figures_elements]
    manquantes = [str(chemin) for chemin in chemins if not chemin.is_file()]
    if manquantes:
        raise FileNotFoundError(f"figures absentes : {manquantes[:3]}")
    vecteurs_images = modele_vision.encoder_images(chemins)
    vecteurs_legendes = modele_vision.encoder_textes(
        [element.texte for element in figures_elements]
    )
    depot.recreer_collection_images(cnx, modele_vision.dimension)
    points_images: list[models.PointStruct] = []
    for element, vecteur_image, vecteur_legende in zip(
        figures_elements, vecteurs_images, vecteurs_legendes, strict=True
    ):
        points_images.append(
            models.PointStruct(
                id=element.point_id,
                vector={
                    depot.VECTEUR_IMAGE: np.asarray(vecteur_image).tolist(),
                    depot.VECTEUR_LEGENDE: np.asarray(vecteur_legende).tolist(),
                },
                payload=element.en_charge_utile(),
            )
        )
    depot.ecrire_points(cnx, depot.COLLECTION_IMAGES, points_images)
    duree_images = time.perf_counter() - debut
    modele_vision.liberer()

    rapport = RapportIndexation(
        collection_texte=depot.compter(cnx, depot.COLLECTION_TEXTE),
        collection_images=depot.compter(cnx, depot.COLLECTION_IMAGES),
        dimension_texte=encodeur.dimension,
        dimension_vision=modele_vision.dimension,
        encodeur_texte=encodeur.nom,
        encodeur_vision=modele_vision.nom,
        cle_encodeur_vision=encodeur_vision,
        duree_texte_s=duree_texte,
        duree_images_s=duree_images,
        taille_vocabulaire=len(vocabulaire.idf),
    )
    (dossier_indexation / NOM_RAPPORT).write_text(
        json.dumps(rapport.en_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return rapport

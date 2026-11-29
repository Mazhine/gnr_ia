"""Acces Qdrant : collections, ecriture et lecture de bas niveau.

Les noms de collections et de vecteurs sont ici, pas disperses : un changement
de schema doit casser a un seul endroit.
"""

from __future__ import annotations

from collections.abc import Iterable

from qdrant_client import QdrantClient, models

COLLECTION_TEXTE = "maintidoc_texte"
COLLECTION_IMAGES = "maintidoc_images"

VECTEUR_DENSE = "dense"
VECTEUR_SPARSE = "sparse"
VECTEUR_IMAGE = "image"
VECTEUR_LEGENDE = "legende"

# Distance cosinus : les deux encodeurs normalisent leurs vecteurs, donc le
# produit scalaire suffirait, mais Qdrant garde la normalisation coherente si un
# modele oublie de le faire.
DISTANCE = models.Distance.COSINE


def client(url: str) -> QdrantClient:
    return QdrantClient(url=url, timeout=30)


def recreer_collection_texte(cnx: QdrantClient, dimension: int) -> None:
    if cnx.collection_exists(COLLECTION_TEXTE):
        cnx.delete_collection(COLLECTION_TEXTE)
    cnx.create_collection(
        collection_name=COLLECTION_TEXTE,
        vectors_config={VECTEUR_DENSE: models.VectorParams(size=dimension, distance=DISTANCE)},
        sparse_vectors_config={VECTEUR_SPARSE: models.SparseVectorParams()},
    )
    # L'index sur les groupes rend le filtre d'acces utilisable sans parcours
    # complet ; Qdrant le recommande des que la collection depasse quelques
    # milliers de points.
    cnx.create_payload_index(COLLECTION_TEXTE, "groupes_acces", models.PayloadSchemaType.KEYWORD)
    cnx.create_payload_index(COLLECTION_TEXTE, "document_id", models.PayloadSchemaType.KEYWORD)


def recreer_collection_images(cnx: QdrantClient, dimension: int) -> None:
    if cnx.collection_exists(COLLECTION_IMAGES):
        cnx.delete_collection(COLLECTION_IMAGES)
    cnx.create_collection(
        collection_name=COLLECTION_IMAGES,
        vectors_config={
            VECTEUR_IMAGE: models.VectorParams(size=dimension, distance=DISTANCE),
            VECTEUR_LEGENDE: models.VectorParams(size=dimension, distance=DISTANCE),
        },
    )
    cnx.create_payload_index(COLLECTION_IMAGES, "groupes_acces", models.PayloadSchemaType.KEYWORD)
    cnx.create_payload_index(COLLECTION_IMAGES, "document_id", models.PayloadSchemaType.KEYWORD)


def compter(cnx: QdrantClient, collection: str) -> int:
    return int(cnx.count(collection_name=collection, exact=True).count)


def ecrire_points(cnx: QdrantClient, collection: str, points: Iterable[models.PointStruct]) -> int:
    """Ecrit par lots : un upsert unique de 300 points sature la memoire JSON."""
    lot: list[models.PointStruct] = []
    total = 0
    for point in points:
        lot.append(point)
        if len(lot) >= 64:
            cnx.upsert(collection_name=collection, points=lot, wait=True)
            total += len(lot)
            lot = []
    if lot:
        cnx.upsert(collection_name=collection, points=lot, wait=True)
        total += len(lot)
    return total

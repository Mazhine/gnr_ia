"""Modele d'un element recherchable, commun a l'ingestion et a l'indexation."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass

# Types d'elements autorises. Une valeur hors de cet ensemble est une erreur de
# programmation, pas une donnee : mieux vaut planter a l'ingestion qu'indexer
# un type que la recherche ne saura pas interpreter.
TYPES_ELEMENT = ("texte", "tableau", "figure", "page_ocr")


@dataclass(frozen=True)
class Element:
    """Unite indexee : un passage, un tableau, une figure ou une page OCRisee.

    Les metadonnees du document sont recopiees sur chaque element. C'est une
    denormalisation assumee : Qdrant ne fait pas de jointure, et le filtre
    d'acces doit pouvoir s'appliquer sans lire un second stockage.
    """

    element_id: str
    document_id: str
    titre_document: str
    page: int
    type_element: str
    section: str
    texte: str
    ordre: int
    famille: str
    equipements: tuple[str, ...]
    type_document: str
    version: str
    langue: str
    groupe_acces: str
    usage_test: str
    image_path: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    ocr: str | None = None
    ocr_confiance: float | None = None

    def __post_init__(self) -> None:
        if self.type_element not in TYPES_ELEMENT:
            raise ValueError(f"type d'element inconnu : {self.type_element}")
        if self.type_element == "figure" and not self.image_path:
            raise ValueError(f"figure sans image : {self.element_id}")

    @property
    def point_id(self) -> str:
        """Identifiant Qdrant stable, derivé de l'identifiant lisible.

        Qdrant n'accepte que des entiers ou des UUID comme identifiants de
        point. L'UUID v5 garde la propriete utile : reindexer deux fois le même
        element ecrase le même point au lieu de creer un doublon.
        """
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"maintidoc/{self.element_id}"))

    def en_charge_utile(self) -> dict[str, object]:
        """Charge utile Qdrant : tout ce qui sert a filtrer, citer et afficher."""
        charge: dict[str, object] = {
            "element_id": self.element_id,
            "document_id": self.document_id,
            "titre": self.titre_document,
            "page": self.page,
            "type_element": self.type_element,
            "section": self.section,
            "texte": self.texte,
            "famille": self.famille,
            "equipement_id": ", ".join(self.equipements),
            "equipements": list(self.equipements),
            "type_document": self.type_document,
            "version": self.version,
            "langue": self.langue,
            "groupes_acces": [self.groupe_acces],
            "usage_test": self.usage_test,
            "ordre": self.ordre,
        }
        if self.image_path:
            charge["image_path"] = self.image_path
        if self.bbox:
            charge["bbox"] = list(self.bbox)
        if self.ocr:
            charge["ocr"] = self.ocr
        if self.ocr_confiance is not None:
            charge["ocr_confiance"] = self.ocr_confiance
        return charge

    @property
    def texte_indexe(self) -> str:
        """Texte envoye a l'encodeur.

        Le titre et la section sont prefixes : un passage isole (« seuil fixe a
        15 mm ») ne dit pas de quel appareil il parle. Le prefixe replace le
        passage dans son contexte, sans modifier l'extrait affiche au
        technicien, qui reste le texte brut.
        """
        entete = " — ".join(partie for partie in (self.titre_document, self.section) if partie)
        return f"{entete}. {self.texte}" if entete else self.texte

    def en_dict(self) -> dict[str, object]:
        donnees = asdict(self)
        donnees["bbox"] = list(self.bbox) if self.bbox else None
        donnees["equipements"] = list(self.equipements)
        return donnees

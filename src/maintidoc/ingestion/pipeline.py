"""Orchestration de l'ingestion : inventaire -> elements -> JSONL + figures."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from maintidoc.ingestion.elements import Element
from maintidoc.ingestion.extraction import extraire_image_document, extraire_pdf
from maintidoc.ingestion.inventaire import DocumentInventorie, lire_inventaire
from maintidoc.ingestion.ocr import MoteurOCR, creer_moteur
from maintidoc.ingestion.stockage import ecrire_elements

# Nom des artefacts. Le dossier est hors du depot (voir .env.example) : les
# figures extraites pesent plus lourd que le corpus source et se regenerent.
NOM_ELEMENTS = "elements.jsonl"
NOM_FIGURES = "figures"
NOM_MANIFESTE = "manifeste.json"


@dataclass(frozen=True)
class RapportIngestion:
    nb_documents: int
    nb_elements: int
    par_type: dict[str, int]
    par_document: dict[str, int]
    duree_s: float
    moteur_ocr: str
    empreinte_inventaire: str
    date: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    def en_dict(self) -> dict[str, object]:
        return {
            "nb_documents": self.nb_documents,
            "nb_elements": self.nb_elements,
            "par_type": self.par_type,
            "par_document": self.par_document,
            "duree_s": round(self.duree_s, 2),
            "moteur_ocr": self.moteur_ocr,
            "empreinte_inventaire": self.empreinte_inventaire,
            "date": self.date,
        }


def empreinte_fichier(chemin: Path) -> str:
    return hashlib.sha256(chemin.read_bytes()).hexdigest()[:16]


def ingerer(
    racine_corpus: Path,
    dossier_extraction: Path,
    moteur_ocr: str = "easyocr",
    verbeux: bool = True,
) -> RapportIngestion:
    """Extrait tout le corpus et ecrit les artefacts d'ingestion.

    Idempotent : les figures sont reecrites a chaque execution. Un fichier
    orphelin (figure d'un element supprime) est plus dangereux qu'un fichier
    reecrit, car il reste servi par l'API sans que rien ne le reference.
    """
    debut = time.perf_counter()
    documents = lire_inventaire(racine_corpus)
    dossier_figures = dossier_extraction / NOM_FIGURES
    dossier_extraction.mkdir(parents=True, exist_ok=True)
    if dossier_figures.exists():
        shutil.rmtree(dossier_figures)
    dossier_figures.mkdir(parents=True)

    moteur: MoteurOCR | None = None
    if any(document.est_scanne for document in documents):
        moteur = creer_moteur(moteur_ocr)

    elements: list[Element] = []
    par_document: dict[str, int] = {}

    for index, document in enumerate(documents, start=1):
        elements_document = _ingerer_document(document, dossier_figures, moteur)
        if not elements_document:
            raise RuntimeError(f"aucun element extrait pour {document.document_id}")
        for element in elements_document:
            if element.document_id != document.document_id:
                raise RuntimeError(f"element attribue au mauvais document : {element.element_id}")
        elements.extend(elements_document)
        par_document[document.document_id] = len(elements_document)
        if verbeux:
            print(
                f"  [{index:>2}/{len(documents)}] {document.document_id:<26} "
                f"{len(elements_document):>3} elements",
                flush=True,
            )

    ecrire_elements(elements, dossier_extraction / NOM_ELEMENTS)

    par_type: dict[str, int] = {}
    for element in elements:
        par_type[element.type_element] = par_type.get(element.type_element, 0) + 1

    rapport = RapportIngestion(
        nb_documents=len(documents),
        nb_elements=len(elements),
        par_type=dict(sorted(par_type.items())),
        par_document=par_document,
        duree_s=time.perf_counter() - debut,
        moteur_ocr=moteur.nom if moteur else "aucun (pas de scan)",
        empreinte_inventaire=empreinte_fichier(racine_corpus / "inventaire.csv"),
    )
    (dossier_extraction / NOM_MANIFESTE).write_text(
        json.dumps(rapport.en_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return rapport


def _ingerer_document(
    document: DocumentInventorie, dossier_figures: Path, moteur: MoteurOCR | None
) -> list[Element]:
    if document.est_image:
        return [extraire_image_document(document, dossier_figures)]
    return extraire_pdf(document, dossier_figures, moteur.lire_page if moteur else None)

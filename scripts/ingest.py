"""Ingestion et indexation du corpus en une commande.

    python scripts/ingest.py --corpus corpus/

C'est le point d'entree demande par les consignes : un seul script relance
l'extraction, l'OCR, le decoupage, les metadonnees et les deux index Qdrant.
Les etapes sont separables pour le developpement (``--sans-index``), mais le
chemin par defaut fait tout.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maintidoc.config import PROJECT_ROOT, get_settings
from maintidoc.indexation.pipeline import construire_index
from maintidoc.infrastructure import archiver_ingestion, journaliser_indexation
from maintidoc.ingestion.pipeline import ingerer


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--corpus", type=Path, default=PROJECT_ROOT / "corpus")
    analyseur.add_argument("--ocr", default="easyocr", choices=("easyocr", "rapidocr"))
    analyseur.add_argument(
        "--encodeur-vision", default="siglip2", choices=("siglip2", "clip-multilingue")
    )
    analyseur.add_argument("--sans-index", action="store_true", help="extraction seulement")
    analyseur.add_argument("--sans-extraction", action="store_true", help="indexation seulement")
    analyseur.add_argument(
        "--sans-stockage", action="store_true", help="ne pas archiver dans MinIO ni journaliser"
    )
    analyseur.add_argument("--silencieux", action="store_true")
    arguments = analyseur.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parametres = get_settings()
    parametres.ensure_dirs()
    dossier_extraction = parametres.data_dir / "extraction"
    dossier_indexation = parametres.data_dir / "indexation"
    verbeux = not arguments.silencieux

    if arguments.sans_index and arguments.sans_extraction:
        print("rien a faire : --sans-index et --sans-extraction")
        return 2

    if not arguments.sans_extraction:
        print(f"== ingestion de {arguments.corpus}")
        rapport = ingerer(
            arguments.corpus.resolve(),
            dossier_extraction,
            moteur_ocr=arguments.ocr,
            verbeux=verbeux,
        )
        print(
            f"   {rapport.nb_documents} documents, {rapport.nb_elements} elements, "
            f"{rapport.par_type}, {rapport.duree_s:.1f}s, OCR={rapport.moteur_ocr}"
        )
        if not arguments.sans_stockage:
            manifeste = json.loads(
                (dossier_extraction / "manifeste.json").read_text(encoding="utf-8")
            )
            archiver_ingestion(parametres, dossier_extraction, manifeste, verbeux=verbeux)

    if not arguments.sans_index:
        print("== indexation Qdrant")
        index = construire_index(
            dossier_extraction,
            dossier_indexation,
            parametres.qdrant_url,
            encodeur_vision=arguments.encodeur_vision,
            verbeux=verbeux,
        )
        print(
            f"   texte={index.collection_texte} points, images={index.collection_images} points, "
            f"{index.duree_totale_s:.1f}s"
        )
        print(f"   modeles : {index.encodeur_texte} | {index.encodeur_vision}")
        if not arguments.sans_stockage:
            journaliser_indexation(parametres, index.en_dict(), verbeux=verbeux)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

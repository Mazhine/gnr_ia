"""Genere les photos de requete du jeu de test.

Les photos de requete ne sont pas des copies des images du corpus : ce sont des
perturbations deterministes (rotation, recadrage, flou leger, recompression
JPEG) decrites dans ``eval/photos_sources.csv``. Une recherche qui ne
reconnaitrait qu'un hachage exact de l'image ne peut donc pas reussir.

Le script est rejouable : les memes sources et les memes transformations
produisent les memes fichiers, ce qui rend l'evaluation reproductible.
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

from PIL import Image, ImageFilter

from maintidoc.config import PROJECT_ROOT

SOURCES = PROJECT_ROOT / "eval" / "photos_sources.csv"
SORTIE = PROJECT_ROOT / "eval" / "photos"


def transformer(source: Path, transformation: str) -> Image.Image:
    image = Image.open(source).convert("RGB")

    rotation = re.search(r"rotation_(-?\d+)deg", transformation)
    if rotation:
        image = image.rotate(float(rotation.group(1)), resample=Image.Resampling.BICUBIC)

    recadrage = re.search(r"crop_(\d+)pct", transformation)
    if recadrage:
        marge = int(recadrage.group(1)) / 100
    elif "recadrage_serre" in transformation:
        marge = 0.12
    else:
        marge = 0.0
    if marge:
        largeur, hauteur = image.size
        image = image.crop(
            (
                int(largeur * marge),
                int(hauteur * marge),
                int(largeur * (1 - marge)),
                int(hauteur * (1 - marge)),
            )
        )

    if "flou_leger" in transformation:
        image = image.filter(ImageFilter.GaussianBlur(1.0))
    return image


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    SORTIE.mkdir(parents=True, exist_ok=True)
    with SOURCES.open(encoding="utf-8", newline="") as flux:
        lignes = list(csv.DictReader(flux))

    for ligne in lignes:
        source = PROJECT_ROOT / ligne["source"].strip()
        if not source.is_file():
            raise FileNotFoundError(source)
        image = transformer(source, ligne["transformation"].strip())
        qualite = re.search(r"jpeg_q(\d+)", ligne["transformation"])
        destination = SORTIE / f"{ligne['question_id'].strip()}.jpg"
        image.save(destination, format="JPEG", quality=int(qualite.group(1)) if qualite else 88)
        print(f"  {destination.relative_to(PROJECT_ROOT)}  ({image.width}x{image.height})")

    print(f"{len(lignes)} photos ecrites dans {SORTIE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

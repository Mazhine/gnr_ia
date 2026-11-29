"""Benchmark des encodeurs texte-image.

Le cahier des charges impose BGE-M3 pour le texte mais laisse libre le choix de
l'encodeur image. Deux candidats sont donc mesures sur le meme corpus, la meme
machine et les memes images :

- SigLIP 2 base (``google/siglip2-base-patch16-224``), multilingue, Apache-2.0 ;
- CLIP ViT-B/32 + projection multilingue, l'ancienne solution de
  sentence-transformers, Apache-2.0 elle aussi.

Deux taches sont mesurees, parce que ce sont les deux usages reels :

1. retrouver une image a partir de sa legende (texte -> image) ;
2. retrouver une photo du corpus a partir d'une version perturbee de cette
   photo (rotation, recadrage, recompression JPEG), ce qui correspond a la
   requete par photo de l'application.

Les images sont les dix photos autonomes du corpus et les figures embarquees
dans les manuels. Les legendes dupliquees sont retirees : sinon deux images
identiques en apparence comptent comme deux echecs.

Sortie : lignes ajoutees a ``eval/benchmark_outils.csv``, sans ecraser le
benchmark OCR.
"""

from __future__ import annotations

import csv
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from maintidoc.config import PROJECT_ROOT
from maintidoc.indexation.modeles import EncodeurVision, creer_encodeur_vision
from maintidoc.ingestion.extraction import extraire_pdf
from maintidoc.ingestion.inventaire import lire_inventaire

CORPUS = PROJECT_ROOT / "corpus"
SORTIE = PROJECT_ROOT / "eval" / "benchmark_outils.csv"
COLONNES_VISION = (
    "top1_texte_image",
    "top1_photo",
    "mrr",
    "marge_moyenne",
    "nb_images",
    "duree_chargement_s",
    "duree_images_s",
)


@dataclass(frozen=True)
class ImageCorpus:
    chemin: Path
    legende: str
    document_id: str


def collecter_images(dossier: Path) -> list[ImageCorpus]:
    """Photos autonomes et figures embarquees, sans doublon de legende."""
    images: list[ImageCorpus] = []
    vues: set[str] = set()

    def ajouter(chemin: Path, legende: str, document_id: str) -> None:
        cle = " ".join(legende.lower().split())
        if not cle or cle in vues:
            return
        vues.add(cle)
        images.append(ImageCorpus(chemin=chemin, legende=legende, document_id=document_id))

    for document in lire_inventaire(CORPUS):
        if document.format == "image":
            legende = document.titre
            if document.remarques and document.remarques != "aucun":
                legende = f"{legende}. {document.remarques}"
            ajouter(document.chemin, legende, document.document_id)
        elif document.format == "pdf_texte":
            for element in extraire_pdf(document, dossier):
                if element.type_element != "figure":
                    continue
                if element.texte.startswith("Figure de la page"):
                    continue
                ajouter(dossier / str(element.image_path), element.texte, document.document_id)
    return images


def perturber(source: Path, destination: Path) -> None:
    """Rotation, recadrage et JPEG : la meme perturbation que dans l'evaluation."""
    image = Image.open(source).convert("RGB")
    image = image.rotate(3.0, resample=Image.Resampling.BICUBIC)
    largeur, hauteur = image.size
    marge_x, marge_y = int(largeur * 0.04), int(hauteur * 0.04)
    image = image.crop((marge_x, marge_y, largeur - marge_x, hauteur - marge_y))
    image.save(destination, format="JPEG", quality=85)


def classer_texte_image(similarites: np.ndarray) -> tuple[float, float, float]:
    """Top-1 texte->image et image->texte, MRR moyen."""
    nombre = similarites.shape[0]
    rangs_image: list[int] = []
    rangs_texte: list[int] = []
    for indice in range(nombre):
        ordre_image = np.argsort(-similarites[:, indice])
        rangs_texte.append(int(np.where(ordre_image == indice)[0][0]) + 1)
        ordre_texte = np.argsort(-similarites[indice])
        rangs_image.append(int(np.where(ordre_texte == indice)[0][0]) + 1)
    top1_texte = sum(rang == 1 for rang in rangs_texte) / nombre
    top1_image = sum(rang == 1 for rang in rangs_image) / nombre
    mrr = (
        sum(1 / rang for rang in rangs_texte) / nombre
        + sum(1 / rang for rang in rangs_image) / nombre
    ) / 2
    return top1_texte, top1_image, mrr


def classer_photos(similarites: np.ndarray) -> float:
    """Top-1 photo perturbee -> image d'origine."""
    nombre = similarites.shape[0]
    rangs = [
        int(np.where(np.argsort(-similarites[:, indice]) == indice)[0][0]) + 1
        for indice in range(nombre)
    ]
    return float(sum(rang == 1 for rang in rangs) / nombre)


def mesurer(cle: str, images: list[ImageCorpus], dossier: Path) -> dict[str, str]:
    import torch

    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    modele: EncodeurVision = creer_encodeur_vision(cle)

    debut = time.perf_counter()
    modele.preparer()
    duree_chargement = time.perf_counter() - debut

    dossier_requetes = dossier / f"requetes_{cle}"
    dossier_requetes.mkdir(exist_ok=True)
    requetes: list[Path] = []
    for indice, image in enumerate(images):
        chemin = dossier_requetes / f"{indice:03d}.jpg"
        perturber(image.chemin, chemin)
        requetes.append(chemin)

    debut = time.perf_counter()
    vecteurs_images = modele.encoder_images([image.chemin for image in images])
    vecteurs_requetes = modele.encoder_images(requetes)
    vecteurs_textes = modele.encoder_textes([image.legende for image in images])
    duree_images = time.perf_counter() - debut

    memoire = torch.cuda.max_memory_allocated() / 1024 / 1024
    top1_texte, top1_image, mrr = classer_texte_image(vecteurs_images @ vecteurs_textes.T)
    top1_photo = classer_photos(vecteurs_images @ vecteurs_requetes.T)
    marge = float(
        np.mean(
            [
                vecteurs_images[indice] @ vecteurs_textes[indice]
                - max(
                    vecteurs_images[indice] @ vecteurs_textes[autre]
                    for autre in range(len(images))
                    if autre != indice
                )
                for indice in range(len(images))
            ]
        )
    )

    print(
        f"  {modele.nom:<46} dim={modele.dimension:<4} "
        f"txt->img={top1_texte * 100:5.1f}%  img->txt={top1_image * 100:5.1f}%  "
        f"photo->img={top1_photo * 100:5.1f}%  MRR={mrr:.3f}  "
        f"marge={marge:+.3f}  {duree_images:5.1f}s  {memoire:5.0f} Mo",
        flush=True,
    )

    modele.liberer()
    torch.cuda.empty_cache()
    return {
        "composant": "Encodeur image",
        "option": modele.nom,
        "qualite": (
            f"Top-1 texte→image {top1_texte * 100:.1f} %, photo→image "
            f"{top1_photo * 100:.1f} % ({len(images)} images)"
        ),
        "temps": f"{duree_images:.1f} s pour {len(images)} images + requetes",
        "memoire": f"{memoire:.0f} Mo (pic GPU)",
        "licence": modele.licence,
        "top1_texte_image": f"{top1_texte:.3f}",
        "top1_photo": f"{top1_photo:.3f}",
        "top1_image_texte": f"{top1_image:.3f}",
        "mrr": f"{mrr:.3f}",
        "marge_moyenne": f"{marge:.4f}",
        "nb_images": str(len(images)),
        "nb_figures": str(len(images)),
        "duree_chargement_s": f"{duree_chargement:.1f}",
        "duree_images_s": f"{duree_images:.1f}",
    }


def ecrire(resultats: list[dict[str, str]]) -> None:
    existantes: list[dict[str, str]] = []
    champs: list[str] = []
    if SORTIE.is_file():
        with SORTIE.open(encoding="utf-8", newline="") as flux:
            lecteur = csv.DictReader(flux)
            champs = list(lecteur.fieldnames or [])
            # Un deuxieme passage du benchmark remplace les lignes precedentes
            # au lieu de les empiler.
            existantes = [
                ligne for ligne in lecteur if ligne.get("composant") != "Encodeur image"
            ]
    champs.extend(colonne for colonne in COLONNES_VISION if colonne not in champs)
    existantes.extend(resultats)
    with SORTIE.open("w", encoding="utf-8", newline="") as flux:
        ecrivain = csv.DictWriter(flux, fieldnames=champs, delimiter=",", extrasaction="ignore")
        ecrivain.writeheader()
        ecrivain.writerows(existantes)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    dossier = Path(tempfile.mkdtemp(prefix="maintidoc_benchmark_"))
    try:
        images = collecter_images(dossier)
        if len(images) < 2:
            print("pas assez d'images pour comparer les encodeurs")
            return 1
        print(f"{len(images)} images avec legende")

        resultats = [mesurer(cle, images, dossier) for cle in ("siglip2", "clip-multilingue")]

        def rang(resultat: dict[str, str]) -> tuple[float, float, float]:
            qualite = float(resultat["top1_texte_image"]) + float(resultat["top1_photo"])
            secondes = float(resultat["duree_chargement_s"]) + float(resultat["duree_images_s"])
            return (-qualite, -float(resultat["mrr"]), secondes)

        gagnant = min(resultats, key=rang)
        for resultat in resultats:
            resultat["decision"] = "retenu" if resultat is gagnant else "ecarte"

        ecrire(resultats)
        print(f"\nEcrit : {SORTIE}")
        for resultat in resultats:
            print(f"  {resultat['option']:<46} {resultat['qualite']}  {resultat['decision']}")
        return 0
    finally:
        shutil.rmtree(dossier, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

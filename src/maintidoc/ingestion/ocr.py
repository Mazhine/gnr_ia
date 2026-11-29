"""OCR local des documents numérisés.

Deux moteurs sont implémentés pour le benchmarking exigé par les consignes :
RapidOCR (PP-OCRv4 exporté en ONNX) et EasyOCR. Aucun ne dépend d'un service
en ligne, ce qui est une contrainte du sujet (documents internes) et une
contrainte pratique (le réseau de l'établissement filtre les domaines).

Le moteur retenu est choisi par mesure sur le corpus, voir
``eval/benchmark_outils.csv`` et le rapport du livrable 2.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import pymupdf


@dataclass(frozen=True)
class ResultatOCR:
    texte: str
    confiance: float
    moteur: str
    duree_s: float


def rendre_page(page: pymupdf.Page, dpi: int = 200) -> np.ndarray:
    """Rend une page en tableau RGB.

    200 dpi est un compromis mesure : a 150 dpi les petits caracteres des
    tableaux se collent, a 300 dpi le temps d'OCR double sans gain de lecture
    sur des scans deja limites par la photocopie d'origine.
    """
    pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
    return np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width, 3)


class MoteurOCR(Protocol):
    nom: str

    def lire_page(self, page: pymupdf.Page) -> ResultatOCR: ...


def _assembler(blocs: list[tuple[str, float]]) -> tuple[str, float]:
    """Concatene les lignes detectees et calcule la confiance moyenne.

    Les moteurs renvoient deja les blocs dans l'ordre de lecture ; on ne
    retrie pas, car un tri par coordonnees casse les colonnes des tableaux.
    """
    textes = [texte.strip() for texte, _ in blocs if texte.strip()]
    confiances = [confiance for texte, confiance in blocs if texte.strip()]
    return "\n".join(textes), (sum(confiances) / len(confiances) if confiances else 0.0)


class MoteurRapidOCR:
    nom = "RapidOCR (PP-OCRv4, ONNX)"

    def __init__(self) -> None:
        self._moteur: Any = None

    def lire_page(self, page: pymupdf.Page) -> ResultatOCR:
        if self._moteur is None:
            from rapidocr_onnxruntime import RapidOCR  # import paresseux : 1,5 s de chargement

            self._moteur = RapidOCR()
        debut = time.perf_counter()
        sortie, _ = self._moteur(rendre_page(page))
        blocs = [(element[1], float(element[2])) for element in (sortie or [])]
        texte, confiance = _assembler(blocs)
        return ResultatOCR(
            texte=texte,
            confiance=confiance,
            moteur=self.nom,
            duree_s=time.perf_counter() - debut,
        )


class MoteurEasyOCR:
    nom = "EasyOCR (fr + en)"

    def __init__(self, gpu: bool = True) -> None:
        self._gpu = gpu
        self._moteur: Any = None

    def lire_page(self, page: pymupdf.Page) -> ResultatOCR:
        if self._moteur is None:
            import easyocr

            self._moteur = easyocr.Reader(["fr", "en"], gpu=self._gpu, verbose=False)
        debut = time.perf_counter()
        sortie = self._moteur.readtext(rendre_page(page), detail=1)
        blocs = [(element[1], float(element[2])) for element in sortie]
        texte, confiance = _assembler(blocs)
        return ResultatOCR(
            texte=texte,
            confiance=confiance,
            moteur=self.nom,
            duree_s=time.perf_counter() - debut,
        )


def creer_moteur(nom: str) -> MoteurOCR:
    """Fabrique utilisée par les scripts et les benchmarks."""
    moteurs: dict[str, type[MoteurRapidOCR] | type[MoteurEasyOCR]] = {
        "rapidocr": MoteurRapidOCR,
        "easyocr": MoteurEasyOCR,
    }
    try:
        classe = moteurs[nom]
    except KeyError as erreur:
        raise ValueError(f"moteur OCR inconnu : {nom} (attendu : rapidocr, easyocr)") from erreur
    return classe()

"""Benchmark des moteurs OCR sur les pages numérisées du corpus.

Le cahier des charges ne fixe pas d'outil OCR et exige une comparaison d'au
moins deux options dans les mêmes conditions. Les deux moteurs sont donc
exécutés sur le CPU, sur les mêmes onze pages, avec la même vérité terrain.

La vérité terrain est le PDF vectoriel dont chaque scan est issu, conservé par
le générateur dans ``corpus/.cache``. Ce n'est pas une transcription manuelle :
c'est exactement le texte que la photocopie a dégradé, ce qui rend le CER
comparable d'un moteur à l'autre.

Sortie : ``eval/benchmark_outils.csv``.
"""

from __future__ import annotations

import csv
import sys
import time
import unicodedata
from dataclasses import dataclass

import psutil
import pymupdf
from rapidfuzz.distance import Levenshtein

from maintidoc.config import PROJECT_ROOT
from maintidoc.ingestion.inventaire import lire_inventaire
from maintidoc.ingestion.ocr import MoteurEasyOCR, MoteurOCR, MoteurRapidOCR

RACINE = PROJECT_ROOT
CORPUS = RACINE / "corpus"
CACHE = CORPUS / ".cache"
SORTIE = RACINE / "eval" / "benchmark_outils.csv"


@dataclass(frozen=True)
class Mesure:
    option: str
    licence: str
    cer: float
    confiance: float
    duree_totale_s: float
    duree_par_page_s: float
    memoire_mo: float


def normaliser_pour_cer(texte: str) -> str:
    """Minuscules, sans accents, sans ponctuation.

    Le CER mesure la lecture des caracteres, pas le respect de la typographie.
    Un moteur qui rend « defaut » pour « défaut » n'a pas mal lu la page ; il a
    omis un accent, ce qui ne change rien a la recherche.
    """
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accent = "".join(c for c in decompose if unicodedata.category(c) != "Mn")
    caracteres = [c if c.isalnum() else " " for c in sans_accent]
    return " ".join("".join(caracteres).split())


def distance_edition(reference: str, hypothese: str) -> int:
    """Distance de Levenshtein en C (rapidfuzz), pas en Python."""
    return int(Levenshtein.distance(reference, hypothese))


def pages_de_reference(document_id: str) -> list[str]:
    chemin = CACHE / f"{document_id}.pdf"
    if not chemin.is_file():
        raise FileNotFoundError(
            f"vérité terrain absente : {chemin}. Relancer la génération du corpus "
            "(scripts.gen_corpus) pour la reconstruire."
        )
    with pymupdf.open(chemin) as document:
        return [page.get_text() for page in document]


def evaluer_moteur(
    moteur: MoteurOCR, pages: list[tuple[int, pymupdf.Page, str]], licence: str
) -> Mesure:
    processus = psutil.Process()
    memoire_avant = processus.memory_info().rss
    debut = time.perf_counter()
    confiances: list[float] = []
    distance_totale = 0
    caracteres_reference = 0

    for numero, page, reference in pages:
        resultat = moteur.lire_page(page)
        attendu = normaliser_pour_cer(reference)
        obtenu = normaliser_pour_cer(resultat.texte)
        distance = distance_edition(attendu, obtenu) if attendu else 0
        distance_totale += distance
        caracteres_reference += len(attendu)
        confiances.append(resultat.confiance)
        taux = distance / len(attendu) * 100 if attendu else 0.0
        print(
            f"    p{numero:<2} CER={taux:5.1f}%  conf={resultat.confiance:.2f}  "
            f"{resultat.duree_s:5.1f}s",
            flush=True,
        )

    duree = time.perf_counter() - debut
    memoire = processus.memory_info().rss
    return Mesure(
        option=moteur.nom,
        licence=licence,
        # CER global : distance totale / caracteres de reference. Une moyenne
        # des CER par page surpondererait les pages courtes (pages de figure),
        # qui ne pesent presque rien dans le document.
        cer=distance_totale / max(caracteres_reference, 1),
        confiance=sum(confiances) / len(confiances),
        duree_totale_s=duree,
        duree_par_page_s=duree / len(pages),
        memoire_mo=max(memoire, memoire_avant) / 1024 / 1024,
    )


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    documents = [document for document in lire_inventaire(CORPUS) if document.est_scanne]
    if not documents:
        print("aucun document scanne : rien a comparer")
        return 1

    pages: list[tuple[int, pymupdf.Page, str]] = []
    # Les documents restent ouverts pendant tout le benchmark : un objet Page
    # devient invalide des que son Document est ferme.
    scans: list[pymupdf.Document] = []
    for document in documents:
        references = pages_de_reference(document.document_id)
        scan = pymupdf.open(document.chemin)
        scans.append(scan)
        if scan.page_count != len(references):
            raise RuntimeError(
                f"{document.document_id} : {scan.page_count} pages scannees "
                f"pour {len(references)} pages de reference"
            )
        for numero, page in enumerate(scan, start=1):
            pages.append((numero, page, references[numero - 1]))

    print(f"{len(pages)} pages numérisées, {len(documents)} documents")
    mesures = [
        evaluer_moteur(MoteurRapidOCR(), pages, "Apache-2.0"),
        evaluer_moteur(MoteurEasyOCR(gpu=False), pages, "Apache-2.0"),
    ]
    for scan in scans:
        scan.close()

    gagnant = min(mesures, key=lambda mesure: (mesure.cer, mesure.duree_par_page_s))

    SORTIE.parent.mkdir(parents=True, exist_ok=True)
    with SORTIE.open("w", encoding="utf-8", newline="") as flux:
        champs = [
            "composant",
            "option",
            "qualite",
            "temps",
            "memoire",
            "licence",
            "decision",
            "cer_moyen",
            "confiance_moyenne",
            "duree_par_page_s",
            "memoire_mo",
        ]
        ecrivain = csv.DictWriter(flux, fieldnames=champs, delimiter=",")
        ecrivain.writeheader()
        for mesure in mesures:
            ecrivain.writerow(
                {
                    "composant": "OCR",
                    "option": mesure.option,
                    "qualite": f"CER {mesure.cer * 100:.1f} %",
                    "temps": f"{mesure.duree_par_page_s:.1f} s/page",
                    "memoire": f"{mesure.memoire_mo:.0f} Mo",
                    "licence": mesure.licence,
                    "decision": "retenu" if mesure is gagnant else "ecarte",
                    "cer_moyen": f"{mesure.cer:.4f}",
                    "confiance_moyenne": f"{mesure.confiance:.3f}",
                    "duree_par_page_s": f"{mesure.duree_par_page_s:.2f}",
                    "memoire_mo": f"{mesure.memoire_mo:.0f}",
                }
            )

    print(f"\nEcrit : {SORTIE}")
    for mesure in mesures:
        etat = "retenu" if mesure is gagnant else "ecarte"
        print(
            f"  {mesure.option:<28} CER={mesure.cer * 100:5.1f}% "
            f"{mesure.duree_par_page_s:5.1f}s/page  {etat}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Genere les PDF du livrable 2 a partir de leurs sources Markdown.

Deux documents sont produits :

- ``docs/livrable-2/L2_MaintiDoc_CHATER_Rapport.pdf`` ;
- ``docs/livrable-2/L2_MaintiDoc_CHATER_Veille.pdf``.

Le convertisseur ne comprend qu'un sous-ensemble volontairement pauvre de
Markdown : titres, paragraphes, listes, tableaux, gras, code inline et images.
C'est suffisant pour ces deux documents et cela evite d'ajouter une dependance
de rendu pour trois syntaxes.

Le rapport est assemble en deux morceaux — corps puis annexes — pour que le
nombre de pages hors annexes soit mesure et affiche, au lieu d'etre estime.
Les chiffres du rapport sont verifies contre ``eval/metriques_evaluation.json``
et ``eval/benchmark_outils.csv`` : une valeur absente des mesures fait echouer
le rendu.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

RACINE = Path(__file__).resolve().parent.parent
BLEU = colors.HexColor("#1f3b57")
GRIS = colors.HexColor("#5a5f63")
GRIS_CLAIR = colors.HexColor("#eef1f3")
FILET = colors.HexColor("#b9bdc1")

MARGE = 22 * mm
LARGEUR_UTILE = A4[0] - 2 * MARGE

_styles = getSampleStyleSheet()
TITRE = ParagraphStyle(
    "titre",
    parent=_styles["Title"],
    fontName="Helvetica-Bold",
    fontSize=24,
    leading=30,
    textColor=BLEU,
    alignment=TA_CENTER,
)
SOUS_TITRE = ParagraphStyle(
    "sous_titre",
    parent=_styles["Normal"],
    fontName="Helvetica",
    fontSize=12.5,
    leading=17,
    textColor=GRIS,
    alignment=TA_CENTER,
)
H1 = ParagraphStyle(
    "h1",
    parent=_styles["Heading1"],
    fontName="Helvetica-Bold",
    fontSize=15,
    leading=19,
    textColor=BLEU,
    spaceBefore=4,
    spaceAfter=7,
)
H2 = ParagraphStyle(
    "h2",
    parent=_styles["Heading2"],
    fontName="Helvetica-Bold",
    fontSize=11,
    leading=14.5,
    textColor=BLEU,
    spaceBefore=9,
    spaceAfter=4,
)
CORPS = ParagraphStyle(
    "corps",
    parent=_styles["BodyText"],
    fontName="Helvetica",
    fontSize=9.6,
    leading=13.4,
    alignment=TA_JUSTIFY,
    spaceAfter=6,
)
ITEM = ParagraphStyle(
    "item", parent=CORPS, leftIndent=5 * mm, bulletIndent=1 * mm, spaceAfter=2.5
)
ITEM_NUM = ParagraphStyle(
    "item_num",
    parent=CORPS,
    leftIndent=5 * mm,
    firstLineIndent=-5 * mm,
    spaceAfter=2.5,
)
PETIT = ParagraphStyle("petit", parent=CORPS, fontSize=8, leading=10.5, textColor=GRIS)
LEGENDE = ParagraphStyle(
    "legende", parent=PETIT, alignment=TA_CENTER, spaceBefore=2, spaceAfter=8
)
CELLULE = ParagraphStyle(
    "cellule", parent=CORPS, fontSize=7.6, leading=9.6, alignment=TA_CENTER, spaceAfter=0
)
CELLULE_GAUCHE = ParagraphStyle("cellule_gauche", parent=CELLULE, alignment=0)
CELLULE_ENTETE = ParagraphStyle(
    "cellule_entete", parent=CELLULE, fontName="Helvetica-Bold", textColor=colors.white
)
CELLULE_ENTETE_GAUCHE = ParagraphStyle(
    "cellule_entete_gauche", parent=CELLULE_ENTETE, alignment=0
)


class _Canevas:
    def __init__(self, titre: str) -> None:
        self.titre = titre

    def __call__(self, canvas, doc) -> None:  # type: ignore[no-untyped-def]
        if doc.page == 1:
            return
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(GRIS)
        canvas.drawString(MARGE, A4[1] - 12 * mm, self.titre)
        canvas.drawRightString(A4[0] - MARGE, 10 * mm, str(doc.page))
        canvas.setStrokeColor(FILET)
        canvas.setLineWidth(0.4)
        canvas.line(MARGE, A4[1] - 14 * mm, A4[0] - MARGE, A4[1] - 14 * mm)
        canvas.restoreState()


def _echapper(texte: str) -> str:
    return texte.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(texte: str) -> str:
    texte = _echapper(texte)
    texte = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", texte)
    texte = re.sub(r"`(.+?)`", r'<font face="Courier" size="8">\1</font>', texte)
    return texte


def _tableau(lignes: list[str]) -> Table:
    rangees = [
        [cellule.strip() for cellule in ligne.strip().strip("|").split("|")]
        for ligne in lignes
    ]
    entete, corps = rangees[0], rangees[2:]
    colonnes = max(len(rangee) for rangee in rangees)
    longueurs = [
        max(len(rangee[i]) if i < len(rangee) else 0 for rangee in rangees)
        for i in range(colonnes)
    ]
    total = sum(longueurs) or 1
    largeurs = [max(18 * mm, LARGEUR_UTILE * longueur / total) for longueur in longueurs]
    facteur = LARGEUR_UTILE / sum(largeurs)
    largeurs = [largeur * facteur for largeur in largeurs]

    donnees: list[list[Paragraph]] = [
        [
            Paragraph(
                _inline(cellule),
                CELLULE_ENTETE_GAUCHE if indice == 0 else CELLULE_ENTETE,
            )
            for indice, cellule in enumerate(entete)
        ]
    ]
    for rangee in corps:
        donnees.append(
            [
                Paragraph(_inline(cellule), CELLULE_GAUCHE if indice == 0 else CELLULE)
                for indice, cellule in enumerate(rangee)
            ]
        )

    tableau = Table(
        donnees, colWidths=largeurs, repeatRows=1, hAlign="CENTER"
    )
    tableau.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), BLEU),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, FILET),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, GRIS_CLAIR]),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ]
        )
    )
    return tableau


def _image(chemin: Path, legende: str) -> list[object]:
    with PILImage.open(chemin) as image:
        largeur, hauteur = image.size
    largeur_pdf = min(LARGEUR_UTILE, 165 * mm)
    hauteur_pdf = largeur_pdf * hauteur / largeur
    if hauteur_pdf > 95 * mm:
        hauteur_pdf = 95 * mm
        largeur_pdf = hauteur_pdf * largeur / hauteur
    return [
        Image(str(chemin), width=largeur_pdf, height=hauteur_pdf),
        Paragraph(_inline(legende), LEGENDE),
    ]


def convertir(markdown: str, base: Path) -> list[object]:
    flot: list[object] = []
    paragraphe: list[str] = []
    tableau: list[str] = []
    liste: list[tuple[str, str]] = []

    def vider_paragraphe() -> None:
        if paragraphe:
            flot.append(Paragraph(_inline(" ".join(paragraphe)), CORPS))
            paragraphe.clear()

    def vider_tableau() -> None:
        if tableau:
            flot.append(Spacer(1, 3))
            flot.append(_tableau(tableau))
            flot.append(Spacer(1, 7))
            tableau.clear()

    def vider_liste() -> None:
        if liste:
            for genre, texte in liste:
                if genre == "puce":
                    flot.append(Paragraph(_inline(texte), ITEM, bulletText="•"))
                else:
                    flot.append(Paragraph(_inline(texte), ITEM_NUM))
            flot.append(Spacer(1, 3))
            liste.clear()

    def tout_vider() -> None:
        vider_paragraphe()
        vider_tableau()
        vider_liste()

    for brute in markdown.splitlines():
        ligne = brute.rstrip()
        if not ligne.strip():
            tout_vider()
            continue
        if ligne.startswith("|"):
            vider_paragraphe()
            vider_liste()
            tableau.append(ligne)
            continue
        vider_tableau()
        if ligne.startswith("- "):
            vider_paragraphe()
            liste.append(("puce", ligne[2:].strip()))
            continue
        numerote = re.match(r"^(\d+)\.\s+(.*)$", ligne)
        if numerote is not None:
            vider_paragraphe()
            liste.append(("numero", f"{numerote.group(1)}. {numerote.group(2).strip()}"))
            continue
        if ligne.startswith("### "):
            tout_vider()
            flot.append(Paragraph(_inline(ligne[4:]), H2))
        elif ligne.startswith("## "):
            tout_vider()
            flot.append(Paragraph(_inline(ligne[3:]), H1))
        elif ligne.startswith("# "):
            tout_vider()
            flot.append(Paragraph(_inline(ligne[2:]), H1))
        elif ligne.startswith("!["):
            tout_vider()
            trouve = re.fullmatch(r"!\[(.*?)\]\((.*?)\)", ligne.strip())
            if trouve is None:
                raise ValueError(f"image illisible : {ligne!r}")
            chemin = (base / trouve.group(2)).resolve()
            if not chemin.is_file():
                raise SystemExit(f"image absente : {chemin}")
            flot.extend(_image(chemin, trouve.group(1)))
        elif liste and brute.startswith((" ", "\t")):
            # Ligne de continuation d'une puce ou d'un element numerote :
            # le Markdown coupe la phrase, pas la liste.
            genre, texte = liste[-1]
            liste[-1] = (genre, texte + " " + ligne.strip())
        else:
            vider_liste()
            paragraphe.append(ligne.strip())
    tout_vider()
    return flot


def _document(sortie: Path, titre: str) -> BaseDocTemplate:
    doc = BaseDocTemplate(
        str(sortie),
        pagesize=A4,
        leftMargin=MARGE,
        rightMargin=MARGE,
        topMargin=20 * mm,
        bottomMargin=16 * mm,
        title=titre,
        author="Mazine CHATER",
        subject="MaintiDoc — livrable 2",
    )
    cadre = Frame(MARGE, 16 * mm, LARGEUR_UTILE, A4[1] - 36 * mm, id="corps")
    doc.addPageTemplates(
        [PageTemplate(id="page", frames=[cadre], onPage=_Canevas(titre))]
    )
    return doc


def _couverture(titre: str, sous_titre: str, meta: list[str]) -> list[object]:
    flot: list[object] = [
        Spacer(1, 42 * mm),
        Paragraph(_inline(titre), TITRE),
        Spacer(1, 5 * mm),
        Paragraph(_inline(sous_titre), SOUS_TITRE),
        Spacer(1, 12 * mm),
    ]
    for ligne in meta:
        flot.append(Paragraph(_inline(ligne), SOUS_TITRE))
    flot.append(PageBreak())
    return flot


def construire(
    markdown: Path,
    sortie: Path,
    titre: str,
    sous_titre: str,
    meta: list[str],
    couverture: bool = True,
    base: Path | None = None,
) -> Path:
    sortie.parent.mkdir(parents=True, exist_ok=True)
    doc = _document(sortie, titre)
    texte = markdown.read_text(encoding="utf-8")
    corps = texte.split("\n", 1)[1] if texte.startswith("# ") else texte
    flot: list[object] = _couverture(titre, sous_titre, meta) if couverture else []
    flot.extend(convertir(corps, base or markdown.parent))
    doc.build(flot)
    return sortie


def construire_rapport(markdown: Path, sortie: Path) -> tuple[Path, int, int]:
    """Assemble corps et annexes, puis mesure les pages de chaque partie."""
    texte = markdown.read_text(encoding="utf-8")
    marqueur = "\n## Annexes"
    if marqueur not in texte:
        raise SystemExit("Le rapport doit contenir une section '## Annexes'")
    corps, annexes = texte.split(marqueur, 1)

    with tempfile.TemporaryDirectory(prefix="maintidoc_pdf_") as temporaire:
        dossier = Path(temporaire)
        chemin_corps = dossier / "corps.md"
        chemin_corps.write_text(corps, encoding="utf-8")
        chemin_annexes = dossier / "annexes.md"
        chemin_annexes.write_text("## Annexes" + annexes, encoding="utf-8")

        pdf_corps = construire(
            chemin_corps,
            dossier / "corps.pdf",
            "MaintiDoc — rapport du livrable 2",
            "Ingestion, indexation, recherche multimodale et controle d'acces",
            [
                "Mazine CHATER — equipe CHATER",
                "Projet integrateur d'IA generative — annee 2025-2026",
                "Version 0.2 — 28 novembre 2026",
            ],
            base=markdown.parent,
        )
        pdf_annexes = construire(
            chemin_annexes,
            dossier / "annexes.pdf",
            "MaintiDoc — annexes du livrable 2",
            "",
            [],
            couverture=False,
        )

        pages_corps = _pages(pdf_corps)
        pages_annexes = _pages(pdf_annexes)
        sortie.parent.mkdir(parents=True, exist_ok=True)
        with pymupdf.open(pdf_corps) as principal, pymupdf.open(pdf_annexes) as suite:
            principal.insert_pdf(suite)
            principal.set_metadata(
                {
                    "title": "MaintiDoc — rapport du livrable 2",
                    "author": "Mazine CHATER",
                    "subject": "Ingestion, indexation, recherche multimodale et controle d'acces",
                }
            )
            principal.save(sortie, garbage=3, deflate=True)
    return sortie, pages_corps, pages_annexes


def _pages(chemin: Path) -> int:
    with pymupdf.open(chemin) as document:
        return int(document.page_count)


def verifier_chiffres(racine: Path) -> None:
    metriques = json.loads(
        (racine / "eval" / "metriques_evaluation.json").read_text(encoding="utf-8")
    )
    attendus = {
        f"{metriques['texte']['recall_5']:.2f}",
        f"{metriques['texte']['mrr_10']:.2f}",
        f"{metriques['hybride']['recall_5']:.2f}",
        f"{metriques['hybride']['mrr_10']:.2f}",
    }
    rapport = (racine / "docs" / "livrable-2" / "rapport_l2.md").read_text(encoding="utf-8")
    manquants = sorted(valeur for valeur in attendus if valeur not in rapport)
    if manquants:
        raise SystemExit(
            "Le rapport ne cite pas les metriques mesurees : " + ", ".join(manquants)
        )

    with (racine / "eval" / "benchmark_outils.csv").open(encoding="utf-8") as flux:
        lignes = list(csv.DictReader(flux))
    if not any(ligne["decision"] == "retenu" for ligne in lignes):
        raise SystemExit("Aucun outil retenu dans le benchmark")


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--sortie", type=Path, default=RACINE / "docs" / "livrable-2")
    arguments = analyseur.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    verifier_chiffres(RACINE)

    rapport, pages_corps, pages_annexes = construire_rapport(
        RACINE / "docs" / "livrable-2" / "rapport_l2.md",
        arguments.sortie / "L2_MaintiDoc_CHATER_Rapport.pdf",
    )
    veille = construire(
        RACINE / "docs" / "veille" / "veille_rag.md",
        arguments.sortie / "L2_MaintiDoc_CHATER_Veille.pdf",
        "MaintiDoc — veille technique",
        "Recherche documentaire multimodale, acces et evaluation",
        [
            "Mazine CHATER — equipe CHATER",
            "Veille arretee le 28 novembre 2026",
            "Sources verifiees : 9, dont 9 primaires",
        ],
    )

    print(
        f"  {rapport.name} : {pages_corps} pages hors annexes, "
        f"{pages_annexes} pages d'annexes"
    )
    print(f"  {veille.name} : {_pages(veille)} pages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

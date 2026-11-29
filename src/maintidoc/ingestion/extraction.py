"""Extraction d'un PDF : texte, tableaux, figures — et OCR des scans.

PyMuPDF est impose par le cahier des charges : il lit la couche texte, les
positions, les tableaux et les images sans conversion intermediaire.

Ce module ne devine pas la structure d'un document inconnu : il exploite les
conventions typographiques observees dans le corpus (titres a 14 et 11 pt,
corps a 9,5, legendes a 8) et documente ces seuils. Un corpus d'un autre
constructeur demanderait de re-mesurer les seuils, pas de reecrire la logique.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from maintidoc.ingestion.decoupage import decouper_section, decouper_tableau, normaliser
from maintidoc.ingestion.elements import Element
from maintidoc.ingestion.inventaire import DocumentInventorie
from maintidoc.ingestion.ocr import ResultatOCR

# Une page A4 mesure 842 pt de haut. L'en-tete court sur les 50 premiers points,
# le pied de page commence vers 795. Ces blocs se repetent sur chaque page et ne
# portent aucune information : les indexer reviendrait a repondre « VERTICALIS »
# a toutes les questions.
MARGE_ENTETE = 50.0
MARGE_PIED = 795.0

# Seuils mesures sur le corpus (voir docs/livrable-2/plan-ingestion.md).
SEUIL_TITRE_1 = 13.0
SEUIL_TITRE_2 = 10.5

# Une image de moins de 60 x 60 pt est un logo ou un filet, pas une figure.
SURFACE_MINIMALE_FIGURE = 3600.0

_LEGENDE = re.compile(r"^(Figure|Fig\.|Tableau|Schéma)\s*\d+", re.IGNORECASE)

Boite = tuple[float, float, float, float]


@dataclass(frozen=True)
class _Bloc:
    texte: str
    taille: float
    bbox: Boite

    @property
    def y(self) -> float:
        return self.bbox[1]

    @property
    def est_legende(self) -> bool:
        return self.taille <= 8.5 and bool(_LEGENDE.match(self.texte))


@dataclass(frozen=True)
class _Tableau:
    lignes: list[list[str]]
    bbox: Boite
    legende: str

    @property
    def y(self) -> float:
        return self.bbox[1]


@dataclass(frozen=True)
class _Figure:
    chemin: Path
    bbox: Boite
    legende: str

    @property
    def y(self) -> float:
        return self.bbox[1]


def _boite(rect: pymupdf.Rect) -> Boite:
    return (round(rect.x0, 1), round(rect.y0, 1), round(rect.x1, 1), round(rect.y1, 1))


def _blocs_texte(page: pymupdf.Page) -> list[_Bloc]:
    blocs: list[_Bloc] = []
    for bloc in page.get_text("dict")["blocks"]:
        if bloc["type"] != 0:
            continue
        zone = _boite(pymupdf.Rect(bloc["bbox"]))
        if zone[3] <= MARGE_ENTETE or zone[1] >= MARGE_PIED:
            continue
        morceaux: list[str] = []
        tailles: list[float] = []
        for ligne in bloc["lines"]:
            texte = "".join(span["text"] for span in ligne["spans"])
            if texte.strip():
                morceaux.append(texte.strip())
                tailles.extend(span["size"] for span in ligne["spans"] if span["text"].strip())
        texte = normaliser(" ".join(morceaux))
        if texte and tailles:
            blocs.append(_Bloc(texte=texte, taille=max(tailles), bbox=zone))
    return blocs


def _capturer_legende(blocs: list[_Bloc], bbox: Boite) -> str:
    """Legende la plus proche du bloc, au-dessus ou en dessous."""
    meilleur: _Bloc | None = None
    meilleure_distance = 30.0
    for candidat in blocs:
        if not candidat.est_legende:
            continue
        distance = min(abs(candidat.bbox[1] - bbox[3]), abs(bbox[1] - candidat.bbox[3]))
        if distance < meilleure_distance:
            meilleur, meilleure_distance = candidat, distance
    return meilleur.texte if meilleur else ""


def _lire_tableau(page: pymupdf.Page, tableau: pymupdf.table.Table) -> list[list[str]]:
    """Relit chaque cellule par sa position.

    ``Table.extract()`` colle les mots d'une cellule (« Référenceconstructeur »)
    parce qu'il travaille sur une concatenation de lignes PDF. Lire la zone avec
    ``get_text`` conserve les espaces, ce qui change tout pour la recherche :
    « charge nominale » doit rester deux mots.
    """
    lignes: list[list[str]] = []
    for ligne in tableau.rows:
        cellules = [
            normaliser(page.get_text("text", clip=pymupdf.Rect(cellule))) if cellule else ""
            for cellule in ligne.cells
        ]
        if not any(cellules):
            continue
        # La legende du tableau est parfois incluse dans la zone detectee.
        # Elle est deja conservee a part : la garder ici la dupliquerait.
        remplies = [cellule for cellule in cellules if cellule]
        if len(remplies) == 1 and _LEGENDE.match(remplies[0]):
            continue
        lignes.append(cellules)
    return lignes


def _centre_dans(bbox: Boite, zone: Boite) -> bool:
    x = (bbox[0] + bbox[2]) / 2
    y = (bbox[1] + bbox[3]) / 2
    return zone[0] <= x <= zone[2] and zone[1] <= y <= zone[3]


@dataclass
class _EtatPage:
    """Etat de lecture d'une page.

    Un objet mutable plutot qu'une closure sur les variables de la boucle : le
    linter signale a juste titre qu'une fonction imbriquee peut capturer la page
    suivante, et un etat explicite rend la numerotation des elements lisible.
    """

    elements: list[Element]
    document: DocumentInventorie
    identifiant: str
    page: int
    h1: str = ""
    h2: str = ""
    paragraphes: list[str] = field(default_factory=list)
    textes: int = 0
    tableaux: int = 0
    figures: int = 0

    @property
    def section(self) -> str:
        return " > ".join(partie for partie in (self.h1, self.h2) if partie)

    def vider_section(self) -> None:
        if not self.paragraphes:
            return
        for passage in decouper_section(self.paragraphes):
            self.textes += 1
            self.elements.append(
                Element(
                    element_id=f"{self.identifiant}__p{self.page}__t{self.textes}",
                    document_id=self.identifiant,
                    titre_document=self.document.titre,
                    page=self.page,
                    type_element="texte",
                    section=self.section,
                    texte=passage,
                    ordre=self.page * 1000 + len(self.elements) + 1,
                    famille=self.document.famille,
                    equipements=self.document.equipements,
                    type_document=self.document.type_document,
                    version=self.document.version,
                    langue=self.document.langue,
                    groupe_acces=self.document.groupe_acces,
                    usage_test=self.document.usage_test,
                )
            )
        self.paragraphes.clear()

    def ajouter_tableau(self, tableau: _Tableau) -> None:
        self.vider_section()
        for passage in decouper_tableau(tableau.lignes):
            self.tableaux += 1
            texte = f"{tableau.legende}\n{passage}" if tableau.legende else passage
            self.elements.append(
                Element(
                    element_id=f"{self.identifiant}__p{self.page}__tab{self.tableaux}",
                    document_id=self.identifiant,
                    titre_document=self.document.titre,
                    page=self.page,
                    type_element="tableau",
                    section=self.section,
                    texte=texte,
                    ordre=self.page * 1000 + len(self.elements) + 1,
                    famille=self.document.famille,
                    equipements=self.document.equipements,
                    type_document=self.document.type_document,
                    version=self.document.version,
                    langue=self.document.langue,
                    groupe_acces=self.document.groupe_acces,
                    usage_test=self.document.usage_test,
                    bbox=tableau.bbox,
                )
            )

    def ajouter_figure(self, figure: _Figure) -> None:
        self.vider_section()
        self.figures += 1
        self.elements.append(
            Element(
                element_id=f"{self.identifiant}__p{self.page}__fig{self.figures}",
                document_id=self.identifiant,
                titre_document=self.document.titre,
                page=self.page,
                type_element="figure",
                section=self.section,
                texte=figure.legende or f"Figure de la page {self.page}",
                ordre=self.page * 1000 + len(self.elements) + 1,
                famille=self.document.famille,
                equipements=self.document.equipements,
                type_document=self.document.type_document,
                version=self.document.version,
                langue=self.document.langue,
                groupe_acces=self.document.groupe_acces,
                usage_test=self.document.usage_test,
                image_path=figure.chemin.name,
                bbox=figure.bbox,
            )
        )


def extraire_pdf(
    document_inventorie: DocumentInventorie,
    dossier_figures: Path,
    ocr_page: Callable[[pymupdf.Page], ResultatOCR] | None = None,
) -> list[Element]:
    """Extrait tous les elements recherchables d'un PDF.

    ``ocr_page`` est injecte : l'extraction ne connait pas le moteur OCR, ce qui
    permet de comparer deux moteurs sans toucher a ce module.
    """
    dossier_figures.mkdir(parents=True, exist_ok=True)
    elements: list[Element] = []
    identifiant = document_inventorie.document_id
    document = pymupdf.open(document_inventorie.chemin)

    for index_page, page in enumerate(document, start=1):
        elements_page: list[Element] = []
        blocs = _blocs_texte(page)
        texte_de_la_page = "".join(bloc.texte for bloc in blocs)

        # Page numérisée : aucune couche texte. Une seule unite par page, car
        # la mise en page n'est pas reconstructible sans analyse d'image ; la
        # page reste l'unite de citation naturelle.
        if document_inventorie.est_scanne and len(texte_de_la_page) < 20:
            if ocr_page is None:
                raise RuntimeError(f"page {index_page} sans texte et aucun moteur OCR fourni")
            resultat = ocr_page(page)
            elements.append(
                Element(
                    element_id=f"{identifiant}__p{index_page}__ocr",
                    document_id=identifiant,
                    titre_document=document_inventorie.titre,
                    page=index_page,
                    type_element="page_ocr",
                    section="",
                    texte=normaliser(resultat.texte),
                    ordre=index_page * 1000 + 1,
                    famille=document_inventorie.famille,
                    equipements=document_inventorie.equipements,
                    type_document=document_inventorie.type_document,
                    version=document_inventorie.version,
                    langue=document_inventorie.langue,
                    groupe_acces=document_inventorie.groupe_acces,
                    usage_test=document_inventorie.usage_test,
                    ocr=resultat.moteur,
                    ocr_confiance=round(resultat.confiance, 3),
                )
            )
            continue

        # Tableaux : la detection de PyMuPDF evite de reconstruire les colonnes
        # a partir des coordonnees, ce qui casse des qu'une cellule est vide.
        tableaux: list[_Tableau] = []
        zones_tableaux: list[Boite] = []
        try:
            trouveur = page.find_tables()
        except Exception:
            trouveur = None
        if trouveur is not None:
            for tableau in trouveur.tables:
                lignes = _lire_tableau(page, tableau)
                if len(lignes) < 2:
                    continue
                zone = _boite(pymupdf.Rect(tableau.bbox))
                tableaux.append(
                    _Tableau(lignes=lignes, bbox=zone, legende=_capturer_legende(blocs, zone))
                )
                zones_tableaux.append(zone)

        figures: list[_Figure] = []
        numero_figure = 0
        if not document_inventorie.est_scanne:
            for image in page.get_images(full=True):
                xref = image[0]
                for rect in page.get_image_rects(xref):
                    if rect.width * rect.height < SURFACE_MINIMALE_FIGURE:
                        continue
                    pixmap = pymupdf.Pixmap(document, xref)
                    # CMYK et binaires avec canal alpha ne s'enregistrent pas en
                    # PNG sans conversion prealable.
                    if pixmap.n - pixmap.alpha not in (1, 3):
                        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
                    numero_figure += 1
                    chemin = (
                        dossier_figures / f"{identifiant}__p{index_page}__fig{numero_figure}.png"
                    )
                    pixmap.save(chemin)
                    zone = _boite(rect)
                    figures.append(
                        _Figure(
                            chemin=chemin,
                            bbox=zone,
                            legende=_capturer_legende(blocs, zone),
                        )
                    )

        # Les blocs situes dans un tableau ou une legende sont deja traites.
        blocs_utiles = [
            bloc
            for bloc in blocs
            if not bloc.est_legende
            and not any(_centre_dans(bloc.bbox, zone) for zone in zones_tableaux)
        ]

        sequence: list[_Bloc | _Tableau | _Figure] = sorted(
            [
                *blocs_utiles,
                *tableaux,
                *figures,
            ],
            key=lambda objet: objet.y,
        )

        etat = _EtatPage(elements_page, document_inventorie, identifiant, index_page)

        for objet in sequence:
            if isinstance(objet, _Bloc):
                if objet.taille >= SEUIL_TITRE_1:
                    etat.vider_section()
                    etat.h1, etat.h2 = objet.texte, ""
                elif objet.taille >= SEUIL_TITRE_2:
                    etat.vider_section()
                    etat.h2 = objet.texte
                else:
                    etat.paragraphes.append(objet.texte)
            elif isinstance(objet, _Tableau):
                etat.ajouter_tableau(objet)
            else:
                etat.ajouter_figure(objet)

        etat.vider_section()
        elements.extend(elements_page)

    document.close()
    return elements


def extraire_image_document(
    document_inventorie: DocumentInventorie, dossier_figures: Path
) -> Element:
    """Une image du corpus est un document d'une page, pas une illustration."""
    dossier_figures.mkdir(parents=True, exist_ok=True)
    identifiant = document_inventorie.document_id
    chemin = dossier_figures / f"{identifiant}__p1__fig1.png"
    if document_inventorie.chemin.suffix.lower() != ".png":
        raise ValueError(f"image non PNG non prevue : {document_inventorie.chemin}")
    shutil.copyfile(document_inventorie.chemin, chemin)

    legende = document_inventorie.titre
    if document_inventorie.remarques and document_inventorie.remarques != "aucun":
        legende = f"{legende}. {document_inventorie.remarques}"

    return Element(
        element_id=f"{identifiant}__p1__fig1",
        document_id=identifiant,
        titre_document=document_inventorie.titre,
        page=1,
        type_element="figure",
        section="",
        texte=legende,
        ordre=1001,
        famille=document_inventorie.famille,
        equipements=document_inventorie.equipements,
        type_document=document_inventorie.type_document,
        version=document_inventorie.version,
        langue=document_inventorie.langue,
        groupe_acces=document_inventorie.groupe_acces,
        usage_test=document_inventorie.usage_test,
        image_path=chemin.name,
    )

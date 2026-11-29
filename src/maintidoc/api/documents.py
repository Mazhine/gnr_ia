"""Acces aux fichiers du corpus, avec le meme controle que la recherche.

La recherche n'est pas le seul chemin vers un document : une page, un PDF ou
une image peuvent etre demandes directement par URL. Ces routes verifient donc
les droits a leur tour, a partir du prefixe de l'identifiant et de l'inventaire.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path

import pymupdf

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.config import PROJECT_ROOT
from maintidoc.ingestion.inventaire import DocumentInventorie, lire_inventaire

# Un identifiant d'element n'est jamais construit a partir d'une entree
# utilisateur : il est verifie avant de toucher au disque, pour qu'un
# ``../../secret`` ne devienne pas un chemin.
MOTIF_ELEMENT = re.compile(
    r"^(?P<document>[a-z0-9_]+)__p(?P<page>\d+)__(?P<type>fig|t|tab|ocr)\d+$"
)


class DocumentInconnu(KeyError):
    pass


class ServiceDocuments:
    def __init__(
        self,
        annuaire: AnnuaireUtilisateurs,
        corpus: Path | None = None,
        dossier_figures: Path | None = None,
    ) -> None:
        self._annuaire = annuaire
        self._documents = {
            document.document_id: document
            for document in lire_inventaire(corpus or PROJECT_ROOT / "corpus")
        }
        self._figures = dossier_figures
        self._cache_pages: OrderedDict[tuple[str, int], bytes] = OrderedDict()

    def document(self, document_id: str) -> DocumentInventorie:
        try:
            return self._documents[document_id]
        except KeyError as erreur:
            raise DocumentInconnu(document_id) from erreur

    def autoriser(self, identifiant: str, document_id: str) -> DocumentInventorie:
        utilisateur = self._annuaire.utilisateur(identifiant)
        document = self.document(document_id)
        if not self._annuaire.peut_lire(utilisateur, document.groupe_acces):
            raise AccesRefuse(f"{identifiant} n'a pas acces a {document_id}")
        return document

    def figure(self, identifiant: str, element_id: str) -> Path:
        correspondance = MOTIF_ELEMENT.match(element_id)
        if not correspondance:
            raise DocumentInconnu(element_id)
        self.autoriser(identifiant, correspondance.group("document"))
        if self._figures is None:
            raise DocumentInconnu(element_id)
        chemin = self._figures / f"{element_id}.png"
        if not chemin.is_file():
            raise DocumentInconnu(element_id)
        return chemin

    def page_png(self, identifiant: str, document_id: str, page: int) -> bytes:
        document = self.autoriser(identifiant, document_id)
        if not 1 <= page <= document.nb_pages:
            raise DocumentInconnu(f"{document_id} p.{page}")
        cle = (document_id, page)
        if cle in self._cache_pages:
            self._cache_pages.move_to_end(cle)
            return self._cache_pages[cle]
        with pymupdf.open(document.chemin) as fichier:
            image = bytes(fichier[page - 1].get_pixmap(dpi=110).tobytes("png"))
        self._cache_pages[cle] = image
        # 40 pages en cache couvrent une session de demonstration sans garder
        # tout le corpus en memoire.
        while len(self._cache_pages) > 40:
            self._cache_pages.popitem(last=False)
        return image

    def fichier_pdf(self, identifiant: str, document_id: str) -> Path:
        document = self.autoriser(identifiant, document_id)
        if document.chemin.suffix.lower() != ".pdf":
            raise DocumentInconnu(document_id)
        return document.chemin

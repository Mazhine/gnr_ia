"""Lecture de ``corpus/inventaire.csv``.

L'inventaire du livrable 1 est la seule source de verite des metadonnees. Le
relire au lieu de les recopier dans le code evite deux descriptions divergentes
du meme document : une correction de la phase 1 se propage sans retouche.

Le fichier est produit par le generateur, mais l'ingestion ne le suppose pas :
elle verifie les colonnes, l'existence des fichiers et la coherence du format,
et s'arrete avec un message lisible plutot que d'indexer un document fantome.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

COLONNES_ATTENDUES = (
    "document_id",
    "fichier",
    "titre",
    "famille_equipement",
    "equipement_id",
    "type_document",
    "version",
    "nb_pages",
    "langue",
    "format",
    "elements_visuels",
    "provenance",
    "licence",
    "genere_par_ia",
    "outil_ia",
    "verifie_par",
    "corrections",
    "groupe_acces",
    "usage_test",
    "remarques",
)

FORMATS_CONNUS = ("pdf_texte", "pdf_scanne", "image")


@dataclass(frozen=True)
class DocumentInventorie:
    document_id: str
    chemin: Path
    titre: str
    famille: str
    equipements: tuple[str, ...]
    type_document: str
    version: str
    nb_pages: int
    langue: str
    format: str
    groupe_acces: str
    usage_test: str
    remarques: str

    @property
    def est_image(self) -> bool:
        return self.format == "image"

    @property
    def est_scanne(self) -> bool:
        return self.format == "pdf_scanne"


def lire_inventaire(racine_corpus: Path) -> list[DocumentInventorie]:
    """Lit et valide l'inventaire.

    Leve ``ValueError`` avec la liste des problemes : l'ingestion doit echouer
    avant d'ecrire quoi que ce soit, pas a moitie chemin.
    """
    chemin = racine_corpus / "inventaire.csv"
    if not chemin.is_file():
        raise FileNotFoundError(f"inventaire introuvable : {chemin}")

    with chemin.open(encoding="utf-8-sig", newline="") as flux:
        lecteur = csv.DictReader(flux)
        colonnes = tuple(lecteur.fieldnames or ())
        manquantes = [colonne for colonne in COLONNES_ATTENDUES if colonne not in colonnes]
        if manquantes:
            raise ValueError(f"colonnes manquantes dans l'inventaire : {manquantes}")
        lignes = list(lecteur)

    racine = racine_corpus.resolve()
    documents: list[DocumentInventorie] = []
    problemes: list[str] = []
    vus: set[str] = set()

    for numero, ligne in enumerate(lignes, start=2):
        identifiant = ligne["document_id"].strip()
        if not identifiant:
            problemes.append(f"ligne {numero} : document_id vide")
            continue
        if identifiant in vus:
            problemes.append(f"ligne {numero} : document_id en double ({identifiant})")
            continue
        vus.add(identifiant)

        format_document = ligne["format"].strip()
        if format_document not in FORMATS_CONNUS:
            problemes.append(f"{identifiant} : format inconnu ({format_document})")

        chemin_document = (racine_corpus / ligne["fichier"].strip()).resolve()
        if racine not in chemin_document.parents:
            problemes.append(f"{identifiant} : chemin hors du corpus ({chemin_document})")
            continue
        if not chemin_document.is_file():
            problemes.append(f"{identifiant} : fichier absent ({chemin_document})")
            continue

        extension = chemin_document.suffix.lower()
        attendues = {".png", ".jpg", ".jpeg"} if format_document == "image" else {".pdf"}
        if extension not in attendues:
            problemes.append(
                f"{identifiant} : extension {extension} incoherente avec {format_document}"
            )

        try:
            nb_pages = int(ligne["nb_pages"])
        except ValueError:
            problemes.append(f"{identifiant} : nb_pages non entier ({ligne['nb_pages']!r})")
            nb_pages = 1

        equipements = tuple(
            valeur.strip() for valeur in ligne["equipement_id"].split(";") if valeur.strip()
        )
        documents.append(
            DocumentInventorie(
                document_id=identifiant,
                chemin=chemin_document,
                titre=ligne["titre"].strip(),
                famille=ligne["famille_equipement"].strip(),
                equipements=equipements,
                type_document=ligne["type_document"].strip(),
                version=ligne["version"].strip(),
                nb_pages=max(nb_pages, 1),
                langue=ligne["langue"].strip(),
                format=format_document,
                groupe_acces=ligne["groupe_acces"].strip(),
                usage_test=ligne["usage_test"].strip(),
                remarques=ligne["remarques"].strip(),
            )
        )

    if problemes:
        detail = "\n".join(f"  - {probleme}" for probleme in problemes)
        raise ValueError(f"inventaire incoherent ({len(problemes)} probleme(s)) :\n{detail}")

    return documents

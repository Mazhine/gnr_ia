"""Ecriture et relecture des elements extraits (JSON Lines + figures PNG).

Le format JSON Lines est choisi pour une raison simple : il s'ecrit en flux,
se relit ligne par ligne et se diffe contre Git sans bruit. Un seul fichier
``elements.jsonl`` decrit tout ce qui sera indexe ; les figures sont a cote,
nommees d'apres l'identifiant de l'element qui les porte.
"""

from __future__ import annotations

import json
from pathlib import Path

from maintidoc.ingestion.elements import Element


def ecrire_elements(elements: list[Element], chemin: Path) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with chemin.open("w", encoding="utf-8", newline="\n") as flux:
        for element in elements:
            flux.write(json.dumps(element.en_dict(), ensure_ascii=False) + "\n")


def lire_elements(chemin: Path) -> list[Element]:
    elements: list[Element] = []
    with chemin.open(encoding="utf-8") as flux:
        for numero, ligne in enumerate(flux, start=1):
            if not ligne.strip():
                continue
            donnees = json.loads(ligne)
            donnees["equipements"] = tuple(donnees["equipements"])
            if donnees.get("bbox"):
                donnees["bbox"] = tuple(donnees["bbox"])
            try:
                elements.append(Element(**donnees))
            except TypeError as erreur:
                raise ValueError(f"{chemin}:{numero} : element illisible ({erreur})") from erreur
    return elements

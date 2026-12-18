"""Extraction tolerante d'un objet JSON produit par le modele.

Le modele est un modele de langage, pas un generateur de JSON garanti : il
ajoute parfois une phrase avant l'objet, l'entoure de balises Markdown ou
echoue a fermer une accolade. On tolere ces defauts de forme, jamais un contenu
qui ne valide pas le schema Pydantic. Aucun ``eval``, aucun rattrapage par
expression reguliere fantaisiste : le decodeur JSON standard pointe sur la
premiere accolade et lit un objet complet.
"""

from __future__ import annotations

import json
from typing import Any


class SortieModeleInvalide(ValueError):
    """Aucun objet JSON exploitable dans la sortie du modele."""


def extraire_objet_json(texte: str) -> dict[str, Any]:
    texte = texte.strip()
    if texte.startswith("```"):
        premier_saut = texte.find("\n")
        if premier_saut != -1:
            texte = texte[premier_saut + 1 :]
        if texte.rstrip().endswith("```"):
            texte = texte.rstrip()[:-3]

    decodeur = json.JSONDecoder()
    for position, caractere in enumerate(texte):
        if caractere != "{":
            continue
        try:
            objet, _ = decodeur.raw_decode(texte[position:])
        except json.JSONDecodeError:
            continue
        if isinstance(objet, dict):
            return objet
    raise SortieModeleInvalide("aucun objet JSON valide dans la sortie du modele")

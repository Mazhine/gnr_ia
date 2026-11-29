"""Decoupage du texte en passages recherchables.

Deux contraintes se contredisent. Un passage court se compare bien a une
question precise, mais il perd le sujet dont il parle (« seuil fixe a 15 mm »
sans dire de quel appareil). Un passage long garde le contexte, mais dilue le
vecteur et rend la citation moins precise.

Le compromis retenu est structurel, pas mecanique : on ne coupe jamais au
milieu d'une section, et on ne depasse pas ~1100 caracteres (environ 250 mots,
soit un article de manuel ou une etape de procedure). Les tableaux font
exception : un tableau est decoupe par groupes de lignes, avec l'en-tete
repetee, parce qu'une ligne sans ses colonnes ne veut rien dire.
"""

from __future__ import annotations

import re

LIMITE_CARACTERES = 1100
CHEVAUCHEMENT_MAX = 250

_FIN_PHRASE = re.compile(r"(?<=[.!?])\s+")


def normaliser(texte: str) -> str:
    """Espaces et sauts de ligne normalises, sans toucher aux accents."""
    return re.sub(r"\s+", " ", texte).strip()


def _decouper_par_phrases(texte: str, limite: int) -> list[str]:
    """Decoupe un paragraphe trop long, en gardant une phrase de recouvrement.

    Le recouvrement evite qu'une phrase coupee en deux appartienne a aucun
    passage. Il est plafonne : au-dela, on duplique du contenu et on fausse les
    scores de recherche en faveur des documents longs.
    """
    phrases = _FIN_PHRASE.split(texte)
    passages: list[str] = []
    courant = ""

    for index, phrase in enumerate(phrases):
        candidat = f"{courant} {phrase}".strip()
        if courant and len(candidat) > limite:
            passages.append(courant)
            # Recouvrement : la derniere phrase du passage precedent ouvre le
            # suivant, si elle reste raisonnable.
            queue = phrases[index - 1] if index > 0 else ""
            courant = (
                f"{queue} {phrase}".strip() if queue and len(queue) <= CHEVAUCHEMENT_MAX else phrase
            )
        else:
            courant = candidat

    if courant:
        passages.append(courant)
    return passages


def decouper_section(paragraphes: list[str], limite: int = LIMITE_CARACTERES) -> list[str]:
    """Assemble les paragraphes d'une section en passages sous la limite."""
    propres = [normaliser(paragraphe) for paragraphe in paragraphes]
    propres = [paragraphe for paragraphe in propres if paragraphe]
    if not propres:
        return []

    passages: list[str] = []
    courant = ""
    for paragraphe in propres:
        if len(paragraphe) > limite:
            if courant:
                passages.append(courant)
                courant = ""
            passages.extend(_decouper_par_phrases(paragraphe, limite))
            continue
        candidat = f"{courant} {paragraphe}".strip()
        if courant and len(candidat) > limite:
            passages.append(courant)
            courant = paragraphe
        else:
            courant = candidat

    if courant:
        passages.append(courant)
    return passages


def decouper_tableau(lignes: list[list[str]], limite: int = 1800) -> list[str]:
    """Rend un tableau cherchable en texte, par groupes de lignes.

    Le format « a | b » n'est pas une elegance : il garde la correspondance
    colonne / valeur dans un passage lineaire, ce qui suffit a un encodeur et
    reste lisible dans l'interface. L'en-tete est repetee sur chaque groupe.
    """
    entete = [cellule for cellule in lignes[0]] if lignes else []
    corps = [ligne for ligne in lignes[1:]] if len(lignes) > 1 else []
    prefixe = f"{' | '.join(entete)}\n" if entete else ""

    groupes: list[str] = []
    courant: list[str] = []
    taille = len(prefixe)

    for ligne in corps:
        texte_ligne = " | ".join(ligne)
        if courant and taille + len(texte_ligne) > limite:
            groupes.append(prefixe + "\n".join(courant))
            courant = []
            taille = len(prefixe)
        courant.append(texte_ligne)
        taille += len(texte_ligne) + 1

    if courant or not corps:
        groupes.append(prefixe + "\n".join(courant))
    return groupes

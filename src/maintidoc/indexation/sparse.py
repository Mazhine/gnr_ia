"""Ponderation lexicale BM25, stockee comme vecteur sparse Qdrant.

Pourquoi ne pas utiliser le sparse de BGE-M3 : il est expose par FlagEmbedding,
qui impose ``transformers<5``, alors que la chaine d'inference du projet est en
``transformers`` 5.24 (necessaire a SigLIP 2). Plutot que de figer une pile
incompatible pour un seul composant, le lexical est calcule ici en clair :
BM25 sur les tokens du corpus. C'est moins riche qu'un modele appris, mais
transparent, mesurable et suffisant pour les codes d'alarme et references.

Trois choix propres au corpus francophone et aux scans :

- les accents sont retires et les mots sont ramenes a une racine legere
  (pluriels, feminins, terminaisons verbales courantes) : « numerisee » et
  « numerise » se rejoignent, sans dependance a un stemmer externe ;
- l'OCR perd parfois l'apostrophe (« douverture », « labsence ») : le mot
  colle est conserve et sa variante sans elision est ajoutee seulement si la
  forme separee existe deja dans le vocabulaire du corpus ;
- le titre du document recoit un poids de champ separe (BM25F simplifie), car
  il porte l'equipement et la version que le corps d'une page scannee ne
  repete pas toujours.

Les indices Qdrant sont des entiers 32 bits : chaque token est hache avec
BLAKE2b tronque. Une collision additionnerait deux poids, ce qui est rare et
sans consequence grave (deux tokens sur six mille).
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

_MOT = re.compile(r"[a-z0-9]+")
_VOYELLES = frozenset("aeiouy")

# Version du format stocke dans ``bm25.json``. La changer invalide un index
# construit avec une tokenisation differente : mieux vaut refuser de demarrer
# que melanger des vecteurs qui ne parlent pas la meme langue.
VERSION_BM25 = 2

# Poids de champ du titre (BM25F simplifie). Valeur fixe, pas reglee par
# question : le titre est deja present une fois dans le texte indexe, ce poids
# s'ajoute pour compenser les pages OCR longues et bruitees.
POIDS_TITRE = 2.0

# Suffixes francais courants, du plus long au plus court. La racine doit garder
# au moins quatre caracteres pour eviter de reduire un code ou un mot court a
# une collision. Les accents ont deja ete retires avant l'application ; « ees »
# et « ee » traitent feminin et pluriel en une seule passe, pour que
# « numerisee », « numerisees » et « numerise » donnent la meme racine.
_SUFFIXES = (
    "ications",
    "iquement",
    "atrices",
    "ication",
    "ements",
    "ations",
    "ateurs",
    "atrice",
    "euses",
    "aient",
    "ances",
    "ments",
    "ibles",
    "ables",
    "ences",
    "euse",
    "ants",
    "iers",
    "ance",
    "ence",
    "ible",
    "able",
    "ment",
    "ons",
    "ent",
    "ait",
    "ant",
    "ier",
    "ees",
    "es",
    "er",
    "ez",
    "ir",
    "ee",
    "s",
    "e",
    "x",
)


# Mots outils francais. Ils sont de toute facon penalises par l'IDF, mais les
# retirer reduit la taille de l'index sparse et evite les faux partages de
# tokens entre deux documents sans rapport.
_VIDES = frozenset(
    [
        "au",
        "aux",
        "avec",
        "ce",
        "ces",
        "dans",
        "de",
        "des",
        "du",
        "elle",
        "en",
        "et",
        "eux",
        "il",
        "la",
        "le",
        "les",
        "leur",
        "lui",
        "ma",
        "mais",
        "me",
        "meme",
        "mes",
        "moi",
        "mon",
        "ne",
        "nos",
        "notre",
        "nous",
        "on",
        "ou",
        "par",
        "pas",
        "pour",
        "qu",
        "que",
        "qui",
        "sa",
        "se",
        "ses",
        "son",
        "sur",
        "ta",
        "te",
        "tes",
        "toi",
        "ton",
        "tu",
        "un",
        "une",
        "vos",
        "votre",
        "vous",
        "y",
        "est",
        "sont",
        "etre",
        "a",
        "ai",
        "as",
        "ont",
        "avoir",
        "cette",
        "cet",
        "plus",
        "moins",
        "tres",
        "tout",
        "tous",
        "toute",
        "toutes",
    ]
)


def _sans_accent(texte: str) -> str:
    decompose = unicodedata.normalize("NFD", texte.lower())
    return "".join(c for c in decompose if unicodedata.category(c) != "Mn")


def _racine(mot: str) -> str:
    """Racine legere francaise, en une passe (suffixe le plus long d'abord)."""
    if len(mot) <= 3:
        return mot
    for suffixe in _SUFFIXES:
        if mot.endswith(suffixe) and len(mot) - len(suffixe) >= 4:
            return mot[: -len(suffixe)]
    return mot


def jetons(texte: str, *, vocabulaire: Collection[str] | None = None) -> list[str]:
    sans_accent = _sans_accent(texte)
    sortie: list[str] = []
    for mot in _MOT.findall(sans_accent):
        if not (len(mot) > 1 or mot.isdigit()) or mot in _VIDES:
            continue
        formes = [mot]
        # L'OCR omet parfois l'apostrophe : « douverture » ou « labsence ».
        # On garde le token colle et, seulement si la forme separee existe deja
        # dans le vocabulaire du corpus, on ajoute sa variante sans elision.
        # Le filtre evite de fabriquer « efaut » depuis « defaut ».
        if (
            vocabulaire is not None
            and len(mot) >= 5
            and mot[0] in ("d", "l")
            and mot[1] in _VOYELLES
            and _racine(mot[1:]) in vocabulaire
        ):
            formes.append(mot[1:])
        for forme in formes:
            racine = _racine(forme)
            if len(racine) > 1 or racine.isdigit():
                sortie.append(racine)
    return sortie


def _indice(token: str) -> int:
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "little")


@dataclass
class ModeleBM25:
    """Statistiques du corpus, apprises a l'indexation et reutilisees a la requete."""

    k1: float = 1.2
    b: float = 0.75
    longueur_moyenne: float = 1.0
    idf: dict[str, float] = field(default_factory=dict)
    poids_titre: float = POIDS_TITRE

    @classmethod
    def entrainer(
        cls, documents: list[list[str]], *, poids_titre: float = POIDS_TITRE
    ) -> ModeleBM25:
        nombre = len(documents)
        frequences: dict[str, int] = {}
        longueur_totale = 0
        for document in documents:
            longueur_totale += len(document)
            for token in set(document):
                frequences[token] = frequences.get(token, 0) + 1
        idf = {
            token: math.log(1 + (nombre - df + 0.5) / (df + 0.5))
            for token, df in frequences.items()
        }
        return cls(
            longueur_moyenne=max(longueur_totale / max(nombre, 1), 1.0),
            idf=idf,
            poids_titre=poids_titre,
        )

    def vecteur_document(
        self, tokens: list[str], tokens_titre: list[str] | None = None
    ) -> tuple[list[int], list[float]]:
        if not tokens:
            return [], []
        comptes: dict[str, int] = {}
        for token in tokens:
            comptes[token] = comptes.get(token, 0) + 1
        longueur = len(tokens)
        poids: dict[int, float] = {}
        for token, frequence in comptes.items():
            if token not in self.idf:
                continue
            denominateur = frequence + self.k1 * (
                1 - self.b + self.b * longueur / self.longueur_moyenne
            )
            valeur = self.idf[token] * frequence * (self.k1 + 1) / denominateur
            indice = _indice(token)
            poids[indice] = poids.get(indice, 0.0) + valeur
        if tokens_titre and self.poids_titre:
            compte_titre: dict[str, int] = {}
            for token in tokens_titre:
                compte_titre[token] = compte_titre.get(token, 0) + 1
            for token, frequence in compte_titre.items():
                if token not in self.idf:
                    continue
                indice = _indice(token)
                poids[indice] = (
                    poids.get(indice, 0.0)
                    + self.poids_titre * self.idf[token] * frequence
                )
        return list(poids.keys()), list(poids.values())

    def vecteur_requete(self, tokens: list[str]) -> tuple[list[int], list[float]]:
        poids: dict[int, float] = {}
        for token in tokens:
            if token not in self.idf:
                continue
            indice = _indice(token)
            poids[indice] = poids.get(indice, 0.0) + self.idf[token]
        return list(poids.keys()), list(poids.values())

    def en_dict(self) -> dict[str, Any]:
        return {
            "version": VERSION_BM25,
            "k1": self.k1,
            "b": self.b,
            "longueur_moyenne": self.longueur_moyenne,
            "poids_titre": self.poids_titre,
            "idf": self.idf,
        }

    @classmethod
    def depuis_dict(cls, donnees: dict[str, Any]) -> ModeleBM25:
        version = donnees.get("version")
        if version != VERSION_BM25:
            raise ValueError(
                f"modele BM25 obsolete (version {version!r}, attendu {VERSION_BM25}) : "
                "relancer l'indexation"
            )
        return cls(
            k1=float(donnees.get("k1", 1.2)),
            b=float(donnees.get("b", 0.75)),
            longueur_moyenne=float(donnees.get("longueur_moyenne", 1.0)),
            poids_titre=float(donnees.get("poids_titre", POIDS_TITRE)),
            idf={str(cle): float(valeur) for cle, valeur in donnees.get("idf", {}).items()},
        )

"""Ponderation lexicale BM25, stockee comme vecteur sparse Qdrant.

Pourquoi ne pas utiliser le sparse de BGE-M3 : il est expose par FlagEmbedding,
qui impose ``transformers<5``, alors que la chaine d'inference du projet est en
``transformers`` 5.24 (necessaire a SigLIP 2). Plutot que de figer une pile
incompatible pour un seul composant, le lexical est calcule ici en clair :
BM25 sur les tokens du corpus. C'est moins riche qu'un modele appris, mais
transparent, mesurable et suffisant pour les codes d'alarme et references.

Les indices Qdrant sont des entiers 32 bits : chaque token est hache avec
BLAKE2b tronque. Une collision additionnerait deux poids, ce qui est rare et
sans consequence grave (deux tokens sur six mille).
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_MOT = re.compile(r"[a-z0-9]+")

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


def jetons(texte: str) -> list[str]:
    decompose = unicodedata.normalize("NFD", texte.lower())
    sans_accent = "".join(c for c in decompose if unicodedata.category(c) != "Mn")
    return [
        mot
        for mot in _MOT.findall(sans_accent)
        if (len(mot) > 1 or mot.isdigit()) and mot not in _VIDES
    ]


def _indice(token: str) -> int:
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "little")


@dataclass
class ModeleBM25:
    """Statistiques du corpus, apprises a l'indexation et reutilisees a la requete."""

    k1: float = 1.2
    b: float = 0.75
    longueur_moyenne: float = 1.0
    idf: dict[str, float] = field(default_factory=dict)

    @classmethod
    def entrainer(cls, documents: list[list[str]]) -> ModeleBM25:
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
        )

    def vecteur_document(self, tokens: list[str]) -> tuple[list[int], list[float]]:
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
            "k1": self.k1,
            "b": self.b,
            "longueur_moyenne": self.longueur_moyenne,
            "idf": self.idf,
        }

    @classmethod
    def depuis_dict(cls, donnees: dict[str, Any]) -> ModeleBM25:
        return cls(
            k1=float(donnees.get("k1", 1.2)),
            b=float(donnees.get("b", 0.75)),
            longueur_moyenne=float(donnees.get("longueur_moyenne", 1.0)),
            idf={str(cle): float(valeur) for cle, valeur in donnees.get("idf", {}).items()},
        )

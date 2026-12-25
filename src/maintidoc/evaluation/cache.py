"""Cache de resultats de recherche pour rejouer une campagne sous 10 Gio.

Les encodeurs (BGE-M3 + SigLIP 2) et le serveur llama.cpp ne tiennent pas
ensemble sous 10 Gio de memoire privee sur la machine de developpement. La
phase de precalcul calcule les recherches avec les vrais encodeurs, puis les
libere ; la phase d'execution restitue les resultats et rejoue leur duree pour
que les budgets et les latences restent ceux de la chaine complete.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from maintidoc.recherche.fusion import Resultat

CHAMPS_RESULTAT = (
    "element_id",
    "document_id",
    "titre",
    "page",
    "type_element",
    "section",
    "texte",
    "score",
    "image_path",
    "famille",
)


def cle_recherche(
    identifiant: str,
    question: str,
    photo: bytes | None = None,
    limite: int = 5,
    configuration: str = "hybride",
) -> str:
    empreinte = hashlib.sha256(photo).hexdigest() if photo else ""
    brut = json.dumps(
        [identifiant, question, empreinte, limite, configuration], ensure_ascii=False
    )
    return hashlib.sha256(brut.encode("utf-8")).hexdigest()


def serialiser(resultats: list[Resultat], duree_s: float) -> dict[str, Any]:
    return {
        "duree_s": round(duree_s, 6),
        "resultats": [
            {champ: getattr(resultat, champ) for champ in CHAMPS_RESULTAT}
            for resultat in resultats
        ],
    }


def deserialiser(entree: dict[str, Any]) -> tuple[list[Resultat], float]:
    resultats = [
        Resultat(**{champ: element.get(champ) for champ in CHAMPS_RESULTAT})
        for element in entree["resultats"]
    ]
    return resultats, float(entree["duree_s"])


class RechercheurCache:
    """Restitue les resultats precalcules et rejoue leur duree reelle."""

    def __init__(self, chemin_cache: Path) -> None:
        self.chemin = chemin_cache
        self._entrees: dict[str, dict[str, Any]] = json.loads(
            chemin_cache.read_text(encoding="utf-8")
        )
        self.appels = 0
        self.manques: list[str] = []

    def precharger(self) -> None:
        return None

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
    ) -> list[Resultat]:
        cle = cle_recherche(identifiant, question, photo, limite, configuration)
        if cle not in self._entrees:
            self.manques.append(question)
            raise RuntimeError(
                f"recherche absente du cache memoire : {identifiant} / {question!r}"
            )
        resultats, duree = deserialiser(self._entrees[cle])
        self.appels += 1
        if duree > 0:
            time.sleep(duree)
        return resultats

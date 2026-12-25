"""Evaluation des 150 scenarios : schema, cache de recherche et indicateurs.

Le module ne depend ni de Qdrant ni du VLM : il decrit les scenarios, lit et
ecrit leur representation JSONL et fournit les briques de cache utilisees par le
runner pour rester sous le plafond memoire de 10 Gio.
"""

from __future__ import annotations

from maintidoc.evaluation.cache import RechercheurCache, cle_recherche, serialiser
from maintidoc.evaluation.scenarios import (
    CATEGORIES,
    CATEGORIES_ATTENDUES,
    MODES,
    Scenario,
    charger_scenarios,
    ecrire_scenarios,
    valider_scenarios,
)

__all__ = [
    "CATEGORIES",
    "CATEGORIES_ATTENDUES",
    "MODES",
    "RechercheurCache",
    "Scenario",
    "charger_scenarios",
    "cle_recherche",
    "ecrire_scenarios",
    "serialiser",
    "valider_scenarios",
]

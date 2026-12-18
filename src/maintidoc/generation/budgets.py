"""Budgets d'execution appliques par le code, pas par le prompt.

Le cahier des charges fixe trois plafonds par demande : 3 appels MCP, 6 appels
au modele et 60 secondes de traitement automatique. Les faire respecter par une
consigne dans le prompt serait une intention ; les compter ici est une garantie.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


class BudgetDepasse(RuntimeError):
    """Une limite de la demande est atteinte : on s'arrete proprement."""


@dataclass
class Budget:
    max_mcp: int = 3
    max_modeles: int = 6
    max_secondes: float = 60.0
    mcp: int = 0
    modeles: int = 0
    debut: float = field(default_factory=time.monotonic)

    @property
    def ecoulees(self) -> float:
        return time.monotonic() - self.debut

    def restant_modele(self) -> int:
        return max(0, self.max_modeles - self.modeles)

    def appeler_modele(self) -> None:
        self.verifier_temps()
        if self.modeles >= self.max_modeles:
            raise BudgetDepasse(
                f"budget de {self.max_modeles} appels au modele atteint pour cette demande"
            )
        self.modeles += 1

    def appeler_mcp(self) -> None:
        self.verifier_temps()
        if self.mcp >= self.max_mcp:
            raise BudgetDepasse(
                f"budget de {self.max_mcp} appels MCP atteint pour cette demande"
            )
        self.mcp += 1

    def verifier_temps(self) -> None:
        if self.ecoulees > self.max_secondes:
            raise BudgetDepasse(
                f"budget de {self.max_secondes:.0f} s depasse ({self.ecoulees:.1f} s)"
            )

    def en_dict(self) -> dict[str, object]:
        return {
            "max_mcp": self.max_mcp,
            "max_modeles": self.max_modeles,
            "max_secondes": self.max_secondes,
            "mcp": self.mcp,
            "modeles": self.modeles,
            "debut": self.debut,
        }

    @classmethod
    def depuis_dict(cls, valeurs: dict[str, object] | None) -> Budget:
        valeurs = valeurs or {}
        return cls(
            max_mcp=_entier(valeurs.get("max_mcp"), 3),
            max_modeles=_entier(valeurs.get("max_modeles"), 6),
            max_secondes=_reel(valeurs.get("max_secondes"), 60.0),
            mcp=_entier(valeurs.get("mcp"), 0),
            modeles=_entier(valeurs.get("modeles"), 0),
            debut=_reel(valeurs.get("debut"), time.monotonic()),
        )


def _entier(valeur: object, defaut: int) -> int:
    if isinstance(valeur, (int, float, str)):
        return int(valeur)
    return defaut


def _reel(valeur: object, defaut: float) -> float:
    if isinstance(valeur, (int, float, str)):
        return float(valeur)
    return defaut

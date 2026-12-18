"""Parc d'equipements expose par le serveur MCP de demonstration.

Le fichier ``config/equipements.yaml`` est volontairement lisible sans Python :
un auditeur peut verifier quels equipements existent et quel groupe documentaire
y donne acces. Un identifiant inconnu est refuse, pas traite comme un equipement
autorise par defaut.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from maintidoc.config import PROJECT_ROOT

CHEMIN_EQUIPEMENTS = PROJECT_ROOT / "config" / "equipements.yaml"


@dataclass(frozen=True)
class Equipement:
    identifiant: str
    libelle: str
    famille: str
    groupe_acces: str


def charger_equipements(chemin: Path | None = None) -> dict[str, Equipement]:
    donnees = yaml.safe_load((chemin or CHEMIN_EQUIPEMENTS).read_text(encoding="utf-8")) or {}
    equipements: dict[str, Equipement] = {}
    for identifiant, brut in (donnees.get("equipements") or {}).items():
        equipements[str(identifiant)] = Equipement(
            identifiant=str(identifiant),
            libelle=str(brut.get("libelle", identifiant)),
            famille=str(brut.get("famille", "")),
            groupe_acces=str(brut.get("groupe_acces", "")),
        )
    if not equipements:
        raise ValueError("aucun equipement declare dans config/equipements.yaml")
    return equipements

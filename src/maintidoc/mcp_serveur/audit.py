"""Journal d'audit du serveur MCP : metadonnees seulement.

Aucun titre, aucune description, aucune question n'est ecrit ici : le journal
sert a savoir *qui* a appele *quoi*, pas a conserver le contenu des echanges
(docs/scope.md). Le detail d'un ticket reste dans la base du service de
maintenance ; l'audit garde l'identifiant, l'utilisateur et l'horodatage.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path


class AuditJSONL:
    def __init__(self, chemin: Path) -> None:
        self.chemin = chemin
        self._verrou = threading.Lock()

    def enregistrer(self, evenement: str, **metadonnees: object) -> None:
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        ligne = {
            "horodatage": datetime.now(UTC).isoformat(timespec="seconds"),
            "evenement": evenement,
            **metadonnees,
        }
        with self._verrou, self.chemin.open("a", encoding="utf-8") as flux:
            flux.write(json.dumps(ligne, ensure_ascii=False) + "\n")

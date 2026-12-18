"""Service de maintenance de demonstration : schema SQLite et jeu fictif.

Le serveur MCP expose un service *externe* au corpus documentaire. Pour rester
hermetique et lancable hors Docker, il stocke ses quelques lignes dans un
fichier SQLite local (``data/maintenance/maintenance.db``). Le journal d'audit
du projet, lui, reste dans PostgreSQL quand il est disponible.

Les donnees sont fictives, sans donnee personnelle reelle. Les interventions
de 2025 sur ASC-A-01 et PA-01 reprennent celles des carnets du corpus pour que
la demonstration soit coherente entre le document et l'historique MCP ; les
autres equipements ont un historique plus court, suffisant pour tester les
droits d'acces et les tickets.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS interventions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipement_id TEXT NOT NULL,
    date TEXT NOT NULL,
    type TEXT NOT NULL,
    description TEXT NOT NULL,
    technicien TEXT NOT NULL,
    duree_min INTEGER NOT NULL,
    statut TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interventions_equipement
    ON interventions (equipement_id, date DESC);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipement_id TEXT NOT NULL,
    titre TEXT NOT NULL,
    description TEXT NOT NULL,
    statut TEXT NOT NULL,
    cree_le TEXT NOT NULL,
    cree_par TEXT NOT NULL,
    empreinte_approbation TEXT NOT NULL,
    cle_idempotence TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS jetons_utilises (
    nonce TEXT PRIMARY KEY,
    ticket_id INTEGER NOT NULL,
    utilise_le TEXT NOT NULL
);
"""

# (equipement, date, type, description, technicien, duree_min, statut)
INTERVENTIONS: tuple[tuple[str, str, str, str, str, int, str], ...] = (
    ("ASC-A-01", "2025-01-14", "Correctif", "Code 33 - Réglage du capteur de position, essai de nivellement", "Karim B.", 70, "Clôturée"),
    ("ASC-A-01", "2025-02-03", "Correctif", "Code 51 - Nettoyage du contact de verrouillage palier 4", "Nadia L.", 45, "Clôturée"),
    ("ASC-A-01", "2025-03-11", "Préventif", "Entretien mensuel, appoint d'huile réducteur", "Karim B.", 90, "Clôturée"),
    ("ASC-A-01", "2025-04-02", "Correctif", "Code 42 - Arrêt thermique après surcharge, contrôle de charge", "Nadia L.", 120, "Clôturée"),
    ("ASC-A-01", "2025-05-19", "Correctif", "Code 33 - Remplacement du capteur de position", "Karim B.", 80, "Clôturée"),
    ("ASC-A-01", "2025-06-07", "Correctif", "Code 12 - Reprise de connecteur sur câble de voyage", "Nadia L.", 135, "Clôturée"),
    ("ASC-A-01", "2025-07-23", "Préventif", "Entretien mensuel, contrôle des patins", "Karim B.", 75, "Clôturée"),
    ("ASC-A-01", "2025-09-05", "Correctif", "Code 51 - Réglage du pêne de serrure palier 4", "Nadia L.", 50, "Clôturée"),
    ("ASC-A-01", "2026-11-28", "Préventif", "Contrôle annuel du parachute et des câbles", "Karim B.", 115, "Clôturée"),
    ("PA-01", "2025-01-21", "Correctif", "Code 12 - Nettoyage des lentilles, réalignement du faisceau", "Karim B.", 40, "Clôturée"),
    ("PA-01", "2025-02-10", "Correctif", "Code 33 - Réglage de la came de fin de course d'ouverture", "Sofiane M.", 65, "Clôturée"),
    ("PA-01", "2025-03-04", "Préventif", "Entretien trimestriel, nettoyage du rail", "Karim B.", 90, "Clôturée"),
    ("PA-01", "2025-04-15", "Correctif", "Code 42 - Frottement du vantail droit, nettoyage du rail", "Sofiane M.", 110, "Clôturée"),
    ("PA-01", "2025-05-27", "Correctif", "Code 51 - Vantail gauche en défaut de fermeture, réglage", "Karim B.", 55, "Clôturée"),
    ("PA-01", "2025-06-18", "Correctif", "Code 88 - Remplacement de la batterie de secours", "Sofiane M.", 70, "Clôturée"),
    ("PA-01", "2025-08-12", "Correctif", "Code 12 - Cellule désalignée après choc de chariot", "Karim B.", 35, "Clôturée"),
    ("PA-01", "2025-09-23", "Correctif", "Code 42 - Nettoyage du rail, graissage des galets", "Sofiane M.", 80, "Clôturée"),
    ("ASC-A-02", "2026-02-18", "Préventif", "Entretien semestriel des guides et patins", "Karim B.", 85, "Clôturée"),
    ("ASC-A-02", "2026-06-04", "Correctif", "Code 12 - Remise en place du connecteur cabine", "Nadia L.", 60, "Clôturée"),
    ("ASC-A-02", "2026-10-22", "Diagnostic", "Bruit en fin de course haute, contrôle visuel", "Nadia L.", 45, "Clôturée"),
    ("ASC-B-01", "2026-01-30", "Préventif", "Contrôle des serrures de paliers et de l'éclairage cabine", "Karim B.", 95, "Clôturée"),
    ("ASC-B-01", "2026-07-09", "Correctif", "Code 51 - Recalage du contact de verrouillage", "Nadia L.", 55, "Clôturée"),
    ("MC-01", "2026-03-12", "Préventif", "Vérification du niveau d'huile et des guides", "Karim B.", 70, "Clôturée"),
    ("MC-01", "2026-09-17", "Diagnostic", "Contrôle du jeu de porte après réclamation", "Nadia L.", 40, "Clôturée"),
    ("PA-02", "2026-02-25", "Préventif", "Nettoyage des cellules et essai de fermeture", "Sofiane M.", 50, "Clôturée"),
    ("PA-02", "2026-08-19", "Correctif", "Code 12 - Réalignement de la cellule de sécurité", "Karim B.", 35, "Clôturée"),
    ("PG-01", "2026-04-07", "Préventif", "Graissage des galets et contrôle de la batterie", "Sofiane M.", 75, "Clôturée"),
    ("PG-01", "2026-11-03", "Diagnostic", "Batterie de secours faible après coupure", "Sofiane M.", 30, "Clôturée"),
    ("PB-01", "2026-05-14", "Préventif", "Entretien trimestriel du rail et des butées", "Karim B.", 65, "Clôturée"),
)

TICKETS: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "ASC-A-01",
        "Voyant défaut orange persistant après réarmement",
        "Le voyant orange reste allumé après réarmement. Vérifier la cohérence avec le code affiché avant toute intervention.",
        "ouvert",
        "2026-12-10T08:15:00+00:00",
        "tech_asc_01",
    ),
    (
        "PA-02",
        "Temporisation de fermeture à confirmer",
        "La temporisation observée diffère entre deux sources documentaires. Confirmer la version applicable avant réglage.",
        "ouvert",
        "2026-12-12T14:40:00+00:00",
        "tech_portes_01",
    ),
    (
        "PG-01",
        "Batterie de secours à remplacer",
        "Batterie de secours faible signalée lors du contrôle du 3 novembre. Prévoir remplacement et essai après pose.",
        "ouvert",
        "2026-12-14T09:05:00+00:00",
        "tech_portes_01",
    ),
    (
        "MC-01",
        "Contrôle de la charge nominale",
        "Vérifier la plaque de charge et la documentation du monte-charge avant remise en service.",
        "ouvert",
        "2026-12-15T16:20:00+00:00",
        "resp_maintenance",
    ),
)


def connexion(chemin: Path) -> sqlite3.Connection:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    cnx = sqlite3.connect(chemin, timeout=10)
    cnx.row_factory = sqlite3.Row
    return cnx


def initialiser(chemin: Path) -> None:
    """Cree le schema et insere le jeu fictif une seule fois."""
    with connexion(chemin) as cnx:
        cnx.executescript(SCHEMA)
        deja = cnx.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]
        if deja:
            return
        cnx.executemany(
            "INSERT INTO interventions "
            "(equipement_id, date, type, description, technicien, duree_min, statut) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            INTERVENTIONS,
        )
        cnx.executemany(
            "INSERT INTO tickets "
            "(equipement_id, titre, description, statut, cree_le, cree_par, "
            " empreinte_approbation, cle_idempotence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (equipement, titre, description, statut, cree_le, cree_par, "graine", f"graine-{index}")
                for index, (equipement, titre, description, statut, cree_le, cree_par) in enumerate(
                    TICKETS, start=1
                )
            ],
        )


def maintenant_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")

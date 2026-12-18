"""Service de maintenance : autorisation et operations exposees par MCP.

Toute operation verifie les droits ici, cote serveur, a partir de l'identite
transmise par le transport et de ``config/equipements.yaml``. Le client MCP
n'est jamais cru sur parole : meme un appel direct a ``creer_ticket`` sans jeton
valide est refuse.

L'identite de l'utilisateur est fixee par le serveur MCP a partir de l'en-tete
HTTP de la requete (middleware), pas par un argument d'outil : un client ne peut
pas se declarer « responsable » le temps d'un appel.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.mcp_serveur import donnees
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.equipements import Equipement, charger_equipements
from maintidoc.mcp_serveur.jetons import JetonInvalide, verifier

LONGUEUR_TITRE_MAX = 120
LONGUEUR_DESCRIPTION_MAX = 2000


class ValeurInvalide(ValueError):
    """Un argument de ticket ne respecte pas les bornes attendues."""


class ServiceMaintenance:
    def __init__(
        self,
        chemin_db: Path,
        annuaire: AnnuaireUtilisateurs,
        *,
        secret: str,
        equipements: dict[str, Equipement] | None = None,
        audit: AuditJSONL | None = None,
        horloge: Callable[[], datetime] | None = None,
    ) -> None:
        self.chemin_db = chemin_db
        self.annuaire = annuaire
        self.secret = secret
        self.equipements = equipements or charger_equipements()
        self.audit = audit or AuditJSONL(chemin_db.with_name("audit_mcp.jsonl"))
        self._horloge = horloge or (lambda: datetime.now(UTC))
        donnees.initialiser(chemin_db)

    # --- Autorisation -----------------------------------------------------

    def _utilisateur(self, identifiant: str) -> None:
        try:
            personne = self.annuaire.utilisateur(identifiant)
        except AccesRefuse:
            raise AccesRefuse("utilisateur inconnu") from None
        if not self.annuaire.groupes_de_documents_autorises(personne):
            raise AccesRefuse("aucun groupe de documents autorise pour cet utilisateur")

    def autoriser(self, identifiant: str, equipement_id: str) -> Equipement:
        self._utilisateur(identifiant)
        equipement = self.equipements.get(equipement_id)
        personne = self.annuaire.utilisateur(identifiant)
        if equipement is None or not self.annuaire.peut_lire(personne, equipement.groupe_acces):
            raise AccesRefuse(f"accès refusé à l'équipement {equipement_id}")
        return equipement

    # --- Outils MCP -------------------------------------------------------

    def historique(self, identifiant: str, equipement_id: str, limite: int = 10) -> dict[str, object]:
        equipement = self.autoriser(identifiant, equipement_id)
        limite = max(1, min(int(limite), 50))
        with donnees.connexion(self.chemin_db) as cnx:
            lignes = cnx.execute(
                "SELECT id, date, type, description, technicien, duree_min, statut "
                "FROM interventions WHERE equipement_id = ? ORDER BY date DESC, id DESC LIMIT ?",
                (equipement_id, limite),
            ).fetchall()
        self.audit.enregistrer(
            "get_equipment_history",
            utilisateur=identifiant,
            equipement=equipement_id,
            resultats=len(lignes),
        )
        return {
            "source": "mcp",
            "equipement_id": equipement_id,
            "libelle": equipement.libelle,
            "interventions": [dict(ligne) for ligne in lignes],
            "nombre": len(lignes),
        }

    def tickets_ouverts(self, identifiant: str, equipement_id: str) -> dict[str, object]:
        equipement = self.autoriser(identifiant, equipement_id)
        with donnees.connexion(self.chemin_db) as cnx:
            lignes = cnx.execute(
                "SELECT id, equipement_id, titre, statut, cree_le FROM tickets "
                "WHERE equipement_id = ? AND statut = 'ouvert' ORDER BY cree_le DESC, id DESC",
                (equipement_id,),
            ).fetchall()
        self.audit.enregistrer(
            "get_open_tickets",
            utilisateur=identifiant,
            equipement=equipement_id,
            resultats=len(lignes),
        )
        return {
            "source": "mcp",
            "equipement_id": equipement_id,
            "libelle": equipement.libelle,
            "tickets": [dict(ligne) for ligne in lignes],
            "nombre": len(lignes),
        }

    def creer_ticket(
        self,
        identifiant: str,
        equipement_id: str,
        titre: str,
        description: str,
        approval_token: str,
    ) -> dict[str, object]:
        self.autoriser(identifiant, equipement_id)
        titre = str(titre).strip()
        description = str(description).strip()
        if not 5 <= len(titre) <= LONGUEUR_TITRE_MAX:
            raise ValeurInvalide(f"titre attendu entre 5 et {LONGUEUR_TITRE_MAX} caracteres")
        if not 10 <= len(description) <= LONGUEUR_DESCRIPTION_MAX:
            raise ValeurInvalide(
                f"description attendue entre 10 et {LONGUEUR_DESCRIPTION_MAX} caracteres"
            )
        charge = verifier(
            self.secret,
            str(approval_token),
            utilisateur=identifiant,
            equipement_id=equipement_id,
            titre=titre,
            description=description,
            maintenant=self._horloge().timestamp(),
        )

        cree_le = self._horloge().isoformat(timespec="seconds")
        with donnees.connexion(self.chemin_db) as cnx:
            existant = cnx.execute(
                "SELECT * FROM tickets WHERE cle_idempotence = ?",
                (charge.cle_idempotence,),
            ).fetchone()
            if existant is not None:
                self.audit.enregistrer(
                    "create_ticket_idempotent",
                    utilisateur=identifiant,
                    equipement=equipement_id,
                    ticket_id=int(existant["id"]),
                )
                return _ticket(existant, deja_cree=True)

            deja_utilise = cnx.execute(
                "SELECT 1 FROM jetons_utilises WHERE nonce = ?", (charge.nonce,)
            ).fetchone()
            if deja_utilise is not None:
                raise JetonInvalide("jeton deja consomme")

            curseur = cnx.execute(
                "INSERT INTO tickets (equipement_id, titre, description, statut, cree_le, "
                " cree_par, empreinte_approbation, cle_idempotence) "
                "VALUES (?, ?, ?, 'ouvert', ?, ?, ?, ?)",
                (
                    equipement_id,
                    titre,
                    description,
                    cree_le,
                    identifiant,
                    charge.empreinte_contenu,
                    charge.cle_idempotence,
                ),
            )
            ticket_id = int(curseur.lastrowid or 0)
            cnx.execute(
                "INSERT INTO jetons_utilises (nonce, ticket_id, utilise_le) VALUES (?, ?, ?)",
                (charge.nonce, ticket_id, cree_le),
            )
            ligne = cnx.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()

        self.audit.enregistrer(
            "create_ticket",
            utilisateur=identifiant,
            equipement=equipement_id,
            ticket_id=ticket_id,
            nonce=charge.nonce[:8],
        )
        return _ticket(ligne, deja_cree=False)


def _ticket(ligne: Any, *, deja_cree: bool) -> dict[str, object]:
    donnees_ligne: dict[str, Any] = dict(ligne)
    return {
        "source": "mcp",
        "id": int(donnees_ligne["id"]),
        "equipement_id": str(donnees_ligne["equipement_id"]),
        "titre": str(donnees_ligne["titre"]),
        "description": str(donnees_ligne["description"]),
        "statut": str(donnees_ligne["statut"]),
        "cree_le": str(donnees_ligne["cree_le"]),
        "cree_par": str(donnees_ligne["cree_par"]),
        "deja_cree": deja_cree,
    }

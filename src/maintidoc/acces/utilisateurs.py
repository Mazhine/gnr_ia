"""Annuaire des utilisateurs fictifs et calcul des droits de lecture.

Le contrôle d'accès repose sur une règle simple : un document porte un groupe
propriétaire, un groupe peut en lire une liste. Les deux sont dans
``config/utilisateurs.yaml``. Ce module ne fait que traduire cette règle en
liste de groupes de documents, c'est-à-dire en une condition Qdrant.

Pourquoi une liste de groupes de documents plutôt qu'un booléen « autorisé » :
Qdrant filtre sur la charge utile avant de calculer les scores. On ne peut donc
pas décider après coup ; il faut exprimer le droit sous la forme d'un filtre.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from maintidoc.config import PROJECT_ROOT

ANNUAIRE_PAR_DEFAUT = PROJECT_ROOT / "config" / "utilisateurs.yaml"


class AccesRefuse(PermissionError):
    """Levée quand l'utilisateur n'a aucun droit sur la ressource demandée."""


class UtilisateurInconnu(AccesRefuse):
    """Identifiant absent de l'annuaire : refus, jamais de compte anonyme."""


@dataclass(frozen=True)
class Utilisateur:
    identifiant: str
    nom: str
    groupes: tuple[str, ...]


class AnnuaireUtilisateurs:
    """Chargement et interrogation de l'annuaire.

    Le fichier est lu une fois au démarrage. Un groupe qui n'apparaît pas dans
    la section ``groupes`` ne donne aucun droit : le système échoue en mode
    fermé, y compris si quelqu'un ajoute un groupe au fichier sans y associer
    de règle.
    """

    def __init__(self, chemin: Path | None = None) -> None:
        self.chemin = chemin or ANNUAIRE_PAR_DEFAUT
        donnees = yaml.safe_load(self.chemin.read_text(encoding="utf-8")) or {}
        self._utilisateurs = {
            entree["identifiant"]: Utilisateur(
                identifiant=entree["identifiant"],
                nom=entree.get("nom", entree["identifiant"]),
                groupes=tuple(entree.get("groupes") or ()),
            )
            for entree in donnees.get("utilisateurs", [])
        }
        self._regles: dict[str, tuple[str, ...]] = {
            nom: tuple(regle.get("voit") or ())
            for nom, regle in (donnees.get("groupes") or {}).items()
        }

    def lister(self) -> tuple[Utilisateur, ...]:
        return tuple(self._utilisateurs.values())

    def utilisateur(self, identifiant: str) -> Utilisateur:
        try:
            return self._utilisateurs[identifiant]
        except KeyError as erreur:
            raise UtilisateurInconnu(identifiant) from erreur

    def groupes_de_documents_autorises(self, utilisateur: Utilisateur) -> tuple[str, ...]:
        """Groupes de documents que cet utilisateur peut lire.

        L'union est ordonnée et dédoublonnée pour que le filtre Qdrant soit
        stable d'une requête à l'autre (utile pour comparer les journaux).
        """
        autorises: list[str] = []
        for groupe in utilisateur.groupes:
            for groupe_document in self._regles.get(groupe, ()):
                if groupe_document not in autorises:
                    autorises.append(groupe_document)
        return tuple(autorises)

    def peut_lire(self, utilisateur: Utilisateur, groupe_document: str) -> bool:
        return groupe_document in self.groupes_de_documents_autorises(utilisateur)

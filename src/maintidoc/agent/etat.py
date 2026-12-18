"""Etat partage du graphe agentique.

Tout l'etat est serialisable en JSON (dicts et scalaires), y compris la photo en
base64 : le checkpointer LangGraph peut ainsi suspendre le graphe en attente
d'approbation humaine puis le reprendre sans perdre le brouillon. Les objets
metier (Resultat, DossierPreuves) sont convertis aux frontieres des noeuds.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class Intention(TypedDict, total=False):
    equipement_id: str | None
    demande_historique: bool
    demande_ticket: bool
    consultation_tickets: bool
    motif_hors_role: str | None


class EtatAgent(TypedDict, total=False):
    identifiant: str
    question: str
    photo_b64: str | None
    intention: Intention
    sources: list[dict[str, Any]]
    dossier: dict[str, Any] | None
    analyse_visuelle: dict[str, Any] | None
    historique: dict[str, Any] | None
    tickets_ouverts: list[dict[str, Any]]
    reponse: dict[str, Any] | None
    verifications: list[dict[str, Any]]
    modele: str
    version_prompt: str
    backend: str
    brouillon: dict[str, Any] | None
    approbation: dict[str, Any] | None
    ticket: dict[str, Any] | None
    budget: dict[str, Any]
    erreur: str | None
    etapes: Annotated[list[dict[str, Any]], operator.add]

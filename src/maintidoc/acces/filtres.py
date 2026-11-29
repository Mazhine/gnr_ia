"""Filtres Qdrant deduits des droits d'un utilisateur.

Tout passe par une condition de charge utile : le filtre est transmis a Qdrant
au moment de la recherche, ce qui exclut les points avant le calcul des scores.
Il n'existe volontairement aucune fonction « retirer les resultats interdits »
apres coup : un tel filet de securite finirait par etre oublie sur un nouveau
point d'entree.
"""

from __future__ import annotations

from qdrant_client import models

from maintidoc.acces.utilisateurs import AccesRefuse


def filtre_groupes(groupes_documents: tuple[str, ...]) -> models.Filter:
    """Condition « le document appartient a l'un de ces groupes ».

    Un utilisateur sans droit ne doit pas etre traduit en « aucun filtre » :
    c'est l'erreur classique qui ouvre tout le corpus. On leve une exception
    avant d'atteindre Qdrant.
    """
    if not groupes_documents:
        raise AccesRefuse("aucun groupe de documents autorise pour cet utilisateur")
    return models.Filter(
        must=[
            models.FieldCondition(
                key="groupes_acces",
                match=models.MatchAny(any=list(groupes_documents)),
            )
        ]
    )


def filtre_element(element_id: str, groupes_documents: tuple[str, ...]) -> models.Filter:
    """Filtre d'acces a un element precis (page, figure, extrait)."""
    base = filtre_groupes(groupes_documents)
    base.must.append(
        models.FieldCondition(key="element_id", match=models.MatchValue(value=element_id))
    )
    return base

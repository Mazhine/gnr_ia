"""Metriques de classement et lecture des triplets pour l'evaluation du reranker.

Les fonctions sont pures (listes de pertinences binaires) pour etre testees
sans GPU, sans Qdrant et sans modele. La pertinence est binaire : un resultat
est pertinent s'il porte sur l'element positif attendu (ou, pour le controle
secondaire, sur la page attendue).
"""

from __future__ import annotations

import math
from typing import Any

from maintidoc.recherche.fusion import Resultat


def ndcg_at_k(pertinences: list[int], k: int) -> float:
    """nDCG@k a gains binaires.

    ``pertinences`` est la liste des 0/1 dans l'ordre des resultats retournes.
    Le DCG ideal place tous les pertinents en tete.
    """
    if k <= 0:
        return 0.0
    top = pertinences[:k]
    dcg = sum(
        gain / math.log2(rang + 1)
        for rang, gain in enumerate(top, start=1)
        if gain
    )
    n_relevants = min(sum(1 for valeur in pertinences if valeur), k)
    idcg = sum(1.0 / math.log2(rang + 1) for rang in range(1, n_relevants + 1))
    return dcg / idcg if idcg > 0 else 0.0


def mrr_at_k(pertinences: list[int], k: int) -> float:
    """Reciprocal Rank @ k : 1/rang du premier pertinent, 0 sinon."""
    for rang, gain in enumerate(pertinences[:k], start=1):
        if gain:
            return 1.0 / rang
    return 0.0


def recall_at_k(pertinences: list[int], k: int, total_relevants: int | None = None) -> float:
    """Recall@k : pertinents trouves dans le top k / pertinents attendus."""
    total = total_relevants if total_relevants is not None else sum(1 for v in pertinences if v)
    if total <= 0:
        return 0.0
    return sum(1 for valeur in pertinences[:k] if valeur) / total


def pertinence_element(
    resultats: list[Resultat], element_id: str
) -> list[int]:
    return [1 if resultat.element_id == element_id else 0 for resultat in resultats]


def pertinence_page(
    resultats: list[Resultat], document_id: str, page: int
) -> list[int]:
    return [
        1 if resultat.document_id == document_id and resultat.page == page else 0
        for resultat in resultats
    ]


def rang_premier(pertinences: list[int]) -> int | None:
    for rang, gain in enumerate(pertinences, start=1):
        if gain:
            return rang
    return None


def moyenne(valeurs: list[float]) -> float:
    return sum(valeurs) / len(valeurs) if valeurs else 0.0


def _entier_ou_none(valeur: object) -> int | None:
    if valeur is None or valeur == "":
        return None
    return int(str(valeur))


def agreger(
    lignes: list[dict[str, Any]],
    *,
    mode: str,
    configuration: str,
) -> dict[str, Any]:
    """Agrege les lignes d'evaluation d'une configuration."""
    sous = [
        ligne
        for ligne in lignes
        if str(ligne["mode"]) == mode and str(ligne["configuration"]) == configuration
    ]
    if not sous:
        return {"n": 0}
    rangs = [_entier_ou_none(ligne["rang_element"]) for ligne in sous]
    rangs_page = [_entier_ou_none(ligne["rang_page"]) for ligne in sous]
    resultat: dict[str, Any] = {
        "n": len(sous),
        "ndcg_5": moyenne([float(ligne["ndcg_5"]) for ligne in sous]),
        "mrr_10": moyenne([float(ligne["mrr_10"]) for ligne in sous]),
        "recall_5": moyenne([float(ligne["recall_5"]) for ligne in sous]),
        "ndcg_10": moyenne([float(ligne["ndcg_10"]) for ligne in sous]),
        "top1": moyenne([1.0 if rang == 1 else 0.0 for rang in rangs]),
        "ndcg_5_page": moyenne([float(ligne["ndcg_5_page"]) for ligne in sous]),
        "mrr_10_page": moyenne([float(ligne["mrr_10_page"]) for ligne in sous]),
        "rang_moyen": round(
            moyenne([float(rang) for rang in rangs if rang is not None]), 3
        )
        if any(rang is not None for rang in rangs)
        else None,
        "taux_presence_top5": moyenne(
            [1.0 if rang is not None and rang <= 5 else 0.0 for rang in rangs]
        ),
        "taux_presence_top10": moyenne(
            [1.0 if rang is not None and rang <= 10 else 0.0 for rang in rangs]
        ),
        "latence_moyenne_ms": moyenne([float(ligne["duree_ms"]) for ligne in sous]),
        "promus": sum(
            1
            for ligne in sous
            if _entier_ou_none(ligne["rang_avant"]) is not None
            and _entier_ou_none(ligne["rang_element"]) is not None
            and int(str(ligne["rang_avant"])) > int(str(ligne["rang_element"]))
        )
        if mode != "aucun"
        else 0,
        "demotes": sum(
            1
            for ligne in sous
            if _entier_ou_none(ligne["rang_avant"]) is not None
            and _entier_ou_none(ligne["rang_element"]) is not None
            and int(str(ligne["rang_avant"])) < int(str(ligne["rang_element"]))
        )
        if mode != "aucun"
        else 0,
        "rang_page_moyen": round(
            moyenne([float(rang) for rang in rangs_page if rang is not None]), 3
        )
        if any(rang is not None for rang in rangs_page)
        else None,
    }
    par_type: dict[str, dict[str, float]] = {}
    for type_document in sorted({str(ligne["type_document"]) for ligne in sous}):
        du_type = [ligne for ligne in sous if str(ligne["type_document"]) == type_document]
        par_type[type_document] = {
            "n": float(len(du_type)),
            "ndcg_5": moyenne([float(ligne["ndcg_5"]) for ligne in du_type]),
            "mrr_10": moyenne([float(ligne["mrr_10"]) for ligne in du_type]),
            "recall_5": moyenne([float(ligne["recall_5"]) for ligne in du_type]),
        }
    resultat["par_type_document"] = par_type
    par_famille: dict[str, dict[str, float]] = {}
    for famille in sorted({str(ligne["famille"]) for ligne in sous}):
        de_famille = [ligne for ligne in sous if str(ligne["famille"]) == famille]
        par_famille[famille] = {
            "n": float(len(de_famille)),
            "ndcg_5": moyenne([float(ligne["ndcg_5"]) for ligne in de_famille]),
            "mrr_10": moyenne([float(ligne["mrr_10"]) for ligne in de_famille]),
        }
    resultat["par_famille"] = par_famille
    return resultat

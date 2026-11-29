"""Fusion des listes de resultats par Reciprocal Rank Fusion."""

from __future__ import annotations

from dataclasses import dataclass

# Constante de RRF. 60 est la valeur de la publication d'origine et celle
# utilisee par Qdrant dans ses exemples : elle amortit les premieres places sans
# les ecraser.
K_RRF = 60


@dataclass(frozen=True)
class Resultat:
    element_id: str
    document_id: str
    titre: str
    page: int
    type_element: str
    section: str
    texte: str
    score: float
    image_path: str | None = None
    famille: str = ""

    @classmethod
    def depuis_charge_utile(cls, charge: dict[str, object], score: float) -> Resultat:
        return cls(
            element_id=str(charge.get("element_id", "")),
            document_id=str(charge.get("document_id", "")),
            titre=str(charge.get("titre", "")),
            page=_entier(charge.get("page")),
            type_element=str(charge.get("type_element", "")),
            section=str(charge.get("section", "")),
            texte=str(charge.get("texte", "")),
            score=score,
            image_path=str(charge["image_path"]) if charge.get("image_path") else None,
            famille=str(charge.get("famille", "")),
        )


def _entier(valeur: object, defaut: int = 0) -> int:
    """Qdrant renvoie du JSON : une page peut arriver en chaine ou manquer."""
    if isinstance(valeur, (int, float, str)):
        try:
            return int(valeur)
        except ValueError:
            return defaut
    return defaut


def fusion_rrf(
    listes: list[list[Resultat]],
    k: int = K_RRF,
    poids: list[float] | None = None,
) -> list[Resultat]:
    """Fusionne des listes deja classees, sans comparer les scores bruts.

    Les scores cosinus et BM25 ne sont pas sur la meme echelle ; les normaliser
    demande un reglage qui change a chaque corpus. RRF ne regarde que les rangs,
    ce qui est robuste et explique pourquoi il est utilise ici plutot qu'une
    moyenne ponderee.

    ``poids`` permet de donner moins d'influence aux listes image sur une
    question purement textuelle : sans cela, une figure dont la legende contient
    un mot de la question passe devant le passage attendu. Le poids reste
    identique pour toutes les questions, il n'est pas regle par question.
    """
    if poids is not None and len(poids) != len(listes):
        raise ValueError("un poids par liste est requis")
    scores: dict[str, float] = {}
    charges: dict[str, Resultat] = {}
    for indice_liste, liste in enumerate(listes):
        poids_liste = poids[indice_liste] if poids is not None else 1.0
        for rang, resultat in enumerate(liste, start=1):
            scores[resultat.element_id] = scores.get(resultat.element_id, 0.0) + (
                poids_liste / (k + rang)
            )
            charges.setdefault(resultat.element_id, resultat)

    ordonnes = sorted(scores.items(), key=lambda couple: (-couple[1], couple[0]))
    return [
        Resultat(
            element_id=element_id,
            document_id=charges[element_id].document_id,
            titre=charges[element_id].titre,
            page=charges[element_id].page,
            type_element=charges[element_id].type_element,
            section=charges[element_id].section,
            texte=charges[element_id].texte,
            score=score,
            image_path=charges[element_id].image_path,
            famille=charges[element_id].famille,
        )
        for element_id, score in ordonnes
    ]

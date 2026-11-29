"""Tests du découpage et de la fusion RRF.

Ces deux briques décident de la qualité de la recherche sans être visibles
dans l'interface : les tester séparément permet de distinguer un mauvais
réglage de découpage d'un mauvais classement.
"""

from __future__ import annotations

from maintidoc.ingestion.decoupage import decouper_section, decouper_tableau
from maintidoc.recherche.fusion import Resultat, fusion_rrf


def _resultat(element_id: str, page: int = 1) -> Resultat:
    return Resultat(
        element_id=element_id,
        document_id=element_id.split("__")[0],
        titre="titre",
        page=page,
        type_element="texte",
        section="",
        texte="texte",
        score=0.0,
    )


def test_decoupage_respecte_la_limite() -> None:
    paragraphes = ["phrase courte. " * 20, "deuxième paragraphe. " * 20]
    passages = decouper_section(paragraphes, limite=400)
    assert passages
    assert all(len(passage) <= 450 for passage in passages)


def test_decoupage_garde_le_recouvrement_d_une_phrase() -> None:
    phrase = "La temporisation de fermeture est réglée à deux secondes et demie. "
    paragraphe = phrase * 30
    passages = decouper_section([paragraphe], limite=300)
    assert len(passages) > 1
    assert passages[1].startswith("La temporisation")


def test_tableau_repete_l_entete() -> None:
    lignes = [["Code", "Libellé"]] + [[str(index), f"défaut {index}"] for index in range(40)]
    groupes = decouper_tableau(lignes, limite=200)
    assert len(groupes) > 1
    assert all(groupe.startswith("Code | Libellé") for groupe in groupes)


def test_fusion_rrf_classe_par_presence_dans_les_listes() -> None:
    liste_a = [_resultat("a__p1__t1"), _resultat("b__p1__t1")]
    liste_b = [_resultat("b__p1__t1"), _resultat("c__p1__t1")]
    fusion = fusion_rrf([liste_a, liste_b])
    assert next(resultat.element_id for resultat in fusion) == "b__p1__t1"


def test_fusion_rrf_ne_duplique_pas_un_element() -> None:
    liste = [_resultat("a__p1__t1"), _resultat("b__p1__t1")]
    fusion = fusion_rrf([liste, liste])
    assert len(fusion) == 2

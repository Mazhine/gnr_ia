"""Tests du découpage et de la fusion RRF.

Ces deux briques décident de la qualité de la recherche sans être visibles
dans l'interface : les tester séparément permet de distinguer un mauvais
réglage de découpage d'un mauvais classement.
"""

from __future__ import annotations

import json

import pytest

from maintidoc.indexation.sparse import ModeleBM25, jetons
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


def test_jetons_repare_les_elisions_perdues_par_l_ocr() -> None:
    paires = (("douverture", "ouverture"), ("labsence", "absence"), ("doutillage", "outillage"))
    for colle, separe in paires:
        vocabulaire = set(jetons(separe))
        assert set(jetons(separe)) <= set(jetons(colle, vocabulaire=vocabulaire))
    # Un mot courant en « d » n'est pas coupe si la forme separee n'existe pas.
    assert jetons("défaut", vocabulaire={"defaut"}) == ["defaut"]


def test_jetons_rapproche_singulier_pluriel_et_feminin() -> None:
    assert jetons("portes") == jetons("porte")
    assert jetons("capteurs") == jetons("capteur")
    assert jetons("numérisée") == jetons("numérisé")
    assert jetons("défaut 33") == ["defaut", "33"]


def test_le_titre_recoit_un_poids_de_champ() -> None:
    modele = ModeleBM25.entrainer([jetons("Manuel PA-02. Temps d'ouverture 1,4 s")])
    sans_titre = dict(
        zip(*modele.vecteur_document(jetons("Manuel PA-02. Temps d'ouverture 1,4 s")), strict=True)
    )
    avec_titre = dict(
        zip(
            *modele.vecteur_document(
                jetons("Manuel PA-02. Temps d'ouverture 1,4 s"),
                jetons("Manuel PA-02"),
            ),
            strict=True,
        )
    )
    assert any(avec_titre.get(indice, 0.0) > 0 for indice in avec_titre)
    assert sum(avec_titre.values()) > sum(sans_titre.values())


def test_le_modele_bm25_refuse_un_format_obsolete() -> None:
    modele = ModeleBM25.entrainer([jetons("porte automatique")])
    recharge = ModeleBM25.depuis_dict(json.loads(json.dumps(modele.en_dict())))
    assert recharge == modele
    with pytest.raises(ValueError, match="obsolete"):
        ModeleBM25.depuis_dict({"k1": 1.2, "b": 0.75, "idf": {}})

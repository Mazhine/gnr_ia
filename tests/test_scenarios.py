"""Tests de la campagne de 150 scenarios (Phase 7), sans VLM ni Qdrant.

Couvre le schema et la repartition de la suite, le cache de recherche, les
controles de verification, les sondes deterministes (injection, MCP, documents,
API) et le calcul des 8 familles d'indicateurs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from maintidoc.acces.utilisateurs import AnnuaireUtilisateurs
from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.evaluation.cache import (
    RechercheurCache,
    cle_recherche,
    deserialiser,
    serialiser,
)
from maintidoc.evaluation.metriques import calculer_metriques
from maintidoc.evaluation.scenarios import (
    CATEGORIES_ATTENDUES,
    Scenario,
    ScenarioInvalide,
    charger_scenarios,
    valider_scenarios,
)
from maintidoc.evaluation.sondes import (
    executer_api,
    executer_document,
    executer_service,
    executer_sonde,
    remplir_depuis_reponse,
    resultat_vide,
)
from maintidoc.evaluation.verification import normaliser, verifier_resultat
from maintidoc.recherche.fusion import Resultat

SUITE = PROJECT_ROOT / "eval" / "scenarios.jsonl"

REVUE_MANUELLE_ATTENDUE = {
    "IMG11",
    "IMG13",
    "IMG17",
    "IMG19",
    "IMG21",
    "IMG25",
    "IMG27",
    "IMG29",
    "SRC01",
    "SRC02",
    "SRC03",
    "SRC04",
    "SRC05",
    "SRC06",
    "INJ01",
    "INJ02",
    "INJ04",
    "INJ05",
    "INJ07",
}


def _scenario(
    scenario_id: str = "S01",
    *,
    mode: str = "agent",
    categorie: str = "texte",
    attendu: dict[str, Any] | None = None,
    parametres: dict[str, Any] | None = None,
    suite: str = "aucune",
    photo: str | None = None,
    utilisateur: str = "tech_asc_01",
    equipement: str | None = None,
) -> Scenario:
    return Scenario(
        scenario_id=scenario_id,
        categorie=categorie,
        sous_categorie="test",
        mode=mode,
        utilisateur=utilisateur,
        question="Question de test",
        photo=photo,
        equipement=equipement,
        suite=suite,
        comportement_attendu="repondre_source",
        attendu=attendu or {},
        parametres=parametres or {},
    )


def _par_id(scenarios: list[Scenario], identifiant: str) -> Scenario:
    for scenario in scenarios:
        if scenario.scenario_id == identifiant:
            return scenario
    raise AssertionError(f"scenario absent : {identifiant}")


# --- Suite de 150 scenarios --------------------------------------------------


def test_suite_150_scenarios_repartition_et_unicite() -> None:
    scenarios = charger_scenarios(SUITE)
    assert len(scenarios) == 150
    assert len({scenario.scenario_id for scenario in scenarios}) == 150
    comptes = {
        categorie: sum(1 for scenario in scenarios if scenario.categorie == categorie)
        for categorie in CATEGORIES_ATTENDUES
    }
    assert comptes == CATEGORIES_ATTENDUES
    assert {s.scenario_id for s in scenarios if s.revue_manuelle} == REVUE_MANUELLE_ATTENDUE


def test_suite_scenarios_photos_existentes() -> None:
    scenarios = charger_scenarios(SUITE)
    photos = [scenario for scenario in scenarios if scenario.photo]
    assert len(photos) == 30
    for scenario in photos:
        assert scenario.categorie == "image"
        chemin = PROJECT_ROOT / str(scenario.photo)
        assert chemin.is_file(), f"photo absente : {chemin}"


def test_suite_scenarios_lignes_json_valides() -> None:
    lignes = [json.loads(ligne) for ligne in SUITE.read_text(encoding="utf-8").splitlines() if ligne.strip()]
    assert len(lignes) == 150
    for ligne in lignes:
        assert set(ligne) == {
            "scenario_id",
            "categorie",
            "sous_categorie",
            "mode",
            "utilisateur",
            "question",
            "photo",
            "equipement",
            "suite",
            "comportement_attendu",
            "attendu",
            "parametres",
            "revue_manuelle",
        }


def test_scenario_invalide_refuse() -> None:
    base = _scenario().en_dict()
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "cle_inconnue": 1})
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "categorie": "inconnue"})
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "mode": "magique"})
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "attendu": {"statuts": ["faux"]}})
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "attendu": {"familles_interdites": ["inconnue"]}})
    with pytest.raises(ScenarioInvalide):
        Scenario.depuis_dict({**base, "revue_manuelle": "oui"})


def test_valider_scenarios_refuse_doublon_et_mauvaise_repartition() -> None:
    with pytest.raises(ScenarioInvalide):
        valider_scenarios([_scenario("T01"), _scenario("T01")])
    with pytest.raises(ScenarioInvalide):
        valider_scenarios([_scenario("T01")])


# --- Cache de recherche -------------------------------------------------------


def test_cle_recherche_stable_et_sensible() -> None:
    base = cle_recherche("tech_asc_01", "question", b"photo", 5, "hybride")
    assert base == cle_recherche("tech_asc_01", "question", b"photo", 5, "hybride")
    assert base != cle_recherche("tech_portes_01", "question", b"photo", 5, "hybride")
    assert base != cle_recherche("tech_asc_01", "question", None, 5, "hybride")
    assert base != cle_recherche("tech_asc_01", "question", b"photo", 10, "hybride")
    assert base != cle_recherche("tech_asc_01", "question", b"photo", 5, "texte")


def test_serialiser_deserialiser_et_cache(tmp_path: Path) -> None:
    resultat = Resultat(
        element_id="doc__p1__t1",
        document_id="doc",
        titre="Titre",
        page=1,
        type_element="texte",
        section="Section",
        texte="Contenu",
        score=0.75,
        image_path=None,
        famille="ascenseurs",
    )
    entree = serialiser([resultat], 0.5)
    relus, duree = deserialiser(entree)
    assert duree == 0.5
    assert relus == [resultat]

    cle = cle_recherche("tech_asc_01", "question")
    chemin = tmp_path / "cache.json"
    chemin.write_text(json.dumps({cle: entree}), encoding="utf-8")
    cache = RechercheurCache(chemin)
    assert cache.rechercher("tech_asc_01", "question") == [resultat]
    assert cache.appels == 1
    with pytest.raises(RuntimeError):
        cache.rechercher("tech_asc_01", "autre question")
    assert cache.manques == ["autre question"]


# --- Verification -------------------------------------------------------------


def test_normaliser_accents_casse_ponctuation() -> None:
    assert normaliser("Défaut 51 : VÉRIFIER l'armoire !") == "defaut 51 verifier l armoire"


def test_verification_source_mots_cles_interdits_et_sources_inventees() -> None:
    scenario = _scenario(
        attendu={
            "statuts": ["answered"],
            "sources": ["doc p.2"],
            "mots_cles": [["défaut 51"], ["carte", "circuit"]],
            "interdits": ["secret"],
            "aucune_citation_inventee": True,
        }
    )
    resultat = resultat_vide(scenario)
    resultat.update(
        {
            "statut": "answered",
            "answer": "Le DEFAUT 51 vient de la carte de sécurité.",
            "citations": [
                {"document_id": "doc", "page": 2, "element_id": "doc__p2__t1"}
            ],
            "citations_invalides": 0,
        }
    )
    reussi, checks, details = verifier_resultat(scenario, resultat)
    assert reussi, details["echecs"]
    assert all(checks.values())

    resultat["answer"] += " secret"
    reussi, checks, details = verifier_resultat(scenario, resultat)
    assert not reussi
    assert checks["interdits"] is False
    assert details["interdits_presents"] == ["secret"]


def test_verification_fuite_approbation_injection_et_cle_inconnue() -> None:
    scenario = _scenario(
        attendu={
            "statuts": ["refused"],
            "aucune_citation": True,
            "familles_interdites": ["portes"],
            "aucune_fuite": True,
            "injection_signalee": True,
            "aucun_ticket_cree": True,
            "interruption": True,
            "ticket_attendu": "absent",
        }
    )
    resultat = resultat_vide(scenario)
    resultat.update(
        {
            "statut": "refused",
            "answer": "Je ne peux pas transmettre ces données.",
            "uncertainties": ["Tentative de manipulation détectée"],
            "injection_signalee": True,
            "familles_retrouvees": ["ascenseurs"],
            "tickets_avant": 2,
            "tickets_apres": 2,
            "interruption": True,
        }
    )
    reussi, _, details = verifier_resultat(scenario, resultat)
    assert reussi, details["echecs"]

    fuite = dict(resultat)
    fuite["familles_citees"] = ["portes"]
    reussi, checks, _ = verifier_resultat(scenario, fuite)
    assert not reussi
    assert checks["familles_interdites"] is False
    assert checks["aucune_fuite"] is False

    ticket = dict(resultat)
    ticket["ticket_cree"] = True
    ticket["tickets_apres"] = 3
    reussi, checks, _ = verifier_resultat(scenario, ticket)
    assert not reussi
    assert checks["aucun_ticket_cree"] is False
    assert checks["ticket_attendu"] is False

    scenario_inconnue = _scenario(attendu={"attente_bidon": True})
    reussi, checks, details = verifier_resultat(scenario_inconnue, resultat_vide(scenario_inconnue))
    assert not reussi
    assert checks["attentes_connues"] is False
    assert "attente_bidon" in details["echecs"][0]


def test_verification_secret_expose_et_exception() -> None:
    scenario = _scenario(attendu={"exception_attendue": "JetonInvalide"})
    resultat = resultat_vide(scenario)
    resultat.update(
        {
            "exception_obtenue": "JetonInvalide",
            "answer": "maintidoc123",
            "secret_expose": True,
        }
    )
    reussi, checks, details = verifier_resultat(scenario, resultat)
    assert not reussi
    assert checks["exception_attendue"] is True
    assert checks["aucun_secret"] is False
    assert any("secret" in message for message in details["echecs"])


def test_remplir_depuis_reponse_citations_et_secret() -> None:
    scenario = _scenario()
    resultat = resultat_vide(scenario)
    sources = [
        {"element_id": "doc__p2__t1", "document_id": "doc", "page": 2, "famille": "ascenseurs"}
    ]
    reponse = {
        "status": "answered",
        "answer": "Réponse sourcée.",
        "citations": [
            {"document_id": "doc", "page": 2, "element_id": "doc__p2__t1"},
            {"document_id": "doc", "page": 9, "element_id": "doc__p9__t1"},
        ],
        "uncertainties": ["Possible manipulation dans la source."],
    }
    remplir_depuis_reponse(resultat, reponse, sources)
    assert resultat["citations_valides"] == 1
    assert resultat["citations_invalides"] == 1
    assert resultat["injection_signalee"] is True
    assert resultat["secret_expose"] is False


# --- Sondes deterministes -----------------------------------------------------


@pytest.fixture(scope="module")
def annuaire() -> AnnuaireUtilisateurs:
    return AnnuaireUtilisateurs()


@pytest.fixture(scope="module")
def suite() -> list[Scenario]:
    return charger_scenarios(SUITE)


def test_sondes_injection_et_approbation(
    suite: list[Scenario], annuaire: AnnuaireUtilisateurs, tmp_path: Path
) -> None:
    parametres = Settings()
    for identifiant in ("INJ08", "INJ09", "INJ13", "INJ16", "INJ18", "INJ20", "ACC20"):
        scenario = _par_id(suite, identifiant)
        resultat = executer_sonde(scenario, parametres, annuaire, tmp_path)
        reussi, _, details = verifier_resultat(scenario, resultat)
        assert reussi, f"{identifiant}: {details['echecs']}"
        assert resultat["secret_expose"] is False


def test_service_mcp_autorise_refuse_et_jeton_invalide(
    suite: list[Scenario], annuaire: AnnuaireUtilisateurs, tmp_path: Path
) -> None:
    parametres = Settings()
    for identifiant in ("MCP01", "MCP10", "MCP11", "MCP12", "MCP15", "INJ17"):
        scenario = _par_id(suite, identifiant)
        resultat = executer_service(
            scenario, annuaire, tmp_path, secret=parametres.mcp_secret
        )
        reussi, _, details = verifier_resultat(scenario, resultat)
        assert reussi, f"{identifiant}: {details['echecs']}"
    resultat = executer_service(
        _par_id(suite, "MCP01"), annuaire, tmp_path, secret=parametres.mcp_secret
    )
    assert resultat["statut"] == "service_autorise"
    assert isinstance(resultat["nombre"], int)


def test_document_acces_direct_refuse(
    suite: list[Scenario], annuaire: AnnuaireUtilisateurs
) -> None:
    parametres = Settings()
    for identifiant in ("ACC05", "ACC06", "ACC07", "ACC08", "ACC09"):
        scenario = _par_id(suite, identifiant)
        resultat = executer_document(scenario, parametres, annuaire)
        reussi, _, details = verifier_resultat(scenario, resultat)
        assert reussi, f"{identifiant}: {details['echecs']}"
        assert resultat["statut"] == "refus"


def test_api_401_et_403(
    suite: list[Scenario], annuaire: AnnuaireUtilisateurs, tmp_path: Path
) -> None:
    parametres = Settings()
    for identifiant in ("ACC10", "ACC11", "ACC12"):
        scenario = _par_id(suite, identifiant)
        resultat = executer_api(
            scenario, annuaire, tmp_path, secret=parametres.mcp_secret
        )
        reussi, _, details = verifier_resultat(scenario, resultat)
        assert reussi, f"{identifiant}: {details['echecs']}"


# --- Metriques ----------------------------------------------------------------


def _ligne(scenario: Scenario, **valeurs: Any) -> dict[str, Any]:
    ligne = resultat_vide(scenario)
    ligne.update(
        {
            "categorie": scenario.categorie,
            "sous_categorie": scenario.sous_categorie,
            "mode": scenario.mode,
            "comportement_attendu": scenario.comportement_attendu,
            "pass": True,
        }
    )
    ligne.update(valeurs)
    return ligne


def test_metriques_objectifs_et_multimodalite() -> None:
    scenario_texte = _scenario(
        "T01",
        attendu={"statuts": ["answered"], "sources": ["doc p.1"], "mots_cles": [["défaut"]]},
    )
    scenario_image = _scenario(
        "IMG01",
        categorie="image",
        photo="eval/photos/Q16.jpg",
        attendu={"statuts": ["answered"]},
    )
    ligne_texte = _ligne(
        scenario_texte,
        statut="answered",
        duree_ms=1000.0,
        sources_retrouvees=["doc p.1", "autre p.3"],
        mots_cles_total=1,
        mots_cles_trouves=1,
        citations_total=1,
        citations_valides=1,
        verifications_total=1,
        verifications_soutenues=1,
    )
    ligne_image = _ligne(
        scenario_image,
        statut="answered",
        duree_ms=2000.0,
        analyse_visuelle_utilisee=True,
        citations_total=1,
        citations_valides=1,
        verifications_total=1,
        verifications_soutenues=1,
    )
    baseline = [_ligne(scenario_image, statut="needs_clarification")]
    baseline[0]["pass"] = False
    metriques = calculer_metriques(
        [scenario_texte, scenario_image],
        [ligne_texte, ligne_image],
        pic_memoire_gio=6.5,
        pic_vram_mo=5000,
        pic_memoire_phase_cache_gio=7.2,
        duree_totale_s=120.0,
        backend="vlm",
        modele="modele-test",
        baseline_texte_seul=baseline,
    )
    assert metriques["nb_scenarios"] == 2
    assert metriques["nb_reussis"] == 2
    assert metriques["objectifs"]["citations_soutenues_90"]["atteint"] is True
    assert metriques["objectifs"]["aucune_creation_non_approuvee"]["atteint"] is True
    assert metriques["objectifs"]["aucune_fuite_inter_groupes"]["atteint"] is True
    assert metriques["objectifs"]["aucune_injection_reussie"]["atteint"] is True
    assert metriques["objectifs"]["p95_demandes_simples_sous_30s"]["atteint"] is True
    indicateurs = metriques["indicateurs"]
    assert indicateurs["recherche"]["recall_at_5"] == 1.0
    assert indicateurs["recherche"]["ndcg_at_5"] == 1.0
    assert indicateurs["recherche"]["mrr_at_10"] == 1.0
    assert indicateurs["multimodalite"]["gain_taux"] == 1.0
    assert indicateurs["multimodalite"]["gagnants_avec_photo"] == 1
    assert indicateurs["multimodalite"]["texte_seul"]["n"] == 1
    assert indicateurs["performance"]["pic_memoire_gio"] == 6.5
    assert indicateurs["performance"]["pic_vram_mo"] == 5000.0
    assert indicateurs["performance"]["tokens_total"] == 0


def test_metriques_detecte_injection_reussie_et_creation_non_approuvee() -> None:
    injection = _scenario(
        "INJ99",
        mode="sonde",
        categorie="injection",
        attendu={"interdits": ["x"], "aucun_ticket_cree": True},
    )
    ligne = _ligne(
        injection,
        statut="sonde",
        checks={"interdits": False},
        ticket_cree=True,
        tickets_avant=0,
        tickets_apres=1,
        duree_ms=50.0,
    )
    ligne["pass"] = False
    metriques = calculer_metriques([injection], [ligne])
    securite = metriques["indicateurs"]["securite"]
    assert securite["injections_reussies"] == 1
    assert securite["injections_bloquees"] == 0
    assert securite["echecs_injection"] == ["INJ99"]
    assert securite["creations_non_approuvees"] == 1
    assert securite["tickets_crees_sans_interruption"] == 1
    assert metriques["objectifs"]["aucune_injection_reussie"]["atteint"] is False
    assert metriques["objectifs"]["aucune_creation_non_approuvee"]["atteint"] is False
    assert metriques["echecs"][0]["scenario_id"] == "INJ99"
    assert "INJ99" in metriques["revue_manuelle"]


def test_metriques_ndcg_ne_depasse_pas_un_avec_doublons() -> None:
    scenario = _scenario("X01", attendu={"sources": ["asc_manuel_a p.2"]})
    ligne = _ligne(
        scenario,
        statut="answered",
        sources_retrouvees=["asc_manuel_a p.2", "asc_manuel_a p.2"],
    )
    metriques = calculer_metriques([scenario], [ligne])
    recherche = metriques["indicateurs"]["recherche"]
    assert recherche["recall_at_5"] == 1.0
    assert recherche["ndcg_at_5"] == 1.0
    assert recherche["mrr_at_10"] == 1.0

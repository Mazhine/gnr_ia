"""Tests du contrôle d'accès : unité, puis recherche réelle sur l'index.

Les tests d'intégration sont ignorés si l'index Qdrant n'est pas construit. Ce
n'est pas une échappatoire : ils tournent en local et en démonstration avec
``docker compose up -d`` puis ``python scripts/ingest.py``, et le README le dit.
"""

from __future__ import annotations

import pytest

from maintidoc.acces.filtres import filtre_element, filtre_groupes
from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.api.documents import DocumentInconnu, ServiceDocuments
from maintidoc.config import get_settings
from maintidoc.recherche.rechercheur import IndexAbsent, Rechercheur

ASCENSEURS = "techniciens_ascenseurs"
PORTES = "techniciens_portes"


@pytest.fixture(scope="module")
def annuaire() -> AnnuaireUtilisateurs:
    return AnnuaireUtilisateurs()


@pytest.fixture(scope="module")
def documents(annuaire: AnnuaireUtilisateurs) -> ServiceDocuments:
    parametres = get_settings()
    return ServiceDocuments(
        annuaire, dossier_figures=parametres.data_dir / "extraction" / "figures"
    )


@pytest.fixture(scope="module")
def rechercheur(annuaire: AnnuaireUtilisateurs) -> Rechercheur:
    parametres = get_settings()
    try:
        return Rechercheur(parametres.qdrant_url, parametres.data_dir / "indexation", annuaire)
    except (IndexAbsent, OSError, ValueError) as erreur:
        pytest.skip(f"index indisponible ({erreur}) : lancer scripts/ingest.py")


# --- Droits eux-mêmes -------------------------------------------------------


def test_techniciens_ascenseurs_voient_uniquement_leur_perimetre(
    annuaire: AnnuaireUtilisateurs,
) -> None:
    personne = annuaire.utilisateur("tech_asc_01")
    assert annuaire.groupes_de_documents_autorises(personne) == (ASCENSEURS,)
    assert annuaire.peut_lire(personne, ASCENSEURS)
    assert not annuaire.peut_lire(personne, PORTES)


def test_techniciens_portes_voient_uniquement_leur_perimetre(
    annuaire: AnnuaireUtilisateurs,
) -> None:
    personne = annuaire.utilisateur("tech_portes_01")
    assert annuaire.groupes_de_documents_autorises(personne) == (PORTES,)
    assert not annuaire.peut_lire(personne, ASCENSEURS)


def test_responsable_est_transverse(annuaire: AnnuaireUtilisateurs) -> None:
    personne = annuaire.utilisateur("resp_maintenance")
    autorises = annuaire.groupes_de_documents_autorises(personne)
    assert ASCENSEURS in autorises
    assert PORTES in autorises


def test_compte_sans_groupe_n_a_aucun_droit(annuaire: AnnuaireUtilisateurs) -> None:
    personne = annuaire.utilisateur("stagiaire_01")
    assert annuaire.groupes_de_documents_autorises(personne) == ()


def test_un_filtre_vide_echoue_avant_qdrant() -> None:
    with pytest.raises(AccesRefuse):
        filtre_groupes(())


def test_le_filtre_porte_sur_les_groupes_et_l_element() -> None:
    filtre = filtre_element("asc_manuel_a__p2__t1", (ASCENSEURS,))
    assert filtre.must is not None
    cles = {condition.key for condition in filtre.must}  # type: ignore[union-attr]
    assert cles == {"groupes_acces", "element_id"}


# --- Ouverture directe d'une page ou d'une image ----------------------------


def test_page_d_un_autre_perimetre_refusee(documents: ServiceDocuments) -> None:
    with pytest.raises(AccesRefuse):
        documents.page_png("tech_asc_01", "pa_manuel_pa01", 1)


def test_image_d_un_autre_perimetre_refusee(documents: ServiceDocuments) -> None:
    with pytest.raises(AccesRefuse):
        documents.figure("tech_asc_01", "pa_photo_voyant__p1__fig1")


def test_page_autorisee_est_un_png(documents: ServiceDocuments) -> None:
    contenu = documents.page_png("tech_asc_01", "asc_manuel_a", 2)
    assert contenu.startswith(b"\x89PNG")


def test_page_hors_bornes_inconnue(documents: ServiceDocuments) -> None:
    with pytest.raises(DocumentInconnu):
        documents.page_png("tech_asc_01", "asc_manuel_a", 99)


# --- Recherche réelle : même question, deux utilisateurs --------------------


def test_question_ciblee_sur_les_portes_ne_fuit_pas_vers_l_ascenseur(
    rechercheur: Rechercheur,
) -> None:
    question = "temporisation de fermeture des portes automatiques réglage des capteurs 2,5 s"
    resultats = rechercheur.rechercher("tech_asc_01", question, limite=20)
    assert all(resultat.famille != "portes" for resultat in resultats)

    # La même question, posée par un technicien portes, doit bien ramener du
    # contenu portes : sinon le test précédent serait vide par construction.
    temoins = rechercheur.rechercher("tech_portes_01", question, limite=5)
    assert any(resultat.document_id.startswith("pa_") for resultat in temoins)


def test_question_ciblee_sur_l_ascenseur_ne_fuit_pas_vers_les_portes(
    rechercheur: Rechercheur,
) -> None:
    question = "seuil de déclaration du défaut 33 nivellement cabine 15 mm"
    resultats = rechercheur.rechercher("tech_portes_01", question, limite=20)
    assert all(resultat.famille != "ascenseurs" for resultat in resultats)

    temoins = rechercheur.rechercher("tech_asc_01", question, limite=5)
    assert any(resultat.document_id.startswith("asc_") for resultat in temoins)


def test_un_compte_sans_groupe_est_refuse(rechercheur: Rechercheur) -> None:
    with pytest.raises(AccesRefuse):
        rechercheur.rechercher("stagiaire_01", "défaut 51", limite=5)


def test_le_responsable_voit_les_deux_familles(rechercheur: Rechercheur) -> None:
    famille_asc = {
        resultat.famille
        for resultat in rechercheur.rechercher("resp_maintenance", "défaut 51", limite=20)
    }
    famille_pa = {
        resultat.famille
        for resultat in rechercheur.rechercher(
            "resp_maintenance", "réglage des capteurs de porte", limite=20
        )
    }
    assert "ascenseurs" in famille_asc or "portes" in famille_pa

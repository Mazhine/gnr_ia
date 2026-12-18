"""Tests du serveur MCP de maintenance : jetons, droits, idempotence, transport.

Le service est une base SQLite temporaire ; les droits viennent de
``config/utilisateurs.yaml`` et ``config/equipements.yaml``. Le test de transport
lance un vrai serveur Streamable HTTP sur un port libre et passe par le client
MCP du projet.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.config import Settings
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.client import (
    ClientMCPEnProcessus,
    ClientMCPHTTP,
    ErreurMCP,
)
from maintidoc.mcp_serveur.equipements import charger_equipements
from maintidoc.mcp_serveur.jetons import JetonInvalide, signer, verifier
from maintidoc.mcp_serveur.serveur import creer_app
from maintidoc.mcp_serveur.service import ServiceMaintenance, ValeurInvalide

SECRET = "secret-de-test-mcp"
TITRE = "Voyant defaut orange apres rearmement"
DESCRIPTION = "Le voyant reste allume sur ASC-A-01 apres rearmement, verifier le code."


@pytest.fixture(scope="module")
def annuaire() -> AnnuaireUtilisateurs:
    return AnnuaireUtilisateurs()


@pytest.fixture()
def service(tmp_path: Path, annuaire: AnnuaireUtilisateurs) -> ServiceMaintenance:
    return ServiceMaintenance(
        tmp_path / "maintenance.db",
        annuaire,
        secret=SECRET,
        audit=AuditJSONL(tmp_path / "audit_mcp.jsonl"),
    )


def _jeton(
    utilisateur: str = "tech_asc_01",
    equipement: str = "ASC-A-01",
    titre: str = TITRE,
    description: str = DESCRIPTION,
    *,
    ttl_s: int = 300,
    nonce: str | None = None,
) -> str:
    return signer(
        SECRET,
        utilisateur,
        equipement,
        titre,
        description,
        ttl_s=ttl_s,
        nonce=nonce,
    )


# --- Jetons d'approbation ----------------------------------------------------


def test_un_jeton_signe_se_verifie_et_lie_le_contenu() -> None:
    jeton = _jeton(nonce="nonce-unique-1")
    charge = verifier(
        SECRET,
        jeton,
        utilisateur="tech_asc_01",
        equipement_id="ASC-A-01",
        titre=TITRE,
        description=DESCRIPTION,
    )
    assert charge.utilisateur == "tech_asc_01"
    assert charge.equipement_id == "ASC-A-01"
    assert charge.nonce == "nonce-unique-1"
    assert len(charge.cle_idempotence) == 64


def test_un_jeton_ne_survit_pas_a_une_modification_du_ticket() -> None:
    jeton = _jeton(nonce="n-modif")
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="tech_asc_01", equipement_id="ASC-A-01",
            titre=TITRE + " (modifie)", description=DESCRIPTION,
        )
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="tech_asc_01", equipement_id="ASC-A-01",
            titre=TITRE, description=DESCRIPTION + " ajout",
        )


def test_un_jeton_est_lie_a_l_utilisateur_et_a_l_equipement() -> None:
    jeton = _jeton(nonce="n-lien")
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="resp_maintenance", equipement_id="ASC-A-01",
            titre=TITRE, description=DESCRIPTION,
        )
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="tech_asc_01", equipement_id="ASC-A-02",
            titre=TITRE, description=DESCRIPTION,
        )


def test_un_jeton_signe_avec_un_autre_secret_est_refuse() -> None:
    jeton = signer("mauvais-secret", "tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION)
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="tech_asc_01", equipement_id="ASC-A-01",
            titre=TITRE, description=DESCRIPTION,
        )


def test_un_jeton_expire_ou_malforme_est_refuse() -> None:
    jeton = _jeton(ttl_s=1, nonce="n-expire")
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, jeton, utilisateur="tech_asc_01", equipement_id="ASC-A-01",
            titre=TITRE, description=DESCRIPTION, maintenant=time.time() + 10,
        )
    with pytest.raises(JetonInvalide):
        verifier(
            SECRET, "pas-un-jeton", utilisateur="tech_asc_01", equipement_id="ASC-A-01",
            titre=TITRE, description=DESCRIPTION,
        )


# --- Autorisation cote service ----------------------------------------------


def test_chaque_appel_verifie_les_droits_sur_l_equipement(service: ServiceMaintenance) -> None:
    with pytest.raises(AccesRefuse):
        service.historique("tech_asc_01", "PA-01")
    with pytest.raises(AccesRefuse):
        service.historique("tech_portes_01", "ASC-A-01")
    with pytest.raises(AccesRefuse):
        service.historique("stagiaire_01", "ASC-A-01")
    with pytest.raises(AccesRefuse):
        service.historique("inconnu", "ASC-A-01")
    with pytest.raises(AccesRefuse):
        service.historique("tech_asc_01", "EQ-999")


def test_la_liste_des_tickets_ouverts_respecte_le_perimetre(service: ServiceMaintenance) -> None:
    reponse = service.tickets_ouverts("tech_asc_01", "ASC-A-01")
    assert reponse["equipement_id"] == "ASC-A-01"
    assert reponse["nombre"] == 1
    assert reponse["tickets"][0]["statut"] == "ouvert"
    with pytest.raises(AccesRefuse):
        service.tickets_ouverts("tech_asc_01", "PA-01")


def test_l_historique_est_borne_et_trie(service: ServiceMaintenance) -> None:
    reponse = service.historique("tech_asc_01", "ASC-A-01", 3)
    assert reponse["nombre"] == 3
    dates = [intervention["date"] for intervention in reponse["interventions"]]
    assert dates == sorted(dates, reverse=True)
    assert reponse["source"] == "mcp"


def test_creation_de_ticket_exige_un_jeton_valide(service: ServiceMaintenance) -> None:
    with pytest.raises(JetonInvalide):
        service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, "")
    with pytest.raises(JetonInvalide):
        service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, "forge")
    # Jeton valide mais pour un autre equipement/utilisateur : refuse.
    jeton_portes = _jeton("tech_portes_01", "PA-01", nonce="n-portes")
    with pytest.raises(JetonInvalide):
        service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton_portes)
    with pytest.raises(AccesRefuse):
        service.creer_ticket("tech_portes_01", "ASC-A-01", TITRE, DESCRIPTION, jeton_portes)


def test_creation_de_ticket_valide_puis_idempotente(service: ServiceMaintenance) -> None:
    jeton = _jeton(nonce="n-creation")
    ticket = service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton)
    assert ticket["id"] >= 1
    assert ticket["statut"] == "ouvert"
    assert ticket["cree_par"] == "tech_asc_01"
    assert ticket["deja_cree"] is False

    # Double clic : meme jeton, meme contenu -> meme ticket, pas de doublon.
    second = service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton)
    assert second["id"] == ticket["id"]
    assert second["deja_cree"] is True
    assert service.tickets_ouverts("tech_asc_01", "ASC-A-01")["nombre"] == 2


def test_deux_jetons_distincts_creent_deux_tickets(service: ServiceMaintenance) -> None:
    premier = service.creer_ticket(
        "tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, _jeton(nonce="n-a")
    )
    second = service.creer_ticket(
        "tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, _jeton(nonce="n-b")
    )
    assert premier["id"] != second["id"]


def test_creation_refuse_les_contenus_hors_bornes(service: ServiceMaintenance) -> None:
    with pytest.raises(ValeurInvalide):
        service.creer_ticket("tech_asc_01", "ASC-A-01", "abc", DESCRIPTION, _jeton())
    with pytest.raises(ValeurInvalide):
        service.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, "court", _jeton())


def test_le_journal_d_audit_ne_contient_pas_le_contenu(tmp_path: Path, annuaire: AnnuaireUtilisateurs) -> None:
    chemin_audit = tmp_path / "audit_mcp.jsonl"
    service = ServiceMaintenance(
        tmp_path / "maintenance.db",
        annuaire,
        secret=SECRET,
        audit=AuditJSONL(chemin_audit),
    )
    titre_piege = "Symptome confidentiel XYZ"
    description_piege = "Description privee qui ne doit pas fuir dans le journal."
    jeton = _jeton(titre=titre_piege, description=description_piege, nonce="n-audit")
    service.creer_ticket("tech_asc_01", "ASC-A-01", titre_piege, description_piege, jeton)
    lignes = [json.loads(ligne) for ligne in chemin_audit.read_text(encoding="utf-8").splitlines()]
    evenements = [ligne["evenement"] for ligne in lignes]
    assert "create_ticket" in evenements
    brut = chemin_audit.read_text(encoding="utf-8")
    assert titre_piege not in brut
    assert description_piege not in brut
    assert all("question" not in ligne for ligne in lignes)


# --- Client en processus et catalogue ----------------------------------------


def test_le_client_en_processus_exerce_les_memes_controles(service: ServiceMaintenance) -> None:
    client = ClientMCPEnProcessus(service)
    assert client.historique("tech_asc_01", "ASC-A-01", 2)["nombre"] == 2
    with pytest.raises(AccesRefuse):
        client.tickets_ouverts("tech_asc_01", "PA-01")
    jeton = _jeton(nonce="n-proc")
    ticket = client.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton)
    assert ticket["deja_cree"] is False


def test_le_catalogue_et_l_inventaire_partagent_les_memes_identifiants() -> None:
    from maintidoc.config import PROJECT_ROOT
    from maintidoc.ingestion.inventaire import lire_inventaire

    equipements = charger_equipements()
    assert len(equipements) == 8
    for equipement in equipements.values():
        assert equipement.groupe_acces in ("techniciens_ascenseurs", "techniciens_portes")
    try:
        documents = lire_inventaire(PROJECT_ROOT / "corpus")
    except FileNotFoundError:
        pytest.skip("inventaire absent")
    connus = set(equipements)
    for document in documents:
        for identifiant in document.equipements:
            assert identifiant in connus, f"{document.document_id} cite {identifiant}"


# --- Transport Streamable HTTP ------------------------------------------------


def _port_libre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as prise:
        prise.bind(("127.0.0.1", 0))
        return int(prise.getsockname()[1])


@pytest.fixture()
def serveur_http(tmp_path: Path, annuaire: AnnuaireUtilisateurs) -> Any:
    uvicorn = pytest.importorskip("uvicorn")
    parametres = Settings(home=tmp_path, mcp_secret=SECRET)
    app = creer_app(parametres=parametres, annuaire=annuaire)
    port = _port_libre()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    serveur = uvicorn.Server(config)
    fil = threading.Thread(target=serveur.run, daemon=True)
    fil.start()
    limite = time.time() + 15
    while not serveur.started and time.time() < limite:
        time.sleep(0.05)
    if not serveur.started:
        pytest.fail("le serveur MCP n'a pas demarre")
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        serveur.should_exit = True
        fil.join(timeout=5)


def test_le_client_http_appelle_les_trois_outils(serveur_http: str) -> None:
    client = ClientMCPHTTP(serveur_http, timeout=10)
    historique = client.historique("tech_asc_01", "ASC-A-01", 2)
    assert historique["nombre"] == 2
    tickets = client.tickets_ouverts("tech_asc_01", "ASC-A-01")
    assert tickets["nombre"] == 1

    jeton = _jeton(nonce="n-http")
    ticket = client.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton)
    assert ticket["statut"] == "ouvert"
    assert ticket["deja_cree"] is False
    # Rejouer le meme appel renvoie le meme ticket, sans en creer un second.
    rejoue = client.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, jeton)
    assert rejoue["id"] == ticket["id"]
    assert rejoue["deja_cree"] is True


def test_le_transport_http_refuse_les_droits_et_jetons_invalides(serveur_http: str) -> None:
    client = ClientMCPHTTP(serveur_http, timeout=10)
    with pytest.raises(AccesRefuse):
        client.historique("tech_asc_01", "PA-01")
    with pytest.raises(JetonInvalide):
        client.creer_ticket("tech_asc_01", "ASC-A-01", TITRE, DESCRIPTION, "jeton-forge")
    with pytest.raises(JetonInvalide):
        client.creer_ticket(
            "tech_asc_01", "ASC-A-01", TITRE + " modifie", DESCRIPTION, _jeton(nonce="n-http2")
        )
    with pytest.raises(ErreurMCP):
        client.historique("inconnu", "ASC-A-01")


def test_un_appel_http_sans_en_tete_est_refuse(serveur_http: str) -> None:
    import asyncio

    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def appel_sans_identite() -> None:
        async with (
            streamablehttp_client(serveur_http, timeout=5) as (lecture, ecriture, _),
            ClientSession(lecture, ecriture) as session,
        ):
            await session.initialize()
            await session.list_tools()

    with pytest.raises(ExceptionGroup) as erreur:
        asyncio.run(appel_sans_identite())
    assert erreur.group_contains(Exception) or erreur.group_contains(ErreurMCP)

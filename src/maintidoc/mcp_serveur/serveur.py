"""Serveur MCP de demonstration du service de maintenance.

Transport Streamable HTTP (FastMCP). L'identite n'est pas un argument des
outils : elle est lue dans l'en-tete HTTP ``X-Utilisateur`` par un middleware
ASGI, puis fixee dans une variable de contexte pour la duree de la requete.
Chaque outil appelle ensuite le service, qui revalide les droits cote serveur.

Trois outils sont exposes, exactement ceux du cahier des charges :

- ``get_equipment_history(equipment_id)``
- ``get_open_tickets(equipment_id)``
- ``create_ticket(equipment_id, title, description, approval_token)``
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.config import Settings, get_settings
from maintidoc.mcp_serveur.audit import AuditJSONL
from maintidoc.mcp_serveur.jetons import JetonInvalide
from maintidoc.mcp_serveur.service import ServiceMaintenance, ValeurInvalide

_UTILISATEUR: ContextVar[str | None] = ContextVar("maintidoc_mcp_utilisateur", default=None)


def utilisateur_courant() -> str:
    identifiant = _UTILISATEUR.get()
    if not identifiant:
        raise AccesRefuse("identite absente")
    return identifiant


class IdentiteMiddleware:
    """Lit ``X-Utilisateur`` et verifie qu'il existe avant d'atteindre MCP."""

    def __init__(self, app: ASGIApp, annuaire: AnnuaireUtilisateurs) -> None:
        self.app = app
        self.annuaire = annuaire

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        entetes = Headers(scope=scope)
        identifiant = entetes.get("x-utilisateur")
        if not identifiant:
            await _repondre_json(send, 401, {"erreur": "en-tete X-Utilisateur manquant"})
            return
        try:
            self.annuaire.utilisateur(identifiant)
        except AccesRefuse:
            await _repondre_json(send, 403, {"erreur": "utilisateur inconnu"})
            return
        jeton = _UTILISATEUR.set(identifiant)
        try:
            await self.app(scope, receive, send)
        finally:
            _UTILISATEUR.reset(jeton)


async def _repondre_json(send: Send, statut: int, corps: dict[str, object]) -> None:
    contenu = json.dumps(corps, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": statut,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": contenu})


def construire_serveur(service: ServiceMaintenance) -> Any:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError

    mcp = FastMCP(
        "maintidoc-maintenance",
        instructions=(
            "Service de maintenance fictif de MaintiDoc. Les droits sont verifies "
            "cote serveur a chaque appel ; create_ticket exige un jeton d'approbation "
            "humaine lie au contenu exact du ticket."
        ),
        stateless_http=True,
        json_response=True,
        host="127.0.0.1",
        port=8765,
    )

    @mcp.tool(name="get_equipment_history")
    def get_equipment_history(equipment_id: str, limit: int = 10) -> dict[str, object]:
        """Historique des interventions enregistrees sur un equipement autorise."""
        try:
            return service.historique(utilisateur_courant(), equipment_id, limit)
        except AccesRefuse as erreur:
            raise ToolError(f"ACCES_REFUSE: {erreur}") from erreur

    @mcp.tool(name="get_open_tickets")
    def get_open_tickets(equipment_id: str) -> dict[str, object]:
        """Tickets ouverts sur un equipement autorise."""
        try:
            return service.tickets_ouverts(utilisateur_courant(), equipment_id)
        except AccesRefuse as erreur:
            raise ToolError(f"ACCES_REFUSE: {erreur}") from erreur

    @mcp.tool(name="create_ticket")
    def create_ticket(
        equipment_id: str,
        title: str,
        description: str,
        approval_token: str,
    ) -> dict[str, object]:
        """Cree un ticket uniquement avec un jeton d'approbation humaine valide."""
        try:
            return service.creer_ticket(
                utilisateur_courant(), equipment_id, title, description, approval_token
            )
        except AccesRefuse as erreur:
            raise ToolError(f"ACCES_REFUSE: {erreur}") from erreur
        except JetonInvalide as erreur:
            raise ToolError(f"JETON_INVALIDE: {erreur}") from erreur
        except ValeurInvalide as erreur:
            raise ToolError(f"VALEUR_INVALIDE: {erreur}") from erreur

    return mcp


def creer_app(
    parametres: Settings | None = None,
    annuaire: AnnuaireUtilisateurs | None = None,
    service: ServiceMaintenance | None = None,
) -> ASGIApp:
    parametres = parametres or get_settings()
    parametres.ensure_dirs()
    annuaire = annuaire or AnnuaireUtilisateurs()
    if service is None:
        if not parametres.mcp_secret:
            raise RuntimeError("MAINTIDOC_MCP_SECRET vide : secret d'approbation requis")
        dossier = parametres.data_dir / "maintenance"
        service = ServiceMaintenance(
            dossier / "maintenance.db",
            annuaire,
            secret=parametres.mcp_secret,
            audit=AuditJSONL(parametres.runs_dir / "audit_mcp.jsonl"),
        )
    mcp = construire_serveur(service)
    app = IdentiteMiddleware(mcp.streamable_http_app(), annuaire)
    app.service = service  # type: ignore[attr-defined]
    return app


app = creer_app()

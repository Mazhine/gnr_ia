"""Client MCP utilise par le graphe agentique.

L'API ne parle jamais directement a la base de maintenance : elle appelle les
trois outils du serveur MCP via le transport Streamable HTTP, avec l'identite
de l'utilisateur dans l'en-tete ``X-Utilisateur``. Le client de test
``ClientMCPEnProcessus`` court-circuite le transport mais pas le service : les
memes controles d'autorisation et de jeton restent exerces.
"""

from __future__ import annotations

import asyncio
import json
from typing import Protocol

from maintidoc.acces.utilisateurs import AccesRefuse
from maintidoc.mcp_serveur.jetons import JetonInvalide
from maintidoc.mcp_serveur.service import ServiceMaintenance, ValeurInvalide


class ErreurMCP(RuntimeError):
    """Erreur de transport ou reponse d'outil inattendue."""


class ClientMCP(Protocol):
    def historique(self, utilisateur: str, equipement_id: str, limite: int = 10) -> dict[str, object]: ...

    def tickets_ouverts(self, utilisateur: str, equipement_id: str) -> dict[str, object]: ...

    def creer_ticket(
        self,
        utilisateur: str,
        equipement_id: str,
        titre: str,
        description: str,
        jeton: str,
    ) -> dict[str, object]: ...


class ClientMCPHTTP:
    def __init__(self, url: str, timeout: float = 30.0) -> None:
        self.url = url
        self.timeout = timeout

    def _appeler(
        self, outil: str, arguments: dict[str, object], utilisateur: str
    ) -> dict[str, object]:
        async def scenario() -> dict[str, object]:
            from mcp.client.session import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            async with streamablehttp_client(
                self.url,
                headers={"X-Utilisateur": utilisateur},
                timeout=self.timeout,
            ) as (lecture, ecriture, _), ClientSession(lecture, ecriture) as session:
                await session.initialize()
                resultat = await session.call_tool(outil, arguments)
            textes = [
                getattr(bloc, "text", "")
                for bloc in resultat.content
                if getattr(bloc, "type", "") == "text"
            ]
            message = " ".join(texte for texte in textes if texte).strip()
            if resultat.isError:
                raise _erreur_outil(message or f"outil {outil} en erreur")
            if not message:
                raise ErreurMCP(f"reponse vide de l'outil {outil}")
            try:
                charge = json.loads(message)
            except json.JSONDecodeError as erreur:
                raise ErreurMCP(f"reponse non JSON de l'outil {outil}") from erreur
            if not isinstance(charge, dict):
                raise ErreurMCP(f"objet JSON attendu de l'outil {outil}")
            return charge

        try:
            return asyncio.run(scenario())
        except (AccesRefuse, JetonInvalide, ValeurInvalide, ErreurMCP):
            raise
        except Exception as erreur:
            raise ErreurMCP(f"serveur MCP injoignable sur {self.url} : {erreur}") from erreur

    def historique(self, utilisateur: str, equipement_id: str, limite: int = 10) -> dict[str, object]:
        return self._appeler(
            "get_equipment_history",
            {"equipment_id": equipement_id, "limit": limite},
            utilisateur,
        )

    def tickets_ouverts(self, utilisateur: str, equipement_id: str) -> dict[str, object]:
        return self._appeler("get_open_tickets", {"equipment_id": equipement_id}, utilisateur)

    def creer_ticket(
        self,
        utilisateur: str,
        equipement_id: str,
        titre: str,
        description: str,
        jeton: str,
    ) -> dict[str, object]:
        return self._appeler(
            "create_ticket",
            {
                "equipment_id": equipement_id,
                "title": titre,
                "description": description,
                "approval_token": jeton,
            },
            utilisateur,
        )


class ClientMCPEnProcessus:
    """Meme contrat, sans transport : utilise par les tests et le mode hors ligne."""

    def __init__(self, service: ServiceMaintenance) -> None:
        self.service = service

    def historique(self, utilisateur: str, equipement_id: str, limite: int = 10) -> dict[str, object]:
        return self.service.historique(utilisateur, equipement_id, limite)

    def tickets_ouverts(self, utilisateur: str, equipement_id: str) -> dict[str, object]:
        return self.service.tickets_ouverts(utilisateur, equipement_id)

    def creer_ticket(
        self,
        utilisateur: str,
        equipement_id: str,
        titre: str,
        description: str,
        jeton: str,
    ) -> dict[str, object]:
        return self.service.creer_ticket(utilisateur, equipement_id, titre, description, jeton)


def _erreur_outil(message: str) -> Exception:
    # FastMCP prefixe le message d'un ToolError par « Error executing tool
    # <nom>: ». On cherche donc le marqueur ou qu'il soit, plutot que de supposer
    # que le message commence par lui.
    for marqueur, classe in (
        ("ACCES_REFUSE:", AccesRefuse),
        ("JETON_INVALIDE:", JetonInvalide),
        ("VALEUR_INVALIDE:", ValeurInvalide),
    ):
        if marqueur in message:
            return classe(message.split(marqueur, 1)[1].strip())
    return ErreurMCP(message)

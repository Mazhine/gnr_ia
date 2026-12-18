"""Jetons d'approbation humaine, signes et lies au contenu exact du ticket.

Le jeton n'est pas un mot de passe partage ni un identifiant de brouillon : il
est calcule par l'API apres l'accord humain, a partir de l'identite, du contenu
exact du ticket et d'un nonce a usage unique. Le serveur MCP le verifie a chaque
creation :

- signer avec le mauvais secret -> refuse ;
- modifier le titre ou la description -> empreinte differente, refuse ;
- utiliser le jeton d'un autre utilisateur ou d'un autre equipement -> refuse ;
- rejouer un jeton expire -> refuse ;
- rejouer un jeton deja consomme -> la creation est idempotente, pas dupliquee.

Comme dans les autres modules du projet, le secret est injecte par
l'environnement (``MAINTIDOC_MCP_SECRET``), avec une valeur de developpement
explicitement documentee pour la demonstration locale.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

TTL_DEFAUT_S = 300
VERSION_JETON = 1


class JetonInvalide(PermissionError):
    """Jeton absent, malforme, expire, deja utilise ou lie a un autre contenu."""


@dataclass(frozen=True)
class ChargeJeton:
    utilisateur: str
    equipement_id: str
    empreinte_contenu: str
    nonce: str
    expire: int

    @property
    def cle_idempotence(self) -> str:
        return hashlib.sha256(f"maintidoc-ticket|{self.nonce}".encode()).hexdigest()


def empreinte_contenu(titre: str, description: str) -> str:
    """Empreinte canonique : les espaces de bord ne changent pas le sens."""
    canonique = f"{titre.strip()}\n{description.strip()}".encode()
    return hashlib.sha256(canonique).hexdigest()


def _b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).rstrip(b"=").decode("ascii")


def _deb64(texte: str) -> bytes:
    padding = "=" * (-len(texte) % 4)
    return base64.urlsafe_b64decode(texte + padding)


def signer(
    secret: str,
    utilisateur: str,
    equipement_id: str,
    titre: str,
    description: str,
    *,
    ttl_s: int = TTL_DEFAUT_S,
    nonce: str | None = None,
    maintenant: float | None = None,
) -> str:
    if not secret:
        raise JetonInvalide("secret d'approbation non configure")
    maintenant_epoch = int(time.time() if maintenant is None else maintenant)
    charge = {
        "v": VERSION_JETON,
        "u": utilisateur,
        "e": equipement_id,
        "h": empreinte_contenu(titre, description),
        "n": nonce or secrets.token_hex(16),
        "x": maintenant_epoch + ttl_s,
    }
    corps = json.dumps(charge, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    signature = hmac.new(secret.encode(), corps, hashlib.sha256).digest()
    return f"{_b64(corps)}.{_b64(signature)}"


def verifier(
    secret: str,
    jeton: str,
    *,
    utilisateur: str,
    equipement_id: str,
    titre: str,
    description: str,
    maintenant: float | None = None,
) -> ChargeJeton:
    try:
        corps_b64, signature_b64 = jeton.split(".", 1)
        corps = _deb64(corps_b64)
        signature = _deb64(signature_b64)
    except Exception as erreur:
        raise JetonInvalide("jeton malforme") from erreur

    attendue = hmac.new(secret.encode(), corps, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, attendue):
        raise JetonInvalide("signature du jeton invalide")
    try:
        charge = json.loads(corps.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as erreur:
        raise JetonInvalide("charge du jeton illisible") from erreur
    if not isinstance(charge, dict) or charge.get("v") != VERSION_JETON:
        raise JetonInvalide("version du jeton non prise en charge")

    maintenant_epoch = int(time.time() if maintenant is None else maintenant)
    if int(charge.get("x", 0)) <= maintenant_epoch:
        raise JetonInvalide("jeton expire")
    if charge.get("u") != utilisateur:
        raise JetonInvalide("jeton emis pour un autre utilisateur")
    if charge.get("e") != equipement_id:
        raise JetonInvalide("jeton emis pour un autre equipement")
    if charge.get("h") != empreinte_contenu(titre, description):
        raise JetonInvalide("le contenu du ticket a change depuis l'approbation")
    nonce = str(charge.get("n", ""))
    if not nonce:
        raise JetonInvalide("jeton sans nonce")
    return ChargeJeton(
        utilisateur=utilisateur,
        equipement_id=equipement_id,
        empreinte_contenu=str(charge["h"]),
        nonce=nonce,
        expire=int(charge["x"]),
    )

"""Services d'infrastructure : stockage objet MinIO et journal PostgreSQL.

Le prototype separe volontairement trois roles :

- Qdrant : vecteurs et metadonnees de recherche, filtrables par droits ;
- MinIO : fichiers produits (figures extraites, manifestes), qui n'ont pas leur
  place dans une charge utile de vecteur ;
- PostgreSQL : journal des executions (ingestion, evaluation), pour savoir
  quelle version de l'index a produit quels chiffres.

Les deux services sont optionnels a l'execution : si Docker n'est pas lance, le
pipeline continue en le signalant. Les index et les fichiers locaux restent la
source de verite de la demonstration ; MinIO et PostgreSQL apportent la
tracabilite et la persistance attendues par le cahier des charges.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maintidoc.config import Settings


class InfrastructureIndisponible(RuntimeError):
    """MinIO ou PostgreSQL ne repond pas."""


@dataclass
class StockageObjet:
    """Petit client S3 pour MinIO, limite aux operations utiles au projet."""

    endpoint: str
    acces: str
    secret: str
    bucket: str
    _client: Any = None

    @classmethod
    def depuis_parametres(cls, parametres: Settings) -> StockageObjet:
        return cls(
            endpoint=parametres.minio_endpoint,
            acces=parametres.minio_acces,
            secret=parametres.minio_secret,
            bucket=parametres.minio_bucket,
        )

    def client(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=self.endpoint,
                aws_access_key_id=self.acces,
                aws_secret_access_key=self.secret,
                config=Config(signature_version="s3v4", retries={"max_attempts": 2}),
            )
        return self._client

    def assurer_bucket(self) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        client = self.client()
        try:
            client.head_bucket(Bucket=self.bucket)
        except ClientError as erreur:
            code = erreur.response.get("Error", {}).get("Code", "")
            if code not in ("404", "NoSuchBucket"):
                raise InfrastructureIndisponible(f"MinIO : {erreur}") from erreur
            try:
                client.create_bucket(Bucket=self.bucket)
            except (BotoCoreError, ClientError) as creation:
                raise InfrastructureIndisponible(f"MinIO : {creation}") from creation
        except BotoCoreError as erreur:
            raise InfrastructureIndisponible(f"MinIO injoignable : {erreur}") from erreur

    def envoyer_fichier(self, cle: str, chemin: Path) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        content_type = "application/json" if chemin.suffix == ".json" else "image/png"
        try:
            self.client().upload_file(
                str(chemin), self.bucket, cle, ExtraArgs={"ContentType": content_type}
            )
        except (BotoCoreError, ClientError) as erreur:
            raise InfrastructureIndisponible(f"MinIO : envoi de {cle} impossible") from erreur

    def envoyer_dossier(self, dossier: Path, prefixe: str) -> int:
        self.assurer_bucket()
        envoyes = 0
        for chemin in sorted(dossier.iterdir()):
            if chemin.is_file():
                self.envoyer_fichier(f"{prefixe}/{chemin.name}", chemin)
                envoyes += 1
        return envoyes

    def lire(self, cle: str) -> bytes:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            reponse = self.client().get_object(Bucket=self.bucket, Key=cle)
            return bytes(reponse["Body"].read())
        except (BotoCoreError, ClientError) as erreur:
            raise InfrastructureIndisponible(f"MinIO : lecture de {cle} impossible") from erreur


@dataclass
class JournalPostgres:
    """Journal append-only des executions, en JSONB."""

    dsn: str

    def _connexion(self) -> Any:
        import psycopg

        try:
            return psycopg.connect(self.dsn, connect_timeout=3)
        except psycopg.Error as erreur:
            raise InfrastructureIndisponible(f"PostgreSQL injoignable : {erreur}") from erreur

    def assurer_schema(self) -> None:
        with self._connexion() as cnx:
            cnx.execute(
                """
                CREATE TABLE IF NOT EXISTS executions (
                    id BIGSERIAL PRIMARY KEY,
                    type TEXT NOT NULL,
                    horodatage TIMESTAMPTZ NOT NULL DEFAULT now(),
                    contenu JSONB NOT NULL
                )
                """
            )

    def enregistrer(self, type_execution: str, contenu: dict[str, object]) -> None:
        self.assurer_schema()
        with self._connexion() as cnx:
            cnx.execute(
                "INSERT INTO executions (type, contenu) VALUES (%s, %s)",
                (type_execution, json.dumps(contenu, ensure_ascii=False)),
            )

    def dernier(self, type_execution: str) -> dict[str, object] | None:
        with self._connexion() as cnx:
            ligne = cnx.execute(
                "SELECT contenu FROM executions WHERE type = %s ORDER BY id DESC LIMIT 1",
                (type_execution,),
            ).fetchone()
        return dict(ligne[0]) if ligne else None


def stockage_depuis_parametres(parametres: Settings) -> StockageObjet:
    return StockageObjet.depuis_parametres(parametres)


def journal_depuis_parametres(parametres: Settings) -> JournalPostgres:
    return JournalPostgres(parametres.postgres_dsn)


def archiver_ingestion(
    parametres: Settings,
    dossier_extraction: Path,
    manifeste: dict[str, object],
    *,
    verbeux: bool = True,
) -> dict[str, object]:
    """Copie figures et manifeste dans MinIO, journalise dans PostgreSQL.

    Ne leve pas : l'ingestion doit rester utilisable sans Docker. Le rapport
    d'ingestion indique explicitement si l'archivage a eu lieu, pour que le
    rapport ne presente pas comme fait ce qui n'a pas tourne.
    """
    etat: dict[str, object] = {"minio": False, "postgres": False, "figures": 0}
    stockage: StockageObjet | None = None
    try:
        stockage = stockage_depuis_parametres(parametres)
        figures = dossier_extraction / "figures"
        etat["figures"] = stockage.envoyer_dossier(figures, "figures")
        etat["minio"] = True
        if verbeux:
            print(f"   MinIO : {etat['figures']} figures archivees dans {stockage.bucket}")
    except InfrastructureIndisponible as erreur:
        if verbeux:
            print(f"   MinIO indisponible, poursuite sans archivage : {erreur}")

    manifeste_enrichi = {
        **manifeste,
        "archive_minio": etat["minio"],
        "figures_archivees": etat["figures"],
    }
    chemin_manifeste = dossier_extraction / "manifeste.json"
    chemin_manifeste.write_text(
        json.dumps(manifeste_enrichi, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if stockage is not None and etat["minio"]:
        try:
            stockage.envoyer_fichier("manifestes/ingestion.json", chemin_manifeste)
        except InfrastructureIndisponible as erreur:
            if verbeux:
                print(f"   MinIO : manifeste non archive ({erreur})")

    try:
        journal = journal_depuis_parametres(parametres)
        journal.enregistrer("ingestion", manifeste_enrichi)
        etat["postgres"] = True
        if verbeux:
            print("   PostgreSQL : ingestion journalisee")
    except InfrastructureIndisponible as erreur:
        if verbeux:
            print(f"   PostgreSQL indisponible, poursuite sans journal : {erreur}")
    return etat


def journaliser_indexation(
    parametres: Settings, rapport: dict[str, object], *, verbeux: bool = True
) -> bool:
    try:
        journal_depuis_parametres(parametres).enregistrer("indexation", rapport)
        if verbeux:
            print("   PostgreSQL : indexation journalisee")
        return True
    except InfrastructureIndisponible as erreur:
        if verbeux:
            print(f"   PostgreSQL indisponible, poursuite sans journal : {erreur}")
        return False


def patienter_service(url: str, secondes: int = 30) -> bool:
    """Attente utilisee par les scripts de demonstration, pas par l'API."""
    import urllib.error
    import urllib.request

    limite = time.monotonic() + secondes
    while time.monotonic() < limite:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except (urllib.error.URLError, TimeoutError):
            time.sleep(1)
    return False

"""Adaptateur du serveur llama.cpp (GGUF quantifie) pour le VLM.

Sur la RTX 5060 Laptop (sm_120), le backend bitsandbytes nf4 plafonne autour de
2 tokens/s. llama.cpp compile ses noyaux pour cette architecture et tourne sur
le meme modele Qwen3-VL-4B-Instruct en GGUF Q4_K_M, avec le projecteur
multimodal separe (``mmproj``). L'adaptateur lance le serveur localement, lui
parle en HTTP compatible OpenAI et l'arrete proprement a la liberation.

Le contrat reste celui de ``ModeleVisionLangage.generer`` : le generateur, le
verificateur et le graphe ne savent pas quel moteur est derriere. Le nom du
modele expose dans les metadonnees indique le moteur et la quantification.
"""

from __future__ import annotations

import atexit
import base64
import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from maintidoc.generation.vlm import ModeleIndisponible

NOM_PAR_DEFAUT = "Qwen/Qwen3-VL-4B-Instruct-GGUF Q4_K_M (llama.cpp)"


class ModeleServeurLlamaCpp:
    backend = "vlm"

    def __init__(
        self,
        modele: Path,
        mmproj: Path,
        executable: Path,
        *,
        nom: str = NOM_PAR_DEFAUT,
        contexte: int = 8192,
        ngl: int = 99,
        threads: int = 8,
        timeout_demarrage: float = 120.0,
        timeout_requete: float = 300.0,
        journal: Path | None = None,
        cache_ram_mo: int = 512,
        checkpoints_contexte: int = 4,
    ) -> None:
        self.nom = nom
        self.modele = Path(modele)
        self.mmproj = Path(mmproj)
        self.executable = Path(executable)
        self.contexte = contexte
        self.ngl = ngl
        self.threads = threads
        self.timeout_demarrage = timeout_demarrage
        self.timeout_requete = timeout_requete
        self.journal = journal
        self.cache_ram_mo = cache_ram_mo
        self.checkpoints_contexte = checkpoints_contexte
        self._process: subprocess.Popen[bytes] | None = None
        self._port: int | None = None
        self._verrou = threading.Lock()
        self._flux_journal: Any = None
        self.derniere_usage: dict[str, int] = {}

    @property
    def charge(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _commande(self, port: int) -> list[str]:
        return [
            str(self.executable),
            "-m",
            str(self.modele),
            "--mmproj",
            str(self.mmproj),
            "-ngl",
            str(self.ngl),
            "-c",
            str(self.contexte),
            "-t",
            str(self.threads),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "-np",
            "1",
            # Le cache de prompts en RAM (8 Gio par defaut) accumule les etats
            # de slots au fil des requetes et finit en « bad allocation » sur
            # une campagne longue ; on le borne et on limite les checkpoints.
            "--cache-ram",
            str(self.cache_ram_mo),
            "--ctx-checkpoints",
            str(self.checkpoints_contexte),
            "--alias",
            "maintidoc",
        ]

    @staticmethod
    def _port_libre() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as prise:
            prise.bind(("127.0.0.1", 0))
            return int(prise.getsockname()[1])

    def _journaliser(self, ligne: str) -> None:
        if self._flux_journal is not None:
            self._flux_journal.write(ligne)
            self._flux_journal.flush()

    def demarrer(self) -> None:
        if self.charge:
            return
        for chemin, libelle in (
            (self.executable, "llama-server"),
            (self.modele, "poids GGUF"),
            (self.mmproj, "projecteur multimodal mmproj"),
        ):
            if not chemin.is_file():
                raise ModeleIndisponible(f"{libelle} introuvable : {chemin}")
        port = self._port_libre()
        self._port = port
        if self.journal is not None:
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            self._flux_journal = self.journal.open("wb")
        sortie = subprocess.DEVNULL if self._flux_journal is None else self._flux_journal
        drapeaux = 0
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            drapeaux = subprocess.CREATE_NO_WINDOW
        try:
            self._process = subprocess.Popen(
                self._commande(port),
                stdin=subprocess.DEVNULL,
                stdout=sortie,
                stderr=subprocess.STDOUT,
                creationflags=drapeaux,
            )
        except OSError as erreur:
            self._fermer_journal()
            raise ModeleIndisponible(
                f"lancement de llama-server impossible : {type(erreur).__name__}: {erreur}"
            ) from erreur
        atexit.register(self.liberer)
        limite = time.monotonic() + self.timeout_demarrage
        while time.monotonic() < limite:
            if self._process.poll() is not None:
                code = self._process.returncode
                self._process = None
                detail = self._queue_journal()
                raise ModeleIndisponible(
                    f"llama-server s'est arrete au demarrage (code {code}) : {detail}"
                )
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=2
                ) as reponse_http:
                    if reponse_http.status == 200:
                        return
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(0.25)
        self.liberer()
        raise ModeleIndisponible(
            f"llama-server n'a pas repondu en {self.timeout_demarrage:.0f} s"
        )

    def _queue_journal(self) -> str:
        if self.journal is None or not self.journal.is_file():
            return "journal absent"
        try:
            contenu = self.journal.read_bytes()[-1500:].decode("utf-8", errors="replace")
        except OSError:
            return "journal illisible"
        return " | ".join(ligne.strip() for ligne in contenu.splitlines()[-6:])

    def _fermer_journal(self) -> None:
        if self._flux_journal is not None:
            try:
                self._flux_journal.close()
            finally:
                self._flux_journal = None

    @staticmethod
    def _image_data_url(source: bytes | Path) -> str:
        donnees = source.read_bytes() if isinstance(source, Path) else bytes(source)
        mime = "image/png" if donnees[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        encode = base64.b64encode(donnees).decode("ascii")
        return f"data:{mime};base64,{encode}"

    def _construire_requete(
        self, systeme: str, utilisateur: str, images: list[bytes | Path] | None, max_new_tokens: int
    ) -> dict[str, Any]:
        if images:
            morceaux: list[dict[str, Any]] = [
                {"type": "image_url", "image_url": {"url": self._image_data_url(source)}}
                for source in images
            ]
            morceaux.append({"type": "text", "text": utilisateur})
            contenu: list[dict[str, Any]] | str = morceaux
        else:
            contenu = utilisateur
        return {
            "model": "maintidoc",
            "messages": [
                {"role": "system", "content": systeme},
                {"role": "user", "content": contenu},
            ],
            "max_tokens": max_new_tokens,
            "temperature": 0.0,
            "top_k": 1,
            "seed": 42,
            "stream": False,
        }

    def _envoyer(self, port: int, charge: dict[str, Any]) -> dict[str, Any]:
        requete = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(charge, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(requete, timeout=self.timeout_requete) as reponse:
                donnees = json.loads(reponse.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as erreur:
            raise ModeleIndisponible(
                f"appel llama-server impossible : {type(erreur).__name__}: {erreur}"
            ) from erreur
        if not isinstance(donnees, dict):
            raise ModeleIndisponible("reponse llama-server illisible")
        return donnees

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str:
        with self._verrou:
            charge = self._construire_requete(systeme, utilisateur, images, max_new_tokens)
            self.demarrer()
            assert self._port is not None
            try:
                donnees = self._envoyer(self._port, charge)
            except ModeleIndisponible as erreur:
                # Un serveur usage (cache memoire sature, processus tombe) est
                # relance une fois : la requete est rejouee sans dupliquer
                # d'effet de bord, la generation etant sans etat cote serveur.
                cause = erreur.__cause__
                reessayable = (
                    isinstance(cause, urllib.error.HTTPError) and cause.code >= 500
                ) or isinstance(cause, ConnectionError) or (
                    isinstance(cause, urllib.error.URLError)
                    and isinstance(cause.reason, ConnectionError)
                )
                if not reessayable:
                    raise
                self.liberer()
                self.demarrer()
                assert self._port is not None
                donnees = self._envoyer(self._port, charge)
        choix = donnees.get("choices") or []
        if not isinstance(choix, list) or not choix:
            raise ModeleIndisponible("reponse llama-server sans choix")
        usage = donnees.get("usage")
        self.derniere_usage = (
            {
                str(cle): int(valeur)
                for cle, valeur in usage.items()
                if isinstance(valeur, (int, float))
            }
            if isinstance(usage, dict)
            else {}
        )
        message = choix[0].get("message") if isinstance(choix[0], dict) else None
        contenu = message.get("content") if isinstance(message, dict) else ""
        return str(contenu or "").strip()

    def liberer(self) -> None:
        processus = self._process
        self._process = None
        if processus is not None and processus.poll() is None:
            processus.terminate()
            try:
                processus.wait(timeout=10)
            except subprocess.TimeoutExpired:
                processus.kill()
                processus.wait(timeout=5)
        self._fermer_journal()

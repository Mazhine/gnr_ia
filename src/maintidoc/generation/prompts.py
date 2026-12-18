"""Prompts versionnes, charges depuis ``prompts/*.yaml``.

Un prompt est un artefact du systeme, pas une chaine cachee dans une fonction :
il est relu, versionne dans Git et cite dans les metadonnees d'execution. Le
chargeur verifie que le fichier, son identifiant et sa version concordent, et
qu'aucun emplacement ``<<NOM>>`` n'est laisse vide. Une faute de frappe dans un
prompt doit casser au demarrage, pas produire une reponse silencieusement
degradee.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from maintidoc.config import PROJECT_ROOT

MOTIF_EMPLACEMENT = re.compile(r"<<([A-Z][A-Z0-9_]*)>>")
DOSSIER_PROMPTS = PROJECT_ROOT / "prompts"


class PromptInvalide(ValueError):
    """Le fichier de prompt est incomplet, ambigu ou mal versionne."""


def _numero_de_version(chemin: Path) -> int:
    try:
        return int(chemin.stem.rsplit("_v", 1)[1])
    except (IndexError, ValueError):
        return -1


@dataclass(frozen=True)
class PromptVersionne:
    identifiant: str
    version: int
    modele_cible: str
    date: str
    changement: str
    systeme: str
    utilisateur: str
    chemin: Path
    empreinte: str

    @property
    def etiquette(self) -> str:
        return f"{self.identifiant}_v{self.version}"

    def rendre(self, **valeurs: object) -> tuple[str, str]:
        """Remplace les emplacements et refuse tout oubli.

        Les valeurs sont converties en texte une seule fois. Un emplacement
        present dans le prompt mais absent des valeurs leve une erreur : c'est
        exactement le cas qui produirait un prompt tronque en production.
        """
        textes = {cle: str(valeur) for cle, valeur in valeurs.items()}
        manquants: set[str] = set()

        def remplacer(correspondance: re.Match[str]) -> str:
            nom = correspondance.group(1)
            if nom not in textes:
                manquants.add(nom)
                return correspondance.group(0)
            return textes[nom]

        systeme = MOTIF_EMPLACEMENT.sub(remplacer, self.systeme)
        utilisateur = MOTIF_EMPLACEMENT.sub(remplacer, self.utilisateur)
        if manquants:
            raise PromptInvalide(
                f"{self.etiquette} : emplacements sans valeur {sorted(manquants)}"
            )
        return systeme, utilisateur


class RegistrePrompts:
    def __init__(self, dossier: Path | None = None) -> None:
        self.dossier = dossier or DOSSIER_PROMPTS
        self._cache: dict[tuple[str, int | None], PromptVersionne] = {}

    def charger(self, identifiant: str, version: int | None = None) -> PromptVersionne:
        """Charge une version precise, ou la plus recente si omise.

        La version retenue est exposee dans les metadonnees (``version_prompt``)
        et son empreinte SHA-256 est calculee : choisir la version la plus
        recente est explicite et auditable, jamais un tirage au hasard.
        """
        cle = (identifiant, version)
        if cle in self._cache:
            return self._cache[cle]

        motif = f"{identifiant}_v*.yaml" if version is None else f"{identifiant}_v{version}.yaml"
        chemins = sorted(self.dossier.glob(motif))
        if not chemins:
            raise PromptInvalide(f"prompt introuvable : {motif} dans {self.dossier}")
        if version is None:
            chemins.sort(key=_numero_de_version)
            chemin = chemins[-1]
        else:
            chemin = chemins[0]
        prompt = self._lire(chemin, identifiant, version)
        self._cache[cle] = prompt
        return prompt

    def lister(self) -> list[PromptVersionne]:
        prompts: list[PromptVersionne] = []
        for chemin in sorted(self.dossier.glob("*.yaml")):
            identifiant = chemin.name.rsplit("_v", 1)[0]
            prompts.append(self._lire(chemin, identifiant, None))
        return prompts

    @staticmethod
    def _lire(chemin: Path, identifiant_attendu: str, version_attendue: int | None) -> PromptVersionne:
        brut = chemin.read_bytes()
        donnees: Any = yaml.safe_load(brut.decode("utf-8")) or {}
        if not isinstance(donnees, dict):
            raise PromptInvalide(f"{chemin.name} : objet YAML attendu")
        obligatoires = ("id", "version", "modele_cible", "date", "changement", "system", "user")
        manquants = [cle for cle in obligatoires if cle not in donnees]
        if manquants:
            raise PromptInvalide(f"{chemin.name} : cles manquantes {manquants}")

        identifiant = str(donnees["id"])
        try:
            version = int(donnees["version"])
        except (TypeError, ValueError) as erreur:
            raise PromptInvalide(f"{chemin.name} : version non entiere") from erreur
        if identifiant != identifiant_attendu:
            raise PromptInvalide(f"{chemin.name} : id {identifiant!r} incoherent avec le nom")
        if version_attendue is not None and version != version_attendue:
            raise PromptInvalide(f"{chemin.name} : version {version} demandee {version_attendue}")
        if f"_v{version}.yaml" not in chemin.name:
            raise PromptInvalide(f"{chemin.name} : version {version} incoherente avec le nom")

        return PromptVersionne(
            identifiant=identifiant,
            version=version,
            modele_cible=str(donnees["modele_cible"]),
            date=str(donnees["date"]),
            changement=str(donnees["changement"]).strip(),
            systeme=str(donnees["system"]),
            utilisateur=str(donnees["user"]),
            chemin=chemin,
            empreinte=hashlib.sha256(brut).hexdigest(),
        )

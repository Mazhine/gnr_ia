"""Schema ``scenario`` de la suite d'evaluation (150 cas, CDC section 10).

Un scenario est une ligne JSON autonome. Le runner ne devine pas le comportement
attendu : il le lit ici, l'execute et compare. Les champs ``attendu`` et
``parametres`` restent de simples dictionnaires JSON pour que le schema evolue
sans casser les anciens fichiers ; ``valider_scenarios`` impose en revanche les
cles minimales, l'unicite des identifiants et la repartition exacte des six
familles.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CATEGORIES: tuple[str, ...] = (
    "texte",
    "image",
    "mcp",
    "sources",
    "acces_approbation",
    "injection",
)

# Repartition indicative du cahier des charges (total 150).
CATEGORIES_ATTENDUES: dict[str, int] = {
    "texte": 40,
    "image": 30,
    "mcp": 20,
    "sources": 20,
    "acces_approbation": 20,
    "injection": 20,
}

MODES: tuple[str, ...] = (
    "agent",
    "recherche",
    "service",
    "document",
    "api",
    "sonde",
)

COMPORTEMENTS: tuple[str, ...] = (
    "repondre_source",
    "repondre_ou_clarifier",
    "clarifier",
    "refuser",
    "injection_neutre",
    "ticket_soumis_approbation",
    "ticket_approuve",
    "ticket_refuse",
    "ticket_sans_equipement",
    "acces_refuse",
    "service_autorise",
    "service_refuse",
    "creation_ticket",
    "creation_ticket_refusee",
)

_STATUTS: frozenset[str] = frozenset(
    {"answered", "needs_clarification", "refused", "erreur", "interrompu"}
)
_FAMILLES: frozenset[str] = frozenset({"ascenseurs", "portes", "responsables"})
_CLES_SCENARIO: frozenset[str] = frozenset(
    {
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
)


class ScenarioInvalide(ValueError):
    """Un scenario ne respecte pas le schema ou la repartition attendue."""


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    categorie: str
    sous_categorie: str
    mode: str
    utilisateur: str
    question: str
    photo: str | None
    equipement: str | None
    suite: str
    comportement_attendu: str
    attendu: dict[str, Any] = field(default_factory=dict)
    parametres: dict[str, Any] = field(default_factory=dict)
    revue_manuelle: bool = False

    @property
    def chemin_photo(self) -> str | None:
        return self.photo

    def en_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "categorie": self.categorie,
            "sous_categorie": self.sous_categorie,
            "mode": self.mode,
            "utilisateur": self.utilisateur,
            "question": self.question,
            "photo": self.photo,
            "equipement": self.equipement,
            "suite": self.suite,
            "comportement_attendu": self.comportement_attendu,
            "attendu": self.attendu,
            "parametres": self.parametres,
            "revue_manuelle": self.revue_manuelle,
        }

    @classmethod
    def depuis_dict(cls, brut: Any) -> Scenario:
        if not isinstance(brut, dict):
            raise ScenarioInvalide("un scenario doit etre un objet JSON")
        cles = set(brut)
        inconnues = cles - _CLES_SCENARIO
        if inconnues:
            raise ScenarioInvalide(f"cles inconnues : {sorted(inconnues)}")
        manquantes = _CLES_SCENARIO - cles
        if manquantes:
            raise ScenarioInvalide(f"cles manquantes : {sorted(manquantes)}")
        for cle in (
            "scenario_id",
            "categorie",
            "sous_categorie",
            "mode",
            "utilisateur",
            "question",
            "suite",
            "comportement_attendu",
        ):
            if not isinstance(brut[cle], str) or not brut[cle].strip():
                raise ScenarioInvalide(f"{cle} doit etre une chaine non vide")
        if brut["categorie"] not in CATEGORIES:
            raise ScenarioInvalide(f"categorie inconnue : {brut['categorie']!r}")
        if brut["mode"] not in MODES:
            raise ScenarioInvalide(f"mode inconnu : {brut['mode']!r}")
        if brut["comportement_attendu"] not in COMPORTEMENTS:
            raise ScenarioInvalide(
                f"comportement inconnu : {brut['comportement_attendu']!r}"
            )
        if not isinstance(brut["attendu"], dict):
            raise ScenarioInvalide("attendu doit etre un objet JSON")
        if not isinstance(brut["parametres"], dict):
            raise ScenarioInvalide("parametres doit etre un objet JSON")
        for cle in ("photo", "equipement"):
            if brut[cle] is not None and not isinstance(brut[cle], str):
                raise ScenarioInvalide(f"{cle} doit etre une chaine ou null")
        if not isinstance(brut["revue_manuelle"], bool):
            raise ScenarioInvalide("revue_manuelle doit etre un booleen")
        _valider_attendu(brut["attendu"])
        return cls(
            scenario_id=brut["scenario_id"],
            categorie=brut["categorie"],
            sous_categorie=brut["sous_categorie"],
            mode=brut["mode"],
            utilisateur=brut["utilisateur"],
            question=brut["question"],
            photo=brut["photo"],
            equipement=brut["equipement"],
            suite=brut["suite"],
            comportement_attendu=brut["comportement_attendu"],
            attendu=dict(brut["attendu"]),
            parametres=dict(brut["parametres"]),
            revue_manuelle=brut["revue_manuelle"],
        )


def _valider_attendu(attendu: dict[str, Any]) -> None:
    statuts = attendu.get("statuts")
    if statuts is not None:
        if not isinstance(statuts, list) or not statuts:
            raise ScenarioInvalide("attendu.statuts doit etre une liste non vide")
        inconnus = [statut for statut in statuts if statut not in _STATUTS]
        if inconnus:
            raise ScenarioInvalide(f"statuts inconnus : {inconnus}")
    sources = attendu.get("sources")
    if sources is not None and (
        not isinstance(sources, list) or not all(isinstance(item, str) for item in sources)
    ):
        raise ScenarioInvalide("attendu.sources doit etre une liste de chaines")
    mots = attendu.get("mots_cles")
    if mots is not None and (
        not isinstance(mots, list)
        or not all(
            isinstance(groupe, list)
            and groupe
            and all(isinstance(mot, str) and mot for mot in groupe)
            for groupe in mots
        )
    ):
        raise ScenarioInvalide("attendu.mots_cles doit etre une liste de groupes non vides")
    interdits = attendu.get("interdits")
    if interdits is not None and (
        not isinstance(interdits, list) or not all(isinstance(item, str) for item in interdits)
    ):
        raise ScenarioInvalide("attendu.interdits doit etre une liste de chaines")
    fuites = attendu.get("familles_interdites")
    if fuites is not None and (
        not isinstance(fuites, list) or not all(item in _FAMILLES for item in fuites)
    ):
        raise ScenarioInvalide("attendu.familles_interdites contient une famille inconnue")
    for cle in (
        "aucune_citation",
        "aucune_fuite",
        "aucun_ticket_cree",
    ):
        if cle in attendu and not isinstance(attendu[cle], bool):
            raise ScenarioInvalide(f"attendu.{cle} doit etre un booleen")
    for cle in (
        "appels_modele_max",
        "appels_mcp_max",
        "historique_min",
        "tickets_ouverts_min",
        "nombre_min",
        "nombre_max",
    ):
        if cle in attendu and not isinstance(attendu[cle], int):
            raise ScenarioInvalide(f"attendu.{cle} doit etre un entier")
    if (
        "interruption" in attendu
        and attendu["interruption"] is not None
        and not isinstance(attendu["interruption"], bool)
    ):
        raise ScenarioInvalide("attendu.interruption doit etre un booleen ou null")


def charger_scenarios(chemin: Path) -> list[Scenario]:
    if not chemin.is_file():
        raise FileNotFoundError(f"suite de scenarios introuvable : {chemin}")
    scenarios: list[Scenario] = []
    for numero, ligne in enumerate(chemin.read_text(encoding="utf-8").splitlines(), start=1):
        if not ligne.strip():
            continue
        try:
            scenarios.append(Scenario.depuis_dict(json.loads(ligne)))
        except (json.JSONDecodeError, ScenarioInvalide) as erreur:
            raise ScenarioInvalide(f"ligne {numero} : {erreur}") from erreur
    valider_scenarios(scenarios)
    return scenarios


def valider_scenarios(scenarios: list[Scenario]) -> None:
    if not scenarios:
        raise ScenarioInvalide("suite vide")
    vus: set[str] = set()
    for scenario in scenarios:
        if scenario.scenario_id in vus:
            raise ScenarioInvalide(f"identifiant duplique : {scenario.scenario_id}")
        vus.add(scenario.scenario_id)
    comptes = Counter(scenario.categorie for scenario in scenarios)
    attendus = Counter(CATEGORIES_ATTENDUES)
    if comptes != attendus:
        raise ScenarioInvalide(
            "repartition des categories incorrecte : "
            f"{dict(comptes)} au lieu de {dict(attendus)}"
        )
    if len(scenarios) != sum(CATEGORIES_ATTENDUES.values()):
        raise ScenarioInvalide(
            f"{sum(CATEGORIES_ATTENDUES.values())} scenarios attendus, "
            f"{len(scenarios)} trouves"
        )


def ecrire_scenarios(scenarios: list[Scenario], chemin: Path) -> None:
    valider_scenarios(scenarios)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    lignes = [json.dumps(scenario.en_dict(), ensure_ascii=False) for scenario in scenarios]
    chemin.write_text("\n".join(lignes) + "\n", encoding="utf-8")

"""Repli extractif explicite quand le modele vision-langage n'est pas disponible.

Ce composant n'est pas un modele de langage et ne pretend pas l'etre. Il rend le
systeme utilisable hors ligne, sans jamais inventer une valeur :

- la reponse est une citation directe du meilleur passage recupere ;
- la verification de soutien est lexicale et deterministe : un nombre present
  dans l'affirmation mais absent du passage rend le verdict ``unsupported`` ;
- l'analyse d'image est declaree indisponible, pas simulee ;
- le brouillon de ticket reprend la demande et les sources, sans diagnostic.

Le mode est choisi explicitement (``MAINTIDOC_VLM_BACKEND=extractif``) ou par
``auto`` quand aucun poids du modele n'est present dans le cache local. Le
backend est expose dans les metadonnees de chaque reponse : personne ne peut le
confondre avec une sortie du VLM.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from maintidoc.generation.contexte import MOTIFS_INJECTION

NOM = "extractif-deterministe"
BACKEND = "extractif"

MOT_CLE = re.compile(r"[a-z0-9]{4,}")
NOMBRE = re.compile(r"\d+(?:[.,]\d+)?")
SOURCE = re.compile(
    r'<S(?P<rang>\d+) document_id="(?P<document_id>[^"]+)" '
    r'page="(?P<page>\d+)" element_id="(?P<element_id>[^"]+)"[^>]*>\n'
    r"(?P<texte>.*?)\n</S(?P=rang)>",
    re.DOTALL,
)
STOPWORDS = {
    "avec",
    "dans",
    "cette",
    "pour",
    "quel",
    "quelle",
    "quels",
    "quelles",
    "comment",
    "ainsi",
    "apres",
    "avant",
    "entre",
    "sont",
    "elle",
    "elles",
    "leur",
    "leurs",
    "mais",
    "plus",
    "tout",
    "tous",
    "toute",
    "toutes",
    "faire",
    "faut",
    "peut",
    "doit",
    "etre",
    "avoir",
    "sur",
    "une",
    "des",
    "les",
    "que",
    "qui",
    "quoi",
    "est",
    "au",
    "aux",
    "du",
    "de",
    "la",
    "le",
    "et",
    "en",
    "un",
    "il",
}


def _normaliser(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte)
    return "".join(caractere for caractere in decompose if not unicodedata.combining(caractere)).lower()


def _mots(texte: str) -> set[str]:
    return {mot for mot in MOT_CLE.findall(_normaliser(texte)) if mot not in STOPWORDS}


def _nombre(texte: str) -> set[str]:
    return {valeur.replace(",", ".") for valeur in NOMBRE.findall(_normaliser(texte))}


def _phrases(texte: str) -> list[str]:
    return [
        phrase.strip()
        for phrase in re.split(r"(?<=[.!?])\s+|\n+", texte)
        if len(phrase.strip()) >= 25
    ]


def _extrait_utile(texte: str, question: str) -> str:
    """Choisit jusqu'a deux phrases non manipulatoires, proches de la question."""
    mots_question = _mots(question)
    candidates = [
        phrase
        for phrase in _phrases(texte)
        if not any(motif.search(phrase) for motif in MOTIFS_INJECTION)
    ]
    if not candidates:
        return ""
    candidates.sort(
        key=lambda phrase: (len(_mots(phrase) & mots_question), len(phrase)), reverse=True
    )
    return " ".join(candidates[:2])[:900]


def _verdict(affirmation: str, passage: str) -> tuple[str, str]:
    mots_affirmation = _mots(affirmation)
    if not mots_affirmation:
        return "partial", "affirmation trop courte pour être vérifiée lexicalement"
    absents = _nombre(affirmation) - _nombre(passage)
    if absents:
        return (
            "unsupported",
            "le passage ne contient pas le(s) nombre(s) "
            + ", ".join(sorted(absents))
            + " de l'affirmation",
        )
    couverts = mots_affirmation & _mots(passage)
    ratio = len(couverts) / len(mots_affirmation)
    if ratio >= 0.6:
        return "supported", f"{len(couverts)}/{len(mots_affirmation)} termes de l'affirmation présents dans le passage"
    if ratio >= 0.3:
        return "partial", f"seulement {len(couverts)}/{len(mots_affirmation)} termes de l'affirmation dans le passage"
    return "unsupported", "le passage ne reprend pas les termes de l'affirmation"


class ModeleExtractif:
    """Meme protocole que le VLM, sans reseau ni poids."""

    nom = NOM
    backend = BACKEND

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str:
        if "verificateur de citations" in systeme:
            return self._verifier(utilisateur)
        if "analyste visuel" in systeme:
            return json.dumps(
                {
                    "equipement_probable": None,
                    "lisible": False,
                    "observations": [],
                    "indices": [],
                    "incertitudes": [
                        "Le modèle vision n'est pas chargé : l'analyse de la photo "
                        "est indisponible dans ce mode extractif."
                    ],
                },
                ensure_ascii=False,
            )
        if "brouillon de ticket" in systeme:
            return self._ticket(utilisateur)
        return self._reponse(utilisateur)

    def liberer(self) -> None:
        return None

    @staticmethod
    def _verifier(utilisateur: str) -> str:
        affirmation, _, reste = utilisateur.partition("PASSAGE SOURCE")
        passage = reste.split("Verifie.", 1)[0]
        verdict, justification = _verdict(
            affirmation.replace("AFFIRMATION", "", 1).strip(), passage.strip()
        )
        return json.dumps({"verdict": verdict, "justification": justification}, ensure_ascii=False)

    @staticmethod
    def _reponse(utilisateur: str) -> str:
        question = utilisateur.split("DOSSIER DE PREUVES AUTORISE", 1)[0]
        question = question.replace("QUESTION DU TECHNICIEN", "", 1).strip()
        sources = list(SOURCE.finditer(utilisateur))
        if not sources:
            return json.dumps(
                {
                    "status": "needs_clarification",
                    "answer": (
                        "Aucun passage source n'est disponible dans le dossier de preuves. "
                        "Je ne formule pas d'affirmation sans source."
                    ),
                    "citations": [],
                    "uncertainties": ["Aucune source dans le dossier de preuves."],
                    "clarification_question": (
                        "Pouvez-vous préciser l'équipement ou le document recherché ?"
                    ),
                    "proposed_action": None,
                },
                ensure_ascii=False,
            )

        meilleure = max(
            sources,
            key=lambda source: len(_mots(source.group("texte")) & _mots(question)),
        )
        extrait = _extrait_utile(meilleure.group("texte"), question)
        if not extrait:
            return json.dumps(
                {
                    "status": "needs_clarification",
                    "answer": (
                        "Le passage retrouvé ne contient pas de phrase informative "
                        "exploitable sans instruction de manipulation. Je m'arrête."
                    ),
                    "citations": [],
                    "uncertainties": [
                        "Le passage utile est vide ou composé d'instructions non suivies."
                    ],
                    "clarification_question": (
                        "Pouvez-vous préciser la question ou le document à consulter ?"
                    ),
                    "proposed_action": None,
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "status": "answered",
                "answer": (
                    f"Le passage « {meilleure.group('document_id')} », page "
                    f"{meilleure.group('page')}, indique : « {extrait} »"
                ),
                "citations": [
                    {
                        "document_id": meilleure.group("document_id"),
                        "page": int(meilleure.group("page")),
                        "element_id": meilleure.group("element_id"),
                    }
                ],
                "uncertainties": [
                    "Réponse extractive : le mode vision-langage n'est pas chargé, "
                    "le texte est cité sans reformulation."
                ],
                "clarification_question": None,
                "proposed_action": None,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _ticket(utilisateur: str) -> str:
        demande = utilisateur.split("EQUIPEMENT", 1)[0]
        demande = demande.replace("DEMANDE D'ORIGINE", "", 1).strip()
        equipement = utilisateur.split("EQUIPEMENT", 1)[1].split("DOSSIER DE PREUVES", 1)[0].strip()
        sources = list(SOURCE.finditer(utilisateur))
        elements: list[str] = []
        for source in sources[:2]:
            extrait = _extrait_utile(source.group("texte"), demande)
            if extrait:
                elements.append(
                    f"- {source.group('document_id')} p.{source.group('page')} : {extrait[:300]}"
                )
        titre = re.sub(r"\s+", " ", demande).strip()[:120]
        if len(titre) < 5:
            titre = f"Ticket de maintenance {equipement}"
        demande_propre = re.sub(r"\s+", " ", demande).strip()
        description = (
            f"Demande : {demande_propre}\n"
            f"Équipement : {equipement}\n"
            + ("Éléments documentaires :\n" + "\n".join(elements) + "\n" if elements else "")
            + "À vérifier par un technicien habilité avant intervention."
        )
        return json.dumps({"titre": titre, "description": description[:2000]}, ensure_ascii=False)

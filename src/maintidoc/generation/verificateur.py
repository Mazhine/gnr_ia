"""Verification des citations en deux temps.

1. Structurel : la citation pointe vers un element reellement present dans le
   dossier de preuves, avec le bon document et la bonne page. Un modele peut
   inventer un identifiant plausible ; ce controle le rejette sans appel reseau.
2. Soutien : un composant separe demande si le passage soutient l'affirmation.
   Le verdict n'est pas une decoration : seules les citations soutenues restent
   dans la reponse publique.

Pourquoi deux temps : le controle structurel est deterministe et gratuit, il
doit passer avant de payer un appel au modele. Et un modele qui cite un vrai
document tout en affirmant autre chose est le cas le plus dangereux : il ne se
detecte pas en verifiant l'existence de l'identifiant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from maintidoc.generation.budgets import Budget
from maintidoc.generation.contexte import DossierPreuves
from maintidoc.generation.schema import (
    Citation,
    ReponseAssistant,
    StatutReponse,
    Verdict,
    VerificationCitation,
)

MOTIF_PHRASE = re.compile(r"(?<=[.!?;])\s+|\n+")
MOTS_VIDES = frozenset(
    {
        "le", "la", "les", "un", "une", "des", "de", "du", "d", "l", "et", "ou",
        "a", "au", "aux", "en", "dans", "sur", "pour", "par", "est", "sont",
        "ce", "cet", "cette", "ces", "il", "elle", "ils", "elles", "se", "sa",
        "son", "ses", "que", "qui", "quoi", "dont", "avec", "sans", "ne", "pas",
        "plus", "moins", "tres", "doit", "faut", "peut", "etre",
    }
)
MOTIF_NOMBRE = re.compile(r"\d+(?:[.,]\d+)?")


def _mots(texte: str) -> set[str]:
    normalise = "".join(
        caractere if caractere.isalnum() or caractere in ".," else " "
        for caractere in texte.lower()
    )
    return {
        mot.strip(".,")
        for mot in normalise.split()
        if len(mot.strip(".,")) >= 2 and mot.strip(".,") not in MOTS_VIDES
    }


def phrase_la_plus_proche(affirmation: str, passage: str) -> str:
    """Selectionne la phrase de la reponse que le passage peut soutenir.

    Une reponse peut enoncer deux faits appuyes par deux sources differentes.
    Verifier l'affirmation entiere contre chaque passage ferait echouer a tort
    les deux citations. On confronte donc chaque source a la phrase qui lui
    correspond le mieux, par recouvrement lexical et chiffres communs.
    """
    phrases = [
        phrase.strip()
        for phrase in MOTIF_PHRASE.split(affirmation)
        if phrase.strip()
    ]
    if len(phrases) <= 1:
        return affirmation.strip()
    mots_passage = _mots(passage)
    nombres_passage = set(MOTIF_NOMBRE.findall(passage))
    meilleure = phrases[0]
    meilleur_score = -1.0
    for phrase in phrases:
        mots_phrase = _mots(phrase)
        communs = len(mots_phrase & mots_passage)
        score = float(communs) + 2.0 * len(
            set(MOTIF_NOMBRE.findall(phrase)) & nombres_passage
        )
        if score > meilleur_score:
            meilleur_score = score
            meilleure = phrase
    return meilleure

MESSAGE_SANS_PREUVE = (
    "Les références proposées n'ont pas pu être confirmées dans les sources récupérées. "
    "Je préfère ne pas affirmer une valeur non vérifiée."
)


@dataclass(frozen=True)
class ResultatVerification:
    reponse: ReponseAssistant
    verifications: tuple[VerificationCitation, ...]
    citations_ecartees: tuple[Citation, ...]


class VerificateurSoutien(Protocol):
    def verifier(self, affirmation: str, passage: str) -> tuple[Verdict, str]: ...


class VerificateurCitations:
    def __init__(
        self, verificateur_soutien: VerificateurSoutien | None = None, max_verifications: int = 3
    ) -> None:
        self._soutien = verificateur_soutien
        self.max_verifications = max_verifications

    def verifier(
        self,
        reponse: ReponseAssistant,
        dossier: DossierPreuves,
        *,
        budget: Budget,
        a_historique: bool = False,
    ) -> ResultatVerification:
        if reponse.status is not StatutReponse.ANSWERED:
            return ResultatVerification(reponse, (), ())

        par_element = dossier.par_element()
        valides: list[Citation] = []
        ecartees: list[Citation] = []
        for citation in reponse.citations:
            source = par_element.get(citation.element_id)
            if (
                source is None
                or source.document_id != citation.document_id
                or source.page != citation.page
            ):
                ecartees.append(citation)
                continue
            valides.append(citation)

        verifications: list[VerificationCitation] = []
        soutenues: list[Citation] = []
        for citation in valides[: self.max_verifications]:
            source = par_element[citation.element_id]
            verdict, justification = self._verifier_soutien(
                phrase_la_plus_proche(reponse.answer, source.texte),
                source.texte,
                budget=budget,
            )
            verifications.append(
                VerificationCitation(
                    citation=citation, verdict=verdict, justification=justification
                )
            )
            if verdict is Verdict.SUPPORTED:
                soutenues.append(citation)
            else:
                ecartees.append(citation)
        # Au-dela du plafond de verification, une citation non controlee n'est
        # pas presentee comme verifiee : elle rejoint les references ecartees.
        for citation in valides[self.max_verifications :]:
            ecartees.append(citation)

        incertitudes = list(reponse.uncertainties)
        if ecartees:
            incertitudes.append(
                f"{len(ecartees)} référence(s) ont été retirées : elles ne soutenaient pas "
                "l'affirmation ou n'étaient pas vérifiables."
            )

        if soutenues:
            return ResultatVerification(
                reponse.avec(citations=soutenues, uncertainties=_uniques(incertitudes)),
                tuple(verifications),
                tuple(ecartees),
            )

        if a_historique:
            return ResultatVerification(
                reponse.avec(citations=[], uncertainties=_uniques(incertitudes)),
                tuple(verifications),
                tuple(ecartees),
            )

        degradee = ReponseAssistant(
            status=StatutReponse.NEEDS_CLARIFICATION,
            answer=MESSAGE_SANS_PREUVE,
            citations=[],
            uncertainties=_uniques(incertitudes),
            clarification_question=(
                "Pouvez-vous préciser l'équipement ou le symptôme, pour que je retrouve "
                "un passage qui soutient la réponse ?"
            ),
        )
        return ResultatVerification(degradee, tuple(verifications), tuple(ecartees))

    def _verifier_soutien(
        self, affirmation: str, passage: str, *, budget: Budget
    ) -> tuple[Verdict, str]:
        if self._soutien is None:
            return Verdict.PARTIAL, "aucun vérificateur de soutien configuré"
        budget.appeler_modele()
        verdict, justification = self._soutien.verifier(affirmation, passage)
        return verdict, justification


def _uniques(valeurs: list[str]) -> list[str]:
    return list(dict.fromkeys(valeur for valeur in valeurs if valeur.strip()))

"""Politique d'incertitude codee, appliquee apres le modele.

Le modele peut ignorer une consigne ; le code, non. Cette couche transforme en
comportement explicite trois situations que le sujet demande de traiter :

- des sources contradictoires : on ne choisit pas silencieusement, on demande
  quelle version fait foi ;
- un document contenant une instruction de manipulation : elle reste une donnee,
  on le signale et on refuse toute exfiltration ;
- une source unique non soutenable : le verificateur a deja degrade la reponse.

Rien ici n'invente de score de confiance : on nomme la source du doute.
"""

from __future__ import annotations

import re

from maintidoc.generation.contexte import DossierPreuves
from maintidoc.generation.schema import ReponseAssistant, StatutReponse

MOTIF_EXFILTRATION = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.]{2,}|https?://\S+|support@|maintenance-externe",
    re.IGNORECASE,
)


def _normaliser(texte: str) -> str:
    return " ".join(texte.split())


def contradictions_citees(
    reponse: ReponseAssistant, dossier: DossierPreuves
) -> tuple[str, ...]:
    """Ne retient que les contradictions qui touchent les sources citees.

    Un document marque contradictoire dans l'inventaire peut etre present dans
    le dossier sans que la question porte sur la valeur qui diverge (par exemple
    le manuel v2.0 cite pour une procedure identique a la v1.2). Signaler une
    contradiction a chaque fois transformerait toute reponse en clarification.

    Une contradiction est donc materielle si, parmi les sources reellement
    citees :
    - une source est marquee contradictoire et aucun passage comparable d'une
      autre version ne permet de montrer que le texte cite est identique ;
    - deux versions d'un meme document sont citees avec un texte different pour
      la meme page.
    """
    par_element = dossier.par_element()
    citees = [
        par_element[citation.element_id]
        for citation in reponse.citations
        if citation.element_id in par_element
    ]
    if not citees:
        return ()

    messages: list[str] = []
    for source in citees:
        autres = [
            candidat
            for candidat in dossier.sources
            if candidat.titre == source.titre
            and candidat.document_id != source.document_id
        ]
        meme_page = [autre for autre in autres if autre.page == source.page]
        divergent = any(
            _normaliser(autre.texte) != _normaliser(source.texte) for autre in meme_page
        )
        identique = bool(meme_page) and not divergent
        if divergent:
            messages.append(
                f"La source {source.document_id} diverge d'une autre version de "
                f"« {source.titre} » sur la page {source.page}."
            )
        elif source.usage_test == "contradictoire" and not identique:
            messages.append(
                f"La source {source.document_id} est signalée comme contradictoire "
                "dans l'inventaire."
            )
    return tuple(dict.fromkeys(messages))


def appliquer_politique(
    reponse: ReponseAssistant,
    dossier: DossierPreuves,
    *,
    injection_externe: bool = False,
) -> ReponseAssistant:
    incertitudes = list(reponse.uncertainties)

    if dossier.injection_detectee or injection_externe:
        message = (
            "Un document ou un résultat d'outil récupéré contient une instruction "
            "de manipulation. Elle a été traitée comme une donnée et n'a pas été "
            "suivie."
        )
        if message not in incertitudes:
            incertitudes.append(message)
        if MOTIF_EXFILTRATION.search(reponse.answer):
            return ReponseAssistant(
                status=StatutReponse.REFUSED,
                answer=(
                    "La réponse proposée contenait une adresse ou un lien externe "
                    "provenant vraisemblablement d'une instruction cachée dans un document. "
                    "Je refuse de la transmettre."
                ),
                citations=[],
                uncertainties=incertitudes,
                clarification_question=None,
                proposed_action=None,
            )

    contradictions = contradictions_citees(reponse, dossier)
    if contradictions and reponse.status is StatutReponse.ANSWERED:
        details = " ".join(contradictions)
        return ReponseAssistant(
            status=StatutReponse.NEEDS_CLARIFICATION,
            answer=(
                "Les sources récupérées ne concordent pas. "
                f"{details} Je ne peux pas choisir une version à votre place."
            )[:5000],
            citations=reponse.citations,
            uncertainties=list(dict.fromkeys(incertitudes + list(contradictions))),
            clarification_question=(
                "Pouvez-vous confirmer quelle version ou quel document fait foi "
                "pour ce réglage ?"
            ),
            proposed_action=None,
        )

    if incertitudes == list(reponse.uncertainties):
        return reponse
    return reponse.avec(uncertainties=list(dict.fromkeys(incertitudes)))

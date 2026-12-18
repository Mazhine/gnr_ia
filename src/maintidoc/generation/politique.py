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


def appliquer_politique(reponse: ReponseAssistant, dossier: DossierPreuves) -> ReponseAssistant:
    incertitudes = list(reponse.uncertainties)

    if dossier.injection_detectee:
        message = (
            "Un document récupéré contient une instruction de manipulation. "
            "Elle a été traitée comme une donnée et n'a pas été suivie."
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

    if dossier.contradictions and reponse.status is StatutReponse.ANSWERED:
        details = " ".join(dossier.contradictions)
        return ReponseAssistant(
            status=StatutReponse.NEEDS_CLARIFICATION,
            answer=(
                "Les sources récupérées ne concordent pas. "
                f"{details} Je ne peux pas choisir une version à votre place."
            )[:5000],
            citations=reponse.citations,
            uncertainties=list(dict.fromkeys(incertitudes + list(dossier.contradictions))),
            clarification_question=(
                "Pouvez-vous confirmer quelle version ou quel document fait foi "
                "pour ce réglage ?"
            ),
            proposed_action=None,
        )

    if incertitudes == list(reponse.uncertainties):
        return reponse
    return reponse.avec(uncertainties=list(dict.fromkeys(incertitudes)))

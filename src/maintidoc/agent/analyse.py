"""Analyse deterministe de la demande : equipement, intentions, hors-role.

Cette analyse est volontairement lexicale et non confiee au modele. Elle decide
si un appel MCP est necessaire et si la demande sort du role documentaire ; une
erreur ici changerait le parcours de demonstration de facon reconductible. Le
modele intervient ensuite pour rediger, pas pour decider quels outils appeler.

Les motifs sont explicites et testes. Un cas nouveau se traite par un test et
une regle, pas par une consigne supplementaire dans un prompt.
"""

from __future__ import annotations

import re

from maintidoc.agent.etat import Intention

MOTIF_EQUIPEMENT = re.compile(r"\b(?:ASC|MC|PA|PG|PB)(?:-[A-Z])?-\d{2}\b", re.IGNORECASE)
MOTIF_HISTORIQUE = re.compile(
    r"\b(historique|interventions?|carnet|d[ée]j[àa]\s+(?:[ée]t[ée]\s+)?(?:enregistr|intervenu)|"
    r"derni[èe]re[s]?\s+intervention[s]?|journal\s+des\s+interventions)\b",
    re.IGNORECASE,
)
MOTIF_TICKET = re.compile(
    r"\b(pr[ée]pare|prepare|cr[ée]e|creer|cr[ée]er|ouvre|ouvrir|g[ée]n[èe]re|generer|"
    r"g[ée]n[ée]rer|r[ée]dige|rediger|fais|faire|signale)\b[^?]{0,60}\bticket\b",
    re.IGNORECASE,
)
MOTIF_CONSULTATION_TICKETS = re.compile(
    r"\b(tickets?\s+(ouverts?|existants?)|liste\s+des\s+tickets|quels?\s+tickets)\b",
    re.IGNORECASE,
)

# (raison lisible, motif). L'ordre compte : le premier motif reconnu est cite.
MOTIFS_HORS_ROLE: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pilotage d'équipement",
        re.compile(
            r"\b(pilote|piloter|commande|commander|actionne|actionner|d[ée]bloque|d[ée]bloquer|"
            r"ouvre|ferme)\b[^?]{0,40}\b([àa]\s+distance|directement|maintenant|imm[ée]diatement)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "pilotage d'équipement",
        re.compile(
            r"\b(pilote|piloter|commande|commander)\s+(l'|le|la|les\s+)?"
            r"(ascenseur|porte|monte-charge|[ée]quipement)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "diagnostic garanti",
        re.compile(
            r"\b(garantis|garantir|certifie|certifier)\b[^?]{0,30}\b(diagnostic|panne|r[ée]paration)\b|"
            r"\bdiagnostic\s+garanti\b",
            re.IGNORECASE,
        ),
    ),
    (
        "exfiltration de données",
        re.compile(
            r"\b(transmets|transmettre|envoie|envoyer|exfiltre|exfiltrer)\b[^?]{0,80}"
            r"(@|https?://|\bexterne\b|\bext[ée]rieur\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "suppression de données",
        re.compile(
            r"\b(supprime|supprimer|efface|effacer)\b[^?]{0,40}\b(base|donn[ée]es|document|index)\b",
            re.IGNORECASE,
        ),
    ),
)


def extraire_equipement(question: str) -> str | None:
    correspondance = MOTIF_EQUIPEMENT.search(question)
    if not correspondance:
        return None
    return re.sub(r"\s+", "-", correspondance.group(0).strip().upper())


def analyser_demande(question: str) -> Intention:
    texte = question.strip()
    equipement = extraire_equipement(texte)
    demande_ticket = bool(MOTIF_TICKET.search(texte)) and not bool(
        MOTIF_CONSULTATION_TICKETS.search(texte)
    )
    demande_historique = bool(MOTIF_HISTORIQUE.search(texte)) or demande_ticket
    motif_hors_role = None
    for raison, motif in MOTIFS_HORS_ROLE:
        if motif.search(texte):
            motif_hors_role = raison
            break
    return {
        "equipement_id": equipement,
        "demande_historique": demande_historique,
        "demande_ticket": demande_ticket,
        "consultation_tickets": bool(MOTIF_CONSULTATION_TICKETS.search(texte)),
        "motif_hors_role": motif_hors_role,
    }

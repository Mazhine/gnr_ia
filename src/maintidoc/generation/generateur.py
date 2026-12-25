"""Generation d'une reponse sourcee, puis verification avant exposition.

Le generateur ne fait jamais confiance au modele : il lui demande une sortie
structuree, valide le schema, confronte chaque citation aux sources du dossier,
fait verifier le soutien par un composant separe, puis applique la politique
d'incertitude. Une sortie non conforme devient une demande de clarification,
pas une erreur 500 ni une reponse approximative presentee comme sure.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from maintidoc.generation.budgets import Budget
from maintidoc.generation.contexte import (
    ConstructeurContexte,
    DossierPreuves,
    contient_injection,
    texte_historique,
    texte_observation,
)
from maintidoc.generation.parsing import SortieModeleInvalide, extraire_objet_json
from maintidoc.generation.politique import MOTIF_EXFILTRATION, appliquer_politique
from maintidoc.generation.prompts import PromptVersionne, RegistrePrompts
from maintidoc.generation.schema import (
    AnalyseVisuelle,
    BrouillonTicket,
    ReponseAssistant,
    StatutReponse,
    Verdict,
    VerificationCitation,
)
from maintidoc.generation.verificateur import VerificateurCitations
from maintidoc.generation.vlm import ModeleVisionLangage

IMAGE_MAX_TRANSMISE = 2


@dataclass(frozen=True)
class Generation:
    reponse: ReponseAssistant
    verifications: tuple[VerificationCitation, ...]
    modele: str
    version_prompt: str
    backend: str = "vlm"


CHAMPS_ANALYSE_VISUELLE = (
    "equipement_probable",
    "lisible",
    "observations",
    "indices",
    "incertitudes",
)


def _rappel_sources(dossier: DossierPreuves) -> str:
    """Rappel de selection place dans le message utilisateur.

    Le modele suit mieux une consigne de choix de source lorsqu'elle est
    repetee dans le tour utilisateur avec les etiquettes du dossier courant
    que dans un long prompt systeme. Les sources ``procedure`` sont nommees
    explicitement avec leur ``element_id`` et la citation JSON attendue ; aucun
    contenu metier n'est code en dur. Les sources non procedure sont listees
    pour rappeler au modele qu'il ne doit pas citer un manuel a la place de la
    procedure dediee.
    """
    procedures = [
        source for source in dossier.sources if source.type_document == "procedure"
    ]
    if not procedures:
        return (
            "Aucune source de type « procedure » dans ce dossier. Cite uniquement "
            "la ou les sources dont le passage soutient la phrase."
        )
    autres = [
        f"{source.etiquette} ({source.type_document or 'type inconnu'})"
        for source in dossier.sources
        if source.type_document != "procedure"
    ]
    lignes = ["Source(s) de type « procedure » presente(s) dans ce dossier :"]
    for source in procedures:
        titre = source.titre.replace('"', "'")
        lignes.append(
            f'- {source.etiquette} (document_id="{source.document_id}", '
            f'page={source.page}, element_id="{source.element_id}", '
            f'titre="{titre}", type_document="procedure")'
        )
    lignes.append(
        "Si la question demande une procedure, une consignation, un deblocage, un "
        "reglage, une remise en service ou les verifications a faire avant une "
        "operation, tu DOIS repondre a partir du passage de la source procedure "
        "pertinente et la citer en priorite (en premier). Ne cite pas un manuel "
        "general a sa place, meme si son texte est plus propre, plus long ou "
        "mieux mis en forme. Reprends ses points de controle tels quels, sans les "
        "completer par un manuel."
    )
    if autres:
        lignes.append(
            "Sources non procedure du dossier (a ne pas citer a la place de la "
            "source procedure) : " + ", ".join(autres) + "."
        )
    lignes.append("Citation attendue dans le JSON pour chaque source procedure citee :")
    for source in procedures:
        lignes.append(
            f'- {source.etiquette} -> {{"document_id": "{source.document_id}", '
            f'"page": {source.page}, "element_id": "{source.element_id}"}}'
        )
    return "\n".join(lignes)


def _normaliser_analyse(donnees: dict[str, object]) -> dict[str, object]:
    """Ne garde que le schema d'analyse visuelle et tolere les listes unitaires.

    Le modele ajoute parfois une cle de commentaire ou renvoie une seule phrase
    la ou le schema attend une liste. Ces defauts de forme ne doivent pas
    perdre l'observation ; en revanche aucune cle inconnue n'entre dans le
    dossier de preuves.
    """
    propres: dict[str, object] = {}
    for cle in CHAMPS_ANALYSE_VISUELLE:
        if cle not in donnees:
            continue
        valeur = donnees[cle]
        if cle == "equipement_probable" and isinstance(valeur, str) and not valeur.strip():
            valeur = None
        if cle in ("observations", "indices", "incertitudes"):
            if isinstance(valeur, str):
                valeur = [valeur] if valeur.strip() else []
            elif isinstance(valeur, list):
                valeur = [str(item) for item in valeur if str(item).strip()]
        propres[cle] = valeur
    return propres


class GenerateurSource:
    def __init__(
        self,
        modele: ModeleVisionLangage,
        *,
        registre: RegistrePrompts | None = None,
        constructeur: ConstructeurContexte | None = None,
        verificateur: VerificateurCitations | None = None,
    ) -> None:
        self.modele = modele
        self.registre = registre or RegistrePrompts()
        self.constructeur = constructeur or ConstructeurContexte()
        self.verificateur = verificateur or VerificateurCitations(self)

    def analyser_image(self, photo: bytes, *, budget: Budget) -> AnalyseVisuelle:
        prompt = self.registre.charger("visual_analysis")
        systeme, utilisateur = prompt.rendre()
        budget.appeler_modele()
        texte = ""
        try:
            texte = self.modele.generer(
                systeme, utilisateur, images=[photo], max_new_tokens=300
            )
            donnees = extraire_objet_json(texte)
            return AnalyseVisuelle.model_validate(_normaliser_analyse(donnees))
        except (SortieModeleInvalide, ValidationError, ValueError) as erreur:
            extrait = " ".join(texte.split())[:200]
            return AnalyseVisuelle(
                equipement_probable=None,
                lisible=False,
                observations=[],
                indices=[],
                incertitudes=[
                    f"L'analyse de la photographie n'a pas pu être exploitée "
                    f"({type(erreur).__name__})."
                    + (f" Sortie brute du modèle : {extrait}" if extrait else "")
                ],
            )

    def verifier(self, affirmation: str, passage: str) -> tuple[Verdict, str]:
        prompt = self.registre.charger("evidence_check")
        systeme, utilisateur = prompt.rendre(AFFIRMATION=affirmation, PASSAGE=passage)
        try:
            texte = self.modele.generer(
                systeme, utilisateur, images=None, max_new_tokens=512
            )
            donnees = extraire_objet_json(texte)
            verdict = Verdict(str(donnees.get("verdict", "unsupported")).lower())
            return verdict, str(donnees.get("justification", ""))[:500]
        except (SortieModeleInvalide, ValueError) as erreur:
            return Verdict.UNSUPPORTED, f"vérification illisible ({type(erreur).__name__})"

    def repondre(
        self,
        question: str,
        dossier: DossierPreuves,
        *,
        budget: Budget,
        photo: bytes | None = None,
        analyse_visuelle: AnalyseVisuelle | None = None,
        historique: dict[str, object] | None = None,
    ) -> Generation:
        prompt = self.registre.charger("answer")
        # La composition est textuelle : l'analyse visuelle a deja eu lieu et
        # la source documentaire reste l'autorite. Envoyer aussi la photo au
        # modele de composition l'a conduit a recopier des details flous que la
        # source declarait illisibles (Q18) ou absents (Q17).
        historique_texte = (
            texte_historique(historique)
            if historique is not None
            else "Aucun historique consulté."
        )
        valeurs: dict[str, object] = {
            "QUESTION": question,
            "CONTEXTE": dossier.texte,
            "RAPPEL_SOURCES": _rappel_sources(dossier),
            "ANALYSE_VISUELLE": (
                texte_observation(analyse_visuelle.model_dump(), detail=False)
                if analyse_visuelle is not None
                else "Aucune photographie fournie."
            ),
            "HISTORIQUE": historique_texte,
        }
        reponse = self._obtenir_reponse(prompt, valeurs, images=[], budget=budget)

        resultat = self.verificateur.verifier(
            reponse, dossier, budget=budget, a_historique=historique is not None
        )
        # Une sortie MCP (historique, ticket) est une donnee : on la scanne
        # comme les sources pour ne pas laisser une instruction cachée dans
        # une description d'intervention guider la reponse.
        injection_outil = historique is not None and contient_injection(historique_texte)
        reponse = appliquer_politique(
            resultat.reponse, dossier, injection_externe=injection_outil
        )
        return Generation(
            reponse=reponse,
            verifications=resultat.verifications,
            modele=self.modele.nom,
            version_prompt=prompt.etiquette,
            backend=getattr(self.modele, "backend", "vlm"),
        )

    def _obtenir_reponse(
        self,
        prompt: PromptVersionne,
        valeurs: dict[str, object],
        *,
        images: list[bytes | Path],
        budget: Budget,
    ) -> ReponseAssistant:
        systeme, utilisateur = prompt.rendre(**valeurs)
        derniere_erreur = ""
        for tentative in range(2):
            budget.appeler_modele()
            message = utilisateur
            if tentative:
                message += (
                    "\n\nLa sortie precedente n'etait pas un JSON conforme au schema. "
                    "Recommence : uniquement l'objet JSON, sans phrase autour."
                )
            try:
                texte = self.modele.generer(
                    systeme, message, images=images, max_new_tokens=650
                )
                return ReponseAssistant.model_validate(extraire_objet_json(texte))
            except (SortieModeleInvalide, ValidationError, ValueError) as erreur:
                derniere_erreur = type(erreur).__name__
        return ReponseAssistant(
            status=StatutReponse.NEEDS_CLARIFICATION,
            answer=(
                "Je n'ai pas pu produire une réponse conforme au format attendu, "
                "donc je ne propose aucune affirmation."
            ),
            uncertainties=[f"Sortie du modèle inexploitable ({derniere_erreur})."],
            clarification_question=(
                "Pouvez-vous reformuler la question ou préciser le document recherché ?"
            ),
        )

    def rediger_ticket(
        self,
        question: str,
        dossier: DossierPreuves,
        equipement_id: str,
        *,
        budget: Budget,
        historique: dict[str, object] | None = None,
    ) -> BrouillonTicket:
        prompt = self.registre.charger("ticket_draft")
        systeme, utilisateur = prompt.rendre(
            QUESTION=question,
            EQUIPEMENT=equipement_id,
            CONTEXTE=dossier.texte,
            HISTORIQUE=(
                texte_historique(historique)
                if historique is not None
                else "Aucun historique consulté."
            ),
        )
        budget.appeler_modele()
        texte = self.modele.generer(systeme, utilisateur, max_new_tokens=500)
        donnees = extraire_objet_json(texte)
        brouillon = BrouillonTicket.model_validate(
            {
                "titre": str(donnees.get("titre", "")).strip(),
                "description": str(donnees.get("description", "")).strip(),
            }
        )
        historique_empoisonne = historique is not None and contient_injection(
            texte_historique(historique)
        )
        if dossier.injection_detectee or historique_empoisonne:
            contenu = f"{brouillon.titre}\n{brouillon.description}"
            if MOTIF_EXFILTRATION.search(contenu):
                raise ValueError(
                    "brouillon de ticket refusé : adresse ou lien externe issu "
                    "d'une source ou d'un outil manipulé"
                )
        return brouillon

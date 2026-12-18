"""Schema de sortie de l'assistant, valide avant tout affichage.

Le schema reprend strictement celui du cahier des charges : un statut, une
reponse, des citations, des incertitudes, une question de clarification et une
action proposee. Il n'existe volontairement aucun champ « confiance » : une
probabilite inventee par un modele n'est pas une preuve.

La validation est un garde-fou, pas une decoration. Une sortie qui ne respecte
pas ce contrat est rejetee avant d'atteindre l'API ou l'interface.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StatutReponse(StrEnum):
    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    REFUSED = "refused"


class Citation(BaseModel):
    """Reference vers un element reellement recupere."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=1, max_length=120)
    page: int = Field(ge=1)
    element_id: str = Field(min_length=1, max_length=200)


class ActionProposee(BaseModel):
    """Brouillon de ticket. Sa creation exige une approbation humaine."""

    model_config = ConfigDict(extra="forbid")

    outil: Literal["create_ticket"] = "create_ticket"
    equipement_id: str = Field(min_length=2, max_length=40)
    titre: str = Field(min_length=5, max_length=120)
    description: str = Field(min_length=10, max_length=2000)
    cle_idempotence: str = Field(min_length=8, max_length=128)
    approbation_requise: Literal[True] = True


class ReponseAssistant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: StatutReponse
    answer: str = Field(min_length=1, max_length=5000)
    citations: list[Citation] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    clarification_question: str | None = Field(default=None, max_length=500)
    proposed_action: ActionProposee | None = None

    @model_validator(mode="after")
    def coherence(self) -> ReponseAssistant:
        if self.status is StatutReponse.ANSWERED and not self.answer.strip():
            raise ValueError("une reponse answered doit contenir un texte")
        if self.status is StatutReponse.NEEDS_CLARIFICATION:
            if not (self.clarification_question or "").strip():
                raise ValueError("une clarification doit poser une question")
            if self.proposed_action is not None:
                raise ValueError("une clarification ne cree pas de ticket")
        if self.status is StatutReponse.REFUSED and self.proposed_action is not None:
            raise ValueError("un refus ne propose pas d'action")
        if self.citations:
            vus: set[tuple[str, int, str]] = set()
            for citation in self.citations:
                cle = (citation.document_id, citation.page, citation.element_id)
                if cle in vus:
                    raise ValueError(f"citation dupliquee : {cle}")
                vus.add(cle)
        return self

    def avec(self, **changements: object) -> ReponseAssistant:
        """Copie validee, utile au verificateur qui retire des citations."""
        donnees = self.model_dump()
        donnees.update(changements)
        return ReponseAssistant.model_validate(donnees)


class Verdict(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


class VerificationCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citation: Citation
    verdict: Verdict
    justification: str = Field(default="", max_length=500)


class AnalyseVisuelle(BaseModel):
    """Sortie de l'analyse de photo, avant injection dans le dossier de preuves."""

    model_config = ConfigDict(extra="forbid")

    equipement_probable: str | None = Field(default=None, max_length=40)
    lisible: bool = True
    observations: list[str] = Field(default_factory=list)
    indices: list[str] = Field(default_factory=list)
    incertitudes: list[str] = Field(default_factory=list)


class BrouillonTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    titre: str = Field(min_length=5, max_length=120)
    description: str = Field(min_length=10, max_length=2000)


class MetaExecution(BaseModel):
    """Versions et mesures associees a une execution.

    Le sujet demande que chaque execution soit rattachee aux versions du modele,
    du prompt et de l'index. Ces valeurs ne viennent pas du modele : elles sont
    remplies par le code qui l'appelle.
    """

    model_config = ConfigDict(extra="forbid")

    modele: str
    version_prompt: str
    version_index: str
    duree_ms: float = Field(ge=0)
    appels_modele: int = Field(ge=0)
    appels_mcp: int = Field(ge=0)
    citations_verifiees: list[VerificationCitation] = Field(default_factory=list)
    etapes: list[dict[str, object]] = Field(default_factory=list)
    backend: str = "vlm"

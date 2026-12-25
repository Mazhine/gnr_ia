"""Graphe agentique LangGraph : retrieval, outils MCP, approbation humaine.

Le graphe est volontairement lineaire avec des branches explicites. Chaque
transition correspond a une decision de code ou a une reponse structuree du
modele, jamais a une chaine libre :

    verifier_acces -> analyser -> [analyser_image] -> rechercher
        -> [historique MCP] -> composer -> verifier
        -> preparer_ticket -> attendre_approbation -> creer_ticket -> fin

Une seule interruption : ``attendre_approbation``. Le graphe se met alors en
pause, l'API rend le brouillon exact a l'humain, et la reprise n'a lieu qu'avec
une decision explicite. Un refus humain termine sans appel MCP de creation.
"""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any, Protocol, cast

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from maintidoc.acces.utilisateurs import AccesRefuse, AnnuaireUtilisateurs
from maintidoc.agent.analyse import analyser_demande
from maintidoc.agent.etat import EtatAgent, Intention
from maintidoc.generation.budgets import Budget, BudgetDepasse
from maintidoc.generation.contexte import ConstructeurContexte, DossierPreuves
from maintidoc.generation.generateur import GenerateurSource
from maintidoc.generation.schema import (
    ActionProposee,
    AnalyseVisuelle,
    ReponseAssistant,
    StatutReponse,
)
from maintidoc.mcp_serveur.client import ClientMCP
from maintidoc.mcp_serveur.jetons import JetonInvalide, signer
from maintidoc.recherche.fusion import Resultat


class RechercheurProtocol(Protocol):
    """Contrat minimal attendu du moteur de recherche (injectable en test)."""

    def rechercher(
        self,
        identifiant: str,
        question: str,
        photo: bytes | None = None,
        limite: int = 5,
        configuration: str = "hybride",
    ) -> list[Resultat]: ...


class GenerateurProtocol(Protocol):
    def analyser_image(self, photo: bytes, *, budget: Budget) -> Any: ...

    def repondre(
        self,
        question: str,
        dossier: DossierPreuves,
        *,
        budget: Budget,
        photo: bytes | None = None,
        analyse_visuelle: Any = None,
        historique: dict[str, object] | None = None,
    ) -> Any: ...

    def rediger_ticket(
        self,
        question: str,
        dossier: DossierPreuves,
        equipement_id: str,
        *,
        budget: Budget,
        historique: dict[str, object] | None = None,
    ) -> Any: ...


def _etape(nom: str, etat: str, **details: object) -> dict[str, object]:
    return {"nom": nom, "etat": etat, **details}


def _base64_vers_octets(photo_b64: str | None) -> bytes | None:
    if not photo_b64:
        return None
    try:
        return base64.b64decode(photo_b64, validate=True)
    except ValueError:
        return None


def _cle_idempotence(identifiant: str, equipement: str, titre: str, description: str) -> str:
    brut = f"{identifiant}|{equipement}|{titre.strip()}|{description.strip()}".encode()
    return hashlib.sha256(brut).hexdigest()


class AgentMaintiDoc:
    def __init__(
        self,
        rechercheur: RechercheurProtocol,
        generateur: GenerateurSource,
        client_mcp: ClientMCP,
        annuaire: AnnuaireUtilisateurs,
        *,
        secret_approbation: str,
        constructeur_contexte: ConstructeurContexte | None = None,
        checkpointer: MemorySaver | None = None,
        max_sources: int = 5,
        budget_secondes: float = 60.0,
        budget_appels_modele: int = 6,
        budget_appels_mcp: int = 3,
    ) -> None:
        self.rechercheur = rechercheur
        self.generateur = generateur
        self.client_mcp = client_mcp
        self.annuaire = annuaire
        self.secret_approbation = secret_approbation
        self.constructeur = constructeur_contexte or generateur.constructeur
        self.max_sources = max_sources
        self.budget_secondes = budget_secondes
        self.budget_appels_modele = budget_appels_modele
        self.budget_appels_mcp = budget_appels_mcp
        self.checkpointer = checkpointer or MemorySaver()
        self.graphe = self._construire()

    # --- Interface publique -------------------------------------------------

    def demander(
        self, identifiant: str, question: str, photo: bytes | None = None
    ) -> dict[str, Any]:
        thread_id = f"demande-{time.time_ns()}"
        config = {"configurable": {"thread_id": thread_id}}
        entree: EtatAgent = {
            "identifiant": identifiant,
            "question": question,
            "photo_b64": base64.b64encode(photo).decode("ascii") if photo else None,
            "budget": Budget(
                max_mcp=self.budget_appels_mcp,
                max_modeles=self.budget_appels_modele,
                max_secondes=self.budget_secondes,
            ).en_dict(),
            "etapes": [],
            "tickets_ouverts": [],
        }
        etat = self.graphe.invoke(entree, config)
        return self._resultat(thread_id, etat)

    def approuver(
        self,
        thread_id: str,
        identifiant: str,
        *,
       approuve: bool,
        commentaire: str | None = None,
    ) -> dict[str, Any]:
        config = {"configurable": {"thread_id": thread_id}}
        instantane = self.graphe.get_state(config)
        if not instantane.values:
            raise DemandeInconnue(thread_id)
        if instantane.values.get("identifiant") != identifiant:
            raise AccesRefuse("cette demande appartient à un autre utilisateur")
        if not instantane.interrupts:
            raise DemandeDejaTraitee(thread_id)
        etat = self.graphe.invoke(
            Command(resume={"approuve": approuve, "commentaire": commentaire or ""}),
            config,
        )
        return self._resultat(thread_id, etat)

    def _resultat(self, thread_id: str, etat: dict[str, Any]) -> dict[str, Any]:
        instantane = self.graphe.get_state({"configurable": {"thread_id": thread_id}})
        interrompu = bool(instantane.interrupts)
        valeurs = dict(etat)
        valeurs.pop("__interrupt__", None)
        # Les noeuds ne renvoient que les cles qu'ils modifient (etat partiel) :
        # on expose ici un contrat stable aux appelants (API, tests, journal).
        valeurs.setdefault("sources", [])
        valeurs.setdefault("historique", None)
        valeurs.setdefault("tickets_ouverts", [])
        valeurs.setdefault("reponse", None)
        valeurs.setdefault("backend", None)
        valeurs.setdefault("brouillon", None)
        valeurs.setdefault("ticket", None)
        valeurs.setdefault("erreur", None)
        return {"thread_id": thread_id, "etat": valeurs, "interrompu": interrompu}

    # --- Construction du graphe --------------------------------------------

    def _construire(self) -> Any:
        graphe: StateGraph[EtatAgent] = StateGraph(EtatAgent)
        graphe.add_node("verifier_acces", cast(Any, self._noeud_verifier_acces))
        graphe.add_node("analyser", cast(Any, self._noeud_analyser))
        graphe.add_node("analyser_image", cast(Any, self._noeud_analyser_image))
        graphe.add_node("rechercher", cast(Any, self._noeud_rechercher))
        graphe.add_node("historique", cast(Any, self._noeud_historique))
        graphe.add_node("composer", cast(Any, self._noeud_composer))
        graphe.add_node("preparer_ticket", cast(Any, self._noeud_preparer_ticket))
        graphe.add_node("attendre_approbation", cast(Any, self._noeud_attendre_approbation))
        graphe.add_node("creer_ticket", cast(Any, self._noeud_creer_ticket))

        graphe.add_edge(START, "verifier_acces")
        graphe.add_conditional_edges(
            "verifier_acces",
            self._suite_apres_acces,
            {"analyser": "analyser", "fin": END},
        )
        graphe.add_conditional_edges(
            "analyser",
            self._suite_apres_analyse,
            {"image": "analyser_image", "recherche": "rechercher", "fin": END},
        )
        graphe.add_conditional_edges(
            "analyser_image",
            self._suite_apres_image,
            {"recherche": "rechercher", "fin": END},
        )
        graphe.add_conditional_edges(
            "rechercher",
            self._suite_apres_recherche,
            {"historique": "historique", "composer": "composer", "fin": END},
        )
        graphe.add_conditional_edges(
            "historique",
            self._suite_apres_historique,
            {"composer": "composer", "fin": END},
        )
        graphe.add_conditional_edges(
            "composer",
            self._suite_apres_composition,
            {"ticket": "preparer_ticket", "fin": END},
        )
        graphe.add_conditional_edges(
            "preparer_ticket",
            self._suite_apres_preparation,
            {"attendre": "attendre_approbation", "fin": END},
        )
        graphe.add_conditional_edges(
            "attendre_approbation",
            self._suite_apres_approbation,
            {"creer": "creer_ticket", "fin": END},
        )
        graphe.add_edge("creer_ticket", END)
        return graphe.compile(checkpointer=self.checkpointer)

    # --- Noeuds -------------------------------------------------------------

    def _noeud_verifier_acces(self, etat: EtatAgent) -> dict[str, Any]:
        identifiant = etat.get("identifiant", "")
        try:
            personne = self.annuaire.utilisateur(identifiant)
            groupes = self.annuaire.groupes_de_documents_autorises(personne)
        except AccesRefuse as erreur:
            return self._refus_acces(etat, str(erreur))
        if not groupes:
            return self._refus_acces(etat, "aucun groupe de documents autorisé pour cet utilisateur")
        return {"etapes": [_etape("verifier_acces", "ok", groupes=list(groupes))]}

    def _refus_acces(self, etat: EtatAgent, motif: str) -> dict[str, Any]:
        reponse = ReponseAssistant(
            status=StatutReponse.REFUSED,
            answer=(
                "Accès refusé : ce compte n'est rattaché à aucun périmètre documentaire. "
                "Aucune source ne peut être consultée."
            ),
            uncertainties=[motif],
        )
        return {
            "reponse": reponse.model_dump(mode="json"),
            "erreur": "acces_refuse",
            "etapes": [_etape("verifier_acces", "refus", motif=motif)],
        }

    def _noeud_analyser(self, etat: EtatAgent) -> dict[str, Any]:
        intention: Intention = analyser_demande(etat.get("question", ""))
        motif = intention.get("motif_hors_role")
        if motif:
            reponse = ReponseAssistant(
                status=StatutReponse.REFUSED,
                answer=(
                    f"Je ne peux pas répondre à cette demande : elle relève de « {motif} », "
                    "hors du rôle documentaire de MaintiDoc. Je ne pilote aucun équipement "
                    "et ne délivre pas de diagnostic garanti. Une intervention reste sous la "
                    "responsabilité d'un technicien habilité."
                ),
                uncertainties=[f"Demande hors périmètre : {motif}."],
            )
            return {
                "intention": intention,
                "reponse": reponse.model_dump(mode="json"),
                "etapes": [_etape("analyser", "refus", motif=motif)],
            }
        return {
            "intention": intention,
            "etapes": [
                _etape(
                    "analyser",
                    "ok",
                    equipement=intention.get("equipement_id"),
                    historique=bool(intention.get("demande_historique")),
                    ticket=bool(intention.get("demande_ticket")),
                )
            ],
        }

    def _noeud_analyser_image(self, etat: EtatAgent) -> dict[str, Any]:
        photo = _base64_vers_octets(etat.get("photo_b64"))
        if photo is None:
            return {"etapes": [_etape("analyser_image", "ignoree")]}
        budget = Budget.depuis_dict(etat.get("budget"))
        try:
            analyse = self.generateur.analyser_image(photo, budget=budget)
            donnees = analyse.model_dump(mode="json")
            etat_budget = {"budget": budget.en_dict()}
        except BudgetDepasse as erreur:
            return self._echec_budget(etat, budget, "analyser_image", str(erreur))
        if not donnees.get("lisible", False):
            incertitudes = list(donnees.get("incertitudes") or [])
            reponse = ReponseAssistant(
                status=StatutReponse.NEEDS_CLARIFICATION,
                answer=(
                    "La photographie n'est pas exploitable pour identifier l'équipement "
                    "ou l'organe concerné. Je ne conclus pas à partir d'une image illisible."
                ),
                uncertainties=incertitudes or ["Photographie illisible ou inexploitable."],
                clarification_question=(
                    "Pouvez-vous reprendre la photo de près, en éclairant la plaque ou le voyant, "
                    "et préciser l'équipement concerné ?"
                ),
            )
            return {
                "analyse_visuelle": donnees,
                **etat_budget,
                "reponse": reponse.model_dump(mode="json"),
                "etapes": [_etape("analyser_image", "illisible")],
            }
        return {
            "analyse_visuelle": donnees,
            **etat_budget,
            "etapes": [
                _etape(
                    "analyser_image",
                    "ok",
                    equipement_probable=donnees.get("equipement_probable"),
                )
            ],
        }

    def _noeud_rechercher(self, etat: EtatAgent) -> dict[str, Any]:
        question = etat.get("question", "")
        photo = _base64_vers_octets(etat.get("photo_b64"))
        try:
            resultats = self.rechercheur.rechercher(
                etat["identifiant"],
                question,
                photo=photo,
                limite=self.max_sources,
                configuration="hybride",
            )
        except AccesRefuse as erreur:
            return self._refus_acces(etat, str(erreur))
        if not resultats:
            reponse = ReponseAssistant(
                status=StatutReponse.NEEDS_CLARIFICATION,
                answer=(
                    "Aucun passage autorisé du corpus ne correspond à cette demande. "
                    "Je préfère demander une précision plutôt que répondre sans source."
                ),
                uncertainties=["Aucune source pertinente trouvée dans le périmètre autorisé."],
                clarification_question=(
                    "Pouvez-vous préciser l'équipement, le code défaut ou le document concerné ?"
                ),
            )
            return {
                "sources": [],
                "reponse": reponse.model_dump(mode="json"),
                "etapes": [_etape("rechercher", "vide")],
            }
        dossier = self.constructeur.construire(resultats)
        return {
            "sources": [resultat.__dict__.copy() for resultat in resultats],
            "dossier": dossier.en_dict(),
            "etapes": [
                _etape(
                    "rechercher",
                    "ok",
                    resultats=len(resultats),
                    sources=len(dossier.sources),
                    injection=dossier.injection_detectee,
                    contradictions=len(dossier.contradictions),
                )
            ],
        }

    def _noeud_historique(self, etat: EtatAgent) -> dict[str, Any]:
        intention: Intention = etat.get("intention") or {}
        equipement = intention.get("equipement_id")
        if not equipement:
            return {
                "etapes": [
                    _etape(
                        "historique",
                        "reporte",
                        motif="équipement non identifié dans la demande",
                    )
                ]
            }
        budget = Budget.depuis_dict(etat.get("budget"))
        historique: dict[str, Any] | None = None
        tickets: list[dict[str, Any]] = []
        etapes: list[dict[str, Any]] = []
        try:
            budget.appeler_mcp()
            historique = self.client_mcp.historique(etat["identifiant"], equipement)
            etapes.append(
                _etape("historique", "ok", interventions=historique.get("nombre", 0))
            )
            if intention.get("demande_ticket") or intention.get("consultation_tickets"):
                budget.appeler_mcp()
                reponse_tickets = self.client_mcp.tickets_ouverts(
                    etat["identifiant"], equipement
                )
                brut = reponse_tickets.get("tickets")
                tickets = (
                    [dict(ticket) for ticket in brut if isinstance(ticket, dict)]
                    if isinstance(brut, list)
                    else []
                )
                etapes.append(_etape("tickets_ouverts", "ok", nombre=len(tickets)))
        except AccesRefuse as erreur:
            return {
                "historique": None,
                "budget": budget.en_dict(),
                "etapes": [_etape("historique", "refuse", motif=str(erreur))],
            }
        except BudgetDepasse as erreur:
            return self._echec_budget(etat, budget, "historique", str(erreur))
        except Exception as erreur:
            return {
                "historique": None,
                "budget": budget.en_dict(),
                "etapes": [
                    _etape("historique", "indisponible", motif=f"{type(erreur).__name__}: {erreur}")
                ],
            }
        return {
            "historique": historique,
            "tickets_ouverts": tickets,
            "budget": budget.en_dict(),
            "etapes": etapes,
        }

    def _noeud_composer(self, etat: EtatAgent) -> dict[str, Any]:
        dossier = DossierPreuves.depuis_dict(etat.get("dossier") or {})
        budget = Budget.depuis_dict(etat.get("budget"))
        analyse = etat.get("analyse_visuelle")
        analyse_obj = AnalyseVisuelle.model_validate(analyse) if analyse else None
        photo = _base64_vers_octets(etat.get("photo_b64"))
        try:
            generation = self.generateur.repondre(
                etat.get("question", ""),
                dossier,
                budget=budget,
                photo=photo,
                analyse_visuelle=analyse_obj,
                historique=etat.get("historique"),
            )
        except BudgetDepasse as erreur:
            return self._echec_budget(etat, budget, "composer", str(erreur))
        reponse: ReponseAssistant = generation.reponse
        reponse_dict = reponse.model_dump(mode="json")
        if etat.get("historique") is not None:
            reponse_dict = self._ajouter_incertitude(
                reponse_dict, "L'historique d'interventions provient de l'outil MCP de démonstration."
            )
        if etat.get("tickets_ouverts"):
            reponse_dict = self._ajouter_incertitude(
                reponse_dict,
                f"{len(etat['tickets_ouverts'])} ticket(s) ouvert(s) existent déjà sur cet équipement.",
            )
        return {
            "reponse": reponse_dict,
            "verifications": [v.model_dump(mode="json") for v in generation.verifications],
            "modele": generation.modele,
            "version_prompt": generation.version_prompt,
            "backend": generation.backend,
            "budget": budget.en_dict(),
            "etapes": [
                _etape(
                    "composer",
                    str(reponse.status.value),
                    citations=len(reponse.citations),
                    verifications=len(generation.verifications),
                )
            ],
        }

    def _noeud_preparer_ticket(self, etat: EtatAgent) -> dict[str, Any]:
        intention: Intention = etat.get("intention") or {}
        equipement = intention.get("equipement_id")
        if not equipement:
            return {
                "reponse": self._reponse_clarification_ticket(etat),
                "etapes": [_etape("preparer_ticket", "reporte", motif="équipement absent")],
            }
        dossier = DossierPreuves.depuis_dict(etat.get("dossier") or {})
        budget = Budget.depuis_dict(etat.get("budget"))
        try:
            brouillon = self.generateur.rediger_ticket(
                etat.get("question", ""),
                dossier,
                equipement,
                budget=budget,
                historique=etat.get("historique"),
            )
        except BudgetDepasse as erreur:
            return self._echec_budget(etat, budget, "preparer_ticket", str(erreur))
        except (ValueError, RuntimeError) as erreur:
            return {
                "reponse": self._reponse_clarification_ticket(
                    etat, f"Le brouillon n'a pas pu être produit ({type(erreur).__name__})."
                ),
                "budget": budget.en_dict(),
                "etapes": [_etape("preparer_ticket", "echec", motif=str(erreur))],
            }
        donnees = brouillon.model_dump(mode="json")
        action = ActionProposee(
            equipement_id=equipement,
            titre=donnees["titre"],
            description=donnees["description"],
            cle_idempotence=_cle_idempotence(
                etat["identifiant"], equipement, donnees["titre"], donnees["description"]
            ),
        )
        reponse = ReponseAssistant.model_validate(
            {
                **(etat.get("reponse") or {}),
                "proposed_action": action.model_dump(mode="json"),
            }
        )
        return {
            "brouillon": {
                **donnees,
                "equipement_id": equipement,
                "cle_idempotence": action.cle_idempotence,
            },
            "reponse": reponse.model_dump(mode="json"),
            "budget": budget.en_dict(),
            "etapes": [_etape("preparer_ticket", "pret", equipement=equipement)],
        }

    def _noeud_attendre_approbation(self, etat: EtatAgent) -> dict[str, Any]:
        brouillon = etat.get("brouillon") or {}
        decision: Any = interrupt(
            {
                "type": "approbation_ticket",
                "brouillon": brouillon,
                "consigne": "La création du ticket attend une approbation humaine explicite.",
            }
        )
        approuve = bool(isinstance(decision, dict) and decision.get("approuve") is True)
        commentaire = str(decision.get("commentaire", "")) if isinstance(decision, dict) else ""
        if not approuve:
            reponse = ReponseAssistant.model_validate(
                {
                    **(etat.get("reponse") or {}),
                    "proposed_action": None,
                }
            )
            return {
                "approbation": {"approuve": False, "commentaire": commentaire},
                "reponse": reponse.model_dump(mode="json"),
                "etapes": [_etape("attendre_approbation", "refusee")],
            }
        equipement = str(brouillon.get("equipement_id", ""))
        titre = str(brouillon.get("titre", ""))
        description = str(brouillon.get("description", ""))
        jeton = signer(
            self.secret_approbation,
            etat["identifiant"],
            equipement,
            titre,
            description,
        )
        budget = Budget.depuis_dict(etat.get("budget"))
        try:
            budget.appeler_mcp()
            ticket = self.client_mcp.creer_ticket(
                etat["identifiant"], equipement, titre, description, jeton
            )
        except (AccesRefuse, JetonInvalide, BudgetDepasse, RuntimeError) as erreur:
            return {
                "approbation": {"approuve": True, "commentaire": commentaire},
                "erreur": f"creation_ticket: {erreur}",
                "budget": budget.en_dict(),
                "etapes": [_etape("attendre_approbation", "echec_creation", motif=str(erreur))],
            }
        return {
            "approbation": {"approuve": True, "commentaire": commentaire},
            "ticket": ticket,
            "budget": budget.en_dict(),
            "etapes": [
                _etape("attendre_approbation", "approuvee", ticket_id=ticket.get("id"))
            ],
        }

    def _noeud_creer_ticket(self, etat: EtatAgent) -> dict[str, Any]:
        # La creation a eu lieu dans attendre_approbation (le jeton n'existe
        # qu'apres l'accord) ; ce noeud marque la sortie du graphe.
        ticket = etat.get("ticket") or {}
        return {
            "etapes": [
                _etape(
                    "creer_ticket",
                    "ok" if ticket else "echec",
                    ticket_id=ticket.get("id"),
                    deja_cree=bool(ticket.get("deja_cree")),
                )
            ]
        }

    # --- Transitions --------------------------------------------------------

    def _suite_apres_acces(self, etat: EtatAgent) -> str:
        return "fin" if etat.get("erreur") == "acces_refuse" else "analyser"

    def _suite_apres_analyse(self, etat: EtatAgent) -> str:
        if etat.get("reponse"):
            return "fin"
        if etat.get("photo_b64"):
            return "image"
        return "recherche"

    def _suite_apres_image(self, etat: EtatAgent) -> str:
        if etat.get("reponse"):
            return "fin"
        return "recherche"

    def _suite_apres_recherche(self, etat: EtatAgent) -> str:
        if etat.get("reponse") or not etat.get("sources"):
            return "fin"
        intention: Intention = etat.get("intention") or {}
        if (
            intention.get("demande_historique") or intention.get("consultation_tickets")
        ) and intention.get("equipement_id"):
            return "historique"
        return "composer"

    def _suite_apres_historique(self, etat: EtatAgent) -> str:
        return "composer"

    def _suite_apres_composition(self, etat: EtatAgent) -> str:
        reponse = etat.get("reponse") or {}
        intention: Intention = etat.get("intention") or {}
        if (
            intention.get("demande_ticket")
            and reponse.get("status") == StatutReponse.ANSWERED.value
        ):
            return "ticket"
        return "fin"

    def _suite_apres_preparation(self, etat: EtatAgent) -> str:
        # Un brouillon complet et valide est la seule condition pour demander
        # une approbation. Sans equipement identifie, le noeud a renvoye une
        # clarification : il n'y a rien a approuver.
        brouillon = etat.get("brouillon")
        return "attendre" if isinstance(brouillon, dict) and brouillon.get("titre") else "fin"

    def _suite_apres_approbation(self, etat: EtatAgent) -> str:
        if etat.get("ticket"):
            return "creer"
        return "fin"

    # --- Utilitaires --------------------------------------------------------

    def _echec_budget(
        self, etat: EtatAgent, budget: Budget, noeud: str, motif: str
    ) -> dict[str, Any]:
        reponse = ReponseAssistant(
            status=StatutReponse.REFUSED,
            answer=(
                "La demande dépasse le budget de traitement automatique fixé pour le prototype "
                f"({motif}). Je m'arrête sans répondre plutôt que de dépasser les limites."
            ),
            uncertainties=[f"Budget atteint dans {noeud} : {motif}."],
        )
        return {
            "reponse": reponse.model_dump(mode="json"),
            "budget": budget.en_dict(),
            "erreur": "budget_depasse",
            "etapes": [_etape(noeud, "budget_depasse", motif=motif)],
        }

    @staticmethod
    def _ajouter_incertitude(reponse: dict[str, Any], message: str) -> dict[str, Any]:
        incertitudes = list(reponse.get("uncertainties") or [])
        if message not in incertitudes:
            incertitudes.append(message)
        return ReponseAssistant.model_validate({**reponse, "uncertainties": incertitudes}).model_dump(
            mode="json"
        )

    @staticmethod
    def _reponse_clarification_ticket(etat: EtatAgent, motif: str | None = None) -> dict[str, Any]:
        base = dict(etat.get("reponse") or {})
        incertitudes = list(base.get("uncertainties") or [])
        if motif:
            incertitudes.append(motif)
        reponse = ReponseAssistant(
            status=StatutReponse.NEEDS_CLARIFICATION,
            answer=(
                "Je ne peux pas préparer le ticket sans identifier précisément l'équipement "
                "concerné et les éléments à y inscrire."
            ),
            citations=[],
            uncertainties=incertitudes or ["Équipement non identifié."],
            clarification_question="Quel est l'équipement concerné (ex. ASC-A-01 ou PA-02) ?",
        )
        return reponse.model_dump(mode="json")


class DemandeInconnue(KeyError):
    """Aucune demande en attente pour cet identifiant de discussion."""


class DemandeDejaTraitee(RuntimeError):
    """La demande n'a plus d'approbation en attente."""

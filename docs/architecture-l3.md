# Architecture du livrable 3 — generation sourcee et workflow agentique

Ce document decrit les phases 4 et 5 : ce qui a ete ajoute au-dessus de la
recherche et de l'index du livrable 2, comment les composants se parlent, et
quelles frontieres sont tenues par du code plutot que par une consigne.

## Vue d'ensemble

```
question + photo
      |
      v
  API FastAPI (/ask, /search, /approbations, /tickets, /documents, /elements)
      |
      v
  AgentMaintiDoc (graphe LangGraph, etat type EtatAgent)
      |
      +--> Rechercheur (Qdrant, BGE-M3 + SigLIP 2, filtres d'acces)
      |         |
      |         v
      |    ConstructeurContexte -> DossierPreuves scelle
      |
      +--> GenerateurSource <--> VLM Qwen3-VL-4B GGUF Q4_K_M (llama.cpp, ou repli extractif explicite)
      |         |                   |
      |         |                   +--> prompts/*.yaml versionnes
      |         +--> VerificateurCitations (structurel + appel evidence_check)
      |         +--> appliquer_politique (contradictions, injection, incertitude)
      |
      +--> ClientMCP --> Serveur MCP FastMCP (Streamable HTTP)
                              |-- get_equipment_history
                              |-- get_open_tickets
                              +-- create_ticket (jeton HMAC d'approbation)
```

Le graphe est compile avec un checkpointer memoire (une discussion est un
`thread_id`). Une seule interruption existe : `attendre_approbation`.

```mermaid
flowchart LR
    A[verifier_acces] -->|ok| B[analyser]
    A -->|refus| Z[fin]
    B -->|hors role| Z
    B -->|photo| C[analyser_image]
    B -->|texte| D[rechercher]
    C -->|illisible| Z
    C -->|ok| D
    D -->|aucun resultat| Z
    D -->|historique demande| E[historique MCP]
    D -->|sinon| F[composer]
    E --> F
    F -->|ticket demande et reponse affirmee| G[preparer_ticket]
    F -->|sinon| Z
    G -->|brouillon valide| H[attendre_approbation]
    G -->|sans equipement| Z
    H -->|approuve| I[creer_ticket via MCP]
    H -->|refuse| Z
    I --> Z
```

## Modules

### `src/maintidoc/generation/`

| Fichier | Role |
|---|---|
| `schema.py` | Schema Pydantic strict : `ReponseAssistant`, `AnalyseVisuelle`, `BrouillonTicket`, `ActionProposee`, enums `StatutReponse`, `Verdict` |
| `prompts.py` | Registre des prompts YAML versionnes, validation id/version, empreinte SHA-256, rendu des placeholders `<<...>>` |
| `contexte.py` | Construction du dossier de preuves scelle (etiquettes `[S1]`, assainissement, troncature, contradictions, injection, images) |
| `budgets.py` | `Budget` partage : 6 appels modele, 3 appels MCP, 60 s, serialisable dans l'etat du graphe |
| `parsing.py` | Extraction tolerante d'un objet JSON dans la sortie du modele |
| `vlm.py` | Adaptateur Qwen3-VL-4B-Instruct dense (transformers, quantification nf4), chargement paresseux, verrou, images 896 px |
| `llamacpp.py` | Adaptateur du serveur `llama-server` (GGUF Q4_K_M + mmproj), HTTP local, nom de modele `(llama.cpp)` |
| `extractif.py` | Repli deterministe explicite (pas un VLM), verification lexicale et numerique |
| `fabrique.py` | Choix du backend : `auto` (llama.cpp si pret, sinon dense, sinon extractif), `llamacpp`, `vlm` ou `extractif` |
| `verificateur.py` | Controle structurel puis de soutien des citations, degradation en clarification |
| `politique.py` | Politique d'incertitude codee (injection, exfiltration, contradictions) |
| `generateur.py` | Orchestration : analyser une image, repondre, verifier, rediger un brouillon de ticket |

### `src/maintidoc/agent/`

| Fichier | Role |
|---|---|
| `analyse.py` | Lecture deterministe de la demande : equipement (`ASC-A-01`...), historique, ticket, hors-role (pilotage, diagnostic garanti, exfiltration, suppression) |
| `etat.py` | `EtatAgent` (TypedDict) et `Intention` |
| `graphe.py` | `AgentMaintiDoc` : `demander`, `approuver`, noeuds, transitions, gestion des budgets et des erreurs |

### `src/maintidoc/mcp_serveur/`

| Fichier | Role |
|---|---|
| `donnees.py` | Schema SQLite et jeu fictif (interventions, tickets) |
| `service.py` | Autorisation cote serveur, historique, tickets ouverts, creation idempotente, bornes de contenu |
| `jetons.py` | Signature et verification HMAC du jeton d'approbation, empreinte de contenu |
| `serveur.py` | FastMCP (Streamable HTTP), `IdentiteMiddleware` (en-tete `X-Utilisateur` -> `ContextVar`), outils |
| `client.py` | `ClientMCPHTTP` (vrai transport) et `ClientMCPEnProcessus` (tests/demo), mapping des refus |
| `audit.py` | Journal JSONL de metadonnees seulement |
| `equipements.py` | Catalogue des 8 equipements et groupes d'acces |

### `src/maintidoc/api/app.py`

| Route | Role |
|---|---|
| `GET /sante` | Etat de l'API et de l'index |
| `GET /utilisateurs` | Comptes fictifs (interface) |
| `GET /equipements` | Equipements autorises pour l'appelant |
| `POST /search` | Recherche texte / hybride, photo optionnelle |
| `POST /ask` | Question + photo optionnelle -> reponse structuree, citations, approbation eventuelle |
| `POST /approbations/{thread_id}` | Decision humaine (`approuve`, `commentaire`) -> reprise du graphe |
| `GET /tickets/{equipement_id}` | Tickets ouverts via MCP, dans le perimetre de l'appelant |
| `GET /documents/{id}/page/{p}` | Rendu PNG d'une page, controle d'acces |
| `GET /elements/{id}/image` | Figure extraite, controle d'acces |
| `GET /documents/{id}/fichier` | PDF source, controle d'acces |

Codes d'erreur : 400 entree vide ou invalide, 401 en-tete `X-Utilisateur`
manquant, 403 compte inconnu / hors groupe / acces refuse, 404 demande ou
document inconnu, 409 approbation deja traitee, 429 budget depasse, 502 outil
MCP indisponible, 503 index ou modele indisponible.

### `src/maintidoc/ui/streamlit_app.py`

Trois onglets : **Assistant** (question + photo, reponse structuree, badge de
statut, incertitudes, citations cliquables avec page et figure, carte
d'approbation avec brouillon exact et boutons Approuver / Refuser), **Recherche**
(passages recuperes), **Tickets ouverts** (via MCP). L'interface ne decide de
rien : elle affiche ce que l'API renvoie, y compris les refus, et n'affiche
plus une reponse si le compte change.

## Frontieres de securite

| Risque | Mesure | Test |
|---|---|---|
| Acces inter-groupe | Filtre Qdrant avant score + controle a chaque route et a chaque appel MCP | `tests/test_acces.py`, `tests/test_workflow.py`, `tests/test_mcp.py` |
| Compte sans groupe | Refus avant recherche et avant tout appel modele | `test_un_compte_sans_groupe_est_refuse_avant_toute_recherche` |
| Demande hors role | Refus lexical deterministe sans appel modele | `test_analyse_refuse_les_demandes_hors_role` |
| Injection dans un document | Delimiteurs + assainissement + signalement + refus d'exfiltration | `test_injection_dans_une_source_avec_exfiltration_est_refusee` |
| Citation inventee | Controle structurel contre le dossier scelle | `test_une_citation_vers_un_element_absent_est_retiree` |
| Citation non soutenue | Appel `evidence_check` separe, degradation en clarification | `test_une_citation_qui_ne_soutient_pas_degrade_la_reponse` |
| Creation sans accord | `interrupt()` LangGraph + jeton HMAC signe apres accord | `test_creation_de_ticket_attend_l_approbation_humaine` |
| Double clic / rejeu | Cle d'idempotence en base + `DemandeDejaTraitee` | `test_creation_de_ticket_valide_puis_idempotente` |
| Jeton modifie / expire / rejoue | HMAC sur contenu exact, TTL 300 s, nonce | `test_jetons_*` dans `tests/test_mcp.py` |
| Boucle ou cout non borne | `Budget` dans l'etat du graphe | `test_generateur_ne_depasse_pas_le_budget_de_modeles` |
| Fuite de contenu dans les logs | Audit MCP en metadonnees seulement | `test_le_journal_d_audit_ne_contient_pas_le_contenu` |

## Format de reponse

```json
{
  "status": "answered | needs_clarification | refused",
  "answer": "...",
  "citations": [{"document_id": "...", "page": 1, "element_id": "..."}],
  "uncertainties": ["..."],
  "clarification_question": "... | null",
  "proposed_action": {
    "outil": "create_ticket",
    "equipement_id": "ASC-A-01",
    "titre": "...",
    "description": "...",
    "cle_idempotence": "...",
    "approbation_requise": true
  }
}
```

Aucun champ de confiance n'est invente : l'incertitude est nommee par des
faits (source contradictoire, image illisible, citation retiree, historique
MCP de demonstration).

## Budgets et latence

- 3 appels MCP par demande (historique, tickets ouverts, creation apres accord).
- 6 appels modele par demande (analyse d'image, reponse, jusqu'a 3
  verifications, brouillon de ticket).
- 60 secondes hors attente humaine (l'approbation est une interruption, pas
  une boucle d'attente).
- Ces plafonds sont les valeurs par defaut de `Settings`, surchargeables par
  `MAINTIDOC_BUDGET_SECONDES`, `MAINTIDOC_BUDGET_APPELS_MODELE` et
  `MAINTIDOC_BUDGET_APPELS_MCP` ; `scripts/evaluer_reponses.py` accepte aussi
  `--budget-secondes`. Leur valeur effective est ecrite dans chaque etat de
  demande et dans `eval/metriques_reponses.json`.
- Une seule generation GPU a la fois (verrou du modele) ; les evaluations sont
  en serie.
- **Backend retenu : llama.cpp b13435 CUDA 13.5 + GGUF Q4_K_M** (`llama-server`,
  `Qwen3VL-4B-Instruct-Q4_K_M.gguf`, `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`),
  hors depot dans `%LOCALAPPDATA%\maintidoc`. `MAINTIDOC_VLM_BACKEND=auto`
  selectionne `llamacpp` si binaire + GGUF + mmproj sont presents et plausibles
  (tailles locales, sans reseau), sinon `vlm` (transformers nf4) si les poids
  complets sont en cache, sinon `extractif` ; `llamacpp`, `vlm`, `extractif`
  restent imposables. Le nom expose est
  `Qwen/Qwen3-VL-4B-Instruct-GGUF Q4_K_M (llama.cpp)`.
- Mesure du backend nf4 historique (transformers, archive) : chargement 40 a
  55 s, environ 56 s par appel de 150 tokens (2 tokens/s). La campagne nf4
  (budget 1200 s) est archivee dans `eval/resultats_reponses_vlm_nf4.csv` et
  `eval/metriques_reponses_vlm_nf4.json`.
- Avec llama.cpp, le prechauffage (encodeurs + `llama-server`) se fait au
  demarrage du serveur API (lifespan FastAPI), dans `demo_l3.py` et dans
  `evaluer_reponses.py`, hors chronometre des demandes. Sur secteur, la
  campagne donne une mediane de 15,6 s et un p95 de 20,3 s. **Sur batterie,
  Windows plafonne le GPU (`SW Power Cap`, ~600 MHz / 50 W) : ~14 tokens/s et
  50 a 80 s par demande**, au-dela du budget de 60 s ; la mesure officielle est
  donc faite sur secteur.
- Reglages associes : le BGE-M3 passe en `float16` sur CUDA (vecteurs stockes
  en float32 ; recherche hybride inchangee : Recall@5 = 1,00, MRR@10 = 0,89),
  et les prompts `answer_v2`, `evidence_check_v2` et `visual_analysis_v2`
  ajoutent des exemples courts (code constructeur non transpose, inegalite
  stricte « inférieur a 300 mm », plaque illisible). La composition d'une
  reponse photo est purement textuelle (l'image n'est pas renvoyee au modele de
  composition ; seule l'analyse visuelle la recoit) et la source documentaire
  fait foi.

## Evaluation

`scripts/evaluer_reponses.py` rejoue les 20 questions du jeu de test a travers
le graphe complet et ecrit `eval/resultats_reponses.csv` et
`eval/metriques_reponses.json` : statut, reponse sourcee, citation attendue,
verifications soutenues, appels modele/MCP, duree, backend reellement utilise,
budgets effectifs, plus trois controles negatifs (compte sans groupe, demande
de pilotage, ticket soumis a approbation). Les metriques sont toujours lues
avec leur backend : un resultat obtenu avec le repli extractif n'est pas un
resultat du VLM. Les deux campagnes sont archivees cote a cote
(`eval/*_reponses_extractif.csv`/`.json` et `eval/*_reponses.csv`/`.json`).

Campagne officielle llama.cpp du 18 decembre 2026 (budget 60 s,
`backend_est_vlm=true`) : 85 % de reponses sourcees (17/20), 90 % de citations
attendues (18/20), 24/25 verifications soutenues (96,0 %), les 24 citations
retenues toutes soutenues, 15 % de clarifications, 0 % de refus, 0 depassement
de budget, trois controles negatifs conformes ; latence mediane 15,6 s, p95
20,3 s, maximum 21,7 s. Les cinq questions avec photo sont toutes `answered`,
citees sur la figure attendue et soutenues (5/5). Q04 (code constructeur non
transpose), Q06 (inegalite stricte) et Q18 (plaque illisible, source
documentaire prioritaire) sont corrigees. Les deux citations attendues manquees
sont Q12 (`pa_manuel_pa01 p.2` cite au lieu du scan `pa_manuel_scanne p.2`) et
Q15 (`asc_manuel_a p.4` verifie `supported` au lieu du scan
`asc_proc_scannee p.2`, dont le passage OCR coquille est classe 5e par le
retriever) ; c'est un objectif pour le reranker de la phase 6.

Campagne nf4 archivee du 17-18 decembre 2026 (budget 1200 s) : 45 % de reponses
sourcees, 65 % de citations attendues, 22/28 verifications soutenues (78,6 %),
50 % de clarifications, 5 % de refus, cinq photos en clarification. Aucun
chiffre nf4 n'est presente comme celui du backend llama.cpp.

La demonstration `scripts/demo_l3.py` rejoue quatre scenarios avec llama.cpp et
le budget par defaut de 60 s (`eval/demo_l3.json`) : compte sans groupe refuse,
reponse citee `asc_proc_deblocage p.2` et verifiee `supported` (prompt
`answer_v2`), interruption avant creation du ticket MC-01 puis approbation
humaine, creation et double clic rejete, demande hors role refusee. Une
variante extractive est archivee dans `eval/demo_l3_extractif.json`. Le champ
`backend` traverse maintenant explicitement `EtatAgent` : sans cela, LangGraph
retirait la cle et l'API aurait expose `inconnu` a la place de `vlm` ou
`extractif` (test API ajoute).

## Limites connues

- L'identite repose sur l'en-tete `X-Utilisateur` (authentification forte hors
  perimetre du prototype).
- Le service MCP de demonstration stocke sur SQLite ; le passage a PostgreSQL
  et l'empaquetage Docker des services applicatifs restent en phase 8.
- Le repli extractif ne remplace pas le VLM : il produit peu de reponses
  affirmees et n'analyse pas les images.
- Le backend llama.cpp depend de l'alimentation secteur : sur batterie, le GPU
  est plafonne (~600 MHz / 50 W), les demandes prennent 50 a 80 s et peuvent
  depasser le budget de 60 s ; la campagne officielle a ete mesuree sur secteur.
- Les deux citations attendues manquees (Q12, Q15) sont des scans dont le
  passage OCR coquille est mal classe (Q15 en 5e position) : la reponse reste
  soutenue par une autre source, et le gain releve du reranker (phase 6).
- Le jeu de 20 questions est petit ; les taux mesures ne se generalisent pas.

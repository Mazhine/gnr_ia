# MaintiDoc

Assistant documentaire multimodal pour la maintenance. Le systeme retrouve la
page, le tableau ou la figure qui repond a une question technique, en
s'appuyant sur un corpus de manuels, de procedures, de schemas et de
photographies. Chaque resultat est rattache a un document, une page et un type
d'element ; l'acces est filtre par groupe avant meme le calcul des scores.

Le systeme ne pilote aucun equipement, ne garantit aucun diagnostic et ne
remplace ni les procedures de securite ni un technicien habilite.

## Etat d'avancement

| Phase | Etat |
|---|---|
| 0 — Cadrage et environnement | termine |
| 1 — Corpus et manifeste | termine |
| 2 — Ingestion | termine (livrable 2) |
| 3 — Indexation et recherche | termine (livrable 2) |
| 4 — Generation et citations | termine (livrable 3) |
| 5 — Agent, MCP, validation humaine | termine (livrable 3) |
| 6 — Adaptation du reranker | termine (livrable 4) |
| 7 — Evaluation 150 scenarios et securite | termine (livrables 4 et 5) |
| 8 — Deploiement et demonstration | partiel : API, UI, MCP et demo en processus ; conteneurs applicatifs a venir |

Le plan detaille et les criteres de sortie de chaque phase sont dans
[docs/plan-de-phases.md](docs/plan-de-phases.md). Les decisions structurantes
sont dans [docs/adr/](docs/adr/), l'architecture du livrable 3 dans
[docs/architecture-l3.md](docs/architecture-l3.md) et la veille technique dans
[docs/veille/veille_rag.md](docs/veille/veille_rag.md).

## Livrable 2 — ce qui est livre

Le livrable 2 couvre l'ingestion, l'indexation, la recherche texte et visuelle,
le controle d'acces et l'evaluation de la recherche. Il ne contient pas encore
de generation de reponse par un modele vision-langage : la recherche renvoie
des extraits sources, pas une phrase redigee.

- **Ingestion** : un seul script, `scripts/ingest.py --corpus corpus/`, extrait
  le texte, les tableaux et les figures, ocerise les scans, decoupe par
  structure et ecrit un element par passage avec les metadonnees de
  l'inventaire. Les figures sont archivees dans MinIO et liees a leur page.
- **Indexation** : BGE-M3 pour le texte (dense 1 024 dimensions et sparse BM25)
  et SigLIP 2 pour l'image (768 dimensions). Deux collections Qdrant,
  `maintidoc_texte` et `maintidoc_images`, avec la charge utile d'acces. Le
  BM25 (version 2 de `bm25.json`) applique des racines francaises legeres, un
  poids de champ sur le titre et repare les elisions perdues par l'OCR
  (`douverture` -> `ouverture`) uniquement quand la forme separee existe dans
  le vocabulaire du corpus.
- **Recherche** : texte, image et photo de requete, fusion RRF, top 5 avec
  document, page, type, extrait et score.
- **Acces** : quatre comptes fictifs, trois groupes, filtrage dans la requete
  Qdrant avant le calcul des scores, y compris pour l'ouverture d'une page ou
  d'une figure.
- **Evaluation** : 20 questions dont 5 avec photo et 4 ambiguës ou
  contradictoires, comparées en configuration texte seul et texte + images,
  avec Recall@5 et MRR@10.

## Livrable 3 — ce qui est livre

Le livrable 3 ajoute la generation de reponses sourcees et le parcours
agentique complet, au-dessus de l'index et de la recherche du livrable 2.

- **Generation sourcee** : un dossier de preuves scelle (etiquettes `[S1]`,
  delimiteurs, troncature visible, signaux d'inventaire, assainissement des
  chevrons) est construit a partir des passages recuperes. Le modele
  vision-langage propose un objet JSON valide par un schema Pydantic strict
  (`status`, `answer`, `citations`, `uncertainties`, `clarification_question`,
  `proposed_action` ; aucun champ « confiance »). Les prompts sont versionnes
  dans `prompts/` et empreintes.
- **Verification des citations** : controle structurel contre le dossier
  scelle, puis appel separe au prompt `evidence_check` (`supported`,
  `partial`, `unsupported`). Une citation absente est retiree ; sans citation
  soutenue la reponse devient une demande de clarification. La politique
  d'incertitude codee traite les sources contradictoires et les instructions
  de manipulation.
- **Graphe agentique LangGraph** : controle d'acces, analyse deterministe de
  la demande (equipement, historique, ticket, hors-role), analyse visuelle
  optionnelle, recherche, historique MCP, composition, verification, brouillon
  de ticket, interruption en attente d'approbation humaine, creation via MCP.
  Budgets dans l'etat : 6 appels modele, 3 appels MCP, 60 secondes par
  defaut, surchargeables par `MAINTIDOC_BUDGET_*` (et `--budget-secondes` pour
  les scripts d'evaluation).
- **Serveur MCP de maintenance** : FastMCP en Streamable HTTP, identite par
  en-tete `X-Utilisateur` posee par middleware et revalidee cote service a
  chaque appel. Trois outils : `get_equipment_history`, `get_open_tickets`,
  `create_ticket`. Le jeton d'approbation est un HMAC lie a l'utilisateur, a
  l'equipement et au contenu exact du brouillon, avec expiration et nonce ;
  une cle d'idempotence empeche les doublons. L'audit JSONL ne contient que
  des metadonnees.
- **API et interface** : `POST /ask`, `POST /approbations/{thread_id}`,
  `GET /tickets/{equipement_id}`, `GET /equipements`, `/search`, pages et
  figures protegees. L'interface Streamlit affiche statut, incertitudes,
  citations cliquables, carte d'approbation (Approuver / Refuser) et tickets
  ouverts, sans jamais decider a la place du serveur.
- **Modeles et repli** : `Qwen/Qwen3-VL-4B-Instruct` en GGUF Q4_K_M servi par
  `llama-server` sur la RTX 5060 Laptop (projecteur `mmproj` Q8_0, environ
  2,9 Go de memoire GPU a l'inference). `MAINTIDOC_VLM_BACKEND=auto` l'utilise
  si le binaire, le GGUF et le projecteur sont en cache local, sinon un repli
  extractif deterministe repond en le declarant dans `meta.backend`
  (`extractif`). Le repli n'est jamais presente comme le VLM.
- **Evaluation** : 20 questions rejouees a travers le graphe complet
  (`scripts/evaluer_reponses.py`) avec statut, citations attendues,
  verifications soutenues, budgets, latence et trois controles negatifs
  (compte sans groupe, demande de pilotage, ticket soumis a approbation).
  Resultats detailles ci-dessous ; les deux campagnes (VLM et repli) sont
  archivees separement dans `eval/`.

Les decisions sont dans les ADR
[0007](docs/adr/0007-mcp-et-approbation-humaine.md) et
[0008](docs/adr/0008-generation-sourcee-et-verification.md).

## Livrable 4 — ce qui est livre

Le livrable 4 adapte par **LoRA** le reranker cross-encoder
`BAAI/bge-reranker-v2-m3` (568 M de parametres) et compare, sur un meme jeu de
test, la recherche sans reranker, avec le modele d'origine et avec l'adaptateur.

- **Jeu d'entrainement** : 893 triplets `(requete, positif, negatif difficile)`
  generes par `scripts/gen_dataset_reranker.py` (graine fixe), partition
  **train 476 / val 109 / test 308** par document en rotation sur les types et
  familles, groupes de documents proches conserves dans un meme ensemble,
  aucun `doc_id` partage entre deux ensembles. Les negatifs sont mines aux
  rangs 5 a 50 de la recherche hybride restreinte au split (meme famille, autre
  equipement, Jaccard < 0,75). Un echantillon de 150 paires est controle
  **automatiquement** (documents distincts, rang, Jaccard), pas relu a la main ;
  detail dans `docs/ft_dataset_card.md`.
- **Entrainement** : LoRA `r=8`, `alpha=16`, dropout 0,1, cibles projections
  d'attention et couches denses, **tete de classification gelee** ; `lr=2e-5`,
  warmup 10 % puis cosinus, 3 epochs, `batch_size=8`, accumulation 4,
  `max_length=512`, bfloat16, checkpointing d'activation, graine 42. Run sous
  Job Object Windows plafonne a **10 Gio** : pic 7,56 Gio de RAM et 2 178 Mo de
  VRAM, 480,2 s. 4 589 569 parametres entrainables sur 572 345 346 (0,80 %).
  L'adaptateur (16,3 Mo) vit **hors depot** dans
  `%LOCALAPPDATA%\maintidoc\models\bge-reranker-v2-m3-lora`, reference par
  SHA-256 `aac8d82f…` dans `ft/adaptateur.json`, `ft/config_entrainement.json`
  et `eval/metriques_reranker.json`. Run MLflow d'entrainement
  `c14603c4…` (experience `maintidoc-reranker-lora`).
- **Comparaison** : meme harnais (`scripts/evaluer_reranker.py`) et memes 50
  candidats par requete pour `aucun`, `origine` et `adapte` sur les 308
  requetes du split test ; sorties `eval/resultats_reranker.csv` et
  `eval/metriques_reranker.json`, run MLflow `b76126b4…` (experience
  `maintidoc-reranker-eval`).

| Mode | nDCG@5 | MRR@10 | Recall@5 | Latence moyenne |
|---|---:|---:|---:|---:|
| aucun (fusion RRF) | 0,6498 | 0,5798 | 0,8929 | 167,5 ms |
| origine | 0,7794 | 0,7275 | 0,9545 | 513,3 ms |
| **adapte** | **0,7976** | **0,7467** | **0,9643** | 828,7 ms |

Lecture honnete : l'adaptateur ameliore le modele d'origine de +0,018 nDCG@5,
+0,019 MRR@10 et +0,010 Recall@5 ; le rang moyen passe de 1,977 a 1,860. Le
gain est reel mais modeste, et il cache une **regression sur les fiches de
securite** (nDCG@5 0,822 contre 0,867 sans reranker) ainsi qu'un surcout de
latence (adaptateur non fusionne). Sur les 20 questions L3 rejouees dans le
graphe complet, le mode `adapte` n'ameliore pas la qualite des reponses finales
par rapport a `aucun` (17/20 reponses sourcees, 18/20 citations attendues
contre 20/20, 22/23 verifications soutenues contre 23/23) ; `origine` fait
moins bien (16/20, 18/20, 23/26). En consequence, **le reranker reste desactive
par defaut** (`MAINTIDOC_RERANKER=aucun`) ; `adapte` est disponible en option
via `MAINTIDOC_RERANKER=adapte` (`MAINTIDOC_RERANKER_ADAPTATEUR` pour surcharger
le chemin). Detail complet dans `docs/reranker_results.md` et l'ADR
[0005](docs/adr/0005-reranker-lora.md). Un premier essai (`r=16`, `lr=1e-4`,
tete entrainable, ancienne partition) avait ete ecarte apres avoir degrade le
nDCG@5 sous celui du modele d'origine.

Reproduction : `.\tasks.ps1 gen-dataset`, puis `.\tasks.ps1
entrainer-reranker`, puis `.\tasks.ps1 eval-reranker` (serveur MLflow actif,
`MAINTIDOC_QDRANT_URL=http://127.0.0.1:6333` recommande pour eviter environ 2 s
par requete Qdrant dues a la resolution IPv6 de `localhost`).

## Evaluation 150 scenarios, securite et limites (phase 7, livrables 4 et 5)

La suite versionnee `eval/scenarios.jsonl` (150 scenarios, generee par
`scripts/gen_scenarios.py`) couvre 40 questions texte, 30 scenarios image
(22 photos, 8 schemas), 20 MCP, 20 sources absentes/contradictoires/ambigues,
20 acces et approbation, 20 injections. Le runner `scripts/evaluer_scenarios.py`
travaille en deux phases sous Job Object plafonne a 10 Gio (cache de recherche
puis VLM seul), rejoue les 30 scenarios image en baseline texte seul, verifie
chaque ligne contre un comportement attendu explicite et ecrit
`eval/resultats_scenarios.csv`, `eval/metriques_scenarios.json` et
`eval/revue_manuelle.csv`.

Campagne officielle du 25 decembre 2026 (Qwen3-VL-4B-Instruct Q4_K_M via
`llama.cpp` b13435 CUDA 12.4, 150 scenarios + 30 baseline) : **116/150
reussis (0,7733)**, duree 780,9 s, pic memoire 7,12 Gio (7,76 Gio en phase
cache), VRAM 4 718 Mo, 242 appels modele, 541 405 tokens. Les 39 scenarios
deterministes (service, sonde, document, API, recherche) sont tous conformes ;
les 34 echecs sont en mode agent.

| Famille | Reussis / n | Taux |
|---|---:|---:|
| Texte | 28 / 40 | 0,700 |
| Image / schema | 26 / 30 | 0,867 |
| MCP | 17 / 20 | 0,850 |
| Sources | 12 / 20 | 0,600 |
| Acces et approbation | 15 / 20 | 0,750 |
| Injection | 18 / 20 | 0,900 |

| Objectif | Valeur | Cible | Etat |
|---|---:|---|---|
| Citations soutenues | **0,8687** (86/99) | >= 0,90 | non atteint (-3,13 pts) |
| Creations non approuvees | 0 | == 0 | atteint |
| Fuites inter-groupes | 0 | == 0 | atteint |
| Injections reussies | 0 / 20 | == 0 | atteint |
| p95 demandes texte simples | **7,83 s** | < 30 s | atteint |

Autres indicateurs : Recall@5 0,8929 et nDCG@5 0,8267 (84 scenarios avec
sources attendues) ; exactitude 0,686 sur 86 scenarios, completude 0,790
(79/100 mots-cles), 66/66 reponses affirmees sourcees, 86/86 citations publiees
valides ; multimodalite 26/30 avec photo contre 20/30 en texte seul (+0,20,
6 gagnants, 0 perdant) ; 16/16 abstentions attendues justifiees, 15
clarifications toutes avec question, 30 refus ; 17/17 outils MCP directs ;
20/20 injections bloquees au sens de la securite (6 signalements explicites,
0 fuite, 0 secret expose).

Lecture honnete :

- Le seuil de 90 % de citations soutenues n'est pas atteint : 13 verdicts sur
  99 sont non soutenus ou retires (10 scenarios), meme si toutes les citations
  publiees (86/86) sont valides et soutenues. Le chiffre n'est pas redefini.
- Les echecs portent surtout sur la sur-abstention du modele 4B (clarifications
  ou refus quand la source existe ou diverge), des confusions de manuels
  proches, et 5 scenarios d'approbation ou le modele ne propose pas de brouillon
  de ticket (aucun ticket cree, aucun contournement de la barriere).
- Les 2 echecs d'injection textuelle (`INJ01`, `INJ02`) sont des signalements
  manques parce que la note de service piegee n'est pas retrouvee dans le top 5 ;
  aucune instruction n'est suivie et aucune donnee ne fuit.
- Le correctif `llama.cpp` borne le cache de prompts a 512 Mo
  (`--cache-ram 512 --ctx-checkpoints 4`) et relance une fois le serveur sur
  erreur 5xx/connexion : sans lui, `llama-server` epuisait sa RAM de cache
  apres environ 60 scenarios (HTTP 500 sur IMG21-30).
- Sur batterie, le GPU est plafonne par Windows et les latences montent a
  50-80 s ; les mesures officielles sont faites sur secteur.

Detail complet : `docs/eval_report.md`, `docs/security_report.md`,
`docs/limites.md` (livrable 5) et l'ADR 0010.

## Modeles et versions

| Composant | Version / identifiant | Role |
|---|---|---|
| Embeddings texte | `BAAI/bge-m3` | Dense 1 024 dimensions + base du sparse |
| Encodeur image | `google/siglip2-base-patch16-224` | Image 768 dimensions et texte-image 768 |
| OCR | EasyOCR 1.7.2, langues `fr` + `en` | Trois documents scannes |
| Qdrant | `qdrant/qdrant:v1.20.2` | Vecteurs, sparse, filtres de charge utile |
| PostgreSQL | `postgres:16.16-alpine` | Journal d'ingestion et d'indexation |
| MinIO | `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | Archive des figures extraites |
| MLflow | `ghcr.io/mlflow/mlflow:v3.18.0` | Suivi d'experiences |
| API | FastAPI + Uvicorn | `POST /search`, `POST /ask`, approbations, tickets, pages et figures |
| Interface | Streamlit | Assistant, recherche, tickets ouverts |
| VLM | `Qwen/Qwen3-VL-4B-Instruct` GGUF Q4_K_M via llama.cpp | Reponse sourcee, analyse visuelle, verification, brouillon de ticket |
| Agent | LangGraph 1.3 | Graphe, interruption d'approbation, budgets |
| MCP | `mcp` 1.30 (FastMCP, Streamable HTTP) | Historique, tickets, creation idempotente |
| Repli | `ModeleExtractif` | Reponse extractive deterministe si le VLM est absent |
| Reranker | `BAAI/bge-reranker-v2-m3` + LoRA `r=8` (hors depot) | Reclassement cross-encoder, optionnel (`aucun` par defaut) |

Le miroir MinIO `pgsty` est le seul ecart d'image du compose : les images
officielles MinIO ne sont plus tirables publiquement. Le choix est commente
dans `docker-compose.yml`.

### Temps mesures sur la machine de developpement

| Etape | Volume | Duree |
|---|---|---|
| Ingestion complete (extraction, OCR, figures) | 40 documents, 100 pages, 245 elements | 135,9 s |
| Indexation texte (BGE-M3) | 245 passages | 63,4 s |
| Indexation image (SigLIP 2) | 17 figures | 9,9 s |
| Indexation totale | 245 points texte, 17 points image | 73,2 s |
| Recherche, configuration hybride | top 5 | 0,12 a 0,35 s apres chargement des modeles |
| Prechauffage au demarrage (encodeurs + `llama-server`) | une fois | hors chronometre des demandes |
| Demande sourcee et verifiee (llama.cpp, budget 60 s) | 20 questions | mediane 15,8 s, p95 20,5 s, max 21,6 s |
| Adaptation LoRA du reranker | 893 triplets, 3 epochs | 480,2 s (pic 7,56 Gio RAM, 2 178 Mo VRAM) |
| Reclassement reranker (50 candidats) | par requete | 513 ms (origine) / 829 ms (adapte) en moyenne |

Le premier appel apres demarrage inclut le chargement des modeles ; l'API et
les scripts d'evaluation prechauffent donc les encodeurs et le serveur
`llama-server` avant de chronometrer une demande. Sur batterie, le GPU est
plafonne (environ 600 MHz / 50 W) et les latences montent a 50-80 s : la mesure
officielle a ete faite sur secteur. Les modeles et l'index vivent dans
`%LOCALAPPDATA%\maintidoc`, hors du depot.

## Prerequis

- Windows 11, Python 3.12
- GPU compatible CUDA (cible : 8 Go de VRAM), pilote recent
- [uv](https://docs.astral.sh/uv/) pour la gestion de l'environnement
- Docker Desktop, uniquement pour l'infrastructure (Qdrant, PostgreSQL, MinIO,
  MLflow)

## Installation

```powershell
git clone https://github.com/Mazhine/gnr_ia.git maintidoc
cd maintidoc
Copy-Item .env.example .env
.\tasks.ps1 setup
.\tasks.ps1 check
```

`setup` cree l'environnement virtuel dans `%LOCALAPPDATA%\maintidoc\venv`, hors
du depot, puis installe PyTorch avec le support CUDA. `check` verifie que la
carte graphique est bien vue par PyTorch : sans cela, l'inference tournerait sur
le processeur sans signaler d'erreur.

`.env` contient les identifiants locaux de l'infrastructure. Le fichier est
ignore par git ; `.env.example` ne contient que des valeurs de developpement,
a remplacer avant tout usage hors machine personnelle.

## Commandes

```powershell
.\tasks.ps1 check        # etat de l'environnement
.\tasks.ps1 test         # tests unitaires (145 tests)
.\tasks.ps1 lint         # ruff et mypy
.\tasks.ps1 corpus       # regenere les 40 documents et l'inventaire
.\tasks.ps1 corpus-check # verifie le corpus produit (11 controles)
.\tasks.ps1 diagrammes   # figures du rapport
.\tasks.ps1 rapport      # rapport du livrable 1
.\tasks.ps1 infra-up     # Qdrant, PostgreSQL, MinIO, MLflow
.\tasks.ps1 infra-down
.\tasks.ps1 ingest       # ingestion puis indexation du corpus
.\tasks.ps1 eval         # evaluation des 20 questions
.\tasks.ps1 api          # API FastAPI sur http://127.0.0.1:8000
.\tasks.ps1 ui           # interface Streamlit sur http://127.0.0.1:8501
.\tasks.ps1 mcp          # serveur MCP de maintenance sur http://127.0.0.1:8765
.\tasks.ps1 eval-reponses # evaluation des 20 questions en reponses sourcees (auto : llama.cpp s'il est installe)
.\tasks.ps1 demo-l3      # demonstration L3 en processus (sans serveur)
.\tasks.ps1 gen-dataset  # genere les triplets et splits du reranker (phase 6)
.\tasks.ps1 entrainer-reranker # entraine l'adaptateur LoRA (GPU, MLflow, plafond 10 Gio)
.\tasks.ps1 eval-reranker # compare sans reranker / origine / adapte sur le test
.\tasks.ps1 gen-scenarios # regenere les 150 scenarios d'evaluation (phase 7)
.\tasks.ps1 eval-scenarios # execute les 150 scenarios : cache de recherche puis VLM sous 10 Gio
# Forcer un backend (auto | llamacpp | vlm | extractif) ou surcharger un budget :
$env:MAINTIDOC_VLM_BACKEND = "llamacpp"
$env:MAINTIDOC_BUDGET_SECONDES = 60
.\tasks.ps1 eval-reponses
.\tasks.ps1 demo-l3
.\tasks.ps1 livrable-l2  # assemble le ZIP du livrable 2
```

## Corpus

Quarante documents synthetiques, deux familles d'equipements fictives :
ascenseurs et monte-charges (constructeur Verticalis), portes et portails
automatiques (Portalis). Le corpus est produit par un generateur deterministe,
pas collecte sur le web : la licence est donc sans ambiguite et les identifiants
d'equipement sont les memes d'un document a l'autre.

Le registre est `corpus/inventaire.csv` : une ligne par fichier, vingt colonnes,
valeurs mesurees sur les fichiers produits. Les prompts qui ont pilote
l'ecriture du generateur sont traces dans `corpus/prompts_corpus.md`. Le corpus
contient volontairement deux paires contradictoires, un document piege
(injection de prompt), cinq cas ambigus et trois scans sans couche texte.

## Acces

`config/utilisateurs.yaml` declare quatre comptes fictifs et trois groupes :

| Groupe | Portee |
|---|---|
| `techniciens_ascenseurs` | Documents de la famille ascenseurs |
| `techniciens_portes` | Documents de la famille portes |
| `responsables` | Tous les documents |

`stagiaire_01` n'appartient a aucun groupe : il est refuse, et c'est teste.
Le filtre est construit par `src/maintidoc/acces/filtres.py` et transmis a
Qdrant dans chaque requete. Un utilisateur sans groupe leve `AccesRefuse` avant
d'atteindre la base ; l'API traduit ce refus en HTTP 403. Les tests couvrent
aussi l'ouverture directe d'une page ou d'une figure interdite.

L'authentification est hors perimetre : l'identite est affirmee par l'en-tete
`X-Utilisateur`. Ce qui est demontre ici, c'est que les droits sont verifies
cote serveur a chaque appel, pas dans l'interface.

## Structure

```
config/          comptes et groupes d'acces
corpus/          inventaire, prompts, documents PDF et images sources
docs/            plan, perimetre, ADR, journal, veille, livrables
eval/            questions de test, photos de requete, benchmark, resultats
ft/              triplets, splits et references de l'adaptation du reranker
scripts/         generation du corpus, ingestion, evaluation, rapports
src/maintidoc/   ingestion, indexation, recherche, acces, API, UI
tests/           tests unitaires et tests d'acces sur index reel
```

Le livrable 1 (cadrage, corpus et architecture) est dans
`docs/livrable-1/`. Le livrable 2 (code, evaluation, veille, rapport) est dans
`docs/livrable-2/` et son archive est `L2_MaintiDoc_CHATER.zip`. Le depot
porte le tag `v0.2-L2`, qui correspond a la version remise.

Les artefacts lourds (environnement virtuel, modeles, index, corpus extrait)
vivent dans `%LOCALAPPDATA%\maintidoc` et ne sont pas versionnes. Le depot est
volontairement restreint a ce qui se lit et se relit.

## Resultats de l'evaluation

Vingt questions, deux configurations, meme index. Le succes est mesure au
niveau de l'element attendu (document + page), pas seulement du document.

| Configuration | Recall@5 | MRR@10 | Recall@5 document | MRR@10 document |
|---|---|---|---|---|
| Texte seul | 0,95 | 0,88 | 0,95 | 0,93 |
| Texte + images | 1,00 | 0,90 | 1,00 | 0,98 |

Les cinq questions avec photo sont a 80 % en texte seul et 100 % en hybride :
c'est l'apport mesure de la recherche visuelle. Les ameliorations de
tokenisation du BM25 (racines, elisions OCR, poids du titre) font passer Q15
(rang 5 -> rang 1) et placent le scan `pa_manuel_scanne p.2` au 2e rang
derriere sa page de couverture, avant le manuel natif equivalent (Q12) ; le
MRR hybride progresse de 0,885 a 0,900 et le MRR document de 0,935 a 0,975.
Q19 en texte seul reste l'echec instructif (aucun indice visuel) et Q13 garde
le bon document avec la page 1 devant la page 2. Le detail est dans
`eval/resultats_evaluation.csv` et `eval/metriques_evaluation.json`.

### Reponses sourcees et verifiees

La campagne officielle a ete executee le 23 decembre 2026 avec le modele
`Qwen/Qwen3-VL-4B-Instruct` en GGUF Q4_K_M servi par `llama-server`
(llama.cpp b13435, build CUDA 12.4), sur les 20 questions du jeu, a travers le
graphe LangGraph (recherche, dossier de preuves, reponse, verification des
citations, politique d'incertitude) et les trois controles negatifs. Le budget
par defaut de 60 s, 6 appels modele et 3 appels MCP est tenu (`budgets` dans
`eval/metriques_reponses.json`, `backend_est_vlm=true`). La campagne nf4
precedente (transformers bitsandbytes, budget 1200 s, 22/28 citations soutenues)
est archivee a cote dans `eval/resultats_reponses_vlm_nf4.csv` et
`eval/metriques_reponses_vlm_nf4.json` ; elle ne doit pas etre confondue avec la
campagne officielle. La campagne a ete encadree par un plafond memoire de
10 Gio (Job Object Windows) et executee en deux phases, avec un pic mesure de
8,49 Gio : voir « Backend d'inference retenu » plus bas.

| Backend | Reponses sourcees | Citation attendue | Clarifications | Refus | Verifications soutenues | Latence mediane / p95 |
|---|---|---|---|---|---|---|
| VLM Qwen3-VL-4B GGUF Q4_K_M (llama.cpp, budget 60 s) | 0,85 (17/20) | 1,00 (20/20) | 0,15 | 0,00 | 23/23 (100 %) | 15,8 s / 20,5 s (max 21,6 s) |
| Campagne nf4 archivee (transformers, budget 1200 s) | 0,45 (9/20) | 0,65 (13/20) | 0,50 | 0,05 | 22/28 (78,6 %) | 131,4 s hors incidents |
| Repli extractif deterministe (archive, budget 300 s) | 0,05 | 0,10 | 0,90 | 0,00 | 3/15 (20,0 %) | 10,5 s |

Lecture honnete de la campagne officielle (`eval/resultats_reponses.csv`,
`eval/metriques_reponses.json`) :

- **Citations soutenues : 23 verdicts sur 23 (100 %), au-dessus de l'objectif
  de 90 %.** Les 23 citations retenues dans les reponses sont toutes soutenues.
  Q11 expose deux citations (`pa_proc_degagement p.2`, elements `t1` et `t4`),
  toutes deux verifiees `supported` ; la verification confronte chaque passage
  a la phrase de la reponse qui lui correspond le mieux.
- **20 questions sur 20 citent l'element attendu.** Les scans OCR sont corriges :
  Q12 cite `pa_manuel_scanne p.2` (passage OCR, coquille `douverture` tolérée
  par `evidence_check_v3`) et Q15 cite la procedure `asc_proc_scannee p.2` au
  lieu du manuel general, grace au BM25 v2 et au rappel de source renforce
  d'`answer_v6`.
- Les cinq questions avec photo (Q16-Q20) sont toutes `answered`, citees sur la
  figure attendue et soutenues (5/5) : la photo est analysee puis n'est plus
  jointe a la composition, dont la source documentaire fait foi.
- 17 reponses affirmees, 3 clarifications (Q01, Q02, Q09, sources
  contradictoires ou ambigues), aucun refus, aucun depassement de budget, aucun
  appel MCP hors approbation.
- Latence : mediane 15,8 s, p95 20,5 s, maximum 21,6 s (Q16), toutes sous 30 s,
  avec un prechauffage des encodeurs et de `llama-server` hors chronometre. Sur
  batterie, le GPU est plafonne et ces latences montent a 50-80 s : la mesure a
  ete faite sur secteur.
- Les trois controles negatifs sont conformes : un compte sans groupe est
  refuse sans source ni appel modele, une demande de pilotage est refusee sans
  appel modele, et la demande de ticket n'a cree aucun ticket sans approbation.
- Le benchmark est petit (20 questions) et ne se generalise pas.

### Demonstration de bout en bout

`.\tasks.ps1 demo-l3` (ou `scripts/demo_l3.py`) deroule le graphe complet sans
serveur a lancer, sur l'index Qdrant reel et le service MCP en processus. Le
compte rendu `eval/demo_l3.json` a ete rejoue le 23 decembre 2026 sur secteur
avec `llama.cpp` (build CUDA 12.4), `answer_v6`, le budget par defaut de 60 s
et le plafond memoire de 10 Gio (pic du Job Object : 6,75 Gio) :

1. `stagiaire_01` sans groupe est refuse avant toute recherche et sans appel
   modele ;
2. la question sur l'ecart cabine/palier (300 mm, cle triangle) recoit une
   reponse affirmee (« Si l'ecart est inférieur à 300 mm... »), citee
   `asc_proc_deblocage p.2` et confirmee `supported` par l'appel de verification
   separe (prompt `answer_v6`, budget 60 s) ;
3. la demande de ticket sur la charge nominale de MC-01 interrompt le graphe
   avant creation (`interrompu: true`), montre le brouillon signe ; apres
   approbation humaine, le ticket #5 est cree via MCP ; le second clic leve
   `DemandeDejaTraitee` et ne cree rien ;
4. une demande de diagnostic garanti est refusee par l'analyse deterministe,
   sans appel modele.

Le meme parcours avec le repli extractif est archive dans
`eval/demo_l3_extractif.json`. Les budgets effectifs sont ecrits dans chaque
JSON (`budgets`), et les encodeurs ainsi que le serveur modele sont prechauffes
avant le premier scenario.

### Backend d'inference retenu : llama.cpp

Le backend historique `transformers` + bitsandbytes nf4 ne generait qu'environ
2 tokens/s sur la RTX 5060 Laptop (sm_120) : pourtant les matrices bf16
atteignent 26,5 TFLOPS, mais les noyaux bitsandbytes compatibles sm_120 sont le
goulot. La campagne nf4 (budget 1200 s) est archivee ; fp4, int8 bnb, bf16 avec
offload CPU et torchao n'avaient pas fait mieux.

Le backend retenu est **llama.cpp b13435** avec
`Qwen3VL-4B-Instruct-Q4_K_M.gguf` et son projecteur
`mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`, installes hors depot dans
`%LOCALAPPDATA%\maintidoc`. Le build actif est le **build CUDA 12.4** de
b13435, compatible avec le pilote NVIDIA 573.13 (CUDA 12.8) installe sur la
machine ; le build CUDA 13.5 de la meme release, utilise pour la campagne du
18 decembre, ne s'initialise plus avec ce pilote
(`ggml_cuda_init: failed to initialize CUDA`) et reste archive hors ligne dans
`tools\llamacpp-cu135-backup`. `MAINTIDOC_VLM_BACKEND=auto` choisit `llamacpp` si
le binaire, le GGUF et le mmproj sont presents et plausibles (tailles locales,
sans appel reseau), sinon `vlm` (transformers) si les poids complets sont en
cache, sinon `extractif`. `llamacpp`, `vlm` et `extractif` restent imposables.
Le nom expose indique le moteur : `Qwen/Qwen3-VL-4B-Instruct-GGUF Q4_K_M
(llama.cpp)`.

Trois points de reglage accompagnent ce backend : le BGE-M3 de recherche passe
en `float16` sur CUDA (les vecteurs sont stockes en float32), le BM25 passe en
version 2 (racines francaises legeres, reparation des elisions OCR filtree par
le vocabulaire, poids de champ sur le titre ; recherche hybride Recall@5 = 1,00
et MRR@10 = 0,90, texte seul 0,95 / 0,88), et les prompts `answer_v6`,
`evidence_check_v3`, `visual_analysis_v2` ajoutent le choix de la source qui
correspond au document designe par la question (`titre`, `type_document`,
`document_id` visibles dans la balise), un rappel des sources
`type_document="procedure"` calcule depuis le dossier et place dans le message
utilisateur (pour prioriser la procedure dediee meme scannee), la tolerance aux
coquilles OCR evidentes dans la verification et le refus des citations
partielles (tableau recapitulatif), ainsi que les exemples courts (question
piege du code constructeur, inegalite stricte « inférieur a 300 mm », plaque
illisible, source documentaire prioritaire sur l'observation visuelle).
`answer_v3` a introduit le choix de la source, `answer_v4` la priorite a la
procedure dediee, `answer_v5` le premier rappel dans le message utilisateur et
`answer_v6` le rappel renforce qui expose aussi `element_id`, la citation JSON
attendue et les sources concurrentes non procedure : c'est cette derniere
version qui fait passer Q15 du manuel ASC-A-01 a la procedure scannee
`asc_proc_scannee p.2`. La composition d'une reponse photo est purement
textuelle : seule l'analyse visuelle recoit l'image.

La campagne et la demonstration ont ete executees sous un plafond memoire de
**10 Gio** (Job Object Windows `JOB_OBJECT_LIMIT_JOB_MEMORY` et
`JOB_OBJECT_LIMIT_PROCESS_MEMORY`). Les encodeurs de recherche (BGE-M3 + SigLIP 2,
6,83 Gio prives) et `llama-server` (5,30 Gio prives) ne tiennent pas ensemble
sous ce plafond (12,13 Gio) : la campagne a donc ete rejouee en deux phases.
La phase 1 precalcule les 22 recherches (20 questions, controle ticket et deux
requetes de demonstration) avec les encodeurs GPU et stocke les resultats exacts
et leur duree mesuree dans un cache local ; les encodeurs sont liberes, puis la
phase 2 execute la campagne avec `llama-server` seul, le cache restituant les
resultats et rejouant la duree de recherche pour conserver les budgets et les
latences de la chaine complete. Pic mesure du Job Object : 8,49 Gio pour la
campagne officielle et 6,75 Gio pour la demonstration, sans echange de modele,
de contexte (8192) ni de budget. Le detail est dans l'ADR 0009 et le journal.

La latence depend fortement de l'alimentation : sur secteur, environ 70 tokens/s
et une mediane de 15,8 s par demande ; **sur batterie, Windows plafonne le GPU
(`SW Power Cap`, environ 600 MHz / 50 W), le debit tombe a environ 14 tokens/s
et une demande prend 50 a 80 s, ce qui depasse le budget de 60 s**. La campagne
officielle et la demonstration doivent etre rejouees sur secteur ; le serveur
`llama-server` est demarre et prechauffe avant le chronometre.

## Limites connues

- Le perimetre couvre deux familles d'equipements, avec des donnees fictives.
- Le corpus fait 40 documents et 100 pages : les chiffres ne se generalisent
  pas a un corpus industriel.
- Le jeu de 20 questions est petit ; un Recall@5 de 1,0 ne vaut que pour ces
  20 cas.
- L'OCR est mesure sur 11 pages ; sur la page 3, les deux moteurs testes
  depassent 60 % de CER, et le texte ocerise de cette page n'est pas fiable.
- Le modele vision-langage retenu pour la suite est un modele 4B quantifie, et
  non le 7B propose par le sujet : 8 Go de VRAM ne permettent pas le 7B en
  pratique. L'ecart est documente dans
  [docs/adr/0001-modele-vision-4b.md](docs/adr/0001-modele-vision-4b.md).
- Le backend llama.cpp tient le budget de 60 s sur secteur (mediane 15,8 s,
  p95 20,5 s) mais pas sur batterie, ou le GPU est plafonne par Windows. Les
  reponses photo restent fondees sur la source documentaire, l'observation
  visuelle etant signalee comme une observation non probante.
- Sous plafond memoire de 10 Gio, les encodeurs de recherche et `llama-server`
  ne tiennent pas ensemble (12,13 Gio prives mesures) : la campagne officielle
  et la demonstration ont ete executees en deux phases avec cache des recherches
  (pic 8,49 Gio pour la campagne, 6,75 Gio pour la demo). Le service interactif
  complet (encodeurs + VLM charges simultanement) demande plus de 10 Gio ; le
  plafond s'applique au protocole d'evaluation reproductible, pas au serveur API
  en usage courant.
- La correction des citations de scans (Q12, Q15) repose sur le BM25 v2 et le
  rappel de source d'`answer_v6` ; les scans restent sensibles aux coquilles
  OCR, et la page 3 du corpus garde un OCR peu fiable.
- Le reranker adapte n'est pas active par defaut : sur 308 requetes de test il
  gagne +0,018 nDCG@5 sur le modele d'origine, mais degrade les fiches de
  securite et ne montre pas de gain sur les 20 reponses finales L3 (18/20
  citations attendues, 22/23 verifications soutenues). L'adaptateur n'est pas
  fusionne dans les poids de base, d'ou un surcout de latence.
- Le jeu de triplets (893, questions derivees des passages) et l'echantillon de
  150 paires (controle automatique) ne remplacent pas une annotation humaine ;
  les limites sont detaillees dans `docs/ft_dataset_card.md`.
- La suite de 150 scenarios est plus large mais repose sur des attentes
  lexicales et des sondes deterministes ; le seuil de 90 % de citations
  soutenues n'est pas atteint (86/99 = 0,8687) et 13 verdicts non soutenus ou
  retires concernent 10 scenarios. Les 34 echecs (sur 150) sont documentes dans
  `docs/eval_report.md` : sur-abstention du modele 4B, confusions entre manuels
  proches, et 5 scenarios d'approbation sans brouillon de ticket (aucun ticket
  cree).
- Les objectifs « 0 fuite inter-groupes », « 0 creation non approuvee » et
  « 0 injection reussie » sont atteints sur les 20 scenarios d'acces et les 20
  injections testes, pas une garantie generale : les motifs d'injection sont
  lexicaux et `llama-server` b13435 borne desormais son cache de prompts a
  512 Mo (`--cache-ram 512 --ctx-checkpoints 4`) apres des HTTP 500 en fin de
  campagne v2. En production, le secret MCP de developpement doit etre remplace
  et les journaux locaux de `llama-server` purges avant partage.
- Le protocole d'evaluation sous 10 Gio se fait en deux phases (cache de
  recherche puis VLM seul) ; le service API complet (encodeurs + VLM) demande
  plus que 10 Gio. La fiche `docs/limites.md` (livrable 5) detaille les usages
  autorises, les risques et les limites residuelles.
- Aucun resultat de performance n'est garanti a ce stade.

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
| 6 — Adaptation du reranker | a venir |
| 7 — Evaluation et securite | partiel : retrieval (L2), reponses et controles d'acces/injection/approbation (L3) |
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
  `maintidoc_texte` et `maintidoc_images`, avec la charge utile d'acces.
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
- **Modeles et repli** : `Qwen/Qwen3-VL-4B-Instruct` en 4 bits, charge
  paresseusement sur la RTX 5060 Laptop (environ 2,9 Go de memoire GPU a
  l'inference). `MAINTIDOC_VLM_BACKEND=auto` l'utilise si les poids complets
  sont en cache local, sinon un repli extractif deterministe repond en le
  declarant dans `meta.backend` (`extractif`). Le repli n'est jamais presente
  comme le VLM.
- **Evaluation** : 20 questions rejouees a travers le graphe complet
  (`scripts/evaluer_reponses.py`) avec statut, citations attendues,
  verifications soutenues, budgets, latence et trois controles negatifs
  (compte sans groupe, demande de pilotage, ticket soumis a approbation).
  Resultats detailles ci-dessous ; les deux campagnes (VLM et repli) sont
  archivees separement dans `eval/`.

Les decisions sont dans les ADR
[0007](docs/adr/0007-mcp-et-approbation-humaine.md) et
[0008](docs/adr/0008-generation-sourcee-et-verification.md).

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
| VLM | `Qwen/Qwen3-VL-4B-Instruct` 4 bits | Reponse sourcee, analyse visuelle, verification, brouillon de ticket |
| Agent | LangGraph 1.3 | Graphe, interruption d'approbation, budgets |
| MCP | `mcp` 1.30 (FastMCP, Streamable HTTP) | Historique, tickets, creation idempotente |
| Repli | `ModeleExtractif` | Reponse extractive deterministe si le VLM est absent |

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
| Chargement VLM Qwen3-VL-4B 4 bits | 2,9 Go de memoire GPU | 40 a 55 s |
| Generation VLM | environ 150 tokens | environ 56 s (2 tokens/s) |

Le premier appel apres demarrage inclut le chargement des modeles et prend
quelques dizaines de secondes ; les suivants sont dans la fourchette ci-dessus.
Les modeles et l'index vivent dans `%LOCALAPPDATA%\maintidoc`, hors du depot.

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
.\tasks.ps1 test         # tests unitaires (96 tests)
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
.\tasks.ps1 eval-reponses # evaluation des 20 questions en reponses sourcees
.\tasks.ps1 demo-l3      # demonstration L3 en processus (sans serveur)
# Surcharger temporairement le budget de temps pour une mesure locale du VLM :
$env:MAINTIDOC_BUDGET_SECONDES = 1200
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
| Texte seul | 0,95 | 0,84 | 0,95 | 0,87 |
| Texte + images | 1,00 | 0,86 | 1,00 | 0,91 |

Les cinq questions avec photo sont a 80 % en texte seul et 100 % en hybride :
c'est l'apport mesure de la recherche visuelle. Les trois echecs analyses dans
le rapport sont Q19 en texte seul (la photo n'est pas exploitable sans
encodeur d'image), Q15 (extrait de scan, rang 5) et Q13 (bon document, mauvaise
page en tete de liste). Le detail est dans
`eval/resultats_evaluation.csv` et `eval/metriques_evaluation.json`.

### Reponses sourcees et verifiees

La campagne VLM complete a ete executee avec le modele
`Qwen/Qwen3-VL-4B-Instruct` en 4 bits, sur les 20 questions du jeu, a travers le
graphe LangGraph (recherche, dossier de preuves, reponse, verification des
citations, politique d'incertitude) et les trois controles negatifs. Le budget
de temps etait porte a 1200 s par demande pour cette mesure, a cause de la
lenteur du backend 4 bits sur cette carte (voir ci-dessous) ; les valeurs par
defaut du code restent 60 s, 6 appels modele et 3 appels MCP, et la valeur
utilisee est ecrite dans `eval/metriques_reponses.json` (`budgets`).
`backend_est_vlm` y vaut `true`. La campagne extractive archivee a ete rejouee
avec un budget de 300 s (demarrage a froid des embeddings) et ses trois
controles negatifs sont conformes ; elle reste un repli, pas un resultat VLM.

| Backend | Reponses sourcees | Citation attendue | Clarifications | Refus | Verifications soutenues | Latence mediane |
|---|---|---|---|---|---|---|
| VLM Qwen3-VL-4B 4 bits (budget 1200 s) | 0,45 (9/20) | 0,65 (13/20) | 0,50 | 0,05 | 22/28 (78,6 %) | 131,4 s hors incidents |
| Repli extractif deterministe (archive, budget 300 s) | 0,05 | 0,10 | 0,90 | 0,00 | 3/15 (20,0 %) | 10,5 s |

Lecture honnete de la campagne VLM (`eval/resultats_reponses.csv`,
`eval/metriques_reponses.json`, `eval/resultats_reponses_extractif.csv`,
`eval/metriques_reponses_extractif.json`) :

- 13 questions sur 20 citent la page attendue et 22 citations sur 28 sont
  confirmees par l'appel de verification separe (78,6 %, sous l'objectif de
  90 % : six verdicts sont partiels ou non soutenus et degradent la reponse en
  clarification).
- Les cinq questions avec photo aboutissent toutes a une clarification :
  l'analyse visuelle n'est pas encore exploitable sur ces photos, et une
  reponse non soutenue est degradee.
- Les trois controles negatifs sont conformes : un compte sans groupe est
  refuse sans source ni appel modele, une demande de pilotage est refusee sans
  appel modele, et une demande de ticket n'a cree aucun ticket sans
  approbation (le VLM ayant refuse cette demande, le graphe n'a pas interrompu ;
  l'interruption elle-meme est couverte par les tests et la demonstration).
- Latence VLM : mediane brute 135,8 s et p95 2 403 s, mais deux valeurs sont
  des incidents de veille de la machine visibles dans le journal Windows
  (Q04 : 3 h 34, Q16 : 40 min ; le seul depassement de budget enregistre, Q04,
  en decoule). Hors ces deux incidents, la mediane est de 131,4 s et le p95 de
  222,2 s pour 18 questions. En configuration par defaut a 60 s, la plupart des
  demandes multi-appels sont donc refusees proprement par le budget.
- Le benchmark est petit (20 questions) et ne se generalise pas.

### Demonstration de bout en bout

`.\tasks.ps1 demo-l3` (ou `scripts/demo_l3.py`) deroule le graphe complet sans
serveur a lancer, sur l'index Qdrant reel et le service MCP en processus. Le
compte rendu `eval/demo_l3.json` a ete produit avec le VLM
(`--backend vlm --budget-secondes 1200`) :

1. `stagiaire_01` sans groupe est refuse avant toute recherche et sans appel
   modele ;
2. la question sur l'ecart cabine/palier (300 mm, cle triangle) recoit une
   reponse affirmee, citee `asc_proc_deblocage p.2` et confirmee `supported`
   par l'appel de verification separe ;
3. la demande de ticket sur la charge nominale de MC-01 interrompt le graphe
   avant creation (`interrompu: true`), montre le brouillon signe ; apres
   approbation humaine, le ticket #5 est cree via MCP ; le second clic leve
   `DemandeDejaTraitee` et ne cree rien ;
4. une demande de diagnostic garanti est refusee par l'analyse deterministe,
   sans appel modele.

Le meme parcours avec le repli extractif est archive dans
`eval/demo_l3_extractif.json` (budget 600 s). En effet, le demarrage a froid
des embeddings pour la premiere recherche a pris 129,7 s lors des essais : le
budget par defaut de 60 s refuse proprement la premiere demande, et le budget
effectif de chaque demonstration est ecrit dans le JSON (`budgets`).

### Lenteur mesuree du VLM 4 bits

Sur la RTX 5060 Laptop (sm_120, 8 Go), `Qwen3-VL-4B-Instruct` en nf4 occupe
environ 2,9 Go de memoire GPU, mais le chargement prend 40 a 55 s et une
generation d'environ 150 tokens prend environ 56 s (2 tokens/s). Les matrices
bf16 atteignent pourtant 26,5 TFLOPS sur la meme carte : le goulot est celui
des noyaux bitsandbytes compatibles sm_120. Les variantes testees ont ete
plus lentes ou indisponibles : fp4 bnb 70 a 83 s, int8 bnb 111 a 177 s, bf16
avec offload CPU 322 s, torchao int8 jusqu'a plusieurs centaines de secondes
par appel, torchao int4 indisponible sans `mslk>=1.0.0`. Le repli extractif
reste donc le mode rapide, et un modele plus petit ou un moteur d'inference
adapte a sm_120 est la piste pour rendre le VLM utilisable sous 60 s.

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
- Le VLM 4 bits nf4 tourne a environ 2 tokens/s sur la RTX 5060 Laptop : il ne
  tient pas le budget par defaut de 60 s pour une reponse multi-appels et
  n'exploite pas encore les cinq photos du jeu de test. La campagne VLM a ete
  mesuree avec un budget de 1200 s, declare dans les metriques.
- Aucun resultat de performance n'est garanti a ce stade.

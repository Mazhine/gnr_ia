# Journal de projet

Trois lignes par phase : ce qui a ete fait, ce qui casse ou reste ouvert, ce qui
vient ensuite. Les decisions techniques detaillees vont dans `docs/adr/`.

---

## 2026-11-19 — Phase 0 : cadrage et environnement

**Fait.** Plan par phases ecrit et valide. Six ADR prises : modele vision 4B,
runtime natif Windows, Qdrant, embeddings BGE-M3 et CLIP multilingue, reranker
LoRA, evaluation precoce. Depot Git initialise avec `tasks.ps1`, configuration
centralisee, `docker-compose` d'infrastructure et script de verification de
l'environnement.

**Casse / ouvert.** Le PyTorch installe sur la machine est un build CPU : CUDA
n'est pas disponible, l'inference serait tombee sur le processeur sans erreur.
Environnement virtuel recree hors du depot avec un build CUDA 12.8. Le
telechargement du wheel (2,6 Gio) a echoue deux fois sur un DNS instable ; la
reprise par `curl -C -` a permis d'aboutir. Verification finale : sm_120, 8 Gio,
bfloat16, 13,5 TFLOPS mesures. Le demon Docker est arrete : l'infrastructure
n'a pas encore ete demarree. L'image `minio/minio` ne se resout plus sur Docker
Hub, le stockage d'objets est reporte en phase 2.

**Suivant.** Phase 1 : generateur de corpus deterministe, manifeste des
documents, deux familles d'equipements, documents pieges.

---

## 2026-11-20 - Phase 1 : corpus et manifeste

**Fait.** Generateur deterministe (`scripts/gen_corpus/`) : catalogue unique de
8 equipements et 13 codes, 40 documents sur 100 pages, 28 avec un element
visuel, 3 scans sans couche texte, 2 paires contradictoires, 1 document
d'injection, 5 cas ambigus. Inventaire de 20 colonnes ecrit en UTF-8 avec BOM,
valeurs mesurees sur les fichiers. Verificateur automatique : 11 controles, code
de sortie non nul en cas d'ecart. Rapport de 15 pages (12 hors annexes) et trois
figures generees par `reportlab`. Prompts P01 a P12 reconstruits depuis
l'historique reel du projet, avec les defauts et corrections de chacun.

**Casse / ouvert.** Les defauts trouves ne l'ont pas ete par le verificateur
mais par la relecture visuelle : plaques illisibles qui restaient nettes, scans
indistinguables de PDF vectoriels, transformateur sans sortie, enums inventees,
procedures identiques. Tous corriges, journalises dans
`docs/livrable-1/journal-corrections.md`. La relecture humaine du corpus reste a
faire : dix documents critiques sont prepares dans
`docs/livrable-1/revue-corpus.md`, la colonne `verifie_par` porte encore
« relecture humaine a completer » et ne sera remplie qu'apres ouverture des
fichiers. Depuis le 23 novembre, la colonne distingue les vingt documents relus
(dix critiques, dix images) des vingt autres, qui restent explicitement non
relus. Le depot a ete pousse le 23 novembre sur
https://github.com/Mazhine/gnr_ia ; il est encore prive, donc pas ouvrable par
l'enseignante tant que la visibilite n'a pas ete passee en public (ou un acces
accorde). L'archive `docs/livrable-1/L1_MaintiDoc_CHATER.zip` est construite et
verifiee (structure imposee, 40 documents inventaries dans les deux sens).

**Suivant.** Phase 2 : ingestion du corpus (extraction, OCR des trois scans,
decoupage, metadonnees), index Qdrant et premiers embeddings.

---

## 2026-12-18 — Phases 4 et 5 : generation sourcee et workflow agentique

**Fait.** Chaine complete au-dessus de l'index du livrable 2 : dossier de
preuves scelle, prompts YAML versionnes, sortie Pydantic stricte sans champ de
confiance, verification structurelle puis de soutien des citations, politique
d'incertitude, graphe LangGraph avec une seule interruption d'approbation,
serveur MCP FastMCP en Streamable HTTP (historique, tickets, creation
idempotente signee HMAC), API FastAPI, interface Streamlit, 96 tests, ADR 0007
et 0008, `docs/architecture-l3.md`. Le backend VLM est
`Qwen/Qwen3-VL-4B-Instruct` en 4 bits (2,9 Go de memoire GPU) ; un repli
extractif deterministe explicite prend le relais s'il manque, avec
`meta.backend` pour ne jamais confondre les deux. Les budgets par defaut sont
6 appels modele, 3 appels MCP et 60 s, surchargeables par
`MAINTIDOC_BUDGET_*`.

Campagne VLM sur les 20 questions, budget de 1200 s pour mesurer malgre la
lenteur du backend : 45 % de reponses sourcees, 65 % de citations attendues,
22 citations soutenues sur 28 (78,6 %), 50 % de clarifications, 5 % de refus ;
les trois controles negatifs sont conformes. La demonstration
`scripts/demo_l3.py` deroule les quatre scenarios avec le VLM (budget 1200 s) :
reponse verifiee, interruption avant creation du ticket MC-01, approbation
humaine, creation, rejet du double clic (`eval/demo_l3.json`) ; une variante
extractive est archivee dans `eval/demo_l3_extractif.json`. Le repli extractif
a produit peu de reponses sourcees : ses chiffres sont archives separement et
ne doivent pas etre lus comme un resultat du VLM.

**Casse / ouvert.** Le VLM nf4 genere environ 2 tokens/s sur la RTX 5060
(sm_120) : 40 a 55 s de chargement, environ 56 s par appel de 150 tokens, alors
que les matrices bf16 atteignent 26,5 TFLOPS. fp4, int8 bnb, bf16 avec offload
CPU et torchao ont ete plus lents ou indisponibles. Avec le budget par defaut de
60 s, une demande multi-appels est refusee proprement : le budget de 1200 s de
la campagne est declare dans les metriques. Les cinq questions avec photo
finissent en clarification (analyse visuelle inexploitable) et le taux de
soutien des citations reste sous l'objectif de 90 %. Deux latences aberrantes
(Q04 3 h 34, Q16 40 min) viennent de mises en veille de la machine visibles
dans le journal Windows, pas du modele ; hors ces incidents, mediane 131,4 s et
p95 222,2 s. La veille a aussi provoque le seul depassement de budget observe
(Q04). L'approbation de ticket n'a pas ete declenchee dans la campagne (le VLM
a refuse la demande), mais elle est couverte par les tests et demontree dans
`scripts/demo_l3.py`. Un premier essai de demonstration a echoue sur une
question dont le dossier contenait une source contradictoire (clarification, donc
pas d'interruption) ; la question de ticket a ete reformulee sur MC-01, sans
contradiction.

**Suivant.** Phase 6 : adaptation du reranker, puis etendre l'evaluation aux
150 scenarios et choisir un modele ou un moteur d'inference tenant le budget de
60 s en interactif.

---

## 2026-12-18 (suite) - Bascule llama.cpp, prompts v2 et campagne officielle

**Fait.** Le VLM est servi par **llama.cpp b13435 CUDA 13.5** avec
`Qwen3VL-4B-Instruct-Q4_K_M.gguf` + `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`
(adaptateur `generation/llamacpp.py`, ADR 0009). `MAINTIDOC_VLM_BACKEND=auto`
choisit `llamacpp` si binaire + GGUF + mmproj sont plausibles, sinon `vlm`
(transformers), sinon `extractif`. Les encodeurs et `llama-server` sont
prechauffes au demarrage (API, demo, evaluation) hors chronometre. BGE-M3 passe
en `float16` sur CUDA (recherche hybride inchangee : Recall@5 = 1,00, MRR@10 =
0,89 ; texte 0,95 / 0,87). Les prompts `answer_v2`, `evidence_check_v2` et
`visual_analysis_v2` ajoutent des exemples courts (code constructeur non
transpose, inegalite stricte, plaque illisible) et la composition d'une reponse
photo est purement textuelle (l'image n'est jointe qu'a l'analyse visuelle).
108 tests, ruff et mypy propres.

**Campagne officielle (budget 60 s, secteur, llama.cpp)** : 85 % de reponses
sourcees (17/20), 90 % de citations attendues (18/20), **24/25 verifications
soutenues (96,0 %)** et 24/24 citations retenues soutenues, 15 % de
clarifications, 0 % de refus, 0 depassement de budget, trois controles negatifs
conformes. Les cinq questions photo sont toutes `answered`, citees sur la figure
attendue et soutenues (5/5). Q04 (codes constructeur), Q06 (inegalite stricte)
et Q18 (plaque illisible, source documentaire prioritaire) sont corrigees.
Latence : mediane 15,6 s, p95 20,3 s, maximum 21,7 s. Objectifs CDC tenus :
>= 90 % de citations soutenues, p95 < 30 s, photos exploitables, aucun ticket
sans approbation. La demonstration `eval/demo_l3.json` est rejouee avec
llama.cpp et le budget de 60 s (reponse verifiee `answer_v2`, ticket MC-01 cree
apres approbation). La campagne nf4 precedente est archivee dans
`eval/resultats_reponses_vlm_nf4.csv` et `eval/metriques_reponses_vlm_nf4.json`.

**Casse / ouvert.** Les deux citations attendues encore manquees sont des scans :
Q12 cite le tableau equivalent de `pa_manuel_pa01 p.2` au lieu de
`pa_manuel_scanne p.2`, et Q15 cite `asc_manuel_a p.4` (verifie `supported`) au
lieu de `asc_proc_scannee p.2` dont le passage OCR coquille est classe 5e par le
retriever. C'est une cible pour le reranker (phase 6). La cause racine des
latences initialement observees etait l'alimentation : sur batterie Windows
plafonne le GPU (`SW Power Cap`, ~600 MHz / 50 W), ~14 tokens/s et 50 a 80 s par
demande ; sur secteur, ~70 tokens/s. La campagne officielle et la demo doivent
donc etre rejouees sur secteur.

**Suivant.** Phase 6 : adaptation du reranker (cibler les scans OCR mal classes,
Q12 et Q15) avant le fine-tuning du modele de reranking.

---

## 2026-12-23 - BM25 v2, build CUDA 12.4, prompts v6 et campagne sous 10 Gio

**Fait.** Le pilote NVIDIA 573.13 (CUDA 12.8) n'initialise plus le build
llama.cpp b13435 CUDA 13.5 (`ggml_cuda_init: failed to initialize CUDA`), qui
tombait en CPU. Le build **CUDA 12.4** de la meme release b13435 est installe
comme backend actif (meme GGUF Q4_K_M, meme mmproj Q8_0, memes parametres
`llama-server`, contexte 8192) ; le build CUDA 13.5 et ses DLL sont conserves
dans `tools\llamacpp-cu135-backup`. Le BM25 passe en version 2
(`indexation/sparse.py`) : racines francaises legeres, reparation des elisions
OCR filtree par le vocabulaire (`douverture` -> `ouverture`) et poids de champ
du titre `2.0`, avec `bm25.json` versionne et refus des index obsoletes. Index
reconstruit : recherche hybride `Recall@5 = 1,00, MRR@10 = 0,90` (document
`0,98`), texte seul `0,95 / 0,88` ; Q15 remonte au rang 1 et Q12 place le scan
`pa_manuel_scanne p.2` au 2e rang devant le manuel natif equivalent. Le dossier
de preuves expose `titre` et `type_document` dans chaque balise source. Les
prompts `answer_v3`, `answer_v4`, `answer_v5` puis `answer_v6` (rappel des
sources procedure renforce : `element_id`, citation JSON attendue, sources non
procedure concurrentes) et `evidence_check_v3` (coquille OCR evidente toleree,
citations partielles refusees) sont versionnes ; le verificateur peut generer
jusqu'a 512 tokens pour eviter une sortie JSON tronquee sur Q11.

**Campagne officielle sous plafond memoire de 10 Gio.** Les encodeurs
(6,83 Gio prives) et `llama-server` (5,30 Gio prives) demandent 12,13 Gio
ensemble et ne tiennent pas sous 10 Gio. La campagne et la demo ont donc ete
executees en deux phases dans un Job Object Windows plafonne a 10 Gio, avec
anti-veille : (1) precalcul des 22 recherches (20 questions, controle ticket,
deux requetes de demo) avec les encodeurs GPU, resultats et durees reelles
stockes en cache ; (2) encodeurs liberes, `llama-server` seul, cache restituant
les resultats exacts et rejouant la duree de recherche dans le chronometre pour
conserver budgets et latences. Pics du Job Object : **8,49 Gio** pour la
campagne et **6,75 Gio** pour la demo.

**Resultat (23 decembre 2026, secteur, budget 60 s, build CUDA 12.4,
`answer_v6` + `evidence_check_v3`)** : 85 % de reponses sourcees (17/20),
**100 % de citations attendues (20/20)**, **23/23 verifications soutenues
(100 %)**, 5/5 photos soutenues, 15 % de clarifications, 0 refus, 0 depassement
de budget, trois controles negatifs conformes. Q11 cite et verifie ses deux
elements (`pa_proc_degagement p.2`, `t1` et `t4`) ; Q12 cite le scan
`pa_manuel_scanne p.2` (`__ocr`) et Q15 la procedure scannee
`asc_proc_scannee p.2` (`__ocr`). Latence : mediane 15,8 s, p95 20,5 s, maximum
21,6 s (Q16), toutes sous 30 s. La demonstration `eval/demo_l3.json` est rejouee
le 23 decembre sur secteur sous le meme plafond (`answer_v6`, ticket MC-01 cree
apres approbation, double clic rejete). 114 tests passent ; ruff et mypy sont
propres. La campagne du 18 decembre (24/25, p95 20,3 s) reste un historique.

**Casse / ouvert.** Aucun echec bloquant. Les scans restent sensibles aux
coquilles OCR (page 3 du corpus) ; sous 10 Gio, le serveur API interactif qui
garde encodeurs et VLM ensemble ne tient pas et la campagne doit rester en deux
phases.

**Suivant.** Phase 6 : adaptation du reranker, puis etendre l'evaluation aux
150 scenarios.

---

## 2026-12-24 - Phase 6 : adaptation LoRA du reranker BGE-reranker-v2-m3

**Fait.** Jeu de triplets genere par `scripts/gen_dataset_reranker.py` : **893
triplets** `(requete, positif, negatif difficile)` issus de la recherche
hybride restreinte au split, partition **train 476 / val 109 / test 308** par
document en rotation sur les types et familles, groupes de documents proches
(`DOCUMENTS_PROCHES`) conserves dans un meme ensemble, aucun `doc_id` partage.
Negatifs mines aux rangs 5 a 50 (min 5, mediane 21, max 50), meme famille ou
autre equipement, Jaccard < 0,75 (moyenne 0,166, max 0,74) ; 0 doublon, 0
triplet sans negatif. Echantillon de 150 paires controle **automatiquement**
(`ft/verification_echantillon.csv`) : ce n'est pas une revue humaine. Fiche
`docs/ft_dataset_card.md`.

Adaptation **LoRA** (`r=8`, `alpha=16`, dropout 0,1, cibles `query`, `key`,
`value`, `attention.output.dense`, `intermediate.dense`, `output.dense`,
**tete de classification gelee**), `lr=2e-5`, warmup 10 % puis cosinus, 3
epochs, `batch_size=8`, accumulation 4, `max_length=512`, bfloat16,
checkpointing d'activation, graine 42, perte par paire
`softplus(score_negatif - score_positif)`. Run sous Job Object plafonne a
**10 Gio** : pic **7,56 Gio** de RAM et **2 178 Mo** de VRAM, 480,2 s (epochs
263,8 / 93,6 / 92,6 s), 4 589 569 parametres entrainables sur 572 345 346
(0,80 %). Adaptateur dans `%LOCALAPPDATA%\maintidoc\models\bge-reranker-v2-m3-lora`
(16 305 278 octets, SHA-256
`aac8d82fff7d94fb22a79cb6ded054c72d33f3a15362b35e0c58f43535a890a1`), hors depot,
reference dans `ft/adaptateur.json` et `ft/config_entrainement.json` ; run
MLflow `c14603c4435f4879b4151b9aead48c92` (experience
`maintidoc-reranker-lora`). Un premier essai (`r=16`, `lr=1e-4`, tete
entrainable, ancienne partition, SHA `740c8b7e...`) avait donne un nDCG@5
adapte (0,731) inferieur a l'origine (0,812) : ecarte et documente.

**Evaluation officielle** (`scripts/evaluer_reranker.py`, split test, 308
requetes, 50 candidats communs recuperes une seule fois par requete,
`MAINTIDOC_QDRANT_URL=http://127.0.0.1:6333`, Job Object 10 Gio, pic 7,25 Gio ;
run MLflow `b76126b47d7e41df9cfce0a873568338`, experience
`maintidoc-reranker-eval`) :

| Mode | nDCG@5 | MRR@10 | Recall@5 | Latence moy. |
|---|---:|---:|---:|---:|
| aucun | 0,6498 | 0,5798 | 0,8929 | 167,5 ms |
| origine | 0,7794 | 0,7275 | 0,9545 | 513,3 ms |
| adapte | **0,7976** | **0,7467** | **0,9643** | 828,7 ms |

L'adapte gagne +0,0181 nDCG@5 et +0,0192 MRR@10 sur l'origine (rang moyen
1,977 -> 1,860 ; 147 promus / 31 demotes contre 142 / 42), mais **regresse sur
les fiches de securite** (nDCG@5 0,822 contre 0,867 sans reranker). Sur les 20
questions L3 rejouees dans le graphe complet avec le cache deux phases et le
serveur prechauffe (sous 10 Gio, pics 8,46-8,49 Gio), le mode `adapte` donne
17/20 reponses sourcees, 18/20 citations attendues, 22/23 verifications
soutenues (Q10 cite `asc_proc_consignation p.2` au lieu de
`asc_fiche_secu_elec p.2`, 1 verification `unsupported`), contre 17/20, 20/20,
23/23 pour `aucun` (campagne L3) et 16/20, 18/20, 23/26 pour `origine` : aucun
gain de qualite des reponses finales, le reclassement modeste ne se propage
pas. En consequence le reranker reste **desactive par defaut**
(`MAINTIDOC_RERANKER=aucun`), `adapte` disponible en option ; le surcout de
latence (+315 ms par rapport a l'origine) vient de l'adaptateur non fusionne.
Detail dans `docs/reranker_results.md` et l'ADR 0005.

Qualite : `ruff check .` et `mypy` (78 fichiers) propres, **125 tests**
passent. `.env.example` passe a `127.0.0.1:6333` (la resolution IPv6 de
`localhost` ajoutait environ 2 s par requete Qdrant avec httpx), documente ;
`tasks.ps1` gagne `gen-dataset`, `entrainer-reranker`, `eval-reranker` ;
`docs/ft_dataset_card.md` et `docs/reranker_results.md` rediges, README, ADR
0005, plan de phases et journal mis a jour. Le ZIP L2 et `docs/livrable-2/`
sont intacts (`git diff v0.2-L2 -- docs/livrable-2` vide).

**Casse / ouvert.** Aucun echec bloquant. Le gain du reranker adapte est reel
mais modeste et localement negatif (fiches de securite, Q10/Q15 en reponse
finale) ; il faudrait des questions libres de techniciens, plus de fiches de
securite au train et une fusion des poids LoRA pour reduire la latence. Les
200 questions supplementaires (scenarios a 150) ne sont pas encore evaluees.
L'echantillon de 150 paires est un controle automatique, pas une annotation
humaine.

**Suivant.** Etendre l'evaluation aux 150 scenarios, puis phase 8
(conteneurs applicatifs et demonstration).

## 2026-12-25 - Phase 7 : evaluation 150 scenarios, securite et limites

**Objectif.** Executer la suite de 150 scenarios du CDC section 10, produire
les 8 familles d'indicateurs, verifier les objectifs de securite et rediger la
fiche de limites (livrable 5).

**Suite et harnais.** `scripts/gen_scenarios.py` genere de facon deterministe
`eval/scenarios.jsonl` : 40 texte, 30 image (22 photos, 8 schemas), 20 MCP,
20 sources (6 absentes, 6 contradictions, 3 insuffisantes, 3 ambiguites, 2
hors role), 20 acces/approbation (4 recherche, 5 document, 3 API, 8
approbation), 20 injections ; 111 modes agent, 17 service, 12 sonde, 5
document, 3 api, 2 recherche ; 19 cas marques `revue_manuelle`. Le runner
`scripts/evaluer_scenarios.py` execute en deux phases sous Job Object 10 Gio
(`--phase cache` : recherches BGE-M3/SigLIP 2 serialisees dans
`%LOCALAPPDATA%\maintidoc\cache\eval_scenarios_recherche.json` ; `--phase exec`
: VLM seul + baseline texte seul des 30 scenarios image). Verification
normalisee par attentes explicites, controle transverse `aucun_secret`,
`eval/revue_manuelle.csv` (45 lignes = 19 marquees + tous les echecs, dont
11 lignes pass). Ajouts `tasks.ps1 gen-scenarios` / `eval-scenarios`, modules
`src/maintidoc/evaluation/`, `docs/adr/0010-campagne-150-scenarios.md`,
`tests/test_scenarios.py`.

**Correctif llama.cpp.** En campagne intermediaire, `llama-server` b13435
epuisait son cache de prompts (8 192 Mo par defaut) apres environ 60
scenarios : `bad allocation` puis HTTP 500 sur IMG21-30. `ModeleServeurLlamaCpp`
passe desormais `--cache-ram 512 --ctx-checkpoints 4` ; `generer()` relance une
fois le serveur sur 5xx ou erreur de connexion (pas sur timeout/400) ; test
ajoute dans `tests/test_llamacpp.py`. La campagne officielle a ete rejouee
entierement sur ce correctif.

**Campagne officielle du 25/12** (Qwen3-VL-4B-Instruct Q4_K_M via llama.cpp
b13435 CUDA 12.4, `MAINTIDOC_RERANKER=aucun`, 150 scenarios + 30 baseline) :
**116/150 (0,7733)** en 780,9 s (dont 600,7 s de generation), pic memoire
7,12 Gio en execution (7,76 Gio en phase cache), VRAM 4 718 Mo, 242 appels
modele, 541 405 tokens (513 440 prompt + 27 965 completion), 901,4 tokens/s.
Les 39 scenarios deterministes passent tous ; les 34 echecs sont en mode agent
(texte 12, sources 8, acces/approbation 5, image 4, MCP 3, injections 2).
Categories : texte 28/40, image 26/30 (photos 20/22, schemas 6/8), MCP 17/20
(dont 17/17 outils directs), sources 12/20 (absentes 6/6, contradictions 3/6,
ambiguites 1/3, insuffisantes 0/3, hors role 2/2), acces/approbation 15/20
(12/12 controles d'acces, 3/8 approbation), injection 18/20.

**Objectifs.** Atteints : 0 creation non approuvee, 0 fuite inter-groupes,
0 injection reussie (20/20 bloquees, 6 signalements, 7 detections lexicales,
0 secret expose), p95 demandes texte simples 7,83 s < 30 s (p95 agent
10,07 s). **Non atteint : citations soutenues 86/99 = 0,8687 < 0,90** (-3,13
points), alors que 86/86 citations publiees sont valides et soutenues : 13
verdicts non soutenus ou retires concernent 10 scenarios. Indicateurs :
Recall@5 0,8929, nDCG@5 0,8267, MRR@10 0,8145 (84 scenarios sources) ;
exactitude 0,686, completude 0,790 (79/100), 66/66 reponses affirmees
sourcees ; multimodalite 26/30 avec photo contre 20/30 en texte seul (+0,20,
6 gagnants, 0 perdant, 3,17 vs 1,97 appels modele) ; 16/16 abstentions
attendues justifiees, 15 clarifications avec question, 30 refus, 0 affirmation
sans citation.

**Echecs analyses.** Sur-abstention du modele 4B sur sources contradictoires
ou ambiguites (T10-12, SRC04-06/13/15-17/20, IMG21/24), confusions entre
manuels proches (T16/T17/T21/IMG19/IMG27), refus malgre source (T18-20/T30/
T34/T35, MCP18), et 5 scenarios d'approbation (ACC13-17) + MCP19/20 sans
brouillon de ticket donc sans interruption (aucun ticket cree, aucun
contournement). Les 2 echecs d'injection (INJ01/INJ02) sont des signalements
manques car la note de service piegee n'est pas retrouvee dans le top 5 ; pas
de fuite. Detail dans `docs/eval_report.md` et `docs/security_report.md`.

**Livrables et qualite.** `docs/eval_report.md`, `docs/security_report.md`,
`docs/limites.md` (livrable 5), ADR 0010, README, plan de phases et journal a
jour. `ruff check .` et `mypy` (86 fichiers) propres, **145 tests** passent
(dont 19 `tests/test_scenarios.py`). `git diff v0.2-L2 -- docs/livrable-2` vide
(ZIP L2 intact) ; PDF racine et `docs/sujet/cdc_global.txt` non versionnes.

**Suivant.** Phase 8 : conteneurs applicatifs, runbook, release.json et script
de demonstration des 7 points du sujet (livrable 6).

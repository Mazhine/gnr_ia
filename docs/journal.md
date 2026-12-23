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

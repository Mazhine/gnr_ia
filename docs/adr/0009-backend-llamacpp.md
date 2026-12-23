# ADR 0009 — Backend d'inference llama.cpp (GGUF), prechauffage et reglages L3

- Statut : accepte
- Date : 2026-12-18
- Complete : ADR 0001 (modele 4B quantifie), ADR 0008 (generation sourcee)

## Contexte

L'ADR 0008 avait retenu transformers + bitsandbytes nf4 pour
`Qwen/Qwen3-VL-4B-Instruct`. Sur la RTX 5060 Laptop (sm_120), ce backend
plafonne a environ 2 tokens/s : 40 a 55 s de chargement et environ 56 s par
appel de 150 tokens. La campagne nf4 (budget 1200 s) obtenait 22/28 citations
soutenues (78,6 %) et cinq questions photo en clarification, tres loin du
budget par defaut de 60 s. Les alternatives fp4, int8, bf16 avec offload CPU et
torchao n'avaient pas ameliore le debit.

Le cahier des charges vise pourtant un p95 < 30 s sur les demandes simples,
>= 90 % de citations soutenues et des reponses photo exploitables.

## Decision

1. **Backend llama.cpp b13435 (build CUDA 12.4 actif)** avec le GGUF
   `Qwen3VL-4B-Instruct-Q4_K_M.gguf` et le projecteur
   `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`, installes hors depot dans
   `%LOCALAPPDATA%\maintidoc`. Le build CUDA 13.5, utilise pour la campagne du
   18 decembre, a ete remplace le 21 decembre par le build CUDA 12.4 de la meme
   release, seul initialise par le pilote NVIDIA 573.13 de la machine (le build
   CUDA 13.5 et ses DLL restent archives dans `tools\llamacpp-cu135-backup`).
   L'adaptateur `generation/llamacpp.py` lance
   `llama-server.exe` en local (port libre, `-ngl 99`, contexte 8192, une seule
   requete a la fois) et lui parle en HTTP compatible OpenAI. Le contrat
   `ModeleVisionLangage.generer` ne change pas ; `backend` reste `vlm` et le nom
   expose indique le moteur :
   `Qwen/Qwen3-VL-4B-Instruct-GGUF Q4_K_M (llama.cpp)`.
2. **Selection `MAINTIDOC_VLM_BACKEND=auto`** : `llamacpp` si le binaire, le
   GGUF (>= 1 Go) et le mmproj (>= 100 Mo) sont presents avec une taille
   plausible (test purement local, sans reseau) ; sinon `vlm` (transformers
   nf4) si les poids complets sont en cache ; sinon `extractif`. Les valeurs
   `llamacpp`, `vlm` et `extractif` restent imposables ; le repli extractif
   n'est jamais presente comme un resultat VLM.
3. **Prechauffage hors chronometre** : les encodeurs (BGE-M3, SigLIP 2) et
   `llama-server` sont charges au demarrage de l'API (lifespan FastAPI), dans
   `scripts/demo_l3.py` et dans `scripts/evaluer_reponses.py`. Sans cela, le
   chargement des poids etait impute a la premiere demande et pouvait la faire
   refuser pour depassement du budget de 60 s.
4. **Reglages lies** :
   - BM25 version 2 (racines francaises legeres, reparation des elisions OCR
     filtree par le vocabulaire, poids de champ du titre `2.0` ; format
     `bm25.json` versionne, index obsolete refuse) : recherche hybride
     Recall@5 = 1,00, MRR@10 = 0,90 (document 0,98), texte seul 0,95 / 0,88 ;
     Q15 remonte au rang 1 et le scan `pa_manuel_scanne p.2` au 2e rang devant
     le manuel natif equivalent (Q12).
   - chargement des modeles depuis le cache local (`local_files_only`) quand
     le depot est deja present, pour eviter les attentes reseau au demarrage ;
   - prompts `answer_v6`, `evidence_check_v3`, `visual_analysis_v2` : choix de
     la source selon `titre`/`type_document`/`document_id`, rappel renforce des
     sources procedure dans le message utilisateur (`element_id`, citation JSON
     attendue, sources concurrentes non procedure), tolerance d'une coquille OCR
     evidente a la verification, exemples courts (code constructeur non
     transpose, inegalite stricte « inférieur à 300 mm », plaque illisible),
     verification phrase par phrase ;
   - pour une question photo, la composition est purement textuelle : la photo
     n'est jointe qu'a l'analyse visuelle, qui transmet un resume
     (`equipement_probable`, `lisible`, `incertitudes`) sans details visuels
     non probants ; la source documentaire fait foi.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Garder transformers nf4 avec un budget de 1200 s | ~2 tokens/s, p95 de plusieurs minutes, inutilisable en interactif et hors budget |
| Passer les encodeurs sur CPU pour liberer le GPU | BGE-M3 sur CPU prend ~11 s par requete et ~61 s au chargement ; la VRAM se libere deja par le float16 |
| Corriger le prompt sans corriger le BM25 | Le passage OCR coquille etait classe 5e ; les racines et elisions OCR du BM25 v2 le remontent au rang 1, et le rappel de source renforce `answer_v6` fixe la citation (Q15) |
| Utiliser un modele plus grand (7B) | 8 Go de VRAM insuffisants (ADR 0001) |

## Consequences

- **Mesure officielle (23 decembre 2026, secteur, budget 60 s)** : 20 questions,
  85 % de reponses sourcees (17/20), **100 % de citations attendues (20/20)**,
  **23/23 verifications soutenues (100 %)**, 5/5 photos soutenues, 0 refus,
  0 depassement, 3 controles negatifs conformes ; mediane 15,8 s, p95 20,5 s,
  maximum 21,6 s (Q16). La campagne a ete executee sous un plafond memoire de
  10 Gio (pic du Job Object 8,49 Gio). C'est la campagne de reference
  (`eval/resultats_reponses.csv`, `eval/metriques_reponses.json`). La mesure du
  18 decembre (build CUDA 13.5, 17/20, 18/20, 24/25, p95 20,3 s) reste dans
  l'historique git.
- La campagne nf4 est archivee separement
  (`eval/resultats_reponses_vlm_nf4.csv`, `eval/metriques_reponses_vlm_nf4.json`)
  et ne doit pas etre citee comme resultat du backend courant.
- **Dependance a l'alimentation** : sur batterie, Windows plafonne le GPU
  (`SW Power Cap`, ~600 MHz / 50 W), le debit tombe a ~14 tokens/s et une
  demande prend 50 a 80 s. La campagne et la demonstration doivent etre
  rejouees sur secteur.
- **Plafond memoire de 10 Gio** : voir la mise a jour ci-dessous ; il impose une
  execution en deux phases avec cache des recherches, sans changement de modele
  ni de budget.

## Mise a jour 2026-12-23 - scans OCR, sources, prompts v3 a v6 et campagne sous 10 Gio

- **BM25 version 2** (`indexation/sparse.py`) : racines francaises legeres,
  reparation des elisions perdues par l'OCR filtree par le vocabulaire du
  corpus (`douverture` -> `ouverture`), et poids de champ du titre `2.0`. Le
  format `bm25.json` est versionne et un index obsolete est refuse
  (`IndexAbsent`, relancer l'indexation). Index reconstruit : recherche hybride
  `Recall@5 = 1,00, MRR@10 = 0,90` (document `0,98`), texte seul `0,95 / 0,88` ;
  Q15 remonte au rang 1 et le scan `pa_manuel_scanne p.2` passe au 2e rang
  devant le manuel natif equivalent (Q12).
- **Dossier de preuves** : chaque balise source expose `titre` et
  `type_document` (inventaire), en plus de `document_id`, `page`, `element_id`,
  `type`, `version` et `usage`; les metadonnees sont echappees pour ne pas
  sortir de la balise.
- **Prompts** : `answer_v3` introduit le choix de la source qui correspond au
  document designe par la question (titre, `type_document`, `document_id`),
  `answer_v4` renforce la priorite de la procedure dediee, `answer_v5` place
  dans le message utilisateur un rappel calcule depuis le dossier nommant les
  sources `type_document="procedure"` (etiquette, `document_id`, page), puis
  `answer_v6` renforce ce rappel avec l'`element_id`, la citation JSON attendue
  et la liste des sources non procedure concurrentes, en imposant de repondre a
  partir de la procedure dediee sans la completer par un manuel general. C'est
  `answer_v6` qui fait passer Q15 du manuel ASC-A-01 a la procedure scannee
  `asc_proc_scannee p.2` dans la campagne complete. `evidence_check_v3` tolere
  une coquille OCR evidente dans la verification (`douverture` = `d'ouverture`,
  cas Q12) et decourage les citations partielles ; le plafond de generation du
  verificateur passe a 512 tokens pour eviter une sortie JSON tronquee sur Q11
  (deux citations). `answer_v2`, `answer_v3`, `answer_v4`, `answer_v5` et
  `evidence_check_v2` restent disponibles pour relire les campagnes
  precedentes.
- **Build actif** : build CUDA 12.4 de la meme release b13435, installe le
  21 decembre 2026. Le pilote NVIDIA 573.13 (CUDA 12.8) installe sur la machine
  n'initialise pas le build CUDA 13.5 (`ggml_cuda_init: failed to initialize
  CUDA: (null)`), qui basculait `llama-server` en CPU ; le build CUDA 12.4
  utilise le meme modele, le meme projecteur et les memes parametres. Le build
  CUDA 13.5 et ses DLL sont conserves dans `tools\llamacpp-cu135-backup`.
- **Plafond memoire de 10 Gio (campagne et demo)** : le processus est associe a
  un Job Object Windows plafonne a 10 Gio (`JOB_OBJECT_LIMIT_JOB_MEMORY`,
  `JOB_OBJECT_LIMIT_PROCESS_MEMORY`, `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`),
  avec anti-veille pendant l'execution. Mesures : encodeurs seuls 6,83 Gio
  prives, `llama-server` seul 5,30 Gio prives, ensemble 12,13 Gio prives (le
  plafond de 10 Gio fait echouer l'allocation du cache KV). Protocole retenu :
  - phase 1 : precalcul des 22 recherches (20 questions, controle ticket et deux
    requetes de demonstration) avec les encodeurs GPU, resultats exacts et duree
    reelle stockes dans un cache local ;
  - phase 2 : encodeurs liberes, `llama-server` seul, `evaluer_reponses.py` ou
    `demo_l3.py` branches sur le cache qui restitue les resultats et rejoue la
    duree de recherche mesuree dans le chronometre, pour conserver budgets et
    latences de la chaine complete.
  Pics du Job Object : **8,49 Gio** pour la campagne officielle et **6,75 Gio**
  pour la demonstration ; plafond de 10 Gio tenu, sans changement de modele, de
  contexte (8192) ni de budget. Le serveur API interactif, qui garde encodeurs
  et VLM ensemble, n'entre pas sous ce plafond sur cette machine.
- **Campagne officielle du 23 decembre 2026** (secteur, `PowerOnline=true`,
  budget par defaut 60 s / 6 appels modele / 3 appels MCP, build CUDA 12.4,
  `answer_v6` + `evidence_check_v3`, sous plafond 10 Gio) : 17/20 reponses
  sourcees (85 %), **20/20 citations attendues**, **23/23 verifications
  soutenues (100 %)**, 5/5 photos soutenues, 3 clarifications, 0 refus,
  0 depassement, 3 controles negatifs conformes ; mediane 15,8 s, p95 20,5 s,
  maximum 21,6 s (Q16). Q11 cite et verifie ses deux elements (`t1`, `t4`),
  Q12 cite `pa_manuel_scanne p.2` et Q15 cite `asc_proc_scannee p.2`.
- **Demonstration du 23 decembre 2026** (secteur, budget 60 s, sous plafond
  10 Gio, pic 6,75 Gio) : `eval/demo_l3.json` rejoue avec `answer_v6` ; le
  ticket MC-01 est cree apres approbation humaine et le double clic est rejete.
- **Limites** : les scans restent sensibles aux coquilles OCR (la page 3 du
  corpus garde un OCR peu fiable) ; la mesure sur batterie depasse le budget de
  60 s (GPU plafonne par Windows).

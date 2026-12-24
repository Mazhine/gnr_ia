# Adaptation du reranker — resultats (phase 6)

Comparaison, sur le meme jeu de test et le meme index, de trois modes de
recherche :

- **aucun** : fusion RRF dense BGE-M3 + BM25 v2 (+ listes image en hybride),
  sans reranker ;
- **origine** : `BAAI/bge-reranker-v2-m3` non adapte reclasse les 50 premiers
  candidats de la fusion ;
- **adapte** : la meme base + l'adaptateur LoRA entraine en phase 6
  (`%LOCALAPPDATA%\maintidoc\models\bge-reranker-v2-m3-lora`).

## Protocole

- Split **test** de `ft/triples.jsonl` : 308 questions, 11 documents, aucun
  document partage avec train ou validation (voir `docs/ft_dataset_card.md`).
- Les 50 candidats de la fusion sont recuperes **une seule fois par question**
  (configuration `texte`, `limite=50`), puis le meme classement est soumis aux
  trois modes. L'ecart mesure donc le seul reclassement.
- Metriques principales : **nDCG@5** et **MRR@10** au niveau de l'element
  positif exact ; secondaires : Recall@5, nDCG@10, top-1, et controle au niveau
  document+page (`nDCG@5 page`, `MRR@10 page`).
- Latence moyenne par requete : recuperation pour `aucun` ; recuperation +
  reclassement des 50 passages pour les deux autres modes. Mesure en serie,
  hors chargement initial des modeles.
- Execution sous plafond memoire Windows de **10 Gio** (Job Object) ; BGE-M3 et
  le vision sont liberes avant de charger le cross-encoder. Pic mesure :
  **7,25 Gio**.
- Sorties brutes : `eval/resultats_reranker.csv` (924 lignes de resultats,
  3 modes x 308 requetes) et
  `eval/metriques_reranker.json`. Run MLflow :
  `b76126b47d7e41df9cfce0a873568338` (experience `maintidoc-reranker-eval`).
- Commande : `MAINTIDOC_QDRANT_URL=http://127.0.0.1:6333 python -X utf8 -m scripts.evaluer_reranker`
  (l'URL en `127.0.0.1` evite environ 2 s par requete Qdrant dues a la
  resolution IPv6 de `localhost` avec httpx).

## Resultats globaux (308 requetes, split test)

| Mode | nDCG@5 | MRR@10 | Recall@5 | nDCG@10 | Top-1 | nDCG@5 page | MRR@10 page | Rang moyen | Latence moyenne |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| aucun | 0,6498 | 0,5798 | 0,8929 | 0,6761 | 0,3766 | 0,6086 | 0,6373 | 2,607 | 167,5 ms |
| origine | 0,7794 | 0,7275 | 0,9545 | 0,7939 | 0,5812 | 0,7735 | 0,8379 | 1,977 | 513,3 ms |
| **adapte** | **0,7976** | **0,7467** | **0,9643** | **0,8087** | **0,6006** | **0,7810** | **0,8454** | **1,860** | 828,7 ms |

Variations (points de metrique) :

| Comparaison | Delta nDCG@5 | Delta MRR@10 | Delta Recall@5 | Delta Top-1 | Delta latence |
|---|---:|---:|---:|---:|---:|
| adapte vs aucun | +0,1477 | +0,1669 | +0,0714 | +0,2240 | +661,2 ms |
| origine vs aucun | +0,1296 | +0,1477 | +0,0617 | +0,2046 | +345,9 ms |
| adapte vs origine | +0,0181 | +0,0192 | +0,0097 | +0,0195 | +315,3 ms |

Le reranker apporte l'essentiel du gain sur la fusion RRF (nDCG@5 +0,130 pour
l'origine, +0,148 pour l'adapte). L'adaptateur LoRA ajoute un gain **reel mais
modeste** par rapport au modele d'origine : +0,018 nDCG@5, +0,019 MRR@10,
+0,020 top-1, +0,010 Recall@5. L'ordre des elements positifs s'ameliore
(147 promus / 31 demotes pour l'adapte, contre 142 / 42 pour l'origine) et le
rang moyen passe de 1,977 a 1,860. La progression au niveau page est plus
faible (+0,007 nDCG@5 page, +0,008 MRR@10 page) : le gain porte surtout sur le
choix du bon element dans une page deja identifiee.

Le surcout de l'adaptateur est une latence moyenne de 828,7 ms contre 513,3 ms
pour l'origine (+315 ms, soit environ 61 %), car l'adaptateur PEFT n'est pas
fusionne dans les poids de base a l'inference. Aucune fusion `merge_and_unload`
n'est integree a ce stade ; c'est une optimisation possible.

## Par type de document (nDCG@5 / MRR@10)

| Type (n) | aucun | origine | adapte |
|---|---:|---:|---:|
| codes_alarme (14) | 0,6743 / 0,5988 | 0,6922 / 0,5881 | **0,7046 / 0,6036** |
| fiche_securite (40) | **0,8670 / 0,8292** | 0,7982 / 0,7383 | 0,8221 / 0,7823 |
| historique (28) | 0,7594 / 0,7500 | 0,8533 / 0,8036 | **0,8797 / 0,8393** |
| manuel (190) | 0,5945 / 0,5162 | 0,7638 / 0,7161 | **0,7779 / 0,7269** |
| procedure (36) | 0,6056 / 0,4986 | 0,8178 / 0,7706 | **0,8464 / 0,7949** |

Lecture honnete : l'adapte est le meilleur mode sur quatre types sur cinq et
ameliore l'origine partout, mais **reste en retrait de la fusion sans
reranker sur les fiches de securite** (nDCG@5 0,822 contre 0,867 ; MRR@10 0,782
contre 0,829), un peu comme l'origine. Ce type est peu represente au train
(2 fiches portes) alors que le test contient les 2 fiches ASC, et leurs
passages se ressemblent fortement entre eux ; le cross-encoder a
tendance a remonter des fiches concurrentes. C'est un point a surveiller avant
d'activer le reranker en production : le gain global ne doit pas masquer cette
regression locale.

## Par famille d'equipements

| Famille (n) | Mode | nDCG@5 | MRR@10 |
|---|---|---:|---:|
| ascenseurs (76) | aucun | 0,8025 | 0,7654 |
| | origine | 0,8397 | 0,7899 |
| | adapte | **0,8620** | **0,8262** |
| portes (232) | aucun | 0,5998 | 0,5190 |
| | origine | 0,7597 | 0,7071 |
| | adapte | **0,7765** | **0,7206** |

Le test est desequilibre en volume (76 ascenseurs, 232 portes) mais les deux
familles progressent dans le meme ordre : aucun < origine < adapte.

## Entrainement (rappel)

- Jeu : 893 triplets (train 476, val 109, test 308), partition par document.
- LoRA `r=8`, `alpha=16`, `dropout=0,1`, projections d'attention et couches
  denses ; tete de classification gelee ; `lr=2e-5`, warmup 10 % puis cosinus,
  3 epochs, `batch_size=8`, accumulation 4, `max_length=512`, bfloat16,
  checkpointing d'activation, graine 42. Selection sur la perte de validation
  (meilleur epoch : 3).
- Validation (paires minees) a l'epoch 3 : perte 0,0657, exactitude 0,9817,
  nDCG@5 0,9932, MRR@10 0,9908. Ces chiffres portent sur des paires
  positives/negatives minees et un ensemble de validation reduit (109
  questions, sans fiches de securite, historique ni codes d'alarme) : ils
  servent a choisir l'epoch, pas de resultat de generalisation.
- Cout : 480,2 s d'entrainement, pic RAM 7,56 Gio, pic VRAM 2 178 Mo ;
  4 589 569 parametres entrainables sur 572 345 346 (0,80 %). Adaptateur :
  16 305 278 octets, SHA-256
  `aac8d82fff7d94fb22a79cb6ded054c72d33f3a15362b35e0c58f43535a890a1`
  (`ft/adaptateur.json`, run MLflow `c14603c4435f4879b4151b9aead48c92`).
- Un premier essai (`r=16`, `lr=1e-4`, tete entrainable, ancienne partition,
  adaptateur `740c8b7e...`) avait donne un nDCG@5 adapte de 0,731 contre 0,812
  pour l'origine : il est ecarte et documente comme essai negatif. Le reglage
  conservateur (lr plus bas, tete gelee) et la partition revisee corrigent
  cette suradaptation.

## Qualite des reponses finales (echantillon)

Un echantillon de controle rejoue les 20 questions du jeu L3 a travers le
graphe complet (recherche hybride precalculee avec le reranker choisi, meme
cache en deux phases sous 10 Gio, `llama.cpp` CUDA 12.4, `answer_v6`,
`evidence_check_v3`, budget 60 s), sans ecraser la campagne officielle L3
(`eval/metriques_reponses.json`, mode `aucun`). Les sorties sont
`eval/resultats_reponses_reranker_origine.csv` /
`eval/metriques_reponses_reranker_origine.json` et
`eval/resultats_reponses_reranker_adapte.csv` /
`eval/metriques_reponses_reranker_adapte.json`.

| Mode | Reponses sourcees | Citation attendue | Clarifications | Verifications soutenues | Appels modele moy. | Depassements budget | Latence mediane | p95 | Pic RAM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| aucun (campagne L3) | 17/20 (0,85) | 20/20 (1,00) | 3 (0,15) | 23/23 | 2,40 | 0 | 15,8 s | 20,5 s | 7,4 Gio |
| origine | 16/20 (0,80) | 18/20 (0,90) | 4 (0,20) | 23/26 | 2,55 | 0 | 5,99 s | 11,79 s | 8,49 Gio |
| **adapte** | 17/20 (0,85) | 18/20 (0,90) | 3 (0,15) | 22/23 | 2,40 | 0 | 6,34 s | 10,74 s | 8,46 Gio |

Trois controles negatifs conformes dans les deux cas (compte sans groupe
refuse, demande de pilotage refusee, demande de ticket en attente
d'approbation sans ticket cree).

Les latences absolues de la campagne L3 officielle ne sont pas comparables a
celles des deux rejeux : la campagne L3 a ete mesuree dans son dispositif
memorise complet, alors que les rejeux utilisent un serveur prechauffe et des
recherches deja calculees. Entre `origine` et `adapte`, mesures dans les memes
conditions, l'ecart de 0,35 s est dans le bruit d'echantillonnage (p95
d'ailleurs plus bas pour l'adapte). Le cout du reranker a l'inference est le
meme pour les deux : environ 0,5 s de plus qu'une recherche sans reranker pour
50 candidats.

Lecture honnete : **sur les 20 questions L3, l'adaptateur ne montre aucun gain
mesurable de qualite des reponses finales**, et le reranker lui-meme, origine
comme adapte, degrade legerement les metriques de reponse par rapport au mode
`aucun` :

- **Q15** (`asc_proc_scannee p.2`) : la fusion RRF place la procedure scannee en
  tete, mais les deux rerankers la font sortir du top 5 au profit de
  `asc_manuel_a p.4` et de fiches de securite ; la reponse cite le mauvais
  document dans les deux modes.
- **Q10** (`asc_fiche_secu_elec p.2`) : les deux rerankers conservent la fiche
  en tete mais injectent `asc_proc_consignation p.2` dans le top 5 ; en
  `origine`, le controle de preuve declenche une clarification par prudence ;
  en `adapte`, la reponse cite `asc_proc_consignation p.2` et une verification
  sur deux est `unsupported` (22/23 soutenues). C'est une **regression de la
  fiabilite** par rapport a `aucun`, que le controle de preuve n'a que
  partiellement rattrapee.
- **Q03** : les deux rerankers mettent `pa_codes_defaut p.2` en tete devant
  `asc_codes_defaut p.2` ; les deux elements attendus restent cites, seule la
  troisieme citation disparait (2 citations au lieu de 3), sans perte de
  `citation_attendue`.
- Les gains de citations supplementaires (`Q07` et `Q19` pour `origine`) ne
  changent pas la metrique `citation_attendue`.

Cette echantillon est petit (20 questions, une seule difference de notation par
question) et les trois modes ne sont pas statistiquement separables sur ce
volume. Il confirme en revanche que le gain moyen de +0,018 nDCG@5 au niveau du
reclassement ne se propage pas automatiquement aux reponses finales. Le mode
`adapte` reste donc **optionnel** (`MAINTIDOC_RERANKER=adapte`), le defaut
`aucun` preserve la qualite et la fiabilite de la phase 3.

## Limites et couts

- Resultats sur un corpus synthetique de 40 documents et 308 questions issues
  de gabarits derives des passages : le gain de +0,018 nDCG@5 ne se generalise
  pas tel quel. Un test sur des questions libres de techniciens serait
  necessaire.
- La validation ne couvre pas les fiches de securite, historiques et codes
  d'alarme ; le meilleur epoch est choisi sur les manuels anglais et les
  procedures.
- L'echantillon de verification de 150 paires est controle automatiquement
  (documents distincts, rang, Jaccard), pas relu a la main.
- Le gain moyen cache une regression sur les fiches de securite ; si le
  reranker est active par defaut en production, un garde-fou par type de
  document ou un jeu d'entrainement plus fourni sur ce type est a prevoir.
- Latence : +0,66 s par requete pour l'adapte par rapport a la fusion seule
  (surcout du reranker, non fusionne) ; acceptable sur le budget de 60 s mais
  perceptible sur la recherche interactive.
- Le mode `adapte` reste optionnel (`MAINTIDOC_RERANKER=adapte`) ; le defaut
  `aucun` preserve le comportement de la phase 3. L'adaptateur vit hors Git
  dans `%LOCALAPPDATA%\maintidoc\models\bge-reranker-v2-m3-lora`.

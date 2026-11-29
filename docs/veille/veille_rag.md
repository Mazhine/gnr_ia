# Veille — recherche documentaire multimodale et contrôle d'accès

Projet MaintiDoc, livrable 2. Mazine CHATER, équipe CHATER.
Veille arrêtée le 28 novembre 2026.

## Méthode

Cinq thèmes ont été retenus parce qu'ils correspondent à des décisions encore
ouvertes du livrable 2, pas parce qu'ils sont à la mode : recherche visuelle de
documents, embeddings multilingues et hybridation, contrôle d'accès, OCR des
scans, évaluation et génération. Neuf sources ont été lues, toutes primaires :
articles des auteurs des modèles, documentation de l'éditeur, référentiel de
sécurité, dépôt du logiciel. Chaque page a été ouverte le 28 novembre 2026 ; la
colonne `verifie_le` de `sources_veille.csv` le trace. Aucun article de blog
n'est utilisé pour justifier un choix technique : il peut aider à comprendre,
il ne prouve rien.

La colonne `date` vaut la date de publication pour un article ou une version de
logiciel, et la date de consultation pour une documentation d'éditeur mise à
jour en continu. Ce choix est explicite pour éviter de faire passer une page
actualisée pour une publication datée.

Chaque source porte une décision : `appliquee`, `reportee` ou `ecartee`. La
section 6 relie chaque décision à un fichier du dépôt, pour qu'une affirmation
de ce document puisse être vérifiée dans le code et pas seulement crue.

## 1. Recherche visuelle de documents

**ColPali** (S03) part d'un constat simple : les documents techniques sont
visuellement riches, et les chaînes d'extraction texte perdent la mise en page,
les schémas et une partie des tableaux. Les auteurs proposent d'indexer
directement l'image de la page, encodée par un modèle vision-langage, puis de
comparer en late interaction. Ils publient ViDoRe, un banc d'essai de retrieval
de pages, et annoncent des gains importants sur les chaînes texte classiques.

Cette approche est séduisante pour MaintiDoc, dont 28 pages sur 100 portent un
élément visuel. Elle est cependant **reportée**, pour deux raisons mesurables :
un encodeur de pages coûte plusieurs gigaoctets de VRAM, déjà occupés par les
modèles d'embedding sur une carte de 8 Go, et l'indexation de 100 pages en
multi-vecteurs multiplierait le temps de reconstruction de l'index sans
garantir un gain sur les questions textuelles, majoritaires dans le jeu de
test. La piste reste ouverte pour le livrable 4, où une comparaison page-image
contre texte extrait aurait sa place.

**SigLIP 2** (S02) est un encodeur vision-langage multilingue, publié en quatre
tailles (ViT-B 86 M à g 1 B). Les auteurs insistent sur le multilinguisme, la
localisation et la préservation du rapport d'aspect, trois propriétés utiles
ici : les questions sont en français, les figures sont des schémas et des
photos de pupitres, pas des images carrées de catalogue. La version
`google/siglip2-base-patch16-224` a été **retenue** après le benchmark décrit
au §4 du rapport : 71,4 % de top-1 sur une photo perturbée vers son image
d'origine, contre 57,1 % pour CLIP ViT-B/32 avec projection multilingue, pour
un pic mémoire plus faible (771 Mo contre 1 130 Mo).

## 2. Embeddings multilingues et hybridation

**BGE-M3** (S01) est le modèle imposé par le cahier des charges, et la lecture
de l'article confirme qu'il n'est pas un choix par défaut : il produit dans un
même passage une représentation dense, une représentation sparse et une
représentation multi-vecteurs, couvre plus de 100 langues et accepte jusqu'à
8 192 tokens. Deux conséquences pratiques ont été tirées. D'abord, le dense et
le sparse peuvent décrire le même découpage, ce qui évite de maintenir deux
tokenisations incohérentes. Ensuite, le mode multi-vecteurs n'est pas utilisé :
il coûte cher en stockage et n'apporte rien sur des passages de 1 100
caractères. Le sparse est calculé par un BM25 maison
(`src/maintidoc/indexation/sparse.py`) et non par FlagEmbedding, dont la
version disponible entre en conflit avec `transformers` 5.x ; ce contournement
est un écart d'implémentation, pas un écart de modèle, et il est mesuré par
l'évaluation.

**Qdrant — Hybrid and Multi-Stage Queries** (S04) documente la fusion RRF :
le score d'un document est la somme de `1 / (k + rang)` sur les listes où il
apparaît, avec `k = 60` dans les exemples de l'éditeur, et une variante
pondérée depuis la version 1.17. La documentation est claire sur un point qui
compte pour ce projet : une moyenne pondérée de scores cosinus et BM25 bruts
n'a pas de sens, car les deux échelles ne sont pas comparables. C'est
exactement pourquoi `fusion.py` applique RRF et non une moyenne.

Qdrant propose aussi DBSF, qui normalise les distributions avant de sommer.
Cette option est **écartée** : DBSF suppose que les scores bruts portent une
information de magnitude, ce qui est fragile sur quatre listes de tailles
différentes (dense, BM25, image par légende, image par photo). RRF ne regarde
que les rangs, donc un modèle qui renvoie des scores mal calibrés ne fausse pas
la fusion. Le prix est une perte d'information sur l'écart entre le premier et
le deuxième, assumée.

Un point de réglage mérite d'être signalé : les listes image, quand elles sont
fusionnées à poids égal, font remonter une figure dont la légende contient un
mot de la question avant le passage attendu. La documentation Qdrant prévient
que les poids se règlent sur un jeu d'évaluation, pas à l'intuition. Le projet
fixe un poids de 0,5 pour toutes les listes image, une seule fois, sans
réglage par question ; l'effet est visible dans `resultats_evaluation.csv` et
assumé comme un compromis, pas comme un optimum.

## 3. Contrôle d'accès

**Qdrant — Filtering** (S05) décrit les clauses `must`, `should`, `must_not` et
les conditions `match any` sur un champ de charge utile, avec index de payload
pour que le filtre soit appliqué avant la recherche. C'est la brique utilisée
par `src/maintidoc/acces/filtres.py` : chaque requête porte une condition
`groupes_acces ∈ groupes autorisés`, transmise à Qdrant. Le code refuse de
construire un filtre vide pour un utilisateur sans droit : un utilisateur sans
groupe lève `AccesRefuse` avant d'atteindre la base. C'est la différence entre
« aucun résultat » et « tout le corpus », et c'est l'erreur classique que la
documentation ne peut pas interdire à notre place.

**OWASP Top 10 for LLM Applications 2025, LLM08 — Vector and Embedding
Weaknesses** (S06) complète la documentation éditeur par une analyse de
risque : fuite entre locataires, inversion d'embeddings, empoisonnement de
l'index. Le projet en retient deux conséquences. Le filtre d'accès est appliqué
**avant** le calcul des scores, jamais après, y compris pour l'ouverture d'une
page ou d'une figure (`/documents/{id}/page/{n}`, `/elements/{id}/image`). Et
les tests d'accès ne vérifient pas seulement qu'un résultat interdit est
absent : ils vérifient qu'un utilisateur sans droit est refusé, qu'un
technicien « portes » ne voit aucun document « ascenseurs », et qu'une page
interdite ne peut pas être ouverte par URL directe. Ces trois cas sont couverts
par `tests/test_acces.py`.

Le corpus contient un document piégé, avec une instruction cachée destinée à
un modèle de génération. En L2, aucun modèle ne lit ce contenu pour produire
une réponse : la recherche renvoie un extrait, elle n'exécute pas
d'instruction. Le risque deviendra réel en semaine 3, quand le modèle
vision-langage recevra ces passages ; il est donc identifié maintenant, pas
traité.

## 4. OCR des documents scannés

**EasyOCR** (S09) est un logiciel Apache-2.0, version 1.7.2 (24 septembre
2024), qui combine un détecteur CRAFT et un reconnaisseur CRNN, avec plus de
80 langues. Le dépôt documente le mode CPU (`gpu=False`), ce qui compte ici :
le benchmark a été fait sur processeur pour ne pas mobiliser la carte graphique
pendant l'indexation.

Le benchmark interne, sur les 11 pages scannées du corpus, donne EasyOCR
`fr`+`en` à 7,1 % de CER moyen pour 33,9 s/page et 5 212 Mo, contre RapidOCR
PP-OCRv4 (ONNX) à 14,5 % de CER pour 22,2 s/page et 198 Mo. EasyOCR est
**retenu** malgré son coût : le corpus ne contient que 11 pages à océriser, et
une erreur de caractère sur une référence de pièce ou un seuil se paie plus
cher que 12 secondes par page. Le résultat est honnête sur ses limites : sur
la page 3, les deux moteurs dépassent 60 % de CER, parce que la page mêle
figure, tableau et texte ; aucune des deux sorties n'est exploitable telle
quelle sur cette page.

## 5. Évaluation et génération

**RAGAS** (S07) propose une évaluation sans annotation humaine de la fidélité,
de la pertinence et de la qualité des réponses, en s'appuyant sur un juge
LLM. C'est la bonne approche pour la génération, pas pour la recherche seule.
En L2, l'évaluation porte sur le retrieval : les attendus sont des couples
`document + page` explicites, et les métriques sont Recall@5 et MRR@10,
calculées sans modèle juge. RAGAS est donc **écartée** à ce stade, et
**reportée** à la semaine 3 pour évaluer la réponse rédigée, quand il y aura
une génération à juger.

**Qwen2.5-VL** (S08) est le candidat pour cette génération. Le rapport
technique met en avant l'analyse de documents, l'extraction structurée de
tableaux et la localisation par boîtes englobantes, trois capacités utiles
pour citer une figure ou un tableau. Il existe en plusieurs tailles ; sur
8 Go de VRAM, la version 3B ou 4B quantifiée est la seule tenable, et ce choix
sera documenté comme un écart au 7B du sujet. Le modèle n'est pas branché dans
le livrable 2 : la recherche renvoie des extraits, elle ne rédige pas de
réponse.

## 6. Décisions et traçabilité dans le code

| Décision | Statut | Où elle est visible |
|---|---|---|
| BGE-M3 dense 1 024 dimensions + sparse BM25 | appliquée | `src/maintidoc/indexation/modeles.py`, `src/maintidoc/indexation/sparse.py` |
| SigLIP 2 base 768 dimensions pour l'image et le texte-image | appliquée | `src/maintidoc/indexation/modeles.py` |
| Fusion RRF, `k = 60` | appliquée | `src/maintidoc/recherche/fusion.py` (`K_RRF`) |
| Poids 0,5 sur les listes image, fixé une fois | appliquée | `src/maintidoc/recherche/rechercheur.py` (`POIDS_LISTES_IMAGES`) |
| Filtre d'accès dans la requête Qdrant, avant les scores | appliquée | `src/maintidoc/acces/filtres.py` |
| Refus explicite d'un utilisateur sans groupe | appliquée | `src/maintidoc/acces/filtres.py`, `tests/test_acces.py` |
| EasyOCR `fr` + `en` pour les scans | appliquée | `src/maintidoc/ingestion/ocr.py` |
| DBSF au lieu de RRF | écartée | choix inverse dans `src/maintidoc/recherche/fusion.py` |
| Réglage des poids RRF par question | écartée | poids constant dans `src/maintidoc/recherche/rechercheur.py` |
| Ragas (juge LLM) pour le retrieval L2 | écartée | métriques déterministes dans `scripts/evaluer_recherche.py` |
| Retrieval page-image à la ColPali | reportée | aucune implémentation ; piste livrable 4 |
| Qwen2.5-VL pour la réponse rédigée | reportée | aucune implémentation ; semaine 3 |

`eval/benchmark_outils.csv` contient les mesures des deux composants non
imposés (OCR et encodeur image), avec la décision par ligne. Les outils imposés
(BGE-M3, Qdrant, PostgreSQL, MinIO, FastAPI, Streamlit) n'ont pas d'alternative
à comparer : ils sont conservés.

## 7. Limites de cette veille

- ColPali et Qwen2.5-VL sont jugés sur leur article, pas sur une mesure faite
  sur ce corpus. Les reporter est un choix de temps et de mémoire, pas une
  conclusion sur leur qualité.
- Les documentations Qdrant sont des sources primaires d'éditeur, pas des
  publications évaluées par les pairs. Elles décrivent le comportement de
  l'outil, pas l'état de l'art.
- Le CER OCR est mesuré sur 11 pages, avec une seule machine et un seul
  découpage. Il ne se généralise pas à un autre corpus.
- Le jeu de 20 questions est petit. Un Recall@5 de 1,0 en configuration
  hybride ne signifie pas que le système est bon sur 1 000 questions ; il
  signifie qu'il retrouve l'élément attendu sur ces 20 cas, ce qui est déjà
  une information utile.
- Aucune source n'a été citée sans avoir été ouverte. Les liens sont dans
  `sources_veille.csv`, avec la date de vérification.

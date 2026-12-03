# MaintiDoc — rapport du livrable 2

## 1. Objectif et perimetre

MaintiDoc repond a une question technique de maintenance en retrouvant la page,
le tableau ou la figure du corpus qui la documente. Le livrable 2 construit la
chaine qui va du PDF brut a un resultat classe, avec quatre exigences :

- extraire le texte, les tableaux et les figures sans perdre le lien vers la
  page d'origine ;
- indexer le texte et les images dans Qdrant, avec des metadonnees utilisables
  pour filtrer ;
- rechercher par texte, par image ou par photo de requete, et fusionner les
  listes de resultats ;
- refuser, avant la recherche, tout document qu'un utilisateur n'a pas le
  droit de consulter.

La generation d'une reponse redigee par un modele vision-langage n'est pas dans
ce livrable. La recherche renvoie des extraits sources, pas une phrase
construite : c'est un choix de perimetre, pas un oubli. Il evite de melanger
l'evaluation du retrieval, qui est mesurable, avec celle de la generation, qui
demande un juge et arrive en semaine 3.

Le corpus est celui du livrable 1 : 40 documents synthetiques, 100 pages, deux
familles d'equipements fictives (ascenseurs Verticalis, portes Portalis). Il
contient volontairement trois scans sans couche texte, deux paires
contradictoires, un document piege et plusieurs cas ambigus.

## 2. Architecture et choix techniques

La chaine est lineaire et chaque etape laisse une trace verifiable :

1. `scripts/ingest.py --corpus corpus/` extrait les elements et ecrit
   `elements.jsonl` ;
2. le meme script encode les elements et reconstruit les deux collections
   Qdrant ;
3. l'API FastAPI expose `POST /search` et l'ouverture des pages et figures ;
4. Streamlit appelle l'API, jamais Qdrant directement.

![Chaine d'ingestion, d'indexation et de recherche du livrable 1, reprise sans modification de structure.](../diagrammes/architecture.png)

Les composants imposes sont conserves : PyMuPDF pour l'extraction, Qdrant pour
les vecteurs, PostgreSQL pour le journal, MinIO pour les figures, FastAPI pour
l'API et Streamlit pour l'interface. Les deux composants non imposes — le
moteur OCR et l'encodeur image — ont ete tranches par benchmark, pas par
preference. Le tableau ci-dessous fixe les versions.

| Composant | Version | Role |
|---|---|---|
| PyMuPDF | 2.1 | Texte, tableaux, figures, rendu des pages |
| BGE-M3 | `BAAI/bge-m3` | Dense 1 024 dimensions et base du sparse |
| SigLIP 2 | `google/siglip2-base-patch16-224` | Image 768 dimensions, texte-image 768 |
| EasyOCR | 1.7.2, `fr` + `en` | OCR des trois documents scannes |
| Qdrant | v1.20.2 | Collections, sparse, filtres de charge utile |
| PostgreSQL | 16.16 | Journal d'ingestion et d'indexation |
| MinIO | miroir `pgsty`, release 2026-08-04 | Archive des 17 figures |
| FastAPI / Streamlit | versions de `requirements.txt` | API et demonstration |

Deux ecarts sont documentes. Le premier est le miroir MinIO : les images
officielles ne sont plus tirables publiquement, le compose utilise donc un
miroir communautaire epingle, commente dans le fichier. Ce n'est pas un autre
outil : le miroir republie le meme binaire MinIO, seul le registre change, et
il n'y a donc pas de benchmark a produire pour ce point. Le second est le
sparse calcule par un BM25 maison plutot que par FlagEmbedding, dont la version
disponible entre en conflit avec `transformers` 5.x. Aucun outil impose n'est
remplace : BGE-M3 reste l'encodeur texte, seul le calcul du canal sparse change,
et l'ecart est mesure par l'evaluation du retrieval. Faute de pouvoir charger
FlagEmbedding dans cet environnement, aucun benchmark comparatif de sparse n'a
pu etre mene ; c'est une limite, pas une mesure.

## 3. Ingestion

### 3.1 Extraction et decoupage

PyMuPDF fournit les blocs de texte, les titres, les tableaux via `find_tables`
et les images avec leur position. Le decoupage ne traverse jamais une page ni
une section : un extrait qui melange deux pages ne peut pas etre cite
proprement, et un extrait qui melange deux sections brouille le titre affiche.

La taille maximale est de **1 100 caracteres** pour un passage texte, soit
environ 250 a 300 tokens en francais. Ce choix est un compromis mesure :

- BGE-M3 accepte 8 192 tokens, mais un passage long dilue le signal : le
  vecteur moyen represente plusieurs idees et ne ressemble plus a aucune ;
- un passage trop court perd le contexte necessaire pour repondre (« 8 mm »
  sans dire de quel defaut il s'agit) ;
- 1 100 caracteres correspondent a une etape de procedure ou a un paragraphe
  de manuel, l'unite que le technicien cite.

Les tableaux sont decoupes par groupes de lignes avec **en-tete repete**, dans
une limite de 1 800 caracteres. Un tableau d'alarmes coupe sans son en-tete
devient illisible ; le repetter coute quelques dizaines de caracteres et garde
la correspondance code / libelle / cause.

Chaque element recoit un identifiant stable de la forme
`{document}__p{page}__t{n}`, `__tab{n}`, `__fig{n}` ou `__ocr`. L'identifiant
Qdrant est un UUID derive de cet identifiant, ce qui rend la reindexation
idempotente : rejouer l'ingestion met a jour les memes points au lieu d'en
creer de nouveaux.

### 3.2 OCR des scans

Trois documents n'ont pas de couche texte. Le moteur OCR n'etant pas impose,
deux candidats ont ete mesures sur les 11 pages concernees, sur processeur,
avec le meme rendu a 200 dpi.

| Moteur | CER moyen | Temps par page | Memoire | Licence | Decision |
|---|---|---|---|---|---|
| RapidOCR PP-OCRv4 (ONNX) | 14,5 % | 22,2 s | 198 Mo | Apache-2.0 | ecarte |
| EasyOCR `fr` + `en` | 7,1 % | 33,9 s | 5 212 Mo | Apache-2.0 | retenu |

EasyOCR est deux fois plus lent et vingt-six fois plus gourmand en memoire, mais
il divise le taux d'erreur par deux. Sur 11 pages, le surcout total reste
inferieur a une minute ; une reference de piece mal ocerisee coute plus cher
que cela. Le resultat est honnete sur ses limites : sur la page 3, les deux
moteurs depassent 60 % de CER, parce que la page melange figure, tableau et
texte. Le texte de cette page est marque comme provenant de l'OCR, et il n'est
pas presente comme fiable.

### 3.3 Metadonnees et figures

Chaque element reprend les metadonnees de `corpus/inventaire.csv` : famille,
`equipement_id`, version, langue, groupes d'acces, titre. Ces champs ne sont pas
decores : `groupes_acces` sert au filtrage, `equipement_id` permet de relier
une question a un equipement, `version` distingue deux versions d'un meme
manuel.

Les 17 figures sont enregistrees comme images, avec leur page et leur legende,
puis archivees dans MinIO. Qdrant ne stocke pas le binaire : il stocke le
vecteur et un chemin, et l'API sert l'image apres verification des droits. Une
figure est indexee deux fois : par son image dans `maintidoc_images`, et par sa
legende dans `maintidoc_texte`. Une legende explicite (« Boite de commande
PA-01 ») est souvent plus discriminante qu'un vecteur visuel sur un schema
abstrait.

### 3.4 Volumetrie mesuree

| Etape | Volume | Duree |
|---|---|---|
| Extraction, OCR, figures | 40 documents, 100 pages | 135,9 s |
| Elements produits | 245 (169 texte, 48 tableaux, 17 figures, 11 OCR) | — |
| Indexation texte | 245 points, dense + sparse | 63,4 s |
| Indexation image | 17 points | 9,9 s |
| Total indexation | 262 points | 73,2 s |

Le journal PostgreSQL enregistre le nombre d'elements, la duree et les modeles
utilises pour chaque execution. Une reindexation sans extraction
(`--sans-extraction`) prend 54,7 s : c'est le temps de recalcul des vecteurs,
pas de relecture des PDF.

### 3.5 Controle qualite du corpus

Le corpus n'est pas seulement produit, il est verifie. Onze controles sont
executes par `scripts/gen_corpus/verifier.py` ; ils ont tous passe avant
l'ingestion.

| Controle | Ce qu'il verifie |
|---|---|
| Inventaire | 40 lignes, 20 colonnes conformes |
| Fichiers | 40 fichiers, aucun orphelin |
| Mesures | pages et elements visuels conformes aux fichiers |
| Quotas | 20 ascenseurs, 20 portes, 7 types, 28 pages visuelles, 3 scans |
| Codes de defaut | 5 codes partages, libelles distincts, tableaux complets |
| Constructeurs | chaque document porte la marque de sa famille |
| Injection | charge unique dans `asc_note_service`, signalee dans l'inventaire |
| Scans | 3 documents sans texte extractible, OCR requis |
| Contradictions | seuil 15/8 mm et temporisation 2,5/4 s documentes dans les deux sens |
| Langues | 2 extraits en anglais, textes coherents |
| Extensions | extension coherente avec le format declare |

Ces controles portent sur le corpus, pas sur le systeme de recherche : ils
verifient que les documents sont conformes a ce que l'inventaire annonce, pas
que l'indexation les a bien indexes. La distinction compte, parce qu'un corpus
propre peut etre mal ingere.

## 4. Indexation et recherche

### 4.1 Modeles et benchmark de l'encodeur image

Le texte est encode par BGE-M3 en dense (1 024 dimensions) et par un BM25
maison en sparse. L'encodeur image n'etant pas impose, deux candidats ont ete
compares sur 14 figures, avec les memes perturbations (rotation, recadrage,
recompression JPEG) que celles utilisees pour les photos de requete.

| Encodeur | Dimensions | Top-1 texte vers image | Top-1 photo vers image | MRR | Pic memoire | Decision |
|---|---|---|---|---|---|---|
| SigLIP 2 base | 768 | 28,6 % | 71,4 % | 0,502 | 771 Mo | retenu |
| CLIP ViT-B/32 + projection multilingue | 512 | 21,4 % | 57,1 % | 0,528 | 1 130 Mo | ecarte |

SigLIP 2 gagne sur les deux top-1, perd legerement sur le MRR (0,502 contre
0,528), et consomme moins de memoire. Le choix privilegie le top-1 parce que
l'usage est de retrouver une figure en une requete, pas de classer un long
catalogue. Le MRR plus faible est assume et cite ici pour ne pas presenter le
gain comme uniforme.

`jina-clip-v2`, retenu en phase 0, a du etre abandonne : il echoue au
chargement avec `transformers` 5.x (`TypeError: attribute name must be string,
not 'torch.dtype'`). Le benchmark a servi a choisir le remplacant, pas a
justifier un choix deja fait.

### 4.2 Collections Qdrant

Deux collections separent deux espaces vectoriels qui ne se comparent pas :

- `maintidoc_texte` : un vecteur dense de 1 024 dimensions et un vecteur sparse
  BM25, avec la charge utile complete (document, page, type, section, texte,
  groupes d'acces, equipement, version) ;
- `maintidoc_images` : deux vecteurs de 768 dimensions, l'un pour l'image,
  l'autre pour la legende, avec le chemin de la figure et les memes droits.

La charge utile contient `groupes_acces` pour chaque point. C'est ce champ qui
rend le filtrage possible sans jointure avec PostgreSQL au moment de la
recherche.

### 4.3 Fusion des listes

Une question textuelle produit deux listes : dense et BM25. Une question avec
photo produit jusqu'a quatre listes : dense, BM25, image par legende, image par
photo. Les scores ne sont pas comparables : un cosinus BGE-M3 et un score BM25
n'ont ni la meme echelle ni la meme distribution.

La fusion utilise **RRF** : pour chaque document, on somme `1 / (60 + rang)`
sur les listes ou il apparait. `k = 60` est la valeur de la publication
d'origine et celle des exemples Qdrant. Aucune normalisation n'est necessaire,
et un modele mal calibre ne fausse pas le classement.

Les listes image recoivent un poids de **0,5**, fixe une fois pour toutes. Sans
ce poids, une figure dont la legende reprend un mot de la question passe devant
le passage attendu : c'est observe sur la requete de demonstration, ou une
figure arrive en tete avant le reglage. Le poids n'est pas ajuste par question ;
c'est un compromis documente, pas un optimum.

### 4.4 Recherche par photo

La photo de requete est encodee par SigLIP 2, puis comparee aux vecteurs
d'image de `maintidoc_images`. Les cinq photos du jeu de test ne sont pas des
copies des images du corpus : `scripts/generer_photos_test.py` applique une
rotation, un recadrage, un flou leger et une recompression JPEG, de facon
deterministe. Le but est de tester la robustesse, pas de mesurer une recherche
de doublon.

### 4.5 API et interface

`POST /search` prend une question, une configuration (`texte` ou `hybride`),
une limite et une photo optionnelle. La reponse contient le rang, le document,
la page, le type d'element, l'extrait, le score et l'URL de l'image quand il y
en a une. `GET /documents/{id}/page/{n}` rend la page en PNG et
`GET /elements/{id}/image` rend la figure, tous deux soumis au controle
d'acces.

Streamlit ne fait aucun filtrage : il envoie l'identifiant du compte choisi et
affiche la reponse, y compris un refus. Un resultat interdit ne peut donc pas
apparaitre par oubli de filtre dans l'interface, puisqu'il n'est jamais envoye.

La latence mesuree apres chargement des modeles est de 0,12 a 0,35 s pour un
top 5 en configuration hybride. Le premier appel inclut le chargement des
poids et prend quelques dizaines de secondes : c'est un cout de demarrage, pas
une latence de requete.

### 4.6 Charge utile et ouverture des sources

Chaque point porte les champs necessaires pour citer et filtrer sans jointure
au moment de la recherche.

| Champ | Collection texte | Collection images | Usage |
|---|---|---|---|
| `element_id` | oui | oui | identifiant stable, UUID derive |
| `document_id`, `titre`, `page` | oui | oui | citation |
| `type_element`, `section` | oui | oui | affichage |
| `texte` | oui | legende | extrait |
| `groupes_acces` | oui | oui | filtre avant recherche |
| `famille`, `equipement_id`, `version` | oui | oui | analyse et routage futur |
| `image_path` | non | oui | ouverture de la figure |
| Vecteurs | dense 1 024 + sparse | image 768 + legende 768 | classement |

Le binaire de la figure n'est pas dans Qdrant : il est dans MinIO, et l'API le
sert apres verification des droits. Une capture de l'interface reelle est
reproduite ci-dessous ; les deux autres sont livrees dans
`L2_MaintiDoc_CHATER_Resultats/captures/`.

![Refus d'acces pour un compte sans groupe : l'API repond 403 et l'interface affiche le message.](../../L2_MaintiDoc_CHATER_Resultats/captures/acces_refuse.png)

## 5. Controle d'acces

Le modele est volontairement simple : quatre comptes fictifs, trois groupes.
`techniciens_ascenseurs` voit les documents Verticalis, `techniciens_portes`
voit les documents Portalis, `responsables` voit tout. `stagiaire_01`
n'appartient a aucun groupe et doit etre refuse.

Le point important est l'endroit du filtrage. `filtre_groupes` construit une
condition Qdrant `groupes_acces ∈ groupes autorises`, transmise avec chaque
requete. Les points interdits sont donc exclus **avant** le calcul des scores,
pas retires apres. Il n'existe volontairement aucune fonction « supprimer les
resultats interdits » apres coup : un tel filet finit par etre oublie sur un
nouveau point d'entree.

Un utilisateur sans groupe leve `AccesRefuse` avant d'atteindre Qdrant. C'est
la difference entre « aucun resultat » et « tout le corpus » : un filtre vide
n'est pas un filtre permissif. L'API traduit l'exception en HTTP 403.

Le controle couvre aussi l'ouverture directe : une page ou une figure
interdite ne peut pas etre obtenue en connaissant son URL. Les tests
automatises sont de trois natures :

- un technicien « portes » ne recoit aucun document « ascenseurs » ;
- un compte sans groupe est refuse, y compris sur `/search` ;
- une page ou une figure d'un autre groupe renvoie 403, meme avec le bon
  identifiant d'element.

`pytest -q` execute 22 tests, tous passes, dont les tests d'acces sur l'index
reel. L'authentification est hors perimetre : l'identite est affirmee par
l'en-tete `X-Utilisateur`. Ce qui est demontre, c'est que les droits sont
verifies cote serveur a chaque appel, pas dans l'interface.

### 5.1 Ce que les tests couvrent

| Test | Ce qu'il verifie | Resultat |
|---|---|---|
| Perimetre d'un technicien | `tech_portes_01` ne voit aucun document `asc_`, et reciproquement | passe |
| Compte sans groupe | `stagiaire_01` leve `AccesRefuse` avant Qdrant | passe |
| Filtre vide | `filtre_groupes(())` echoue au lieu de tout autoriser | passe |
| Page interdite par URL | `pa_manuel_pa01` demandee par `tech_asc_01` : refus | passe |
| Figure interdite par URL | `pa_photo_voyant` demandee par `tech_asc_01` : refus | passe |
| Page autorisee | `asc_manuel_a` page 2 rend un PNG valide | passe |
| Page hors bornes | page 99 d'un document de 6 pages : `DocumentInconnu` | passe |
| Responsable transverse | `resp_maintenance` atteint les deux familles | passe |

Les tests d'integration sont ignores si l'index Qdrant n'est pas construit, et
le motif du saut est affiche. Ce n'est pas un contournement : le README indique
la sequence `infra-up` puis `ingest` qui les rend executables, et ils ont ete
lances sur l'index reel pour ce livrable.

## 6. Evaluation de la recherche

### 6.1 Protocole

Le jeu contient 20 questions, chacune avec un utilisateur, un attendu
`document + page` et un type. Cinq questions joignent une photo, deux sont
ambigues, deux sont contradictoires. Le succes est mesure au niveau de
l'element attendu, pas seulement du document : trouver le bon manuel a la
mauvaise page n'est pas une reussite.

Deux configurations sont comparees sur le meme index et les memes questions :
`texte` (question seule, sans liste image ni photo) et `hybride` (texte, listes
image, photo si la question en a une). Les metriques sont Recall@5 et MRR@10,
calculees par `scripts/evaluer_recherche.py`. Le detail par question est dans
`eval/resultats_evaluation.csv`.

| Configuration | Recall@5 | MRR@10 | Recall@5 document | MRR@10 document |
|---|---|---|---|---|
| Texte seul | 0.95 | 0.84 | 0.95 | 0.87 |
| Texte + images | 1.00 | 0.86 | 1.00 | 0.91 |

Le gain est net sur les questions avec photo : 80 % de Recall@5 en texte seul,
100 % en hybride. Sur les questions purement textuelles, les deux
configurations sont a 100 % : l'ajout des listes image n'aide pas, mais ne
casse pas le classement grace au poids de 0,5.

La distribution des rangs nuance ce tableau :

| Rang de l'element attendu | Texte seul | Texte + images |
|---|---|---|
| 1 | 15 | 15 |
| 2 | 3 | 4 |
| 3 a 5 | 1 | 1 |
| hors top 5 | 1 | 0 |

L'hybride rattrape Q19 (rang 9 vers rang 1) mais fait reculer Q07 du rang 1 au
rang 2 : le gain net sur le top 5 vient de la photo, pas d'une amelioration
uniforme. Un total identique de 15 rangs 1 cache donc deux mouvements opposes.

### 6.2 Trois cas analyses

Sur les 40 executions (20 questions, 2 configurations), une seule sort de
l'element attendu du top 5 : Q19 en texte seul. Trois cas meritent une analyse,
parce qu'ils expliquent les metriques mieux qu'un chiffre agrege.

**Q19, texte seul (rang 9).** La question demande quelle boite de commande de
porte est montree sur la photo. Sans l'image, la requete textuelle ne contient
aucun indice visuel et renvoie des manuels de portes. C'est l'echec le plus
instructif : il montre ce que la modalite image apporte, et il serait malhonnete
de le presenter comme un probleme de modele textuel. En hybride, l'element
attendu est au rang 1.

**Q15, rang 5 dans les deux configurations.** L'attendu est un extrait de
document scanne. Le top 1 est une page de manuel qui parle des memes
verifications, avec un texte natif plus propre que l'OCR. Le classement n'est
pas faux — l'element attendu est dans le top 5 — mais il est derriere des
passages plus lisibles. La cause est la qualite du texte ocerise, pas la fusion.

**Q13, rang 2 avec le bon document en tete.** Le top 1 est la page 1 du bon
document, l'attendu est la page 2. Le document est trouve, la page ne l'est
pas. C'est un echec au niveau de granularite choisi : les deux pages partagent
le vocabulaire des capteurs de presence, et le decoupage par section ne suffit
pas a separer l'introduction de la procedure. Une piste serait d'indexer le
titre de section avec un poids plus fort, ou d'ajouter un reranker ; les deux
sont hors du livrable 2.

### 6.3 Resultats par type de question

| Type | n | Recall@5 texte | Recall@5 hybride | MRR@10 texte | MRR@10 hybride |
|---|---|---|---|---|---|
| Texte | 11 | 1,00 | 1,00 | 0,791 | 0,745 |
| Photo | 5 | 0,80 | 1,00 | 0,822 | 1,000 |
| Ambigue | 2 | 1,00 | 1,00 | 1,000 | 1,000 |
| Contradictoire | 2 | 1,00 | 1,00 | 1,000 | 1,000 |

Le gain de l'hybride est concentre sur les photos : Recall@5 de 0,80 a 1,00 et
MRR@10 de 0,822 a 1,000. Sur les questions textuelles, le Recall reste a 1,00
mais le MRR recule de 0,791 a 0,745 : une figure remonte devant le passage
attendu sur Q07, ce que le poids de 0,5 limite sans l'eliminer. Les questions
ambigues et contradictoires sont a 1,00 dans les deux configurations, mais il
n'y en a que deux de chaque : ce n'est pas un resultat statistique.

### 6.4 Limites de la mesure

Le jeu de 20 questions est petit. Un Recall@5 de 1,00 signifie que l'element
attendu est dans les cinq premiers sur ces 20 cas, pas que le systeme est bon
sur mille questions. Les questions ont ete ecrites apres le corpus, par la meme
personne : elles ne sont pas aveugles. Les photos de requete sont des
perturbations deterministes, pas des photos prises sur le terrain. Enfin, le
jeu ne contient que deux questions ambigues et deux contradictoires : c'est le
minimum demande, pas un echantillon representatif.

## 7. Veille et decisions

Neuf sources ont ete lues et verifiees, toutes primaires : BGE-M3, SigLIP 2,
ColPali, Qwen2.5-VL, Ragas, la documentation Qdrant (hybridation et filtrage),
l'OWASP Top 10 for LLM Applications 2025 et le depot EasyOCR. Le detail, les
dates de verification et la decision prise pour chaque source sont dans
`L2_MaintiDoc_CHATER_Veille.pdf` et dans `docs/veille/sources_veille.csv`.

Trois decisions structurent ce livrable. SigLIP 2 remplace `jina-clip-v2` apres
benchmark. RRF est prefere a une moyenne ponderee de scores, parce que les
echelles ne sont pas comparables. Le filtrage d'acces est fait dans la requete
Qdrant, jamais apres. Deux pistes sont reportees : le retrieval page-image a la
ColPali, trop couteux en memoire pour 8 Go, et Qwen2.5-VL pour la generation,
prevu en semaine 3.

## 8. Limites et suite

- Le corpus est fictif et petit : 40 documents, 100 pages. Les chiffres ne se
  generalisent pas a un fonds industriel.
- L'OCR reste fragile sur les pages mixtes ; la page 3 du corpus a plus de
  60 % de CER avec les deux moteurs testes.
- Le jeu d'evaluation fait 20 questions, ecrites par la meme personne que le
  corpus.
- La recherche ne redige pas de reponse : elle renvoie des extraits. La
  generation, les citations verifiees et le refus d'hallucination arrivent en
  semaine 3.
- Le reranker et le fine-tuning ne sont pas dans ce livrable ; Q13 montre
  precisement le type d'erreur qu'un reranker pourrait corriger.
- Les identifiants de l'infrastructure sont des valeurs de developpement
  locales, liees a 127.0.0.1 dans le compose. Aucun secret reel n'est
  versionne.

La suite immediate est la generation avec Qwen2.5-VL : construire le contexte a
partir du top 5, demander une reponse avec citations, verifier que chaque
citation existe et soutient l'affirmation, et refuser sinon. Le harnais
d'evaluation du retrieval est deja en place ; il sera etendu a la qualite des
reponses.

## Annexes

### A. Arborescence du depot

```
config/            comptes et groupes d'acces
corpus/            inventaire, prompts, documents PDF, images sources
docs/              plan, ADR, journal, veille, livrables
eval/              questions, photos de requete, benchmark, resultats
scripts/           corpus, ingestion, evaluation, rapports, livrable
src/maintidoc/     ingestion, indexation, recherche, acces, API, UI
tests/             tests unitaires et tests d'acces
```

### B. Commandes de reproduction

```powershell
.\tasks.ps1 infra-up
.\tasks.ps1 ingest
.\tasks.ps1 eval
.\tasks.ps1 api
.\tasks.ps1 ui
```

L'ingestion suppose le corpus present ; `.\tasks.ps1 corpus` le regenere de
facon deterministe. L'evaluation suppose l'index construit et les modeles
telecharges.

### C. Les vingt questions du jeu de test

| Id | Type | Utilisateur | Attendu |
|---|---|---|---|
| Q01 | contradictoire | resp_maintenance | asc_manuel_a_v2 p.4 |
| Q02 | contradictoire | resp_maintenance | pa_note_internet p.1 |
| Q03 | ambigue | resp_maintenance | asc_codes_defaut p.2, pa_codes_defaut p.2 |
| Q04 | ambigue | resp_maintenance | pa_codes_defaut p.2 |
| Q05 | texte | tech_asc_01 | asc_proc_consignation p.2 |
| Q06 | texte | tech_asc_01 | asc_proc_deblocage p.2 |
| Q07 | texte | tech_asc_01 | asc_manuel_mc p.2 |
| Q08 | texte | tech_asc_01 | asc_manuel_en p.2 |
| Q09 | texte | tech_asc_01 | asc_manuel_a p.6, asc_manuel_a_v2 p.6 |
| Q10 | texte | tech_asc_01 | asc_fiche_secu_elec p.2 |
| Q11 | texte | tech_portes_01 | pa_proc_degagement p.2 |
| Q12 | texte | tech_portes_01 | pa_manuel_scanne p.2 |
| Q13 | texte | tech_portes_01 | pa_proc_reglage_capteurs p.2 |
| Q14 | texte | tech_asc_01 | asc_histo_a_2025 p.2 |
| Q15 | texte | tech_asc_01 | asc_proc_scannee p.2 |
| Q16 | photo | tech_asc_01 | asc_photo_boite_cabine p.1 |
| Q17 | photo | tech_asc_01 | asc_photo_armoire p.1 |
| Q18 | photo | tech_asc_01 | asc_photo_plaque p.1 |
| Q19 | photo | tech_portes_01 | pa_photo_boite_cmd p.1 |
| Q20 | photo | tech_portes_01 | pa_photo_voyant p.1 |

Les questions completes, avec leur texte et le chemin de la photo, sont dans
`eval/questions_test.csv`. Les attendus multiples sont separes par ` | ` dans
le fichier.

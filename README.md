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
| 4 — Generation et citations | a venir (semaine 3) |
| 5 — Agent, MCP, validation humaine | a venir |
| 6 — Adaptation du reranker | a venir |
| 7 — Evaluation et securite | partiel : acces et retrieval evalues en L2 |
| 8 — Deploiement et demonstration | partiel : API et UI locales en L2 |

Le plan detaille et les criteres de sortie de chaque phase sont dans
[docs/plan-de-phases.md](docs/plan-de-phases.md). Les decisions structurantes
sont dans [docs/adr/](docs/adr/) et la veille technique dans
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
| API | FastAPI + Uvicorn | `POST /search`, ouverture des pages et figures |
| Interface | Streamlit | Demonstration de la recherche |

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
.\tasks.ps1 test         # tests unitaires (22 tests)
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
- Aucun resultat de performance n'est garanti a ce stade.

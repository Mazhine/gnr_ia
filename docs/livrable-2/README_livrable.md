# MaintiDoc — Livrable 2

## Equipe

**Mazine CHATER** — travail individuel, equipe `CHATER`.

Module « IA generative multimodale », EMSI 2026. Livrable 2 : ingestion,
indexation, recherche multimodale et controle d'acces, version 0.2 du
28 novembre 2026.

## Objectif

MaintiDoc retrouve la page, le tableau ou la figure qui documente une question
de maintenance, a partir d'un corpus de manuels, de procedures et de
photographies. Chaque resultat est rattache a un document, une page et un type
d'element ; l'acces est filtre par groupe avant le calcul des scores.

Le systeme ne pilote aucun equipement et ne remplace ni une procedure de
securite ni un technicien habilite.

## Contenu de cette archive

```
L2_MaintiDoc_CHATER/
├── Rapport.pdf                                  rapport, 9 pages hors annexes
├── Veille.pdf                                   veille technique, 4 pages
├── LienGitHub.txt                               URL du depot et du tag v0.2-L2
├── README.md                                    ce fichier
└── L2_MaintiDoc_CHATER_Resultats/
    ├── questions_test.csv                       les 20 questions du jeu de test
    ├── resultats_evaluation.csv                 les 40 executions, texte et hybride
    ├── inventaire.csv                           les 40 documents du corpus
    ├── sources_veille.csv                       les 9 sources, avec date de verification
    ├── benchmark_outils.csv                     OCR et encodeur image, mesures et decisions
    └── captures/
        ├── recherche_texte.png                  recherche textuelle, configuration hybride
        ├── recherche_photo.png                  recherche a partir d'une photo
        └── acces_refuse.png                     refus d'un compte sans groupe
```

Les cinq pieces du dossier racine sont celles demandees par les consignes. Le
dossier de resultats contient les mesures brutes, pour que les chiffres du
rapport puissent etre recalcules sans faire confiance au texte.

## Lecture des resultats

`questions_test.csv` suit le format impose a six colonnes :
`question_id,question,photo,utilisateur,elements_attendus,type_question`.
L'attendu est un couple `document page`, par exemple `asc_manuel_a_v2 p.4`.
Plusieurs attendus sont separes par ` | `.

`resultats_evaluation.csv` contient une ligne par question et par
configuration. Les colonnes `rang_element` et `rang_document` donnent la
position de l'element attendu ; `succes_top5` vaut 1 si l'element est dans les
cinq premiers resultats.

| Configuration | Recall@5 | MRR@10 | Recall@5 document | MRR@10 document |
|---|---|---|---|---|
| Texte seul | 0,95 | 0,84 | 0,95 | 0,87 |
| Texte + images | 1,00 | 0,86 | 1,00 | 0,91 |

Les cinq questions avec photo passent de 80 % a 100 % de Recall@5. Les trois
cas analyses dans le rapport sont Q19 en texte seul (rang 9, rattrape au rang 1
en hybride), Q15 (extrait de scan, rang 5) et Q13 (bon document, page 1 en tete
au lieu de la page 2).

## Modeles et versions

| Composant | Version | Role |
|---|---|---|
| Embeddings texte | `BAAI/bge-m3` | Dense 1 024 dimensions et base du sparse |
| Encodeur image | `google/siglip2-base-patch16-224` | Image 768 dimensions, texte-image 768 |
| OCR | EasyOCR 1.7.2, `fr` + `en` | Trois documents scannes |
| Qdrant | v1.20.2 | Collections, sparse, filtres de charge utile |
| PostgreSQL | 16.16 | Journal d'ingestion et d'indexation |
| MinIO | miroir `pgsty`, release 2026-08-04 | Archive des 17 figures |
| API / interface | FastAPI, Streamlit | Recherche et demonstration |

L'OCR et l'encodeur image n'etaient pas imposes : tous deux ont ete tranches
par benchmark sur ce corpus. Le detail est dans `benchmark_outils.csv` et dans
la veille.

## Reproduction

Le depot public est indique dans `LienGitHub.txt` ; la version livree porte le
tag `v0.2-L2`. Depuis la racine :

```powershell
.\tasks.ps1 infra-up     # Qdrant, PostgreSQL, MinIO, MLflow
.\tasks.ps1 ingest       # ingestion puis indexation
.\tasks.ps1 eval         # evaluation des 20 questions
.\tasks.ps1 api          # API sur http://127.0.0.1:8000
.\tasks.ps1 ui           # interface sur http://127.0.0.1:8501
```

L'ingestion suppose le corpus present ; `.\tasks.ps1 corpus` le regenere de
facon deterministe. L'evaluation suppose l'index construit et les modeles
telecharges.

## Limites

- Corpus synthetique et petit : 40 documents, 100 pages, deux familles
  d'equipements fictives.
- Jeu de 20 questions ecrit par la meme personne que le corpus ; un Recall@5
  de 1,00 ne vaut que pour ces 20 cas.
- OCR fragile sur les pages mixtes : plus de 60 % de CER sur la page 3 avec les
  deux moteurs testes.
- Pas de generation de reponse : la recherche renvoie des extraits sources, pas
  une phrase redigee. Le modele vision-langage arrive en semaine 3.
- Authentification hors perimetre : l'identite est affirmee par l'en-tete
  `X-Utilisateur`. Les droits sont verifies cote serveur a chaque appel.

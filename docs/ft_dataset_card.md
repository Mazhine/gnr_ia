# Fiche du jeu de donnees — adaptation du reranker

Jeu de triplets `(requete, passage pertinent, negatif difficile)` utilise pour
adapter `BAAI/bge-reranker-v2-m3` par LoRA (phase 6). Le jeu est entierement
genere par script, a partir du corpus synthetique de 40 documents et de l'index
Qdrant de la phase 3 ; aucune paire n'est saisie ni telechargee.

- Fichier principal : `ft/triples.jsonl` (893 lignes, SHA-256
  `41d328cf3f22b467a6b6e13fb66ed3a77004e2de115be3011dc0fe3db63a6e92`)
- Decoupage : `ft/splits/train.jsonl` (476), `ft/splits/val.jsonl` (109),
  `ft/splits/test.jsonl` (308)
- Metadonnees : `ft/splits.json` ; echantillon de controle :
  `ft/verification_echantillon.csv`
- Generation : `python -m scripts.gen_dataset_reranker` (graine 42,
  echantillon de controle 20261224)

## Structure d'une ligne

Chaque objet JSON contient `id`, `split`, `famille`, `type_document`,
`gabarit`, `requete`, `positif` et `negatif`. Un passage est formate par
`formater_passage` (`titre [— section]` saut de ligne `texte`), exactement comme
a l'inference et a l'evaluation, pour eviter un decalage de distribution. Le
negatif porte en plus `rang` (rang dans la recherche hybride), `motif`,
`jaccard` et `score_minage`.

## Source et construction

1. **Passages** : les 245 elements extraits du corpus (texte, tableaux, pages
   OCR). Les figures, en-tetes, mentions de diffusion et le document d'injection
   sont ecartes par `est_informatif`. Les 10 documents qui ne contiennent que
   des figures, photos ou schemas ne produisent aucun triplet.
2. **Requetes** : questions generees par gabarits deterministes dans un style
   technicien, derivees du contenu (section, tableau d'alarmes ou
   d'historique, valeur numerique, etape numerotee, page OCR, mots-cles),
   plafonnees a 8 par element et dedoublonnees. Le style vise a casser le
   copier-coller du titre du manuel, sans pretendre imiter une vraie question
   d'operateur.
3. **Negatifs difficiles** : pour chaque question, la recherche hybride de la
   phase 3 (BGE-M3 dense + BM25 v2, fusion RRF) est relancee sur les 50
   premiers candidats, **restreinte aux documents du meme split**, puis un
   seul negatif est choisi parmi les rangs 5 a 50 d'un autre document, avec un
   Jaccard lexical inferieur a 0,75 (quasi-doublons ecartes). Le score favorise
   la meme famille d'equipements, le meme type de document, un autre equipement
   et une similarite lexicale elevee.
4. **Controles automatiques** : `verifier_triplets` et `controler_triplets`
   refusent un `doc_id` ou un `element_id` partage entre deux ensembles, un
   rang hors 5–50, un Jaccard superieur a 0,75 ou un groupe de documents proches
   separe.

### Statistiques du minage

| Indicateur | Valeur |
|---|---:|
| Triplets generes | 893 (cible 800–1 500) |
| Sans negatif / doublons ecartes | 0 / 0 |
| Rang des negatifs | min 5, mediane 21, max 50 |
| Jaccard positif/negatif | moyenne 0,166, max 0,74 |
| Motif `meme_famille_autre_equipement` | 576 (64,5 %) |
| Motif `meme_famille` (equipement partage, autre document) | 250 (28,0 %) |
| Motif `autre_famille` | 67 (7,5 %) |
| Familles | ascenseurs 450, portes 443 |
| Types de document | manuel 456, procedure 266, fiche_securite 87, historique 56, codes_alarme 28 |

## Partition train / validation / test

La partition est **par document** (jamais par triplet) et garde chaque groupe de
documents quasi identiques dans un seul ensemble : versions successives, scans
et originaux, manuels du meme gabarit, fiches jumelles (groupes issus du
controle de similarite lexicale >= 0,75 et de la provenance des scans, listes
dans `donnees.DOCUMENTS_PROCHES`). Elle est stratifiee en rotation sur les types
et les familles pour que les ensembles ne soient pas des populations
differentes.

| Ensemble | Triplets | Documents sources | Contenu |
|---|---:|---|---|
| train | 476 | 13 documents (+4 sans triplet) | manuels ASC (`asc_manuel_a`, `a_v2`, `mc`), fiches de securite portes, historiques portes, codes ASC, procedures ASC / portes |
| val | 109 | 6 documents (+5 sans triplet) | deux manuels anglais, procedures restantes, un scan de procedure porte |
| test | 308 | 11 documents (+1 sans triplet) | manuels portes (dont le scan), fiches de securite ASC, historiques ASC, codes portes, procedures (dont `asc_proc_scannee`) |

SHA-256 des splits : train `8c39f7bde2f5a5a48a5127a823cbbe6e7e8ceea172c28ea63fd78447d574b51e`,
val `66ed55e2e96fd2dddcbe5ec2270b88362c7a6ff5ad05aca5039bf85c6edc5709`,
test `0a77da4b025620ab1f2706e00f1d0caa0a6416ab1f2c943851cd1f63d25809d9`.

La validation ne contient ni fiche de securite, ni historique, ni code
d'alarme : la selection de l'epoch se fait donc sur les manuels anglais et les
procedures, pas sur les types les plus representes du test. C'est une limite
connue (la partition privilegie l'absence de fuite et la couverture du test) ;
elle est acceptable ici parce que la validation ne sert qu'a arreter
l'entrainement sur la perte, pas a publier un chiffre.

## Echantillon de verification (150 paires)

`ft/verification_echantillon.csv` tire 150 triplets stratifies
proportionnellement aux splits (graine 20261224) et joint requete, extrait
positif, extrait negatif, rang et motif. La colonne `verdict_auto` est le
resultat du controle **automatique** (documents distincts, rang 5–50, Jaccard
< 0,75) : 150/150 conformes. Ce n'est **pas** une revue humaine de la
pertinence semantique des paires ; une relecture manuelle de l'echantillon
reste a faire pour valider que le positif repond bien a la question et que le
negatif est plausible mais faux.

## Limites

- Corpus synthetique de 40 documents, 2 familles, 30 documents porteurs de
  triplets : les chiffres ne se generalisent pas a un corpus industriel.
- Questions issues de gabarits derives des passages eux-memes : le lexique
  partage requete/passage est plus fort que dans une question libre ; le test
  de la phase 6 mesure surtout la capacite du cross-encoder a departager des
  candidats proches, pas une comprehension ouverte.
- Un seul negatif par question, choisi par heuristique ; 7,5 % sont d'une autre
  famille (le minage n'a pas trouve de meilleur candidat dans la famille).
- Le test contient tous les codes d'alarme portes, les fiches ASC et les
  historiques ASC, et les manuels portes : la partition est en rotation, pas
  stratifiee a l'identique.
- `val` ne couvre pas tous les types de documents (voir ci-dessus).
- L'echantillon de 150 paires est controle automatiquement, pas relu a la main.
- Les scans restent minoritaires (un scan de procedure dans le test) ; le gain
  sur les passages OCR est mesure sur un seul document.

# ADR 0005 — Adaptation du reranker en LoRA

- Statut : accepte
- Date : 2026-11-19
- Mise a jour : 2026-12-24 (mise en oeuvre et resultats)

## Contexte

Le sujet demande une adaptation ciblee d'un composant, avec une comparaison
mesurable avant et apres. Adapter le modele vision-langage serait plus
spectaculaire mais hors de portee : 4B parametres en 4 bits, 8 Go de VRAM, et
aucun jeu de donnees vision de qualite disponible. Le resultat serait un modele
degrade et un rapport incapable de prouver quoi que ce soit.

Un reranker cross-encoder de 568 M parametres, en revanche, s'entraine sur une
carte de 8 Go avec des sequences de 512 tokens.

## Decision

Adapter **BGE-reranker-v2-m3** par **LoRA**, avec `batch_size` 8, `max_length`
512, accumulation de gradient et checkpointing d'activation. Pas de fine-tuning
complet : le budget memoire ne le permet pas.

Le jeu d'entrainement est constitue de triplets `(requete, passage pertinent,
negatif difficile)`. Les negatifs sont **mines** dans les resultats de rangs 5 a
50 de la recherche de la phase 3 : meme famille d'equipements, alarmes
lexicalement proches, mauvais equipement. Des negatifs tires au hasard
apprendraient au modele a distinguer le sujet du hors-sujet, ce qu'il sait deja.

Decoupage par document et par famille d'equipements, jamais par triplet. Un
controle automatique verifie qu'aucun `doc_id` n'est present dans deux ensembles.

### Mise en oeuvre retenue (24 decembre 2026)

- **LoRA** : `r=8`, `alpha=16`, `dropout=0.1`, cibles `query`, `key`, `value`,
  `attention.output.dense`, `intermediate.dense`, `output.dense`. La tete de
  classification pre-entrainee est **gelee** (`modules_to_save=None`) : sur un
  jeu de moins de 1 000 exemples, la re-entrainer suradapte le modele aux
  documents vus. Un premier essai (`r=16`, `lr=1e-4`, tete entrainable, ancienne
  partition) avait donne un nDCG@5 adapte (0,731) inferieur a l'origine (0,812) ;
  il est ecarte.
- **Optimisation** : `lr=2e-5`, warmup 10 % puis cosinus, 3 epochs,
  `batch_size=8` avec accumulation 4 (taille effective 32), `max_length=512`,
  bfloat16, checkpointing d'activation, graine 42. Selection du meilleur epoch
  sur la perte de validation (ici l'epoch 3). Perte par paire
  `softplus(score_negatif - score_positif)`.
- **Memoire** : plafond Job Object Windows de 10 Gio ; pic mesure 7,56 Gio de
  RAM et 2 178 Mo de VRAM. Poids et adaptateurs restent hors depot
  (`%LOCALAPPDATA%\maintidoc\models\bge-reranker-v2-m3-lora`), references par
  SHA-256 dans `ft/adaptateur.json` et `ft/config_entrainement.json`.
- **Jeu** : 893 triplets (train 476 / val 109 / test 308), partition par
  document en rotation sur les types et familles, groupes de documents proches
  conserves dans un meme ensemble. Detail et limites dans
  `docs/ft_dataset_card.md`.
- **Comparaison** : meme harnais (`scripts/evaluer_reranker.py`) pour `aucun`,
  `origine` et `adapte` sur le split test (308 requetes, 50 candidats communs
  recuperes une seule fois), nDCG@5, MRR@10, Recall@5 ; resultats et analyse
  dans `docs/reranker_results.md`.

### Resultats observes (24 decembre 2026)

Reclassement sur le split test (308 requetes, 50 candidats communs) :

| Mode | nDCG@5 | MRR@10 | Recall@5 | Latence moyenne |
|---|---:|---:|---:|---:|
| aucun (triplet) | 0,6498 | 0,5798 | 0,8929 | 167,5 ms |
| origine | 0,7794 | 0,7275 | 0,9545 | 513,3 ms |
| **adapte** | **0,7976** | **0,7467** | **0,9643** | 828,7 ms |

L'adaptateur ameliore le modele d'origine de +0,018 nDCG@5, +0,019 MRR@10 et
+0,010 Recall@5, et le rang moyen passe de 1,977 a 1,860. Le gain est reel mais
modeste, et il existe une **regression locale sur les fiches de securite**
(nDCG@5 0,822 contre 0,867 sans reranker). Sur les 20 questions L3 rejouees
dans le graphe complet, le mode `adapte` n'apporte **aucun gain de qualite des
reponses finales** par rapport a `aucun` (17/20 reponses sourcees, 18/20
citations attendues contre 20/20, 22/23 verifications soutenues contre 23/23)
et le mode `origine` fait encore moins bien (16/20, 18/20, 23/26). Detail et
analyse honnete dans `docs/reranker_results.md`.

Consequence operationnelle : **le reranker reste desactive par defaut**
(`MAINTIDOC_RERANKER=aucun`). Le mode `adapte` est disponible en option
(`MAINTIDOC_RERANKER=adapte`), mais son activation en production demanderait
un jeu d'entrainement plus fourni (notamment sur les fiches de securite), des
questions libres de techniciens et une fusion des poids LoRA pour reduire la
latence.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Fine-tuning complet du reranker | Memoire insuffisante, et gain marginal attendu sur 800 a 1500 exemples |
| Adapter le modele vision | Hors budget memoire et hors budget de donnees |
| Ne pas faire de fine-tuning | Le sujet l'exige explicitement (section 5) |
| Negatifs aleatoires | Trop faciles, resultat gonfle et non transposable |

## Consequences

- Le resultat peut etre nul, voire negatif. C'est acceptable et documente : le
  sujet demande d'exposer les resultats observes, pas d'obtenir un gain.
- La metrique de decision est nDCG@5 et MRR@10 sur le meme jeu que la phase 3.
  Comparer avec un jeu different ne prouverait rien.
- L'adaptateur LoRA pese 16,3 Mo (4 589 569 parametres entrainables, 0,80 %
  du modele) : il reste hors Git et est reference par hash SHA-256 dans
  `ft/adaptateur.json`, `ft/config_entrainement.json` et `eval/metriques_reranker.json`.

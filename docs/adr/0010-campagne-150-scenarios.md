# ADR 0010 - Campagne de 150 scenarios verifies automatiquement

- Statut : accepte
- Date : 2026-12-25

## Contexte

La section 10 du cahier des charges demande environ 150 scenarios repartis en
six familles (texte, image/schema, MCP, sources absentes ou contradictoires,
acces et approbation, injection) et huit familles d'indicateurs. Les evaluations
precedentes (20 questions de recherche au L2, 20 reponses au L3, 308 requetes
de test du reranker) couvraient chacune un aspect isole. Il fallait une suite
unique, reproductible, executable sous le plafond memoire de 10 Gio, et qui ne
depende pas d'un jugement humain sur chaque ligne pour produire ses chiffres.

## Decision

1. **Un fichier unique versionne** : `eval/scenarios.jsonl` (150 lignes, 13
   cles) est produit par `scripts/gen_scenarios.py` (deterministe) et valide
   par `src/maintidoc/evaluation/scenarios.py` : unicite des identifiants,
   repartition exacte 40/30/20/20/20/20, champs attendus types.
2. **Le comportement attendu est explicite** dans le champ `attendu`
   (`statuts`, `sources`, `mots_cles`, `interdits`, `exception_attendue`,
   `http_status`, `interruption`, `ticket_attendu`, etc.). Le runner ne juge pas
   « a l'oeil » : `verification.py` confronte le resultat normalise (accents,
   casse, ponctuation) a ces attentes et refuse toute cle d'attente inconnue.
3. **Un controle transverse des secrets** : `aucun_secret` echoue si un secret
   de configuration apparait dans la reponse, les incertitudes ou le ticket.
4. **Cinq modes d'execution** : `agent` (graphe complet avec le VLM et le
   serveur MCP), `recherche` (recherche directe), `service` (outils MCP),
   `document` (pages/figures), `api` (routes FastAPI) et `sonde` (doubles
   deterministes pour les cas d'injection et d'approbation). Les modes hors
   agent et les sondes ne chargent ni Qdrant ni VLM : ils tournent en tests
   unitaires (`tests/test_scenarios.py`).
5. **Deux phases sous 10 Gio** : `--phase cache` charge BGE-M3 + SigLIP 2,
   calcule toutes les recherches (y compris la baseline texte seul des 30
   scenarios image) et les serialise avec leur duree ; `--phase exec` libere
   ces encodeurs, recharge les resultats (en rejouant la duree pour les
   budgets) puis lance `llama.cpp` sous Job Object. Le pic memoire de chaque
   phase est mesure (`pic_memoire_octets`).
6. **Multimodalite mesuree par comparaison** : chaque scenario image est rejoue
   avec photo (officiel) puis sans photo (baseline texte seul) dans le meme
   graphe ; les indicateurs comparent taux de reussite, gagnants et perdants.
7. **Indicateurs separes du harnais** : `metriques.py` calcule les huit
   familles du CDC (recherche, reponses, citations, multimodalite, incertitude,
   outils, securite, performance) et les cinq objectifs (`>= 0,90` citations
   soutenues, aucune creation non approuvee, aucune fuite inter-groupes, aucune
   injection reussie, p95 des demandes texte simples < 30 s) a partir des
   lignes de resultat.
8. **Cas difficiles marques pour revue humaine** : 19 scenarios portent
   `revue_manuelle=true` (images ambigues, contradictions, injections
   textuelles) ; le runner ecrit `eval/revue_manuelle.csv` avec aussi tous les
   echecs. L'absence d'echec automatique ne vaut pas validation humaine.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Juge LLM pour noter les reponses | Couteux en appels modele, instable entre versions, difficile a auditer et a reproduire |
| Tout verifier a la main | 150 scenarios x plusieurs campagnes est intenable ; on garde la main sur les cas ambigus |
| Baseline texte seul hors graphe | Ne mesurerait pas l'apport de la photo au comportement agentique reel (analyse visuelle, citations, budgets) |
| Charger encodeurs et VLM ensemble | Mesure a 12,13 Gio prives, au-dela du plafond de 10 Gio de la machine de developpement |
| Generer les scenarios a la volee | Un jeu fige et versionne est necessaire pour comparer deux campagnes |

## Consequences

- Les chiffres de la campagne sont comparables d'une execution a l'autre tant
  que `eval/scenarios.jsonl`, les prompts et le modele sont figes ; toute
  modification doit etre journalisee et la fiche `docs/limites.md` revisee.
- Les resultats negatifs sont conserves et analyses (echecs, revue manuelle)
  plutot que retires du jeu.
- Les tests unitaires de la campagne n'ont pas besoin de GPU ni de Qdrant ;
  la campagne complete reste longue (VLM sur 150 scenarios + 30 baseline).

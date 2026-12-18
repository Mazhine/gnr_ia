# ADR 0008 — Generation sourcee, verification des citations et repli explicite

- Statut : accepte
- Date : 2026-12-17

## Contexte

Un modele vision-langage branche sur une recherche documentaire peut inventer
une valeur, citer un mauvais passage ou suivre une instruction glissee dans un
document. Le sujet demande des reponses sourcees, des sorties structurees
strictes, une gestion explicite de l'incertitude, aucun champ « confiance »
invente, et un objectif mesurable de citations soutenues.

La machine de developpement dispose de 8 Go de VRAM. Les poids de
`Qwen/Qwen3-VL-4B-Instruct` (environ 8,5 Go en bfloat16) ont finalement ete
telecharges ; en quantification 4 bits ils occupent environ 2,9 Go de memoire
GPU a l'inference (mesure sur la RTX 5060 Laptop). Leur chargement n'est pas
toujours possible (reseau, cache incomplet, machine sans GPU) : le systeme doit
rester testable et demonstrable sans faire croire qu'un modele a repondu.

## Decision

**Le VLM propose, un verificateur deterministe dispose.** La chaine
`generation/` est separee en composants :

1. `ConstructeurContexte` produit un **dossier de preuves scelle** : une entree
   par element, etiquettes `[S1]`...`[Sn]`, delimiteurs `<S1 ...>...</S1>`,
   assainissement des chevrons par `‹`/`›`, budget de caracteres avec
   troncature visible, signaux d'inventaire (version, document contradictoire,
   document d'injection). Le modele ne voit jamais de chemin de fichier.
2. `GenerateurSource` charge un prompt versionne YAML (`prompts/*.yaml`, avec
   `id`, `version`, `modele_cible`, `date`, `changement`, empreinte SHA-256),
   demande un objet JSON, valide le schema Pydantic strict
   (`extra="forbid"`, `status` ∈ `answered|needs_clarification|refused`,
   `answer`, `citations`, `uncertainties`, `clarification_question`,
   `proposed_action`), avec une seconde tentative si la sortie n'est pas
   exploitable. Aucun champ de confiance n'existe dans le schema.
3. `VerificateurCitations` fait deux controles : structurel (l'`element_id`
   cite existe dans le dossier, la page correspond) puis de soutien, via un
   appel separe au prompt `evidence_check` (`supported`, `partial`,
   `unsupported`). Trois verifications au maximum par reponse ; une citation
   absente du dossier est retiree ; sans citation soutenue la reponse est
   degradee en `needs_clarification` (sauf si un historique MCP existe, qui
   garde la reponse `answered` sans citation).
4. `appliquer_politique` code les cas d'incertitude : source contenant une
   instruction de manipulation signalee (et refus si la reponse contient une
   exfiltration), sources contradictoires -> demande de clarification.

**Repli extractif explicite, jamais deguise en VLM.** `fabrique.py` choisit le
backend selon `MAINTIDOC_VLM_BACKEND` : `auto` (defaut) utilise le VLM si des
poids complets et plausibles sont presents dans le cache Hugging Face local,
sinon `ModeleExtractif` ; `vlm` impose le modele ; `extractif` impose le repli.
`ModeleExtractif` n'est pas un modele de langage : il cite la phrase la plus
proche du meilleur passage, verifie le soutien par recouvrement lexical et
controle des nombres, declare l'analyse d'image indisponible (pas simulee) et
redige un brouillon de ticket sans diagnostic. Chaque reponse porte
`meta.backend` (`vlm`, `extractif` ou `inconnu`), le nom du modele, la version
du prompt, les appels modele/MCP et duree. Aucun chiffre d'evaluation n'est
attribue au VLM si le backend etait `extractif`.

**Modele et ressources.** `ModeleQwenVL` charge Qwen3-VL-4B-Instruct en 4 bits
(nf4, double quantification, bfloat16) de facon paresseuse, sous verrou (une
generation a la fois), redimensionne les images a 896 px et decode en glouton
pour rendre les evaluations comparables. Un chargement impossible leve
`ModeleIndisponible` (l'API repond 503, l'evaluation journalise l'incident).

**Budgets.** Un meme objet `Budget` traverse le graphe et le generateur :
6 appels modele (analyse d'image, reponse, verifications, brouillon), 3 appels
MCP, 60 secondes hors attente humaine. Les valeurs par defaut sont celles du
cahier des charges ; elles sont configurables par `MAINTIDOC_BUDGET_*`
(`Settings`, transmis a `AgentMaintiDoc`) sans changer le contrat par defaut.
Le depassement produit une reponse structuree de refus ou une erreur 429 selon
l'etape, jamais une boucle infinie.

**Latence mesuree du backend 4 bits.** Sur la RTX 5060 Laptop (sm_120), le
chargement de Qwen3-VL-4B-Instruct en nf4 prend environ 40 a 55 s et chaque
appel d'environ 150 tokens prend environ 56 s (environ 2 tokens/s), alors que
les matrices bf16 atteignent 26,5 TFLOPS sur la meme carte : le goulot vient
des noyaux bitsandbytes compatibles sm_120, pas d'une limite materielle. Les
alternatives testees (fp4 bnb, int8 bnb, bf16 avec offload CPU, torchao int8
et int4) sont toutes plus lentes ou indisponibles. L'evaluation VLM a donc ete
executee avec `--budget-secondes 1200`, en le declarant dans les metriques ; en
configuration par defaut (60 s), une demande qui enchaine reponse et
verification est refusee proprement par le budget.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Demander au modele un score de confiance | Champ non defini par le sujet, non comparable d'un modele a l'autre ; l'incertitude est nommee par des faits (source contradictoire, image illisible, citation non soutenue) |
| Ne verifier les citations que par le schema | Une citation structurellement valide peut etre inventee ou hors sujet ; le controle de soutien est un appel separe |
| Faire verifier la reponse par le meme appel que la generation | Le modele se juge lui-meme ; le prompt de verification est separe et ne voit que l'affirmation et le passage |
| Masquer le repli extractif ou renvoyer une erreur en son absence | Les tests, la demo et l'API restent utilisables hors ligne ; le repli est nomme dans les metadonnees et la documentation |
| Repli extractif presente comme un resultat du VLM | Chiffres trompeurs ; la distinction est explicite dans `meta.backend` et dans `eval/metriques_reponses.json` |

## Consequences

- Le dossier de preuves est la seule source d'information du modele : une
  citation vers un element non recupere est impossible a soutenir.
- Le repli extractif produit volontairement peu de reponses affirmees (il
  refuse ou demande une clarification des que le soutien lexical est faible) ;
  ses chiffres mesures ne sont pas ceux du VLM.
- Les prompts sont versionnes et empreintes ; modifier un prompt impose une
  nouvelle version, pas une reecriture silencieuse.
- Le modele cible est un 4B quantifie et non le 7B cite par le sujet : l'ecart
  est assume dans l'ADR 0001.
- `modele.nom` et `backend` sont exposes par l'API et l'interface : un lecteur
  sait toujours si la reponse vient du VLM ou du repli.
- Le budget par defaut de 60 s n'est pas tenu par le backend nf4 sur cette
  carte pour une reponse multi-appels : c'est une limite mesuree et affichee,
  pas un chiffre masque. Un modele plus petit ou un moteur d'inference adapte
  sm_120 reste a evaluer pour rendre le VLM utilisable en interactif.
- Mise a jour (2026-12-18) : le backend llama.cpp GGUF (ADR 0009) remplace nf4
  pour l'execution courante et tient le budget de 60 s sur secteur ; les
  chiffres nf4 ci-dessus restent l'archive de la premiere campagne.

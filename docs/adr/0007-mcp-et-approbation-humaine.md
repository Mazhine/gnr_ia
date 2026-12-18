# ADR 0007 — MCP de maintenance et approbation humaine signee

- Statut : accepte
- Date : 2026-12-17

## Contexte

Le graphe agentique doit lire l'historique d'interventions et les tickets
ouverts d'un equipement, et peut preparer un ticket de maintenance. Deux
risques structurent la decision :

- le modele de langage ne doit jamais pouvoir creer un ticket de lui-meme, ni
  en choisissant le contenu, ni en contournant une etape d'accord humain ;
- les outils de maintenance sont un service a part : ils ont leurs propres
  droits, leur propre stockage et leur propre journal, et ne peuvent pas faire
  confiance a ce que le client affirme sur l'identite de l'appelant.

Le sujet exige aussi un jeton lie a l'utilisateur et au contenu exact du
brouillon, un usage unique, une duree de vie courte et une cle d'idempotence
contre les doublons. Les budgets (3 appels MCP maximum) et le refus d'acces
inter-groupe doivent etre tenus par le code.

## Decision

**Serveur MCP dedie (FastMCP, transport Streamable HTTP).** Trois outils sont
exposes : `get_equipment_history(equipment_id, limit)`,
`get_open_tickets(equipment_id)` et
`create_ticket(equipment_id, title, description, approval_token)`. Le serveur
est joint par `maintidoc.mcp_serveur.client.ClientMCPHTTP` ; en test et en
demonstration, `ClientMCPEnProcessus` appelle le meme service sans socket.

**Identite fixee par le transport, pas par l'outil.** L'en-tete
`X-Utilisateur` est lu par un middleware ASGI (`IdentiteMiddleware`) qui pose
l'identite dans une `ContextVar` ; les outils ne prennent pas d'argument
`utilisateur`. A chaque appel, `ServiceMaintenance` reverifie les droits a
partir de `config/utilisateurs.yaml` et `config/equipements.yaml`. Un compte
sans groupe est refuse avant toute lecture, y compris sur la base fictive.

**Jeton d'approbation HMAC, lie au contenu exact.** Le jeton est calcule par
`maintidoc.mcp_serveur.jetons.signer` :

    HMAC-SHA256(secret, utilisateur | equipement | titre | description | expiration | nonce)

Le jeton est signe par le graphe **apres** l'accord humain seulement ; le
secret ne quitte jamais le processus serveur/graphe et n'est jamais montre au
modele. Toute modification d'un caractere du titre ou de la description
invalide le jeton ; changer d'utilisateur ou d'equipement aussi. La duree de
vie est de 300 secondes.

**Idempotence par nonce.** La table `tickets` conserve une colonne unique
`cle_idempotence` derivee du nonce du jeton. Rejouer le meme appel avec le
meme jeton renvoie le ticket existant avec `deja_cree = true` ; deux jetons
distincts creent deux tickets distincts. Un double clic sur « Approuver » ne
cree donc jamais de doublon, et le graphe refuse en plus une seconde reprise
sur le meme fil (`DemandeDejaTraitee`).

**Stockage et journal.** Le service de demonstration vit dans une base SQLite
`data_dir/maintenance/maintenance.db` (jeu fictif de 9 interventions et
1 ticket ouvert par equipement). Le journal d'audit `runs/audit_mcp.jsonl`
n'enregistre que des metadonnees (outil, utilisateur, equipement, identifiant
de ticket, resultat) : ni le titre, ni la description, ni la question ne sont
recopies. PostgreSQL prevu par le compose prendra le relais derriere la meme
interface.

**Budgets dans le graphe.** Le `Budget` partage par le graphe et le generateur
plafonne 3 appels MCP, 6 appels modele et 60 secondes hors attente humaine.
L'attente d'approbation est une interruption LangGraph (`interrupt()`) : elle
ne consomme pas le budget et ne bloque aucun thread serveur.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Laisser le LLM appeler `create_ticket` directement | Aucun endroit ou l'humain tranche ; le contenu du ticket serait entierement pilotable par un texte injecte |
| Jeton opaque stocke en base | Une base de jetons a maintenir et a expirer ; le HMAC lie au contenu se verifie sans etat et rend toute alteration detectable |
| Jeton signe seulement sur `ticket_id` ou le brouillon | Un identifiant ne lie pas le contenu : modifier le titre apres signature passerait |
| Faire confiance a un argument `utilisateur` envoye par le client | Un client pourrait se declarer responsable ; l'identite doit venir du transport et etre revalidee cote service |
| Journaliser le contenu pour « debug » | Fuite de donnees techniques dans un fichier non protege |

## Consequences

- L'approbation humaine est une etape obligatoire du graphe, pas une case a
  cocher dans l'interface : sans `Command(resume={"approuve": true})`, le
  serveur MCP ne recoit jamais de jeton valide.
- Un refus humain termine le graphe sans appel `create_ticket` ; l'historique
  et les tickets ouverts restent consultables.
- Le secret d'approbation est un secret de developpement dans `.env.example` ;
  il doit etre remplace par un secret injecte avant tout usage partage.
- L'en-tete `X-Utilisateur` est une identite de demonstration : une
  authentification forte (JWT, mTLS) reste hors perimetre de ce prototype.
- Le transport HTTP est teste avec un vrai serveur uvicorn sur un port libre ;
  un appel sans en-tete est refuse avant d'atteindre un outil.

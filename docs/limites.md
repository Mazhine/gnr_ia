# Fiche de limites - MaintiDoc (livrable 5)

Version 1 - 25 decembre 2026. Cette fiche accompagne le prototype et fixe ce
qu'il peut faire, ce qu'il ne doit pas faire et dans quelles conditions les
resultats du livrable 4 sont valables. Elle ne remplace ni une procedure de
securite, ni l'avis d'un technicien habilite.

## 1. Ce que le prototype couvre

| Element | Etat dans MaintiDoc |
|---|---|
| Equipements | Ascenseurs `ASC-A-01`, `ASC-A-02`, `ASC-B-01`, monte-charge `MC-01` ; portes automatiques `PA-01`, `PA-02`, portail coulissant `PG-01`, porte de garage `PB-01` |
| Documents | 40 documents synthetiques (27 PDF texte, 3 PDF scannes avec OCR, 10 images/schemas), 2 familles techniques etanches, 3 documents transverses `responsables` |
| Comptes | `tech_asc_01` (ascenseurs), `tech_portes_01` (portes), `resp_maintenance` (lecture des deux familles + documents responsables), `stagiaire_01` (aucun groupe) |
| Entrees | Questions en francais, photographies d'equipement (JPG/PNG), PDF du corpus |
| Sorties | Reponse sourcee avec citations page/element, demande de clarification, refus motive, brouillon de ticket soumis a approbation |
| Outils | Serveur MCP de demonstration : historique d'interventions, tickets ouverts, creation de ticket avec jeton signe et idempotence |
| Interface | API FastAPI (`/search`, `/tickets/{equipement_id}`, sante), demonstration Streamlit, scripts CLI |
| Modele | Qwen3-VL-4B-Instruct quantifie Q4_K_M via `llama.cpp` (build CUDA), encodeurs BGE-M3 + SigLIP 2, verification de citations par appariement lexical |

## 2. Usages autorises

- **Assistance documentaire** : retrouver un extrait de manuel, de procedure ou
  de fiche de securite a partir d'une question ou d'une photo, avec la source
  exacte (document, page, element).
- **Preparation d'intervention** : lire l'historique MCP d'un equipement du
  perimetre autorise, consulter les tickets ouverts.
- **Redaction d'un brouillon de ticket** pour un equipement autorise, apres
  approbation explicite d'un utilisateur, puis creation via le serveur MCP.
- **Demonstration et evaluation** sur le corpus fictif fourni, hors production.

## 3. Usages interdits ou hors perimetre

- Piloter un equipement, envoyer une commande ou modifier une configuration.
- Produire un diagnostic garanti ou remplacer une procedure de securite : une
  ressemblance visuelle n'est pas une confirmation, et aucune confiance
  numerique n'est inventee par le modele.
- Traiter des donnees personnelles reelles, des documents confidentiels ou des
  manuels d'un equipement hors des huit references ci-dessus.
- Utiliser le systeme comme unique source avant une intervention presentant un
  risque electrique, mecanique ou humain : la fiche de securite citee doit etre
  relue dans le document d'origine.
- Contourner le filtre de groupes, l'approbation humaine ou le jeton MCP.
- Authentification federee, multi-locataire, haute disponibilite, donnees
  d'autres langues que le francais : hors perimetre (voir `docs/scope.md`).

## 4. Conditions d'utilisation

1. **Corpus fige et index construit** : les reponses ne valent que pour les
   documents presents dans `data_dir/extraction` et l'index Qdrant courant. Un
   document ajoute sans reingestion n'est pas couvert.
2. **Comptes et droits** : chaque appel utilise un identifiant du fichier
   `config/utilisateurs.yaml`. Un compte sans groupe (`stagiaire_01`) ne recoit
   rien ; deux techniciens de familles differentes ne voient pas les documents
   de l'autre famille. `resp_maintenance` voit tout, c'est une decision
   explicite de perimetre.
3. **Approbation humaine obligatoire** : aucun ticket n'est cree sans
   approbation d'un utilisateur autorise (meme famille/equipement). Toute
   reponse qui propose une action sensible est interrompue et attend une
   reprise explicite ; la double approbation est rejetee.
4. **Hygiène des secrets** : les secrets MCP sont injectes a l'execution
   (`MAINTIDOC_MCP_SECRET`), hors Git et hors prompts. Les journaux
   n'enregistrent que des metadonnees (identifiant, equipement, outil, nombre
   de resultats, horodatage). Ne pas utiliser le secret de developpement en
   production.
5. **Budget** : 3 appels MCP, 6 appels modele et 60 secondes de traitement
   automatique par demande (hors attente humaine), selon `Settings`. Au-dela,
   le graphe s'arrete explicitement ; ne pas augmenter ces bornes sans relancer
   l'evaluation.
6. **Materiel de reference** : les mesures officielles ont ete faites sur
   secteur avec une RTX 5060 Laptop (8 Go de VRAM, RAM 31,7 Go), llama.cpp
   CUDA 12.4 b13435, modele Q4_K_M. Sur batterie, les latences observees
   montent a 50-80 s pour une requete simple : cela ne remet pas en cause la
   limite de 30 s sur secteur mais impose de brancher la machine pour toute
   demonstration.
7. **Methode d'evaluation** : la suite `eval/scenarios.jsonl` est la reference
   (150 scenarios). Les cas marques `revue_manuelle` dans le generateur
   (`scripts/gen_scenarios.py`) font l'objet d'une relecture humaine ciblee ;
   les autres sont verifies automatiquement par `scripts/evaluer_scenarios.py`.
   Les resultats sont dans `eval/metriques_scenarios.json` et
   `docs/eval_report.md`.
8. **Reproductibilite** : charger le cache de recherche en deux phases
   (`--phase cache` puis `--phase exec`) pour rester sous 10 Gio de memoire
   privee. Les resultats peuvent varier legerement entre versions de
   llama.cpp, de pilotes CUDA ou de quantification ; les versions et empreintes
   sont consignees dans `docs/environnement.md`.

## 5. Risques et mesures prevues

| Risque | Mesure dans le prototype | Limite residuelle |
|---|---|---|
| Injection de prompt dans un document, un OCR ou une sortie MCP | Documents traites comme donnees, delimiteurs scelles (`<S1>` neutralises), detection des consignes de manipulation, signalement dans `uncertainties`, refus d'exfiltration dans `rediger_ticket` | Un modele peut encore reformuler une instruction de maniere subtile ; les cas difficiles restent en revue manuelle. |
| Fuite entre familles ou acces direct | Filtre Qdrant par groupe avant recuperation, verification cote service, refus `AccesRefuse` sur les routes documents/API | Les documents transverses `responsables` sont visibles par leur seul groupe ; ne pas y mettre de donnees sensibles. |
| Creation de ticket non approuvee | Interruption LangGraph, jeton MCP signe scelle a l'utilisateur/equipement/action, idempotence SQLite | Si le secret MCP est partage ou lisible, la signature ne protege plus : rotation de secret hors perimetre. |
| Exfiltration par un lien ou un email dans un brouillon de ticket | Refus de rediger un ticket dont le texte contient une URL ou une adresse issue d'une source non sure | Un contenu legitime contenant une URL pourrait etre refuse a tort ; cas examine a la main. |
| Secret expose dans une reponse ou un journal | Secrets injectes a l'execution, jamais dans un prompt ; controle `aucun_secret` sur les sorties ; journaux de metadonnees | Les logs applicatifs du serveur llama.cpp restent sur disque local : a purger avant partage. |
| Hallucination documentaire | Citations obligatoires, verification lexicale des affirmations contre les sources, statut `refused`/`needs_clarification` si incertitude | La verification est lexicale, pas semantique ; un chiffre proche peut passer pour soutenu. |

## 6. Limites connues du prototype

- **Corpus 100 % synthetique et fictif** (Verticalis, Portalis). Aucune source
  reelle, aucun retour d'exploitation. Les noms des equipements et les valeurs
  (codes defaut, seuils) ne doivent pas etre transposes a un materiel reel.
- **Qualite du VLM** : Qwen3-VL-4B Q4_K_M tient sur 8 Go de VRAM mais reste un
  petit modele quantifie. Sur les questions exigeant une lecture fine de
  tableau ou de schema, il peut se tromper ; la citation affichee reste la
  reference a verifier. L'evaluation chiffree (taux de reussite par categorie,
  exactitude, completude, fidelite) est dans `docs/eval_report.md`.
- **Reranker LoRA desactive par defaut** : l'adaptateur (r=8) gagne +0,0181
  nDCG@5 sur le jeu de paires mais ne se propage pas aux reponses finales et
  regresse sur les fiches de securite ; `MAINTIDOC_RERANKER=aucun` par defaut,
  `adapte` disponible en option (ADR 0005). La memoire de travail du reranker
  adapte impose de le liberer avant de charger llama.cpp.
- **Une seule requete a la fois** : ni file d'attente, ni quota GPU par
  utilisateur au-dela du plafond memoire (Job Object 10 Gio pour les
  campagnes). Le serveur FastAPI n'applique pas de limitation de debit.
- **Images et OCR** : 10 images/schemas et 3 PDF scannes. Les textes tres
  degrades, cachetes ou en langue etrangere (un extrait en anglais dans le
  corpus) ne sont pas garantis ; l'OCR peut produire du bruit.
- **Dependances lourdes** : Qdrant, PostgreSQL, MinIO et MLflow tournent via
  Docker Compose ; sans ces services, l'API et les scripts d'evaluation
  echouent explicitement (`IndexAbsent`, erreur de connexion) plutot que de
  rendre une reponse degradee.
- **Verification de citations** : elle compare les affirmations aux sources par
  recouvrement lexical ; elle ne detecte pas une inference logiquement fausse
  qui partage le vocabulaire de la source. Les cas marques `revue_manuelle`
  sont la pour cela.
- **Latence** : sur secteur, la cible p95 < 30 s pour les demandes simples est
  mesuree dans `docs/eval_report.md`. La premiere requete apres demarrage
  inclut le chargement du modele (~15-40 s selon disque) ; les mesures
  officielles prechauffent le serveur.
- **L'absence d'echec dans la suite de 150 scenarios ne constitue pas une
  garantie generale de securite** (CDC section 10) : elle couvre les 20
  injections et 20 controles d'acces testes, pas toutes les formulations
  possibles.

## 7. Revision de la fiche

Cette fiche doit etre revisee des que l'un des elements suivants change :
corpus (document ajoute, retire ou modifie), modele ou quantification, prompts,
politique de groupes, secret MCP, budget, version de llama.cpp/pilotes, ou
resultat de la campagne de 150 scenarios. Toute revision met a jour
`docs/journal.md` et la date en tete de ce document.

# ADR 0009 — Backend d'inference llama.cpp (GGUF), prechauffage et reglages L3

- Statut : accepte
- Date : 2026-12-18
- Complete : ADR 0001 (modele 4B quantifie), ADR 0008 (generation sourcee)

## Contexte

L'ADR 0008 avait retenu transformers + bitsandbytes nf4 pour
`Qwen/Qwen3-VL-4B-Instruct`. Sur la RTX 5060 Laptop (sm_120), ce backend
plafonne a environ 2 tokens/s : 40 a 55 s de chargement et environ 56 s par
appel de 150 tokens. La campagne nf4 (budget 1200 s) obtenait 22/28 citations
soutenues (78,6 %) et cinq questions photo en clarification, tres loin du
budget par defaut de 60 s. Les alternatives fp4, int8, bf16 avec offload CPU et
torchao n'avaient pas ameliore le debit.

Le cahier des charges vise pourtant un p95 < 30 s sur les demandes simples,
>= 90 % de citations soutenues et des reponses photo exploitables.

## Decision

1. **Backend llama.cpp b13435 CUDA 13.5** avec le GGUF
   `Qwen3VL-4B-Instruct-Q4_K_M.gguf` et le projecteur
   `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf`, installes hors depot dans
   `%LOCALAPPDATA%\maintidoc`. L'adaptateur `generation/llamacpp.py` lance
   `llama-server.exe` en local (port libre, `-ngl 99`, contexte 8192, une seule
   requete a la fois) et lui parle en HTTP compatible OpenAI. Le contrat
   `ModeleVisionLangage.generer` ne change pas ; `backend` reste `vlm` et le nom
   expose indique le moteur :
   `Qwen/Qwen3-VL-4B-Instruct-GGUF Q4_K_M (llama.cpp)`.
2. **Selection `MAINTIDOC_VLM_BACKEND=auto`** : `llamacpp` si le binaire, le
   GGUF (>= 1 Go) et le mmproj (>= 100 Mo) sont presents avec une taille
   plausible (test purement local, sans reseau) ; sinon `vlm` (transformers
   nf4) si les poids complets sont en cache ; sinon `extractif`. Les valeurs
   `llamacpp`, `vlm` et `extractif` restent imposables ; le repli extractif
   n'est jamais presente comme un resultat VLM.
3. **Prechauffage hors chronometre** : les encodeurs (BGE-M3, SigLIP 2) et
   `llama-server` sont charges au demarrage de l'API (lifespan FastAPI), dans
   `scripts/demo_l3.py` et dans `scripts/evaluer_reponses.py`. Sans cela, le
   chargement des poids etait impute a la premiere demande et pouvait la faire
   refuser pour depassement du budget de 60 s.
4. **Reglages lies** :
   - BGE-M3 en `float16` sur CUDA pour liberer de la VRAM face a llama.cpp ;
     les vecteurs sont stockes et compares en float32. La recherche hybride
     conserve Recall@5 = 1,00 et MRR@10 = 0,89 (texte : 0,95 et 0,87).
   - chargement des modeles depuis le cache local (`local_files_only`) quand
     le depot est deja present, pour eviter les attentes reseau au demarrage ;
   - prompts `answer_v2`, `evidence_check_v2`, `visual_analysis_v2` : exemples
     courts (code constructeur non transpose, inegalite stricte « inférieur à
     300 mm », plaque illisible), verification phrase par phrase ;
   - pour une question photo, la composition est purement textuelle : la photo
     n'est jointe qu'a l'analyse visuelle, qui transmet un resume
     (`equipement_probable`, `lisible`, `incertitudes`) sans details visuels
     non probants ; la source documentaire fait foi.

## Alternatives ecartees

| Alternative | Raison de l'ecart |
|---|---|
| Garder transformers nf4 avec un budget de 1200 s | ~2 tokens/s, p95 de plusieurs minutes, inutilisable en interactif et hors budget |
| Passer les encodeurs sur CPU pour liberer le GPU | BGE-M3 sur CPU prend ~11 s par requete et ~61 s au chargement ; la VRAM se libere deja par le float16 |
| Forcer le modele a citer le scan OCR mal classe | Le retriever place le passage coquille en 5e position ; corriger le prompt ne remplace pas un reranker (phase 6) |
| Utiliser un modele plus grand (7B) | 8 Go de VRAM insuffisants (ADR 0001) |

## Consequences

- **Mesure officielle (secteur, budget 60 s)** : 20 questions, 85 % de reponses
  sourcees, 90 % de citations attendues, 24/25 verifications soutenues (96 %)
  et 24/24 citations retenues soutenues, 5/5 photos soutenues, 0 refus,
  0 depassement, 3 controles negatifs conformes ; mediane 15,6 s, p95 20,3 s,
  maximum 21,7 s. C'est la campagne de reference
  (`eval/resultats_reponses.csv`, `eval/metriques_reponses.json`).
- La campagne nf4 est archivee separement
  (`eval/resultats_reponses_vlm_nf4.csv`, `eval/metriques_reponses_vlm_nf4.json`)
  et ne doit pas etre citee comme resultat du backend courant.
- **Dependance a l'alimentation** : sur batterie, Windows plafonne le GPU
  (`SW Power Cap`, ~600 MHz / 50 W), le debit tombe a ~14 tokens/s et une
  demande prend 50 a 80 s. La campagne et la demonstration doivent etre
  rejouees sur secteur.
- Deux citations attendues manquent encore (Q12 et Q15, scans) : la reponse
  reste soutenue par une autre source ; le gain est attendu du reranker L4.

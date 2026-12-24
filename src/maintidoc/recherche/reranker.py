"""Reranker cross-encoder BGE-reranker-v2-m3, d'origine ou adapte en LoRA.

Le meme formatage de passage est utilise pour l'entrainement
(``scripts/gen_dataset_reranker.py``), l'inference et l'evaluation : sans cela
le modele adapterait une distribution de texte differente de celle qu'il voit
en production. Le passage contient le titre du document, la section et le
texte brut de l'element (paragraphe, tableau ou page OCR).

Le module n'importe torch qu'au chargement effectif du modele : les tests
unitaires de la recherche et du reste de l'application n'ont pas a payer 2 Go
de VRAM pour verifier la fusion RRF.
"""

from __future__ import annotations

import gc
from dataclasses import replace
from pathlib import Path
from typing import Any

from maintidoc.recherche.fusion import Resultat

NOM_MODELE = "BAAI/bge-reranker-v2-m3"
LONGUEUR_MAX = 512
MODES = ("aucun", "origine", "adapte")


def formater_passage(titre: str, section: str, texte: str) -> str:
    """Formate un element en passage pour le cross-encoder.

    Le titre est toujours present ; la section n'est ajoutee que si elle
    apporte une information que le titre ne contient deja pas (les documents
    du corpus repetent souvent le titre en section racine).
    """
    titre_propre = " ".join(titre.split()) or "Document sans titre"
    section_propre = " ".join(section.split())
    corps = texte.strip()
    if section_propre and section_propre.lower() not in titre_propre.lower():
        return f"{titre_propre} — {section_propre}\n{corps}"
    return f"{titre_propre}\n{corps}"


def _en_cache(repo_id: str) -> bool:
    """Vrai si les poids sont deja en cache local (evite un appel reseau)."""
    try:
        from huggingface_hub import scan_cache_dir

        return any(
            depot.repo_id == repo_id or depot.repo_id.endswith("/" + repo_id)
            for depot in scan_cache_dir().repos
        )
    except Exception:
        return False


class Reranker:
    """Scoring et reclassement des candidats par un cross-encoder.

    ``mode`` vaut ``origine`` (poids BGE-reranker-v2-m3 seuls) ou ``adapte``
    (meme base + adaptateur LoRA PEFT). L'adaptateur n'occupe que quelques
    dizaines de Mo ; la base est chargee en float16/bf16 pour rester sous la
    contrainte memoire de la carte.
    """

    def __init__(
        self,
        mode: str = "origine",
        adaptateur: Path | None = None,
        modele: str = NOM_MODELE,
        appareil: str = "cuda",
        dtype: str = "float16",
    ) -> None:
        if mode not in ("origine", "adapte"):
            raise ValueError(f"mode de reranker inconnu : {mode}")
        if mode == "adapte" and (adaptateur is None or not adaptateur.exists()):
            raise FileNotFoundError(f"adaptateur LoRA introuvable : {adaptateur}")
        self.mode = mode
        self.adaptateur = adaptateur
        self._modele_nom = modele
        self._appareil = appareil
        self._dtype = dtype
        self._modele: Any = None
        self._tokeniseur: Any = None

    def _charger(self) -> tuple[Any, Any]:
        if self._modele is not None and self._tokeniseur is not None:
            return self._modele, self._tokeniseur
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        local = _en_cache(self._modele_nom)
        if self._dtype == "bfloat16":
            type_torch = torch.bfloat16
        elif self._dtype == "float16":
            type_torch = torch.float16
        else:
            type_torch = torch.float32
        tokeniseur = AutoTokenizer.from_pretrained(
            self._modele_nom, local_files_only=local
        )
        base = AutoModelForSequenceClassification.from_pretrained(
            self._modele_nom,
            dtype=type_torch,
            local_files_only=local,
        )
        if self.mode == "adapte":
            from peft import PeftModel

            assert self.adaptateur is not None
            modele = PeftModel.from_pretrained(base, str(self.adaptateur))
            modele = modele.to(self._appareil)
        else:
            modele = base.to(self._appareil)
        modele.eval()
        self._modele = modele
        self._tokeniseur = tokeniseur
        return modele, tokeniseur

    def scores(self, question: str, passages: list[str], lot: int = 8) -> list[float]:
        """Retourne un logit par passage, dans l'ordre fourni."""
        if not passages:
            return []
        modele, tokeniseur = self._charger()
        import torch

        resultats: list[float] = []
        with torch.inference_mode():
            for debut in range(0, len(passages), lot):
                morceau = passages[debut : debut + lot]
                lots = tokeniseur(
                    [question] * len(morceau),
                    morceau,
                    padding=True,
                    truncation=True,
                    max_length=LONGUEUR_MAX,
                    return_tensors="pt",
                )
                lots = {cle: valeur.to(self._appareil) for cle, valeur in lots.items()}
                logits = modele(**lots).logits.view(-1)
                resultats.extend(float(valeur) for valeur in logits.float().cpu().tolist())
        return resultats

    def reclasser(self, question: str, resultats: list[Resultat]) -> list[Resultat]:
        """Reclasse les resultats par score decroissant du cross-encoder.

        Le score du resultat est remplace par le logit du reranker pour rendre
        le classement auditable. A score egal, l'ordre de la fusion RRF est
        conserve (tri stable).
        """
        if not resultats or not question.strip():
            return list(resultats)
        passages = [
            formater_passage(resultat.titre, resultat.section, resultat.texte)
            for resultat in resultats
        ]
        scores = self.scores(question, passages)
        ordonnes = sorted(
            range(len(resultats)), key=lambda index: (-scores[index], index)
        )
        return [
            replace(resultats[index], score=scores[index])
            for index in ordonnes
        ]

    def liberer(self) -> None:
        self._modele = None
        self._tokeniseur = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass

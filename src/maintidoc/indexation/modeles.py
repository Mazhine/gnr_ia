"""Encodeurs texte et image.

Un seul point de chargement, pour que l'API, les scripts et l'evaluation
utilisent exactement les memes poids et les memes reglages. Les modeles sont
charges paresseusement : importer ce module ne reserve pas 3 Go de memoire.

Le texte est encode par BGE-M3 (impose par le cahier des charges : « BGE-M3 ou
modele multilingue comparable »). L'encodeur texte-image n'est pas impose ; il
est choisi par benchmark (voir ``scripts/benchmark_vision.py``).
"""

from __future__ import annotations

import gc
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

# SigLIP 2 encode le texte sur 64 tokens : au-dela, la question est tronquee.
# Nos questions tiennent en une phrase, mais la limite est documentee pour ne
# pas surprendre en semaine 5 avec des questions plus longues.
LONGUEUR_MAX_SIGLIP = 64

Vecteurs = NDArray[np.float32]


def _en_cache(repo_id: str) -> bool:
    """Vrai si le depot est deja dans le cache local de Hugging Face.

    Charge sans le reseau : sans ce drapeau, chaque demarrage attend les
    delais d'expiration du Hub (environ 15 s) avant de se rabattre sur le
    cache. Un depot absent garde le telechargement normal.
    """
    try:
        from huggingface_hub import scan_cache_dir

        return any(
            depot.repo_id == repo_id or depot.repo_id.endswith("/" + repo_id)
            for depot in scan_cache_dir().repos
        )
    except Exception:
        return False


class EncodeurVision(Protocol):
    """Contrat commun aux candidats texte-image du benchmark."""

    nom: str
    dimension: int
    licence: str
    pic_memoire_mo: float

    def preparer(self) -> None: ...

    def encoder_images(self, chemins: list[Path], lot: int = 8) -> Vecteurs: ...

    def encoder_textes(self, textes: list[str], lot: int = 16) -> Vecteurs: ...

    def liberer(self) -> None: ...



@dataclass(frozen=True)
class MesureEncodage:
    secondes: float
    memoire_pic_mo: float


class EncodeurTexte:
    """BGE-M3 en dense. Le sparse lexical est calcule a part (indexation.sparse)."""

    nom = "BAAI/bge-m3"
    dimension = 1024

    def __init__(self, appareil: str = "cuda", dtype: str | None = None) -> None:
        self._appareil = appareil
        # BGE-M3 en float32 pese 2,3 Go : avec llama.cpp (4,5 Go) sur une
        # carte de 8 Go, il ne reste presque plus de memoire pour les tampons
        # de calcul. En float16 (1,2 Go, pratique recommandee pour BGE-M3) on
        # libere plus d'un gigaoctet sans changer les vecteurs stockes, qui
        # restent convertis en float32.
        self._dtype = dtype or ("float16" if appareil == "cuda" else "float32")
        self._modele: Any = None

    def _charger(self) -> Any:
        if self._modele is None:
            import torch
            from sentence_transformers import SentenceTransformer

            type_torch = torch.float16 if self._dtype == "float16" else torch.float32
            self._modele = SentenceTransformer(
                self.nom,
                device=self._appareil,
                model_kwargs={"torch_dtype": type_torch},
                local_files_only=_en_cache(self.nom),
            )
        return self._modele

    def encoder(self, textes: list[str], lot: int = 16) -> Vecteurs:
        modele = self._charger()
        vecteurs = modele.encode(
            textes,
            batch_size=lot,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return np.asarray(vecteurs, dtype=np.float32)

    def liberer(self) -> None:
        self._modele = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


class EncodeurVisionSigLIP2:
    """SigLIP 2 base, multilingue, sans code distant (transformers natif)."""

    nom = "google/siglip2-base-patch16-224"
    dimension = 768
    licence = "Apache-2.0"

    def __init__(self, appareil: str = "cuda") -> None:
        self._appareil = appareil
        self._modele: Any = None
        self._processeur: Any = None
        self.pic_memoire_mo = 0.0

    def _charger(self) -> tuple[Any, Any]:
        if self._modele is None or self._processeur is None:
            import torch
            from transformers import AutoModel, AutoProcessor

            local = _en_cache(self.nom)
            self._processeur = AutoProcessor.from_pretrained(self.nom, local_files_only=local)
            self._modele = (
                AutoModel.from_pretrained(self.nom, dtype=torch.float16, local_files_only=local)
                .to(self._appareil)
                .eval()
            )
            if self._appareil == "cuda":
                self.pic_memoire_mo = torch.cuda.max_memory_allocated() / 1024 / 1024
        return self._modele, self._processeur

    def preparer(self) -> None:
        self._charger()

    def encoder_images(self, chemins: list[Path], lot: int = 8) -> Vecteurs:
        modele, processeur = self._charger()
        import torch
        from PIL import Image

        vecteurs: list[np.ndarray] = []
        for debut in range(0, len(chemins), lot):
            images = [Image.open(chemin).convert("RGB") for chemin in chemins[debut : debut + lot]]
            with torch.no_grad():
                entrees = processeur(images=images, return_tensors="pt")["pixel_values"]
                sortie = modele.get_image_features(
                    pixel_values=entrees.to(self._appareil, dtype=torch.float16)
                )
            # transformers 5 renvoie parfois un objet de sortie au lieu du tenseur.
            tenseur = getattr(sortie, "pooler_output", sortie)
            vecteurs.append(tenseur.float().cpu().numpy())
            for image in images:
                image.close()
        return _normaliser(np.concatenate(vecteurs, axis=0))

    def encoder_textes(self, textes: list[str], lot: int = 16) -> Vecteurs:
        modele, processeur = self._charger()
        import torch

        vecteurs: list[np.ndarray] = []
        for debut in range(0, len(textes), lot):
            morceau = textes[debut : debut + lot]
            with torch.no_grad():
                entrees = processeur(
                    text=morceau,
                    padding="max_length",
                    truncation=True,
                    max_length=LONGUEUR_MAX_SIGLIP,
                    return_tensors="pt",
                )
                sortie = modele.get_text_features(
                    **{cle: valeur.to(self._appareil) for cle, valeur in entrees.items()}
                )
            tenseur = getattr(sortie, "pooler_output", sortie)
            vecteurs.append(tenseur.float().cpu().numpy())
        return _normaliser(np.concatenate(vecteurs, axis=0))

    def liberer(self) -> None:
        self._modele = None
        self._processeur = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


class EncodeurVisionCLIPMultilingue:
    """CLIP ViT-B/32 pour l'image, projection multilingue pour le texte.

    C'est la solution historique de sentence-transformers : deux modeles, un
    espace commun de 512 dimensions. Le second modele ne produit que du texte.
    """

    nom = "clip-ViT-B-32 + clip-ViT-B-32-multilingual-v1"
    dimension = 512
    licence = "Apache-2.0"

    def __init__(self, appareil: str = "cuda") -> None:
        self._appareil = appareil
        self._images: Any = None
        self._textes: Any = None
        self.pic_memoire_mo = 0.0

    def _charger(self) -> tuple[Any, Any]:
        if self._images is None or self._textes is None:
            from sentence_transformers import SentenceTransformer

            local = _en_cache("clip-ViT-B-32")
            self._images = SentenceTransformer(
                "clip-ViT-B-32", device=self._appareil, local_files_only=local
            )
            self._textes = SentenceTransformer(
                "clip-ViT-B-32-multilingual-v1",
                device=self._appareil,
                local_files_only=_en_cache("clip-ViT-B-32-multilingual-v1"),
            )
            try:
                import torch

                self.pic_memoire_mo = torch.cuda.max_memory_allocated() / 1024 / 1024
            except Exception:
                self.pic_memoire_mo = 0.0
        return self._images, self._textes

    def preparer(self) -> None:
        self._charger()

    def encoder_images(self, chemins: list[Path], lot: int = 8) -> Vecteurs:
        modele, _ = self._charger()
        from PIL import Image

        images = [Image.open(chemin).convert("RGB") for chemin in chemins]
        try:
            vecteurs = modele.encode(images, batch_size=lot, normalize_embeddings=True)
        finally:
            for image in images:
                image.close()
        return _normaliser(np.asarray(vecteurs, dtype=np.float32))

    def encoder_textes(self, textes: list[str], lot: int = 16) -> Vecteurs:
        _, modele = self._charger()
        vecteurs = modele.encode(textes, batch_size=lot, normalize_embeddings=True)
        return _normaliser(np.asarray(vecteurs, dtype=np.float32))

    def liberer(self) -> None:
        self._images = None
        self._textes = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


def _normaliser(vecteurs: np.ndarray) -> Vecteurs:
    normes = np.linalg.norm(vecteurs, axis=1, keepdims=True)
    return np.asarray(vecteurs / np.maximum(normes, 1e-12), dtype=np.float32)


def creer_encodeur_vision(nom: str, appareil: str = "cuda") -> EncodeurVision:
    if nom == "siglip2":
        return EncodeurVisionSigLIP2(appareil)
    if nom == "clip-multilingue":
        return EncodeurVisionCLIPMultilingue(appareil)
    raise ValueError(f"encodeur visuel inconnu : {nom}")


def chronometrer(
    fonction: object, *args: object, **kwargs: object
) -> tuple[object, MesureEncodage]:
    """Execute et mesure, sans masquer les erreurs du modele."""
    import torch

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    debut = time.perf_counter()
    resultat = fonction(*args, **kwargs)  # type: ignore[operator]
    secondes = time.perf_counter() - debut
    memoire = torch.cuda.max_memory_allocated() / 1024 / 1024 if torch.cuda.is_available() else 0.0
    return resultat, MesureEncodage(secondes=secondes, memoire_pic_mo=memoire)

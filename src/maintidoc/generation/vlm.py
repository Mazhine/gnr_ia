"""Adaptateur d'inference du modele vision-langage.

Le modele retenu est Qwen3-VL-4B-Instruct en quantification 4 bits (ADR 0001) :
un 7B ne tient pas confortablement dans les 8 Go de la RTX 5060 Laptop. Tout
l'appel au modele passe par ``ModeleVisionLangage.generer`` : changer de modele
ou passer a un serveur d'inference ne demande pas de toucher au generateur, au
verificateur ni au graphe.

La generation est deterministe (decodage glouton) pour que deux evaluations du
meme jeu soient comparables. Les images sont redimensionnees avant l'appel :
c'est une limite de pixels explicite, pas un effet de bord du processeur.
"""

from __future__ import annotations

import gc
import io
import threading
from pathlib import Path
from typing import Any, Protocol

from PIL import Image


class ModeleVisionLangage(Protocol):
    nom: str

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str: ...

    def liberer(self) -> None: ...


class ModeleIndisponible(RuntimeError):
    """Le modele n'a pas pu etre charge (memoire, poids absents, CUDA)."""


class ModeleQwenVL:
    """Qwen3-VL-4B-Instruct en 4 bits, charge paresseusement.

    Le verrou evite deux generations concurrentes sur 8 Go : l'API FastAPI peut
    traiter plusieurs requetes, la carte graphique n'en tient qu'une.
    """

    backend = "vlm"

    def __init__(
        self,
        nom: str = "Qwen/Qwen3-VL-4B-Instruct",
        *,
        quantification: str = "4bit",
        device_map: str = "auto",
        taille_max_image: int = 896,
    ) -> None:
        self.nom = nom
        self.quantification = quantification
        self.device_map = device_map
        self.taille_max_image = taille_max_image
        self._modele: Any = None
        self._processeur: Any = None
        self._verrou = threading.Lock()

    @property
    def charge(self) -> bool:
        return self._modele is not None

    def _charger(self) -> tuple[Any, Any]:
        if self._modele is not None and self._processeur is not None:
            return self._modele, self._processeur
        try:
            import torch
            from transformers import AutoProcessor, Qwen3VLForConditionalGeneration

            kwargs: dict[str, Any] = {}
            if torch.cuda.is_available() and self.quantification == "4bit":
                from transformers import BitsAndBytesConfig

                kwargs["quantization_config"] = BitsAndBytesConfig(
                    load_in_4bit=True,
                    bnb_4bit_quant_type="nf4",
                    bnb_4bit_compute_dtype=torch.bfloat16,
                    bnb_4bit_use_double_quant=True,
                )
                kwargs["device_map"] = self.device_map
                kwargs["dtype"] = torch.bfloat16
            self._processeur = AutoProcessor.from_pretrained(self.nom)
            self._modele = Qwen3VLForConditionalGeneration.from_pretrained(
                self.nom,
                use_safetensors=True,
                **kwargs,
            )
            self._modele.eval()
        except Exception as erreur:
            self._modele = None
            self._processeur = None
            gc.collect()
            raise ModeleIndisponible(
                f"chargement de {self.nom} impossible : {type(erreur).__name__}: {erreur}"
            ) from erreur
        return self._modele, self._processeur

    def generer(
        self,
        systeme: str,
        utilisateur: str,
        *,
        images: list[bytes | Path] | None = None,
        max_new_tokens: int = 400,
    ) -> str:
        with self._verrou:
            modele, processeur = self._charger()
            import torch

            images_pil = [self._charger_image(source) for source in (images or [])]
            contenu: list[dict[str, Any]] = [
                {"type": "image"} for _ in images_pil
            ]
            contenu.append({"type": "text", "text": utilisateur})
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": [{"type": "text", "text": systeme}]},
                {"role": "user", "content": contenu},
            ]
            try:
                texte = processeur.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
            except Exception:
                # Certains gabarits n'acceptent qu'un contenu textuel pour le
                # role system : on injecte alors la consigne en tete du message
                # utilisateur, sans perdre son role.
                messages = [
                    {
                        "role": "user",
                        "content": [
                            *({"type": "image"} for _ in images_pil),
                            {"type": "text", "text": f"{systeme}\n\n{utilisateur}"},
                        ],
                    }
                ]
                texte = processeur.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )

            entrees = processeur(
                text=[texte],
                images=images_pil or None,
                return_tensors="pt",
            )
            appareil = next(modele.parameters()).device
            entrees = {cle: valeur.to(appareil) for cle, valeur in entrees.items()}
            with torch.inference_mode():
                sortie = modele.generate(
                    **entrees,
                    max_new_tokens=max_new_tokens,
                    do_sample=False,
                )
            nouveaux = sortie[:, entrees["input_ids"].shape[1] :]
            texte_sortie = processeur.batch_decode(nouveaux, skip_special_tokens=True)[0]
            for image in images_pil:
                image.close()
            return str(texte_sortie).strip()

    def _charger_image(self, source: bytes | Path) -> Image.Image:
        image = (
            Image.open(io.BytesIO(source))
            if isinstance(source, bytes)
            else Image.open(source)
        )
        image = image.convert("RGB")
        # Limite de pixels : sur 8 Go, une photo 4000 px consomme des milliers
        # de tokens visuels et fait basculer le cache KV en memoire partagee.
        image.thumbnail((self.taille_max_image, self.taille_max_image))
        return image

    def liberer(self) -> None:
        self._modele = None
        self._processeur = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

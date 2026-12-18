"""Choix du backend de generation, explicite et visible.

Quatre valeurs sont acceptees par ``MAINTIDOC_VLM_BACKEND`` :

- ``llamacpp`` : impose le serveur GGUF local Qwen3-VL-4B (le plus rapide sur
  la RTX 5060, voir ADR 0009) ;
- ``vlm`` : impose le modele vision-langage charge par transformers (echec
  visible s'il manque) ;
- ``extractif`` : impose le repli deterministe ;
- ``auto`` (defaut) : utilise llama.cpp si le binaire et les poids GGUF sont
  presents, sinon transformers si des poids complets sont en cache, sinon le
  repli extractif. Le choix est journalise et expose dans les metadonnees.

Le mode ``auto`` ne fait aucun appel reseau : il inspecte les fichiers locaux.
Un modele a moitie telecharge ne doit pas etre pris pour un modele disponible.
"""

from __future__ import annotations

import logging

from maintidoc.config import Settings
from maintidoc.generation.extractif import ModeleExtractif
from maintidoc.generation.llamacpp import ModeleServeurLlamaCpp
from maintidoc.generation.vlm import ModeleQwenVL, ModeleVisionLangage

TAILLE_MINIMALE_POIDS = 1_500 * 1024 * 1024  # 1,5 Go : un 4B quantifie fait plus.
JOURNAL = logging.getLogger(__name__)


def poids_presents(repo_id: str) -> bool:
    """Vrai si le cache contient des poids safetensors complets et plausibles."""
    try:
        from huggingface_hub import scan_cache_dir
    except ImportError:
        return False
    try:
        cache = scan_cache_dir()
    except Exception:
        return False
    for depot in cache.repos:
        if depot.repo_id != repo_id or depot.repo_type != "model":
            continue
        for revision in depot.revisions:
            poids = [
                fichier
                for fichier in revision.files
                if fichier.file_name.endswith(".safetensors")
            ]
            if poids and sum(fichier.size_on_disk for fichier in poids) >= TAILLE_MINIMALE_POIDS:
                return True
    return False


def llamacpp_pret(parametres: Settings) -> bool:
    """Vrai si le binaire, le GGUF et le mmproj sont presents et plausibles."""
    return parametres.llamacpp_pret


def _est_windows() -> bool:
    import os

    return os.name == "nt"


def _creer_llamacpp(parametres: Settings) -> ModeleServeurLlamaCpp:
    executable = parametres.llamacpp_dir / (
        "llama-server.exe" if _est_windows() else "llama-server"
    )
    return ModeleServeurLlamaCpp(
        parametres.llamacpp_models_dir / parametres.llamacpp_modele,
        parametres.llamacpp_models_dir / parametres.llamacpp_mmproj,
        executable,
        contexte=parametres.llamacpp_contexte,
        ngl=parametres.llamacpp_ngl,
        threads=parametres.llamacpp_threads,
        timeout_demarrage=parametres.llamacpp_timeout_demarrage,
        journal=parametres.cache_dir / "llamacpp-server.log",
    )


def creer_modele(parametres: Settings) -> ModeleVisionLangage:
    choix = (parametres.vlm_backend or "auto").strip().lower()
    if choix == "llamacpp":
        return _creer_llamacpp(parametres)
    if choix == "vlm":
        return ModeleQwenVL(
            parametres.vlm_nom, quantification=parametres.vlm_quantification
        )
    if choix == "extractif":
        JOURNAL.info("backend de generation impose : extractif")
        return ModeleExtractif()
    if choix != "auto":
        raise ValueError(
            f"MAINTIDOC_VLM_BACKEND={choix!r} inconnu : attendu auto, vlm, llamacpp ou extractif"
        )
    if llamacpp_pret(parametres):
        JOURNAL.info("llama.cpp GGUF present : backend vlm (llama.cpp)")
        return _creer_llamacpp(parametres)
    if poids_presents(parametres.vlm_nom):
        JOURNAL.info("poids complets trouves pour %s : backend vlm", parametres.vlm_nom)
        return ModeleQwenVL(
            parametres.vlm_nom, quantification=parametres.vlm_quantification
        )
    JOURNAL.warning(
        "aucun poids complet pour %s : repli extractif (metadonnees backend=extractif)",
        parametres.vlm_nom,
    )
    return ModeleExtractif()

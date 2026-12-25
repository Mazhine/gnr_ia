"""Tests de l'adaptateur llama.cpp et du choix de backend, sans GPU."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from maintidoc.config import Settings
from maintidoc.generation.extractif import ModeleExtractif
from maintidoc.generation.fabrique import creer_modele, llamacpp_pret
from maintidoc.generation.llamacpp import ModeleServeurLlamaCpp
from maintidoc.generation.vlm import ModeleIndisponible


def _modele(tmp_path: Path) -> ModeleServeurLlamaCpp:
    return ModeleServeurLlamaCpp(
        tmp_path / "modele.gguf",
        tmp_path / "mmproj.gguf",
        tmp_path / "llama-server.exe",
        journal=tmp_path / "journal.log",
    )


def test_la_requete_texte_est_un_message_simple() -> None:
    charge = _modele(Path("."))._construire_requete(
        "systeme", "question", None, 128
    )
    assert charge["messages"][1]["content"] == "question"
    assert charge["max_tokens"] == 128
    assert charge["temperature"] == 0.0
    assert charge["stream"] is False


def test_la_requete_image_utilise_un_data_url_png(tmp_path: Path) -> None:
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    charge = _modele(tmp_path)._construire_requete(
        "systeme", "decris", [image], 64
    )
    contenu = charge["messages"][1]["content"]
    assert isinstance(contenu, list)
    assert contenu[0]["type"] == "image_url"
    assert contenu[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert contenu[1] == {"type": "text", "text": "decris"}


def test_la_commande_expose_le_modele_et_le_mmproj(tmp_path: Path) -> None:
    modele = _modele(tmp_path)
    commande = modele._commande(9000)
    assert commande[0].endswith("llama-server.exe")
    assert "--mmproj" in commande
    assert commande[commande.index("--port") + 1] == "9000"
    assert "--alias" in commande


def test_la_commande_borne_le_cache_de_prompts(tmp_path: Path) -> None:
    modele = _modele(tmp_path)
    commande = modele._commande(9000)
    assert commande[commande.index("--cache-ram") + 1] == "512"
    assert commande[commande.index("--ctx-checkpoints") + 1] == "4"


def test_le_demarrage_refuse_des_fichiers_absents(tmp_path: Path) -> None:
    with pytest.raises(ModeleIndisponible, match="introuvable"):
        _modele(tmp_path).demarrer()


def test_le_backend_llamacpp_est_selectionnable_et_le_auto_retombe_en_extractif(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parametres = Settings(home=tmp_path)
    monkeypatch.setattr(
        "maintidoc.generation.fabrique.poids_presents", lambda _nom: False
    )
    assert isinstance(creer_modele(parametres), ModeleExtractif)
    choisi = creer_modele(Settings(home=tmp_path, vlm_backend="llamacpp"))
    assert isinstance(choisi, ModeleServeurLlamaCpp)
    assert choisi.nom.startswith("Qwen/Qwen3-VL-4B-Instruct")
    monkeypatch.setattr(
        "maintidoc.generation.fabrique.llamacpp_pret", lambda _parametres: True
    )
    auto = creer_modele(parametres)
    assert isinstance(auto, ModeleServeurLlamaCpp)


def test_llamacpp_pret_exige_des_fichiers_plausibles(tmp_path: Path) -> None:
    parametres = Settings(home=tmp_path)
    assert llamacpp_pret(parametres) is False
    (parametres.llamacpp_dir).mkdir(parents=True)
    (parametres.llamacpp_models_dir).mkdir(parents=True)
    (parametres.llamacpp_dir / "llama-server.exe").write_bytes(b"exe")
    (parametres.llamacpp_models_dir / parametres.llamacpp_modele).write_bytes(b"x" * 10)
    (parametres.llamacpp_models_dir / parametres.llamacpp_mmproj).write_bytes(b"x" * 10)
    assert llamacpp_pret(parametres) is False


def test_bge_m3_passe_en_float16_sur_gpu() -> None:
    # float32 (2,3 Go) + llama.cpp (4,5 Go) sature une carte de 8 Go ; le
    # float16 libere 1,2 Go sans changer le format des vecteurs stockes.
    from maintidoc.indexation.modeles import EncodeurTexte

    assert EncodeurTexte()._dtype == "float16"
    assert EncodeurTexte(appareil="cpu")._dtype == "float32"
    assert EncodeurTexte(appareil="cuda", dtype="float32")._dtype == "float32"


def test_le_meta_du_serveur_reste_un_backend_vlm() -> None:
    assert ModeleServeurLlamaCpp.backend == "vlm"
    assert json.dumps({"backend": ModeleServeurLlamaCpp.backend}) == '{"backend": "vlm"}'

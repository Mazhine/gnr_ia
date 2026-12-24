"""Adapte BGE-reranker-v2-m3 par LoRA et journalise le run dans MLflow.

Choix memoire (carte 8 Go, plafond processus 10 Gio) :

- base en bfloat16, LoRA sur les projections d'attention et les couches denses
  de l'encodeur, tete de classification conservee entrainable ;
- ``max_length`` 512, ``batch_size`` 8 triplets, accumulation de gradient 4 ;
- checkpointing d'activation (recalcul au backward) et cache desactive ;
- un seul cross-encoder charge, aucun autre modele dans le processus.

La perte est une logistique par paire : ``softplus(score_negatif - score_positif)``.
Elle optimise directement l'ordre positif > negatif, ce que mesurent nDCG@5 et
MRR@10, sans supposer que les logits soient calibres.

Le script verifie qu'aucun document n'est partage entre train, validation et
test, entraine, selectionne le meilleur epoch sur la perte de validation, puis
ecrit l'adaptateur hors depot et ses references (hash, config, courbes) dans
``ft/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.finetune import donnees
from maintidoc.finetune.memoire import pic_memoire_octets, plafonner_memoire

TRIPLETS = PROJECT_ROOT / "ft" / "triples.jsonl"
CONFIG_SORTIE = PROJECT_ROOT / "ft" / "config_entrainement.json"
ADAPTATEUR_REF = PROJECT_ROOT / "ft" / "adaptateur.json"
HISTORIQUE = PROJECT_ROOT / "ft" / "historique_entrainement.json"
MODES_CIBLES = (
    "query",
    "key",
    "value",
    "attention.output.dense",
    "intermediate.dense",
    "output.dense",
)


def _sha256_fichier(chemin: Path) -> str:
    empreinte = hashlib.sha256()
    with chemin.open("rb") as flux:
        for bloc in iter(lambda: flux.read(1024 * 1024), b""):
            empreinte.update(bloc)
    return empreinte.hexdigest()


def _empreinte_dossier(dossier: Path) -> tuple[str, dict[str, dict[str, Any]]]:
    """Hash stable d'un dossier d'adaptateur (fichiers tries par nom)."""
    global_hash = hashlib.sha256()
    fichiers: dict[str, dict[str, object]] = {}
    for chemin in sorted(dossier.rglob("*")):
        if not chemin.is_file():
            continue
        relatif = chemin.relative_to(dossier).as_posix()
        fichier_hash = _sha256_fichier(chemin)
        global_hash.update(relatif.encode("utf-8"))
        global_hash.update(fichier_hash.encode("ascii"))
        fichiers[relatif] = {"sha256": fichier_hash, "octets": chemin.stat().st_size}
    return global_hash.hexdigest(), fichiers


def verifier_triplets(triplets: list[dict[str, Any]]) -> dict[str, int]:
    """Controle les ensembles et la presence des trois splits."""
    documents_par_split: dict[str, set[str]] = {}
    comptes: dict[str, int] = {}
    for split in ("train", "val", "test"):
        sous = [t for t in triplets if t.get("split") == split]
        if not sous:
            raise ValueError(f"split vide : {split}")
        documents_par_split[split] = {
            str(t["positif"]["document_id"]) for t in sous
        } | {str(t["negatif"]["document_id"]) for t in sous}
        comptes[split] = len(sous)
    for gauche, droite in (("train", "val"), ("train", "test"), ("val", "test")):
        communs = documents_par_split[gauche] & documents_par_split[droite]
        if communs:
            raise ValueError(f"fuite documents {gauche}/{droite} : {sorted(communs)}")
    for triplet in triplets:
        if triplet["positif"]["document_id"] == triplet["negatif"]["document_id"]:
            raise ValueError(f"positif et negatif du meme document : {triplet['id']}")
    return comptes


def _construire_modele(
    nom_modele: str,
    lora_r: int,
    lora_alpha: int,
    lora_dropout: float,
    checkpointing: bool,
    dtype: str,
    entrainer_tete: bool = False,
) -> tuple[Any, Any]:
    import torch
    from peft import LoraConfig, TaskType, get_peft_model
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    local = bool(_en_cache(nom_modele))
    type_torch = torch.bfloat16 if dtype == "bfloat16" else torch.float16
    tokeniseur = AutoTokenizer.from_pretrained(nom_modele, local_files_only=local)
    base = AutoModelForSequenceClassification.from_pretrained(
        nom_modele, dtype=type_torch, local_files_only=local
    )
    base.config.use_cache = False
    if checkpointing:
        base.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False}
        )
        base.enable_input_require_grads()
    configuration = LoraConfig(
        r=lora_r,
        lora_alpha=lora_alpha,
        lora_dropout=lora_dropout,
        bias="none",
        target_modules=list(MODES_CIBLES),
        # Par defaut la tete de classification pre-entrainee reste gelee :
        # avec ~500 triplets, la re-entrainer degrade le classement sur les
        # documents et types non vus. Les LoRA seuls adaptent la representation.
        modules_to_save=["classifier"] if entrainer_tete else None,
        task_type=TaskType.SEQ_CLS,
    )
    modele = get_peft_model(base, configuration)
    return modele, tokeniseur


def _en_cache(repo_id: str) -> bool:
    try:
        from huggingface_hub import scan_cache_dir

        return any(
            depot.repo_id == repo_id or depot.repo_id.endswith("/" + repo_id)
            for depot in scan_cache_dir().repos
        )
    except Exception:
        return False


def _planificateur(
    optimiseur: Any, pas_total: int, pas_chauffe: int
) -> Any:
    def facteur(pas: int) -> float:
        if pas < pas_chauffe:
            return float(pas + 1) / float(max(1, pas_chauffe))
        progression = float(pas - pas_chauffe) / float(max(1, pas_total - pas_chauffe))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * min(1.0, progression)))

    from torch.optim.lr_scheduler import LambdaLR

    return LambdaLR(optimiseur, lr_lambda=facteur)


def _evaluer(
    modele: Any,
    chargeur: Any,
    appareil: str,
) -> tuple[float, float, float, float, float]:
    """Perte, exactitude, marge et metriques de classement sur la validation.

    Chaque question de validation est une paire (positif, negatif) : le nDCG@5
    vaut 1 si le positif passe devant, 1/log2(3) s'il est deuxieme ; le MRR@10
    vaut 1 ou 1/2. Ce sont les memes definitions que l'evaluation finale,
    restreintes a la paire minee.
    """
    import math

    import torch
    import torch.nn.functional as F

    modele.eval()
    perte_totale = 0.0
    corrects = 0
    total = 0
    marge_totale = 0.0
    ndcg_totale = 0.0
    mrr_total = 0.0
    with torch.inference_mode():
        for lot in chargeur:
            positifs = {cle: valeur.to(appareil) for cle, valeur in lot["pos"].items()}
            negatifs = {cle: valeur.to(appareil) for cle, valeur in lot["neg"].items()}
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                score_pos = modele(**positifs).logits.view(-1).float()
                score_neg = modele(**negatifs).logits.view(-1).float()
                perte = F.softplus(score_neg - score_pos).mean()
            gagne = (score_pos > score_neg).float()
            taille = int(score_pos.numel())
            perte_totale += float(perte.item()) * taille
            corrects += int(gagne.sum().item())
            marge_totale += float((score_pos - score_neg).sum().item())
            ndcg_totale += float(
                (gagne + (1.0 - gagne) * (1.0 / math.log2(3.0))).sum().item()
            )
            mrr_total += float((gagne + (1.0 - gagne) * 0.5).sum().item())
            total += taille
    diviseur = max(1, total)
    return (
        perte_totale / diviseur,
        corrects / diviseur,
        marge_totale / diviseur,
        ndcg_totale / diviseur,
        mrr_total / diviseur,
    )


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--triplets", type=Path, default=TRIPLETS)
    analyseur.add_argument("--adaptateur", type=Path, default=None)
    analyseur.add_argument("--modele", default="BAAI/bge-reranker-v2-m3")
    analyseur.add_argument("--epochs", type=int, default=3)
    analyseur.add_argument("--batch-size", type=int, default=8)
    analyseur.add_argument("--accumulation", type=int, default=4)
    analyseur.add_argument("--lr", type=float, default=2e-5)
    analyseur.add_argument("--max-length", type=int, default=512)
    analyseur.add_argument("--lora-r", type=int, default=8)
    analyseur.add_argument("--lora-alpha", type=int, default=16)
    analyseur.add_argument("--lora-dropout", type=float, default=0.1)
    analyseur.add_argument("--seed", type=int, default=42)
    analyseur.add_argument("--dtype", choices=("bfloat16", "float16"), default="bfloat16")
    analyseur.add_argument(
        "--entrainer-tete",
        action="store_true",
        help="rend la tete de classification entrainable (modules_to_save)",
    )
    analyseur.add_argument(
        "--essai",
        action="store_true",
        help="ne pas ecrire ft/config_entrainement.json etc. (experience)",
    )
    analyseur.add_argument("--sans-checkpointing", action="store_true")
    analyseur.add_argument("--plafond-ram-gio", type=float, default=10.0)
    analyseur.add_argument("--sans-plafond-ram", action="store_true")
    analyseur.add_argument(
        "--mlflow-uri", default=None, help="defaut : MAINTIDOC_MLFLOW_URL"
    )
    analyseur.add_argument("--experience", default="maintidoc-reranker-lora")
    analyseur.add_argument("--run-name", default="bge-reranker-v2-m3-lora")
    arguments = analyseur.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    travail = 0
    if not arguments.sans_plafond_ram:
        travail = plafonner_memoire(arguments.plafond_ram_gio)

    parametres = Settings()
    adaptateur = arguments.adaptateur or (
        parametres.models_dir / "bge-reranker-v2-m3-lora"
    )
    triplets = donnees.lire_triplets(arguments.triplets)
    comptes = verifier_triplets(triplets)
    print(f"Triplets : {comptes} ; adaptateur -> {adaptateur}", flush=True)
    if adaptateur.exists():
        shutil.rmtree(adaptateur)

    import torch
    import torch.nn.functional as F
    from torch.utils.data import DataLoader

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA indisponible : l'entrainement du reranker exige le GPU")
    torch.manual_seed(arguments.seed)
    random.seed(arguments.seed)
    torch.cuda.manual_seed_all(arguments.seed)
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True

    modele, tokeniseur = _construire_modele(
        arguments.modele,
        arguments.lora_r,
        arguments.lora_alpha,
        arguments.lora_dropout,
        not arguments.sans_checkpointing,
        arguments.dtype,
        entrainer_tete=arguments.entrainer_tete,
    )
    modele.to("cuda")
    entrainables = [p for p in modele.parameters() if p.requires_grad]
    nb_entrainables = sum(p.numel() for p in entrainables)
    nb_total = sum(p.numel() for p in modele.parameters())
    print(
        f"Parametres : {nb_entrainables:,} entrainables / {nb_total:,} "
        f"({100 * nb_entrainables / nb_total:.2f} %)",
        flush=True,
    )

    def collate(lot: list[dict[str, Any]]) -> dict[str, Any]:
        questions = [str(t["requete"]) for t in lot]
        positifs = [str(t["positif"]["passage"]) for t in lot]
        negatifs = [str(t["negatif"]["passage"]) for t in lot]
        return {
            "pos": tokeniseur(
                questions,
                positifs,
                padding=True,
                truncation=True,
                max_length=arguments.max_length,
                return_tensors="pt",
            ),
            "neg": tokeniseur(
                questions,
                negatifs,
                padding=True,
                truncation=True,
                max_length=arguments.max_length,
                return_tensors="pt",
            ),
        }

    train = [t for t in triplets if t["split"] == "train"]
    val = [t for t in triplets if t["split"] == "val"]
    generateur = torch.Generator()
    generateur.manual_seed(arguments.seed)
    chargeur_train: Any = DataLoader(
        train,  # type: ignore[arg-type]
        batch_size=arguments.batch_size,
        shuffle=True,
        collate_fn=collate,
        generator=generateur,
    )
    chargeur_val: Any = DataLoader(
        val,  # type: ignore[arg-type]
        batch_size=arguments.batch_size,
        shuffle=False,
        collate_fn=collate,
    )

    optimiseur = torch.optim.AdamW(
        entrainables, lr=arguments.lr, weight_decay=0.01, betas=(0.9, 0.999)
    )
    pas_par_epoch = math.ceil(len(chargeur_train) / arguments.accumulation)
    pas_total = pas_par_epoch * arguments.epochs
    planificateur = _planificateur(
        optimiseur, pas_total, max(1, int(0.1 * pas_total))
    )

    import mlflow

    mlflow.disable_system_metrics_logging()  # type: ignore[no-untyped-call]
    mlflow.set_tracking_uri(arguments.mlflow_uri or parametres.mlflow_url)
    mlflow.set_experiment(arguments.experience)

    adaptateur.parent.mkdir(parents=True, exist_ok=True)
    config: dict[str, Any] = {
        "modele_base": arguments.modele,
        "methode": (
            "LoRA (PEFT) + tete de classification entrainable"
            if arguments.entrainer_tete
            else "LoRA (PEFT), tete de classification gelee"
        ),
        "lora_r": arguments.lora_r,
        "lora_alpha": arguments.lora_alpha,
        "lora_dropout": arguments.lora_dropout,
        "cibles_lora": list(MODES_CIBLES),
        "tete_entrainable": arguments.entrainer_tete,
        "modules_sauvegardes": ["classifier"] if arguments.entrainer_tete else [],
        "epochs": arguments.epochs,
        "batch_size": arguments.batch_size,
        "accumulation_gradient": arguments.accumulation,
        "batch_effectif": arguments.batch_size * arguments.accumulation,
        "lr": arguments.lr,
        "planificateur": "warmup 10 % puis cosinus, lr minimal 5 %",
        "max_length": arguments.max_length,
        "dtype": arguments.dtype,
        "checkpointing_activation": not arguments.sans_checkpointing,
        "perte": "softplus(score_negatif - score_positif).mean()",
        "seed": arguments.seed,
        "triplets": str(arguments.triplets.relative_to(PROJECT_ROOT))
        if arguments.triplets.is_relative_to(PROJECT_ROOT)
        else str(arguments.triplets),
        "sha256_triplets": _sha256_fichier(arguments.triplets),
        "comptes_splits": comptes,
        "parametres_entrainables": nb_entrainables,
        "parametres_total": nb_total,
        "plafond_ram_gio": None if arguments.sans_plafond_ram else arguments.plafond_ram_gio,
        "versions": {
            "torch": torch.__version__,
            "transformers": __import__("transformers").__version__,
            "peft": __import__("peft").__version__,
            "mlflow": mlflow.__version__,
        },
    }

    historique: list[dict[str, Any]] = []
    meilleur_score = float("inf")
    meilleur_epoch = 0
    meilleures_metriques: dict[str, float] = {}

    with mlflow.start_run(run_name=arguments.run_name) as run:
        run_id = run.info.run_id
        config["mlflow_run_id"] = run_id
        mlflow.log_params(
            {
                "modele_base": arguments.modele,
                "methode": "lora",
                "lora_r": arguments.lora_r,
                "lora_alpha": arguments.lora_alpha,
                "lora_dropout": arguments.lora_dropout,
                "tete_entrainable": arguments.entrainer_tete,
                "epochs": arguments.epochs,
                "batch_size": arguments.batch_size,
                "accumulation": arguments.accumulation,
                "lr": arguments.lr,
                "max_length": arguments.max_length,
                "dtype": arguments.dtype,
                "checkpointing": not arguments.sans_checkpointing,
                "seed": arguments.seed,
                "n_train": comptes["train"],
                "n_val": comptes["val"],
                "n_test": comptes["test"],
                "sha256_triplets": config["sha256_triplets"],
            }
        )
        mlflow.set_tags(
            {
                "phase": "6",
                "jeu": "ft/triples.jsonl",
                "partition": "par document (groupes de documents proches inclus)",
            }
        )

        debut_run = time.perf_counter()
        for epoch in range(1, arguments.epochs + 1):
            modele.train()
            optimiseur.zero_grad(set_to_none=True)
            perte_cumulee = 0.0
            vus = 0
            debut_epoch = time.perf_counter()
            for indice, lot in enumerate(chargeur_train, start=1):
                positifs = {
                    cle: valeur.to("cuda") for cle, valeur in lot["pos"].items()
                }
                negatifs = {cle: valeur.to("cuda") for cle, valeur in lot["neg"].items()}
                with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                    score_pos = modele(**positifs).logits.view(-1).float()
                    score_neg = modele(**negatifs).logits.view(-1).float()
                    perte = F.softplus(score_neg - score_pos).mean()
                    perte_retour = perte / arguments.accumulation
                perte_retour.backward()
                taille = int(score_pos.numel())
                perte_cumulee += float(perte.item()) * taille
                vus += taille
                if indice % arguments.accumulation == 0 or indice == len(chargeur_train):
                    torch.nn.utils.clip_grad_norm_(entrainables, 1.0)
                    optimiseur.step()
                    planificateur.step()
                    optimiseur.zero_grad(set_to_none=True)
            perte_train = perte_cumulee / max(1, vus)
            (
                perte_val,
                acc_val,
                marge_val,
                ndcg_val,
                mrr_val,
            ) = _evaluer(modele, chargeur_val, "cuda")
            duree = time.perf_counter() - debut_epoch
            vram_max = torch.cuda.max_memory_allocated() / 1024**2
            entree = {
                "epoch": epoch,
                "perte_train": round(perte_train, 5),
                "perte_val": round(perte_val, 5),
                "exactitude_paire_val": round(acc_val, 4),
                "ndcg_5_val": round(ndcg_val, 4),
                "mrr_10_val": round(mrr_val, 4),
                "marge_moyenne_val": round(marge_val, 4),
                "duree_s": round(duree, 2),
                "vram_max_mo": round(vram_max, 1),
                "lr_fin": round(float(optimiseur.param_groups[0]["lr"]), 8),
            }
            historique.append(entree)
            mlflow.log_metrics(
                {
                    "train_loss": perte_train,
                    "val_loss": perte_val,
                    "val_pair_accuracy": acc_val,
                    "val_ndcg_5": ndcg_val,
                    "val_mrr_10": mrr_val,
                    "val_margin": marge_val,
                    "vram_max_mo": vram_max,
                },
                step=epoch,
            )
            print(
                f"epoch {epoch}/{arguments.epochs}  train_loss={perte_train:.4f}  "
                f"val_loss={perte_val:.4f}  val_acc={acc_val:.4f}  "
                f"val_ndcg5={ndcg_val:.4f}  val_mrr10={mrr_val:.4f}  "
                f"marge={marge_val:.3f}  duree={duree:.1f}s  "
                f"vram_max={vram_max:.0f} Mo",
                flush=True,
            )
            if perte_val < meilleur_score:
                meilleur_score = perte_val
                meilleur_epoch = epoch
                meilleures_metriques = {
                    "perte_val": perte_val,
                    "exactitude_paire_val": acc_val,
                    "ndcg_5_val": ndcg_val,
                    "mrr_10_val": mrr_val,
                    "marge_moyenne_val": marge_val,
                }
                modele.save_pretrained(str(adaptateur))
                print(f"  -> meilleur modele sauvegarde : {adaptateur}", flush=True)

        duree_totale = time.perf_counter() - debut_run
        mlflow.log_metrics(
            {
                "best_val_loss": meilleur_score,
                "best_epoch": float(meilleur_epoch),
                "best_val_ndcg_5": meilleures_metriques.get("ndcg_5_val", 0.0),
                "best_val_mrr_10": meilleures_metriques.get("mrr_10_val", 0.0),
                "train_seconds": duree_totale,
                "vram_pic_mo": torch.cuda.max_memory_allocated() / 1024**2,
            }
        )

    hash_adaptateur, fichiers = _empreinte_dossier(adaptateur)
    pic_ram = pic_memoire_octets(travail)
    taille_totale = sum(int(f["octets"]) for f in fichiers.values())
    config.update(
        {
            "meilleur_epoch": meilleur_epoch,
            "meilleure_perte_val": meilleur_score,
            "meilleures_metriques_val": {
                cle: round(valeur, 5) for cle, valeur in meilleures_metriques.items()
            },
            "duree_entrainement_s": round(time.perf_counter() - debut_run, 2),
            "adaptateur": {
                "dossier": str(adaptateur),
                "sha256": hash_adaptateur,
                "octets": taille_totale,
                "fichiers": fichiers,
            },
            "vram_pic_mo": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
            "ram_pic_gio": round(pic_ram / 1024**3, 2) if pic_ram else None,
        }
    )
    if not arguments.essai:
        CONFIG_SORTIE.write_text(
            json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        ADAPTATEUR_REF.write_text(
            json.dumps(
                {
                    "dossier": str(adaptateur),
                    "sha256": hash_adaptateur,
                    "octets": taille_totale,
                    "fichiers": fichiers,
                    "mlflow_run_id": run_id,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        HISTORIQUE.write_text(
            json.dumps(
                {"run_id": run_id, "epochs": historique},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    # Les artefacts sont journalises apres le run pour ne pas allonger la boucle.
    mlflow.set_tracking_uri(arguments.mlflow_uri or parametres.mlflow_url)
    with mlflow.start_run(run_id=run_id):
        mlflow.log_dict(config, "config_entrainement.json")
        mlflow.log_dict(
            {"run_id": run_id, "epochs": historique}, "historique_entrainement.json"
        )
        mlflow.log_artifacts(str(adaptateur), artifact_path="adaptateur")
        mlflow.log_metrics(
            {
                "adaptateur_octets": taille_totale,
                "ram_pic_gio": float(config["ram_pic_gio"] or 0.0),
            }
        )

    print(f"Run MLflow : {run_id}")
    print(f"Adaptateur : {adaptateur}  sha256={hash_adaptateur}  {taille_totale} octets")
    print(f"RAM pic : {config['ram_pic_gio']} Gio ; VRAM pic : {config['vram_pic_mo']} Mo")
    if arguments.essai:
        print("Mode essai : references ft/ non modifiees")
    else:
        print(f"Ecrit : {CONFIG_SORTIE}, {ADAPTATEUR_REF}, {HISTORIQUE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

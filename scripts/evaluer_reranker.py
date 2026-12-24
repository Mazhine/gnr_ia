"""Compare sans reranker, reranker d'origine et reranker adapte sur le test.

Le harnais utilise le meme index, la meme configuration de recherche et les
memes requetes tenues a l'ecart pour les trois modes :

1. ``aucun`` : classement de la fusion RRF (dense BGE-M3 + BM25) ;
2. ``origine`` : BGE-reranker-v2-m3 d'origine reclasse les 50 candidats ;
3. ``adapte`` : la base + l'adaptateur LoRA entraine en phase 6.

Metriques principales : nDCG@5 et MRR@10 sur l'element positif exact, avec
Recall@5, nDCG@10 et les memes metriques au niveau document/page en controle.
Le script journalise aussi le run dans MLflow.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import Any

from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.finetune import donnees
from maintidoc.finetune.evaluation import (
    agreger,
    mrr_at_k,
    ndcg_at_k,
    pertinence_element,
    pertinence_page,
    rang_premier,
    recall_at_k,
)
from maintidoc.finetune.memoire import pic_memoire_octets, plafonner_memoire
from maintidoc.recherche.fusion import Resultat
from maintidoc.recherche.rechercheur import PROFONDEUR_RERANKING, Rechercheur
from maintidoc.recherche.reranker import Reranker

TRIPLETS = PROJECT_ROOT / "ft" / "triples.jsonl"
SORTIE = PROJECT_ROOT / "eval" / "resultats_reranker.csv"
METRIQUES = PROJECT_ROOT / "eval" / "metriques_reranker.json"
MODES = ("aucun", "origine", "adapte")
CHAMPS = (
    "question_id",
    "split",
    "configuration",
    "mode",
    "type_document",
    "famille",
    "gabarit",
    "requete",
    "positif_element",
    "positif_document",
    "positif_page",
    "rang_element",
    "rang_page",
    "rang_avant",
    "ndcg_5",
    "mrr_10",
    "recall_5",
    "ndcg_10",
    "ndcg_5_page",
    "mrr_10_page",
    "duree_ms",
    "docs_top5",
    "elements_top5",
)


def _rang_dans(candidats: list[Resultat], element_id: str) -> int | None:
    for rang, resultat in enumerate(candidats, start=1):
        if resultat.element_id == element_id:
            return rang
    return None


def _mesurer(
    mode: str,
    triplet: dict[str, Any],
    classement: list[Resultat],
    *,
    configuration: str,
    duree_ms: float,
    rang_avant: int | None,
    split: str,
) -> dict[str, Any]:
    positif = triplet["positif"]
    element_id = str(positif["element_id"])
    document_id = str(positif["document_id"])
    page = int(positif["page"])
    top = classement[:10]
    rel_element = pertinence_element(top, element_id)
    rel_page = pertinence_page(top, document_id, page)
    return {
        "question_id": triplet["id"],
        "split": split,
        "configuration": configuration,
        "mode": mode,
        "type_document": triplet.get("type_document", ""),
        "famille": triplet.get("famille", ""),
        "gabarit": triplet.get("gabarit", ""),
        "requete": triplet["requete"],
        "positif_element": element_id,
        "positif_document": document_id,
        "positif_page": page,
        "rang_element": rang_premier(rel_element) or "",
        "rang_page": rang_premier(rel_page) or "",
        "rang_avant": rang_avant if rang_avant is not None else "",
        "ndcg_5": round(ndcg_at_k(rel_element, 5), 5),
        "mrr_10": round(mrr_at_k(rel_element, 10), 5),
        "recall_5": round(recall_at_k(rel_element, 5), 5),
        "ndcg_10": round(ndcg_at_k(rel_element, 10), 5),
        "ndcg_5_page": round(ndcg_at_k(rel_page, 5), 5),
        "mrr_10_page": round(mrr_at_k(rel_page, 10), 5),
        "duree_ms": f"{duree_ms:.1f}",
        "docs_top5": " | ".join(resultat.document_id for resultat in top[:5]),
        "elements_top5": " | ".join(resultat.element_id for resultat in top[:5]),
    }


def evaluer(
    rechercheur: Rechercheur,
    triplets: list[dict[str, Any]],
    *,
    configuration: str,
    adaptateur: Path,
    modes: tuple[str, ...],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    lignes: list[dict[str, Any]] = []
    # La recuperation est commune aux trois modes : on la calcule une fois par
    # requete, ce qui garantit exactement les memes candidats et isole l'effet
    # propre du reranker.
    candidats_par_requete: list[tuple[dict[str, Any], list[Resultat], float]] = []
    for indice, triplet in enumerate(triplets, start=1):
        debut = time.perf_counter()
        candidats = rechercheur.rechercher(
            "resp_maintenance",
            str(triplet["requete"]),
            limite=PROFONDEUR_RERANKING,
            configuration=configuration,
            mode_reranker="aucun",
        )
        duree_ms = (time.perf_counter() - debut) * 1000
        candidats_par_requete.append((triplet, candidats, duree_ms))
        if indice % 25 == 0 or indice == len(triplets):
            print(f"  recuperation {indice}/{len(triplets)}", flush=True)
    # BGE-M3 n'est plus utile : liberer ses ~2 Go avant de charger le
    # cross-encoder (un seul gros modele en memoire a la fois).
    rechercheur.liberer()

    infos: dict[str, Any] = {"n_requetes": len(triplets)}
    for mode in ("aucun", "origine", "adapte"):
        if mode not in modes:
            continue
        if mode == "aucun":
            for triplet, candidats, duree_ms in candidats_par_requete:
                element_id = str(triplet["positif"]["element_id"])
                rang_avant = _rang_dans(candidats, element_id)
                lignes.append(
                    _mesurer(
                        mode,
                        triplet,
                        candidats[:10],
                        configuration=configuration,
                        duree_ms=duree_ms,
                        rang_avant=rang_avant,
                        split=str(triplet["split"]),
                    )
                )
            print(f"mode {mode} : {len(triplets)} requetes evaluees", flush=True)
            continue

        reranker = Reranker(mode=mode, adaptateur=adaptateur if mode == "adapte" else None)
        debut_mode = time.perf_counter()
        for indice, (triplet, candidats, duree_ms) in enumerate(candidats_par_requete, start=1):
            debut = time.perf_counter()
            reclasses = reranker.reclasser(str(triplet["requete"]), candidats)
            duree_rerank = (time.perf_counter() - debut) * 1000
            element_id = str(triplet["positif"]["element_id"])
            rang_avant = _rang_dans(candidats, element_id)
            lignes.append(
                _mesurer(
                    mode,
                    triplet,
                    reclasses[:10],
                    configuration=configuration,
                    duree_ms=duree_ms + duree_rerank,
                    rang_avant=rang_avant,
                    split=str(triplet["split"]),
                )
            )
            if indice % 25 == 0 or indice == len(triplets):
                print(f"  mode {mode} {indice}/{len(triplets)}", flush=True)
        infos[f"duree_{mode}_s"] = round(time.perf_counter() - debut_mode, 2)
        reranker.liberer()
        del reranker
    return lignes, infos


def calculer_metriques(
    lignes: list[dict[str, Any]],
    *,
    split: str,
    configuration: str,
    infos: dict[str, Any],
    adaptateur: dict[str, Any] | None,
) -> dict[str, Any]:
    modes_presents = [
        mode for mode in MODES if any(str(ligne["mode"]) == mode for ligne in lignes)
    ]
    resultat: dict[str, Any] = {
        "split": split,
        "configuration": configuration,
        "n_requetes": len({str(ligne["question_id"]) for ligne in lignes}),
        "modes": {
            mode: agreger(lignes, mode=mode, configuration=configuration)
            for mode in modes_presents
        },
        "infos_execution": infos,
        "adaptateur": adaptateur,
        "comparaisons": {},
    }
    comparaisons: dict[str, Any] = {}
    for gauche, droite in (("origine", "aucun"), ("adapte", "aucun"), ("adapte", "origine")):
        if gauche not in modes_presents or droite not in modes_presents:
            continue
        m_g, m_d = resultat["modes"][gauche], resultat["modes"][droite]
        delta: dict[str, Any] = {}
        for cle in ("ndcg_5", "mrr_10", "recall_5", "top1", "ndcg_5_page", "mrr_10_page"):
            delta[cle] = round(float(m_g.get(cle, 0.0)) - float(m_d.get(cle, 0.0)), 5)
        delta["latence_moyenne_ms"] = round(
            float(m_g.get("latence_moyenne_ms", 0.0))
            - float(m_d.get("latence_moyenne_ms", 0.0)),
            1,
        )
        comparaisons[f"{gauche}_vs_{droite}"] = delta
    resultat["comparaisons"] = comparaisons
    par_type: dict[str, Any] = {}
    if "adapte" in modes_presents and "aucun" in modes_presents:
        types = sorted({str(ligne["type_document"]) for ligne in lignes})
        for type_document in types:
            sous = [
                ligne for ligne in lignes if str(ligne["type_document"]) == type_document
            ]
            par_type[type_document] = {
                mode: {
                    cle: round(
                        float(
                            agreger(sous, mode=mode, configuration=configuration).get(
                                cle, 0.0
                            )
                        ),
                        5,
                    )
                    for cle in ("ndcg_5", "mrr_10", "recall_5")
                }
                for mode in ("aucun", "origine", "adapte")
                if mode in modes_presents
            }
    resultat["par_type_document"] = par_type
    return resultat


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--triplets", type=Path, default=TRIPLETS)
    analyseur.add_argument("--split", default="test")
    analyseur.add_argument("--configuration", choices=("texte", "hybride"), default="texte")
    analyseur.add_argument("--adaptateur", type=Path, default=None)
    analyseur.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    analyseur.add_argument("--sortie", type=Path, default=SORTIE)
    analyseur.add_argument("--metriques", type=Path, default=METRIQUES)
    analyseur.add_argument("--mlflow-uri", default=None)
    analyseur.add_argument("--sans-mlflow", action="store_true")
    analyseur.add_argument("--plafond-ram-gio", type=float, default=10.0)
    analyseur.add_argument("--sans-plafond-ram", action="store_true")
    arguments = analyseur.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    travail = 0
    if not arguments.sans_plafond_ram:
        travail = plafonner_memoire(arguments.plafond_ram_gio)
    parametres = Settings()
    adaptateur = arguments.adaptateur or (parametres.models_dir / "bge-reranker-v2-m3-lora")
    tous = donnees.lire_triplets(arguments.triplets)
    triplets = [t for t in tous if t.get("split") == arguments.split]
    if not triplets:
        raise SystemExit(f"aucun triplet pour le split {arguments.split}")
    if not adaptateur.exists() and "adapte" in arguments.modes:
        raise SystemExit(f"adaptateur LoRA introuvable : {adaptateur}")

    # Reference de l'adaptateur (hash) si le fichier de reference existe.
    reference: dict[str, Any] | None = None
    ref_path = PROJECT_ROOT / "ft" / "adaptateur.json"
    if ref_path.is_file():
        reference = json.loads(ref_path.read_text(encoding="utf-8"))
        if Path(str(reference.get("dossier", ""))) != adaptateur:
            reference = None
    if "adapte" in arguments.modes:
        reference = reference or {"dossier": str(adaptateur)}

    rechercheur = Rechercheur(
        parametres.qdrant_url,
        parametres.data_dir / "indexation",
        reranker="aucun",
        modele_reranker=parametres.reranker_modele,
    )
    print(
        f"Evaluation {arguments.split} : {len(triplets)} requetes, "
        f"configuration={arguments.configuration}, modes={arguments.modes}",
        flush=True,
    )
    lignes, infos = evaluer(
        rechercheur,
        triplets,
        configuration=arguments.configuration,
        adaptateur=adaptateur,
        modes=tuple(arguments.modes),
    )
    pic_ram = pic_memoire_octets(travail)
    if pic_ram:
        infos["ram_pic_gio"] = round(pic_ram / 1024**3, 2)
    metriques = calculer_metriques(
        lignes,
        split=arguments.split,
        configuration=arguments.configuration,
        infos=infos,
        adaptateur=reference,
    )
    arguments.sortie.parent.mkdir(parents=True, exist_ok=True)
    with arguments.sortie.open("w", encoding="utf-8", newline="") as flux:
        ecrivain = csv.DictWriter(flux, fieldnames=list(CHAMPS), delimiter=",")
        ecrivain.writeheader()
        ecrivain.writerows(lignes)
    arguments.metriques.write_text(
        json.dumps(metriques, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Ecrit : {arguments.sortie}")
    print(f"Ecrit : {arguments.metriques}")
    for mode in ("aucun", "origine", "adapte"):
        if mode not in metriques["modes"]:
            continue
        valeurs = metriques["modes"][mode]
        print(
            f"  {mode:<8} nDCG@5={valeurs['ndcg_5']:.4f}  MRR@10={valeurs['mrr_10']:.4f}  "
            f"Recall@5={valeurs['recall_5']:.4f}  latence={valeurs['latence_moyenne_ms']:.1f} ms"
        )
    for nom, delta in metriques["comparaisons"].items():
        print(
            f"  {nom}: delta nDCG@5={delta['ndcg_5']:+.4f}  "
            f"MRR@10={delta['mrr_10']:+.4f}  latence={delta['latence_moyenne_ms']:+.1f} ms"
        )

    if not arguments.sans_mlflow:
        import mlflow

        mlflow.disable_system_metrics_logging()  # type: ignore[no-untyped-call]
        mlflow.set_tracking_uri(arguments.mlflow_uri or parametres.mlflow_url)
        mlflow.set_experiment("maintidoc-reranker-eval")
        with mlflow.start_run(run_name=f"eval-reranker-{arguments.split}") as run:
            mlflow.log_params(
                {
                    "split": arguments.split,
                    "configuration": arguments.configuration,
                    "n_requetes": len(triplets),
                    "modes": ",".join(arguments.modes),
                    "adaptateur_sha256": (reference or {}).get("sha256", ""),
                }
            )
            for mode in ("aucun", "origine", "adapte"):
                if mode not in metriques["modes"]:
                    continue
                valeurs = metriques["modes"][mode]
                mlflow.log_metrics(
                    {
                        f"{mode}_ndcg_5": float(valeurs["ndcg_5"]),
                        f"{mode}_mrr_10": float(valeurs["mrr_10"]),
                        f"{mode}_recall_5": float(valeurs["recall_5"]),
                        f"{mode}_latence_ms": float(valeurs["latence_moyenne_ms"]),
                    }
                )
            mlflow.log_dict(metriques, "metriques_reranker.json")
            print(f"Run MLflow : {run.info.run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

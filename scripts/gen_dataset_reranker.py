"""Genere le jeu de triplets d'adaptation du reranker (phase 6).

Le script est deterministe : memes elements extraits, meme index Qdrant et meme
graine donnent le meme ``ft/triples.jsonl``. Il enchaine :

1. chargement des elements extraits et controle de la partition par document ;
2. generation des questions a partir des passages informatifs (textes,
   tableaux, pages OCR), dans un style technicien ;
3. minage d'un negatif difficile par question dans les rangs 5 a 50 de la
   recherche hybride (BGE-M3 + BM25, fusion RRF) **restreinte a l'ensemble du
   positif** : aucun document d'un autre ensemble ne peut devenir negatif ;
4. ecriture de ``ft/triples.jsonl``, des splits par ensemble, des metadonnees
   et d'un echantillon de verification d'environ 150 paires.

Usage :
    python -m scripts.gen_dataset_reranker
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from maintidoc.config import PROJECT_ROOT, Settings
from maintidoc.finetune import donnees
from maintidoc.ingestion.elements import Element
from maintidoc.ingestion.stockage import lire_elements
from maintidoc.recherche.rechercheur import Rechercheur
from maintidoc.recherche.reranker import formater_passage

SORTIE_DEFAUT = PROJECT_ROOT / "ft" / "triples.jsonl"
DOSSIER_SPLITS = PROJECT_ROOT / "ft" / "splits"
METADONNEES = PROJECT_ROOT / "ft" / "splits.json"
ECHANTILLON = PROJECT_ROOT / "ft" / "verification_echantillon.csv"
TAILLE_ECHANTILLON = 150
GRAINE_ECHANTILLON = 20261224


def _grouper_documents() -> dict[str, set[str]]:
    """Ensemble -> documents, avec les familles pour le rapport."""
    groupes: dict[str, set[str]] = defaultdict(set)
    for document, ensemble in donnees.partition_par_document().items():
        groupes[ensemble].add(document)
    return dict(groupes)


def _passage(element: Element) -> dict[str, Any]:
    return {
        "element_id": element.element_id,
        "document_id": element.document_id,
        "page": element.page,
        "titre": element.titre_document,
        "section": element.section,
        "passage": formater_passage(
            element.titre_document, element.section, element.texte
        ),
    }


def _candidat_utilisable(element: Element | None) -> bool:
    """Ecarte figures et en-tetes trop courts du role de negatif."""
    if element is None or element.type_element == "figure":
        return False
    return len(donnees.normaliser(element.texte)) >= 55


def construire_triplets(
    elements: list[Element],
    rechercheur: Rechercheur,
    profondeur: int = 50,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Construit tous les triplets et les statistiques de minage."""
    donnees.valider_partition(elements)
    affectation = donnees.partition_par_document()
    documents_par_ensemble = _grouper_documents()
    par_element = {element.element_id: element for element in elements}
    vus: set[tuple[str, str]] = set()
    triplets: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "requetes_generees": 0,
        "doublons_ecartes": 0,
        "sans_negatif": 0,
        "motifs": Counter(),
        "rangs_negatifs": [],
        "jaccards_negatifs": [],
    }

    for element in elements:
        ensemble = affectation[element.document_id]
        requetes = donnees.generer_requetes(element)
        if not requetes:
            continue
        documents_ensemble = documents_par_ensemble[ensemble]
        for requete in requetes:
            stats["requetes_generees"] += 1
            cle = (donnees.normaliser(requete.question).lower(), element.element_id)
            if cle in vus:
                stats["doublons_ecartes"] += 1
                continue
            vus.add(cle)
            resultats = rechercheur.rechercher_pour_minage(
                requete.question, documents_ensemble, profondeur=profondeur
            )
            candidats: list[tuple[int, Element]] = []
            for rang, resultat in enumerate(resultats, start=1):
                candidat = par_element.get(resultat.element_id)
                if _candidat_utilisable(candidat):
                    assert candidat is not None
                    candidats.append((rang, candidat))
            choix = donnees.choisir_negatif(
                element,
                candidats,
                partition=affectation,
                element_texte=par_element,
            )
            if choix is None:
                stats["sans_negatif"] += 1
                continue
            negatif, rang, score, motif = choix
            jaccard = donnees.jaccard_mots(element.texte, negatif.texte)
            stats["motifs"][motif] += 1
            stats["rangs_negatifs"].append(rang)
            stats["jaccards_negatifs"].append(round(jaccard, 4))
            triplets.append(
                {
                    "id": "",
                    "split": ensemble,
                    "famille": element.famille,
                    "type_document": element.type_document,
                    "gabarit": requete.gabarit,
                    "requete": requete.question,
                    "positif": _passage(element),
                    "negatif": {
                        **_passage(negatif),
                        "rang": rang,
                        "motif": motif,
                        "jaccard": round(jaccard, 4),
                        "score_minage": score,
                    },
                }
            )

    ordre_split = {"train": 0, "val": 1, "test": 2}
    triplets.sort(
        key=lambda t: (
            ordre_split[str(t["split"])],
            str(t["positif"]["element_id"]),
            str(t["requete"]),
        )
    )
    compteurs: Counter[str] = Counter()
    for triplet in triplets:
        ensemble = str(triplet["split"])
        compteurs[ensemble] += 1
        triplet["id"] = f"{ensemble}-{compteurs[ensemble]:04d}"
    stats["rangs_negatifs"] = {
        "min": min(stats["rangs_negatifs"]) if stats["rangs_negatifs"] else None,
        "max": max(stats["rangs_negatifs"]) if stats["rangs_negatifs"] else None,
        "mediane": sorted(stats["rangs_negatifs"])[len(stats["rangs_negatifs"]) // 2]
        if stats["rangs_negatifs"]
        else None,
    }
    stats["jaccards_negatifs"] = {
        "moyenne": round(sum(stats["jaccards_negatifs"]) / len(stats["jaccards_negatifs"]), 4)
        if stats["jaccards_negatifs"]
        else None,
        "max": max(stats["jaccards_negatifs"]) if stats["jaccards_negatifs"] else None,
    }
    stats["motifs"] = dict(sorted(stats["motifs"].items()))
    return triplets, stats


def controler_triplets(
    triplets: list[dict[str, Any]],
    elements: list[Element],
) -> dict[str, Any]:
    """Controles automatiques de fuite entre ensembles."""
    affectation = donnees.partition_par_document()
    documents_par_split: dict[str, set[str]] = defaultdict(set)
    elements_par_split: dict[str, set[str]] = defaultdict(set)
    for triplet in triplets:
        ensemble = str(triplet["split"])
        positif = triplet["positif"]
        negatif = triplet["negatif"]
        assert ensemble == affectation[str(positif["document_id"])]
        assert ensemble == affectation[str(negatif["document_id"])]
        assert positif["document_id"] != negatif["document_id"]
        assert int(negatif["rang"]) >= 5
        assert int(negatif["rang"]) <= 50
        assert float(negatif["jaccard"]) < 0.75
        documents_par_split[ensemble].add(str(positif["document_id"]))
        documents_par_split[ensemble].add(str(negatif["document_id"]))
        elements_par_split[ensemble].add(str(positif["element_id"]))
        elements_par_split[ensemble].add(str(negatif["element_id"]))
    for gauche, droite in (("train", "val"), ("train", "test"), ("val", "test")):
        communs = documents_par_split[gauche] & documents_par_split[droite]
        if communs:
            raise AssertionError(
                f"fuite de documents entre {gauche} et {droite} : {sorted(communs)}"
            )
        elements_communs = elements_par_split[gauche] & elements_par_split[droite]
        if elements_communs:
            raise AssertionError(
                f"fuite d'elements entre {gauche} et {droite} : {sorted(elements_communs)}"
            )
    tous_docs = {element.document_id for element in elements}
    for groupe in donnees.DOCUMENTS_PROCHES:
        ensembles = {affectation[document] for document in groupe}
        if len(ensembles) > 1:
            raise AssertionError(f"groupe de documents proches separe : {groupe}")
    couverts = set().union(*documents_par_split.values()) if documents_par_split else set()
    return {
        "documents_par_split": {
            split: sorted(documents)
            for split, documents in sorted(documents_par_split.items())
        },
        "documents_sans_triplet": sorted(tous_docs - couverts),
        "controle_fuite": "ok",
    }


def ecrire_splits(triplets: list[dict[str, Any]], dossier: Path) -> dict[str, str]:
    dossier.mkdir(parents=True, exist_ok=True)
    empreintes: dict[str, str] = {}
    for ensemble in ("train", "val", "test"):
        lignes = [t for t in triplets if t["split"] == ensemble]
        chemin = dossier / f"{ensemble}.jsonl"
        donnees.ecrire_jsonl(chemin, lignes)
        empreintes[ensemble] = hashlib.sha256(chemin.read_bytes()).hexdigest()
    return empreintes


def ecrire_echantillon(
    triplets: list[dict[str, Any]], chemin: Path
) -> dict[str, int]:
    """Ecrit ~150 paires a verifier, stratifiees proportionnellement aux splits."""
    generateur = random.Random(GRAINE_ECHANTILLON)
    par_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for triplet in triplets:
        par_split[str(triplet["split"])].append(triplet)
    echantillon: list[dict[str, Any]] = []
    for ensemble in ("train", "val", "test"):
        lignes = par_split[ensemble]
        if not lignes:
            continue
        part = round(TAILLE_ECHANTILLON * len(lignes) / len(triplets))
        indices = sorted(generateur.sample(range(len(lignes)), min(part, len(lignes))))
        echantillon.extend(lignes[i] for i in indices)
    echantillon.sort(key=lambda t: (str(t["split"]), str(t["id"])))
    chemin.parent.mkdir(parents=True, exist_ok=True)
    conformes = 0
    with chemin.open("w", encoding="utf-8", newline="") as flux:
        champs = [
            "id",
            "split",
            "gabarit",
            "requete",
            "positif_document",
            "positif_page",
            "positif_element",
            "positif_extrait",
            "negatif_document",
            "negatif_page",
            "negatif_element",
            "negatif_rang",
            "negatif_motif",
            "jaccard_texte",
            "verdict_auto",
        ]
        ecrivain = csv.DictWriter(flux, fieldnames=champs)
        ecrivain.writeheader()
        for t in echantillon:
            positif = t["positif"]
            negatif = t["negatif"]
            conforme = (
                positif["document_id"] != negatif["document_id"]
                and 5 <= int(negatif["rang"]) <= 50
                and float(negatif["jaccard"]) < 0.75
            )
            verdict = "conforme" if conforme else "a_revoir"
            conformes += int(conforme)
            ecrivain.writerow(
                {
                    "id": t["id"],
                    "split": t["split"],
                    "gabarit": t["gabarit"],
                    "requete": t["requete"],
                    "positif_document": positif["document_id"],
                    "positif_page": positif["page"],
                    "positif_element": positif["element_id"],
                    "positif_extrait": str(positif["passage"])[:180].replace("\n", " "),
                    "negatif_document": negatif["document_id"],
                    "negatif_page": negatif["page"],
                    "negatif_element": negatif["element_id"],
                    "negatif_rang": negatif["rang"],
                    "negatif_motif": negatif["motif"],
                    "jaccard_texte": negatif["jaccard"],
                    "verdict_auto": verdict,
                }
            )
    return {"total": len(echantillon), "conformes": conformes}


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--elements", type=Path, default=None)
    analyseur.add_argument("--sortie", type=Path, default=SORTIE_DEFAUT)
    analyseur.add_argument("--splits", type=Path, default=DOSSIER_SPLITS)
    analyseur.add_argument("--metadonnees", type=Path, default=METADONNEES)
    analyseur.add_argument("--echantillon", type=Path, default=ECHANTILLON)
    analyseur.add_argument("--profondeur", type=int, default=50)
    arguments = analyseur.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    parametres = Settings()
    chemin_elements = arguments.elements or (
        parametres.data_dir / "extraction" / "elements.jsonl"
    )
    elements = lire_elements(chemin_elements)
    rechercheur = Rechercheur(parametres.qdrant_url, parametres.data_dir / "indexation")
    print(
        f"Elements : {len(elements)} ; recherche de minage sur Qdrant "
        f"{parametres.qdrant_url} (profondeur {arguments.profondeur})",
        flush=True,
    )
    triplets, stats = construire_triplets(elements, rechercheur, profondeur=arguments.profondeur)
    controles = controler_triplets(triplets, elements)

    repartition = Counter(str(t["split"]) for t in triplets)
    if not (800 <= len(triplets) <= 1500):
        print(
            f"ATTENTION : {len(triplets)} triplets, hors de la cible 800-1500",
            file=sys.stderr,
        )
    arguments.sortie.parent.mkdir(parents=True, exist_ok=True)
    donnees.ecrire_jsonl(arguments.sortie, triplets)
    empreintes = ecrire_splits(triplets, arguments.splits)
    echantillon = ecrire_echantillon(triplets, arguments.echantillon)

    par_type = Counter(str(t["type_document"]) for t in triplets)
    par_famille = Counter(str(t["famille"]) for t in triplets)
    metadonnees = {
        "graine": donnees.GRAINE,
        "source": str(chemin_elements.name),
        "total_triplets": len(triplets),
        "repartition": dict(sorted(repartition.items())),
        "par_type_document": dict(sorted(par_type.items())),
        "par_famille": dict(sorted(par_famille.items())),
        "documents_par_split": {
            split: sorted(docs)
            for split, docs in _grouper_documents().items()
        },
        "controles": controles,
        "minage": stats,
        "echantillon_verification": {
            "total": echantillon["total"],
            "conformes": echantillon["conformes"],
            "fichier": arguments.echantillon.name,
        },
        "sha256_triples": hashlib.sha256(arguments.sortie.read_bytes()).hexdigest(),
        "sha256_splits": empreintes,
    }
    arguments.metadonnees.write_text(
        json.dumps(metadonnees, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Ecrit : {arguments.sortie} ({len(triplets)} triplets)")
    print(f"Ecrit : {arguments.splits} ({dict(sorted(repartition.items()))})")
    print(f"Ecrit : {arguments.metadonnees}")
    print(f"Ecrit : {arguments.echantillon} ({echantillon['total']} paires)")
    print(f"Minage : rangs={stats['rangs_negatifs']}, jaccard={stats['jaccards_negatifs']}")
    print(f"Motifs : {stats['motifs']}")
    print(f"Sans negatif : {stats['sans_negatif']} ; doublons : {stats['doublons_ecartes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

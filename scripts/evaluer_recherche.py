"""Evaluation de la recherche sur les 20 questions du jeu de test.

Deux configurations sont comparees avec le meme index et les memes questions :

- ``texte`` : la question seule, sans listes image ni photo jointe ;
- ``hybride`` : texte + listes image + photo de requete si la question en a une.

Les photos de requete sont produites par ``scripts/generer_photos_test.py`` :
ce sont des perturbations deterministes (rotation, recadrage, recompression
JPEG) des photos du corpus, pas des doublons exacts.

Sortie : ``eval/resultats_evaluation.csv`` et ``eval/metriques_evaluation.json``.
Le script de construction du livrable copie le CSV dans le dossier Resultats.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from maintidoc.acces.utilisateurs import AccesRefuse
from maintidoc.config import PROJECT_ROOT, get_settings
from maintidoc.recherche.fusion import Resultat
from maintidoc.recherche.rechercheur import Rechercheur

QUESTIONS = PROJECT_ROOT / "eval" / "questions_test.csv"
SORTIE = PROJECT_ROOT / "eval" / "resultats_evaluation.csv"
METRIQUES = PROJECT_ROOT / "eval" / "metriques_evaluation.json"
CONFIGURATIONS = ("texte", "hybride")
COLONNES = (
    "question_id",
    "question",
    "photo",
    "utilisateur",
    "elements_attendus",
    "type_question",
)


@dataclass(frozen=True)
class Attendu:
    document_id: str
    page: int


@dataclass(frozen=True)
class Question:
    question_id: str
    question: str
    photo: Path | None
    utilisateur: str
    attendus: tuple[Attendu, ...]
    type_question: str


@dataclass(frozen=True)
class Mesure:
    configuration: str
    type_question: str
    succes_top5: int
    rang_element: int | None
    rang_document: int | None


def _parser_attendus(valeur: str) -> tuple[Attendu, ...]:
    valeur = valeur.strip()
    if not valeur or valeur.lower().startswith("aucun"):
        return ()
    attendus: list[Attendu] = []
    for morceau in valeur.split("|"):
        trouve = re.fullmatch(r"([A-Za-z0-9_-]+)\s+p\.?\s*(\d+)", morceau.strip())
        if trouve is None:
            raise ValueError(f"element attendu illisible : {morceau!r}")
        attendus.append(Attendu(trouve.group(1), int(trouve.group(2))))
    return tuple(attendus)


def lire_questions(chemin: Path) -> list[Question]:
    with chemin.open(encoding="utf-8", newline="") as flux:
        lecteur = csv.DictReader(flux)
        manquantes = set(COLONNES) - set(lecteur.fieldnames or [])
        if manquantes:
            raise ValueError(f"colonnes manquantes : {sorted(manquantes)}")
        lignes = list(lecteur)

    questions: list[Question] = []
    for ligne in lignes:
        photo = ligne["photo"].strip()
        questions.append(
            Question(
                question_id=ligne["question_id"].strip(),
                question=ligne["question"].strip(),
                photo=PROJECT_ROOT / photo if photo else None,
                utilisateur=ligne["utilisateur"].strip(),
                attendus=_parser_attendus(ligne["elements_attendus"]),
                type_question=ligne["type_question"].strip(),
            )
        )
    if len(questions) != 20:
        raise ValueError(f"20 questions attendues, {len(questions)} trouvees")
    return questions


def rang_element(resultats: list[Resultat], attendus: tuple[Attendu, ...]) -> int | None:
    for rang, resultat in enumerate(resultats, start=1):
        if any(
            resultat.document_id == attendu.document_id and resultat.page == attendu.page
            for attendu in attendus
        ):
            return rang
    return None


def rang_document(resultats: list[Resultat], attendus: tuple[Attendu, ...]) -> int | None:
    documents = {attendu.document_id for attendu in attendus}
    for rang, resultat in enumerate(resultats, start=1):
        if resultat.document_id in documents:
            return rang
    return None


def evaluer(rechercheur: Rechercheur, questions: list[Question], limite: int) -> list[dict[str, object]]:
    lignes: list[dict[str, object]] = []
    for configuration in CONFIGURATIONS:
        print(f"== configuration {configuration}")
        for question in questions:
            photo = (
                question.photo.read_bytes()
                if configuration == "hybride" and question.photo is not None
                else None
            )
            debut = time.perf_counter()
            try:
                resultats = rechercheur.rechercher(
                    question.utilisateur,
                    question.question,
                    photo=photo,
                    limite=limite,
                    configuration=configuration,
                )
                refus = 0
            except AccesRefuse:
                resultats = []
                refus = 1
            duree = (time.perf_counter() - debut) * 1000

            rang_e = rang_element(resultats, question.attendus)
            rang_d = rang_document(resultats, question.attendus)
            succes = int(rang_e is not None and rang_e <= 5)
            premier = resultats[0] if resultats else None
            lignes.append(
                {
                    "question_id": question.question_id,
                    "type_question": question.type_question,
                    "configuration": configuration,
                    "utilisateur": question.utilisateur,
                    "elements_attendus": " | ".join(
                        f"{attendu.document_id} p.{attendu.page}"
                        for attendu in question.attendus
                    ),
                    "photo": question.photo.name if question.photo else "",
                    "acces_refuse": refus,
                    "rang_element": rang_e or "",
                    "rang_document": rang_d or "",
                    "succes_top5": succes,
                    "document_top1": premier.document_id if premier else "",
                    "page_top1": premier.page if premier else "",
                    "documents_top5": " | ".join(resultat.document_id for resultat in resultats[:5]),
                    "duree_ms": f"{duree:.0f}",
                }
            )
            etat = "ok" if succes else ("doc" if rang_d and rang_d <= 5 else "manque")
            print(
                f"  {question.question_id} {etat:<6} rang_element={rang_e} "
                f"rang_document={rang_d}",
                flush=True,
            )
    return lignes


def _moyenne(valeurs: list[float]) -> float:
    return sum(valeurs) / len(valeurs) if valeurs else 0.0


def calculer_metriques(lignes: list[dict[str, object]]) -> dict[str, object]:
    resultat: dict[str, object] = {}
    for configuration in CONFIGURATIONS:
        sous_ensemble = [
            ligne for ligne in lignes if str(ligne["configuration"]) == configuration
        ]
        rangs = [
            int(str(ligne["rang_element"])) if str(ligne["rang_element"]) else None
            for ligne in sous_ensemble
        ]
        rangs_doc = [
            int(str(ligne["rang_document"])) if str(ligne["rang_document"]) else None
            for ligne in sous_ensemble
        ]
        succes = [int(str(ligne["succes_top5"])) for ligne in sous_ensemble]
        mrr = _moyenne(
            [1 / rang if rang is not None and rang <= 10 else 0.0 for rang in rangs]
        )
        mrr_doc = _moyenne(
            [1 / rang if rang is not None and rang <= 10 else 0.0 for rang in rangs_doc]
        )
        par_type: dict[str, dict[str, float]] = {}
        for type_question in sorted({str(ligne["type_question"]) for ligne in sous_ensemble}):
            du_type = [
                ligne for ligne in sous_ensemble if str(ligne["type_question"]) == type_question
            ]
            par_type[type_question] = {
                "n": float(len(du_type)),
                "recall_5": _moyenne([float(str(ligne["succes_top5"])) for ligne in du_type]),
            }
        resultat[configuration] = {
            "n": len(sous_ensemble),
            "recall_5": _moyenne([float(valeur) for valeur in succes]),
            "mrr_10": mrr,
            "recall_5_document": _moyenne(
                [
                    float(
                        int(
                            str(ligne["rang_document"]) != ""
                            and int(str(ligne["rang_document"])) <= 5
                        )
                    )
                    for ligne in sous_ensemble
                ]
            ),
            "mrr_10_document": mrr_doc,
            "par_type": par_type,
        }
    return resultat


def main(argv: list[str] | None = None) -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--questions", type=Path, default=QUESTIONS)
    analyseur.add_argument("--sortie", type=Path, default=SORTIE)
    analyseur.add_argument("--metriques", type=Path, default=METRIQUES)
    analyseur.add_argument("--limite", type=int, default=10)
    arguments = analyseur.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parametres = get_settings()
    rechercheur = Rechercheur(
        parametres.qdrant_url,
        parametres.data_dir / "indexation",
        reranker=parametres.reranker,
        adaptateur_reranker=parametres.reranker_adaptateur_effectif,
        modele_reranker=parametres.reranker_modele,
    )
    questions = lire_questions(arguments.questions)

    lignes = evaluer(rechercheur, questions, arguments.limite)

    arguments.sortie.parent.mkdir(parents=True, exist_ok=True)
    with arguments.sortie.open("w", encoding="utf-8", newline="") as flux:
        ecrivain = csv.DictWriter(flux, fieldnames=list(lignes[0].keys()), delimiter=",")
        ecrivain.writeheader()
        ecrivain.writerows(lignes)

    metriques = calculer_metriques(lignes)
    arguments.metriques.write_text(
        json.dumps(metriques, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"\nEcrit : {arguments.sortie}")
    print(f"Ecrit : {arguments.metriques}")
    for configuration in CONFIGURATIONS:
        valeurs = metriques[configuration]
        assert isinstance(valeurs, dict)
        print(
            f"  {configuration:<8} Recall@5={valeurs['recall_5']:.3f}  "
            f"MRR@10={valeurs['mrr_10']:.3f}  "
            f"(document : Recall@5={valeurs['recall_5_document']:.3f}, "
            f"MRR@10={valeurs['mrr_10_document']:.3f})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

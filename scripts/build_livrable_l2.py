"""Assemble l'archive du livrable 2 au format impose par les consignes.

L'archive n'est pas assemblee a la main : elle est recopiee depuis le depot, et
le lien GitHub est lu dans le remonte distant de git. Un depot sans remonte
echoue avec un message explicite plutot que de produire une archive avec un
lien vide, qui serait consideree comme non rendue.

Structure produite (noms imposes, rien d'autre a la racine) :

    L2_MaintiDoc_CHATER.zip
    └── L2_MaintiDoc_CHATER/
        ├── Rapport.pdf
        ├── Veille.pdf
        ├── LienGitHub.txt
        ├── README.md
        └── L2_MaintiDoc_CHATER_Resultats/
            ├── questions_test.csv
            ├── resultats_evaluation.csv
            ├── inventaire.csv
            ├── sources_veille.csv
            ├── benchmark_outils.csv
            └── captures/
                ├── recherche_texte.png
                ├── recherche_photo.png
                └── acces_refuse.png

La verification relit l'archive produite, pas l'intention : nombre de pages des
PDF, en-tetes et volumetrie des CSV, signature des captures. Une archive
incomplete fait echouer la construction.
"""

from __future__ import annotations

import argparse
import csv
import io
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pymupdf

EQUIPE = "CHATER"
RACINE = f"L2_MaintiDoc_{EQUIPE}"
RESULTATS = f"{RACINE}_Resultats"
TAG = "v0.2-L2"

RAPPORT = "Rapport.pdf"
VEILLE = "Veille.pdf"
LIEN = "LienGitHub.txt"
README = "README.md"

CAPTURES = ("recherche_texte.png", "recherche_photo.png", "acces_refuse.png")
CSV_RESULTATS = (
    "questions_test.csv",
    "resultats_evaluation.csv",
    "inventaire.csv",
    "sources_veille.csv",
    "benchmark_outils.csv",
)

FICHIERS_ATTENDUS = {
    f"{RACINE}/{RAPPORT}",
    f"{RACINE}/{VEILLE}",
    f"{RACINE}/{LIEN}",
    f"{RACINE}/{README}",
    *(f"{RACINE}/{RESULTATS}/{nom}" for nom in CSV_RESULTATS),
    *(f"{RACINE}/{RESULTATS}/captures/{nom}" for nom in CAPTURES),
}
DOSSIERS_ATTENDUS = {
    f"{RACINE}/",
    f"{RACINE}/{RESULTATS}/",
    f"{RACINE}/{RESULTATS}/captures/",
}


def lien_github(explicite: str | None) -> str:
    """URL du depot, sans dependre de la forme du remonte local.

    Meme regle que pour le livrable 1 : un remonte SSH n'est pas ouvrable par
    l'enseignante, il est converti en URL https. La fonction est dupliquee
    plutot qu'importee pour que chaque script de livrable reste executable seul.
    """
    if explicite:
        return explicite.strip()
    resultat = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    if resultat.returncode != 0 or not resultat.stdout.strip():
        raise SystemExit(
            "Aucun remonte git 'origin'. Creer le depot GitHub, puis :\n"
            "  git remote add origin https://github.com/<compte>/maintidoc.git\n"
            "ou relancer avec --url https://github.com/<compte>/maintidoc"
        )
    url = resultat.stdout.strip()
    if url.startswith("git@github.com:"):
        url = "https://github.com/" + url.removeprefix("git@github.com:")
    return url.removesuffix(".git")


def construire(racine: Path, sortie: Path, url: str) -> Path:
    livrable = racine / "docs" / "livrable-2"
    sources = {
        RAPPORT: livrable / f"L2_MaintiDoc_{EQUIPE}_Rapport.pdf",
        VEILLE: livrable / f"L2_MaintiDoc_{EQUIPE}_Veille.pdf",
        README: livrable / "README_livrable.md",
    }
    for chemin in sources.values():
        if not chemin.is_file():
            raise SystemExit(
                f"Piece absente : {chemin}\nLancer : python -m scripts.gen_rapport_l2"
            )

    with tempfile.TemporaryDirectory(prefix="maintidoc_zip_l2_") as temporaire:
        dossier = Path(temporaire) / RACINE
        dossier.mkdir()
        for nom, chemin in sources.items():
            shutil.copy2(chemin, dossier / nom)
        (dossier / LIEN).write_text(
            f"{url}\nTag {TAG} : {url}/tree/{TAG}\n", encoding="utf-8"
        )

        resultats = dossier / RESULTATS
        resultats.mkdir()
        for nom, chemin in {
            "questions_test.csv": racine / "eval" / "questions_test.csv",
            "resultats_evaluation.csv": racine / "eval" / "resultats_evaluation.csv",
            "inventaire.csv": racine / "corpus" / "inventaire.csv",
            "sources_veille.csv": racine / "docs" / "veille" / "sources_veille.csv",
            "benchmark_outils.csv": racine / "eval" / "benchmark_outils.csv",
        }.items():
            if not chemin.is_file():
                raise SystemExit(f"Resultat absent : {chemin}")
            shutil.copy2(chemin, resultats / nom)

        captures = resultats / "captures"
        captures.mkdir()
        for nom in CAPTURES:
            chemin = racine / f"{RACINE}_Resultats" / "captures" / nom
            if not chemin.is_file():
                raise SystemExit(f"Capture absente : {chemin}")
            shutil.copy2(chemin, captures / nom)

        sortie.parent.mkdir(parents=True, exist_ok=True)
        sortie.unlink(missing_ok=True)
        with zipfile.ZipFile(sortie, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(dossier, RACINE + "/")
            for chemin in sorted(dossier.rglob("*")):
                archive.write(chemin, chemin.relative_to(Path(temporaire)).as_posix())

    return sortie


def _lire_csv(flux: zipfile.ZipFile, nom: str) -> tuple[list[str], list[dict[str, str]]]:
    with flux.open(nom) as brut:
        texte = io.TextIOWrapper(brut, encoding="utf-8-sig")
        lecteur = csv.DictReader(texte)
        lignes = list(lecteur)
        return list(lecteur.fieldnames or []), lignes


def verifier(archive: Path) -> list[str]:
    """Controle l'archive apres coup, sur le fichier produit et non sur l'intention."""
    with zipfile.ZipFile(archive) as flux:
        noms = flux.namelist()
        dossiers = {nom for nom in noms if nom.endswith("/")}
        fichiers = set(noms) - dossiers

        if fichiers != FICHIERS_ATTENDUS:
            manquants = sorted(FICHIERS_ATTENDUS - fichiers)
            superflus = sorted(fichiers - FICHIERS_ATTENDUS)
            raise SystemExit(
                "Contenu inattendu. Manquants : "
                + (", ".join(manquants) or "aucun")
                + " ; superflus : "
                + (", ".join(superflus) or "aucun")
            )
        if dossiers != DOSSIERS_ATTENDUS:
            raise SystemExit("Dossiers inattendus : " + ", ".join(sorted(dossiers)))

        lien = flux.read(f"{RACINE}/{LIEN}").decode("utf-8")
        if TAG not in lien or "https://github.com/" not in lien:
            raise SystemExit(f"LienGitHub.txt ne cite pas le tag {TAG} : {lien!r}")

        with flux.open(f"{RACINE}/{RAPPORT}") as brut:
            rapport = pymupdf.open(stream=brut.read(), filetype="pdf")
        with flux.open(f"{RACINE}/{VEILLE}") as brut:
            veille = pymupdf.open(stream=brut.read(), filetype="pdf")
        if rapport.page_count < 9:
            raise SystemExit(f"Rapport trop court : {rapport.page_count} pages")
        if not 3 <= veille.page_count <= 4:
            raise SystemExit(f"Veille hors format : {veille.page_count} pages")
        pages_rapport, pages_veille = rapport.page_count, veille.page_count

        entete, questions = _lire_csv(
            flux, f"{RACINE}/{RESULTATS}/questions_test.csv"
        )
        attendu = [
            "question_id",
            "question",
            "photo",
            "utilisateur",
            "elements_attendus",
            "type_question",
        ]
        if entete != attendu:
            raise SystemExit(f"En-tete des questions inattendu : {entete}")
        if len(questions) != 20:
            raise SystemExit(f"Jeu de questions : {len(questions)} lignes au lieu de 20")
        with_photo = sum(1 for ligne in questions if ligne["photo"].strip())
        types = {ligne["type_question"] for ligne in questions}
        if with_photo < 5:
            raise SystemExit(f"Questions avec photo : {with_photo} au lieu de 5")
        if not {"ambigue", "contradictoire"} <= types:
            raise SystemExit("Types ambigue et contradictoire absents du jeu")

        _, resultats = _lire_csv(
            flux, f"{RACINE}/{RESULTATS}/resultats_evaluation.csv"
        )
        if len(resultats) != 40:
            raise SystemExit(f"Resultats : {len(resultats)} lignes au lieu de 40")
        configurations = {ligne["configuration"] for ligne in resultats}
        if configurations != {"texte", "hybride"}:
            raise SystemExit(f"Configurations inattendues : {configurations}")

        _, inventaire = _lire_csv(flux, f"{RACINE}/{RESULTATS}/inventaire.csv")
        if len(inventaire) != 40:
            raise SystemExit(f"Inventaire : {len(inventaire)} lignes au lieu de 40")

        entete_sources, sources = _lire_csv(
            flux, f"{RACINE}/{RESULTATS}/sources_veille.csv"
        )
        for colonne in ("theme", "source_primaire", "verifie_le", "decision"):
            if colonne not in entete_sources:
                raise SystemExit(f"Colonne absente de sources_veille.csv : {colonne}")
        if len(sources) < 5:
            raise SystemExit(f"Sources de veille : {len(sources)} au lieu de 5")
        if len({ligne["theme"] for ligne in sources}) < 4:
            raise SystemExit("Moins de quatre themes de veille")
        if sum(1 for ligne in sources if ligne["source_primaire"] == "oui") < 2:
            raise SystemExit("Moins de deux sources primaires")
        if any(int(ligne["date"][:4]) < 2023 for ligne in sources):
            raise SystemExit("Une source de veille date d'avant 2023")

        _, benchmark = _lire_csv(
            flux, f"{RACINE}/{RESULTATS}/benchmark_outils.csv"
        )
        decisions = {ligne["decision"] for ligne in benchmark}
        if not {"retenu", "ecarte"} <= decisions:
            raise SystemExit(f"Benchmark incomplet : decisions {decisions}")

        for nom in CAPTURES:
            with flux.open(f"{RACINE}/{RESULTATS}/captures/{nom}") as image:
                if image.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise SystemExit(f"Capture qui n'est pas un PNG : {nom}")

    return [
        f"{len(noms)} entrees, {len(fichiers)} fichiers",
        f"rapport : {pages_rapport} pages ; veille : {pages_veille} pages",
        f"{len(questions)} questions, {len(resultats)} executions, "
        f"{len(inventaire)} documents",
        f"{len(sources)} sources de veille, {len(benchmark)} lignes de benchmark",
        f"{archive.stat().st_size / 1024 / 1024:.1f} Mio",
    ]


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Assemble le ZIP du livrable 2")
    parseur.add_argument(
        "--url", default=None, help="URL du depot, si le remonte git ne suffit pas"
    )
    parseur.add_argument("--sortie", default=None, help="chemin du ZIP produit")
    options = parseur.parse_args(argv)

    racine = Path(__file__).resolve().parent.parent
    sortie = (
        Path(options.sortie)
        if options.sortie
        else racine / "docs" / "livrable-2" / f"{RACINE}.zip"
    )
    url = lien_github(options.url)
    archive = construire(racine, sortie, url)
    for ligne in verifier(archive):
        print(f"  {ligne}")
    print(f"\n{archive} — {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

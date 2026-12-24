"""Jeu de paires pour l'adaptation du reranker (phase 6).

Le jeu est construit par script, sans tirage manuel de paires :

- la partition train / validation / test est fixee par document (et par
  groupe de documents jumeaux : versions successives, scan et original), pour
  qu'aucun document ne soit partage entre deux ensembles ;
- chaque question est derivee d'un element informatif du corpus (texte,
  tableau, page OCR), avec un gabarit choisi selon le type de document et son
  contenu (ligne de tableau, valeur numerique, etape numerotee) ;
- un seul negatif difficile est associe par question : il est mine dans les
  rangs 5 a 50 de la recherche, dans le meme ensemble, de preference meme
  famille, autre equipement, meme type de document et proche lexicalement.

Le fichier produit est ``ft/triples.jsonl`` ; les paires ne contiennent ni
identifiant de document partage entre ensembles ni contenu d'un autre ensemble.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maintidoc.ingestion.elements import Element

GRAINE = 42
QUESTION_MAX_PAR_ELEMENT = 8

# Partition fixee par groupe de documents proches, stratifiee en rotation sur
# les types : chaque type de document (manuel, procedure, fiche de securite,
# historique, codes d'alarme) et les deux familles sont presents dans
# l'entrainement et dans le test, mais sur des groupes differents (par exemple
# manuels ASC en train, manuels portes en test ; fiches portes en train, fiches
# ASC en test). Les scans restent avec leur original quand il existe et les
# scans de procedure restent hors du train pour mesurer l'adaptation sur des
# passages OCR jamais vus. La validation couvre les manuels anglais et les
# procedures restantes : elle sert a choisir l'epoque, jamais a entrainer.
PARTITION_DOCUMENTS: dict[str, tuple[str, ...]] = {
    "train": (
        # Manuels ASC (groupe de documents jumeaux)
        "asc_manuel_a",
        "asc_manuel_a_v2",
        "asc_manuel_mc",
        # Fiches de securite portes
        "pa_fiche_secu_pincement",
        "pa_fiche_secu_vent",
        # Historiques portes
        "pa_histo_pa01",
        "pa_histo_pg01",
        # Codes d'alarme ASC
        "asc_codes_defaut",
        # Procedures ASC et portes
        "asc_proc_consignation",
        "asc_proc_deblocage",
        "asc_proc_entretien_mensuel",
        "pa_contrat_maintenance",
        "pa_proc_reglage_capteurs",
        # Documents sans passage informatif (figures, photos, schema)
        "asc_photo_armoire",
        "asc_photo_boite_cabine",
        "asc_schema_armoire",
        "pa_schema_boucle",
    ),
    "val": (
        # Manuels anglais (seule couverture manuel en validation)
        "asc_manuel_en",
        "pa_manuel_en",
        # Procedures restantes
        "asc_controle_periodique",
        "pa_note_internet",
        "pa_proc_entretien",
        "pa_proc_scannee",
        # Documents sans passage informatif
        "asc_photo_plaque",
        "pa_photo_plaque",
        "pa_photo_boite_cmd",
        "pa_photo_voyant",
        "pa_schema_moteur",
    ),
    "test": (
        # Manuels portes (groupe de documents jumeaux)
        "pa_manuel_pa01",
        "pa_manuel_pg01",
        "pa_manuel_scanne",
        # Fiches de securite ASC
        "asc_fiche_secu_cuvette",
        "asc_fiche_secu_elec",
        # Historiques ASC
        "asc_histo_a_2025",
        "asc_histo_b_2025",
        # Codes d'alarme portes
        "pa_codes_defaut",
        # Procedures (dont un scan)
        "asc_proc_scannee",
        "pa_proc_degagement",
        # Documents sans passage informatif
        "asc_note_service",
        "asc_schema_boucle_secu",
    ),
}

# Documents proches (meme document a une autre version, original et scan,
# manuels du meme gabarit, fiches jumelles) : ils restent dans un seul ensemble
# pour ne pas evaluer sur une copie du train. Ces groupes sont issus du
# controle de similarite lexicale (Jaccard des mots >= 0,75) et de la
# provenance des scans.
DOCUMENTS_PROCHES: tuple[tuple[str, ...], ...] = (
    ("asc_manuel_a", "asc_manuel_a_v2", "asc_manuel_mc"),
    ("pa_manuel_pa01", "pa_manuel_pg01", "pa_manuel_scanne"),
    ("asc_fiche_secu_cuvette", "asc_fiche_secu_elec"),
    ("pa_fiche_secu_pincement", "pa_fiche_secu_vent"),
    ("asc_histo_a_2025", "asc_histo_b_2025"),
    ("pa_histo_pa01", "pa_histo_pg01"),
    ("asc_photo_plaque", "pa_photo_plaque"),
)

_MOT = re.compile(r"[A-Za-zÀ-ÿ0-9]+(?:['\u2019-][A-Za-zÀ-ÿ0-9]+)?")
_NOMBRE_UNITE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:mm|cm|m/s|m|kg|s|min|h|V|mA|A|%|°C|Hz|N|Nm)\b",
    re.IGNORECASE,
)
_ETAPE = re.compile(r"(?:^|\s)(\d+)\.\s+")
_NUMERO_SECTION = re.compile(r"^\d+(?:\.\d+)*[\.\)]?\s*")

_MOTS_VIDES = frozenset(
    {
        "alors",
        "apres",
        "auquel",
        "aussi",
        "autre",
        "avant",
        "avec",
        "avoir",
        "cette",
        "chaque",
        "comme",
        "dans",
        "depuis",
        "doit",
        "doivent",
        "donc",
        "dont",
        "elle",
        "elles",
        "entre",
        "encore",
        "est",
        "etre",
        "faire",
        "faut",
        "leurs",
        "lors",
        "mais",
        "meme",
        "moins",
        "nous",
        "pour",
        "peut",
        "plus",
        "plusieurs",
        "sans",
        "selon",
        "sont",
        "sous",
        "tous",
        "tout",
        "toute",
        "toutes",
        "tres",
        "une",
        "vers",
        "vous",
        "document",
        "documents",
        "interne",
        "diffuser",
        "service",
        "maintenance",
        "équipement",
        "equipement",
        "equipements",
        "équipements",
        "concerné",
        "concerne",
    }
)


@dataclass(frozen=True)
class Requete:
    """Une question d'entrainement ou d'evaluation, avant appariement negatif."""

    question: str
    gabarit: str


def partition_par_document() -> dict[str, str]:
    """Retourne ``document_id -> ensemble`` et verifie l'unicite."""
    affectation: dict[str, str] = {}
    for ensemble, documents in PARTITION_DOCUMENTS.items():
        for document in documents:
            if document in affectation:
                raise ValueError(f"document dans deux ensembles : {document}")
            affectation[document] = ensemble
    return affectation


def valider_partition(elements: list[Element]) -> None:
    """Controle la partition par document et les groupes de documents proches."""
    affectation = partition_par_document()
    documents = {element.document_id for element in elements}
    manquants = sorted(documents - set(affectation))
    inconnus = sorted(set(affectation) - documents)
    if manquants or inconnus:
        raise ValueError(f"partition invalide : manquants={manquants}, inconnus={inconnus}")
    for groupe in DOCUMENTS_PROCHES:
        ensembles = {affectation[document] for document in groupe if document in affectation}
        if len(ensembles) > 1:
            raise ValueError(f"documents proches separes entre ensembles : {groupe}")
        if len(set(groupe) & documents) not in (0, len(groupe)):
            raise ValueError(f"groupe de documents proches incomplet : {groupe}")


def normaliser(texte: str) -> str:
    return re.sub(r"\s+", " ", texte).strip()


def est_informatif(element: Element) -> bool:
    """Ecarte les en-tetes, mentions de diffusion, figures et blocs de reference.

    Les figures sont ecartees du jeu textuel : leur legende se resume souvent
    au titre, ce qui rendrait les questions triviales. Les pages OCR restent
    incluses, ce sont elles que le reranker doit apprendre a trier.
    """
    if element.usage_test == "injection" or element.type_element == "figure":
        return False
    texte = normaliser(element.texte)
    bas = texte.lower()
    if len(texte) < 55:
        return False
    if "référence document" in bas or "reference document" in bas:
        return False
    if len(re.findall(r"[A-Za-zÀ-ÿ0-9]", texte)) < 25:
        return False
    if "for information only" in bas:
        return False
    return not ("document interne" in bas and len(texte) < 140)


def _hash_entier(graine: str) -> int:
    return int(hashlib.sha256(graine.encode("utf-8")).hexdigest()[:12], 16)


def _section_courte(section: str, titre: str) -> str:
    morceau = section.split(">")[-1].strip()
    morceau = _NUMERO_SECTION.sub("", morceau).strip()
    if not morceau or morceau.upper() in ("VERTICALIS", "PORTALIS"):
        return titre
    return morceau


def _designation(element: Element) -> str:
    equipement = element.equipements[0] if element.equipements else ""
    if equipement.startswith("ASC-"):
        return f"l'ascenseur {equipement}"
    if equipement.startswith("MC-"):
        return f"le monte-charge {equipement}"
    if equipement.startswith("PA-"):
        return f"la porte {equipement}"
    if equipement.startswith("PG-"):
        return f"le portail {equipement}"
    return f"l'équipement {equipement}".strip()


def _famille_libelle(element: Element) -> str:
    return "ascenseurs" if element.famille == "ascenseurs" else "portes automatiques"


def _mots_cles(texte: str, maximum: int = 3) -> list[str]:
    mots = [
        mot.lower()
        for mot in _MOT.findall(texte)
        if len(mot) >= 5 and mot.lower() not in _MOTS_VIDES and not mot.isdigit()
    ]
    comptes = Counter(mots)
    tries = sorted(comptes, key=lambda mot: (-comptes[mot], -len(mot), mot))
    return tries[:maximum]


def _phrases(texte: str) -> list[str]:
    return [normaliser(p) for p in re.split(r"(?<=[.!?])\s+|\n+", texte) if p.strip()]


def _sujet_numerique(phrase: str) -> str:
    trouve = _NOMBRE_UNITE.search(phrase)
    if trouve is None:
        return ""
    avant = phrase[: trouve.start()].strip(" -\u2013\u2014:;,")
    avant = re.sub(
        r"\s+(?:est|sont|doit|doivent|reste|restent|se situe|se situent|vaut|valent|"
        r"correspond|comporte|mesure|fixé|fixée|réglé|réglée|estimé|estimée|"
        r"autorisé|autorisée|nécessite|prévoit)\b.*$",
        "",
        avant,
        flags=re.IGNORECASE,
    )
    avant = re.sub(r"^(?:le|la|les|un|une|des|l'|d')\s*", "", avant, flags=re.IGNORECASE)
    mots = avant.strip(" -\u2013\u2014:;,").split()
    if 2 <= len(mots) <= 9:
        return " ".join(mots)
    return ""


def _lire_tableau(texte: str) -> tuple[str, list[str], list[list[str]]]:
    lignes = [ligne.strip() for ligne in texte.splitlines() if ligne.strip()]
    if len(lignes) < 3:
        return "", [], []
    titre = lignes[0]
    entetes = [cellule.strip() for cellule in lignes[1].split("|")]
    if len(entetes) < 2:
        return "", [], []
    donnees: list[list[str]] = []
    for ligne in lignes[2:]:
        cellules = [cellule.strip() for cellule in ligne.split("|")]
        if len(cellules) == len(entetes):
            donnees.append(cellules)
    return titre, entetes, donnees


def _echantillon_lignes(
    lignes: list[list[str]], maximum: int, graine: str
) -> list[list[str]]:
    if len(lignes) <= maximum:
        return lignes
    index = list(range(len(lignes)))
    random.Random(_hash_entier(graine)).shuffle(index)
    return [lignes[i] for i in sorted(index[:maximum])]


def _requetes_tableau(element: Element, designation: str) -> list[Requete]:
    titre_table, entetes, lignes = _lire_tableau(element.texte)
    if not entetes or not lignes:
        return []
    bas = [entete.lower() for entete in entetes]
    titre = element.titre_document
    requetes: list[Requete] = []

    if "code" in bas and "libellé" in bas:
        i_code, i_lib = bas.index("code"), bas.index("libellé")
        i_cause = bas.index("cause probable") if "cause probable" in bas else None
        i_action = bas.index("action attendue") if "action attendue" in bas else None
        echantillon = _echantillon_lignes(lignes, 3, element.element_id + ":code")
        for ligne in echantillon:
            code = ligne[i_code]
            libelle = ligne[i_lib]
            requetes.append(
                Requete(
                    f"Que signifie le code de défaut {code} ({libelle}) sur "
                    f"{designation} ?",
                    "tableau_code_signification",
                )
            )
            if i_action is not None:
                requetes.append(
                    Requete(
                        f"Quelle action faut-il appliquer pour le code {code} sur "
                        f"{designation} selon « {titre} » ?",
                        "tableau_code_action",
                    )
                )
            elif i_cause is not None:
                requetes.append(
                    Requete(
                        f"Quelle est la cause probable du code {code} sur {designation} ?",
                        "tableau_code_cause",
                    )
                )
        return requetes

    if "date" in bas and "intervention réalisée" in bas:
        i_date = bas.index("date")
        i_code_histo = bas.index("code") if "code" in bas else None
        echantillon = _echantillon_lignes(lignes, 4, element.element_id + ":histo")
        for numero, ligne in enumerate(echantillon):
            date = ligne[i_date]
            if numero % 2 == 0:
                requetes.append(
                    Requete(
                        f"Quelle intervention a été réalisée le {date} sur {designation} ?",
                        "historique_date_intervention",
                    )
                )
            else:
                code = ligne[i_code_histo] if i_code_histo is not None else ""
                requetes.append(
                    Requete(
                        f"Quel défaut ou quelle intervention a été traité le {date} "
                        f"sur {designation} ?",
                        "historique_date_code",
                    )
                )
            requetes.append(
                Requete(
                    f"Quelle opération est consignée à la date du {date} sur "
                    f"{designation} dans « {titre} » ?",
                    "historique_date_operation",
                )
            )
        return requetes

    if "point de contrôle" in bas and "critère d'acceptation" in bas:
        echantillon = _echantillon_lignes(lignes, 4, element.element_id + ":controle")
        for ligne in echantillon:
            point = ligne[0]
            requetes.append(
                Requete(
                    f"Quel est le critère d'acceptation pour « {point} » dans "
                    f"« {titre} » ?",
                    "tableau_point_controle",
                )
            )
            requetes.append(
                Requete(
                    f"Quelle valeur doit atteindre « {point} » pour être conforme "
                    f"sur {designation} ({titre}) ?",
                    "tableau_point_controle_seuil",
                )
            )
        return requetes

    if "caractéristique" in bas and "valeur" in bas:
        echantillon = _echantillon_lignes(lignes, 4, element.element_id + ":carac")
        for ligne in echantillon:
            requetes.append(
                Requete(
                    f"Quelle est la valeur de « {ligne[0]} » pour {designation} ?",
                    "tableau_caracteristique",
                )
            )
            requetes.append(
                Requete(
                    f"Combien vaut « {ligne[0]} » sur {designation} d'après « {titre} » ?",
                    "tableau_caracteristique_valeur",
                )
            )
        return requetes

    if "opération" in bas and "périodicité" in bas:
        echantillon = _echantillon_lignes(lignes, 4, element.element_id + ":periodicite")
        for ligne in echantillon:
            requetes.append(
                Requete(
                    f"À quelle fréquence doit être réalisée l'opération « {ligne[0]} » "
                    f"sur {designation} ?",
                    "tableau_periodicite",
                )
            )
            requetes.append(
                Requete(
                    f"Tous les combien faut-il réaliser « {ligne[0]} » sur "
                    f"{designation} selon « {titre} » ?",
                    "tableau_periodicite_frequence",
                )
            )
        return requetes

    if "risque" in bas and "situation d'exposition" in bas:
        echantillon = _echantillon_lignes(lignes, 2, element.element_id + ":risque")
        for ligne in echantillon:
            requetes.append(
                Requete(
                    f"Dans quelle situation le risque « {ligne[0]} » survient-il sur "
                    f"{designation} ?",
                    "tableau_risque",
                )
            )
        return requetes

    if "risque" in bas and "gravité" in bas:
        echantillon = _echantillon_lignes(lignes, 2, element.element_id + ":risque")
        for ligne in echantillon:
            requetes.append(
                Requete(
                    f"Quelle est la gravité du risque « {ligne[0]} » sur {designation} ?",
                    "tableau_risque_gravite",
                )
            )
        return requetes

    if len(requetes) == 0:
        requetes.append(
            Requete(
                f"Que contient le tableau « {titre_table} » du document « {titre} » "
                f"pour {designation} ?",
                "tableau_generique",
            )
        )
        requetes.append(
            Requete(
                f"Quelles valeurs figurent dans le tableau « {titre_table} » sur "
                f"{designation} ({titre}) ?",
                "tableau_generique_contenu",
            )
        )
    return requetes


def _requetes_section(element: Element, designation: str, section: str, titre: str) -> list[Requete]:
    # Plusieurs formulations par section : le technicien ne reprend pas la
    # rubrication du manuel. Chaque question vise le meme passage, avec un
    # gabarit distinct, et le jeu final est plafonne par element.
    if element.type_document == "procedure":
        return [
            Requete(
                f"Quelles consignes la procédure « {titre} » donne-t-elle pour "
                f"« {section} » sur {designation} ?",
                "section_procedure",
            ),
            Requete(
                f"Que doit faire un technicien de {_famille_libelle(element)} au sujet de "
                f"« {section} » dans « {titre} » ?",
                "section_procedure_action",
            ),
            Requete(
                f"Comment procéder pour « {section} » sur {designation} selon la "
                f"procédure « {titre} » ?",
                "section_procedure_comment",
            ),
            Requete(
                f"Quelles précautions la procédure « {titre} » impose-t-elle à "
                f"« {section} » pour {designation} ?",
                "section_procedure_precaution",
            ),
            Requete(
                f"Quelle est la marche à suivre selon « {titre} » pour "
                f"« {section} » sur {designation} ?",
                "section_procedure_marche",
            ),
            Requete(
                f"Qu'indique la procédure « {titre} » au sujet de « {section} » "
                f"pour {designation} ?",
                "section_procedure_indication",
            ),
        ]
    if element.type_document == "manuel":
        return [
            Requete(
                f"Que dit le manuel « {titre} » sur « {section} » pour {designation} ?",
                "section_manuel",
            ),
            Requete(
                f"Quelles sont les consignes du manuel de {designation} concernant "
                f"« {section} » ?",
                "section_manuel_consignes",
            ),
            Requete(
                f"Comment vérifier ou entretenir « {section} » sur {designation} "
                f"d'après le manuel « {titre} » ?",
                "section_manuel_entretien",
            ),
            Requete(
                f"Quelles indications le manuel « {titre} » donne-t-il pour "
                f"« {section} » sur {designation} ?",
                "section_manuel_indication",
            ),
            Requete(
                f"Où trouver dans le manuel « {titre} » les instructions pour "
                f"« {section} » sur {designation} ?",
                "section_manuel_instruction",
            ),
            Requete(
                f"Que préconise le manuel « {titre} » pour « {section} » sur "
                f"{designation} ?",
                "section_manuel_preconisation",
            ),
        ]
    if element.type_document == "fiche_securite":
        return [
            Requete(
                f"Quelles mesures de prévention sont prévues pour « {section} » dans "
                f"la fiche « {titre} » ?",
                "section_fiche_prevention",
            ),
            Requete(
                f"Que prévoit la fiche de sécurité « {titre} » concernant « {section} » "
                f"pour {designation} ?",
                "section_fiche_risque",
            ),
            Requete(
                f"Quels risques ou équipements de protection sont décrits pour "
                f"« {section} » dans la fiche « {titre} » ?",
                "section_fiche_epi",
            ),
            Requete(
                f"Quelles précautions faut-il prendre pour « {section} » sur "
                f"{designation} selon la fiche « {titre} » ?",
                "section_fiche_precaution",
            ),
            Requete(
                f"Quelles consignes de sécurité la fiche « {titre} » donne-t-elle "
                f"pour « {section} » sur {designation} ?",
                "section_fiche_consigne",
            ),
            Requete(
                f"Comment se protéger pour « {section} » sur {designation} selon "
                f"la fiche « {titre} » ?",
                "section_fiche_protection",
            ),
        ]
    if element.type_document == "historique":
        return [
            Requete(
                f"Que contient l'historique « {titre} » concernant « {section} » pour "
                f"{designation} ?",
                "section_historique",
            ),
            Requete(
                f"Quelles interventions sont recensées pour « {section} » sur "
                f"{designation} dans « {titre} » ?",
                "section_historique_interventions",
            ),
            Requete(
                f"Quel est le contenu de l'historique « {titre} » pour "
                f"« {section} » ({designation}) ?",
                "section_historique_contenu",
            ),
        ]
    if element.type_document == "codes_alarme":
        return [
            Requete(
                f"Comment interpréter « {section} » dans le tableau des codes "
                f"« {titre} » ?",
                "section_codes",
            ),
            Requete(
                f"Que signifient les codes de « {section} » pour {designation} "
                f"dans « {titre} » ?",
                "section_codes_interpretation",
            ),
            Requete(
                f"Quelle est la signification de « {section} » dans « {titre} » "
                f"pour {designation} ?",
                "section_codes_signification",
            ),
        ]
    return [
        Requete(
            f"Que dit le document « {titre} » au sujet de « {section} » pour "
            f"{designation} ?",
            "section_generique",
        ),
        Requete(
            f"Quelles informations le document « {titre} » fournit-il sur "
            f"« {section} » pour {designation} ?",
            "section_generique_information",
        ),
    ]


def _requetes_specifiques(element: Element, designation: str) -> list[Requete]:
    """Questions derivees du contenu : valeur chiffree, etapes, OCR."""
    requetes: list[Requete] = []
    titre = element.titre_document
    if element.type_document in ("manuel", "procedure", "fiche_securite"):
        for phrase in _phrases(element.texte):
            sujet = _sujet_numerique(phrase)
            if sujet:
                requetes.append(
                    Requete(
                        f"Quelle valeur est indiquée pour « {sujet} » sur "
                        f"{designation} dans « {titre} » ?",
                        "valeur_numerique",
                    )
                )
                break
    if element.type_document in ("procedure", "manuel") and element.type_element == "texte":
        numeros = [int(numero) for numero in _ETAPE.findall(element.texte)]
        if len(numeros) >= 2:
            for numero in (numeros[0], numeros[-1]):
                requetes.append(
                    Requete(
                        f"Que faut-il faire à l'étape {numero} du document « "
                        f"{titre} » pour {designation} ?",
                        "etape_numerotee",
                    )
                )
    if element.type_element == "page_ocr":
        mots = _mots_cles(element.texte, maximum=3)
        requetes.append(
            Requete(
                f"Que contient la page {element.page} du document numérisé « {titre} » "
                f"pour {designation} ?",
                "ocr_page",
            )
        )
        if mots:
            requetes.append(
                Requete(
                    f"Que dit le document numérisé « {titre} » à propos de "
                    f"« {' et '.join(mots[:2])} » ?",
                    "ocr_mots_cles",
                )
            )
    return requetes


def generer_requetes(element: Element) -> list[Requete]:
    """Genere les questions d'un element informatif, sans doublon."""
    if not est_informatif(element):
        return []
    designation = _designation(element)
    titre = element.titre_document
    section = _section_courte(element.section, titre)
    requetes: list[Requete] = []
    if section.lower() not in ("documents de référence", "en cas d'anomalie"):
        requetes.extend(_requetes_section(element, designation, section, titre))

    if element.type_element == "tableau":
        requetes.extend(_requetes_tableau(element, designation))
    else:
        mots = _mots_cles(element.texte, maximum=3)
        if mots and section == titre:
            requetes.append(
                Requete(
                    f"Quelles informations le document « {titre} » donne-t-il sur "
                    f"« {' et '.join(mots[:2])} » pour {designation} ?",
                    "mots_cles",
                )
            )
    requetes.extend(_requetes_specifiques(element, designation))

    vues: set[str] = set()
    uniques: list[Requete] = []
    for requete in requetes:
        cle = normaliser(requete.question).lower()
        if cle not in vues:
            vues.add(cle)
            uniques.append(requete)
    if len(uniques) > QUESTION_MAX_PAR_ELEMENT:
        # Garde les questions specifiques en priorite, puis les gabarits de section.
        specifiques = [r for r in uniques if r.gabarit != "section_generique" and not r.gabarit.startswith("section_")]
        generiques = [r for r in uniques if r not in specifiques]
        uniques = (specifiques + generiques)[:QUESTION_MAX_PAR_ELEMENT]
    return uniques


def jaccard_mots(texte_a: str, texte_b: str) -> float:
    mots_a = {mot.lower() for mot in _MOT.findall(texte_a) if len(mot) >= 3}
    mots_b = {mot.lower() for mot in _MOT.findall(texte_b) if len(mot) >= 3}
    if not mots_a or not mots_b:
        return 0.0
    return len(mots_a & mots_b) / len(mots_a | mots_b)


def choisir_negatif(
    positif: Element,
    candidats: list[tuple[int, Element]],
    *,
    partition: dict[str, str],
    element_texte: dict[str, Element] | None = None,
) -> tuple[Element, int, float, str] | None:
    """Choisit le negatif difficile parmi des candidats classes par la recherche.

    ``candidats`` contient ``(rang, element)`` tries par rang croissant, tous
    obtenus par la vraie recherche (donc deja filtres par les droits de
    l'utilisateur). Seuls les rangs 5 a 50, du meme ensemble et d'un autre
    document sont retenus ; un quasi-doublon est ecarte.
    """
    ensemble = partition[positif.document_id]
    famille_positif = positif.famille
    equipements_positif = set(positif.equipements)
    meilleur: tuple[float, Element, int, str] | None = None
    for rang, candidat in candidats:
        if rang < 5 or rang > 50:
            continue
        if candidat.document_id == positif.document_id:
            continue
        if partition.get(candidat.document_id) != ensemble:
            continue
        similarite = jaccard_mots(positif.texte, candidat.texte)
        if similarite >= 0.75:
            continue
        meme_famille = candidat.famille == famille_positif
        equipements_candidat = set(candidat.equipements)
        autre_equipement = equipements_positif.isdisjoint(equipements_candidat)
        meme_type = candidat.type_document == positif.type_document
        score = (
            0.35 * (1.0 if meme_famille else 0.0)
            + 0.20 * (1.0 if meme_type else 0.0)
            + 0.20 * (1.0 if autre_equipement else 0.0)
            + 0.45 * similarite
            - 0.0006 * (rang - 5)
        )
        if meme_famille and autre_equipement:
            motif = "meme_famille_autre_equipement"
        elif meme_famille:
            motif = "meme_famille"
        else:
            motif = "autre_famille"
        if meilleur is None or score > meilleur[0]:
            meilleur = (score, candidat, rang, motif)
    if meilleur is None:
        return None
    return meilleur[1], meilleur[2], round(meilleur[0], 4), meilleur[3]


def ecrire_jsonl(chemin: Path, lignes: list[dict[str, Any]]) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with chemin.open("w", encoding="utf-8", newline="\n") as flux:
        for ligne in lignes:
            flux.write(json.dumps(ligne, ensure_ascii=False, sort_keys=True) + "\n")


def lire_triplets(chemin: Path) -> list[dict[str, Any]]:
    with chemin.open(encoding="utf-8") as flux:
        return [json.loads(ligne) for ligne in flux if ligne.strip()]

"""Interface de demonstration Streamlit.

L'interface ne decide de rien : elle affiche l'utilisateur choisi, envoie son
identifiant a l'API et affiche ce que l'API renvoie, y compris les refus. Un
resultat interdit ne peut donc pas apparaitre ici par oubli de filtre : il
n'est jamais envoye.
"""

from __future__ import annotations

import os

import requests
import streamlit as st

API = os.environ.get("MAINTIDOC_API_URL", "http://localhost:8000")
DELAI = 120


def _en_tete(identifiant: str) -> dict[str, str]:
    return {"X-Utilisateur": identifiant}


def _image(chemin: str, identifiant: str) -> bytes | None:
    try:
        reponse = requests.get(f"{API}{chemin}", headers=_en_tete(identifiant), timeout=DELAI)
    except requests.RequestException:
        return None
    return reponse.content if reponse.status_code == 200 else None


def main() -> None:
    st.set_page_config(page_title="MaintiDoc — recherche", page_icon="🔎", layout="wide")
    st.title("MaintiDoc — recherche documentaire")
    st.caption(
        "Livrable 2 : recherche texte, image et photo sur le corpus autorisé. "
        "La réponse rédigée par le modèle vision-langage arrive en semaine 3."
    )

    try:
        utilisateurs = requests.get(f"{API}/utilisateurs", timeout=10).json()
    except requests.RequestException:
        st.error(
            f"API injoignable sur {API}. Lancer `uvicorn maintidoc.api.app:creer_app --factory`."
        )
        return

    with st.sidebar:
        st.header("Utilisateur")
        etiquettes = {f"{u['nom']} — {u['identifiant']}": u for u in utilisateurs}
        choix = st.selectbox("Compte fictif", list(etiquettes))
        personne = etiquettes[choix]
        st.write("Groupes :", ", ".join(personne["groupes"]) or "aucun")
        st.divider()
        configuration = st.radio(
            "Configuration",
            options=("hybride", "texte"),
            format_func=lambda valeur: (
                "texte + images (hybride)" if valeur == "hybride" else "texte seul"
            ),
            help="La comparaison des deux configurations est décrite dans le rapport.",
        )
        st.caption(
            "Le filtre d'accès est appliqué dans la requête Qdrant, avant le calcul des scores."
        )

    with st.form("recherche"):
        question = st.text_area(
            "Question",
            placeholder="Ex. : quel est le seuil de déclaration du défaut 33 ?",
            height=90,
        )
        photo = st.file_uploader("Photo (facultatif)", type=("png", "jpg", "jpeg"))
        envoyer = st.form_submit_button("Rechercher", type="primary")

    if not envoyer:
        return
    if not question.strip() and photo is None:
        st.warning("Poser une question ou joindre une photo.")
        return

    donnees = {"question": question, "configuration": configuration, "limite": "5"}
    fichiers = None
    if photo is not None:
        fichiers = {"photo": (photo.name, photo.getvalue(), photo.type)}
    try:
        reponse = requests.post(
            f"{API}/search",
            headers=_en_tete(personne["identifiant"]),
            data=donnees,
            files=fichiers,
            timeout=DELAI,
        )
    except requests.RequestException as erreur:
        st.error(f"Échec de la requête : {erreur}")
        return

    if reponse.status_code == 403:
        st.error(f"Accès refusé : {reponse.json().get('detail', '')}")
        return
    if reponse.status_code != 200:
        st.error(f"Erreur {reponse.status_code} : {reponse.text}")
        return

    charge = reponse.json()
    resultats = charge["resultats"]
    st.success(
        f"{len(resultats)} résultat(s) en {charge['duree_ms']:.0f} ms — "
        f"configuration {charge['configuration']}"
    )
    if not resultats:
        st.info("Aucun élément autorisé ne correspond. C'est un résultat, pas une erreur.")
        return

    for rang, resultat in enumerate(resultats, start=1):
        st.markdown(
            f"#### {rang}. {resultat['titre']} — page {resultat['page']}"
        )
        st.caption(
            f"`{resultat['document_id']}` · {resultat['type_element']} · "
            f"{resultat['famille']} · score RRF {resultat['score']:.4f}"
        )
        if resultat["section"]:
            st.caption(resultat["section"])
        if resultat["image_url"]:
            contenu = _image(resultat["image_url"], personne["identifiant"])
            if contenu:
                st.image(contenu, width=320)
        extrait = resultat["extrait"]
        st.write(extrait[:700] + ("…" if len(extrait) > 700 else ""))
        with st.expander("Ouvrir la page d'origine"):
            page = _image(
                f"/documents/{resultat['document_id']}/page/{resultat['page']}",
                personne["identifiant"],
            )
            if page:
                st.image(page, width="stretch")
            else:
                st.warning("Page indisponible ou accès refusé.")
        st.divider()


main()

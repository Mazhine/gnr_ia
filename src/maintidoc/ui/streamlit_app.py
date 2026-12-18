"""Interface de demonstration Streamlit — assistant, recherche et tickets.

L'interface ne decide de rien : elle affiche l'utilisateur choisi, envoie son
identifiant a l'API et rend ce que l'API renvoie, y compris les refus. Le
brouillon de ticket affiche est exactement celui que le serveur a signe ; les
boutons d'approbation appellent la route dediee, jamais une creation directe.
"""

from __future__ import annotations

import os
from typing import Any

import requests
import streamlit as st

API = os.environ.get("MAINTIDOC_API_URL", "http://localhost:8000")
DELAI = 180

STATUTS = {
    "answered": ("Réponse sourcée", "#1b7f4b", "#e8f6ee"),
    "needs_clarification": ("Précision nécessaire", "#8a5a00", "#fff4dc"),
    "refused": ("Refus argumenté", "#9b1c1c", "#fdeaea"),
}


def _entetes(identifiant: str) -> dict[str, str]:
    return {"X-Utilisateur": identifiant}


def _get(chemin: str, identifiant: str) -> requests.Response | None:
    try:
        return requests.get(f"{API}{chemin}", headers=_entetes(identifiant), timeout=DELAI)
    except requests.RequestException as erreur:
        st.error(f"API injoignable : {erreur}")
        return None


def _image(chemin: str, identifiant: str) -> bytes | None:
    reponse = _get(chemin, identifiant)
    if reponse is None or reponse.status_code != 200:
        return None
    return bytes(reponse.content)


def _detail(reponse: requests.Response) -> str:
    try:
        charge = reponse.json()
    except ValueError:
        return str(reponse.text)[:400]
    if isinstance(charge, dict):
        return str(charge.get("detail") or charge.get("erreur") or charge)[:400]
    return str(charge)[:400]


def _badge_statut(statut: str) -> None:
    libelle, couleur, fond = STATUTS.get(statut, (statut, "#333", "#eee"))
    st.markdown(
        f"<span style='background:{fond};color:{couleur};padding:.25rem .65rem;"
        f"border-radius:999px;font-weight:600;font-size:.85rem'>{libelle}</span>",
        unsafe_allow_html=True,
    )


def _initialiser() -> None:
    for cle, valeur in {
        "charge": None,
        "identifiant_affiche": None,
        "approbation": None,
        "ticket": None,
        "flash": None,
    }.items():
        st.session_state.setdefault(cle, valeur)


def _afficher_sources(charge: dict[str, Any], identifiant: str) -> None:
    sources = charge.get("sources") or []
    if not sources:
        return
    with st.expander(f"Sources récupérées ({len(sources)})", expanded=False):
        for source in sources:
            with st.container(border=True):
                st.markdown(
                    f"**{source.get('titre', 'Document')}** — page {source.get('page')}"
                )
                st.caption(
                    f"`{source.get('document_id')}` · {source.get('type_element')} · "
                    f"{source.get('famille')} · score RRF {float(source.get('score', 0)):.4f}"
                )
                if source.get("section"):
                    st.caption(source["section"])
                extrait = str(source.get("extrait", ""))
                st.write(extrait[:600] + ("…" if len(extrait) > 600 else ""))
                image_url = source.get("image_url")
                if image_url:
                    contenu = _image(image_url, identifiant)
                    if contenu:
                        st.image(contenu, width=300)
                page_url = source.get("page_url")
                if page_url:
                    with st.expander("Voir la page d'origine"):
                        page = _image(page_url, identifiant)
                        if page:
                            st.image(page, width="stretch")
                        else:
                            st.warning("Page indisponible ou accès refusé.")


def _afficher_reponse(charge: dict[str, Any], identifiant: str) -> None:
    reponse = charge.get("reponse") or {}
    meta = charge.get("meta") or {}
    statut = str(reponse.get("status", "refused"))
    _badge_statut(statut)
    st.markdown(f"### {reponse.get('answer', '')}")

    if reponse.get("clarification_question"):
        st.info(f"**Question de clarification :** {reponse['clarification_question']}")

    incertitudes = reponse.get("uncertainties") or []
    if incertitudes:
        with st.container(border=True):
            st.markdown("**Ce qui reste incertain**")
            for incertitude in incertitudes:
                st.markdown(f"- {incertitude}")

    citations = reponse.get("citations") or []
    if citations:
        st.markdown(f"**Citations vérifiées ({len(citations)})**")
        par_element = {
            source.get("element_id"): source for source in charge.get("sources") or []
        }
        for citation in citations:
            source = par_element.get(citation.get("element_id")) or {}
            with st.container(border=True):
                st.markdown(
                    f"**{source.get('titre', citation.get('document_id'))}** — "
                    f"page {citation.get('page')}"
                )
                st.caption(
                    f"`{citation.get('document_id')}` · `{citation.get('element_id')}`"
                )
                if source.get("extrait"):
                    st.caption(str(source["extrait"])[:350])
                if source.get("page_url"):
                    with st.expander("Ouvrir la page citée"):
                        page = _image(source["page_url"], identifiant)
                        if page:
                            st.image(page, width="stretch")

    ticket = charge.get("ticket")
    if ticket:
        with st.container(border=True):
            st.success(
                f"Ticket #{ticket.get('id')} — statut {ticket.get('statut')}"
                + (" (déjà créé : aucun doublon)" if ticket.get("deja_cree") else "")
            )
            st.markdown(f"**{ticket.get('titre')}**")
            st.write(ticket.get("description"))
            st.caption(
                f"Équipement {ticket.get('equipement_id')} · créé par {ticket.get('cree_par')} "
                f"· {ticket.get('cree_le')}"
            )

    verifications = meta.get("verifications") or []
    if verifications:
        with st.expander(f"Contrôle des citations ({len(verifications)})"):
            for verification in verifications:
                verdict = verification.get("verdict", "?")
                st.markdown(
                    f"- **{verdict}** — `{verification.get('citation', {}).get('element_id', '')}` : "
                    f"{verification.get('justification', '')}"
                )

    st.caption(
        f"Modèle : `{meta.get('modele', '?')}` · prompt `{meta.get('version_prompt', '?')}` · "
        f"index `{meta.get('version_index', '?')}` · "
        f"{meta.get('duree_ms', 0):.0f} ms · "
        f"{meta.get('appels_modele', 0)} appel(s) modèle · "
        f"{meta.get('appels_mcp', 0)} appel(s) MCP"
    )

    etapes = meta.get("etapes") or []
    if etapes:
        with st.expander("Déroulé du graphe"):
            for etape in etapes:
                st.markdown(
                    f"- `{etape.get('nom', '?')}` → {etape.get('etat', '?')}"
                    + (
                        f" — {', '.join(f'{cle}={valeur}' for cle, valeur in etape.items() if cle not in ('nom', 'etat'))}"
                        if len(etape) > 2
                        else ""
                    )
                )

    _afficher_sources(charge, identifiant)


def _afficher_approbation(charge: dict[str, Any], identifiant: str) -> None:
    approbation = charge.get("approbation") or {}
    brouillon = approbation.get("brouillon") or {}
    if not approbation.get("requise") or not brouillon:
        return
    st.warning(
        "La création du ticket attend une approbation humaine explicite. "
        "Le contenu ci-dessous est celui qui sera signé puis transmis au serveur MCP."
    )
    with st.container(border=True):
        st.markdown("**Brouillon de ticket à approuver**")
        st.text_input("Équipement", value=str(brouillon.get("equipement_id", "")), disabled=True)
        st.text_input("Titre", value=str(brouillon.get("titre", "")), disabled=True)
        st.text_area(
            "Description",
            value=str(brouillon.get("description", "")),
            height=140,
            disabled=True,
        )
        st.caption(f"Empreinte d'idempotence : `{brouillon.get('cle_idempotence', '?')}`")
        commentaire = st.text_input("Commentaire d'approbation (facultatif)", key="commentaire")
        col_approuver, col_refuser = st.columns(2)
        with col_approuver:
            if st.button("Approuver et créer le ticket", type="primary", key="approuver"):
                _envoyer_decision(
                    str(charge.get("thread_id")), identifiant, True, commentaire
                )
        with col_refuser:
            if st.button("Refuser", key="refuser"):
                _envoyer_decision(
                    str(charge.get("thread_id")), identifiant, False, commentaire
                )


def _envoyer_decision(
    thread_id: str, identifiant: str, approuve: bool, commentaire: str
) -> None:
    try:
        reponse = requests.post(
            f"{API}/approbations/{thread_id}",
            headers=_entetes(identifiant),
            json={"approuve": approuve, "commentaire": commentaire or None},
            timeout=DELAI,
        )
    except requests.RequestException as erreur:
        st.error(f"Échec de l'approbation : {erreur}")
        return
    if reponse.status_code != 200:
        st.error(f"Erreur {reponse.status_code} : {_detail(reponse)}")
        return
    charge = reponse.json()
    st.session_state["charge"] = charge
    st.session_state["approbation"] = None
    st.session_state["flash"] = (
        "Ticket créé et tracé." if approuve else "Brouillon refusé : aucun ticket créé."
    )
    st.rerun()


def onglet_assistant(identifiant: str) -> None:
    st.subheader("Poser une question au corpus")
    st.caption(
        "La réponse est construite à partir des passages autorisés, puis chaque "
        "citation est confrontée à sa source avant affichage. Un ticket n'est "
        "jamais créé sans votre accord."
    )
    with st.form("question"):
        question = st.text_area(
            "Question",
            placeholder=(
                "Ex. : que signifie le défaut 51 sur ASC-A-01 ? "
                "Prépare un ticket si le voyant reste allumé."
            ),
            height=100,
        )
        photo = st.file_uploader("Photo (facultatif)", type=("png", "jpg", "jpeg"))
        envoyer = st.form_submit_button("Demander", type="primary")

    if envoyer:
        if not question.strip() and photo is None:
            st.warning("Poser une question ou joindre une photo.")
        else:
            fichiers = (
                {"photo": (photo.name, photo.getvalue(), photo.type)}
                if photo is not None
                else None
            )
            with st.spinner("Recherche, rédaction et vérification des citations…"):
                try:
                    reponse = requests.post(
                        f"{API}/ask",
                        headers=_entetes(identifiant),
                        data={"question": question},
                        files=fichiers,
                        timeout=DELAI,
                    )
                except requests.RequestException as erreur:
                    st.error(f"Échec de la requête : {erreur}")
                    return
            if reponse.status_code != 200:
                st.error(f"Erreur {reponse.status_code} : {_detail(reponse)}")
                return
            st.session_state["charge"] = reponse.json()
            st.session_state["ticket"] = None
            st.session_state["flash"] = None

    if st.session_state.get("flash"):
        st.success(st.session_state["flash"])
        st.session_state["flash"] = None

    charge = st.session_state.get("charge")
    if not charge:
        st.info(
            "Posez une question. Les refus, les demandes de précision et les "
            "incertitudes sont affichés comme des réponses, pas masqués."
        )
        return

    if charge.get("utilisateur") != identifiant:
        st.session_state["charge"] = None
        st.info("Le compte a changé : la réponse précédente n'est plus affichée.")
        return

    _afficher_reponse(charge, identifiant)
    _afficher_approbation(charge, identifiant)


def onglet_recherche(identifiant: str) -> None:
    st.subheader("Explorer les passages récupérés")
    st.caption(
        "Vue sans rédaction : uniquement ce que la recherche renvoie dans le "
        "périmètre du compte. Utile pour vérifier une réponse ou préparer une question."
    )
    configuration = st.radio(
        "Configuration",
        options=("hybride", "texte"),
        horizontal=True,
        format_func=lambda valeur: (
            "texte + images (hybride)" if valeur == "hybride" else "texte seul"
        ),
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
    fichiers = (
        {"photo": (photo.name, photo.getvalue(), photo.type)}
        if photo is not None
        else None
    )
    with st.spinner("Recherche dans le périmètre autorisé…"):
        try:
            reponse = requests.post(
                f"{API}/search",
                headers=_entetes(identifiant),
                data={"question": question, "configuration": configuration, "limite": "8"},
                files=fichiers,
                timeout=DELAI,
            )
        except requests.RequestException as erreur:
            st.error(f"Échec de la requête : {erreur}")
            return
    if reponse.status_code != 200:
        st.error(f"Erreur {reponse.status_code} : {_detail(reponse)}")
        return
    charge = reponse.json()
    resultats = charge.get("resultats") or []
    st.success(
        f"{len(resultats)} résultat(s) en {charge.get('duree_ms', 0):.0f} ms — "
        f"configuration {charge.get('configuration')}"
    )
    if not resultats:
        st.info("Aucun élément autorisé ne correspond. C'est un résultat, pas une erreur.")
        return
    for rang, resultat in enumerate(resultats, start=1):
        with st.container(border=True):
            st.markdown(f"**{rang}. {resultat.get('titre')} — page {resultat.get('page')}**")
            st.caption(
                f"`{resultat.get('document_id')}` · {resultat.get('type_element')} · "
                f"{resultat.get('famille')} · score RRF {float(resultat.get('score', 0)):.4f}"
            )
            if resultat.get("section"):
                st.caption(resultat["section"])
            if resultat.get("image_url"):
                contenu = _image(resultat["image_url"], identifiant)
                if contenu:
                    st.image(contenu, width=320)
            extrait = str(resultat.get("extrait", ""))
            st.write(extrait[:700] + ("…" if len(extrait) > 700 else ""))
            with st.expander("Ouvrir la page d'origine"):
                page = _image(
                    f"/documents/{resultat.get('document_id')}/page/{resultat.get('page')}",
                    identifiant,
                )
                if page:
                    st.image(page, width="stretch")
                else:
                    st.warning("Page indisponible ou accès refusé.")


def onglet_tickets(identifiant: str) -> None:
    st.subheader("Tickets ouverts dans le service de maintenance")
    st.caption(
        "Ces données viennent du serveur MCP de démonstration, pas du corpus "
        "documentaire. Les droits sont vérifiés côté serveur à chaque appel."
    )
    reponse = _get("/equipements", identifiant)
    if reponse is None:
        return
    if reponse.status_code != 200:
        st.error(f"Erreur {reponse.status_code} : {_detail(reponse)}")
        return
    equipements = reponse.json()
    if not equipements:
        st.warning("Ce compte n'a accès à aucun équipement.")
        return
    etiquettes = {
        f"{equipement['identifiant']} — {equipement['libelle']}": equipement["identifiant"]
        for equipement in equipements
    }
    choix = st.selectbox("Équipement", list(etiquettes))
    identifiant_equipement = etiquettes[choix]
    if st.button("Actualiser", key="actualiser_tickets"):
        st.rerun()
    reponse_tickets = _get(f"/tickets/{identifiant_equipement}", identifiant)
    if reponse_tickets is None:
        return
    if reponse_tickets.status_code != 200:
        st.error(f"Erreur {reponse_tickets.status_code} : {_detail(reponse_tickets)}")
        return
    charge = reponse_tickets.json()
    tickets = charge.get("tickets") or []
    if not tickets:
        st.info("Aucun ticket ouvert sur cet équipement.")
        return
    st.markdown(f"**{len(tickets)} ticket(s) ouvert(s)**")
    for ticket in tickets:
        with st.container(border=True):
            st.markdown(f"**#{ticket.get('id')} — {ticket.get('titre')}**")
            st.caption(
                f"Statut {ticket.get('statut')} · créé le {ticket.get('cree_le')}"
            )
            st.write(ticket.get("description") or "")


def main() -> None:
    st.set_page_config(
        page_title="MaintiDoc — assistant de maintenance",
        page_icon="🛠️",
        layout="wide",
    )
    st.title("MaintiDoc — assistant documentaire de maintenance")
    st.caption(
        "Réponses sourcées et vérifiées, historique MCP, ticket soumis à "
        "approbation humaine. Aucun diagnostic garanti, aucun pilotage d'équipement."
    )
    _initialiser()

    try:
        utilisateurs = requests.get(f"{API}/utilisateurs", timeout=10).json()
    except requests.RequestException:
        st.error(
            f"API injoignable sur {API}. Lancer "
            "`uvicorn maintidoc.api.app:creer_app --factory --port 8000`."
        )
        st.stop()
        return

    with st.sidebar:
        st.header("Compte fictif")
        etiquettes = {f"{u['nom']} — {u['identifiant']}": u for u in utilisateurs}
        choix = st.selectbox("Utilisateur", list(etiquettes))
        personne = etiquettes[choix]
        identifiant = str(personne["identifiant"])
        st.write("Groupes :", ", ".join(personne.get("groupes") or []) or "aucun")
        if st.session_state.get("identifiant_affiche") not in (None, identifiant):
            st.session_state["charge"] = None
        st.session_state["identifiant_affiche"] = identifiant
        st.divider()
        sante = _get("/sante", identifiant)
        if sante is not None and sante.status_code == 200:
            charge_sante = sante.json()
            if charge_sante.get("etat") == "ok":
                st.success("Index et API disponibles")
            else:
                st.warning("API dégradée : index indisponible")
            st.caption(f"Index : `{charge_sante.get('version_index', '?')}`")
        st.divider()
        st.markdown(
            "**Garde-fous**\n\n"
            "- les citations sont limitées aux sources récupérées ;\n"
            "- un ticket exige une approbation explicite et signée ;\n"
            "- les refus et incertitudes sont affichés, pas cachés."
        )

    onglet_assistant_tab, onglet_recherche_tab, onglet_tickets_tab = st.tabs(
        ("Assistant", "Recherche", "Tickets ouverts")
    )
    with onglet_assistant_tab:
        onglet_assistant(identifiant)
    with onglet_recherche_tab:
        onglet_recherche(identifiant)
    with onglet_tickets_tab:
        onglet_tickets(identifiant)


main()

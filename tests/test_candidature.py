"""Tests de candidature.py : base temporaire, faux modèles, vrais PDF.

Lancer : uv run --with pytest python -m pytest tests/
"""

import json
from datetime import date

import pytest

import candidature
import collecte
import cv
import lettre
import offres
import profil

J = date(2026, 12, 26)


@pytest.fixture(scope="module")
def p():
    return profil.charger(profil.EXEMPLE)


class FauxModele:
    def __init__(self, reponse):
        self.reponse, self.prompts = reponse, []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.reponse


@pytest.fixture
def faux(p):
    projet, experience = p["projets"][0], p["experiences"][0]
    selection = cv.Selection(titre="Alternant SOC, en reconversion", accroche="Cherche une alternance.",
                             projets=[cv.Bloc(id=projet["id"], faits=[projet["faits"][0]["id"]])],
                             experiences=[cv.Bloc(id=experience["id"], faits=[experience["faits"][0]["id"]])],
                             competences=[p["competences"][0]["nom"]])
    la_lettre = lettre.Lettre(objet="Candidature Alternant SOC", mail="Bonjour, voici ma candidature.",
                              paragraphes=[lettre.Paragraphe(texte="Je cherche une alternance. " + "mot " * 300, preuves=[])])
    return FauxModele(selection), FauxModele(la_lettre)


@pytest.fixture
def c(tmp_path):
    c = candidature.db(collecte.db(tmp_path / "test.db"))
    vide = {champ: None for champ in offres.Fiche.model_fields}
    fiche = {**vide, "entreprise": "Acme", "intitule": "Alternant SOC", "lieu": "Nice", "pays": "France",
             "contrat": "alternance", "domaine": "cybersécurité", "missions": [], "mots_cles": [], "signaux": [],
             "teletravail_complet": False, "apprentissage_seulement": False, "exigences": [{"texte": "Linux", "type": "technique", "obligatoire": True}]}
    c.execute("INSERT INTO offres (url, source, entreprise, intitule, texte, vue_le, resultat) VALUES (?, 's', 'Acme', 'Alternant SOC', 't', ?, ?)",
              ("https://exemple.fr/1", J.isoformat(), json.dumps({"fiche": fiche, "trous": ["Allemand"], "rapprochement": {"lignes": []}})))
    return c


def test_preparer_ecrit_deux_pdf_et_enregistre_la_candidature(c, p, faux, tmp_path):
    dossier = candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    assert [f.name for f in dossier["fichiers"]] == ["1-CV_Camille_Exemple.pdf", "1-Lettre_Camille_Exemple.pdf"]
    assert all(f.read_bytes().startswith(b"%PDF") for f in dossier["fichiers"]) and dossier["alertes"] == []
    assert c.execute("SELECT etat, creee_le FROM candidatures WHERE offre = 1").fetchone() == ("prête", "2026-12-26")


def test_une_offre_inconnue_est_refusee(c, p, faux):
    with pytest.raises(candidature.CandidatureRefusee):
        candidature.preparer(c, 99, p, *faux, J)


def test_les_demandes_de_retouche_s_accumulent_et_vont_aux_deux_modeles(c, p, faux, tmp_path):
    candidature.preparer(c, 1, p, *faux, J, "Mets Marie en premier", dossier=tmp_path / "cv")
    dossier = candidature.preparer(c, 1, p, *faux, J, "Enlève la ligne sur la flotte", dossier=tmp_path / "cv")

    assert dossier["demandes"] == ["Mets Marie en premier", "Enlève la ligne sur la flotte"]
    assert all("Mets Marie en premier" in m.prompts[-1] and "Enlève la ligne sur la flotte" in m.prompts[-1] for m in faux)
    assert c.execute("SELECT count(*) FROM candidatures").fetchone()[0] == 1


def test_sans_demande_les_modeles_ne_recoivent_pas_de_rubrique_de_demandes(c, p, faux, tmp_path):
    candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    assert all("Ses demandes pour cette candidature" not in m.prompts[0] for m in faux)


def test_marquer_change_l_etat_et_refuse_l_inconnu(c, p, faux, tmp_path):
    candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    candidature.marquer(c, 1, "envoyée", J)

    assert c.execute("SELECT etat FROM candidatures").fetchone()[0] == "envoyée"
    with pytest.raises(candidature.CandidatureRefusee):
        candidature.marquer(c, 1, "perdue", J)
    with pytest.raises(candidature.CandidatureRefusee):
        candidature.marquer(c, 42, "envoyée", J)


def test_le_message_donne_le_lien_le_mail_et_les_alertes(c, p, faux, tmp_path):
    dossier = {**candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv"), "alertes": ["2 pages au lieu de 1"]}

    texte = candidature.message(dossier)

    assert "Candidature prête : Acme" in texte and "Postuler : https://exemple.fr/1" in texte
    assert "⚠️ À relire : 2 pages au lieu de 1" in texte and "Objet : Candidature Alternant SOC" in texte
    assert [b["callback_data"] for b in candidature.boutons(1)[0]] == ["ca+:1", "cam:1", "ca-:1"]


def test_l_etat_liste_les_candidatures(c, p, faux, tmp_path):
    assert candidature.texte_etat(c) == "Aucune candidature préparée."

    candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    assert candidature.texte_etat(c) == "Candidatures :\n  [1] prête le 2026-12-26 · Acme · Alternant SOC"


def test_une_offre_gardee_sans_dossier_est_proposee_puis_ne_l_est_plus(c, p, faux, tmp_path):
    c.execute("UPDATE offres SET avis = 1, note = 80")

    assert collecte.gardees_sans_dossier(c) == [(1, 80, "Acme", "Alternant SOC")]

    candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    assert collecte.gardees_sans_dossier(c) == []


def test_le_message_montre_le_titre_l_accroche_et_chaque_retouche_avant_apres(c, p, faux, tmp_path):
    dossier = candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")
    assert "Aucune ligne du CV redite" in candidature.message(dossier)

    texte = candidature.message({**dossier, "retouches": [("Ligne du profil", "Ligne redite")]})

    assert "🪪 Titre du CV : Alternant SOC, en reconversion" in texte and "Accroche : Cherche une alternance." in texte
    assert "• avant : Ligne du profil\n  après : Ligne redite" in texte


def test_un_defaut_du_titre_remonte_dans_les_alertes_de_la_candidature(c, p, faux, tmp_path):
    faux[0].reponse = faux[0].reponse.model_copy(update={"titre": "Alternant SOC, expert Splunk"})

    dossier = candidature.preparer(c, 1, p, *faux, J, dossier=tmp_path / "cv")

    assert any("Splunk" in a for a in dossier["alertes"]) and "⚠️ À relire : titre ou accroche" in candidature.message(dossier)

"""Tests de suivi.py : base temporaire, fausse boîte mail.

Lancer : uv run --with pytest python -m pytest tests/
"""

from datetime import date

import pytest

import candidature
import collecte
import suivi

J = date(2026, 12, 28)


@pytest.fixture
def c(tmp_path):
    c = suivi.db(candidature.db(collecte.db(tmp_path / "test.db")))
    for url, entreprise, intitule in (("https://jobs.smartrecruiters.com/Meritis/7440-dev", "Meritis", "Développeur C++ (H/F)"),
                                      ("https://monservicepublic.gouv.mc/consulter-les-offres-d-emploi/1764841-tech", "Monaco", "TECHNICIEN SUPPORT"),
                                      ("https://exemple.fr/3", "Exemple", "Pas encore envoyée")):
        c.execute("INSERT INTO offres (url, source, entreprise, intitule, texte, vue_le) VALUES (?, 's', ?, ?, 't', '2026-12-20')", (url, entreprise, intitule))
    for offre, etat in ((1, "envoyée"), (2, "envoyée"), (3, "prête")):
        c.execute("INSERT INTO candidatures (offre, etat, selection, lettre, alertes, creee_le, modifiee_le) VALUES (?, ?, '{}', '{}', '[]', ?, ?)",
                  (offre, etat, J.isoformat(), J.isoformat()))
    return c


def mail(numero, objet, apercu="", recu="2026-12-30T09:00:00Z", nom="Recrutement Meritis", adresse="jobs@meritis.fr"):
    return {"id": f"m{numero}", "receivedDateTime": recu, "subject": objet, "bodyPreview": apercu,
            "from": {"emailAddress": {"name": nom, "address": adresse}}}


def boite(**par_recherche):
    """Une boîte mail de théâtre : ce que rend la recherche de chaque mot ; garde les mots cherchés."""
    cherches = []

    def chercher(texte, nombre=10):
        cherches.append(texte)
        return par_recherche.get(texte, [])
    return chercher, cherches


def envois():
    recus = []
    return recus, lambda texte, boutons=None: recus.append((texte, boutons))


# --- quelles candidatures sont suivies ---------------------------------------------

def test_seules_les_candidatures_envoyees_entrent_dans_le_suivi_avec_leur_date_d_envoi(c):
    suivi.synchroniser(c)
    suivi.synchroniser(c)                    # deux fois : rien n'est doublé

    assert [(s["offre"], s["envoyee_le"], s["etat"]) for s in suivi.ouvertes(c)] == [(1, "2026-12-28", "en attente"), (2, "2026-12-28", "en attente")]


def test_les_mots_cherches_dans_la_boite_evitent_un_nom_d_entreprise_trop_vague(c):
    suivi.synchroniser(c)
    meritis, monaco = suivi.ouvertes(c)

    assert suivi.mots_cherches(meritis) == ["Meritis"]
    assert suivi.mots_cherches(monaco) == ["1764841", "TECHNICIEN SUPPORT"]      # « Monaco » seul ramènerait toute la boîte


# --- lire une réponse -----------------------------------------------------------------

@pytest.mark.parametrize("objet, apercu, attendu", [
    ("Votre candidature", "Nous avons bien reçu votre candidature et l'étudions.", "accusé"),
    ("Suite à votre candidature", "Malheureusement, nous ne donnerons pas suite à votre dossier.", "refus"),
    ("Votre candidature", "Nous avons bien reçu votre dossier mais ne pouvons pas y donner une suite favorable.", "refus"),
    ("Proposition d'entretien", "Quelles sont vos disponibilités pour échanger cette semaine ?", "entretien"),
    ("Thank you for applying", "We received your application.", "accusé"),
    ("Nos actualités de décembre", "Découvrez nos nouveaux bureaux.", "autre")])
def test_une_reponse_se_classe_d_apres_ses_mots(objet, apercu, attendu):
    assert suivi.classer(objet, apercu) == attendu


def test_une_reponse_recue_apres_l_envoi_est_classee_signalee_une_seule_fois_et_corrigeable(c):
    chercher, _ = boite(Meritis=[mail(1, "Proposition d'entretien", "Vos disponibilités ?"),
                                 mail(2, "Bienvenue", "Votre compte est créé", recu="2026-12-01T09:00:00Z")])
    recus, sortie = envois()

    assert suivi.passage(c, date(2026, 12, 30), chercher, sortie) == 1
    assert suivi.passage(c, date(2026, 12, 31), chercher, sortie) == 0           # déjà dite : pas de rappel
    texte, boutons = recus[0]
    assert "Meritis" in texte and "entretien" in texte and "Proposition d'entretien" in texte and "Vos disponibilités ?" in texte
    assert [b["callback_data"] for b in boutons[0]] == ["su:1:entretien", "su:1:refus", "su:1:accusé", "su:1:rien"]
    assert [s["etat"] for s in suivi.ouvertes(c)] == ["en attente"]              # l'entretien sort des candidatures à relancer
    assert suivi.corriger(c, 1, "rien") == "en attente" and len(suivi.ouvertes(c)) == 2


def test_un_mail_sans_rapport_qui_cite_l_entreprise_ne_derange_pas_et_le_sien_non_plus(c):
    chercher, _ = boite(Meritis=[mail(3, "Alerte emploi", "Meritis recrute", nom="LinkedIn", adresse="jobs@linkedin.com"),
                                 mail(4, "Ma candidature", "Bien reçu ?", nom="Moi", adresse="moi@exemple.fr")])
    recus, sortie = envois()

    assert suivi.passage(c, date(2026, 12, 30), chercher, sortie, moi="moi@exemple.fr") == 0 and recus == []


def test_une_boite_mail_illisible_est_dite_et_n_empeche_pas_les_rappels(c):
    def en_panne(texte, nombre=10):
        raise RuntimeError("badge expiré")
    recus, sortie = envois()

    assert suivi.passage(c, date(2027, 1, 4), en_panne, sortie) == 3
    assert "boîte mail" in recus[0][0] and "7 jours" in recus[1][0]


# --- relancer ---------------------------------------------------------------------------

def test_un_rappel_de_relance_a_sept_jours_puis_a_quatorze_puis_plus_rien(c):
    chercher, _ = boite()
    recus, sortie = envois()

    assert suivi.passage(c, date(2027, 1, 3), chercher, sortie) == 0             # J+6 : trop tôt
    assert suivi.passage(c, date(2027, 1, 4), chercher, sortie) == 2             # J+7 : les deux candidatures
    assert suivi.passage(c, date(2027, 1, 5), chercher, sortie) == 0             # pas deux fois le même rappel
    assert suivi.passage(c, date(2027, 1, 11), chercher, sortie) == 2            # J+14 : second et dernier rappel
    assert suivi.passage(c, date(2027, 1, 25), chercher, sortie) == 0
    texte, boutons = recus[0]
    assert "7 jours sans réponse" in texte and "Meritis" in texte and "Développeur C++" in texte and "28/12/2026" in texte
    assert [b["callback_data"] for b in boutons[0]] == ["su:1:relancée", "su:1:classée"]
    assert "14 jours" in recus[2][0]


def test_le_texte_de_relance_cite_le_poste_et_la_date_sans_tournure_en_y(c):
    suivi.synchroniser(c)
    texte = suivi.relance(suivi.ouvertes(c)[0], "Camille Exemple")

    assert "Développeur C++ (H/F)" in texte and "28/12/2026" in texte and texte.rstrip().endswith("Camille Exemple")
    assert " y " not in texte and "j'y" not in texte.lower()


def test_une_candidature_qui_a_recu_un_refus_ou_que_tu_classes_n_est_plus_relancee(c):
    suivi.synchroniser(c)
    assert suivi.corriger(c, 1, "refus") == "refus" and suivi.corriger(c, 2, "classée") == "classée"
    recus, sortie = envois()

    assert suivi.passage(c, date(2027, 1, 11), boite()[0], sortie) == 0


def test_relance_faite_se_note_et_un_choix_inconnu_est_refuse(c):
    suivi.synchroniser(c)

    assert suivi.corriger(c, 1, "relancée", date(2027, 1, 4)) == "en attente"
    assert c.execute("SELECT relancee_le FROM suivi WHERE offre = 1").fetchone()[0] == "2027-01-04"
    with pytest.raises(suivi.SuiviRefuse):
        suivi.corriger(c, 1, "embauché d'office")
    with pytest.raises(suivi.SuiviRefuse):
        suivi.corriger(c, 99, "refus")


# --- le tableau ---------------------------------------------------------------------------

def test_le_tableau_dit_ou_en_est_chaque_candidature_envoyee(c):
    suivi.synchroniser(c)
    suivi.corriger(c, 2, "entretien")

    lignes = suivi.tableau(c, date(2027, 1, 1)).splitlines()

    assert lignes[0] == "📮 2 candidatures envoyées : 1 en attente, 1 entretien."
    assert any("[1]" in l and "Meritis" in l and "J+4" in l and "en attente" in l for l in lignes)
    assert any("[2]" in l and "entretien" in l for l in lignes) and suivi.tableau(suivi.db(candidature.db(collecte.db(":memory:"))), J).startswith("Aucune")


def test_deux_offres_de_la_meme_entreprise_ne_se_volent_pas_leurs_reponses(c):
    c.execute("INSERT INTO offres (url, source, entreprise, intitule, texte, vue_le) VALUES ('https://x/4', 's', 'Meritis', 'Ingénieur IA Générative', 't', '2026-12-20')")
    c.execute("INSERT INTO candidatures (offre, etat, selection, lettre, alertes, creee_le, modifiee_le) VALUES (4, 'envoyée', '{}', '{}', '[]', ?, ?)", (J.isoformat(), J.isoformat()))
    chercher, _ = boite(Meritis=[mail(1, "Votre candidature au poste Ingénieur IA Générative", "Malheureusement, nous ne donnerons pas suite."),
                                 mail(2, "Votre candidature : Développeur C++ (H/F)", "Quelles sont vos disponibilités pour un entretien ?")])
    recus, sortie = envois()

    suivi.passage(c, date(2026, 12, 30), chercher, sortie)

    assert {s["offre"]: s["etat"] for s in suivi._lignes(c)} == {1: "entretien", 2: "en attente", 4: "refus"}


def test_les_accuses_de_reception_tiennent_en_un_seul_message_sans_bouton(c):
    chercher, _ = boite(**{"Meritis": [mail(1, "Candidature reçue", "Nous avons bien reçu votre candidature.")],
                           "1764841": [mail(2, "Offre 1764841", "Votre candidature a bien été enregistrée.", nom="Service de l'Emploi", adresse="emploi@gouv.mc")]})
    recus, sortie = envois()

    assert suivi.passage(c, date(2026, 12, 30), chercher, sortie) == 1
    texte, boutons = recus[0]
    assert texte.startswith("📥 Accusés de réception") and "Meritis" in texte and "TECHNICIEN SUPPORT" in texte and boutons is None
    assert [s["etat"] for s in suivi.ouvertes(c)] == ["accusé", "accusé"]          # toujours à relancer faute de vraie réponse

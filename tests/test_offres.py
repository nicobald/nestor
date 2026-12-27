"""Tests de offres.py, sans appel au modèle (remplacé par un faux).

Lancer : uv run --with pytest python -m pytest tests/
"""

import pytest

import offres
from offres import Exigence, Fiche, Ligne, Rapprochement

PROFIL = {
    "formations": [{"id": "f-42", "titre": "Cursus 42", "etablissement": "42 Nice", "fin": "en cours"}],
    "projets": [{"id": "p-robot", "nom": "Robot", "periode": "2026", "technos": ["Python"],
                 "faits": [{"id": "robot-docker", "texte": "A déployé avec Docker", "source": "depot"}]}],
    "langues": [{"id": "l-anglais", "langue": "Anglais", "niveau": "C1"}],
    "recherche": {"contrats": ["alternance", "CDI"], "zone": "campus 42", "debut": "dès que possible", "rythmes_42": ["3 jours / 2 jours"]},
    "angles": [{"id": "a-tech", "titre": "Technique", "preuves": ["robot-docker"]}],
}
IDS = {"f-42", "p-robot", "robot-docker"}


def fiche(*exigences: Exigence) -> Fiche:
    return Fiche(entreprise="Acme", intitule="Alternant", lieu="Nice", pays="France", teletravail=None,
                 contrat="alternance", debut=None, duree=None, rythme=None, diplome=None, experience=None,
                 domaine="IA", missions=[], exigences=list(exigences), mots_cles=[], entreprise_infos=None,
                 candidature=None, signaux=[])


def exigence(texte="Docker", obligatoire=True, type="technique") -> Exigence:
    return Exigence(texte=texte, obligatoire=obligatoire, type=type)


def ligne(numero, couverture, preuves=("robot-docker",)) -> Ligne:
    return Ligne(exigence=numero, couverture=couverture, preuves=list(preuves), commentaire="")


def rapprochement(*lignes: Ligne, angle="a-tech") -> Rapprochement:
    return Rapprochement(lignes=list(lignes), angle=angle, raison_angle="", ecarts=[])


class FauxModele:
    """Rend `reponse` à chaque appel ; si c'est une liste, une réponse par appel, dans l'ordre."""

    def __init__(self, reponse):
        self.reponse, self.prompts = reponse, []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.reponse, list):
            return self.reponse[len(self.prompts) - 1]
        return self.reponse


def test_lire_offre_separe_l_entete_du_texte(tmp_path):
    f = tmp_path / "01.md"
    f.write_text("url: https://exemple.fr/a?b=1\nentreprise: Acme\n---\nLe texte.\n--- suite", encoding="utf-8")

    entete, texte = offres.lire_offre(f)

    assert entete == {"url": "https://exemple.fr/a?b=1", "entreprise": "Acme"}
    assert texte == "Le texte.\n--- suite"


def test_lire_offre_refuse_un_fichier_sans_separateur(tmp_path):
    f = tmp_path / "01.md"
    f.write_text("url: x\nLe texte.", encoding="utf-8")

    with pytest.raises(ValueError, match="---"):
        offres.lire_offre(f)


def test_lire_offre_refuse_un_texte_vide(tmp_path):
    f = tmp_path / "01.md"
    f.write_text("url: x\n---\n  \n", encoding="utf-8")

    with pytest.raises(ValueError, match="vide"):
        offres.lire_offre(f)


def test_une_exigence_obligatoire_pese_double_dans_la_note():
    f = fiche(exigence(obligatoire=True), exigence("Kubernetes", obligatoire=False))
    r = rapprochement(ligne(0, "prouvée"), ligne(1, "absente", ()))

    assert offres.note(f, r) == 67


def test_une_couverture_partielle_vaut_la_moitie():
    assert offres.note(fiche(exigence()), rapprochement(ligne(0, "partielle"))) == 50


def test_une_exigence_oubliee_par_le_modele_compte_zero():
    f = fiche(exigence(), exigence("Kubernetes"))

    assert offres.note(f, rapprochement(ligne(0, "prouvée"))) == 50


def test_le_diplome_exige_ne_baisse_pas_la_note():
    f = fiche(exigence(), exigence("Bac+5", type="diplôme"))

    assert offres.note(f, rapprochement(ligne(0, "prouvée"), ligne(1, "absente", ()))) == 100


def test_les_annees_d_experience_et_les_qualites_humaines_ne_comptent_pas_dans_la_note():
    f = fiche(exigence(), exigence("2 ans", type="expérience"), exigence("Curieux", type="savoir-être"))

    assert offres.note(f, rapprochement(ligne(0, "prouvée"))) == 100


def test_une_offre_sans_exigence_notable_n_a_pas_de_note():
    assert offres.note(fiche(exigence("Bac+5", type="diplôme")), rapprochement()) is None


def test_une_preuve_inventee_est_retiree_et_la_ligne_devient_absente():
    r = offres.controler(rapprochement(ligne(0, "prouvée", ("inventee",))), fiche(exigence()), IDS, {"a-tech"})

    assert r.lignes[0].preuves == [] and r.lignes[0].couverture == "absente"


def test_une_preuve_reelle_est_gardee_a_cote_d_une_inventee():
    r = offres.controler(rapprochement(ligne(0, "prouvée", ("robot-docker", "inventee"))), fiche(exigence()), IDS, {"a-tech"})

    assert r.lignes[0].preuves == ["robot-docker"] and r.lignes[0].couverture == "prouvée"


def test_une_ligne_sur_une_exigence_inexistante_est_ignoree():
    r = offres.controler(rapprochement(ligne(0, "prouvée"), ligne(7, "prouvée")), fiche(exigence()), IDS, {"a-tech"})

    assert [l.exigence for l in r.lignes] == [0]


def test_un_angle_inconnu_est_vide():
    r = offres.controler(rapprochement(angle="a-inconnu"), fiche(exigence()), IDS, {"a-tech"})

    assert r.angle == ""


def test_les_trous_sont_les_obligatoires_absentes_hors_diplome():
    f = fiche(exigence("Docker"), exigence("SIEM"), exigence("Go", obligatoire=False), exigence("Bac+5", type="diplôme"))
    r = rapprochement(ligne(0, "prouvée"), ligne(1, "absente", ()), ligne(2, "absente", ()), ligne(3, "absente", ()))

    assert offres.trous(f, r) == ["SIEM"]


def test_le_profil_en_texte_donne_chaque_fait_avec_son_identifiant():
    texte = offres.profil_en_texte(PROFIL)

    assert "[robot-docker] A déployé avec Docker" in texte
    assert "[p-robot] Robot (2026) · technos : Python" in texte
    assert "[l-anglais] Langue : Anglais (C1)" in texte


def test_rapprocher_montre_au_modele_le_profil_et_les_exigences_puis_controle_sa_reponse():
    modele = FauxModele(rapprochement(ligne(0, "prouvée", ("robot-docker", "inventee"))))

    r = offres.rapprocher(fiche(exigence("Docker")), PROFIL, modele)

    assert "[robot-docker]" in modele.prompts[0] and "0. [obligatoire, technique] Docker" in modele.prompts[0]
    assert "Contrats acceptés : alternance, CDI" in modele.prompts[0] and "3 jours / 2 jours" in modele.prompts[0]
    assert r.lignes[0].preuves == ["robot-docker"]


def test_plusieurs_passages_gardent_celui_dont_la_note_est_au_milieu():
    modele = FauxModele([rapprochement(ligne(0, "prouvée")), rapprochement(ligne(0, "absente", ())),
                         rapprochement(ligne(0, "partielle"))])

    retenu, notes = offres.rapprocher_plusieurs(fiche(exigence()), PROFIL, modele)

    assert notes == [0, 50, 100] and retenu.lignes[0].couverture == "partielle"


def test_une_note_sur_moins_de_trois_exigences_est_marquee_peu_fiable(tmp_path):
    f = tmp_path / "01.md"
    f.write_text("url: x\n---\nTexte.", encoding="utf-8")

    resultat = offres.traiter(f, PROFIL, FauxModele(fiche(exigence(), exigence("SIEM"))),
                              FauxModele(rapprochement(ligne(0, "prouvée"))), "2026-12-25")

    assert resultat["fiable"] is False and resultat["notes_des_passages"] == [50, 50, 50]


def test_traiter_assemble_fiche_rapprochement_note_et_trous(tmp_path):
    f = tmp_path / "01.md"
    f.write_text("url: https://exemple.fr\n---\nOn cherche Docker et SIEM.", encoding="utf-8")
    la_fiche = fiche(exigence("Docker"), exigence("SIEM"))
    faux_fiche = FauxModele(la_fiche)
    faux_rapprochement = FauxModele(rapprochement(ligne(0, "prouvée"), ligne(1, "absente", ())))

    resultat = offres.traiter(f, PROFIL, faux_fiche, faux_rapprochement, "2026-12-25")

    assert resultat["note"] == 50 and resultat["trous"] == ["SIEM"] and resultat["url"] == "https://exemple.fr"
    assert resultat["exigences_notees"] == 2
    assert "2026-12-25" in faux_fiche.prompts[0] and "On cherche Docker et SIEM." in faux_fiche.prompts[0]


class ModeleCapricieux:
    """Échoue `pannes` fois, puis répond."""

    def __init__(self, pannes, reponse="ok"):
        self.pannes, self.reponse, self.appels = pannes, reponse, 0

    def invoke(self, prompt):
        self.appels += 1
        if self.appels <= self.pannes:
            raise ValueError("réponse mal formée")
        return self.reponse


def test_une_reponse_mal_formee_est_redemandee():
    modele = ModeleCapricieux(pannes=2)

    assert offres.demander(modele, "question", essais=3) == "ok" and modele.appels == 3


def test_apres_le_dernier_essai_l_erreur_remonte():
    with pytest.raises(ValueError, match="mal formée"):
        offres.demander(ModeleCapricieux(pannes=3), "question", essais=3)


def test_la_note_de_redaction_d_une_formation_est_montree_au_modele():
    p = {"formations": [{"id": "f-x", "titre": "Licence", "fin": "2020", "note_redaction": "NON TERMINÉE"}]}

    assert offres.profil_en_texte(p) == "[f-x] Formation : Licence,  (2020) [NON TERMINÉE]"


def fiche_a_missions(*missions: str, exigences=()) -> Fiche:
    return fiche(*exigences).model_copy(update={"missions": list(missions)})


def test_les_missions_s_ajoutent_aux_exigences_pour_la_note_sans_changer_la_fiche():
    la_fiche = fiche_a_missions("Tester la sécurité", " ", "Surveiller le réseau", exigences=[exigence("Anglais", type="langue")])

    notee = offres.avec_missions(la_fiche)

    assert [(e.texte, e.type, e.obligatoire) for e in notee.exigences[1:]] == [
        ("Tester la sécurité", "mission", False), ("Surveiller le réseau", "mission", False)]
    assert len(la_fiche.exigences) == 1


def test_une_mission_pese_comme_une_exigence_souhaitee():
    notee = offres.avec_missions(fiche_a_missions("Tester", "Surveiller", exigences=[exigence("Anglais", type="langue")]))

    assert offres.note(notee, rapprochement(ligne(0, "prouvée"), ligne(1, "prouvée"), ligne(2, "absente", ()))) == 75


def test_une_mission_non_couverte_n_est_pas_un_trou():
    notee = offres.avec_missions(fiche_a_missions("Tester"))

    assert offres.trous(notee, rapprochement(ligne(0, "absente", ()))) == []


def test_une_offre_aux_exigences_maigres_devient_fiable_grace_a_ses_missions():
    la_fiche = fiche_a_missions("Tester", "Surveiller", "Corriger", exigences=[exigence("Anglais", type="langue")])
    faux = FauxModele(rapprochement(ligne(0, "prouvée"), ligne(1, "prouvée"), ligne(2, "partielle"), ligne(3, "absente", ())))

    resultat = offres.evaluer(la_fiche, PROFIL, faux, "https://exemple.fr")

    assert resultat["fiable"] is True and resultat["exigences_notees"] == 4 and resultat["note"] == 70
    assert [l["exigence"] for l in resultat["rapprochement"]["lignes"]] == [0]
    assert [(m["mission"], m["couverture"]) for m in resultat["missions"]] == [
        ("Tester", "prouvée"), ("Surveiller", "partielle"), ("Corriger", "absente")]
    assert resultat["fiche"]["exigences"] == la_fiche.model_dump()["exigences"]


def test_le_modele_voit_les_missions_marquees_comme_telles():
    faux = FauxModele(rapprochement())

    offres.evaluer(fiche_a_missions("Tester la sécurité", exigences=[exigence()]), PROFIL, faux)

    assert "1. [mission] Tester la sécurité" in faux.prompts[0] and "0. [obligatoire, technique] Docker" in faux.prompts[0]

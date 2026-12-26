"""Tests de cv.py : aucun appel au modèle, profil d'exemple.

Lancer : uv run --with pytest python -m pytest tests/
"""

import pytest

import cv
import profil


@pytest.fixture(scope="module")
def p():
    return profil.charger(profil.EXEMPLE)


def selection(p, **remplace):
    projet, experience = p["projets"][0], p["experiences"][0]
    base = dict(titre="Alternant sécurité, en reconversion", accroche="Cherche une alternance.",
                projets=[cv.Bloc(id=projet["id"], faits=[projet["faits"][0]["id"]])],
                experiences=[cv.Bloc(id=experience["id"], faits=[experience["faits"][0]["id"]])],
                competences=[p["competences"][0]["nom"]])
    return cv.Selection(**{**base, **remplace})


def test_un_projet_invente_est_retire(p):
    s = selection(p, projets=[cv.Bloc(id="p-invente", faits=["x"])])

    assert cv.controler(s, p).projets == []


def test_un_fait_qui_n_appartient_pas_au_bloc_est_retire(p):
    projet, autre = p["projets"][0], p["experiences"][0]["faits"][0]["id"]
    s = selection(p, projets=[cv.Bloc(id=projet["id"], faits=[projet["faits"][0]["id"], autre, "invente"])])

    assert cv.controler(s, p).projets[0].faits == [projet["faits"][0]["id"]]


def test_un_bloc_sans_fait_valide_disparait(p):
    s = selection(p, projets=[cv.Bloc(id=p["projets"][0]["id"], faits=["invente"])])

    assert cv.controler(s, p).projets == []


def test_une_competence_absente_du_profil_est_retiree(p):
    vraie = p["competences"][0]["nom"]
    s = selection(p, competences=["Kubernetes expert", vraie, vraie])

    assert cv.controler(s, p).competences == [vraie]


def test_les_faits_d_une_experience_sont_limites_a_trois(p, monkeypatch):
    experience = p["experiences"][0]
    monkeypatch.setitem(cv.FAITS_MAX, "experiences", 1)
    s = selection(p, experiences=[cv.Bloc(id=experience["id"], faits=[f["id"] for f in experience["faits"]])])

    assert len(cv.controler(s, p).experiences[0].faits) == 1


def test_les_doublons_de_bloc_sont_retires(p):
    bloc = selection(p).projets[0]

    assert len(cv.controler(selection(p, projets=[bloc, bloc]), p).projets) == 1


def test_le_cv_reprend_les_textes_du_profil_mot_pour_mot(p):
    texte = cv.en_texte(cv.controler(selection(p), p), p)

    assert f"- {p['projets'][0]['faits'][0]['texte']}" in texte
    assert f"- {p['experiences'][0]['faits'][0]['texte']}" in texte


def test_le_cv_se_lit_dans_l_ordre_attendu_par_une_machine(p):
    texte = cv.en_texte(cv.controler(selection(p), p), p)
    lignes = texte.split("\n")

    assert lignes[0] == p["identite"]["nom"] and lignes[1] == "Alternant sécurité, en reconversion"
    assert p["identite"]["email"] in lignes[2]
    positions = [texte.index(t) for t in ("FORMATION", "COMPÉTENCES", "PROJETS", "EXPÉRIENCE PROFESSIONNELLE", "LANGUES")]
    assert positions == sorted(positions)


def test_une_rubrique_vide_n_est_pas_ecrite(p):
    texte = cv.en_texte(cv.controler(selection(p, projets=[], competences=[]), p), p)

    assert "PROJETS" not in texte and "COMPÉTENCES" not in texte


def test_une_preuve_d_exigence_non_reprise_est_signalee(p):
    s = cv.controler(selection(p, experiences=[]), p)
    import offres
    retenu, oublie = s.projets[0].faits[0], p["experiences"][0]["faits"][-1]["id"]
    ligne = lambda couverture, preuves: offres.Ligne(exigence=0, couverture=couverture, preuves=preuves, commentaire="")
    rapprochement = {"lignes": [ligne("prouvée", [retenu, oublie, p["formations"][0]["id"]]).model_dump(),
                                ligne("absente", ["autre-fait"]).model_dump()]}

    assert cv.preuves_oubliees(s, rapprochement, p) == [oublie]


class FauxModele:
    def __init__(self, reponse):
        self.reponse, self.prompt = reponse, ""

    def invoke(self, prompt):
        self.prompt = prompt
        return self.reponse


def test_choisir_donne_l_offre_et_le_profil_au_modele_et_controle_sa_reponse(p):
    import offres
    vide = {champ: None for champ in offres.Fiche.model_fields}
    fiche = offres.Fiche(**{**vide, "entreprise": "Acme", "intitule": "Alternant SOC", "lieu": "Nice", "pays": "France",
                            "contrat": "alternance", "domaine": "cybersécurité", "missions": [], "mots_cles": ["SIEM"],
                            "signaux": [], "teletravail_complet": False, "apprentissage_seulement": False,
                            "exigences": [offres.Exigence(texte="Linux", type="technique", obligatoire=True)]})
    faux = FauxModele(selection(p, competences=["inventée"]))

    resultat = cv.choisir(fiche, p, faux)

    assert "Alternant SOC chez Acme" in faux.prompt and "- Linux" in faux.prompt and "SIEM" in faux.prompt
    assert resultat.competences == []


def test_une_formation_sans_etablissement_ni_debut_reste_propre(p):
    sans = {**p, "formations": [{"id": "f-x", "titre": "BPJEPS", "fin": "2019"}]}

    assert "BPJEPS (2019)" in cv.en_texte(cv.controler(selection(p), p), sans)


@pytest.mark.parametrize("debut, fin, attendu", [
    ("2021", "2025", "2021 - 2025 (4 ans)"), ("2018", "2019", "2018 - 2019 (1 an)"),
    ("avril 2025", "en cours", "avril 2025 - en cours"), ("2020", "2020", "2020 - 2020"),
])
def test_la_periode_donne_la_duree_quand_elle_se_calcule(debut, fin, attendu):
    assert cv.periode(debut, fin) == attendu


def test_une_experience_peut_fixer_son_propre_nombre_de_lignes(p):
    experience = p["experiences"][0]
    limite = {**p, "experiences": [{**experience, "lignes_max": 1}] + p["experiences"][1:]}
    s = selection(p, experiences=[cv.Bloc(id=experience["id"], faits=[f["id"] for f in experience["faits"]])])

    assert len(cv.controler(s, limite).experiences[0].faits) == 1


# --- Retouches : redire une ligne avec les mots de l'offre, sans rien ajouter ---

ORIGINE = "Exécution du code généré dans un conteneur Docker isolé, 15 tâches testées"


@pytest.mark.parametrize("nouveau, acceptee", [
    ("Isolation du code généré dans un conteneur Docker, 15 tâches testées", True),
    ("Exécution du code dans un conteneur Docker isolé", True),                       # retirer est permis
    ("Exécution du code dans un cluster Kubernetes isolé", False),                    # technologie ajoutée
    ("Exécution du code généré dans un conteneur Docker isolé, 150 tâches testées", False),   # chiffre changé
    ("Sandboxing SIEM du code généré dans un conteneur Docker", False),               # mot-clé de l'offre plaqué
    ("Exécution du code généré dans un conteneur Docker isolé " + "et bien plus encore " * 6, False),
    ("   ", False),
])
def test_une_retouche_ne_peut_rien_ajouter(nouveau, acceptee):
    termes = {"Docker", "Kubernetes", "Python", "SIEM"}

    assert cv.retouche_acceptable(nouveau, ORIGINE, ["Python", "Docker"], termes) is acceptee


def test_une_techno_du_projet_peut_etre_nommee_dans_la_retouche():
    assert cv.retouche_acceptable("Exécution du code Python dans un conteneur Docker isolé", ORIGINE,
                                  ["Python", "Docker"], {"Python", "Docker"})


def test_une_retouche_acceptee_remplace_la_ligne_dans_le_cv(p):
    fait = p["projets"][0]["faits"][0]
    s = selection(p, reformulations=[cv.Reformulation(fait=fait["id"], texte=fait["texte"].replace("dans", "sous"))])

    controlee = cv.controler(s, p)

    assert f"- {fait['texte'].replace('dans', 'sous')}\n" in cv.en_texte(controlee, p) + "\n"
    assert f"- {fait['texte']}\n" not in cv.en_texte(controlee, p) + "\n"


def test_une_retouche_refusee_ou_sur_un_fait_non_retenu_laisse_la_ligne_du_profil(p):
    fait, autre = p["projets"][0]["faits"][0], p["projets"][0]["faits"][-1]
    s = selection(p, reformulations=[cv.Reformulation(fait=fait["id"], texte=fait["texte"] + " pour 9000 clients"),
                                     cv.Reformulation(fait=autre["id"] + "-absent", texte="Autre chose")])

    controlee = cv.controler(s, p)

    assert controlee.reformulations == [] and f"- {fait['texte']}" in cv.en_texte(controlee, p)


@pytest.mark.parametrize("texte, attendus", [
    ("Exécution du code dans un conteneur Docker sur AWS", {"Docker", "AWS"}),
    ("Déploiement. Tests en CI/CD avec K8s et node.js", {"CI/CD", "K8s"}),
    ("Isolation du code. Résultat : quinze tâches, 15 testées", set()),
])
def test_les_noms_d_outils_et_sigles_sont_reperes_sauf_la_majuscule_de_debut_de_phrase(texte, attendus):
    assert cv.noms_marques(texte) == attendus


def test_une_retouche_ne_peut_pas_ajouter_un_outil_que_ni_le_profil_ni_l_offre_ne_connaissent():
    assert not cv.retouche_acceptable("Exécution du code dans un conteneur Docker sur AWS", ORIGINE, ["Python", "Docker"], set())
    assert not cv.retouche_acceptable("Exécution certifiée ISO du code dans un conteneur Docker", ORIGINE, ["Docker"], set())


def fiche_soc():
    import offres
    vide = {champ: None for champ in offres.Fiche.model_fields}
    return offres.Fiche(**{**vide, "entreprise": "Acme", "intitule": "Alternant SOC", "lieu": "Nice", "pays": "France",
                           "contrat": "alternance", "domaine": "cybersécurité", "missions": [], "mots_cles": ["SIEM"],
                           "signaux": [], "exigences": [], "teletravail_complet": False, "apprentissage_seulement": False})


def test_un_titre_et_une_accroche_tires_du_profil_et_de_l_offre_n_ont_pas_de_defaut(p):
    s = selection(p, titre="Alternant SOC chez Acme", accroche="Je cherche une alternance en cybersécurité.")

    assert cv.defauts_entete(s, p, fiche_soc()) == []


@pytest.mark.parametrize("champ, texte, mot", [
    ("accroche", "Titulaire d'un master, je cherche une alternance.", "diplôme"),
    ("accroche", "J'ai formé 4500 personnes.", "4500"),
    ("titre", "Alternant SOC, expert Splunk", "Splunk"),
    ("accroche", "Voir https://exemple.fr pour mes projets.", "adresse"),
])
def test_un_defaut_du_titre_ou_de_l_accroche_est_signale(p, champ, texte, mot):
    defauts = cv.defauts_entete(selection(p, **{champ: texte}), p, fiche_soc())

    assert len(defauts) == 1 and mot in defauts[0]


class ModeleQuiSeCorrige:
    def __init__(self, *reponses):
        self.reponses, self.prompts = list(reponses), []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.reponses[min(len(self.prompts), len(self.reponses)) - 1]


def test_un_titre_fautif_est_redemande_une_fois_et_la_version_corrigee_est_gardee(p):
    fautive, corrigee = selection(p, titre="Alternant SOC, expert Splunk"), selection(p, titre="Alternant SOC")
    modele = ModeleQuiSeCorrige(fautive, corrigee)

    choisie = cv.choisir(fiche_soc(), p, modele)

    assert choisie.titre == "Alternant SOC" and len(modele.prompts) == 2 and "Splunk" in modele.prompts[1]


def test_si_la_seconde_version_n_est_pas_meilleure_la_premiere_reste_et_un_titre_propre_ne_coute_qu_un_appel(p):
    fautive = selection(p, titre="Alternant SOC, expert Splunk")
    tetu, propre = ModeleQuiSeCorrige(fautive), ModeleQuiSeCorrige(selection(p, titre="Alternant SOC"))

    assert cv.choisir(fiche_soc(), p, tetu).titre == fautive.titre and len(tetu.prompts) == 2
    assert cv.choisir(fiche_soc(), p, propre).titre == "Alternant SOC" and len(propre.prompts) == 1


def test_les_retouches_sont_rendues_avec_la_ligne_d_origine(p):
    fait = p["projets"][0]["faits"][0]
    s = cv.controler(selection(p, reformulations=[cv.Reformulation(fait=fait["id"], texte=fait["texte"].replace("dans", "sous"))]), p)

    assert cv.retouches_en_clair(s, p) == [(fait["texte"], fait["texte"].replace("dans", "sous"))]

"""Tests de lettre.py : aucun appel au modèle, profil d'exemple.

Lancer : uv run --with pytest python -m pytest tests/
"""

import pytest

import lettre
import offres
import profil


@pytest.fixture(scope="module")
def p():
    return profil.charger(profil.EXEMPLE)


ASSEZ_LONG = "Je cherche une alternance. " + "mot " * 300 + "."


def une_lettre(p, texte=ASSEZ_LONG, preuves=None, mail="Bonjour, voici ma candidature."):
    vraie = p["projets"][0]["faits"][0]["id"]
    return lettre.Lettre(objet="Candidature", mail=mail,
                         paragraphes=[lettre.Paragraphe(texte=texte, preuves=[vraie] if preuves is None else preuves)])


def fiche(contrat="alternance"):
    vide = {champ: None for champ in offres.Fiche.model_fields}
    return offres.Fiche(**{**vide, "entreprise": "Acme", "intitule": "Alternant SOC", "lieu": "Nice", "pays": "France",
                           "contrat": contrat, "domaine": "cybersécurité", "missions": ["Surveiller"], "mots_cles": [],
                           "signaux": [], "teletravail_complet": False, "apprentissage_seulement": False, "entreprise_infos": "Éditeur de 300 personnes",
                           "exigences": [offres.Exigence(texte="Linux", type="technique", obligatoire=True)]})


def test_une_lettre_propre_ne_leve_aucune_alerte(p):
    assert lettre.controler(une_lettre(p), p, "offre")[1] == []


def test_une_preuve_inventee_est_retiree_et_signalee(p):
    propre, alertes = lettre.controler(une_lettre(p, preuves=["fait-invente"]), p, "offre")

    assert propre.paragraphes[0].preuves == [] and alertes == ["preuves inconnues du profil : fait-invente"]


def test_un_chiffre_absent_du_profil_et_de_l_offre_est_signale(p):
    _, alertes = lettre.controler(une_lettre(p, texte="J'ai encadré 47 personnes dans une équipe de 300. " + ASSEZ_LONG), p,
                                  "Éditeur de 300 personnes")

    assert alertes == ["chiffres absents du profil et de l'offre : 47"]


def test_une_lettre_trop_longue_est_signalee(p):
    _, alertes = lettre.controler(une_lettre(p, texte="mot " * (lettre.MOTS_MAX + 1)), p, "offre")

    assert alertes == [f"{lettre.MOTS_MAX + 1} mots au lieu de {lettre.MOTS_MAX} au plus"]


def test_les_formules_toutes_faites_sont_signalees(p):
    _, alertes = lettre.controler(une_lettre(p, texte="Passionné et dynamique. " + ASSEZ_LONG, mail="N'hésitez pas."), p, "offre")

    assert alertes == ["formules toutes faites : passionné, dynamique, n'hésitez pas"]


def test_pour_une_alternance_le_contrat_nomme_est_celui_du_profil(p):
    avec = {**p, "recherche": {**p.get("recherche", {}), "contrat_alternance": "contrat de professionnalisation"}}

    assert lettre.contrat_vise(fiche(), avec) == "contrat de professionnalisation"
    assert lettre.contrat_vise(fiche("CDI"), avec) == "CDI"


def test_la_lettre_mise_en_forme_porte_l_en_tete_l_objet_et_la_signature(p):
    texte = lettre.en_texte(une_lettre(p), p, "Acme").split("\n")

    assert texte[0] == p["identite"]["nom"] == texte[-1]
    assert "Objet : Candidature" in texte and "À l'attention de l'équipe de recrutement de Acme" in texte


class FauxModele:
    def __init__(self, reponse):
        self.reponse, self.prompt = reponse, ""

    def invoke(self, prompt):
        self.prompt = prompt
        return self.reponse


def test_ecrire_donne_l_offre_les_trous_et_le_bon_contrat_au_modele(p):
    avec = {**p, "recherche": {**p.get("recherche", {}), "contrat_alternance": "contrat de professionnalisation"}}
    faux = FauxModele(une_lettre(p))

    _, alertes = lettre.ecrire(fiche(), ["Allemand courant"], avec, faux)

    assert "Alternant SOC chez Acme" in faux.prompt and "Allemand courant" in faux.prompt
    assert "le contrat (contrat de professionnalisation)" in faux.prompt and alertes == []


def test_une_lettre_trop_courte_est_signalee(p):
    _, alertes = lettre.controler(une_lettre(p, texte="Trois mots seulement."), p, "offre")

    assert alertes == [f"3 mots : lettre trop courte (au moins {lettre.MOTS_MIN})"]


def test_le_titre_d_un_paragraphe_sort_en_gras_dans_la_lettre_mise_en_forme(p):
    avec_titre = lettre.Lettre(objet="o", mail="m", paragraphes=[
        lettre.Paragraphe(texte="Sans titre.", preuves=[]), lettre.Paragraphe(titre="Sécuriser vos agents", texte="Voici.", preuves=[])])

    assert "\n\nSans titre.\n\n**Sécuriser vos agents.** Voici.\n\n" in lettre.en_texte(avec_titre, p, "Acme")
    assert "**" not in lettre.texte_de(avec_titre)


def test_un_diplome_presente_comme_obtenu_est_signale(p):
    _, alertes = lettre.controler(une_lettre(p, texte="Titulaire d'une licence, diplômé depuis peu. " + ASSEZ_LONG), p, "offre")

    assert alertes == ["⛔ diplôme présenté comme obtenu : diplômé, titulaire"]


@pytest.mark.parametrize("phrase, compte", [
    ("J'y suis les coûts et vos clients y gagnent.", 2), ("Les équipes s'y retrouvent.", 1),
    ("Il y a trois projets, y compris Marie.", 0), ("Python, Linux et systemd.", 0),
])
def test_le_pronom_y_est_compte_sauf_dans_il_y_a(p, phrase, compte):
    _, alertes = lettre.controler(une_lettre(p, texte=phrase + " " + ASSEZ_LONG), p, "offre")

    assert alertes == ([f"style : pronom « y » employé {compte} fois"] if compte else [])


def test_une_attaque_de_phrase_repetee_trois_fois_est_signalee(p):
    texte = "Vous gagnez un profil fiable. Vous gagnez du temps. Vous gagnez en clarté. " + ASSEZ_LONG

    assert lettre.controler(une_lettre(p, texte=texte), p, "offre")[1] == ["style : attaque de phrase répétée : vous gagnez"]


class ModeleQuiSeCorrige:
    def __init__(self, reponses):
        self.reponses, self.prompts = list(reponses), []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.reponses.pop(0)


def test_une_lettre_avec_des_defauts_est_reecrite_avec_la_liste_des_defauts(p):
    modele = ModeleQuiSeCorrige([une_lettre(p, texte="J'y suis les coûts. " + ASSEZ_LONG), une_lettre(p)])

    _, alertes = lettre.ecrire(fiche(), [], p, modele)

    assert alertes == [] and len(modele.prompts) == 2
    assert "pronom « y » employé 1 fois" in modele.prompts[1] and "## Ta version précédente" in modele.prompts[1]


def test_la_reecriture_s_arrete_apres_deux_essais(p):
    mauvaise = une_lettre(p, texte="J'y suis. " + ASSEZ_LONG)
    modele = ModeleQuiSeCorrige([mauvaise] * 3)

    _, alertes = lettre.ecrire(fiche(), [], p, modele)

    assert len(modele.prompts) == 3 and alertes == ["style : pronom « y » employé 1 fois"]


@pytest.mark.parametrize("chute, signalee", [
    ("Je vous propose de vous présenter Nestor en démonstration.", True),
    ("Je serais heureux de vous montrer Nestor lors d'un entretien.", True),
    ("Je vous propose un entretien pour parler du poste et de vos missions.", False),
    ("J'ai conçu Nestor, un assistant multi-agents.", False),
    ("Je vous propose de vous montrer mon projet en entretien.", True),
    ("Je souhaite vous présenter ma candidature de vive voix.", False),
])
def test_la_lettre_ne_propose_pas_de_presenter_un_projet(p, chute, signalee):
    _, alertes = lettre.controler(une_lettre(p, texte=chute + " " + ASSEZ_LONG), p, "offre")

    assert bool(alertes) is signalee


def test_les_tournures_de_diplome_obtenu_sont_reperees_et_il_y_aura_ne_l_est_pas():
    assert lettre.DIPLOME_AFFIRME.search("Ma licence de psychologie obtenue en 2020")
    assert lettre.DIPLOME_AFFIRME.search("J'ai validé ma licence")
    assert not lettre.DIPLOME_AFFIRME.search("J'ai suivi une licence de psychologie")
    assert not lettre.PRONOM_Y.search("Il y aura du travail, il y avait une équipe, il y a un besoin.")
    assert lettre.PRONOM_Y.search("J'y ai travaillé")

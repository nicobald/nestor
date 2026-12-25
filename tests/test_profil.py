"""Tests de profil.py.

Lancer : uv run --with pytest python -m pytest tests/
"""

import pytest

import profil

MINIMAL = """
[identite]
nom = "Test"
a_confirmer = ["Ville ?"]

[[experiences]]
id = "x-a"
poste = "Vendeur"
faits = [
  { id = "a-vente", texte = "A vendu des voitures", source = "cv" },
]
a_confirmer = ["Des chiffres ?"]

[[projets]]
id = "p-b"
nom = "Robot"
faits = [
  { id = "b-robot", texte = "A construit un robot", source = "depot" },
]

[[competences]]
nom = "Vente"
preuves = ["a-vente", "p-b"]
"""


def ecrire(tmp_path, texte):
    fichier = tmp_path / "profil.toml"
    fichier.write_text(texte, encoding="utf-8")
    return fichier


def test_un_profil_coherent_se_charge(tmp_path):
    p = profil.charger(ecrire(tmp_path, MINIMAL))

    assert p["identite"]["nom"] == "Test"


def test_faits_donne_le_texte_de_chaque_fait_par_identifiant(tmp_path):
    p = profil.charger(ecrire(tmp_path, MINIMAL))

    assert profil.faits(p) == {"a-vente": "A vendu des voitures", "b-robot": "A construit un robot"}


def test_questions_rassemble_les_points_a_confirmer_avec_leur_sujet(tmp_path):
    p = profil.charger(ecrire(tmp_path, MINIMAL))

    assert profil.questions(p) == [("identite", "Ville ?"), ("Vendeur", "Des chiffres ?")]


def test_une_competence_dont_la_preuve_n_existe_pas_est_refusee(tmp_path):
    texte = MINIMAL.replace('"a-vente", "p-b"', '"a-vente", "inconnu"')

    with pytest.raises(profil.ProfilInvalide, match="inconnu"):
        profil.charger(ecrire(tmp_path, texte))


def test_une_competence_sans_preuve_est_refusee(tmp_path):
    texte = MINIMAL.replace('preuves = ["a-vente", "p-b"]', "preuves = []")

    with pytest.raises(profil.ProfilInvalide, match="aucune preuve"):
        profil.charger(ecrire(tmp_path, texte))


def test_un_identifiant_en_double_est_refuse(tmp_path):
    texte = MINIMAL.replace('id = "b-robot"', 'id = "a-vente"')

    with pytest.raises(profil.ProfilInvalide, match="deux fois"):
        profil.charger(ecrire(tmp_path, texte))


def test_un_fait_sans_texte_est_refuse(tmp_path):
    texte = MINIMAL.replace('texte = "A construit un robot"', 'texte = " "')

    with pytest.raises(profil.ProfilInvalide, match="sans texte"):
        profil.charger(ecrire(tmp_path, texte))


def test_une_source_inconnue_est_refusee(tmp_path):
    texte = MINIMAL.replace('source = "depot"', 'source = "rumeur"')

    with pytest.raises(profil.ProfilInvalide, match="rumeur"):
        profil.charger(ecrire(tmp_path, texte))


def test_un_element_sans_identifiant_est_refuse(tmp_path):
    texte = MINIMAL.replace('id = "p-b"\n', "")

    with pytest.raises(profil.ProfilInvalide, match="pas d'id"):
        profil.charger(ecrire(tmp_path, texte))


def test_toutes_les_erreurs_sont_signalees_en_une_fois(tmp_path):
    texte = MINIMAL.replace('source = "depot"', 'source = "rumeur"').replace('"p-b"]', '"inconnu"]')

    with pytest.raises(profil.ProfilInvalide) as e:
        profil.charger(ecrire(tmp_path, texte))

    assert "rumeur" in str(e.value) and "inconnu" in str(e.value)


def test_une_langue_avec_identifiant_peut_servir_de_preuve(tmp_path):
    texte = MINIMAL.replace('"a-vente", "p-b"', '"l-anglais"') + '\n[[langues]]\nid = "l-anglais"\nlangue = "Anglais"\nniveau = "C1"\n'

    p = profil.charger(ecrire(tmp_path, texte))

    assert "l-anglais" in profil.identifiants(p)


def test_un_fichier_toml_casse_donne_une_erreur_claire(tmp_path):
    with pytest.raises(profil.ProfilInvalide, match="illisible"):
        profil.charger(ecrire(tmp_path, "[identite\nnom ="))


def test_le_profil_utilise_par_defaut_est_valide():
    p = profil.charger()

    assert profil.faits(p)


def test_le_profil_d_exemple_est_valide():
    p = profil.charger(profil.EXEMPLE)

    assert profil.faits(p) and profil.questions(p)

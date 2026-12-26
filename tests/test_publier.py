"""Tests de publier.py : faux projet et fausse copie dans un dossier temporaire.

Lancer : uv run --with pytest python -m pytest tests/
"""

import publier

PROFIL = {"identite": {"nom": "Camille Martin", "email": "camille@exemple.fr", "telephone": "06 00 00 00 00",
                       "adresse": "1 rue du Port", "ville": "Nice", "github": "camille"},
          "experiences": [{"employeur": "Acme Location"}, {"employeur": "Spa"}]}


def projet(dossier, **fichiers):
    for nom, contenu in fichiers.items():
        (dossier / nom).parent.mkdir(parents=True, exist_ok=True)
        (dossier / nom).write_text(contenu, encoding="utf-8")
    return dossier


def test_un_fichier_absent_de_la_liste_blanche_n_est_pas_copie(tmp_path):
    source = projet(tmp_path / "prive", **{"code.py": "x = 1", "notes.md": "perso", "tests/test_code.py": "ok"})
    cible = tmp_path / "public"

    copies, fuites = publier.publier(source, cible, ["code.py", "notes.md", "tests/test_code.py"], [],
                                     ["code.py", "tests/*.py"], {}, [])

    assert copies == ["code.py", "tests/test_code.py"] and fuites == []
    assert (cible / "tests/test_code.py").exists() and not (cible / "notes.md").exists()


def test_un_fichier_retire_de_la_liste_disparait_de_la_copie(tmp_path):
    source = projet(tmp_path / "prive", **{"code.py": "x = 1"})
    cible = projet(tmp_path / "public", **{"ancien.toml": "perso"})

    publier.publier(source, cible, ["code.py"], ["ancien.toml", "code.py"], ["code.py"], {}, [])

    assert not (cible / "ancien.toml").exists() and (cible / "code.py").exists()


def test_les_remplacements_sont_faits_dans_la_copie_seulement(tmp_path):
    source = projet(tmp_path / "prive", **{"unite.service": "User=camille\n"})

    publier.publier(source, tmp_path / "public", ["unite.service"], [], ["*.service"], {"User=camille": "User=UTILISATEUR"}, [])

    assert (tmp_path / "public/unite.service").read_text() == "User=UTILISATEUR\n"
    assert (source / "unite.service").read_text() == "User=camille\n"


def test_un_mot_du_profil_dans_la_copie_est_signale(tmp_path):
    source = projet(tmp_path / "prive", **{"a.py": "# vendeur chez ACME LOCATION", "b.py": "tel = '0600000000'", "c.py": "ok"})

    _, fuites = publier.publier(source, tmp_path / "public", ["a.py", "b.py", "c.py"], [], ["*.py"], {},
                                publier.marqueurs(PROFIL, {"marqueurs": []}))

    assert fuites == [("a.py", "Acme Location"), ("b.py", "0600000000")]


def test_les_marqueurs_viennent_du_profil_et_de_la_liste_privee_sans_les_mots_trop_courts():
    mots = publier.marqueurs(PROFIL, {"marqueurs": ["Médor"]})

    assert {"Camille Martin", "camille@exemple.fr", "06 00 00 00 00", "0600000000", "1 rue du Port", "Acme Location", "Médor"} == set(mots)
    assert "Spa" not in mots and "Nice" not in mots and "camille" not in mots


def test_un_marqueur_n_est_cherche_qu_en_mot_entier(tmp_path):
    source = projet(tmp_path / "p", **{"a.py": "un texte médoré", "b.py": "avec médor, au parc"})

    assert publier.fuites(source, ["a.py", "b.py"], ["Médor"]) == [("b.py", "Médor")]


def test_un_fichier_binaire_est_copie_tel_quel(tmp_path):
    source = tmp_path / "prive"
    source.mkdir()
    (source / "police.ttf").write_bytes(b"\xff\xfe\x00\x01")

    copies, fuites = publier.publier(source, tmp_path / "public", ["police.ttf"], [], ["*.ttf"], {"x": "y"}, ["Médor"])

    assert (tmp_path / "public/police.ttf").read_bytes() == b"\xff\xfe\x00\x01" and fuites == []


def test_la_liste_blanche_ignore_commentaires_et_lignes_vides(tmp_path):
    liste = tmp_path / "publication.txt"
    liste.write_text("# code\ncode.py\n\n  tests/*.py  \n", encoding="utf-8")

    assert publier.motifs(liste) == ["code.py", "tests/*.py"]
    assert publier.choisis(["code.py", "profil_maitre.toml"], publier.motifs(liste)) == ["code.py"]

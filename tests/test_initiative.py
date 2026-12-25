"""Tests de initiative.py (la partie sans réseau ni systemd).

Lancer : uv run --with pytest python -m pytest tests/
"""

import json

import pytest

import initiative


def ecrire(dossier, contenu: str):
    fichier = dossier / "rendezvous.toml"
    fichier.write_text(contenu, encoding="utf-8")
    return fichier


def test_charger_rend_les_rendez_vous_par_nom(tmp_path):
    fichier = ecrire(tmp_path, '[retour]\nquand = "Mon..Fri 16:30"\nconsigne = "Demande-lui son action."\n')

    rdv = initiative.charger(fichier)

    assert rdv == {"retour": {"quand": "Mon..Fri 16:30", "consigne": "Demande-lui son action.", "rattrapage": False}}


def test_charger_refuse_un_rendez_vous_sans_consigne(tmp_path):
    fichier = ecrire(tmp_path, '[retour]\nquand = "16:30"\n')

    with pytest.raises(initiative.RendezVousInvalide, match="consigne"):
        initiative.charger(fichier)


def test_charger_refuse_un_nom_qui_casserait_le_nom_du_minuteur(tmp_path):
    fichier = ecrire(tmp_path, '["../evil"]\nquand = "16:30"\nconsigne = "x"\n')

    with pytest.raises(initiative.RendezVousInvalide, match="nom"):
        initiative.charger(fichier)


def test_charger_refuse_un_horaire_sur_plusieurs_lignes(tmp_path):
    fichier = ecrire(tmp_path, '[retour]\nquand = "16:30\\nExecStart=/bin/mal"\nconsigne = "x"\n')

    with pytest.raises(initiative.RendezVousInvalide, match="quand"):
        initiative.charger(fichier)


def test_composer_dit_a_l_agent_que_le_message_vient_de_l_horloge():
    message = initiative.composer("retour", "Demande-lui son action.")

    assert "retour" in message
    assert "pas de l'utilisateur" in message
    assert message.endswith("Demande-lui son action.")


def test_fil_courant_lit_le_fil_du_bot_telegram(tmp_path):
    etat = tmp_path / "telegram.json"
    etat.write_text(json.dumps({"fil": "telegram-2026"}))

    assert initiative.fil_courant(etat) == "telegram-2026"


def test_fil_courant_sans_fichier_rend_le_fil_par_defaut(tmp_path):
    assert initiative.fil_courant(tmp_path / "absent.json") == "telegram"


def test_units_decrit_le_minuteur_et_la_commande():
    service, minuteur = initiative.units("retour", {"quand": "Mon..Fri 16:30", "consigne": "x", "rattrapage": False})

    assert "initiative.py declencher retour" in service
    assert "Type=oneshot" in service
    assert "OnCalendar=Mon..Fri 16:30" in minuteur
    assert "Persistent=false" in minuteur


def test_units_avec_rattrapage_rejoue_le_rendez_vous_manque():
    _, minuteur = initiative.units("contrat", {"quand": "Sun 17:30", "consigne": "x", "rattrapage": True})

    assert "Persistent=true" in minuteur


def test_perimes_liste_les_minuteurs_qui_ne_sont_plus_dans_le_fichier(tmp_path):
    for nom in ("nestor-rdv-retour.timer", "nestor-rdv-ancien.timer", "autre.timer"):
        (tmp_path / nom).write_text("")

    assert initiative.perimes(tmp_path, {"retour": {}}) == ["ancien"]


# --- Les commandes (systemd et le service sont remplacés par des faux) --------

class FauxSystemctl:
    def __init__(self, code: int = 0):
        self.appels, self.code = [], code

    def __call__(self, *args):
        self.appels.append(args)
        return initiative.subprocess.CompletedProcess(args, self.code, stdout="demain 16:30\n", stderr="refus")


@pytest.fixture
def projet(tmp_path, monkeypatch):
    """Un faux projet : son rendezvous.toml, son dossier systemd, un faux systemctl."""
    ecrire(tmp_path, '[retour]\nquand = "Mon..Fri 16:30"\nconsigne = "Demande-lui son action."\n')
    monkeypatch.setattr(initiative, "FICHIER", tmp_path / "rendezvous.toml")
    monkeypatch.setattr(initiative, "ETAT_TELEGRAM", tmp_path / "telegram.json")
    monkeypatch.setattr(initiative, "DOSSIER_UNITS", tmp_path / "units")
    faux = FauxSystemctl()
    monkeypatch.setattr(initiative, "_systemctl", faux)
    return tmp_path, faux


def test_installer_ecrit_les_units_et_active_le_minuteur(projet):
    dossier, systemctl = projet

    initiative.installer()

    assert (dossier / "units" / "nestor-rdv-retour.timer").exists()
    assert (dossier / "units" / "nestor-rdv-retour.service").exists()
    assert ("enable", "--now", "nestor-rdv-retour.timer") in systemctl.appels


def test_installer_retire_un_rendez_vous_supprime_du_fichier(projet):
    dossier, systemctl = projet
    (dossier / "units").mkdir()
    (dossier / "units" / "nestor-rdv-ancien.timer").write_text("")
    (dossier / "units" / "nestor-rdv-ancien.service").write_text("")

    initiative.installer()

    assert not (dossier / "units" / "nestor-rdv-ancien.timer").exists()
    assert ("disable", "--now", "nestor-rdv-ancien.timer") in systemctl.appels


def test_installer_s_arrete_si_systemd_refuse(projet, monkeypatch):
    monkeypatch.setattr(initiative, "_systemctl", FauxSystemctl(code=1))

    with pytest.raises(SystemExit, match="refuse"):
        initiative.installer()


def test_liste_affiche_la_prochaine_heure(projet, capsys):
    initiative.liste()

    assert "retour" in capsys.readouterr().out


def test_declencher_sans_envoi_montre_la_consigne_sans_rien_envoyer(projet, capsys):
    initiative.declencher("retour", sans_envoi=True)

    sortie = capsys.readouterr().out
    assert "rien n'est envoyé" in sortie and "Demande-lui son action." in sortie


def test_declencher_refuse_un_rendez_vous_inconnu(projet):
    with pytest.raises(SystemExit, match="inconnu"):
        initiative.declencher("fantome")


def test_main_sans_commande_affiche_le_mode_d_emploi(projet):
    with pytest.raises(SystemExit, match="initiative.py installer"):
        initiative.main([])


def test_main_traduit_une_erreur_du_fichier_en_message_clair(projet):
    dossier, _ = projet
    ecrire(dossier, '[retour]\nquand = "16:30"\n')

    with pytest.raises(SystemExit, match="rendezvous.toml"):
        initiative.main(["liste"])

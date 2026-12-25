"""Tests de contrats.py, sur une base temporaire (jamais la vraie).

Lancer : uv run --with pytest python -m pytest tests/
"""

from datetime import date

import pytest

import contrats

DIMANCHE = date(2026, 12, 27)
LUNDI_SUIVANT = "2026-12-28"


@pytest.fixture
def c(tmp_path):
    return contrats.db(tmp_path / "test.db")


def test_un_contrat_signe_le_dimanche_vaut_pour_la_semaine_qui_commence():
    assert contrats.semaine_visee(DIMANCHE).isoformat() == LUNDI_SUIVANT


def test_un_contrat_signe_en_semaine_vaut_pour_la_semaine_en_cours():
    assert contrats.semaine_visee(date(2026, 12, 30)).isoformat() == LUNDI_SUIVANT


def test_signer_enregistre_les_engagements(c):
    semaine = contrats.signer(c, ["Courir deux fois", "Cinq candidatures"], DIMANCHE)

    assert semaine == LUNDI_SUIVANT
    assert [e["texte"] for e in contrats.de_la_semaine(c, semaine)] == ["Courir deux fois", "Cinq candidatures"]


def test_signer_refuse_plus_de_trois_engagements(c):
    with pytest.raises(contrats.ContratRefuse, match="3"):
        contrats.signer(c, ["a", "b", "c", "d"], DIMANCHE)


def test_signer_refuse_un_contrat_vide(c):
    with pytest.raises(contrats.ContratRefuse):
        contrats.signer(c, ["  "], DIMANCHE)


def test_resigner_la_meme_semaine_remplace_le_contrat(c):
    contrats.signer(c, ["Ancien"], DIMANCHE)

    contrats.signer(c, ["Nouveau"], DIMANCHE)

    assert [e["texte"] for e in contrats.de_la_semaine(c, LUNDI_SUIVANT)] == ["Nouveau"]


def test_resigner_est_refuse_quand_un_engagement_est_deja_juge(c):
    contrats.signer(c, ["Courir"], DIMANCHE)
    contrats.juger(c, contrats.de_la_semaine(c, LUNDI_SUIVANT)[0]["id"], True, "")

    with pytest.raises(contrats.ContratRefuse, match="jugé"):
        contrats.signer(c, ["Autre"], DIMANCHE)


def test_juger_note_le_resultat_et_la_cause(c):
    contrats.signer(c, ["Courir"], DIMANCHE)
    numero = contrats.de_la_semaine(c, LUNDI_SUIVANT)[0]["id"]

    contrats.juger(c, numero, False, "couché trop tard")

    engagement = contrats.de_la_semaine(c, LUNDI_SUIVANT)[0]
    assert engagement["tenu"] is False and engagement["cause"] == "couché trop tard"


def test_juger_refuse_un_numero_inconnu(c):
    with pytest.raises(contrats.ContratRefuse, match="42"):
        contrats.juger(c, 42, True, "")


def test_a_juger_ne_rend_que_les_semaines_commencees_sans_resultat(c):
    contrats.signer(c, ["Passé"], date(2026, 12, 20))      # semaine du 21
    contrats.signer(c, ["Futur"], DIMANCHE)                # semaine du 28

    assert [e["texte"] for e in contrats.a_juger(c, DIMANCHE)] == ["Passé"]


def test_bilan_calcule_le_taux_sur_les_engagements_juges(c):
    contrats.signer(c, ["A", "B", "C"], date(2026, 12, 6))  # semaine du 7 décembre
    a, b, _ = (e["id"] for e in contrats.de_la_semaine(c, "2026-12-07"))
    contrats.juger(c, a, True, "fait avec Bell")
    contrats.juger(c, b, False, "soirée YouTube")

    bilan = contrats.bilan(c, "2026-12")

    assert (bilan["signes"], bilan["juges"], bilan["tenus"], bilan["taux"]) == (3, 2, 1, 0.5)


def test_bilan_d_un_mois_vide_n_a_pas_de_taux(c):
    assert contrats.bilan(c, "2026-11")["taux"] is None


def test_mois_precedent_passe_l_annee():
    assert contrats.mois_de(date(2027, 1, 1), precedent=True) == "2026-12"
    assert contrats.mois_de(date(2027, 1, 1)) == "2027-01"


def test_texte_bilan_cite_le_taux_et_les_causes(c):
    contrats.signer(c, ["Courir"], date(2026, 12, 6))
    contrats.juger(c, contrats.de_la_semaine(c, "2026-12-07")[0]["id"], False, "soirée YouTube")

    texte = contrats.texte_bilan(contrats.bilan(c, "2026-12"))

    assert "0/1" in texte and "soirée YouTube" in texte


def test_texte_contrat_montre_les_numeros_a_juger(c):
    contrats.signer(c, ["Courir"], date(2026, 12, 20))

    texte = contrats.texte_contrat(c, DIMANCHE)

    assert "[1] Courir" in texte

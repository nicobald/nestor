"""Tests de attentes.py : base temporaire, faux réseau.

Lancer : uv run --with pytest python -m pytest tests/
"""

from datetime import date

import httpx
import pytest

import attentes

J = date(2027, 1, 4)


@pytest.fixture
def c(tmp_path):
    return attentes.db(tmp_path / "test.db")


def reseau(code: int | None = 200) -> httpx.Client:
    """Un site qui répond `code` ; None = il ne répond pas du tout."""
    def repondre(requete: httpx.Request) -> httpx.Response:
        if code is None:
            raise httpx.ConnectError("injoignable")
        return httpx.Response(code)
    return httpx.Client(transport=httpx.MockTransport(repondre))


def envois():
    recus = []
    return recus, lambda texte, boutons=None: recus.append((texte, boutons))


def test_une_attente_n_est_pas_signalee_avant_sa_date(c):
    attentes.ajouter(c, "Créer le compte", "2027-01-04", J)

    assert attentes.a_signaler(c, date(2027, 1, 3), reseau()) == []
    assert [a["texte"] for a in attentes.a_signaler(c, J, reseau())] == ["Créer le compte"]


def test_une_attente_qui_depend_d_un_site_attend_qu_il_reponde(c):
    attentes.ajouter(c, "Créer le compte", "2027-01-04", J, url="https://exemple.fr")

    assert attentes.a_signaler(c, J, reseau(503)) == []
    assert attentes.a_signaler(c, J, reseau(None)) == []
    assert len(attentes.a_signaler(c, J, reseau(200))) == 1


def test_un_site_encore_indisponible_est_note_au_journal(c):
    attentes.ajouter(c, "Créer le compte", "2027-01-04", J, url="https://exemple.fr")
    recus, sortie = envois()

    attentes.passage(c, J, reseau(503), sortie)

    assert len(recus) == 1 and "toujours indisponible" in recus[0][0] and "Ce que j'ai fait" in recus[0][0]


def test_le_journal_n_est_montre_qu_une_fois(c):
    attentes.noter_initiative(c, J, "J'ai relancé la collecte.")
    recus, sortie = envois()

    assert attentes.passage(c, J, reseau(), sortie) == 1
    assert attentes.passage(c, J, reseau(), sortie) == 0


def test_le_passage_envoie_un_message_avec_deux_boutons_par_attente(c):
    numero = attentes.ajouter(c, "Créer le compte", "2027-01-04", J, url="https://exemple.fr")
    recus, sortie = envois()

    attentes.passage(c, J, reseau(), sortie)

    texte, boutons = recus[0]
    assert "J'attends de toi : Créer le compte" in texte and "https://exemple.fr répond" in texte
    assert [b["callback_data"] for b in boutons[0]] == [f"at+:{numero}", f"at-:{numero}"]


def test_sans_reponse_nestor_relance_tous_les_trois_jours_trois_fois_au_plus(c):
    attentes.ajouter(c, "Créer le compte", "2027-01-04", J)
    signalee = []
    for jour in range(4, 20):
        recus, sortie = envois()
        if attentes.passage(c, date(2027, 1, jour), reseau(), sortie):
            signalee.append((jour, recus[0][0]))

    assert [jour for jour, _ in signalee] == [4, 7, 10]
    assert "rappel n° 2" in signalee[1][1] and "rappel" not in signalee[0][1]


def test_une_attente_faite_ne_revient_plus(c):
    numero = attentes.ajouter(c, "Créer le compte", "2027-01-04", J)

    attentes.clore(c, numero, J)

    assert attentes.a_signaler(c, J, reseau()) == [] and attentes.texte_attentes(c) == "Rien en attente."
    assert c.execute("SELECT etat FROM attentes").fetchone()[0] == "faite"


def test_une_attente_abandonnee_est_rangee_comme_telle(c):
    numero = attentes.ajouter(c, "Créer le compte", "2027-01-04", J)

    attentes.clore(c, numero, J, faite=False)

    assert c.execute("SELECT etat FROM attentes").fetchone()[0] == "abandonnée"


def test_clore_deux_fois_ou_un_numero_inconnu_est_refuse(c):
    numero = attentes.ajouter(c, "Créer le compte", "2027-01-04", J)
    attentes.clore(c, numero, J)

    with pytest.raises(attentes.AttenteRefusee):
        attentes.clore(c, numero, J)
    with pytest.raises(attentes.AttenteRefusee):
        attentes.clore(c, 99, J)


@pytest.mark.parametrize("texte, des_le, url", [
    ("  ", "2027-01-04", ""), ("Créer", "le 4 janvier", ""), ("Créer", "2027-01-04", "exemple.fr"),
])
def test_une_attente_mal_formee_est_refusee(c, texte, des_le, url):
    with pytest.raises(attentes.AttenteRefusee):
        attentes.ajouter(c, texte, des_le, J, url)


def test_la_liste_montre_le_numero_la_date_et_le_site(c):
    numero = attentes.ajouter(c, "Créer le compte", "2027-01-04", J, url="https://exemple.fr")

    assert attentes.texte_attentes(c) == (
        f"Choses en attente :\n  [{numero}] Créer le compte (à partir du 2027-01-04, dépend de https://exemple.fr)")


def test_les_outils_de_l_orchestrateur_notent_montrent_et_ferment(tmp_path, monkeypatch):
    monkeypatch.setattr(attentes, "CHEMIN_DB", tmp_path / "outils.db")

    assert "Noté sous le numéro 1" in attentes.noter_attente.invoke({"texte": "Créer le compte", "des_le": "2027-01-04"})
    assert "[1] Créer le compte" in attentes.voir_attentes.invoke({})
    assert attentes.cloturer_attente.invoke({"numero": 1}) == "Attente 1 fermée."
    assert attentes.cloturer_attente.invoke({"numero": 1}).startswith("Refusé")
    assert attentes.noter_attente.invoke({"texte": "x", "des_le": "demain"}).startswith("Refusé")


@pytest.mark.parametrize("url", ["http://exemple.fr", "https://127.0.0.1/x", "https://localhost/x", "https://nas.local/",
                                 "https://exemple.fr/?d=secret", "https://exemple.fr/#x", "https://[", "https://[::1]/",
                                 "https://exemple.fr/" + "a" * 200])
def test_une_adresse_locale_non_chiffree_ou_a_parametres_n_est_ni_notee_ni_interrogee(c, url):
    with pytest.raises(attentes.AttenteRefusee):
        attentes.ajouter(c, "Créer le compte", "2027-01-04", J, url=url)
    assert attentes.repond(reseau(200), url) is False


def test_une_adresse_publique_en_https_est_acceptee():
    assert attentes.verifiable("https://api.apprentissage.beta.gouv.fr/api/healthcheck")

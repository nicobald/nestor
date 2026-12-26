"""Tests de lieux.py : faux Nominatim, base temporaire, aucune pause.

Lancer : uv run --with pytest python -m pytest tests/
"""

import httpx
import pytest

import lieux

JOUR = "2026-12-26"
NICE, PARIS, ANTIBES = (43.70, 7.27), (48.86, 2.35), (43.58, 7.12)
CARNET = {"Nice, France": NICE, "Paris, France": PARIS, "Antibes, France": ANTIBES}


@pytest.fixture
def c(tmp_path):
    return lieux.db(tmp_path / "test.db")


class FauxNominatim:
    def __init__(self, carnet=CARNET, panne=False):
        self.carnet, self.panne, self.demandes = carnet, panne, []
        self.client = httpx.Client(transport=httpx.MockTransport(self.repondre))

    def repondre(self, requete: httpx.Request) -> httpx.Response:
        lieu = requete.url.params["q"]
        self.demandes.append(lieu)
        if self.panne:
            return httpx.Response(503)
        point = self.carnet.get(lieu)
        return httpx.Response(200, json=[{"lat": str(point[0]), "lon": str(point[1])}] if point else [])


def test_la_distance_nice_paris_fait_environ_690_km():
    assert 670 < lieux.distance_km(NICE, PARIS) < 700


def test_un_lieu_est_cherche_une_seule_fois_puis_lu_dans_la_base(c):
    reseau = FauxNominatim()

    premier = lieux.coordonnees(c, "Nice, France", reseau.client, JOUR, pause=0)
    second = lieux.coordonnees(c, "Nice, France", reseau.client, JOUR, pause=0)

    assert premier == second == NICE and reseau.demandes == ["Nice, France"]


def test_un_lieu_introuvable_est_retenu_pour_ne_pas_le_rechercher(c):
    reseau = FauxNominatim()

    assert lieux.coordonnees(c, "Nulle-Part", reseau.client, JOUR, pause=0) is None
    assert lieux.coordonnees(c, "Nulle-Part", reseau.client, JOUR, pause=0) is None
    assert reseau.demandes == ["Nulle-Part"]


def test_une_panne_n_est_pas_retenue_comme_une_reponse(c):
    assert lieux.coordonnees(c, "Nice, France", FauxNominatim(panne=True).client, JOUR, pause=0) is None

    assert lieux.coordonnees(c, "Nice, France", FauxNominatim().client, JOUR, pause=0) == NICE


def test_le_campus_le_plus_proche_d_antibes_est_nice(c):
    campus = [{"nom": "42 Paris", "ville": "Paris", "pays": "France"}, {"nom": "42 Nice", "ville": "Nice", "pays": "France"}]
    points = lieux.points_des_campus(c, campus, FauxNominatim().client, JOUR, pause=0)

    nom, km = lieux.campus_proche(ANTIBES, points)

    assert nom == "42 Nice" and 15 < km < 25


def test_un_campus_introuvable_est_laisse_de_cote(c):
    campus = [{"nom": "42 Atlantide", "ville": "Atlantide", "pays": "Mer"}, {"nom": "42 Nice", "ville": "Nice", "pays": "France"}]

    assert [nom for nom, _ in lieux.points_des_campus(c, campus, FauxNominatim().client, JOUR, pause=0)] == ["42 Nice"]


def test_sans_campus_il_n_y_a_pas_de_campus_proche():
    assert lieux.campus_proche(NICE, []) is None


@pytest.mark.parametrize("lieu", ["", " , ", "Anywhere in France", "bundesweit, , Germany", "Remote, Switzerland", "Full remote"])
def test_un_lieu_sans_ville_est_reconnu(lieu):
    assert lieux.sans_ville(lieu)


@pytest.mark.parametrize("lieu", ["Puteaux, IDF, France", "Berlin", "Madrid, Spain"])
def test_un_lieu_avec_ville_n_est_pas_sans_ville(lieu):
    assert not lieux.sans_ville(lieu)


def test_seuls_les_campus_ouverts_sont_charges(tmp_path):
    fichier = tmp_path / "campus.toml"
    fichier.write_text('[[campus]]\nnom = "42 Nice"\nville = "Nice"\npays = "France"\nstatut = "ouvert"\n'
                       '[[campus]]\nnom = "42 Mars"\nville = "Mars"\npays = "Espace"\nstatut = "annoncé"\n', encoding="utf-8")

    assert [c["nom"] for c in lieux.charger_campus(fichier)] == ["42 Nice"]


def test_un_campus_ouvert_incomplet_est_refuse(tmp_path):
    fichier = tmp_path / "campus.toml"
    fichier.write_text('[[campus]]\nnom = "42 Nice"\nstatut = "ouvert"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="il manque"):
        lieux.charger_campus(fichier)

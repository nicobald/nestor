"""À quelle distance d'un campus 42 se trouve une offre ?

Les jours d'école se font sur un campus 42 (n'importe lequel) : une offre n'est utile que
si son lieu en est proche, ou si elle est en télétravail.

    campus42.toml ──> villes des campus ouverts
    lieu d'une offre ──> coordonnées (Nominatim, le service de recherche d'OpenStreetMap)
                     ──> campus le plus proche et distance à vol d'oiseau

Nominatim est gratuit mais demande au plus une requête par seconde : chaque lieu n'est
cherché qu'une fois, puis gardé dans la table `lieux` de la base.

    uv run python lieux.py "Sophia Antipolis, France"
"""

import math
import sqlite3
import sys
import time
import tomllib
from pathlib import Path

import httpx

from couts import CHEMIN_DB

FICHIER_CAMPUS = Path(__file__).parent / "campus42.toml"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
PAUSE = 1.1                     # secondes entre deux recherches (règle d'usage de Nominatim)
RAYON_KM = 60                   # « proche d'un campus » : faisable en transport pour les jours d'école
RAYON_TERRE_KM = 6371.0
# Lieux qui ne désignent pas une ville : le poste se fait d'où on veut dans le pays.
SANS_VILLE = ("anywhere", "remote", "bundesweit", "télétravail", "teletravail", "full remote", "nationwide")


def db(chemin: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(chemin or CHEMIN_DB, isolation_level=None)
    c.execute("CREATE TABLE IF NOT EXISTS lieux (texte TEXT PRIMARY KEY, lat REAL, lon REAL, cherche_le TEXT NOT NULL)")
    return c


def db_dans(c: sqlite3.Connection) -> sqlite3.Connection:
    """Crée la table `lieux` dans une base déjà ouverte (celle des offres) et la rend."""
    c.execute("CREATE TABLE IF NOT EXISTS lieux (texte TEXT PRIMARY KEY, lat REAL, lon REAL, cherche_le TEXT NOT NULL)")
    return c


def charger_campus(fichier: Path | None = None) -> list[dict]:
    """Les campus ouverts de campus42.toml."""
    campus = tomllib.loads((fichier or FICHIER_CAMPUS).read_text(encoding="utf-8")).get("campus", [])
    ouverts = [c for c in campus if c.get("statut") == "ouvert"]
    for c in ouverts:
        if not c.get("nom") or not c.get("ville") or not c.get("pays"):
            raise ValueError(f"campus42.toml : il manque nom, ville ou pays dans {c}")
    return ouverts


def sans_ville(lieu: str) -> bool:
    """Vrai si le lieu ne nomme pas une ville (télétravail, « partout en France », vide)."""
    bas = lieu.lower()
    return not bas.strip(" ,") or any(mot in bas for mot in SANS_VILLE)


def coordonnees(c: sqlite3.Connection, lieu: str, client: httpx.Client, jour: str, pause: float = PAUSE) -> tuple[float, float] | None:
    """(latitude, longitude) d'un lieu, ou None s'il est introuvable. Réponse gardée en base, même négative."""
    connu = c.execute("SELECT lat, lon FROM lieux WHERE texte = ?", (lieu,)).fetchone()
    if connu:
        return None if connu[0] is None else (connu[0], connu[1])
    time.sleep(pause)
    try:
        reponse = client.get(NOMINATIM, params={"q": lieu, "format": "json", "limit": 1}, timeout=30.0)
        reponse.raise_for_status()
        trouves = reponse.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"⚠️ Lieu « {lieu} » : recherche impossible ({type(e).__name__}), on réessaiera.", file=sys.stderr)
        return None                                 # pas gardé en base : la panne n'est pas une réponse
    point = (float(trouves[0]["lat"]), float(trouves[0]["lon"])) if trouves else None
    c.execute("INSERT OR REPLACE INTO lieux (texte, lat, lon, cherche_le) VALUES (?, ?, ?, ?)",
              (lieu, point[0] if point else None, point[1] if point else None, jour))
    return point


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance à vol d'oiseau entre deux points (formule de haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * RAYON_TERRE_KM * math.asin(math.sqrt(h))


def points_des_campus(c: sqlite3.Connection, campus: list[dict], client: httpx.Client, jour: str, pause: float = PAUSE) -> list[tuple[str, tuple[float, float]]]:
    """(nom du campus, ses coordonnées) pour chaque campus qu'on sait situer."""
    points = []
    for campus_ in campus:
        point = coordonnees(c, f"{campus_['ville']}, {campus_['pays']}", client, jour, pause)
        if point:
            points.append((campus_["nom"], point))
    return points


def campus_proche(point: tuple[float, float], points: list[tuple[str, tuple[float, float]]]) -> tuple[str, int] | None:
    """Le campus le plus proche d'un point et sa distance en km (None s'il n'y a aucun campus)."""
    if not points:
        return None
    nom, lieu = min(points, key=lambda campus: distance_km(point, campus[1]))
    return nom, round(distance_km(point, lieu))


def main(args: list[str]) -> None:
    from datetime import date

    if len(args) != 1:
        raise SystemExit(__doc__)
    jour, c = date.today().isoformat(), db()
    with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}) as client:
        point = coordonnees(c, args[0], client, jour)
        if not point:
            raise SystemExit(f"Lieu « {args[0]} » introuvable.")
        proche = campus_proche(point, points_des_campus(c, charger_campus(), client, jour))
    print(f"{args[0]} : {proche[0]} à {proche[1]} km" if proche else "Aucun campus connu.")


if __name__ == "__main__":
    main(sys.argv[1:])

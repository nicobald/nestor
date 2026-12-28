"""Lecteur des sites carrières « classiques » : un plan du site (sitemap) et une page par offre.

Pour les employeurs qui n'ont pas d'API publique (Amadeus, Arm à Sophia Antipolis, les offres du
gouvernement de Monaco). Le plan du site donne l'adresse de chaque offre ; on n'ouvre que les pages
jamais vues dont l'adresse laisse penser que le poste peut convenir, puis on lit la fiche que la
page porte pour les moteurs de recherche (JSON-LD « JobPosting »), sinon le texte de la page.

Déclaration dans sources.toml :

    [[sites]]
    nom = "Amadeus"
    sitemap = "https://amadeus.wd502.myworkdayjobs.com/jobs/siteMap.xml"
    filtre = "/job/(Nice|Sophia|Villeneuve)"   # facultatif : ne garder que ces adresses
    mots = "informati|reseau|cyber"            # facultatif : remplace le tri habituel par intitulé
    sauf = "confirme|responsable"              # facultatif : adresses à écarter quand même
    lieu = "Monaco"                            # facultatif : lieu quand la page ne le dit pas
    pause = 5                                  # secondes entre deux pages (Workday bloque vite)

Et pour les sites d'annonces qui publient un flux RSS (swissdevjobs.ch, ictjobs.ch) :

    [[flux]]
    nom = "swissdevjobs"
    rss = "https://swissdevjobs.ch/rss"
    villes = ["Zürich", "Lausanne", "Genève"]   # le flux ne donne pas la ville : on la cherche dans le titre puis le texte
    pages = true                                # le flux ne donne que le titre : lire la page de chaque offre retenue

    uv run python sites.py        ce que chaque site et chaque flux donnerait, sans rien enregistrer
"""

import json
import re
import sqlite3
import sys
import time
import tomllib
import urllib.parse
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

import collecte

PAGES_PAR_PASSAGE = 25          # on n'ouvre pas plus de pages par site et par jour : politesse, et ça suffit
PAUSE = 2.0
TEXTE_MIN = 200                 # en dessous, la description de la fiche est vide ou cassée : on lit la page
TEXTE_MAX = 8000
ADRESSE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)
FICHE = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
HORS_TEXTE = re.compile(r"<(script|style|nav|header|footer)\b.*?</\1>", re.S | re.I)


def charger_sites(fichier: Path | None = None) -> list[dict]:
    sites = tomllib.loads((fichier or collecte.FICHIER_SOURCES).read_text(encoding="utf-8")).get("sites", [])
    for s in sites:
        if not s.get("nom") or not str(s.get("sitemap", "")).startswith("https://"):
            raise ValueError(f"sources.toml : site invalide {s} (nom et sitemap en https obligatoires)")
        for cle in ("filtre", "mots", "sauf"):
            if s.get(cle):
                re.compile(s[cle])          # une expression fausse doit se voir au chargement, pas au matin
    return sites


def _lire(client: httpx.Client, url: str) -> str:
    try:
        reponse = client.get(url, timeout=30)
    except httpx.HTTPError as e:
        raise collecte.SourceEnPanne(f"{type(e).__name__} sur {url}") from None
    if reponse.status_code != 200:
        raise collecte.SourceEnPanne(f"HTTP {reponse.status_code} sur {url}")
    return reponse.text


def en_mots(adresse: str) -> str:
    """La fin de l'adresse, lisible : « /job/Nice/Internship---Security-engineer_R123 » → « Internship Security engineer R123 »."""
    morceaux = [urllib.parse.unquote(m) for m in urllib.parse.urlsplit(adresse).path.split("/") if m]
    # certains sites terminent l'adresse par un numéro (« /job/Monaco-IT-Support/1379894157/ ») : on remonte au texte
    fin = next((m for m in reversed(morceaux) if re.search(r"[^\W\d_]{3}", m)), "")
    return re.sub(r"[-_+%\d]*[-_+]+", " ", fin).strip()


def lieu_de(adresse: str, site: dict) -> str:
    """Où chercher la ville : tout le chemin de l'adresse, et le lieu déclaré pour le site."""
    chemin = urllib.parse.unquote(urllib.parse.urlsplit(adresse).path)
    return f"{re.sub(r'[-_/+]+', ' ', chemin)} {site.get('lieu', '')}"


def convient(adresse: str, site: dict) -> bool:
    """D'après l'adresse seule : faut-il ouvrir la page ?"""
    if site.get("filtre") and not re.search(site["filtre"], adresse, re.I):
        return False
    if site.get("sauf") and re.search(site["sauf"], adresse, re.I):
        return False
    if site.get("mots"):
        return bool(re.search(site["mots"], adresse, re.I)) and not collecte.EXCLUSION.search(en_mots(adresse))
    return collecte.retenue(en_mots(adresse), lieu_de(adresse, site))


def fiche_de(page: str) -> dict:
    """La fiche « JobPosting » de la page, ou un dictionnaire vide."""
    for brut in FICHE.findall(page):
        try:
            donnees = json.loads(brut)
        except ValueError:
            continue
        if not isinstance(donnees, (list, dict)):
            continue
        candidats = donnees if isinstance(donnees, list) else donnees.get("@graph", [donnees])
        for d in candidats if isinstance(candidats, list) else []:
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                return d
    return {}


def _lieu(fiche: dict) -> str:
    lieu = fiche.get("jobLocation")
    lieu = lieu[0] if isinstance(lieu, list) and lieu else lieu
    if isinstance(lieu, str):
        return lieu
    adresse = lieu.get("address") if isinstance(lieu, dict) else None
    if isinstance(adresse, str):
        return adresse
    if not isinstance(adresse, dict):
        return ""
    pays = adresse.get("addressCountry")
    pays = pays.get("name", "") if isinstance(pays, dict) else pays
    return ", ".join(x for x in (adresse.get("addressLocality"), adresse.get("addressRegion"), pays)
                     if isinstance(x, str) and x)


def _ville_du_filtre(adresse: str, site: dict) -> str:
    """La ville que le filtre du site a reconnue dans l'adresse : « /job/(Valbonne|Nice) » → « Valbonne »."""
    trouve = re.search(site["filtre"], urllib.parse.unquote(adresse), re.I) if site.get("filtre") else None
    return (trouve.group(1) or "").strip("-/ ") if trouve and trouve.groups() else ""


def en_offre(page: str, adresse: str, site: dict) -> dict | None:
    """L'offre lue dans une page ; None si la page n'a ni fiche ni titre."""
    fiche = fiche_de(page)
    titre = (fiche.get("title") if isinstance(fiche.get("title"), str) else "") or (re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I) or [None, ""])[1]
    titre = collecte.en_texte(titre).strip()
    if not titre:
        return None
    texte = collecte.en_texte(fiche.get("description") if isinstance(fiche.get("description"), str) else "")
    if len(texte) < TEXTE_MIN:
        texte = collecte.en_texte(HORS_TEXTE.sub(" ", page))
    employeur = fiche.get("hiringOrganization") or {}
    contrat = fiche.get("employmentType") or ""
    return {"url": adresse, "intitule": titre, "texte": texte[:TEXTE_MAX],
            "entreprise": (employeur.get("name") if isinstance(employeur, dict) else "") or site["nom"],
            "lieu": _lieu(fiche) or site.get("lieu", "") or _ville_du_filtre(adresse, site),
            "contrat": ", ".join(contrat) if isinstance(contrat, list) else str(contrat),
            "publie_le": str(fiche.get("datePosted") or "")[:10], "a_distance": fiche.get("jobLocationType") == "TELECOMMUTE"}


def lire_site(client: httpx.Client, site: dict, connues: set[str], pause: float | None = None) -> tuple[int, list[dict]]:
    """Rend (nombre d'adresses du plan, offres nouvelles lues). Une page illisible est sautée, pas fatale."""
    adresses = list(dict.fromkeys(ADRESSE.findall(_lire(client, site["sitemap"]))))
    a_ouvrir = [a for a in adresses if a not in connues and convient(a, site)][:PAGES_PAR_PASSAGE]
    offres = []
    for rang, adresse in enumerate(a_ouvrir):
        if rang:
            time.sleep(site.get("pause", PAUSE) if pause is None else pause)
        try:
            offre = en_offre(_lire(client, adresse), adresse, site)
        except collecte.SourceEnPanne as e:
            if "HTTP 429" in str(e):        # le site demande de ralentir : on s'arrête là pour aujourd'hui
                break
            continue
        except Exception as e:              # page au format inattendu : sautée, elle ne doit pas arrêter le matin
            print(f"⚠️ {adresse} : page illisible ({type(e).__name__})", file=sys.stderr)
            continue
        if offre and (site.get("mots") or collecte.retenue(offre["intitule"], offre.get("lieu") or "")):
            offres.append(offre)
    return len(adresses), offres


# --- Flux RSS ----------------------------------------------------------------

ARTICLE = re.compile(r"<item>(.*?)</item>", re.S)
TITRE_ANNONCE = re.compile(r"^(?P<intitule>.*?)\s+@\s+(?P<entreprise>.*?)(?:\s*\[(?P<salaire>[^\]]*)\])?\s*$")


def charger_flux(fichier: Path | None = None) -> list[dict]:
    flux = tomllib.loads((fichier or collecte.FICHIER_SOURCES).read_text(encoding="utf-8")).get("flux", [])
    for f in flux:
        if not f.get("nom") or not str(f.get("rss", "")).startswith("https://"):
            raise ValueError(f"sources.toml : flux invalide {f} (nom et rss en https obligatoires)")
    return flux


def _balise(article: str, nom: str) -> str:
    trouve = re.search(rf"<{nom}[^>]*>(.*?)</{nom}>", article, re.S)
    texte = trouve.group(1).strip() if trouve else ""
    return re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", texte, flags=re.S).strip()


def _jour(date_rss: str) -> str:
    try:
        return parsedate_to_datetime(date_rss).date().isoformat()
    except (TypeError, ValueError):
        return ""


def ville_citee(villes: list[str], *textes: str) -> str:
    """La première ville de la liste citée dans les textes, cherchée d'abord dans le premier (le titre)."""
    for texte in textes:
        for ville in villes:
            if re.search(rf"(?<!\w){re.escape(ville)}(?!\w)", texte, re.I):
                return ville
    return ""


def articles(xml: str, flux: dict) -> list[dict]:
    """Les annonces d'un flux RSS, au format des offres. « Titre @ Entreprise [salaire] » est découpé."""
    offres = []
    for article in ARTICLE.findall(xml):
        titre = _balise(article, "title").replace("&amp;", "&")
        decoupe = TITRE_ANNONCE.match(titre)
        intitule = decoupe["intitule"] if decoupe else titre
        texte = collecte.en_texte(_balise(article, "content:encoded") or _balise(article, "description"))
        if decoupe and decoupe["salaire"]:
            texte = f"Salaire annoncé : {decoupe['salaire']}\n\n{texte}"
        ville = ville_citee(flux.get("villes", []), intitule, texte)
        offres.append({"url": _balise(article, "link").replace("&amp;", "&").split("?utm_")[0], "intitule": intitule,
                       "entreprise": decoupe["entreprise"] if decoupe else flux["nom"],
                       "lieu": f"{ville}, {flux['pays']}" if ville and flux.get("pays") else ville or flux.get("lieu", ""),
                       "contrat": "", "publie_le": _jour(_balise(article, "pubDate")), "a_distance": False,
                       "texte": texte[:TEXTE_MAX]})
    return offres


def lire_flux(client: httpx.Client, flux: dict, connues: set[str], pause: float | None = None) -> tuple[int, list[dict]]:
    """Rend (nombre d'annonces du flux, offres nouvelles retenues). Avec `pages`, la page de chaque offre est lue."""
    toutes = articles(_lire(client, flux["rss"]), flux)
    gardees = [o for o in toutes if o["url"] and o["url"] not in connues and collecte.retenue(o["intitule"])][:PAGES_PAR_PASSAGE]
    if not flux.get("pages"):
        return len(toutes), gardees
    completes = []
    for rang, offre in enumerate(gardees):
        if rang:
            time.sleep(flux.get("pause", PAUSE) if pause is None else pause)
        try:
            lue = en_offre(_lire(client, offre["url"]), offre["url"], {"nom": flux["nom"], "lieu": flux.get("lieu", "")})
        except Exception:                   # page en panne ou illisible : on garde ce que dit le flux
            lue = None
        completes.append({**offre, **{cle: valeur for cle, valeur in (lue or {}).items() if valeur}} if lue else offre)
    return len(toutes), completes


def collecter_flux(c: sqlite3.Connection, flux: list[dict], client: httpx.Client, jour: str, pause: float | None = None) -> list[dict]:
    return _passer(c, [(f"flux:{f['nom']}", f, lire_flux) for f in flux], client, jour, pause)


def collecter(c: sqlite3.Connection, sites: list[dict], client: httpx.Client, jour: str, pause: float | None = None) -> list[dict]:
    """Même bilan que collecte.collecter : une ligne par site, une panne n'arrête pas les autres."""
    return _passer(c, [(f"site:{s['nom']}", s, lire_site) for s in sites], client, jour, pause)


def _passer(c: sqlite3.Connection, sources: list[tuple], client: httpx.Client, jour: str, pause: float | None) -> list[dict]:
    bilan = []
    for source, reglage, lecteur in sources:
        connues = {url for (url,) in c.execute("SELECT url FROM offres WHERE source = ?", (source,))}
        try:
            publiees, gardees = lecteur(client, reglage, connues, pause)
            bilan.append({"source": source, "publiees": publiees, "retenues": len(gardees),
                          "nouvelles": collecte.enregistrer(c, source, gardees, jour), "erreur": ""})
        except Exception as erreur:         # panne réseau ou contenu inattendu : signalé, les autres continuent
            bilan.append({"source": source, "publiees": 0, "retenues": 0, "nouvelles": 0,
                          "erreur": f"{type(erreur).__name__} : {erreur}"})
    return bilan


if __name__ == "__main__":
    with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}, follow_redirects=True) as reseau:
        for un_site, lecteur in [(x, lire_site) for x in charger_sites()] + [(x, lire_flux) for x in charger_flux()]:
            try:
                total, lues = lecteur(reseau, un_site, set())
            except collecte.SourceEnPanne as panne:
                print(f"❌ {un_site['nom']} : {panne}")
                continue
            print(f"{un_site['nom']} : {total} adresses, {len(lues)} offres retenues")
            for o in lues:
                print(f"   {o['publie_le'] or '?':10} {o['intitule'][:70]} · {o['lieu']} · {len(o['texte'])} car.")

"""Sous-agent alternance, étape 3 : la collecte des offres, sans IA.

    sources.toml ──> API publiques (SmartRecruiters, Greenhouse, Ashby)
                 ──> filtre sur l'intitulé (domaine ET niveau, par mots-clés)
                 ──> table `offres` de la base ; une offre déjà vue n'est pas reprise
    puis offres.py fait la fiche et la note des nouvelles (appels Haiku, payants).

    uv run python collecte.py sources     chaque source répond-elle ? combien d'offres ?
    uv run python collecte.py collecter   ramène les nouvelles offres (gratuit)
    uv run python collecte.py noter [N]   fiche et note de N offres pas encore notées (10 par défaut)
    uv run python collecte.py liste       les offres notées, de la meilleure à la moins bonne
    uv run python collecte.py renoter     refait la note de toutes les offres déjà notées, sans refaire leur fiche
    uv run python collecte.py matin       tout d'un coup : collecte, lieux, notes, envoi Telegram du jour
    uv run python collecte.py matin --sans-envoi     pareil, mais affiche au lieu d'envoyer
    uv run python collecte.py installer   le minuteur systemd qui lance « matin » chaque jour

Seules les offres proches d'un campus 42 (lieux.py), ou sans ville précise, sont notées et envoyées.
"""

import html
import json
import re
import sqlite3
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import httpx

import lieux
from couts import CHEMIN_DB

FICHIER_SOURCES = Path(__file__).parent / "sources.toml"
DELAI = 30.0
PAGE_SMARTRECRUITERS = 100
MAX_PAR_SOURCE = 3000           # garde-fou : on ne parcourt pas un catalogue sans fin
NOTER_PAR_DEFAUT = 10
NOTER_PAR_MATIN = 40            # plafond de dépense du matin : environ 0,01 € par offre
ENVOIS_PAR_MATIN = 5            # « mieux postuler à moins d'offres »
NOTE_MIN_ENVOI = 60
HEURE_DU_MATIN = "*-*-* 09:30"

# Ordre d'envoi du matin (25/12/2026) : les alternances et les CDI d'abord, les stages
# en dernier ; à contrat égal, la note, relevée d'un bonus pour les places qui paient bien et pour le
# télétravail complet.
RANG_CONTRAT = {"alternance": 0, "CDI": 0, "stage": 2}      # tout le reste : rang 1
# Depuis le 27/12/2026 : Monaco d'abord, puis le secteur de Nice, puis le reste ;
# et les stages réservés à une dernière année d'études tout à la fin, quels que soient leur lieu et leur note.
CAMPUS_PRIORITAIRE = "42 Nice"
MONACO = re.compile(r"monaco|monte.carlo", re.I)
FIN_D_ETUDES = re.compile(r"fin d.[ée]tudes|end.of.stud|\bPFE\b|derni[èe]re année|final.year|last.year|master 2|\bM2\b", re.I)
BONUS_LIEU = BONUS_TELETRAVAIL = 10
# Capitales, Suisse, Luxembourg : le campus 42 le plus proche suffit à les reconnaître.
CAMPUS_VALORISES = {"42 Paris", "42 Luxembourg", "42 Lausanne", "42 Zürich", "42 Berlin", "42 Madrid", "42 Brussels",
                    "42 Vienna", "42 Roma", "42 Lisboa", "42 Prague", "42 Warsaw", "Codam", "42 Tokyo",
                    "42 Singapore", "42 Abu Dhabi"}
# Monaco n'a pas de campus (le plus proche est 42 Nice) ; les autres mots rattrapent un lieu mal situé.
LIEUX_VALORISES = re.compile(r"monaco|suisse|switzerland|schweiz|gen[èe]ve|geneva|luxemb", re.I)
UNITE = "nestor-offres"

# Une offre est gardée si son intitulé contient un mot de DOMAINE et un mot de NIVEAU,
# et aucun mot d'EXCLUSION. C'est volontairement large : le tri fin est fait par offres.py.
DOMAINE = re.compile(
    r"cyber|s[ée]curit|security|\bsoc\b|pentest|\bgrc\b|\biam\b|devsecops|secops|\bcert\b|csirt|forensi"
    r"|\bia\b|\bai\b|intelligence artificielle|artificial intelligence|\bllm|genai|gen ai|machine learning"
    r"|\bml\b|mlops|agentic|agentique|data scien", re.I)
NIVEAU = re.compile(
    r"alternan|apprenti|stage\b|stagiaire|\bintern\b|internship|working student|werkstudent|trainee"
    r"|junior|graduate|d[ée]butant|entry.level", re.I)
EXCLUSION = re.compile(r"senior|\blead\b|\bhead\b|principal|\bstaff\b|director|directeur|manager|expert", re.I)
# Autour de Nice et de Monaco, tout poste informatique est gardé, même hors cyber et IA, même sans mot de niveau.
SECTEUR = re.compile(r"\bnice\b|monaco|monte.carlo|sophia|antipolis|valbonne|\bbiot\b|antibes|cannes|mougins|grasse"
                     r"|menton|cagnes|villeneuve.loubet|alpes.maritimes|saint.laurent.du.var|carros", re.I)
# … sauf les postes qui demandent d'avoir déjà mené des projets (vu le 27/12/2026 : architectes, chefs de projet).
CONFIRME = re.compile(r"architect|chef.{0,8}de projet|project manager|confirm|exp[ée]riment|experienced|responsable", re.I)
# … ni les métiers de vente et de recrutement dont l'intitulé cite l'informatique (vu le 27/12/2026).
HORS_METIER = re.compile(r"commercial|\bsales\b|business develop|ing[ée]nieur.{0,3}d.affaires|recrut|recruit|marketing|account", re.I)
INFORMATIQUE = re.compile(
    r"informati|d[ée]velopp|developer|software|logiciel|r[ée]seau|network|syst[èe]m|devops|cloud|\bdata\b"
    r"|\bit\b|technicien support|support technique|helpdesk|\bweb\b|python|full.?stack|back.?end|front.?end"
    r"|administrat(eur|rice) (syst|r[ée]s|base)|\bsysadmin\b|infrastructure", re.I)
# Noms de divisions qui contiennent un mot du domaine sans que le poste en relève (vu chez Sopra Steria).
FAUX_AMIS = re.compile(r"d[ée]fense\s*(&|et)\s*s[ée]curit[ée]", re.I)
EN_PARALLELE = 4                # offres notées en même temps (la note prend 4 appels par offre)


class SourceEnPanne(RuntimeError):
    """Une source n'a pas répondu comme prévu (le message dit laquelle et pourquoi)."""


def retenue(intitule: str, lieu: str = "") -> bool:
    intitule = FAUX_AMIS.sub(" ", intitule)
    if EXCLUSION.search(intitule):
        return False
    if DOMAINE.search(intitule) and NIVEAU.search(intitule):
        return True
    if not (lieu and SECTEUR.search(lieu)) or CONFIRME.search(intitule) or HORS_METIER.search(intitule):
        return False
    return bool(INFORMATIQUE.search(intitule) or DOMAINE.search(intitule))


class _Texte(HTMLParser):
    BLOCS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__()
        self.morceaux: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCS:
            self.morceaux.append("\n- " if tag == "li" else "\n")

    def handle_data(self, data):
        self.morceaux.append(data)


def en_texte(source_html: str) -> str:
    """HTML (parfois échappé deux fois) → texte lisible, listes gardées."""
    lecteur = _Texte()
    lecteur.feed(html.unescape(source_html or ""))
    texte = "".join(lecteur.morceaux).replace("\xa0", " ")
    lignes = [re.sub(r"[ \t]+", " ", ligne).strip() for ligne in texte.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lignes)).strip()


def _json(client: httpx.Client, url: str, **params) -> dict:
    try:
        reponse = client.get(url, params=params or None, timeout=DELAI)
        reponse.raise_for_status()
        return reponse.json()
    except (httpx.HTTPError, ValueError) as e:
        raise SourceEnPanne(f"{url} : {type(e).__name__} {e}") from e


# Chaque lecteur rend (nombre d'offres publiées, offres retenues). Une offre retenue est un dict :
# url, entreprise, intitule, lieu, contrat, publie_le, texte.

def smartrecruiters(client: httpx.Client, ident: str) -> tuple[int, list[dict]]:
    base = f"https://api.smartrecruiters.com/v1/companies/{ident}/postings"
    total, gardees, debut = 0, [], 0
    while debut < MAX_PAR_SOURCE:
        page = _json(client, base, limit=PAGE_SMARTRECRUITERS, offset=debut)
        total = page.get("totalFound", 0)
        annonces = page.get("content", [])
        for annonce in annonces:
            if not retenue(annonce.get("name", ""), annonce.get("location", {}).get("fullLocation", "")):
                continue
            detail = _json(client, f"{base}/{annonce['id']}")
            sections = detail.get("jobAd", {}).get("sections", {})
            gardees.append({
                "url": detail.get("postingUrl") or annonce.get("ref", ""),
                "entreprise": annonce.get("company", {}).get("name", ident),
                "intitule": annonce["name"],
                "lieu": annonce.get("location", {}).get("fullLocation", ""),
                "contrat": annonce.get("typeOfEmployment", {}).get("label", ""),
                "publie_le": annonce.get("releasedDate", "")[:10],
                # Le champ « remote » de SmartRecruiters n'est pas fiable (coché sur des postes sur site
                # chez Wavestone et Sopra Steria) : pour cette source, seule la fiche dira si c'est à distance.
                "a_distance": False,
                "texte": "\n\n".join(en_texte(s.get("text", "")) for s in sections.values() if s.get("text")),
            })
        debut += PAGE_SMARTRECRUITERS
        if not annonces or debut >= total:
            break
    return total, gardees


def greenhouse(client: httpx.Client, ident: str) -> tuple[int, list[dict]]:
    annonces = _json(client, f"https://boards-api.greenhouse.io/v1/boards/{ident}/jobs", content="true").get("jobs", [])
    return len(annonces), [{
        "url": a.get("absolute_url", ""),
        "entreprise": a.get("company_name") or ident,
        "intitule": a["title"],
        "lieu": (a.get("location") or {}).get("name", ""),
        "contrat": "",
        "publie_le": (a.get("first_published") or a.get("updated_at") or "")[:10],
        "a_distance": "remote" in (a.get("location") or {}).get("name", "").lower(),
        "texte": en_texte(a.get("content", "")),
    } for a in annonces if retenue(a.get("title", ""), (a.get("location") or {}).get("name", ""))]


def ashby(client: httpx.Client, ident: str) -> tuple[int, list[dict]]:
    annonces = [a for a in _json(client, f"https://api.ashbyhq.com/posting-api/job-board/{ident}").get("jobs", [])
                if a.get("isListed", True)]
    return len(annonces), [{
        "url": a.get("jobUrl", ""),
        "entreprise": ident.capitalize(),
        "intitule": a["title"],
        "lieu": a.get("location", ""),
        "contrat": a.get("employmentType", ""),
        "publie_le": (a.get("publishedAt") or "")[:10],
        "a_distance": a.get("workplaceType") == "Remote",
        "texte": a.get("descriptionPlain") or en_texte(a.get("descriptionHtml", "")),
    } for a in annonces if retenue(a.get("title", ""), str(a.get("location") or ""))]


def lever(client: httpx.Client, ident: str) -> tuple[int, list[dict]]:
    """https://api.lever.co/v0/postings/{entreprise}?mode=json : la liste complète, texte compris."""
    annonces = _json(client, f"https://api.lever.co/v0/postings/{ident}?mode=json")
    annonces = annonces if isinstance(annonces, list) else []
    def texte(a: dict) -> str:
        listes = "\n\n".join(f"{l.get('text', '')}\n{en_texte(l.get('content', ''))}" for l in a.get("lists", []))
        return "\n\n".join(x for x in (a.get("descriptionPlain", ""), listes, a.get("additionalPlain", "")) if x.strip())
    return len(annonces), [{
        "url": a.get("hostedUrl", ""),
        "entreprise": ident.capitalize(),
        "intitule": a["text"],
        "lieu": (a.get("categories") or {}).get("location", ""),
        "contrat": (a.get("categories") or {}).get("commitment", ""),
        "publie_le": date.fromtimestamp(a["createdAt"] / 1000).isoformat() if a.get("createdAt") else "",
        "a_distance": a.get("workplaceType") == "remote",
        "texte": texte(a),
    } for a in annonces if retenue(a.get("text", ""), str((a.get("categories") or {}).get("location") or ""))]


def recruitee(client: httpx.Client, ident: str) -> tuple[int, list[dict]]:
    """https://{entreprise}.recruitee.com/api/offers/ : la liste complète, texte compris."""
    donnees = _json(client, f"https://{ident}.recruitee.com/api/offers/")
    annonces = donnees.get("offers", []) if isinstance(donnees, dict) else []
    return len(annonces), [{
        "url": a.get("careers_url", ""),
        "entreprise": a.get("company_name") or ident.capitalize(),
        "intitule": a["title"],
        "lieu": a.get("location") or a.get("city") or "",
        "contrat": a.get("employment_type_code") or "",
        "publie_le": str(a.get("published_at") or "")[:10],
        "a_distance": bool(a.get("remote")),
        "texte": "\n\n".join(en_texte(a.get(cle) or "") for cle in ("description", "requirements")).strip(),
    } for a in annonces if retenue(a.get("title", ""), str(a.get("location") or a.get("city") or ""))]


LECTEURS = {"smartrecruiters": smartrecruiters, "greenhouse": greenhouse, "ashby": ashby, "lever": lever,
            "recruitee": recruitee}


def charger_sources(fichier: Path | None = None) -> list[dict]:
    entreprises = tomllib.loads((fichier or FICHIER_SOURCES).read_text(encoding="utf-8")).get("entreprises", [])
    for e in entreprises:
        if e.get("ats") not in LECTEURS or not e.get("id"):
            raise ValueError(f"sources.toml : entrée invalide {e} (ats parmi {', '.join(LECTEURS)}, id obligatoire)")
    return entreprises


def db(chemin: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(chemin or CHEMIN_DB, isolation_level=None)
    c.execute("""CREATE TABLE IF NOT EXISTS offres (
        url TEXT PRIMARY KEY, source TEXT NOT NULL, entreprise TEXT NOT NULL, intitule TEXT NOT NULL,
        lieu TEXT, contrat TEXT, publie_le TEXT, texte TEXT NOT NULL, vue_le TEXT NOT NULL,
        note INTEGER, fiable INTEGER, resultat TEXT, notee_le TEXT)""")
    presentes = {ligne[1] for ligne in c.execute("PRAGMA table_info(offres)")}
    for colonne, genre in (("campus", "TEXT"), ("distance_km", "INTEGER"), ("localisee_le", "TEXT"),
                           ("envoyee_le", "TEXT"), ("avis", "INTEGER"), ("a_distance", "INTEGER")):
        if colonne not in presentes:        # colonnes ajoutées après la première version de la table
            c.execute(f"ALTER TABLE offres ADD COLUMN {colonne} {genre}")
    return c


def localiser(c: sqlite3.Connection, points: list, client: httpx.Client, jour: str, pause: float = lieux.PAUSE) -> int:
    """Calcule, pour chaque offre pas encore située, le campus 42 le plus proche. Rend le nombre d'offres situées."""
    situees = 0
    cache = lieux.db_dans(c)
    if not points:                      # campus non situés (panne) : on ne classe rien, on réessaiera demain
        return 0
    for (lieu,) in c.execute("SELECT DISTINCT lieu FROM offres WHERE localisee_le IS NULL").fetchall():
        proche = None
        if not lieux.sans_ville(lieu or ""):
            point = lieux.coordonnees(cache, lieu, client, jour, pause)
            if not point and not cache.execute("SELECT 1 FROM lieux WHERE texte = ?", (lieu,)).fetchone():
                continue                # recherche en panne (rien de gardé en base) : l'offre reste « à situer »
            proche = lieux.campus_proche(point, points) if point else None
        campus, km = proche if proche else (None, None)
        situees += c.execute("UPDATE offres SET campus = ?, distance_km = ?, localisee_le = ? "
                             "WHERE lieu IS ? AND localisee_le IS NULL", (campus, km, jour, lieu)).rowcount
    return situees


# Une offre est « à portée » si elle est près d'un campus, ou si son lieu n'est pas une ville
# (télétravail, « partout en France », lieu introuvable) : dans le doute on la garde.
A_PORTEE = f"(distance_km IS NULL OR distance_km <= {lieux.RAYON_KM} OR a_distance = 1)"


def enregistrer(c: sqlite3.Connection, source: str, offres_lues: list[dict], jour: str) -> int:
    """Ajoute les offres pas encore vues (même adresse = même offre). Rend le nombre de nouvelles."""
    nouvelles = 0
    for o in offres_lues:
        if not o.get("url") or not o.get("texte", "").strip():
            continue                                # inutilisable sans adresse ou sans texte
        nouvelles += c.execute(
            "INSERT OR IGNORE INTO offres (url, source, entreprise, intitule, lieu, contrat, publie_le, texte, vue_le) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (o["url"], source, o["entreprise"], o["intitule"], o.get("lieu", ""), o.get("contrat", ""),
             o.get("publie_le", ""), o["texte"], jour)).rowcount
        # Aussi pour une offre déjà connue : l'information a été ajoutée après la première collecte.
        c.execute("UPDATE offres SET a_distance = ? WHERE url = ?", (int(bool(o.get("a_distance"))), o["url"]))
    return nouvelles


def collecter(c: sqlite3.Connection, entreprises: list[dict], client: httpx.Client, jour: str) -> list[dict]:
    """Passe sur chaque source. Une source en panne n'arrête pas les autres : elle est signalée dans le bilan."""
    bilan = []
    for e in entreprises:
        source = f"{e['ats']}:{e['id']}"
        try:
            publiees, gardees = LECTEURS[e["ats"]](client, e["id"])
            bilan.append({"source": source, "publiees": publiees, "retenues": len(gardees),
                          "nouvelles": enregistrer(c, source, gardees, jour), "erreur": ""})
        except Exception as erreur:     # panne réseau ou réponse inattendue : signalée, les autres sources continuent
            bilan.append({"source": source, "publiees": 0, "retenues": 0, "nouvelles": 0,
                          "erreur": f"{type(erreur).__name__} : {erreur}"})
    return bilan


def a_noter(c: sqlite3.Connection, combien: int) -> list[dict]:
    lignes = c.execute("SELECT url, source, entreprise, intitule, lieu, contrat, publie_le, texte FROM offres "
                       f"WHERE notee_le IS NULL AND localisee_le IS NOT NULL AND {A_PORTEE} "
                       "ORDER BY publie_le DESC, url LIMIT ?", (combien,))
    cles = ("url", "source", "entreprise", "intitule", "lieu", "contrat", "publie_le", "texte")
    return [dict(zip(cles, ligne)) for ligne in lignes]


def noter(c: sqlite3.Connection, offre: dict, resultat: dict, jour: str) -> None:
    c.execute("UPDATE offres SET note = ?, fiable = ?, resultat = ?, notee_le = ? WHERE url = ?",
              (resultat["note"], int(resultat["fiable"]), json.dumps(resultat, ensure_ascii=False), jour, offre["url"]))


def classement(c: sqlite3.Connection) -> list[tuple]:
    return c.execute("SELECT note, fiable, entreprise, intitule, lieu, publie_le, url FROM offres "
                     "WHERE notee_le IS NOT NULL ORDER BY fiable DESC, note DESC, publie_le DESC").fetchall()


def signable(offre: dict, contrat_alternance: str) -> bool:
    """Faux pour une alternance réservée à l'apprentissage quand son contrat à lui est la professionnalisation
    (l'apprentissage s'arrête à 29 ans révolus) : inutile de lui montrer un contrat qu'il ne peut pas signer."""
    fiche = json.loads(offre["resultat"])["fiche"]
    return not (fiche.get("apprentissage_seulement") and "apprentissage" not in contrat_alternance)


def contrat_du_profil() -> str:
    """Le contrat d'alternance qu'il peut signer, d'après son profil ; « apprentissage » si rien n'est dit."""
    import profil as profil_maitre
    try:
        return profil_maitre.charger().get("recherche", {}).get("contrat_alternance", "apprentissage")
    except profil_maitre.ProfilInvalide:
        return "apprentissage"


def a_envoyer(c: sqlite3.Connection, combien: int = ENVOIS_PAR_MATIN, contrat_alternance: str = "apprentissage") -> list[dict]:
    """Les meilleures offres jamais envoyées : note fiable, au-dessus du seuil, à portée d'un campus."""
    lignes = c.execute(
        "SELECT rowid, note, entreprise, intitule, lieu, campus, distance_km, url, resultat, a_distance, publie_le, fiable "
        f"FROM offres WHERE envoyee_le IS NULL AND note >= ? AND {A_PORTEE}", (NOTE_MIN_ENVOI,))
    cles = ("id", "note", "entreprise", "intitule", "lieu", "campus", "distance_km", "url", "resultat", "a_distance", "publie_le", "fiable")
    candidates = [dict(zip(cles, ligne)) for ligne in lignes]
    # Une note peu fiable écarte l'offre, sauf à Monaco : là-bas il veut tout voir (27/12/2026).
    candidates = [o for o in candidates if o["fiable"] or MONACO.search(o["lieu"] or "")]
    for offre in candidates:
        offre["contrat"] = json.loads(offre["resultat"])["fiche"].get("contrat", "")
        offre["atouts"] = atouts(offre)
    candidates = [o for o in candidates if signable(o, contrat_alternance)]
    candidates.sort(key=lambda o: o["publie_le"] or "", reverse=True)       # à égalité, la plus récente
    candidates.sort(key=lambda o: (fin_d_etudes(o), rang_zone(o), RANG_CONTRAT.get(o["contrat"], 1),
                                   -(o["note"] + bonus(o["atouts"]))))
    return candidates[:combien]


def rang_zone(offre: dict) -> int:
    """0 : Monaco. 1 : à portée du campus de Nice. 2 : tout le reste."""
    if MONACO.search(offre.get("lieu") or ""):
        return 0
    proche = offre.get("campus") == CAMPUS_PRIORITAIRE and (offre.get("distance_km") or 0) <= lieux.RAYON_KM
    return 1 if proche and offre.get("distance_km") is not None else 2


def fin_d_etudes(offre: dict) -> bool:
    """Vrai pour un stage réservé à une dernière année d'études, d'après son intitulé ou le diplôme demandé."""
    fiche = json.loads(offre["resultat"])["fiche"] if offre.get("resultat") else {}
    if fiche.get("contrat", offre.get("contrat")) != "stage":
        return False
    return bool(FIN_D_ETUDES.search(f"{offre.get('intitule') or ''} {fiche.get('diplome') or ''}"))


def atouts(offre: dict) -> list[str]:
    """Ce qui fait remonter une offre : une place qui paie bien, le télétravail complet."""
    trouves = [("Monaco", "secteur de Nice")[rang_zone(offre)]] if rang_zone(offre) < 2 else []
    proche = offre.get("campus") in CAMPUS_VALORISES and (offre.get("distance_km") or 0) <= lieux.RAYON_KM
    if proche or LIEUX_VALORISES.search(offre.get("lieu") or ""):
        trouves.append("place qui paie bien")
    fiche = json.loads(offre["resultat"])["fiche"] if offre.get("resultat") else {}
    if offre.get("a_distance") or fiche.get("teletravail_complet"):
        trouves.append("télétravail complet")
    return trouves


def bonus(atouts_: list[str]) -> int:
    return BONUS_LIEU * ("place qui paie bien" in atouts_) + BONUS_TELETRAVAIL * ("télétravail complet" in atouts_)


def message(offre: dict) -> str:
    """Le message Telegram d'une offre : l'essentiel pour décider en dix secondes."""
    resultat = json.loads(offre["resultat"])
    fiche, rapprochement = resultat["fiche"], resultat["rapprochement"]
    ou = (f"{offre['lieu']} · {offre['campus']} à {offre['distance_km']} km" if offre["campus"]
          else f"{offre['lieu'] or 'lieu non précisé'} · sans ville précise")
    lignes = [f"[{offre['note']}/100] {offre['entreprise']}", offre["intitule"], f"📍 {ou}",
              f"📄 {fiche['contrat']}" + (f" · début {fiche['debut']}" if fiche.get("debut") else "")]
    if offre.get("atouts"):
        lignes.append("⭐ " + " · ".join(offre["atouts"]))
    if not offre.get("fiable", True):
        lignes.append("⚠️ note peu fiable : l'offre dit trop peu de choses pour être bien évaluée")
    if resultat["trous"]:
        lignes.append("❓ Il te manque : " + " ; ".join(resultat["trous"][:3]))
    if rapprochement["ecarts"]:
        lignes.append("⚠️ " + " ".join(rapprochement["ecarts"][:2]))
    return "\n".join(lignes + [offre["url"]])


def envoyer_matin(c: sqlite3.Connection, bilan: list[dict], jour: str, sortie) -> int:
    """Envoie le bilan du jour puis une offre par message, avec ses deux boutons. Rend le nombre d'offres envoyées."""
    choisies = a_envoyer(c, contrat_alternance=contrat_du_profil())
    pannes = [b["source"] for b in bilan if b["erreur"]]
    attente = c.execute(f"SELECT count(*) FROM offres WHERE notee_le IS NULL AND {A_PORTEE}").fetchone()[0]
    entete = (f"💼 Offres du jour : {sum(b['nouvelles'] for b in bilan)} nouvelles, {len(choisies)} à regarder."
              + (f"\n{attente} attendent encore leur note." if attente else "")
              + (f"\n⚠️ Sources en panne : {', '.join(pannes)}." if pannes else ""))
    if not choisies and not pannes:
        return 0                            # rien à dire : on ne dérange pas
    sortie(entete + ("\n👍 je la garde pour une candidature · 👎 pas pour moi" if choisies else ""))
    for offre in choisies:
        sortie(message(offre), [[{"text": "👍", "callback_data": f"of+:{offre['id']}"},
                                 {"text": "👎", "callback_data": f"of-:{offre['id']}"}]])
        c.execute("UPDATE offres SET envoyee_le = ? WHERE rowid = ?", (jour, offre["id"]))
    return len(choisies)


def donner_avis(id_offre: int, avis: int) -> None:
    """Appelé par le bot Telegram quand tu appuies sur 👍 (+1) ou 👎 (-1)."""
    db().execute("UPDATE offres SET avis = ? WHERE rowid = ?", (avis, id_offre))


def gardees_sans_dossier(c: sqlite3.Connection) -> list[tuple]:
    """Les offres marquées 👍 dont la candidature n'est pas encore préparée (la table `candidatures` doit exister)."""
    return c.execute("SELECT o.rowid, o.note, o.entreprise, o.intitule FROM offres o "
                     "WHERE o.avis = 1 AND o.rowid NOT IN (SELECT offre FROM candidatures) ORDER BY o.note DESC").fetchall()


def units() -> tuple[str, str]:
    """Le service et le minuteur systemd (utilisateur) du passage quotidien."""
    projet, uv = Path(__file__).resolve().parent, Path.home() / ".local" / "bin" / "uv"
    service = ("# Écrit par collecte.py installer. Ne pas modifier à la main.\n"
               "[Unit]\nDescription=Nestor : offres du jour\n\n"
               f"[Service]\nType=oneshot\nWorkingDirectory={projet}\n"
               f"ExecStart={uv} run python collecte.py matin\nEnvironment=PYTHONUNBUFFERED=1\n")
    minuteur = ("# Écrit par collecte.py installer. Ne pas modifier à la main.\n"
                "[Unit]\nDescription=Offres du jour, chaque matin\n\n"
                f"[Timer]\nOnCalendar={HEURE_DU_MATIN}\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n")
    return service, minuteur


def installer() -> None:
    import subprocess

    dossier = Path.home() / ".config" / "systemd" / "user"
    dossier.mkdir(parents=True, exist_ok=True)
    service, minuteur = units()
    (dossier / f"{UNITE}.service").write_text(service, encoding="utf-8")
    (dossier / f"{UNITE}.timer").write_text(minuteur, encoding="utf-8")
    for commande in (["daemon-reload"], ["enable", "--now", f"{UNITE}.timer"], ["restart", f"{UNITE}.timer"]):
        r = subprocess.run(["systemctl", "--user", *commande], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"❌ systemd refuse : {r.stderr.strip()}")
    print(f"⏰ {UNITE} : installé ({HEURE_DU_MATIN})")


def matin(sans_envoi: bool, jour: str) -> None:
    c = db()
    with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}, follow_redirects=True) as client:
        import sites                    # importé ici : sites.py s'appuie sur ce module
        bilan = (collecter(c, charger_sources(), client, jour) + sites.collecter(c, sites.charger_sites(), client, jour)
                 + sites.collecter_flux(c, sites.charger_flux(), client, jour))
        points = lieux.points_des_campus(lieux.db_dans(c), lieux.charger_campus(), client, jour)
        localiser(c, points, client, jour)
    _afficher_bilan(bilan)
    _noter_les_nouvelles(c, NOTER_PAR_MATIN, jour)
    if sans_envoi:
        sortie = lambda texte, boutons=None: print(f"\n--- message ---\n{texte}")
        avant = c.execute("SELECT rowid FROM offres WHERE envoyee_le IS NULL").fetchall()
    else:
        from telegram_bot import envoyer    # import ici : il lit .env et ouvre ses connexions en se chargeant
        sortie = envoyer
    envoyees = envoyer_matin(c, bilan, jour, sortie)
    if sans_envoi:                          # un essai ne doit pas marquer les offres comme envoyées
        c.executemany("UPDATE offres SET envoyee_le = NULL WHERE rowid = ?", avant)
    else:                                   # puis ce que Nestor attend de toi et ce qu'il a fait de lui-même
        import attentes
        with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}) as client:
            attentes.passage(attentes.db(), date.fromisoformat(jour), client, sortie)
        import suivi                        # enfin les candidatures envoyées : réponses reçues, relances dues
        try:
            suivi.passage_du_jour(sortie, date.fromisoformat(jour))
        except Exception as e:              # le suivi ne doit jamais faire échouer le passage du matin
            print(f"⚠️ suivi des candidatures : {type(e).__name__} : {e}")
    print(f"{envoyees} offre(s) {'affichée(s)' if sans_envoi else 'envoyée(s) sur Telegram'}.")


def _afficher_bilan(bilan: list[dict]) -> None:
    for b in bilan:
        if b["erreur"]:
            print(f"❌ {b['source']} : {b['erreur'][:160]}")
        else:
            print(f"{b['source']:32} {b['publiees']:5} publiées · {b['retenues']:3} retenues · {b['nouvelles']:3} nouvelles")
    print(f"Total : {sum(b['nouvelles'] for b in bilan)} nouvelles offres, "
          f"{sum(1 for b in bilan if b['erreur'])} source(s) en panne sur {len(bilan)}.")


def renoter(c: sqlite3.Connection, evaluer, jour: str) -> int:
    """Refait la note de chaque offre déjà notée à partir de sa fiche rangée : `evaluer(fiche, url)` rend le nouveau
    résultat. L'envoi et l'avis ne bougent pas ; une offre dont la nouvelle note échoue garde l'ancienne."""
    lignes = c.execute("SELECT url, entreprise, intitule, resultat FROM offres WHERE resultat IS NOT NULL").fetchall()

    def une(ligne):
        try:
            return ligne, evaluer(json.loads(ligne[3])["fiche"], ligne[0])
        except Exception as e:          # une offre qui échoue garde sa note et n'arrête pas les autres
            return ligne, e

    with ThreadPoolExecutor(EN_PARALLELE) as fil:
        faites = list(fil.map(une, lignes))
    reussies = 0
    for (url, entreprise, intitule, _), resultat in faites:
        if isinstance(resultat, Exception):
            print(f"❌ {entreprise} · {intitule} : {type(resultat).__name__} : {str(resultat)[:200]}")
            continue
        noter(c, {"url": url}, resultat, jour)
        reussies += 1
    return reussies


def _renoter_tout(c: sqlite3.Connection, jour: str) -> None:
    import offres
    import profil as profil_maitre
    from couts import modele

    p = profil_maitre.charger()
    modele_rapprochement = modele(offres.MODELE, "alternance-rapprochement", max_tokens=4000).with_structured_output(offres.Rapprochement)
    print(f"{renoter(c, lambda fiche, url: offres.evaluer(offres.Fiche(**fiche), p, modele_rapprochement, url), jour)} offre(s) renotée(s).")


def _noter_les_nouvelles(c: sqlite3.Connection, combien: int, jour: str) -> None:
    import offres                       # importés ici : la collecte seule n'a besoin ni du profil ni des modèles
    import profil as profil_maitre
    from couts import modele

    p = profil_maitre.charger()
    modele_fiche = modele(offres.MODELE, "alternance-fiche", max_tokens=4000).with_structured_output(offres.Fiche)
    modele_rapprochement = modele(offres.MODELE, "alternance-rapprochement", max_tokens=4000).with_structured_output(offres.Rapprochement)
    def une(offre: dict):
        entete = {cle: offre[cle] for cle in ("url", "source", "entreprise", "intitule", "lieu", "contrat")}
        try:
            return offre, offres.traiter_texte(entete, offre["texte"], p, modele_fiche, modele_rapprochement, jour)
        except Exception as e:          # une offre qui échoue reste « à noter » et n'arrête pas les autres
            return offre, e

    with ThreadPoolExecutor(EN_PARALLELE) as fil:
        faites = list(fil.map(une, a_noter(c, combien)))
    for offre, resultat in faites:      # l'écriture en base se fait ici, sur un seul fil
        if isinstance(resultat, Exception):
            print(f"❌ {offre['entreprise']} · {offre['intitule']} : {type(resultat).__name__} : {str(resultat)[:200]}")
            continue
        noter(c, offre, resultat, jour)
        print(f"{resultat['note']}/100 {'' if resultat['fiable'] else '(peu fiable) '}· {offre['entreprise']} · "
              f"{offre['intitule']} · {offre['lieu']}")


def main(args: list[str]) -> None:
    commande = args[0] if args else ""
    jour = date.today().isoformat()
    if commande in ("sources", "collecter"):
        try:
            entreprises = charger_sources()
        except (OSError, ValueError) as e:
            raise SystemExit(f"❌ {e}")
        with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}, follow_redirects=True) as client:
            import sites
            base = db(Path(":memory:")) if commande == "sources" else db()   # « sources » : on regarde sans enregistrer
            _afficher_bilan(collecter(base, entreprises, client, jour)
                            + sites.collecter(base, sites.charger_sites(), client, jour)
                            + sites.collecter_flux(base, sites.charger_flux(), client, jour))
    elif commande == "matin":
        try:
            matin("--sans-envoi" in args, jour)
        except (OSError, ValueError) as e:
            raise SystemExit(f"❌ {e}")
    elif commande == "installer":
        installer()
    elif commande == "noter":
        _noter_les_nouvelles(db(), int(args[1]) if len(args) > 1 else NOTER_PAR_DEFAUT, jour)
    elif commande == "renoter":
        _renoter_tout(db(), jour)
    elif commande == "liste":
        for note, fiable, entreprise, intitule, lieu, publie_le, url in classement(db()):
            print(f"{note if note is not None else '?':>3}/100 {'' if fiable else '(peu fiable) '}· {entreprise} · {intitule} · {lieu} · {publie_le}\n        {url}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

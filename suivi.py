"""Le suivi des candidatures envoyées : y a-t-il eu une réponse ? faut-il relancer ?

Une candidature marquée « envoyée » (candidature.py) entre dans le suivi. Chaque matin, Nestor cherche dans ta boîte
mail ce qui est arrivé depuis l'envoi et qui parle de l'entreprise ou de l'offre, le classe (accusé de réception,
entretien, refus) et te le dit une fois. Sans réponse au bout de 7 jours, puis de 14, il te rappelle de relancer et
te propose le texte ; il ne relance jamais à ta place.

    table `suivi`    une ligne par candidature envoyée

    uv run python suivi.py             le tableau
    uv run python suivi.py passage     le passage du matin, affiché au lieu d'être envoyé
"""

import json
import re
import sqlite3
import sys
import unicodedata
from datetime import date

RAPPELS_A = (7, 14)                 # jours après l'envoi : un rappel de relance, puis un second et dernier
EN_ATTENTE, ACCUSE, ENTRETIEN, REFUS, CLASSEE = "en attente", "accusé", "entretien", "refus", "classée"
A_RELANCER = (EN_ATTENTE, ACCUSE)   # un accusé de réception n'est pas une réponse : la relance reste d'actualité
CHOIX = {"entretien": ENTRETIEN, "refus": REFUS, "accusé": ACCUSE, "classée": CLASSEE, "rien": EN_ATTENTE, "relancée": None}
VAGUES = frozenset({"", "monaco", "confidentiel", "anonyme", "entreprise"})       # un nom qui ramènerait toute la boîte
NUMERO_D_OFFRE = re.compile(r"/(\d{6,})")
APERCU_MAX = 300
# L'ordre compte : un refus poli commence souvent comme un accusé de réception.
MOTS = ((REFUS, ("malheureusement", "ne donnerons pas suite", "pas donner suite", "suite favorable", "pas retenu", "n a pas ete retenu",
                 "au regret", "regrettons", "unfortunately", "not moving forward", "not been selected", "other candidates")),
        (ENTRETIEN, ("entretien", "echanger", "disponibilites", "creneau", "rendez vous", "interview", "visio", "vous rencontrer", "call")),
        (ACCUSE, ("bien recu", "accuse de reception", "candidature a ete", "merci pour votre candidature", "merci de votre candidature",
                  "thank you for applying", "received your application", "a bien ete enregistree", "a bien ete prise en compte")))


class SuiviRefuse(ValueError):
    """La demande n'a pas de sens (le message dit pourquoi)."""


def db(c: sqlite3.Connection | None = None) -> sqlite3.Connection:
    if c is None:
        import candidature                  # importé ici : candidature.py charge de quoi fabriquer des PDF
        c = candidature.db()
    c.execute("""CREATE TABLE IF NOT EXISTS suivi (
        offre INTEGER PRIMARY KEY, envoyee_le TEXT NOT NULL, etat TEXT NOT NULL DEFAULT 'en attente', reponse_le TEXT,
        objet TEXT, rappels INTEGER NOT NULL DEFAULT 0, relancee_le TEXT, vus TEXT NOT NULL DEFAULT '[]')""")
    return c


def synchroniser(c: sqlite3.Connection) -> None:
    """Fait entrer dans le suivi les candidatures que tu as marquées « envoyée »."""
    c.execute("INSERT OR IGNORE INTO suivi (offre, envoyee_le) SELECT offre, modifiee_le FROM candidatures WHERE etat = 'envoyée'")


def _lignes(c: sqlite3.Connection, condition: str = "", valeurs: tuple = ()) -> list[dict]:
    colonnes = ("offre", "envoyee_le", "etat", "reponse_le", "objet", "rappels", "relancee_le", "vus", "entreprise", "intitule", "url")
    lignes = c.execute("SELECT s.offre, s.envoyee_le, s.etat, s.reponse_le, s.objet, s.rappels, s.relancee_le, s.vus, o.entreprise, "
                       f"o.intitule, o.url FROM suivi s JOIN offres o ON o.rowid = s.offre {condition} ORDER BY s.envoyee_le, s.offre", valeurs)
    return [dict(zip(colonnes, ligne)) for ligne in lignes]


def ouvertes(c: sqlite3.Connection) -> list[dict]:
    """Les candidatures qui attendent encore une vraie réponse."""
    return _lignes(c, f"WHERE s.etat IN ({', '.join('?' * len(A_RELANCER))})", A_RELANCER)


# --- lire les réponses ---------------------------------------------------------------------

def simple(texte: str) -> str:
    sans_accents = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", sans_accents.casefold()).strip()


def classer(objet: str, apercu: str) -> str:
    """« refus », « entretien », « accusé », ou « autre » : d'après les mots du mail, sans modèle."""
    texte = f" {simple(objet)} {simple(apercu)} "
    return next((classe for classe, mots in MOTS if any(f" {mot} " in texte or f" {mot}" in texte and len(mot) > 6 for mot in mots)), "autre")


def mots_cherches(suivie: dict) -> list[str]:
    """Ce qu'on cherche dans la boîte pour cette candidature : l'entreprise si son nom veut dire quelque chose,
    sinon le numéro de l'offre sur son portail et l'intitulé du poste."""
    entreprise = (suivie["entreprise"] or "").strip()
    if entreprise.casefold() not in VAGUES:
        return [entreprise]
    numero = NUMERO_D_OFFRE.search(suivie["url"] or "")
    return ([numero[1]] if numero else []) + [suivie["intitule"].strip()]


def _de_l_entreprise(mail: dict, suivie: dict) -> bool:
    """L'expéditeur porte-t-il le nom de l'entreprise ? (une lettre d'annonces qui la cite ne compte pas)"""
    expediteur = mail.get("from", {}).get("emailAddress", {})
    nom = simple(suivie["entreprise"]).replace(" ", "")
    return bool(nom) and suivie["entreprise"].casefold() not in VAGUES and nom in simple(f"{expediteur.get('name', '')} {expediteur.get('address', '')}").replace(" ", "")


def reponses(c: sqlite3.Connection, chercher, moi: str = "") -> list[tuple[dict, dict, str]]:
    """Les mails nouveaux qui répondent à une candidature ouverte : (candidature, mail, classe). Chaque mail n'est rendu qu'une fois."""
    trouvees, toutes = [], ouvertes(c)
    for suivie in toutes:
        vus, retenu = set(json.loads(suivie["vus"])), None
        voisines = [simple(a["intitule"]) for a in toutes if a["offre"] != suivie["offre"] and a["entreprise"] == suivie["entreprise"]]
        for mot in mots_cherches(suivie):
            for mail in chercher(mot):
                expediteur = (mail.get("from", {}).get("emailAddress", {}).get("address") or "").casefold()
                if mail["id"] in vus or mail.get("receivedDateTime", "")[:10] < suivie["envoyee_le"] or (moi and expediteur == moi.casefold()):
                    continue
                contenu = simple(f"{mail.get('subject') or ''} {mail.get('bodyPreview') or ''}")
                if simple(suivie["intitule"]) not in contenu and any(voisine and voisine in contenu for voisine in voisines):
                    continue                 # ce mail nomme une autre de tes candidatures chez la même entreprise : il est pour elle
                vus.add(mail["id"])
                classe = classer(mail.get("subject") or "", mail.get("bodyPreview") or "")
                if retenu is None and (classe != "autre" or _de_l_entreprise(mail, suivie)):
                    retenu = (suivie, mail, classe)
        c.execute("UPDATE suivi SET vus = ? WHERE offre = ?", (json.dumps(sorted(vus)), suivie["offre"]))
        if retenu:
            trouvees.append(retenu)
    return trouvees


# --- relancer ------------------------------------------------------------------------------

def _jour(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def a_relancer(c: sqlite3.Connection, jour: date) -> list[tuple[dict, int]]:
    """Les candidatures sans réponse dont un rappel est dû aujourd'hui : (candidature, nombre de jours du palier atteint)."""
    dues = []
    for suivie in ouvertes(c):
        ecoules = (jour - date.fromisoformat(suivie["envoyee_le"])).days
        if suivie["rappels"] < len(RAPPELS_A) and ecoules >= RAPPELS_A[suivie["rappels"]]:
            dues.append((suivie, RAPPELS_A[suivie["rappels"]]))
    return dues


def relance(suivie: dict, signature: str = "") -> str:
    """Le texte d'une relance, à envoyer toi-même (mail du recruteur, LinkedIn, formulaire de contact)."""
    poste = suivie["intitule"].strip()
    return (f"Objet : Candidature au poste de {poste}\n\nBonjour,\n\nJe vous ai adressé ma candidature au poste de {poste} le "
            f"{_jour(suivie['envoyee_le'])}. Ce poste m'intéresse toujours vivement et je reste disponible pour un échange, à la date "
            "qui vous conviendra.\n\nJe vous remercie de l'attention portée à mon dossier.\n\nBien cordialement,"
            + (f"\n{signature}" if signature else ""))


# --- le passage du matin -------------------------------------------------------------------

def _nom(suivie: dict) -> str:
    return f"{suivie['entreprise']} · {suivie['intitule'].strip()}"


def passage(c: sqlite3.Connection, jour: date, chercher, sortie, moi: str = "", signature: str = "") -> int:
    """Synchronise, cherche les réponses, rappelle les relances dues. Rend le nombre de messages envoyés."""
    synchroniser(c)
    envoyes = 0
    try:
        trouvees = reponses(c, chercher, moi)
    except Exception as e:                  # badge Outlook expiré, réseau coupé : on le dit, les rappels partent quand même
        trouvees = []
        sortie(f"⚠️ Suivi des candidatures : je n'ai pas pu lire ta boîte mail ({type(e).__name__}). Si le badge Outlook a expiré : "
               "uv run python outlook.py connexion")
        envoyes += 1
    accuses = [suivie for suivie, _, classe in trouvees if classe == ACCUSE]
    if accuses:                             # un accusé de réception n'appelle rien de ta part : une ligne chacun, un seul message
        sortie("📥 Accusés de réception reçus :\n" + "\n".join(f"• {_nom(suivie)}" for suivie in accuses))
        envoyes += 1
    for suivie, mail, classe in trouvees:
        if classe != "autre":
            c.execute("UPDATE suivi SET etat = ?, reponse_le = ?, objet = ? WHERE offre = ?",
                      (classe, mail.get("receivedDateTime", "")[:10], (mail.get("subject") or "")[:200], suivie["offre"]))
        if classe == ACCUSE:
            continue
        expediteur = mail.get("from", {}).get("emailAddress", {})
        sortie(f"📬 {_nom(suivie)} (envoyée le {_jour(suivie['envoyee_le'])})\n"
               + (f"Réponse classée « {classe} »." if classe != "autre" else "Un mail de l'entreprise, que je ne sais pas classer.")
               + f"\nDe : {expediteur.get('name', '?')} <{expediteur.get('address', '?')}>\nObjet : {mail.get('subject') or '(sans objet)'}\n"
               f"{(mail.get('bodyPreview') or '')[:APERCU_MAX]}\n\nSi je me trompe, corrige :",
               [[{"text": etiquette, "callback_data": f"su:{suivie['offre']}:{choix}"}
                 for etiquette, choix in (("🤝 Entretien", "entretien"), ("🚫 Refus", "refus"), ("📥 Accusé", "accusé"), ("❌ Pas lié", "rien"))]])
        envoyes += 1
    for suivie, palier in a_relancer(c, jour):
        dernier = palier == RAPPELS_A[-1]
        sortie(f"⏰ {palier} jours sans réponse : {_nom(suivie)} (envoyée le {_jour(suivie['envoyee_le'])})."
               + (" Dernier rappel de ma part." if dernier else "") + f"\n\nUne relance possible, à envoyer toi-même :\n\n{relance(suivie, signature)}",
               [[{"text": "✅ Relance faite", "callback_data": f"su:{suivie['offre']}:relancée"},
                 {"text": "🗑️ Classer", "callback_data": f"su:{suivie['offre']}:classée"}]])
        c.execute("UPDATE suivi SET rappels = rappels + 1 WHERE offre = ?", (suivie["offre"],))
        envoyes += 1
    return envoyes


def corriger(c: sqlite3.Connection, offre: int, choix: str, jour: date | None = None) -> str:
    """Ton choix sur un bouton : l'état que tu donnes à la candidature, ou « relancée ». Rend son état."""
    if choix not in CHOIX:
        raise SuiviRefuse(f"Choix « {choix} » inconnu.")
    if choix == "relancée":
        fait = c.execute("UPDATE suivi SET relancee_le = ? WHERE offre = ?", ((jour or date.today()).isoformat(), offre)).rowcount
    else:
        fait = c.execute("UPDATE suivi SET etat = ? WHERE offre = ?", (CHOIX[choix], offre)).rowcount
    if not fait:
        raise SuiviRefuse(f"Pas de candidature suivie numéro {offre}.")
    return c.execute("SELECT etat FROM suivi WHERE offre = ?", (offre,)).fetchone()[0]


def tableau(c: sqlite3.Connection, jour: date) -> str:
    suivies = _lignes(c)
    if not suivies:
        return "Aucune candidature envoyée pour l'instant."
    comptes = {}
    for s in suivies:
        comptes[s["etat"]] = comptes.get(s["etat"], 0) + 1
    lignes = [f"📮 {len(suivies)} candidatures envoyées : " + ", ".join(f"{n} {etat}" for etat, n in comptes.items()) + "."]
    for s in suivies:
        ecoules = (jour - date.fromisoformat(s["envoyee_le"])).days
        suite = (f" · réponse le {_jour(s['reponse_le'])}" if s["reponse_le"] else "") + (f" · relancée le {_jour(s['relancee_le'])}" if s["relancee_le"] else "")
        lignes.append(f"[{s['offre']}] {_nom(s)} — envoyée le {_jour(s['envoyee_le'])} (J+{ecoules}) · {s['etat']}{suite}")
    return "\n".join(lignes)


def identite() -> tuple[str, str]:
    """(ton adresse, ta signature) d'après le profil ; vides s'il ne se lit pas."""
    try:
        import profil
        i = profil.charger().get("identite", {})
        return str(i.get("email", "")), str(i.get("nom", ""))
    except Exception:
        return "", ""


def passage_du_jour(sortie, jour: date | None = None) -> int:
    """Le passage avec la vraie base et la vraie boîte mail."""
    import outlook
    moi, signature = identite()
    return passage(db(), jour or date.today(), outlook.chercher, sortie, moi, signature)


if __name__ == "__main__":
    if sys.argv[1:] == ["passage"]:
        passage_du_jour(lambda texte, boutons=None: print(f"\n--- message ---\n{texte}"))
    else:
        base = db()
        synchroniser(base)
        print(tableau(base, date.today()))

"""Les choses en attente : ce que Nestor garde en tête à ta place.

Une attente = une action qui dépend de TOI, à partir d'une date, parfois à condition qu'un site
réponde (« créer le compte quand la maintenance est finie »). Nestor les note de lui-même pendant
la conversation, les relit chaque matin, vérifie ce qu'il peut vérifier seul, et ne t'écrit que
lorsque c'est le moment.

    table `attentes`     une ligne par chose attendue
    table `initiatives`  le journal de ce que Nestor a fait de lui-même, montré une fois, le matin

Règle : ce qui reste dans la machine et s'annule (noter, vérifier, relancer une collecte), Nestor
le fait seul et le signale après. Ce qui sort de la machine garde le bouton ✅.

    uv run python attentes.py            les attentes ouvertes
    uv run python attentes.py passage    le passage du matin, affiché au lieu d'être envoyé
"""

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

from urllib.parse import urlsplit

import httpx
from langchain_core.tools import tool

from couts import CHEMIN_DB

RELANCE_JOURS = 3           # sans réponse, Nestor en reparle au bout de trois jours…
SIGNALEMENTS_MAX = 3        # …trois fois au plus ; ensuite l'attente reste visible, sans plus déranger
DELAI = 20.0


class AttenteRefusee(ValueError):
    """La demande n'a pas de sens (le message dit pourquoi)."""


def db(chemin: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(chemin or CHEMIN_DB, isolation_level=None)
    c.execute("""CREATE TABLE IF NOT EXISTS attentes (
        id INTEGER PRIMARY KEY, texte TEXT NOT NULL, des_le TEXT NOT NULL, url TEXT,
        etat TEXT NOT NULL DEFAULT 'ouverte', creee_le TEXT NOT NULL,
        signalee_le TEXT, signalements INTEGER NOT NULL DEFAULT 0, close_le TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS initiatives (id INTEGER PRIMARY KEY, jour TEXT NOT NULL, texte TEXT NOT NULL, "
              "montree INTEGER NOT NULL DEFAULT 0)")
    return c


def ajouter(c: sqlite3.Connection, texte: str, des_le: str, jour: date, url: str = "") -> int:
    """Note une attente. `des_le` : date AAAA-MM-JJ à partir de laquelle en parler. Rend son numéro."""
    if not texte.strip():
        raise AttenteRefusee("Il manque ce qui est attendu.")
    try:
        date.fromisoformat(des_le)
    except ValueError:
        raise AttenteRefusee(f"Date « {des_le} » illisible : il faut AAAA-MM-JJ.") from None
    if url and not verifiable(url):
        raise AttenteRefusee(f"Adresse « {url} » refusée : il faut une adresse https publique, courte, sans « ? » ni « # ».")
    return c.execute("INSERT INTO attentes (texte, des_le, url, creee_le) VALUES (?, ?, ?, ?)",
                     (texte.strip(), des_le, url or None, jour.isoformat())).lastrowid


def ouvertes(c: sqlite3.Connection) -> list[dict]:
    lignes = c.execute("SELECT id, texte, des_le, url, signalee_le, signalements FROM attentes "
                       "WHERE etat = 'ouverte' ORDER BY des_le, id")
    return [dict(zip(("id", "texte", "des_le", "url", "signalee_le", "signalements"), ligne)) for ligne in lignes]


def clore(c: sqlite3.Connection, numero: int, jour: date, faite: bool = True) -> None:
    modifiees = c.execute("UPDATE attentes SET etat = ?, close_le = ? WHERE id = ? AND etat = 'ouverte'",
                          ("faite" if faite else "abandonnée", jour.isoformat(), numero)).rowcount
    if not modifiees:
        raise AttenteRefusee(f"Pas d'attente ouverte numéro {numero}.")


def noter_initiative(c: sqlite3.Connection, jour: date, texte: str) -> None:
    """Une ligne dans le journal de ce que Nestor a fait de lui-même."""
    c.execute("INSERT INTO initiatives (jour, texte) VALUES (?, ?)", (jour.isoformat(), texte))


URL_MAX = 120


def verifiable(url: str) -> bool:
    """Une adresse que Nestor accepte d'interroger de lui-même chaque matin : https, site public nommé, courte et
    sans paramètres. L'adresse peut venir d'une conversation : elle ne doit ni viser la machine ou le réseau local,
    ni pouvoir emporter des données dans ses paramètres."""
    try:
        morceaux = urlsplit(url)
        hote = morceaux.hostname or ""
    except ValueError:
        return False
    return (morceaux.scheme == "https" and len(url) <= URL_MAX and not morceaux.query and not morceaux.fragment
            and not morceaux.username and "." in hote and not hote.replace(".", "").isdigit()
            and ":" not in hote and not hote.endswith((".local", ".internal", ".lan", ".localhost")))


def repond(client: httpx.Client, url: str) -> bool:
    """Vrai si le site répond normalement (ni erreur, ni silence). Les redirections ne sont pas suivies."""
    if not verifiable(url):
        return False
    try:
        return client.get(url, timeout=DELAI, follow_redirects=False).status_code < 400
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return False


def a_signaler(c: sqlite3.Connection, jour: date, client: httpx.Client) -> list[dict]:
    """Les attentes dont il faut te parler aujourd'hui. Vérifie au passage les sites dont elles dépendent."""
    retenues = []
    for attente in ouvertes(c):
        if attente["des_le"] > jour.isoformat() or attente["signalements"] >= SIGNALEMENTS_MAX:
            continue
        dernier = attente["signalee_le"]
        if dernier and date.fromisoformat(dernier) + timedelta(days=RELANCE_JOURS) > jour:
            continue                                    # déjà signalée il y a peu
        if attente["url"] and not repond(client, attente["url"]):
            noter_initiative(c, jour, f"J'ai vérifié {attente['url']} pour « {attente['texte']} » : "
                                      "toujours indisponible, je revérifie demain.")
            continue
        retenues.append(attente)
    return retenues


def passage(c: sqlite3.Connection, jour: date, client: httpx.Client, sortie) -> int:
    """Le passage du matin : un message par attente à signaler (bouton ✅), puis le journal. Rend le nombre de messages."""
    envoyes = 0
    for attente in a_signaler(c, jour, client):
        rappel = "" if not attente["signalements"] else f" (rappel n° {attente['signalements'] + 1})"
        verifie = f"\nJ'ai vérifié : {attente['url']} répond." if attente["url"] else ""
        sortie(f"📌 J'attends de toi{rappel} : {attente['texte']}{verifie}",
               [[{"text": "✅ Fait", "callback_data": f"at+:{attente['id']}"},
                 {"text": "🗑️ Laisse tomber", "callback_data": f"at-:{attente['id']}"}]])
        c.execute("UPDATE attentes SET signalee_le = ?, signalements = signalements + 1 WHERE id = ?",
                  (jour.isoformat(), attente["id"]))
        envoyes += 1
    journal = c.execute("SELECT id, texte FROM initiatives WHERE montree = 0 ORDER BY id").fetchall()
    if journal:
        sortie("🤖 Ce que j'ai fait de moi-même :\n" + "\n".join(f"• {texte}" for _, texte in journal))
        c.executemany("UPDATE initiatives SET montree = 1 WHERE id = ?", [(i,) for i, _ in journal])
        envoyes += 1
    return envoyes


def donner_reponse(numero: int, faite: bool) -> None:
    """Appelé par le bot Telegram quand tu appuies sur ✅ Fait ou 🗑️ Laisse tomber."""
    clore(db(), numero, date.today(), faite)


def texte_attentes(c: sqlite3.Connection) -> str:
    lignes = [f"  [{a['id']}] {a['texte']} (à partir du {a['des_le']}"
              + (f", dépend de {a['url']}" if a["url"] else "")
              + (f", signalée {a['signalements']} fois" if a["signalements"] else "") + ")" for a in ouvertes(c)]
    return "Choses en attente :\n" + "\n".join(lignes) if lignes else "Rien en attente."


# --- Les outils donnés à l'orchestrateur --------------------------------------

def _essayer(action) -> str:
    try:
        return action()
    except AttenteRefusee as e:
        return f"Refusé : {e}"


@tool
def noter_attente(texte: str, des_le: str, url: str = "") -> str:
    """Note une chose que l'utilisateur devra faire plus tard, pour la lui rappeler au bon moment.
    texte : l'action, complète, avec le lien utile. des_le : date AAAA-MM-JJ à partir de laquelle en parler.
    url : facultatif, un site qui doit répondre avant de lui en parler (fin de maintenance, ouverture)."""
    return _essayer(lambda: f"Noté sous le numéro {ajouter(db(), texte, des_le, date.today(), url)}.")


@tool
def voir_attentes() -> str:
    """Montre les choses en attente, avec leur numéro."""
    return texte_attentes(db())


@tool
def cloturer_attente(numero: int, faite: bool = True) -> str:
    """Ferme une attente (numéro donné par voir_attentes) : faite, ou abandonnée si faite est faux."""
    return _essayer(lambda: clore(db(), numero, date.today(), faite) or f"Attente {numero} fermée.")


OUTILS = [noter_attente, voir_attentes, cloturer_attente]


if __name__ == "__main__":
    connexion = db()
    if sys.argv[1:] == ["passage"]:
        with httpx.Client(headers={"User-Agent": "collecteur-offres/1.0"}) as reseau:
            print(f"(essai : rien n'est envoyé ni marqué)\n")
            for attente in a_signaler(connexion, date.today(), reseau):
                print(f"📌 J'attends de toi : {attente['texte']}")
    else:
        print(texte_attentes(connexion))

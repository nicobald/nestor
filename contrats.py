"""Étape 8 : le contrat de la semaine, gardé dans la base.

Chaque dimanche tu signes 2 ou 3 engagements. La semaine suivante, chacun est
noté « tenu » ou « pas tenu », avec la cause dans tes mots. Le 1er du mois, le
bilan donne le taux de réussite et les causes qui reviennent.

Tout est dans la table `engagements` de la base (couts.CHEMIN_DB) : une ligne
par engagement. Ce n'est PAS la mémoire du modèle : des chiffres se comptent,
ils ne se « retiennent » pas.

    uv run python contrats.py            # le contrat en cours et ce qui reste à noter
    uv run python contrats.py 2026-12    # le bilan d'un mois

Les quatre outils en bas du fichier sont donnés à l'orchestrateur.
"""

import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from langchain_core.tools import tool

from couts import CHEMIN_DB

MAX_ENGAGEMENTS = 3
SAMEDI = 5


class ContratRefuse(ValueError):
    """La demande n'a pas de sens (le message dit pourquoi)."""


def db(chemin: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(chemin or CHEMIN_DB, isolation_level=None)
    c.execute("""CREATE TABLE IF NOT EXISTS engagements (
        id INTEGER PRIMARY KEY, semaine TEXT NOT NULL, texte TEXT NOT NULL,
        tenu INTEGER, cause TEXT, signe TEXT NOT NULL, juge TEXT)""")
    return c


def _lundi(jour: date) -> date:
    return jour - timedelta(days=jour.weekday())


def semaine_visee(jour: date) -> date:
    """Le lundi de la semaine que le contrat couvre.
    Signé le week-end → la semaine qui commence ; signé en semaine → la semaine en cours."""
    return _lundi(jour + timedelta(days=2)) if jour.weekday() >= SAMEDI else _lundi(jour)


def _engagement(ligne: tuple) -> dict:
    numero, semaine, texte, tenu, cause = ligne
    return {"id": numero, "semaine": semaine, "texte": texte,
            "tenu": None if tenu is None else bool(tenu), "cause": cause or ""}


def _lire(c: sqlite3.Connection, condition: str, valeurs: tuple) -> list[dict]:
    lignes = c.execute(f"SELECT id, semaine, texte, tenu, cause FROM engagements WHERE {condition} ORDER BY id", valeurs)
    return [_engagement(ligne) for ligne in lignes]


def de_la_semaine(c: sqlite3.Connection, semaine: str) -> list[dict]:
    return _lire(c, "semaine = ?", (semaine,))


def a_juger(c: sqlite3.Connection, jour: date) -> list[dict]:
    """Les engagements des semaines déjà commencées qui n'ont pas encore de résultat."""
    return _lire(c, "tenu IS NULL AND semaine <= ?", (_lundi(jour).isoformat(),))


def signer(c: sqlite3.Connection, textes: list[str], jour: date) -> str:
    """Enregistre le contrat et rend le lundi de la semaine couverte."""
    textes = [t.strip() for t in textes if t.strip()]
    if not 1 <= len(textes) <= MAX_ENGAGEMENTS:
        raise ContratRefuse(f"Un contrat, c'est 1 à {MAX_ENGAGEMENTS} engagements (reçu : {len(textes)}).")
    semaine = semaine_visee(jour).isoformat()
    if any(e["tenu"] is not None for e in de_la_semaine(c, semaine)):
        raise ContratRefuse(f"Le contrat de la semaine du {semaine} a déjà un engagement jugé : on ne le réécrit plus.")
    c.execute("DELETE FROM engagements WHERE semaine = ?", (semaine,))   # re-signer remplace
    maintenant = datetime.now().isoformat(timespec="seconds")
    c.executemany("INSERT INTO engagements (semaine, texte, signe) VALUES (?, ?, ?)",
                  [(semaine, t, maintenant) for t in textes])
    return semaine


def juger(c: sqlite3.Connection, numero: int, tenu: bool, cause: str) -> None:
    modifie = c.execute("UPDATE engagements SET tenu = ?, cause = ?, juge = ? WHERE id = ?",
                        (int(tenu), cause.strip(), datetime.now().isoformat(timespec="seconds"), numero))
    if modifie.rowcount == 0:
        raise ContratRefuse(f"Aucun engagement ne porte le numéro {numero}.")


def mois_de(jour: date, precedent: bool = False) -> str:
    if precedent:
        jour = jour.replace(day=1) - timedelta(days=1)
    return f"{jour:%Y-%m}"


def bilan(c: sqlite3.Connection, mois: str) -> dict:
    """Le mois « AAAA-MM » : les engagements des semaines qui commencent ce mois-là."""
    lignes = _lire(c, "semaine LIKE ?", (f"{mois}-%",))
    juges = [e for e in lignes if e["tenu"] is not None]
    tenus = [e for e in juges if e["tenu"]]
    return {"mois": mois, "signes": len(lignes), "juges": len(juges), "tenus": len(tenus),
            "taux": len(tenus) / len(juges) if juges else None, "lignes": lignes}


# --- En texte, pour l'agent et pour le terminal -------------------------------

def _resultat(e: dict) -> str:
    if e["tenu"] is None:
        return "à noter"
    return ("tenu" if e["tenu"] else "pas tenu") + (f" — {e['cause']}" if e["cause"] else "")


def texte_contrat(c: sqlite3.Connection, jour: date) -> str:
    en_cours = de_la_semaine(c, semaine_visee(jour).isoformat())
    reste = a_juger(c, jour)
    lignes = ["Contrat de la semaine visée : " + ("aucun signé." if not en_cours else "")]
    lignes += [f"  [{e['id']}] {e['texte']} ({_resultat(e)})" for e in en_cours]
    lignes.append("Engagements à noter (tenu ou non) : " + ("aucun." if not reste else ""))
    lignes += [f"  [{e['id']}] {e['texte']} (semaine du {e['semaine']})" for e in reste]
    return "\n".join(lignes)


def texte_bilan(b: dict) -> str:
    if not b["signes"]:
        return f"Aucun contrat signé en {b['mois']}."
    taux = "pas encore de résultat noté" if b["taux"] is None else f"{b['tenus']}/{b['juges']} tenus ({b['taux']:.0%})"
    lignes = [f"Bilan {b['mois']} : {b['signes']} engagements signés, {taux}."]
    lignes += [f"  semaine du {e['semaine']} — {e['texte']} : {_resultat(e)}" for e in b["lignes"]]
    return "\n".join(lignes)


# --- Les outils de l'orchestrateur --------------------------------------------

def _essayer(action) -> str:
    try:
        return action()
    except ContratRefuse as e:
        return f"Refusé : {e}"


@tool
def voir_contrat() -> str:
    """Montre le contrat de la semaine et les engagements qui attendent leur résultat, avec leur numéro."""
    return texte_contrat(db(), date.today())


@tool
def signer_contrat(engagements: list[str]) -> str:
    """Enregistre le contrat de la semaine : 1 à 3 engagements, dans les mots de l'utilisateur.
    Il verra la liste et la validera lui-même par un bouton : c'est sa signature."""
    return _essayer(lambda: f"Contrat signé pour la semaine du {signer(db(), engagements, date.today())}.")


@tool
def noter_engagement(numero: int, tenu: bool, cause: str = "") -> str:
    """Note le résultat d'un engagement (numéro donné par voir_contrat) : tenu ou non,
    et la cause telle que l'utilisateur l'a dite."""
    return _essayer(lambda: juger(db(), numero, tenu, cause) or f"Engagement {numero} noté.")


@tool
def bilan_contrats(mois_precedent: bool = False) -> str:
    """Le bilan du mois en cours (ou du mois précédent) : taux de réussite, résultat et cause de chaque engagement."""
    return texte_bilan(bilan(db(), mois_de(date.today(), mois_precedent)))


OUTILS = [voir_contrat, signer_contrat, noter_engagement, bilan_contrats]
# « Écriture validée » : la signature passe par ton bouton ✅. Noter un résultat
# que tu viens de dire toi-même reste libre.
VALIDATION = {"signer_contrat": True}


if __name__ == "__main__":
    connexion = db()
    print(texte_bilan(bilan(connexion, sys.argv[1])) if len(sys.argv) > 1 else texte_contrat(connexion, date.today()))

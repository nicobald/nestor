"""Étape 3 : l'accès à ta boîte Outlook (compte personnel) par Microsoft Graph.

Le « badge » OAuth :
- l'application « Nestor » est inscrite dans ton annuaire Azure (OUTLOOK_CLIENT_ID) ;
- tu te connectes UNE fois avec un code (« device code ») sur la vraie page de
  Microsoft : l'agent ne voit jamais ton mot de passe ;
- Microsoft rend un jeton d'accès (valable ~1 h) et un jeton de
  renouvellement (qui se prolonge à chaque usage). On les garde dans
  ~/.local/share/orchestr/outlook_jeton.json, lisible par toi seul.
- Pour retirer le badge : https://account.live.com/consent/Manage

Usage :
    uv run python outlook.py connexion   # la première fois (ou si le badge a expiré)
    uv run python outlook.py test        # affiche tes 5 derniers mails (expéditeur + objet)
"""

import os
import sys
from pathlib import Path

import httpx
import msal
from dotenv import load_dotenv

from couts import CHEMIN_DB

load_dotenv()

# Les portes du badge. msal ajoute tout seul offline_access (le renouvellement).
PORTES = ["Mail.Read", "Mail.Send"]
# « consumers » : uniquement les comptes Microsoft personnels (outlook.com, live.fr…).
AUTORITE = "https://login.microsoftonline.com/consumers"
GRAPH = "https://graph.microsoft.com/v1.0"
FICHIER_JETON = CHEMIN_DB.parent / "outlook_jeton.json"   # disque Linux, hors du projet


class PasConnecte(Exception):
    pass


def _application() -> tuple[msal.PublicClientApplication, msal.SerializableTokenCache]:
    cache = msal.SerializableTokenCache()
    if FICHIER_JETON.exists():
        cache.deserialize(FICHIER_JETON.read_text())
    app = msal.PublicClientApplication(os.environ["OUTLOOK_CLIENT_ID"], authority=AUTORITE, token_cache=cache)
    return app, cache


def _sauver(cache: msal.SerializableTokenCache) -> None:
    if cache.has_state_changed:
        FICHIER_JETON.write_text(cache.serialize())
        FICHIER_JETON.chmod(0o600)   # lisible par toi seul


def connexion() -> None:
    """Connexion par code : tu tapes le code affiché sur microsoft.com/link."""
    app, cache = _application()
    flux = app.initiate_device_flow(scopes=PORTES)
    print(flux["message"], flush=True)          # « Pour vous connecter, ouvrez … et entrez le code … »
    resultat = app.acquire_token_by_device_flow(flux)   # attend que tu aies fini
    if "access_token" not in resultat:
        sys.exit(f"❌ Échec : {resultat.get('error_description', resultat)}")
    _sauver(cache)
    print(f"✅ Connecté. Badge rangé dans {FICHIER_JETON}")


def jeton() -> str:
    """Un jeton d'accès valide, renouvelé en silence si besoin (sans toi)."""
    app, cache = _application()
    comptes = app.get_accounts()
    resultat = app.acquire_token_silent(PORTES, account=comptes[0]) if comptes else None
    if not resultat or "access_token" not in resultat:
        raise PasConnecte("Outlook n'est pas connecté : lance « uv run python outlook.py connexion ».")
    _sauver(cache)
    return resultat["access_token"]


def graph(methode: str, chemin: str, **kwargs) -> dict:
    """Un appel à Microsoft Graph avec le badge."""
    entetes = {"Authorization": f"Bearer {jeton()}", **kwargs.pop("headers", {})}
    r = httpx.request(methode, GRAPH + chemin, headers=entetes, timeout=30, **kwargs)
    r.raise_for_status()
    return r.json() if r.content else {}


# --- Les opérations sur les mails ----------------------------------------------

CHAMPS = "id,receivedDateTime,from,subject,bodyPreview,isRead"


def resume(m: dict) -> str:
    expediteur = m.get("from", {}).get("emailAddress", {})
    lu = "" if m.get("isRead") else "🆕 "
    return (f"{lu}[{m['id']}] {m['receivedDateTime'][:16].replace('T', ' ')} — "
            f"{expediteur.get('name', '?')} <{expediteur.get('address', '?')}> — {m.get('subject') or '(sans objet)'}\n"
            f"   {m.get('bodyPreview', '')[:200]}")


def derniers(nombre: int = 10, non_lus: bool = False) -> list[dict]:
    params = {"$top": nombre, "$select": CHAMPS, "$orderby": "receivedDateTime desc"}
    if non_lus:
        params["$filter"] = "isRead eq false"
    return graph("GET", "/me/mailFolders/inbox/messages", params=params)["value"]


def chercher(texte: str, nombre: int = 10) -> list[dict]:
    # $search cherche dans l'expéditeur, l'objet et le corps (pas de $orderby possible avec).
    return graph("GET", "/me/messages", params={"$search": f'"{texte}"', "$top": nombre, "$select": CHAMPS})["value"]


def lire(id_mail: str) -> dict:
    # « Prefer: text » : Graph rend le corps en texte brut plutôt qu'en HTML.
    return graph("GET", f"/me/messages/{id_mail}",
                 params={"$select": "id,receivedDateTime,from,toRecipients,subject,body"},
                 headers={"Prefer": 'outlook.body-content-type="text"'})


def envoyer(destinataires: list[str], objet: str, texte: str) -> None:
    graph("POST", "/me/sendMail", json={
        "message": {
            "subject": objet,
            "body": {"contentType": "Text", "content": texte},
            "toRecipients": [{"emailAddress": {"address": a}} for a in destinataires],
        },
        "saveToSentItems": True,   # le mail apparaît dans tes « Éléments envoyés »
    })


if __name__ == "__main__":
    if sys.argv[1:] == ["connexion"]:
        connexion()
    elif sys.argv[1:] == ["test"]:
        for m in derniers(5):
            exp = m.get("from", {}).get("emailAddress", {}).get("name", "?")
            print(f"- {m['receivedDateTime'][:10]}  {exp} — {m.get('subject')}")
    else:
        print(__doc__)

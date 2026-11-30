"""Étape 2 : le guichet Telegram (ton téléphone de bureau).

Comme agent.py, il ne contient pas l'agent : il transmet tes messages au
service (service.py) et te renvoie les réponses. Il tourne à côté du service,
lancé par systemd (deploy/orchestr-telegram.service). À la main :
    uv run python telegram_bot.py

« Long polling » : c'est le bot qui va chercher ses messages chez Telegram.
Aucune porte de ce PC n'est ouverte sur internet.

Sécurité : seul TELEGRAM_CHAT_ID (ton compte) est écouté. Tout le reste est ignoré.

Dans Telegram :
    un message      → l'agent (fil courant)
    /nouveau        → nouvelle conversation
    /cout           → dépense du mois
    /playbook       → le playbook
    boutons ✅ / ❌  → valider ou refuser une action
    un message pendant qu'une validation attend → refus + consigne pour l'agent
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import dotenv_values

config = dotenv_values(".env")
TELEGRAM = f"https://api.telegram.org/bot{config['TELEGRAM_TOKEN'].strip()}"
MON_CHAT = int(config["TELEGRAM_CHAT_ID"])

service = httpx.Client(base_url="http://127.0.0.1:8765", timeout=None)  # une tâche peut durer des minutes
telegram = httpx.Client(timeout=60)

# Le fil (conversation) courant est gardé dans un petit fichier pour survivre aux redémarrages.
ETAT = Path("telegram.json")
etat = json.loads(ETAT.read_text()) if ETAT.exists() else {"fil": "telegram"}

deja_notifiees: set[str] = set()   # validations déjà envoyées sur ton téléphone
verrou_notif = threading.Lock()


# --- Parler à Telegram --------------------------------------------------------

def tg(methode: str, **params) -> dict:
    """Un appel à l'API Telegram (https://core.telegram.org/bots/api)."""
    return telegram.post(f"{TELEGRAM}/{methode}", json=params).json()


def envoyer(texte: str, boutons: list[list[dict]] | None = None) -> None:
    """Envoie un message, découpé si besoin (Telegram : 4096 caractères max)."""
    morceaux = [texte[i:i + 4000] for i in range(0, len(texte), 4000)] or ["(vide)"]
    for n, morceau in enumerate(morceaux):
        params = {"chat_id": MON_CHAT, "text": morceau}
        if boutons and n == len(morceaux) - 1:   # les boutons sous le dernier morceau
            params["reply_markup"] = {"inline_keyboard": boutons}
        tg("sendMessage", **params)


# --- Traduire les réponses du service en messages -----------------------------

def resume_evenements(evenements: list[dict]) -> None:
    for e in evenements:
        if e["type"] == "outil" and e["nom"] == "task":
            envoyer(f"🔧 Délégué à « {e['args'].get('subagent_type')} » : {e['args'].get('description')}")
        elif e["type"] == "texte":
            envoyer(f"🤖 {e['texte']}")
        elif e["type"] == "erreur":
            envoyer(e["texte"])


def apercu(action: dict) -> str:
    """Ce que l'agent s'apprête à faire, en clair (on montre tout : règle « écriture validée »)."""
    args = action["args"]
    if action["name"] == "write_file":
        return f"📝 Écrire le fichier {args.get('file_path')} :\n{args.get('content', '')}"
    if action["name"] == "edit_file":
        return (f"✏️ Modifier {args.get('file_path')}\n"
                f"– remplace : {args.get('old_string', '')}\n+ par : {args.get('new_string', '')}")
    details = "\n".join(f"{cle} : {valeur}" for cle, valeur in args.items())
    return f"⚙️ {action['name']}\n{details}"


def notifier_validation(thread_id: str, v: dict) -> None:
    """Envoie une validation avec ses deux boutons (une seule fois par validation)."""
    with verrou_notif:
        if v["id"] in deja_notifiees:
            return
        deja_notifiees.add(v["id"])
    texte = f"⏸️ Validation demandée (fil « {thread_id} ») :\n\n" + "\n\n".join(apercu(a) for a in v["actions"])
    # callback_data : ce que Telegram nous renverra quand tu appuies (64 octets max).
    envoyer(texte, [[{"text": "✅ Valider", "callback_data": f"o:{v['id']}"},
                     {"text": "❌ Refuser", "callback_data": f"n:{v['id']}"}]])


def suivre(thread_id: str, reponse: httpx.Response) -> None:
    """Affiche un tour de l'agent, puis les validations qu'il demande."""
    if reponse.is_error:
        envoyer(f"⚠️ {reponse.json().get('detail', reponse.text)}")
        return
    resultat = reponse.json()
    resume_evenements(resultat["evenements"])
    for v in resultat["validations"]:
        notifier_validation(thread_id, v)


def decider(id_validation: str, decision: dict) -> None:
    """Applique ta décision (✅, ❌ ou consigne) à une validation en attente."""
    trouvee = next((v for v in service.get("/validations").json() if v["id"] == id_validation), None)
    if not trouvee:
        envoyer("ℹ️ Cette validation n'est plus en attente (déjà traitée ?).")
        return
    fil = trouvee["thread_id"]
    corps = {"decisions": {id_validation: [decision] * len(trouvee["actions"])}}
    suivre(fil, service.post(f"/fils/{fil}/validations", json=corps))


# --- Ce qui arrive de Telegram ------------------------------------------------

def traiter_texte(texte: str) -> None:
    fil = etat["fil"]
    if texte == "/nouveau":
        etat["fil"] = f"telegram-{datetime.now():%Y%m%d-%H%M%S}"
        ETAT.write_text(json.dumps(etat))
        envoyer(f"🆕 Nouvelle conversation : {etat['fil']}")
    elif texte == "/cout":
        envoyer(service.get("/cout").json()["texte"])
    elif texte == "/playbook":
        envoyer(service.get("/playbook").json()["texte"] or "(playbook vide)")
    elif texte == "/start":
        envoyer("👋 Nestor est là. Écris-moi ta demande.\n/nouveau · /cout · /playbook")
    else:
        attente = service.get(f"/fils/{fil}").json()["validations"]
        if attente:
            # Un message pendant une validation = refus + consigne (comme dans le terminal).
            envoyer("↩️ Refus transmis avec ta consigne.")
            decider(attente[0]["id"], {"type": "reject", "message": f"Refusé. Consigne : {texte}"})
        else:
            tg("sendChatAction", chat_id=MON_CHAT, action="typing")
            suivre(fil, service.post(f"/fils/{fil}/messages", json={"texte": texte}))


def traiter_bouton(bouton: dict) -> None:
    choix, _, id_validation = bouton["data"].partition(":")
    tg("answerCallbackQuery", callback_query_id=bouton["id"])   # arrête le sablier du bouton
    # On retire les boutons du message pour ne pas pouvoir appuyer deux fois.
    msg = bouton["message"]
    tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"],
       text=msg["text"] + ("\n\n→ ✅ validé" if choix == "o" else "\n\n→ ❌ refusé"))
    decision = {"type": "approve"} if choix == "o" else {"type": "reject", "message": "Refusé par l'utilisateur."}
    decider(id_validation, decision)


def traiter(maj: dict) -> None:
    """Une « mise à jour » Telegram : un message ou un appui sur un bouton."""
    try:
        if "message" in maj:
            m = maj["message"]
            if m["chat"]["id"] != MON_CHAT:
                return                       # pas toi → ignoré, sans répondre
            if "text" in m:
                traiter_texte(m["text"].strip())
        elif "callback_query" in maj:
            b = maj["callback_query"]
            if b["from"]["id"] != MON_CHAT:
                return
            traiter_bouton(b)
    except httpx.ConnectError:
        envoyer("❌ Le service ne répond pas (sudo systemctl status orchestr).")
    except Exception as e:                   # le bot ne doit jamais s'arrêter pour une erreur
        envoyer(f"⚠️ Erreur : {type(e).__name__}: {e}")


# --- Surveiller les validations venues d'ailleurs -----------------------------

def surveiller() -> None:
    """Toutes les 30 s : une validation qui attend (autre guichet, avant un
    redémarrage…) et que tu n'as pas encore reçue ? On te l'envoie."""
    while True:
        try:
            for v in service.get("/validations").json():
                notifier_validation(v["thread_id"], v)
        except httpx.HTTPError:
            pass                             # service pas encore prêt : on réessaiera
        time.sleep(30)


def main() -> None:
    threading.Thread(target=surveiller, daemon=True).start()
    # Plusieurs demandes en parallèle : un long travail n'empêche pas /cout ou un bouton.
    ouvriers = ThreadPoolExecutor(max_workers=4)
    decalage = None
    print("📞 Bot Telegram à l'écoute.", flush=True)
    while True:
        try:
            # Long polling : Telegram garde la question ouverte jusqu'à 50 s s'il n'a rien.
            r = telegram.get(f"{TELEGRAM}/getUpdates", params={"timeout": 50, "offset": decalage}, timeout=60).json()
        except httpx.HTTPError:
            time.sleep(5)                    # pas de réseau : on réessaie
            continue
        for maj in r.get("result", []):
            decalage = maj["update_id"] + 1  # « j'ai bien reçu jusqu'ici »
            ouvriers.submit(traiter, maj)


if __name__ == "__main__":
    main()

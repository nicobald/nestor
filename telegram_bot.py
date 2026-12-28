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
    /bon [phrase]   → la dernière réponse était bonne (la phrase dit pourquoi)
    /mauvais phrase → elle était mauvaise : dis ce qui n'allait pas
                      (puis ✅/❌ sur chaque proposition du curateur)
    boutons ✅ / ❌  → valider ou refuser une action
    boutons 👍 / 👎  → ton avis sur un article de la veille (affine le tri)
    un message pendant qu'une validation attend → refus + consigne pour l'agent

Les accords pour le PC (🖐️, /rearmer, /lecon, /fin_lecon) ne passent pas par ce bot : c'est le guichet des
accords (guichet.py) qui les traite, sous un autre utilisateur, avec une clé que ce bot ne peut pas lire.
Quand le guichet est installé en relais (TELEGRAM_RELAIS dans .env), c'est lui qui écoute Telegram et ce bot
lit ses messages chez lui, par une prise locale.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import dotenv_values

import attentes
import candidature
import collecte
import demarrage
import profil
import suivi
from datetime import date
import veille

config = dotenv_values(".env")
TELEGRAM = f"https://api.telegram.org/bot{config['TELEGRAM_TOKEN'].strip()}"
MON_CHAT = int(config["TELEGRAM_CHAT_ID"])
RELAIS = (config.get("TELEGRAM_RELAIS") or "").strip()     # la prise du guichet des accords, s'il écoute Telegram à notre place
COMMANDES_PC = {"/rearmer", "/lecon", "/fin_lecon"}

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


class EnvoiRefuse(RuntimeError):
    """Telegram n'a pas accepté un message ou un fichier : rien ne doit être marqué comme envoyé."""


def _accepte(reponse: dict, quoi: str) -> None:
    if not reponse.get("ok"):
        raise EnvoiRefuse(f"Telegram a refusé {quoi} : {reponse.get('description', 'sans explication')}")


def envoyer_fichier(fichier: Path) -> None:
    """Envoie un document (PDF) dans la conversation."""
    with fichier.open("rb") as contenu:
        reponse = telegram.post(f"{TELEGRAM}/sendDocument", data={"chat_id": MON_CHAT},
                                files={"document": (fichier.name, contenu, "application/pdf")}, timeout=120)
    _accepte(reponse.json(), f"le fichier {fichier.name}")


def preparer_candidature(numero: int, demande: str = "") -> None:
    """Fabrique le CV et la lettre d'une offre et te les envoie, avec le lien pour postuler."""
    envoyer(f"⏳ Je {'refais' if demande else 'prépare'} le CV et la lettre (une à deux minutes)…")
    try:
        dossier = candidature.preparer(candidature.db(), numero, profil.charger(), *candidature.modeles(),
                                       date.today(), demande)
    except candidature.CandidatureRefusee as e:
        envoyer(f"⚠️ {e}")
        return
    for fichier in dossier["fichiers"]:
        envoyer_fichier(fichier)
    envoyer(candidature.message(dossier), candidature.boutons(numero))


def proposer_candidatures() -> None:
    """Un message par offre gardée sans dossier, avec le bouton qui lance la préparation."""
    en_attente = collecte.gardees_sans_dossier(candidature.db())
    if not en_attente:
        envoyer("Aucune offre gardée n'attend son dossier.")
    for numero, note, entreprise, intitule in en_attente:
        envoyer(f"[{note}/100] {entreprise}\n{intitule}",
                [[{"text": "📨 Préparer le CV et la lettre", "callback_data": f"of+:{numero}"}]])


def envoyer(texte: str, boutons: list[list[dict]] | None = None) -> None:
    """Envoie un message, découpé si besoin (Telegram : 4096 caractères max)."""
    morceaux = [texte[i:i + 4000] for i in range(0, len(texte), 4000)] or ["(vide)"]
    for n, morceau in enumerate(morceaux):
        params = {"chat_id": MON_CHAT, "text": morceau}
        if boutons and n == len(morceaux) - 1:   # les boutons sous le dernier morceau
            params["reply_markup"] = {"inline_keyboard": boutons}
        _accepte(tg("sendMessage", **params), "un message")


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


FIL_PERIME = 410      # le service ne peut plus continuer cette conversation (voir service.fil_perime)


def detail_de(reponse: httpx.Response) -> str:
    """Le message d'erreur du service, même quand sa réponse n'est pas du JSON."""
    try:
        return str(reponse.json().get("detail") or reponse.text)[:500]
    except ValueError:
        return f"Le service a répondu {reponse.status_code} sans explication : {reponse.text[:200]}"


def nouveau_fil() -> str:
    etat["fil"] = f"telegram-{datetime.now():%Y%m%d-%H%M%S}"
    ETAT.write_text(json.dumps(etat))
    return etat["fil"]


def suivre(thread_id: str, reponse: httpx.Response) -> None:
    """Affiche un tour de l'agent, puis les validations qu'il demande."""
    if reponse.is_error:
        envoyer(f"⚠️ {detail_de(reponse)}")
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
    if etat.get("edition") and not texte.startswith("/"):     # tu viens d'appuyer sur « ✏️ Modifier »
        numero = etat.pop("edition")
        ETAT.write_text(json.dumps(etat))
        preparer_candidature(numero, texte)
        return
    if texte == "/candidatures":
        envoyer(candidature.texte_etat(candidature.db()))
        return
    if texte == "/suivi":                     # où en sont les candidatures envoyées ; regarde d'abord la boîte mail
        suivi.passage_du_jour(envoyer)
        envoyer(suivi.tableau(suivi.db(), date.today()))
        return
    if texte == "/postuler":                  # les offres gardées (👍) qui n'ont pas encore de dossier
        proposer_candidatures()
        return
    if texte in COMMANDES_PC:                 # arrivées ici, c'est que le guichet des accords n'est pas en place
        envoyer("🖐️ Les commandes du PC passent par le guichet des accords, qui n'est pas installé : "
                "sudo bash deploy/installer_guichet.sh")
        return
    if texte == "/nouveau":
        envoyer(f"🆕 Nouvelle conversation : {nouveau_fil()}")
    elif texte == "/cout":
        envoyer(service.get("/cout").json()["texte"])
    elif texte == "/playbook":
        envoyer(service.get("/playbook").json()["texte"] or "(playbook vide)")
    elif texte == "/start":
        envoyer("👋 Nestor est là. Écris-moi ta demande.\n/nouveau · /cout · /playbook · /bon · /mauvais · /candidatures · /suivi")
    elif texte.split()[0] in {"/bon", "/mauvais"}:
        donner_avis(fil, texte)
    else:
        attente = service.get(f"/fils/{fil}").json()["validations"]
        if attente:
            # Un message pendant une validation = refus + consigne (comme dans le terminal).
            envoyer("↩️ Refus transmis avec ta consigne.")
            decider(attente[0]["id"], {"type": "reject", "message": f"Refusé. Consigne : {texte}"})
        else:
            tg("sendChatAction", chat_id=MON_CHAT, action="typing")
            reponse = service.post(f"/fils/{fil}/messages", json={"texte": texte})
            if reponse.status_code == FIL_PERIME:       # on repart sur une conversation neuve, une seule fois
                fil = nouveau_fil()
                envoyer("🆕 L'ancienne conversation ne pouvait plus continuer après la mise à jour de Nestor : "
                        "j'en ouvre une nouvelle. Je n'ai plus en tête ce qu'on s'y était dit.")
                tg("sendChatAction", chat_id=MON_CHAT, action="typing")
                reponse = service.post(f"/fils/{fil}/messages", json={"texte": texte})
            suivre(fil, reponse)


# --- /bon et /mauvais : l'avis en deux temps ----------------------------------
# 1er temps : le réflecteur relit l'échange, le curateur propose des changements.
# 2e temps : tu acceptes ou refuses chaque proposition (un bouton par proposition) ;
# quand toutes ont une réponse, on envoie tes choix au service.
avis_en_cours: dict[str, dict[int, bool | None]] = {}   # fil → {n° de proposition: choix}


def donner_avis(fil: str, texte: str) -> None:
    commande, _, commentaire = texte.partition(" ")
    envoyer("🔍 Le réflecteur relit l'échange…")
    r = service.post(f"/fils/{fil}/avis", json={"positif": commande == "/bon", "commentaire": commentaire})
    if r.is_error:
        envoyer(f"⚠️ {detail_de(r)}")
        return
    r = r.json()
    envoyer("🩺 Diagnostic : " + r["diagnostic"] + "".join(f"\n🏷️ {e}" for e in r["etiquettes"]))
    if not r["propositions"]:
        terminer_avis(fil, [])
        return
    avis_en_cours[fil] = {i: None for i in range(len(r["propositions"]))}
    for i, p in enumerate(r["propositions"]):
        envoyer(f"📝 Proposition {i + 1} : {p}",
                [[{"text": "✅ Appliquer", "callback_data": f"po:{i}:{fil}"},
                  {"text": "❌ Ignorer", "callback_data": f"pn:{i}:{fil}"}]])


def terminer_avis(fil: str, acceptees: list[int]) -> None:
    r = service.post(f"/fils/{fil}/avis/choix", json={"acceptees": acceptees}).json()
    lignes = [f"🧹 retirée : {l}" for l in r["retirees"]]
    lignes.append(f"📘 Playbook : {r['taille']}/{r['taille_max']} lignes (pris en compte à la prochaine conversation).")
    envoyer("\n".join(lignes))


def choisir_proposition(choix: str, reste: str) -> None:
    numero, _, fil = reste.partition(":")
    en_cours = avis_en_cours.get(fil)
    if en_cours is None:
        envoyer("ℹ️ Cet avis n'est plus en cours (bot ou service redémarré ?).")
        return
    en_cours[int(numero)] = choix == "po"
    if None not in en_cours.values():        # toutes les propositions ont une réponse
        del avis_en_cours[fil]
        terminer_avis(fil, [i for i, ok in en_cours.items() if ok])


def traiter_bouton(bouton: dict) -> None:
    choix, _, reste = bouton["data"].partition(":")
    tg("answerCallbackQuery", callback_query_id=bouton["id"])   # arrête le sablier du bouton
    msg = bouton["message"]
    if choix in {"v+", "v-"}:                 # avis sur un article de la veille
        veille.noter(int(reste), 1 if choix == "v+" else -1)
        tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"],
           text=msg["text"] + ("\n\n→ 👍" if choix == "v+" else "\n\n→ 👎"))
        return
    if choix in {"at+", "at-"}:               # réponse à une chose en attente
        try:
            attentes.donner_reponse(int(reste), choix == "at+")
            suite = "\n\n→ ✅ fait" if choix == "at+" else "\n\n→ 🗑️ abandonné"
        except attentes.AttenteRefusee:
            suite = "\n\n→ déjà réglé"
        tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"], text=msg["text"] + suite)
        return
    if choix == "su":                         # suivi d'une candidature envoyée : correction d'un classement, relance faite
        offre, _, quoi = reste.partition(":")
        try:
            etat_suivi = suivi.corriger(suivi.db(), int(offre), quoi)
            suite = "\n\n→ ✅ relance notée" if quoi == "relancée" else f"\n\n→ {etat_suivi}"
        except suivi.SuiviRefuse as e:
            suite = f"\n\n→ ⚠️ {e}"
        tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"], text=msg["text"] + suite)
        return
    if choix in {"of+", "of-"}:               # avis sur une offre d'emploi du matin
        collecte.donner_avis(int(reste), 1 if choix == "of+" else -1)
        tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"],
           text=msg["text"] + ("\n\n→ 👍 gardée" if choix == "of+" else "\n\n→ 👎"))
        if choix == "of+":                    # 👍 = « prépare ma candidature »
            preparer_candidature(int(reste))
        return
    if choix in {"ca+", "ca-", "cam"}:        # suite d'une candidature préparée
        if choix == "cam":
            etat["edition"] = int(reste)
            ETAT.write_text(json.dumps(etat))
            envoyer("✏️ Dis-moi ce qu'il faut changer dans le CV ou la lettre, en un message. "
                    "Par exemple : « mets tel projet en premier et raccourcis le dernier paragraphe ».")
            return
        nouvel_etat = "envoyée" if choix == "ca+" else "abandonnée"
        candidature.marquer(candidature.db(), int(reste), nouvel_etat, date.today())
        tg("editMessageReplyMarkup", chat_id=MON_CHAT, message_id=msg["message_id"])
        envoyer("✅ Noté : candidature envoyée." if choix == "ca+" else "🗑️ Candidature abandonnée.")
        return
    # On retire les boutons du message pour ne pas pouvoir appuyer deux fois.
    oui = choix in {"o", "po"}
    if choix in {"o", "n"}:
        etiquette = "→ ✅ validé" if oui else "→ ❌ refusé"
    else:
        etiquette = "→ ✅ appliquée" if oui else "→ ❌ ignorée"
    tg("editMessageText", chat_id=MON_CHAT, message_id=msg["message_id"], text=msg["text"] + "\n\n" + etiquette)
    if choix in {"po", "pn"}:
        choisir_proposition(choix, reste)
    else:
        decision = {"type": "approve"} if oui else {"type": "reject", "message": "Refusé par l'utilisateur."}
        decider(reste, decision)


def service_pret() -> bool:
    """Le service répond-il ? Non, pendant la demi-minute de son démarrage."""
    try:
        return service.get("/sante", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def attendre_service() -> None:
    """Si le service démarre, on te le dit et on patiente. S'il ne vient pas, la suite le dira d'elle-même."""
    demarrage.attendre(service_pret, lambda: envoyer("⏳ Nestor démarre : je garde ta demande et je la traite dès qu'il est prêt."),
                       time.sleep, time.monotonic)


def traiter(maj: dict) -> None:
    """Une « mise à jour » Telegram : un message ou un appui sur un bouton."""
    try:
        if "message" in maj:
            m = maj["message"]
            if m["chat"]["id"] != MON_CHAT:
                return                       # pas toi → ignoré, sans répondre
            if "text" in m:
                attendre_service()
                traiter_texte(m["text"].strip())
        elif "callback_query" in maj:
            b = maj["callback_query"]
            if b["from"]["id"] != MON_CHAT:
                return
            attendre_service()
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


def lire_mises_a_jour():
    """Rend la fonction qui va chercher les messages : chez le guichet des accords s'il fait relais, sinon chez Telegram."""
    if RELAIS:
        guichet = httpx.Client(transport=httpx.HTTPTransport(uds=RELAIS), timeout=60)
        return lambda decalage: guichet.get("http://guichet/getUpdates",
                                            params={"timeout": 50} | ({"offset": decalage} if decalage is not None else {})).json()
    return lambda decalage: telegram.get(f"{TELEGRAM}/getUpdates", params={"timeout": 50, "offset": decalage}, timeout=60).json()


def main() -> None:
    threading.Thread(target=surveiller, daemon=True).start()
    # Plusieurs demandes en parallèle : un long travail n'empêche pas /cout ou un bouton.
    ouvriers = ThreadPoolExecutor(max_workers=4)
    decalage = None
    lire = lire_mises_a_jour()
    print(f"📞 Bot Telegram à l'écoute{' (par le guichet des accords)' if RELAIS else ''}.", flush=True)
    while True:
        try:
            # Long polling : la question reste ouverte jusqu'à 50 s s'il n'y a rien.
            r = lire(decalage)
        except (httpx.HTTPError, ValueError):
            time.sleep(5)                    # pas de réseau, guichet en train de redémarrer : on réessaie
            continue
        for maj in r.get("result", []):
            decalage = maj["update_id"] + 1  # « j'ai bien reçu jusqu'ici »
            ouvriers.submit(traiter, maj)


if __name__ == "__main__":
    main()

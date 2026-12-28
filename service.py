"""Étape 1 : le cœur toujours allumé.

L'orchestrateur vit ici, dans un petit serveur web LOCAL (127.0.0.1 : seul ce
PC peut lui parler). Les « guichets » (agent.py dans le terminal, puis
Telegram, puis le dashboard) lui envoient tes messages par HTTP.

Il est lancé par systemd (deploy/orchestr.service) au démarrage de WSL, et
relancé s'il plante. À la main :
    uv run uvicorn service:app --host 127.0.0.1 --port 8765

Les validations en attente sont dans la base (couts.CHEMIN_DB, sur le disque
Linux) : elles survivent à un redémarrage du PC.
"""

import sqlite3
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import subprocess

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command
from pydantic import BaseModel

import couts
import playbook
import veille
from orchestrateur import construire_agent

# --- Déménagement unique de l'ancienne base (dossier du projet, disque Windows) ---
# Le service est le seul à l'ouvrir à ce moment-là : la copie est sûre.
ANCIENNE_DB = Path("agent.db")
if ANCIENNE_DB.exists() and not couts.CHEMIN_DB.exists():
    ancienne = sqlite3.connect(ANCIENNE_DB)
    nouvelle = sqlite3.connect(couts.CHEMIN_DB)
    ancienne.backup(nouvelle)   # copie cohérente, brouillon (-wal) compris
    nouvelle.close()
    ancienne.close()
    ANCIENNE_DB.rename("agent.db.avant-deplacement")   # gardée en secours, plus utilisée
    print(f"📦 Base déplacée vers {couts.CHEMIN_DB}", flush=True)

# --- Le même agent que dans l'ancien agent.py --------------------------------
connexion = sqlite3.connect(couts.CHEMIN_DB, check_same_thread=False)
checkpointer = SqliteSaver(connexion)
connexion_store = sqlite3.connect(couts.CHEMIN_DB, check_same_thread=False, isolation_level=None)
store = SqliteStore(connexion_store)
store.setup()
agent = construire_agent(checkpointer, store)

# La liste des conversations (« fils »), pour retrouver les validations en attente.
connexion_store.execute("CREATE TABLE IF NOT EXISTS fils (thread_id TEXT PRIMARY KEY, maj TEXT)")

# Une seule exécution à la fois PAR conversation : deux messages envoyés en même
# temps depuis deux guichets sur le même fil se mettraient sinon à écrire
# l'un par-dessus l'autre. Des fils différents, eux, avancent en parallèle.
verrous: dict[str, threading.Lock] = defaultdict(threading.Lock)

# Propositions du curateur en attente de ta réponse (perdues si le service redémarre).
propositions: dict[str, list[playbook.Operation]] = {}

app = FastAPI(title="Orchestrateur")


def config_de(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


# --- Traduire ce que fait le graphe en événements simples --------------------

def _texte(contenu) -> list[str]:
    if isinstance(contenu, str):
        return [contenu]
    return [b.get("text", "") for b in contenu if isinstance(b, dict) and b.get("type") == "text"]


def evenements(update: dict) -> list[dict]:
    """Une étape du graphe → [{"type": "outil", ...}, {"type": "texte", ...}]."""
    sortie = []
    for noeud, contenu in update.items():
        if not isinstance(contenu, dict) or noeud.startswith("HumanInTheLoop"):
            continue
        for msg in contenu.get("messages", []):
            for appel in getattr(msg, "tool_calls", []) or []:
                sortie.append({"type": "outil", "noeud": noeud, "nom": appel["name"], "args": appel["args"]})
            if msg.type == "ai":
                sortie += [{"type": "texte", "texte": t} for t in _texte(msg.content) if t]
    return sortie


def en_attente(thread_id: str) -> list[dict]:
    """Les validations qui attendent ta décision sur ce fil."""
    return [{"id": i.id, "actions": i.value["action_requests"]}
            for i in agent.get_state(config_de(thread_id)).interrupts]


CODE_FIL_PERIME = 410


def fil_perime(erreur: Exception) -> bool:
    """Vrai quand l'API refuse l'historique du fil : ses blocs de réflexion sont signés pour les outils et la
    consigne du jour où ils ont été écrits, et ne valent plus après une mise à jour (vu le 27/12/2026)."""
    return "Invalid `signature` in `thinking` block" in str(erreur)


def faire_tourner(thread_id: str, entree) -> dict:
    """Fait avancer le graphe jusqu'à la fin du tour ou jusqu'à une validation."""
    with verrous[thread_id]:
        evts = []
        try:
            for update in agent.stream(entree, config=config_de(thread_id), stream_mode="updates"):
                evts += evenements(update)
        except couts.BudgetDepasse as e:
            evts.append({"type": "erreur", "texte": f"⛔ {e}"})
        except Exception as e:      # le guichet doit toujours recevoir une réponse lisible, jamais une page d'erreur
            if fil_perime(e):
                raise HTTPException(CODE_FIL_PERIME, "Cette conversation date d'avant une mise à jour de Nestor "
                                    "et ne peut plus continuer.") from e
            raise HTTPException(502, f"Le modèle a refusé la demande : {type(e).__name__} : {str(e)[:300]}") from e
        connexion_store.execute("INSERT OR REPLACE INTO fils VALUES (?, ?)",
                                (thread_id, datetime.now().isoformat(timespec="seconds")))
        return {"evenements": evts, "validations": en_attente(thread_id)}


# --- Les routes : ce que les guichets peuvent demander -----------------------

class Message(BaseModel):
    texte: str


class Decisions(BaseModel):
    # {id_de_l_interruption: [{"type": "approve"} | {"type": "reject", "message": "..."}]}
    decisions: dict[str, list[dict]]


class Avis(BaseModel):
    positif: bool
    commentaire: str = ""


class Choix(BaseModel):
    acceptees: list[int]  # numéros des propositions acceptées


@app.get("/sante")
def sante():
    return {"ok": True}


@app.post("/fils/{thread_id}/messages")
def envoyer(thread_id: str, corps: Message):
    if en_attente(thread_id):
        raise HTTPException(409, "Une validation attend ta réponse sur ce fil.")
    return faire_tourner(thread_id, {"messages": [{"role": "user", "content": corps.texte}]})


@app.get("/fils/{thread_id}")
def etat_fil(thread_id: str):
    valeurs = agent.get_state(config_de(thread_id)).values or {}
    return {"messages": len(valeurs.get("messages", [])), "validations": en_attente(thread_id)}


@app.post("/fils/{thread_id}/validations")
def valider(thread_id: str, corps: Decisions):
    if not en_attente(thread_id):
        raise HTTPException(409, "Aucune validation en attente sur ce fil.")
    # Command(resume=...) renvoie tes décisions au point de pause.
    return faire_tourner(thread_id, Command(resume={i: {"decisions": d} for i, d in corps.decisions.items()}))


@app.get("/validations")
def toutes_les_validations():
    """Toutes les validations en attente, tous fils confondus (pour Telegram et le dashboard)."""
    fils = [r[0] for r in connexion_store.execute("SELECT thread_id FROM fils ORDER BY maj DESC")]
    return [{"thread_id": f, **v} for f in fils for v in en_attente(f)]


@app.post("/fils/{thread_id}/avis")
def donner_avis(thread_id: str, corps: Avis):
    """/bon ou /mauvais, 1er temps : renvoie les propositions du curateur."""
    if not corps.positif and not corps.commentaire.strip():
        raise HTTPException(400, "Dis ce qui n'allait pas.")
    etat = agent.get_state(config_de(thread_id)).values or {}
    messages = etat.get("messages", [])
    if not messages:
        raise HTTPException(400, "Rien à juger : pose d'abord une question.")
    # Un seul avis par échange (repéré par l'id de son dernier message).
    if store.get(("avis",), messages[-1].id):
        raise HTTPException(409, "Tu as déjà donné ton avis sur cet échange.")
    try:
        reflexion, operations = playbook.proposer(store, messages, corps.commentaire.strip(), corps.positif,
                                                  vus=playbook.ids_vus(etat))
    except couts.BudgetDepasse as e:
        raise HTTPException(402, str(e))
    store.put(("avis",), messages[-1].id, {"positif": corps.positif, "avis": corps.commentaire.strip()})
    propositions[thread_id] = operations
    lignes = playbook.lire(store)
    return {
        "diagnostic": reflexion.diagnostic,
        "etiquettes": [f"[{e.id}] {e.effet}, {e.niveau} ({playbook.BAREME[e.niveau]:g})" for e in reflexion.etiquettes],
        "propositions": [playbook.decrire(op, lignes) for op in operations],
    }


@app.post("/fils/{thread_id}/avis/choix")
def choisir(thread_id: str, corps: Choix):
    """/bon ou /mauvais, 2e temps : applique les propositions que tu acceptes."""
    operations = propositions.pop(thread_id, [])
    retirees = playbook.appliquer_choix(store, [op for i, op in enumerate(operations) if i in corps.acceptees])
    return {"retirees": [f"[{l.id}] {l.texte}" for l in retirees],
            "taille": len(playbook.lire(store)), "taille_max": playbook.TAILLE_MAX}


@app.get("/playbook")
def voir_playbook():
    return {"texte": playbook.formater(playbook.lire(store))}


@app.get("/cout")
def cout():
    return {"texte": couts.bilan(), "depense_eur": couts.COMPTEUR.depense_mois_eur(), "budget_eur": couts.BUDGET_EUR}


# --- Étape 6 : le dashboard (page web, accessible depuis l'iPhone via Tailscale) ---

@app.get("/")
def page():
    return FileResponse("web/index.html")


@app.get("/tableau")
def tableau():
    """Tout ce que le dashboard affiche, en un seul appel."""
    mois = datetime.now().strftime("%Y-%m")
    db = couts.COMPTEUR.db()
    par_agent = db.execute("""SELECT agent, SUM(cout_usd) FROM couts WHERE mois = ?
                              GROUP BY agent ORDER BY SUM(cout_usd) DESC""", (mois,)).fetchall()
    c = veille.db()
    articles = c.execute("""SELECT id, source, titre, lien, note, theme, resume, avis FROM veille
                            WHERE envoye = 1 AND note IS NOT NULL ORDER BY collecte DESC, note DESC LIMIT 15""").fetchall()
    banc = db.execute("SELECT * FROM banc ORDER BY date DESC LIMIT 5").fetchall() \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'banc'").fetchone() else []
    log = subprocess.run(["git", "log", "-8", "--format=%h|%ad|%s", "--date=short"],
                         capture_output=True, text=True).stdout.splitlines()
    return {
        "budget": {"depense": couts.COMPTEUR.depense_mois_eur(), "plafond": couts.BUDGET_EUR,
                   "alerte": couts.SEUIL_ALERTE, "mois": mois,
                   "par_agent": [{"agent": a, "eur": u * couts.TAUX_USD_EUR} for a, u in par_agent]},
        "veille": [dict(zip(["id", "source", "titre", "lien", "note", "theme", "resume", "avis"], a)) for a in articles],
        "banc": [dict(zip(["date", "mises_a_jour", "avant", "apres", "total", "cout", "verdict"], b)) for b in banc],
        "ameliorations": [dict(zip(["hash", "date", "titre"], l.split("|", 2))) for l in log],
        "validations": toutes_les_validations(),
    }


@app.get("/fils/{thread_id}/historique")
def historique(thread_id: str):
    """Les messages lisibles d'une conversation (toi / l'agent), pour le chat de la page."""
    valeurs = agent.get_state(config_de(thread_id)).values or {}
    sortie = []
    for m in valeurs.get("messages", []):
        if m.type == "human":
            sortie.append({"role": "toi", "texte": "\n".join(_texte(m.content))})
        elif m.type == "ai":
            texte = "\n".join(t for t in _texte(m.content) if t)
            if texte:
                sortie.append({"role": "agent", "texte": texte})
    return {"messages": sortie[-40:], "validations": en_attente(thread_id)}


class AvisVeille(BaseModel):
    avis: int   # +1 ou -1


@app.post("/veille/{id_article}/avis")
def avis_veille(id_article: int, corps: AvisVeille):
    veille.noter(id_article, 1 if corps.avis > 0 else -1)
    return {"ok": True}

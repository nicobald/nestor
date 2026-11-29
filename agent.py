"""Morceau 4 : validations humaines + vrai dossier de travail.

Nouveautés par rapport au morceau 3 :
- FilesystemBackend : les fichiers de l'agent sont écrits pour de vrai,
  mais uniquement dans ./workspace (il ne peut pas en sortir) ;
- interrupt_on : l'agent se met en PAUSE avant write_file / edit_file ;
- Command(resume=...) : on reprend le graphe avec ta décision.

Usage :
    uv run python agent.py              # conversation "principal"
    uv run python agent.py autre-sujet  # une autre conversation, séparée
"""

import sqlite3
import sys
from pathlib import Path
import asyncio
import os
from langchain_mcp_adapters.client import MultiServerMCPClient
from docker_sandbox import DockerSandbox
from documents_agent import documents

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StoreBackend
from dotenv import load_dotenv
from langchain.agents.middleware import TodoListMiddleware
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command

load_dotenv()  # charge ANTHROPIC_API_KEY depuis .env

# --- Le dossier de travail -------------------------------------------------
# virtual_mode=True : pour l'agent, "/" = ./workspace. Il ne peut ni remonter
# avec "../" ni viser un chemin absolu de ta machine.
WORKSPACE = Path("workspace")
WORKSPACE.mkdir(exist_ok=True)

# --- La mémoire (morceau 3) --------------------------------------------------
connexion = sqlite3.connect("agent.db", check_same_thread=False)
checkpointer = SqliteSaver(connexion)

# --- La mémoire long terme ---------------------------------------------------
# Le checkpointer garde UNE conversation. Le store garde ce qui doit survivre
# d'une conversation à l'autre : le fichier /memories/AGENTS.md.
# Même fichier agent.db, mais sa propre connexion : le store gère lui-même ses
# transactions (isolation_level=None) et se bloquerait sur celle du checkpointer.
connexion_store = sqlite3.connect("agent.db", check_same_thread=False, isolation_level=None)
store = SqliteStore(connexion_store)
store.setup()                   # crée la table la première fois

# Aiguillage : /memories/... → agent.db ; tout le reste → Docker.
backend = CompositeBackend(
    default=DockerSandbox(WORKSPACE),
    routes={"/memories/": StoreBackend(namespace=lambda rt: ("memoires",), store=store)},
)

# --- Les outils GitHub via MCP (étape 3) -------------------------------------
client_github = MultiServerMCPClient({
    "github": {
        "transport": "streamable_http",
        "url": "https://api.githubcopilot.com/mcp/",
        "headers": {
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "X-MCP-Toolsets": "issues",  # on ne charge QUE les outils d'issues
        },
    }
})


def rendre_synchrone(outil):
    """Les outils MCP sont asynchrones ; notre programme ne l'est pas. Adaptateur."""
    def version_sync(**arguments):
        return asyncio.run(outil.coroutine(**arguments))
    outil.func = version_sync
    return outil


outils_github = [rendre_synchrone(o) for o in asyncio.run(client_github.get_tools())]
print("🔌 Outils GitHub :", ", ".join(o.name for o in outils_github))

# Lecture libre (get_, list_, search_) ; tout le reste demande ta validation.
LECTURE = ("get_", "list_", "search_")
validation_github = {o.name: True for o in outils_github if not (o.name.startswith(LECTURE)) or o.name.endswith("_read")}

# --- Le sous-agent documents (étape 5) : voir documents_agent.py ------------

automatisation = {
    "name": "automatisation",
    "description": "Agit sur GitHub : lister, lire, créer ou commenter des issues du dépôt nicobald/test_agent.",
    "system_prompt": "Tu gères les issues GitHub du dépôt nicobald/test_agent. Réponds en français, brièvement.",
    "model": "anthropic:claude-haiku-5-5",
    "tools": outils_github,
    "interrupt_on": validation_github,
}

code = {
    "name": "code",
    "description": "Écrit et corrige du code, lance des commandes et des tests dans le bac à sable Docker.",
    "system_prompt": (
        "Tu es développeur. Ton dossier de travail est /workspace. Lance les tests avec "
        "execute, lis les erreurs, corrige, relance jusqu'à ce que tout passe. "
        "Réponds en français, brièvement."
    ),
    "model": "anthropic:claude-sonnet-5-5",
    "interrupt_on": {"execute": True, "write_file": True, "edit_file": True},
}

recherche = {
    "name": "recherche",
    "description": "Cherche sur le web des informations récentes et rend une synthèse courte avec les liens.",
    "system_prompt": (
        "Tu es un chercheur. Fais 2 à 4 recherches, puis rends une synthèse courte "
        "en français. Cite toujours tes sources avec leurs liens."
    ),
    "model": "anthropic:claude-haiku-5-5",
    "tools": [{"type": "web_search_20260318", "name": "web_search", "max_uses": 10}],
}
agent = create_deep_agent(
    model="anthropic:claude-sonnet-5-5",
    system_prompt=(
        "Tu es un assistant qui planifie avant d'agir. Réponds en français.\n"
        "Quand le sous-agent documents te répond, transmets sa réponse sans y ajouter "
        "tes propres connaissances : garde ses citations de pages, et s'il dit que les "
        "documents ne contiennent pas l'information, dis-le aussi.\n"
        "Ta mémoire long terme est le fichier /memories/AGENTS.md : c'est le seul fichier "
        "relu au début de chaque conversation. Écris-y (et nulle part ailleurs) ce que tu "
        "dois retenir sur l'utilisateur."
    ),
    backend=backend,
    store=store,
    memory=["/memories/AGENTS.md"],  # lu au début de chaque conversation
    checkpointer=checkpointer,  # obligatoire : il garde l'état pendant la pause
    # Les outils qui MODIFIENT quelque chose demandent ta validation.
    # Les outils de lecture (ls, read_file, glob, grep) restent libres.
    interrupt_on={"execute": True, "write_file": True, "edit_file": True},
    middleware=[TodoListMiddleware()],
    subagents=[recherche, automatisation, code, documents],
)

thread_id = sys.argv[1] if len(sys.argv) > 1 else "principal"
config = {"configurable": {"thread_id": thread_id}}


def afficher(update: dict) -> None:
    """Affiche chaque étape du graphe de façon lisible."""
    for noeud, contenu in update.items():
        if not isinstance(contenu, dict):  # ex. "__interrupt__", géré plus bas
            continue
        if noeud.startswith("HumanInTheLoop"):  # il renvoie le message déjà affiché
            continue
        for msg in contenu.get("messages", []):
            for appel in getattr(msg, "tool_calls", []) or []:
                print(f"  [{noeud}] 🔧 {appel['name']}")
                if appel["name"] == "write_todos":
                    for t in appel["args"].get("todos", []):
                        print(f"       - [{t.get('status')}] {t.get('content')}")
                if appel["name"] == "task":
                    print(f"       → délégué à : {appel['args'].get('subagent_type')}")
                    print(f"       → mission : {appel['args'].get('description')}")
            if msg.type != "ai":
                continue
            textes = (
                [msg.content] if isinstance(msg.content, str)
                else [b.get("text", "") for b in msg.content if b.get("type") == "text"]
            )
            for texte in filter(None, textes):
                print(f"\n🤖 {texte}\n")


def apercu(action: dict) -> None:
    """Montre ce que l'agent s'apprête à faire."""
    args = action["args"]
    print(f"\n⏸️  L'agent veut exécuter : {action['name']}")
    print(f"   fichier : {args.get('file_path')}")
    if action["name"] == "write_file":
        lignes = str(args.get("content", "")).splitlines()
        for ligne in lignes[:15]:
            print(f"   │ {ligne}")
        if len(lignes) > 15:
            print(f"   │ … ({len(lignes) - 15} lignes de plus)")
    elif action["name"] == "edit_file":
        print(f"   - remplace : {str(args.get('old_string', ''))[:300]!r}")
        print(f"   + par      : {str(args.get('new_string', ''))[:300]!r}")
    else:
        for cle, valeur in args.items():
            print(f"   {cle} : {str(valeur)[:300]}")


def demander_decisions(requete: dict) -> dict:
    """Pose la question pour chaque action en attente et construit la réponse."""
    decisions = []
    for action in requete["action_requests"]:
        apercu(action)
        choix = input("   Valider ? [o]ui / [n]on / ou tape une consigne : ").strip()
        if choix.lower() in {"o", "oui", "y", "yes", ""}:
            decisions.append({"type": "approve"})
        elif choix.lower() in {"n", "non", "no"}:
            decisions.append({"type": "reject", "message": "Refusé par l'utilisateur."})
        else:
            # Refus + explication : l'agent reçoit ta consigne et peut corriger.
            decisions.append({"type": "reject", "message": f"Refusé. Consigne : {choix}"})
    return {"decisions": decisions}


def executer(entree) -> None:
    """Fait tourner le graphe, puis gère les pauses jusqu'à la fin du tour."""
    while True:
        for update in agent.stream(entree, config=config, stream_mode="updates"):
            afficher(update)
        # Le graphe s'est arrêté : soit c'est fini, soit il attend une validation.
        interruptions = agent.get_state(config).interrupts
        if not interruptions:
            return
        # Reprise : Command(resume=...) renvoie ta décision au point de pause.
        # On associe chaque décision à l'id de son interruption.
        reponses = {i.id: demander_decisions(i.value) for i in interruptions}
        entree = Command(resume=reponses)


etat = agent.get_state(config)
deja = len(etat.values.get("messages", [])) if etat.values else 0
print(f"↩️  Reprise du thread '{thread_id}' ({deja} messages)." if deja
      else f"🆕 Nouveau thread '{thread_id}'.")
print(f"📁 Dossier de travail : {WORKSPACE.resolve()}")
print("Tape ta demande (ou 'quit' pour sortir).\n")

# Si le programme a été coupé PENDANT une pause, la validation est toujours
# en attente dans agent.db : on la reprend directement.
if etat.interrupts:
    print("⚠️  Une validation était en attente avant l'arrêt :")
    executer(Command(resume={i.id: demander_decisions(i.value) for i in etat.interrupts}))

while True:
    try:
        demande = input("toi > ").strip()
    except (EOFError, KeyboardInterrupt):
        break
    if demande.lower() in {"quit", "exit", "q"}:
        break
    if demande:
        executer({"messages": [{"role": "user", "content": demande}]})

connexion.close()
connexion_store.close()
print("À bientôt 👋")

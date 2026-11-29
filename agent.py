"""La boucle de chat avec l'orchestrateur.

L'agent lui-même (sous-agents, outils, prompt) est construit dans orchestrateur.py.

Usage :
    uv run python agent.py              # conversation "principal"
    uv run python agent.py autre-sujet  # une autre conversation, séparée
"""

import sqlite3
import sys

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command

from orchestrateur import WORKSPACE, construire_agent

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

agent = construire_agent(checkpointer, store)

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

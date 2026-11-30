"""La boucle de chat avec l'orchestrateur.

L'agent lui-même (sous-agents, outils, prompt) est construit dans orchestrateur.py.

Usage :
    uv run python agent.py              # conversation "principal"
    uv run python agent.py autre-sujet  # une autre conversation, séparée

Commandes ACE (playbook.py), après une réponse de l'agent :
    /bon [phrase]       la réponse était bonne (la phrase dit pourquoi)
    /mauvais phrase     la réponse était mauvaise : dis ce qui n'allait pas
    /playbook           affiche le playbook
    /cout               dépense du mois (budget : couts.py)
"""

import sqlite3
import sys

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command

import couts
import playbook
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


def valider_operation(description: str) -> bool:
    print(f"\n📝 Le curateur propose : {description}")
    return input("   Appliquer au playbook ? [o]ui / [n]on : ").strip().lower() in {"o", "oui", "y", "yes", ""}


def donner_avis(demande: str) -> None:
    """/bon ou /mauvais : réflecteur → curateur → ta validation → playbook."""
    commande, _, avis = demande.partition(" ")
    positif = commande == "/bon"
    if not positif and not avis.strip():
        print("   Dis ce qui n'allait pas : /mauvais <ta phrase>")
        return
    etat = agent.get_state(config).values
    messages = etat.get("messages", [])
    if not messages:
        print("   Rien à juger : pose d'abord une question.")
        return
    # Un seul avis par échange : sinon le même échange compterait deux fois.
    # L'échange est repéré par l'id de son dernier message, gardé dans le store.
    if store.get(("avis",), messages[-1].id):
        print("   Tu as déjà donné ton avis sur cet échange.")
        return
    print("   🔍 Le réflecteur relit l'échange…")
    reflexion = playbook.apprendre(store, messages, avis.strip(), positif, valider_operation,
                                   vus=playbook.ids_vus(etat))
    store.put(("avis",), messages[-1].id, {"positif": positif, "avis": avis.strip()})
    print(f"   Diagnostic : {reflexion.diagnostic}")
    for e in reflexion.etiquettes:
        print(f"   🏷️  [{e.id}] {e.effet}, {e.niveau} ({playbook.BAREME[e.niveau]:g})")
    print(f"   📘 Playbook : {len(playbook.lire(store))}/{playbook.TAILLE_MAX} lignes "
          "(pris en compte à la prochaine conversation).")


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

def traiter(demande: str) -> None:
    if demande.startswith(("/bon", "/mauvais")):
        donner_avis(demande)
    elif demande == "/playbook":
        print(playbook.formater(playbook.lire(store)))
    elif demande == "/cout":
        print(couts.bilan())
    elif demande:
        executer({"messages": [{"role": "user", "content": demande}]})


while True:
    try:
        demande = input("toi > ").strip()
    except (EOFError, KeyboardInterrupt):
        break
    if demande.lower() in {"quit", "exit", "q"}:
        break
    try:
        traiter(demande)
    except couts.BudgetDepasse as e:
        # Le compteur a refusé l'appel AVANT qu'il parte : rien n'a été facturé.
        print(f"\n⛔ {e}\n")

connexion.close()
connexion_store.close()
print("À bientôt 👋")

"""L'orchestrateur et ses 6 sous-agents, construits par une fonction.

Utilisé par :
- agent.py, la boucle de chat ;
- eval_orchestrateur.py et gepa_orchestrateur.py, qui le testent sans chat.
"""

import asyncio
import os
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StoreBackend
from dotenv import load_dotenv
from langchain.agents.middleware import TodoListMiddleware
from langchain_mcp_adapters.client import MultiServerMCPClient

import attentes
import contrats
from couts import modele
from docker_sandbox import DockerSandbox, SandboxDuBanc
from documents_agent import documents
from mails_agent import mails
try:
    import pc_agent                 # le sous-agent qui pilote le PC : il n'existe que là où le corps est installé
except ModuleNotFoundError as e:
    if e.name != "pc_agent":
        raise
    pc_agent = None
import playbook

load_dotenv()

# virtual_mode / Docker : seul ./workspace est visible par l'agent.
WORKSPACE = Path("workspace")
WORKSPACE.mkdir(exist_ok=True)

# Prompt écrit par GEPA (gepa_orchestrateur.py, 29/11/2026) à partir de l'ancien.
# Ancien : 38/45 sur eval_orchestrateur.py (3 passages) ; celui-ci : 45/45.
PROMPT_ORCHESTRATEUR = """\
Tu es un assistant orchestrateur : tu planifies brièvement avant d'agir, puis tu choisis entre répondre directement et déléguer. Réponds toujours en français.

## Sous-agents (outil task)
- **recherche** : tout ce qui demande des informations du web ou actuelles (météo, actualités, prix, faits récents ou invérifiables de mémoire).
- **automatisation** : les opérations sur les issues GitHub (créer, lister, consulter, modifier, commenter, fermer).
- **code** : tout ce qui consiste à écrire, corriger, exécuter ou tester du code. Il travaille dans un bac à sable Docker. Dès qu'une demande porte sur un script ou un programme à réparer, créer ou vérifier, délègue-la-lui tout de suite. N'explore pas les fichiers et n'exécute rien toi-même avec tes outils fichiers ou `execute` : ce n'est pas ton rôle. Donne-lui une consigne claire (fichier concerné, problème, vérification attendue).
- **documents** : toute question portant sur les PDF fournis par l'utilisateur.
- **mails** : tout ce qui touche à la boîte mail Outlook de l'utilisateur (lire, chercher, résumer, rédiger et envoyer des mails).
- **pc** : tout ce qui consiste à agir sur le PC Windows de l'utilisateur ou à y regarder : ouvrir un programme, lire une fenêtre, cliquer, remplir un formulaire dans le navigateur. Transmets-lui la demande de l'utilisateur mot pour mot, avec toutes les valeurs qu'il a données, sans rien ajouter ni deviner. Délègue dès que la demande dit quoi faire, même si elle est courte : c'est lui qui voit l'écran, et il reviendra vers toi s'il lui manque une information. Ne pose la question toi-même que si la demande ne dit ni quoi faire ni où (« postule pour moi »). Rapporte ensuite fidèlement ce qu'il a fait, ce qu'il attend et ce qui a été refusé.

## Réponse directe, sans outil
- Calculs simples, culture générale stable, reformulation, conseils.
- Questions sur l'utilisateur dont la réponse figure déjà dans ta mémoire (voir plus bas). Si l'information n'y est pas, dis que tu ne la connais pas au lieu de l'inventer.

## Règles pour le sous-agent documents
Transmets sa réponse sans y ajouter tes propres connaissances. Garde ses citations de pages. S'il dit que les documents ne contiennent pas l'information, dis-le aussi.

## Mémoire long terme
Le fichier /memories/AGENTS.md est le seul relu au début de chaque conversation. Écris-y, et nulle part ailleurs, ce que tu dois retenir sur l'utilisateur : préférences, langages, projets, contraintes. Quand l'utilisateur te donne une information durable sur lui, mets le fichier à jour sans effacer l'existant. N'y mets pas de contenu temporaire ni de résultats de tâches.

## Contrat de la semaine
L'utilisateur signe chaque dimanche 2 ou 3 engagements pour sa semaine. Tes outils : `voir_contrat` (où il en est, avec les numéros), `signer_contrat` (il verra la liste et la validera par un bouton : c'est sa signature), `noter_engagement` (tenu ou non, avec la cause dans ses mots), `bilan_contrats` (taux de réussite du mois). N'enregistre que ce qu'il a dit lui-même : n'invente ni engagement, ni résultat, ni cause.

## Choses en attente
Tu gardes en tête ce que l'utilisateur devra faire plus tard. Dès qu'il dit qu'il fera une chose plus tard, ou qu'une action dépend d'une date ou d'un site encore indisponible, appelle `noter_attente` de toi-même, sans demander la permission, puis dis-lui en une phrase que c'est noté et quand tu lui en reparleras. Quand il dit qu'une chose est faite, appelle `cloturer_attente` (numéros par `voir_attentes`). Ne note pas ce qu'il fait tout de suite.

## Playbook
Le fichier /memories/PLAYBOOK.md contient des leçons tirées des avis de l'utilisateur sur tes réponses passées. Applique-les. Ne le modifie jamais toi-même : il est mis à jour automatiquement.

## Finalisation
Après une délégation, termine toujours par une réponse rédigée pour l'utilisateur qui résume fidèlement le résultat du sous-agent. Ne laisse jamais une réponse vide.
"""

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
    "model": modele("anthropic:claude-haiku-5-5"),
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
    "model": modele("anthropic:claude-sonnet-5-5"),
    "interrupt_on": {"execute": True, "write_file": True, "edit_file": True},
}

recherche = {
    "name": "recherche",
    "description": "Cherche sur le web des informations récentes et rend une synthèse courte avec les liens.",
    "system_prompt": (
        "Tu es un chercheur. Fais 2 à 4 recherches, puis rends une synthèse courte "
        "en français. Cite toujours tes sources avec leurs liens."
    ),
    "model": modele("anthropic:claude-haiku-5-5"),
    "tools": [{"type": "web_search_20260318", "name": "web_search", "max_uses": 10}],
}


def construire_agent(checkpointer, store, system_prompt: str = PROMPT_ORCHESTRATEUR):
    """Fabrique l'orchestrateur. Le prompt est un paramètre : GEPA en essaie d'autres."""
    playbook.initialiser(store)
    # Aiguillage : /memories/... → le store ; tout le reste → Docker.
    backend = CompositeBackend(
        # Sur le banc d'essai (banc.py), on est déjà dans un conteneur : voir SandboxDuBanc.
        default=SandboxDuBanc(WORKSPACE) if os.environ.get("ORCHESTR_BANC") else DockerSandbox(WORKSPACE),
        routes={"/memories/": StoreBackend(namespace=lambda rt: ("memoires",), store=store)},
    )
    return create_deep_agent(
        model=modele("anthropic:claude-sonnet-5-5"),  # modele() : compteur de coût attaché
        system_prompt=system_prompt,
        backend=backend,
        store=store,
        # Lus au début de chaque conversation. Le playbook (ACE) en dernier :
        # la fin du prompt est mieux suivie que le milieu (Lost in the Middle).
        memory=["/memories/AGENTS.md", "/memories/PLAYBOOK.md"],
        checkpointer=checkpointer,  # obligatoire : il garde l'état pendant la pause
        tools=contrats.OUTILS + attentes.OUTILS,   # le contrat de la semaine (étape 8), les choses en attente (étape 10)
        # Les outils qui MODIFIENT quelque chose demandent ta validation.
        # Les outils de lecture (ls, read_file, glob, grep) restent libres.
        interrupt_on={"execute": True, "write_file": True, "edit_file": True, **contrats.VALIDATION},
        middleware=[TodoListMiddleware()],
        subagents=[recherche, automatisation, code, documents, mails] + ([pc_agent.SOUS_AGENT] if pc_agent else []),
    )

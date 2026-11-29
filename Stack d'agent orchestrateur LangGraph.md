# Stack d'agent orchestrateur LangGraph

Nov 20, 2026 · @nicolas

## Objectif et principes

Le but : un agent généraliste en LangGraph, piloté depuis le terminal, qui reçoit une demande, la découpe en tâches et les confie à des sous-agents spécialisés. Il couvre quatre domaines : code et fichiers, recherche web, automatisation perso, documents et données.

Quatre principes guident les choix :

- **Une brique par couche.** Un seul harness, une seule mémoire, un seul moteur d'inférence locale. Deux briques qui font le même travail se gênent.
- **Le bon modèle au bon endroit.** Claude Sonnet décide, Claude Haiku exécute les tâches simples, le modèle local traite le volume. C'est ce qui garde la facture dans les 100 $ mensuels de crédits API du plan Max.
- **L'humain valide ce qui est risqué.** L'agent travaille seul, mais s'arrête avant d'exécuter une commande, d'écrire un fichier ou d'envoyer un message.
- **On construit par petites étapes testées.** Chaque sous-agent est ajouté et vérifié avant le suivant.

## Vue d'ensemble

&#91;embedded content: architecture · orchestrateur, 4 sous-agents, couche commune\]

Tu parles à l'orchestrateur, et lui seul choisit quel sous-agent travaille. Tous passent par la même couche de mémoire, de validations et de traces.

## Choix par couche

Le cœur de la stack est deepagents : il apporte d'office la planification, le système de fichiers, les sous-agents et le résumé du contexte, et c'est un graphe LangGraph compilé.

| Couche | Choix | Pourquoi | Écarté pour l'instant |
| --- | --- | --- | --- |
| Harness | [deepagents](https://docs.langchain.com/oss/python/deepagents/customization) (`create_deep_agent`) | Construit sur LangGraph, donc dans la continuité de ton agent ; todo-list, fichiers, sous-agents et `interrupt_on` inclus | DeepSeek Harness (TypeScript), OpenClaw, Hermes : ce sont aussi des harness, ils feraient doublon |
| Orchestrateur | Claude Sonnet via l'API | Planifie, choisit le bon sous-agent, synthétise ; le tool calling fiable compte plus que tout ici | Un modèle local en orchestrateur : trop d'erreurs de délégation |
| Sous-agents légers | Claude Haiku | Rapide et peu cher pour la recherche et l'automatisation | — |
| Modèle local | Ollama, modèle de 9 à 14B avec tool calling, MTP activé | Tient dans 16 Go de VRAM ; gratuit pour les résumés et embeddings en volume | vLLM ou SGLang : utiles à plusieurs utilisateurs, pas pour un usage solo |
| Outils | Serveurs MCP + tools Python simples | Un standard : un serveur MCP marche dans n'importe quel harness | Écrire un wrapper maison pour chaque API |
| Savoir-faire | Skills (dossiers `SKILL.md`) | Chargées seulement quand une tâche en a besoin, elles ne remplissent pas le contexte | Tout mettre dans le prompt système |
| Exécution de code | Conteneur Docker | L'agent peut casser son bac à sable, pas ta machine | Exécuter directement sur l'hôte |

Le choix du modèle local exact reste ouvert : prends celui qui tient dans ta VRAM avec une quantization Q4 et qui gère bien les appels d'outils.

## Les quatre sous-agents

Chaque sous-agent a un rôle étroit, ses propres outils et son modèle. L'orchestrateur ne voit que leur résultat, ce qui garde son contexte propre.

| Sous-agent | Modèle | Outils | Validation avant |
| --- | --- | --- | --- |
| Code | Claude Sonnet | Fichiers du workspace, shell dans Docker | Toute commande, toute écriture |
| Recherche | Claude Haiku | Recherche web, lecture de pages | Rien (lecture seule) |
| Automatisation | Claude Haiku | MCP GitHub, agenda, mails | Envoi d'un mail, création d'issue ou d'événement |
| Documents | Ollama local | Recherche RAG dans tes documents | Rien (lecture seule) |

### Code

Il lit le repo, propose un plan, modifie les fichiers et lance les tests dans un conteneur. Le workspace est monté dans le conteneur : l'agent ne voit que ce dossier. C'est le sous-agent le plus risqué, donc celui qui a le plus de validations.

### Recherche

Il cherche, lit trois à cinq pages et rend une synthèse courte avec les liens. Haiku suffit : la tâche demande de la lecture, pas un raisonnement long. Donne-lui une consigne stricte de citer ses sources.

### Automatisation

Il agit sur tes services via MCP. Commence avec un seul serveur, GitHub, avant d'ajouter l'agenda et les mails. Chaque serveur MCP ajoute des outils : n'en charge que ceux dont la tâche a besoin.

### Documents

Il répond à partir de tes PDF et notes. Les documents sont découpés, transformés en embeddings par un modèle Ollama et rangés dans une base vectorielle locale (Chroma ou Qdrant). Tout reste sur ta machine, et le volume ne coûte rien en crédits.

## Mémoire, validations, traces

Ces trois briques sont partagées par tous les sous-agents : elles se règlent une fois, au niveau de l'orchestrateur.

### Mémoire

- **Court terme : un checkpointer SQLite.** Chaque conversation a un `thread_id` ; l'agent reprend où il s'était arrêté, même après un redémarrage. Le checkpointer est aussi obligatoire pour les validations : c'est lui qui garde l'état pendant la pause.
- **Long terme : un dossier `/memories/`.** Avec un `CompositeBackend`, ce chemin est routé vers le Store LangGraph et le reste vers le workspace. L'agent y écrit tes préférences et ce qu'il apprend, en fichiers lisibles.
- **Plus tard, si besoin : Mem0.** Seulement si la mémoire en fichiers ne suffit plus (beaucoup de faits, recherche sémantique).

### Validations

`interrupt_on` met l'agent en pause avant un outil donné. Tu vois l'action prévue, tu acceptes, modifies ou refuses, puis il reprend. Les sous-agents héritent de cette config par défaut, sauf s'ils définissent la leur.

À protéger dès le début : `execute` (shell), `write_file`, `edit_file`, et chaque outil MCP qui envoie ou crée quelque chose. Les outils de lecture restent libres, sinon l'agent te dérange à chaque pas.

### Traces

LangSmith enregistre chaque appel de modèle et d'outil, sous-agents compris, avec les tokens consommés. C'est le seul moyen de comprendre pourquoi l'orchestrateur a choisi tel sous-agent. Il faut une clé LangSmith gratuite et deux variables d'environnement (`LANGSMITH_TRACING`, `LANGSMITH_API_KEY`).

## Répartition des modèles et budget

Le plan Max inclut 100 $ par mois de crédits pour l'API Claude, à réclamer en liant une organisation Claude Console à ton plan ([support Claude](https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans)). Les crédits non utilisés expirent en fin de cycle, et ils ne couvrent pas Claude Code ni les apps Claude.

La règle de répartition :

- **Sonnet** : décider, découper, écrire du code. Peu d'appels, mais ceux qui comptent.
- **Haiku** : chercher, lire, appeler un outil MCP, reformuler. Beaucoup d'appels courts.
- **Local** : tout ce qui touche au volume, comme les embeddings, le résumé de longs documents ou le tri. Coût nul en crédits.

Trois réglages limitent la dépense :

1. Le résumé automatique du contexte de deepagents, qui évite de renvoyer tout l'historique à chaque tour.
2. Le cache de prompt de Claude, qui rend moins cher un prompt système répété à chaque appel.
3. Un plafond de dépense dans la Console, pour qu'une boucle infinie ne vide pas les crédits.

Je n'ai pas chiffré la consommation : elle dépend de tes tâches. Suis-la dans la Console pendant la première semaine, puis ajuste qui fait quoi.

## Plan de construction

Six étapes, chacune avec un critère simple pour savoir qu'elle est finie avant de passer à la suivante.

1. **Orchestrateur seul.** `create_deep_agent` avec Sonnet, le checkpointer SQLite et `interrupt_on`, lancé dans une boucle de chat dans le terminal.
   - Fini quand : il planifie une tâche en todo-list, écrit un fichier après ta validation, et se souvient de la conversation après un redémarrage.
2. **Sous-agent recherche.** Un outil de recherche web, Haiku comme modèle.
   - Fini quand : à une question d'actualité, l'orchestrateur délègue tout seul et rend une réponse avec des liens.
3. **Sous-agent automatisation.** Un premier serveur MCP (GitHub) chargé avec `langchain-mcp-adapters`.
   - Fini quand : il liste tes issues ouvertes, et te demande avant d'en créer une.
4. **Sous-agent code en sandbox.** Le workspace monté dans un conteneur Docker, le shell exécuté dedans.
   - Fini quand : il lance les tests d'un petit projet et corrige une erreur, sans rien toucher hors du conteneur.
5. **Sous-agent documents.** Ingestion de tes PDF, embeddings Ollama, base vectorielle locale.
   - Fini quand : il répond à une question sur un document en citant le passage.
6. **Traces et amélioration.** LangSmith activé, puis une vingtaine de tâches de test et GEPA pour améliorer les prompts.
   - Fini quand : tu peux mesurer si une modification de prompt améliore le score sur tes tâches.

Le squelette de l'étape 1, étendu avec les sous-agents :

```python
from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StoreBackend
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore

recherche = {"name": "recherche", "description": "Recherche web et synthèse",
             "model": "anthropic:claude-haiku-5-5", "tools": [web_search]}

agent = create_deep_agent(
    model="anthropic:claude-sonnet-5-5",
    subagents=[recherche],
    backend=CompositeBackend(
        default=FilesystemBackend(root_dir="./workspace"),
        routes={"/memories/": StoreBackend(store=InMemoryStore())},
    ),
    checkpointer=SqliteSaver.from_conn_string("agent.db"),
    interrupt_on={"execute": True, "write_file": True, "edit_file": True},
)
```

`web_search` est à écrire. Pour une mémoire long terme qui survit aux redémarrages, remplace plus tard `InMemoryStore` par un Store persistant.

## Pièges à éviter

- **Trop de sous-agents trop tôt.** Avec dix sous-agents aux descriptions floues, l'orchestrateur choisit mal. Commence avec deux, et donne à chacun une description précise de ce qu'il fait et ne fait pas.
- **Trop d'outils chargés.** Un serveur MCP peut exposer des dizaines d'outils, qui remplissent le contexte et embrouillent le modèle. Ne donne à chaque sous-agent que les outils de son rôle.
- **Le modèle local en orchestrateur.** Un modèle de 9 à 14B se trompe plus souvent dans la délégation et les appels d'outils. Garde-le pour les tâches bornées.
- **Exécuter du code hors sandbox.** Une commande mal comprise peut effacer des fichiers. Le shell tourne dans Docker, et les validations restent actives.
- **Des secrets dans le contexte.** Ne mets jamais une clé API dans un prompt ou un fichier que l'agent lit : utilise des variables d'environnement.
- **Faire confiance au contenu lu.** Une page web ou un mail peut contenir des instructions cachées (injection de prompt). Les validations sur les outils qui envoient ou exécutent sont ta protection.
- **Avancer sans traces.** Sans LangSmith, un mauvais choix de sous-agent est impossible à comprendre. Active-le dès qu'il y a deux sous-agents.

## Pour aller plus loin

Une fois les six étapes faites, trois directions possibles, sans ordre imposé :

- **Améliorer sans réentraîner** : ACE, un « playbook » que l'agent enrichit après chaque tâche ; marche avec Claude comme en local.
- **Entraîner le modèle local sur tes tâches** : OpenPipe ART, du RL pour agents LangGraph, ou Unsloth pour un fine-tuning LoRA sur ton GPU.
- **Accélérer le local** : le décodage spéculatif (MTP, DFlash) dans Ollama et llama.cpp.

### Sources

- [Deep Agents — customization (docs LangChain)](https://docs.langchain.com/oss/python/deepagents/customization)
- [create\_deep\_agent — référence API](https://reference.langchain.com/python/deepagents/graph/create_deep_agent)
- [Monthly API credits for Max, Ultra, and Team plans (support Claude)](https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans)
- [LangGraph — observabilité avec LangSmith](https://docs.langchain.com/oss/python/langgraph/observability.md)
- [GEPA](https://github.com/gepa-ai/gepa) · [ACE](https://github.com/ace-agent/ace) · [OpenPipe ART](https://github.com/OpenPipe/ART)

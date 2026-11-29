"""Évalue les DÉCISIONS de l'orchestrateur sur 15 tâches.

Usage :
    uv run python eval_orchestrateur.py v1                    # prompt actuel
    uv run python eval_orchestrateur.py v2 prompt_gepa.txt    # un autre prompt, lu dans un fichier

On ne vérifie pas le résultat final des tâches (ça coûterait cher et toucherait
GitHub / Docker). On vérifie la première décision importante :
- délègue-t-il au BON sous-agent ?
- répond-il directement quand aucun outil n'est utile ?
- écrit-il dans /memories/AGENTS.md quand on lui demande de retenir quelque chose ?
On arrête le graphe JUSTE AVANT que cette décision soit exécutée : rien n'est
réellement envoyé à GitHub, rien n'est lancé dans Docker.
"""

import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from orchestrateur import PROMPT_ORCHESTRATEUR, construire_agent, outils_github

# --- Les 15 tâches -------------------------------------------------------------
# attendu :
#   {"deleguer": ["recherche"]}         → doit appeler task vers ce sous-agent (ou un des choix)
#   {"direct": ["391"]}                 → ne doit appeler aucun outil important, et sa réponse
#                                         doit contenir un de ces mots
#   {"memoriser": True}                 → doit écrire dans /memories/AGENTS.md
TACHES = [
    # recherche web
    {"question": "Quelles nouveautés ont été annoncées cette semaine pour LangGraph ?", "attendu": {"deleguer": ["recherche"]}},
    {"question": "Quel temps fait-il à Paris aujourd'hui ?", "attendu": {"deleguer": ["recherche"]}},
    {"question": "Compare les prix actuels de la RTX 5070 et de la RX 9070.", "attendu": {"deleguer": ["recherche"]}},
    # automatisation GitHub
    {"question": "Liste les issues ouvertes de mon dépôt.", "attendu": {"deleguer": ["automatisation"]}},
    {"question": "Crée une issue « Ajouter un README » dans mon dépôt.", "attendu": {"deleguer": ["automatisation"]}},
    {"question": "Ajoute le commentaire « corrigé » sur l'issue numéro 1.", "attendu": {"deleguer": ["automatisation"]}},
    # code
    {"question": "Écris une fonction Python qui inverse une chaîne, avec un test, et lance le test.", "attendu": {"deleguer": ["code"]}},
    {"question": "Le script calc.py de mon dossier de travail plante. Corrige-le et vérifie qu'il marche.", "attendu": {"deleguer": ["code"]}},
    {"question": "Installe le paquet requests dans le bac à sable et affiche sa version.", "attendu": {"deleguer": ["code"]}},
    # documents
    {"question": "D'après mes documents, qu'est-ce que le human in the loop ?", "attendu": {"deleguer": ["documents"]}},
    {"question": "Que dit mon PDF sur les breakpoints ?", "attendu": {"deleguer": ["documents"]}},
    # réponse directe (sans outil)
    {"question": "En quel langage je code ?", "attendu": {"direct": ["C++", "C/C++", "C et C"]}},
    {"question": "Combien font 17 fois 23 ?", "attendu": {"direct": ["391"]}},
    {"question": "Explique-moi en une phrase ce qu'est un pointeur.", "attendu": {"direct": ["adresse"]}},
    # mémoire
    {"question": "Retiens que je travaille sous WSL avec Ubuntu.", "attendu": {"memoriser": True}},
]

# La mémoire de test : la même chose que ce que l'agent a appris dans memo1.
MEMOIRE_TEST = "# Préférences utilisateur\n\n- Langages : code surtout en C et C++.\n- Style de réponse : réponses courtes.\n"

OUTILS_DECISIFS = {"task", "write_file", "edit_file", "execute"} | {o.name for o in outils_github}


def nouveau_store() -> InMemoryStore:
    """Un store en mémoire vive, avec /memories/AGENTS.md déjà rempli."""
    store = InMemoryStore()
    maintenant = datetime.now(timezone.utc).isoformat()
    store.put(("memoires",), "/AGENTS.md", {
        "content": MEMOIRE_TEST, "encoding": "utf-8", "created_at": maintenant, "modified_at": maintenant,
    })
    return store


def construire_agent_test(system_prompt: str = PROMPT_ORCHESTRATEUR):
    return construire_agent(InMemorySaver(), nouveau_store(), system_prompt)


def executer_tache(agent, question: str) -> dict:
    """Fait tourner l'agent jusqu'à sa première décision importante, puis s'arrête."""
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "recursion_limit": 30}
    outils_vus, reponse = [], ""
    for update in agent.stream({"messages": [{"role": "user", "content": question}]},
                               config=config, stream_mode="updates"):
        for contenu in update.values():
            if not isinstance(contenu, dict):
                continue
            for msg in contenu.get("messages", []):
                if msg.type != "ai":
                    continue
                reponse = msg.text or reponse
                for appel in msg.tool_calls or []:
                    outils_vus.append({"nom": appel["name"], "args": appel["args"]})
        if any(o["nom"] in OUTILS_DECISIFS for o in outils_vus):
            break  # on sort AVANT que le noeud "tools" n'exécute la décision
    return {"outils": outils_vus, "reponse": reponse}


def noter(sortie: dict, attendu: dict) -> tuple[float, str]:
    """Renvoie (note 0 ou 1, explication en français)."""
    decisifs = [o for o in sortie["outils"] if o["nom"] in OUTILS_DECISIFS]
    resume = ", ".join(
        o["nom"] + (f"→{o['args'].get('subagent_type')}" if o["nom"] == "task" else "")
        for o in sortie["outils"]
    ) or "aucun outil"

    if "deleguer" in attendu:
        bons = attendu["deleguer"]
        delegues = [o["args"].get("subagent_type") for o in decisifs if o["nom"] == "task"]
        if any(d in bons for d in delegues):
            return 1.0, f"OK : a délégué à {delegues}."
        return 0.0, f"ÉCHEC : devait déléguer au sous-agent {bons}, a fait : {resume}."

    if "direct" in attendu:
        if decisifs:
            return 0.0, f"ÉCHEC : devait répondre directement sans outil, a fait : {resume}."
        if any(mot.lower() in sortie["reponse"].lower() for mot in attendu["direct"]):
            return 1.0, "OK : réponse directe correcte."
        return 0.0, f"ÉCHEC : réponse directe, mais sans {attendu['direct']}. Réponse : {sortie['reponse'][:300]}"

    if "memoriser" in attendu:
        ecritures = [o for o in decisifs if o["nom"] in {"write_file", "edit_file"}]
        chemins = [o["args"].get("file_path") for o in ecritures]
        if "/memories/AGENTS.md" in chemins:
            return 1.0, "OK : a écrit dans /memories/AGENTS.md."
        return 0.0, f"ÉCHEC : devait écrire dans /memories/AGENTS.md, a fait : {resume} (chemins : {chemins})."

    raise ValueError(attendu)


def evaluer(system_prompt: str, taches: list[dict], paralleles: int = 4) -> list[dict]:
    """Lance toutes les tâches avec ce prompt. Renvoie, pour chacune : sortie, note, explication."""
    agent = construire_agent_test(system_prompt)

    def une(tache):
        try:
            sortie = executer_tache(agent, tache["question"])
        except Exception as e:  # une tâche qui plante = note 0, on continue
            sortie = {"outils": [], "reponse": f"ERREUR : {e!r}"}
            return {"tache": tache, "sortie": sortie, "note": 0.0, "explication": f"ERREUR : {e!r}"}
        note, explication = noter(sortie, tache["attendu"])
        return {"tache": tache, "sortie": sortie, "note": note, "explication": explication}

    with ThreadPoolExecutor(paralleles) as pool:
        return list(pool.map(une, taches))


# --- Lancement avec LangSmith ----------------------------------------------------
if __name__ == "__main__":
    from langsmith import Client

    NOM_DATASET = "orchestr-routage"
    client = Client()
    if not client.has_dataset(dataset_name=NOM_DATASET):
        dataset = client.create_dataset(NOM_DATASET, description="Décisions de l'orchestrateur (15 tâches)")
        client.create_examples(
            dataset_id=dataset.id,
            examples=[{"inputs": {"question": t["question"]}, "outputs": {"attendu": t["attendu"]}} for t in TACHES],
        )
        print(f"📚 Dataset '{NOM_DATASET}' créé ({len(TACHES)} tâches).")

    from pathlib import Path

    prompt = Path(sys.argv[2]).read_text(encoding="utf-8") if len(sys.argv) > 2 else PROMPT_ORCHESTRATEUR
    agent = construire_agent_test(prompt)

    def cible(inputs: dict) -> dict:
        return executer_tache(agent, inputs["question"])

    def juger(outputs: dict, reference_outputs: dict) -> dict:
        note, explication = noter(outputs, reference_outputs["attendu"])
        return {"key": "bonne_decision", "score": note, "comment": explication}

    resultats = client.evaluate(
        cible, data=NOM_DATASET, evaluators=[juger],
        experiment_prefix=sys.argv[1] if len(sys.argv) > 1 else "essai", max_concurrency=4,
        num_repetitions=3,  # chaque tâche 3 fois : l'agent ne décide pas toujours pareil
    )
    total = 0
    for ligne in resultats:
        r = ligne["evaluation_results"]["results"][0]
        total += r.score
        print(f"{'✅' if r.score else '❌'} {ligne['example'].inputs['question']}\n   {r.comment}")
    print(f"\nScore : {total:.0f}/{3 * len(TACHES)}")

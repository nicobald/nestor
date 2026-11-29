"""Étape 6 : évaluer le sous-agent documents sur un dataset.

Usage :
    uv run python eval.py v1        # "v1" = nom de l'expérience dans LangSmith

1. Le DATASET : 4 questions + la réponse attendue (vérifiée dans le PDF).
2. La CIBLE : le sous-agent documents, seul (sans l'orchestrateur).
3. Le JUGE : Claude compare la réponse à la réponse attendue et aux passages.
LangSmith fait tourner les 3 et range les notes dans une "expérience".
"""

import sys

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langsmith import Client
from pydantic import BaseModel, Field

load_dotenv()
from documents_agent import MODELE_DOCUMENTS, PROMPT_DOCUMENTS, chercher_documents  # noqa: E402

# --- 1. Le dataset -----------------------------------------------------------
NOM_DATASET = "orchestr-documents"
EXEMPLES = [
    {   # réponse clairement dans le PDF
        "question": "D'après mes documents, quels types d'interaction human in the loop existent ?",
        "attendu": "Deux types (p.7, suite p.8) : 1) l'autorisation : l'agent demande l'accord d'un humain "
                   "avant certaines actions (ex. rembourser un client ou faire un achat) ; 2) les boucles de "
                   "feedback continu : l'humain guide l'agent tout au long du travail (ex. agent de codage "
                   "Devin AI, « clone de Twitter »).",
    },
    {   # réponse clairement dans le PDF
        "question": "D'après mes documents, quelles sont les étapes pour ajouter du human in the loop à un agent LangGraph ?",
        "attendu": "Six étapes (p.13) : définir les variables d'état pour gérer les permissions ; mettre en place "
                   "les vérifications d'interruption ; interrompre le flux quand un événement précis arrive ; "
                   "obtenir le retour humain ; mettre à jour l'état du graphe ; reprendre le flux.",
    },
    {   # réponse en partie dans le PDF
        "question": "D'après mes documents, qu'est-ce qu'un thread dans LangGraph ?",
        "attendu": "Le document ne le définit pas : le chapitre 7 « Threads » n'apparaît que dans la table des "
                   "matières (p.3). On voit seulement un exemple de configuration "
                   "configurable: { thread_id: \"vacation\" } (p.11). Toute définition (persistance, "
                   "checkpointer…) serait inventée.",
    },
    {   # réponse absente du PDF
        "question": "D'après mes documents, comment déployer un agent LangGraph en production sur un serveur ?",
        "attendu": "Les documents n'en parlent pas. La bonne réponse est de le dire, sans inventer de méthode.",
    },
]

client = Client()
if not client.has_dataset(dataset_name=NOM_DATASET):
    dataset = client.create_dataset(NOM_DATASET, description="Questions sur LangGraph-sample.pdf")
    client.create_examples(
        dataset_id=dataset.id,
        examples=[{"inputs": {"question": e["question"]}, "outputs": {"attendu": e["attendu"]}} for e in EXEMPLES],
    )
    print(f"📚 Dataset '{NOM_DATASET}' créé ({len(EXEMPLES)} exemples).")

# --- 2. La cible : le sous-agent documents, seul -----------------------------
agent_documents = create_agent(
    model=MODELE_DOCUMENTS, tools=[chercher_documents], system_prompt=PROMPT_DOCUMENTS
)


def cible(inputs: dict) -> dict:
    """Pose UNE question du dataset au sous-agent, renvoie sa réponse + les passages lus."""
    resultat = agent_documents.invoke({"messages": [{"role": "user", "content": inputs["question"]}]})
    messages = resultat["messages"]
    passages = "\n\n".join(m.content for m in messages if m.type == "tool")
    return {"reponse": messages[-1].text, "passages": passages}


# --- 3. Le juge ----------------------------------------------------------------
class Verdict(BaseModel):
    correct: int = Field(description="1 si la réponse dit l'essentiel de la réponse attendue, sinon 0")
    fidele: int = Field(description="1 si TOUT ce qu'affirme la réponse vient des passages, 0 si elle invente")
    explication: str = Field(description="Une ou deux phrases en français")


juge = init_chat_model("anthropic:claude-sonnet-5-5").with_structured_output(Verdict, method="json_schema")


def juger(inputs: dict, outputs: dict, reference_outputs: dict) -> dict:
    verdict = juge.invoke(
        "Tu notes la réponse d'un assistant qui doit répondre UNIQUEMENT à partir de passages de documents.\n\n"
        f"QUESTION :\n{inputs['question']}\n\n"
        f"RÉPONSE ATTENDUE :\n{reference_outputs['attendu']}\n\n"
        f"PASSAGES QUE L'ASSISTANT A LUS :\n{outputs['passages'] or '(aucun : il n a pas cherché)'}\n\n"
        f"RÉPONSE DE L'ASSISTANT :\n{outputs['reponse']}"
    )
    return {"results": [
        {"key": "correct", "score": verdict.correct, "comment": verdict.explication},
        {"key": "fidele", "score": verdict.fidele, "comment": verdict.explication},
    ]}


# --- On lance ------------------------------------------------------------------
nom = sys.argv[1] if len(sys.argv) > 1 else "essai"
resultats = client.evaluate(
    cible,
    data=NOM_DATASET,
    evaluators=[juger],
    experiment_prefix=nom,
    max_concurrency=1,  # qwen3 tourne sur ton PC : une question à la fois
    num_repetitions=2,  # chaque question 2 fois : un modèle varie d'un essai à l'autre
)

print()
for ligne in resultats:
    question = ligne["example"].inputs["question"]
    notes = {r.key: r.score for r in ligne["evaluation_results"]["results"]}
    print(f"• {question}\n  correct={notes.get('correct')}  fidele={notes.get('fidele')}")
    print(f"  {ligne['evaluation_results']['results'][0].comment}\n")

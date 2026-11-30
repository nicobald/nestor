"""Le sous-agent documents (étape 5), dans son propre fichier.

Il est utilisé à deux endroits :
- agent.py, qui le donne à l'orchestrateur ;
- eval.py, qui le teste tout seul sur le dataset.
Comme les deux importent ce fichier, on évalue toujours le VRAI prompt.
"""

from langchain_core.tools import tool
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_ollama import OllamaEmbeddings

from couts import modele

MODELE_DOCUMENTS = "anthropic:claude-haiku-5-5"  # avant : "ollama:qwen3:8b" (local)

PROMPT_DOCUMENTS = (
    "Utilise chercher_documents pour trouver les passages utiles. Réponds en français, "
    "uniquement à partir de ces passages, et cite à chaque fois la source et la page, "
    "par exemple (LangGraph-sample.pdf p.6). Si les passages ne contiennent pas la réponse, dis-le.\n\n"
    "Règles de précision :\n"
    "- N'ajoute AUCUN exemple, détail ou explication qui n'est pas écrit dans les passages, "
    "même si tu le sais par ailleurs. Mieux vaut une réponse courte qu'une réponse enjolivée.\n"
    "- Chaque phrase de ta réponse doit pouvoir être retrouvée dans un passage précis.\n"
    "- Une table des matières n'est pas une explication : un titre de chapitre prouve seulement "
    "que le sujet existe dans le livre, pas ce qu'il dit.\n"
    "- Si la réponse n'est que partielle, sépare clairement ce que disent les passages "
    "et ce qu'ils ne disent pas."
)

base_documents = InMemoryVectorStore.load("documents.vec", OllamaEmbeddings(model="nomic-embed-text"))


@tool
def chercher_documents(question: str) -> str:
    """Cherche dans les documents PDF de l'utilisateur les passages qui répondent à la question."""
    resultats = base_documents.similarity_search(question, k=4)
    return "\n\n".join(
        f"[{d.metadata['source']} p.{d.metadata['page']}]\n{d.page_content}" for d in resultats
    )


documents = {
    "name": "documents",
    "description": "Répond aux questions sur les documents PDF de l'utilisateur, en citant la page.",
    "system_prompt": PROMPT_DOCUMENTS,
    "model": modele(MODELE_DOCUMENTS),
    "tools": [chercher_documents],
    "interrupt_on": {"execute": True, "write_file": True, "edit_file": True},
}

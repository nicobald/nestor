from pathlib import Path

from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

embeddings = OllamaEmbeddings(model="nomic-embed-text")       # transforme un texte en nombres
decoupeur = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=100)

morceaux = []
for pdf in Path("documents").glob("*.pdf"):
    for numero, page in enumerate(PdfReader(pdf).pages, start=1):
        for bout in decoupeur.split_text(page.extract_text() or ""):
            morceaux.append(Document(
                page_content=bout,
                metadata={"source": pdf.name, "page": numero},  # pour citer la page
            ))

base = InMemoryVectorStore(embeddings)
base.add_documents(morceaux)        # calcule les nombres de chaque morceau et les range
base.dump("documents.vec")          # enregistre la base dans un fichier
print(f"✅ {len(morceaux)} morceaux rangés dans documents.vec")
# Petit essai : on cherche par le SENS, pas par les mots exacts
for doc in base.similarity_search("pourquoi faire valider une IA par un humain ?", k=2):
    print(f"\n📄 {doc.metadata['source']} p.{doc.metadata['page']}\n{doc.page_content[:300]}")
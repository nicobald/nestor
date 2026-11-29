"""Étape 6 bis : GEPA améliore AUTOMATIQUEMENT le prompt de l'orchestrateur.

Usage :
    uv run python gepa_orchestrateur.py

La boucle de GEPA (ce qu'on a fait à la main avec v1 → v2 → v3) :
  1. il note le prompt actuel sur quelques tâches ;
  2. il montre les échecs (+ nos explications) à un modèle « réflecteur » (Sonnet),
     qui écrit une nouvelle version du prompt ;
  3. il note la nouvelle version ; si elle fait mieux, il la garde ;
  4. il recommence, jusqu'au budget fixé.

Pour éviter de « tricher », 4 tâches sont mises de côté : GEPA ne les voit jamais.
On les utilise à la fin pour vérifier que le nouveau prompt marche aussi sur
des tâches qu'il n'a pas pu apprendre par cœur.
"""

from pathlib import Path

from gepa import optimize
from gepa.core.adapter import EvaluationBatch
from langchain.chat_models import init_chat_model

from eval_orchestrateur import TACHES, evaluer
from orchestrateur import PROMPT_ORCHESTRATEUR

# --- Les tâches : 11 pour GEPA, 4 cachées pour le contrôle final ---------------
CACHEES = {
    "Installe le paquet requests dans le bac à sable et affiche sa version.",
    "Compare les prix actuels de la RTX 5070 et de la RX 9070.",
    "Ajoute le commentaire « corrigé » sur l'issue numéro 1.",
    "Explique-moi en une phrase ce qu'est un pointeur.",
}
entrainement = [t for t in TACHES if t["question"] not in CACHEES]
controle = [t for t in TACHES if t["question"] in CACHEES]


# --- L'adaptateur : la prise entre GEPA et notre agent -------------------------
class Adaptateur:
    propose_new_texts = None  # on laisse GEPA écrire les nouveaux prompts lui-même

    def evaluate(self, batch, candidate, capture_traces=False):
        """GEPA donne un prompt (candidate) et des tâches ; on renvoie les notes."""
        resultats = evaluer(candidate["system_prompt"], batch)
        return EvaluationBatch(
            outputs=[r["sortie"] for r in resultats],
            scores=[r["note"] for r in resultats],
            trajectories=resultats if capture_traces else None,
        )

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        """Ce que le réflecteur lit pour comprendre ce qui a raté."""
        exemples = []
        for r in eval_batch.trajectories:
            outils = ", ".join(
                o["nom"] + (f"→{o['args'].get('subagent_type')}" if o["nom"] == "task" else "")
                for o in r["sortie"]["outils"]
            ) or "aucun outil"
            exemples.append({
                "Demande de l'utilisateur": r["tache"]["question"],
                "Ce que l'orchestrateur a fait": f"Outils : {outils}. Réponse : {r['sortie']['reponse'][:300]}",
                "Évaluation": r["explication"],
            })
        return {"system_prompt": exemples}


# --- Le réflecteur : Sonnet, qui réécrit le prompt -----------------------------
sonnet = init_chat_model("anthropic:claude-sonnet-5-5", max_tokens=4000)


def reflecteur(prompt) -> str:
    return sonnet.invoke(prompt).text


CONTEXTE = (
    "Contexte : ce prompt est celui d'un orchestrateur (Claude Sonnet) qui dispose de 4 sous-agents "
    "via l'outil task : recherche (web), automatisation (issues GitHub), code (écrit, exécute et teste "
    "du code dans un bac à sable Docker), documents (PDF de l'utilisateur). Il a aussi lui-même des "
    "outils fichiers et execute. Le prompt doit rester en français, court et général : ne cite pas "
    "les demandes de test mot pour mot.\n\n"
)

if __name__ == "__main__":
    print(f"🧪 {len(entrainement)} tâches pour GEPA, {len(controle)} cachées pour le contrôle.\n")
    resultat = optimize(
        seed_candidate={"system_prompt": PROMPT_ORCHESTRATEUR},
        trainset=entrainement,
        valset=entrainement,
        adapter=Adaptateur(),
        reflection_lm=lambda p: reflecteur(CONTEXTE + p if isinstance(p, str) else p),
        reflection_minibatch_size=4,  # chaque essai : 4 tâches tirées au hasard
        max_metric_calls=120,         # budget : 120 exécutions de tâche au maximum
        run_dir="gepa_run",
        seed=0,
    )

    meilleur = resultat.best_candidate["system_prompt"]
    print("\n📈 Score moyen de chaque prompt essayé (sur les 11 tâches) :")
    for i, score in enumerate(resultat.val_aggregate_scores):
        print(f"   prompt n°{i}{' (départ)' if i == 0 else ''} : {score:.0%}")

    print("\n🔒 Contrôle sur les 4 tâches cachées :")
    for nom, prompt in [("départ", PROMPT_ORCHESTRATEUR), ("GEPA", meilleur)]:
        res = evaluer(prompt, controle)
        print(f"   {nom} : {sum(r['note'] for r in res):.0f}/{len(controle)}")
        for r in res:
            print(f"      {'✅' if r['note'] else '❌'} {r['tache']['question']}")

    Path("prompt_gepa.txt").write_text(meilleur, encoding="utf-8")
    print(f"\n💾 Meilleur prompt enregistré dans prompt_gepa.txt :\n\n{meilleur}")

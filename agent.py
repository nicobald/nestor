"""Le guichet « terminal » : il parle au service (service.py) par HTTP.

L'agent ne vit plus ici : il vit dans le service, toujours allumé. Ce fichier
ne fait qu'envoyer tes messages, afficher les réponses et poser les questions
de validation.

Usage :
    uv run python agent.py              # conversation "principal"
    uv run python agent.py autre-sujet  # une autre conversation, séparée

Commandes, après une réponse de l'agent :
    /bon [phrase]       la réponse était bonne (la phrase dit pourquoi)
    /mauvais phrase     la réponse était mauvaise : dis ce qui n'allait pas
    /playbook           affiche le playbook
    /cout               dépense du mois
"""

import sys

import httpx

SERVICE = "http://127.0.0.1:8765"
client = httpx.Client(base_url=SERVICE, timeout=None)  # une tâche peut durer plusieurs minutes

thread_id = sys.argv[1] if len(sys.argv) > 1 else "principal"
fil = f"/fils/{thread_id}"


def appeler(methode: str, chemin: str, **kwargs) -> dict | None:
    """Un appel au service ; affiche l'erreur lisiblement au lieu de planter."""
    reponse = client.request(methode, chemin, **kwargs)
    if reponse.is_error:
        print(f"   ⚠️  {reponse.json().get('detail', reponse.text)}")
        return None
    return reponse.json()


def afficher(evenements: list[dict]) -> None:
    for e in evenements:
        if e["type"] == "outil":
            print(f"  [{e['noeud']}] 🔧 {e['nom']}")
            if e["nom"] == "write_todos":
                for t in e["args"].get("todos", []):
                    print(f"       - [{t.get('status')}] {t.get('content')}")
            if e["nom"] == "task":
                print(f"       → délégué à : {e['args'].get('subagent_type')}")
                print(f"       → mission : {e['args'].get('description')}")
        elif e["type"] == "texte":
            print(f"\n🤖 {e['texte']}\n")
        else:
            print(f"\n{e['texte']}\n")


def apercu(action: dict) -> None:
    """Montre ce que l'agent s'apprête à faire."""
    args = action["args"]
    print(f"\n⏸️  L'agent veut exécuter : {action['name']}")
    if action["name"] == "write_file":
        print(f"   fichier : {args.get('file_path')}")
        lignes = str(args.get("content", "")).splitlines()
        for ligne in lignes[:15]:
            print(f"   │ {ligne}")
        if len(lignes) > 15:
            print(f"   │ … ({len(lignes) - 15} lignes de plus)")
    elif action["name"] == "edit_file":
        print(f"   fichier : {args.get('file_path')}")
        print(f"   - remplace : {str(args.get('old_string', ''))[:300]!r}")
        print(f"   + par      : {str(args.get('new_string', ''))[:300]!r}")
    else:
        for cle, valeur in args.items():
            print(f"   {cle} : {str(valeur)[:300]}")


def decider(validations: list[dict]) -> dict:
    """Pose la question pour chaque action en attente et construit la réponse."""
    decisions = {}
    for v in validations:
        liste = []
        for action in v["actions"]:
            apercu(action)
            choix = input("   Valider ? [o]ui / [n]on / ou tape une consigne : ").strip()
            if choix.lower() in {"o", "oui", "y", "yes", ""}:
                liste.append({"type": "approve"})
            elif choix.lower() in {"n", "non", "no"}:
                liste.append({"type": "reject", "message": "Refusé par l'utilisateur."})
            else:
                # Refus + explication : l'agent reçoit ta consigne et peut corriger.
                liste.append({"type": "reject", "message": f"Refusé. Consigne : {choix}"})
        decisions[v["id"]] = liste
    return {"decisions": decisions}


def suivre(resultat: dict | None) -> None:
    """Affiche un tour, puis enchaîne les validations jusqu'à la fin du tour."""
    while resultat:
        afficher(resultat["evenements"])
        if not resultat["validations"]:
            return
        resultat = appeler("POST", f"{fil}/validations", json=decider(resultat["validations"]))


def donner_avis(demande: str) -> None:
    commande, _, commentaire = demande.partition(" ")
    print("   🔍 Le réflecteur relit l'échange…")
    r = appeler("POST", f"{fil}/avis", json={"positif": commande == "/bon", "commentaire": commentaire})
    if not r:
        return
    print(f"   Diagnostic : {r['diagnostic']}")
    for e in r["etiquettes"]:
        print(f"   🏷️  {e}")
    acceptees = []
    for i, p in enumerate(r["propositions"]):
        print(f"\n📝 Le curateur propose : {p}")
        if input("   Appliquer au playbook ? [o]ui / [n]on : ").strip().lower() in {"o", "oui", "y", "yes", ""}:
            acceptees.append(i)
    r = appeler("POST", f"{fil}/avis/choix", json={"acceptees": acceptees})
    if r:
        for l in r["retirees"]:
            print(f"   🧹 retirée : {l}")
        print(f"   📘 Playbook : {r['taille']}/{r['taille_max']} lignes (pris en compte à la prochaine conversation).")


try:
    etat = appeler("GET", fil)
except httpx.ConnectError:
    print("❌ Le service ne répond pas. Lance-le avec :\n"
          "   uv run uvicorn service:app --host 127.0.0.1 --port 8765\n"
          "   (ou : sudo systemctl start orchestr)")
    sys.exit(1)

print(f"↩️  Reprise du fil '{thread_id}' ({etat['messages']} messages)." if etat["messages"]
      else f"🆕 Nouveau fil '{thread_id}'.")
print("Tape ta demande (ou 'quit' pour sortir).\n")

# Une validation peut attendre depuis un autre guichet ou d'avant un redémarrage.
if etat["validations"]:
    print("⚠️  Une validation est en attente :")
    suivre(appeler("POST", f"{fil}/validations", json=decider(etat["validations"])))

while True:
    try:
        demande = input("toi > ").strip()
    except (EOFError, KeyboardInterrupt):
        break
    if demande.lower() in {"quit", "exit", "q"}:
        break
    if demande.startswith(("/bon", "/mauvais")):
        donner_avis(demande)
    elif demande == "/playbook":
        print(appeler("GET", "/playbook")["texte"])
    elif demande == "/cout":
        print(appeler("GET", "/cout")["texte"])
    elif demande:
        suivre(appeler("POST", f"{fil}/messages", json={"texte": demande}))

print("À bientôt 👋")

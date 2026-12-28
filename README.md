# Nestor

Assistant personnel multi-agents, en service permanent sur un PC à la maison et piloté depuis Telegram.
Un orchestrateur reçoit la demande, la découpe et la confie à des sous-agents spécialisés. Rien ne sort de
la machine (mail, GitHub) sans une validation humaine explicite.

Projet personnel, commencé en novembre 2026 pour apprendre à construire des systèmes d'agents, puis utilisé
tous les jours.

## Ce qu'il fait

| Brique | Rôle | Fichiers |
|---|---|---|
| Orchestrateur | Décide : répond seul, délègue, ou écrit en mémoire (Claude Sonnet) | `orchestrateur.py` |
| Sous-agent recherche | Recherche web (Claude Haiku) | `orchestrateur.py` |
| Sous-agent automatisation | Issues GitHub, par le serveur MCP de GitHub | `orchestrateur.py` |
| Sous-agent code | Écrit et exécute du code dans un conteneur Docker isolé | `docker_sandbox.py` |
| Sous-agent documents | Recherche dans des PDF (RAG) | `documents_agent.py`, `ingest.py` |
| Sous-agent mails | Lit Outlook ; l'envoi passe par une validation | `mails_agent.py`, `outlook.py` |
| Veille hebdomadaire | Collecte RSS sans IA, tri par Haiku, avis 👍/👎 réinjectés dans le tri | `veille.py` |
| Proactivité | Prend la parole à des rendez-vous programmés (minuteurs systemd) | `initiative.py`, `rendezvous.exemple.toml` |
| Contrat de la semaine | Engagements signés le dimanche, notés la semaine suivante, bilan mensuel | `contrats.py` |
| Recherche d'emploi | Fiche d'une offre, puis rapprochement avec un profil de faits sourcés | `offres.py`, `profil.py` |
| Collecte d'offres | 79 sources : API publiques (SmartRecruiters, Greenhouse, Ashby, Lever), sites carrières (plan du site puis page d'offre), flux RSS, tri par intitulé sans IA, distance au campus 42 le plus proche, envoi du matin avec avis 👍/👎 | `collecte.py`, `sites.py`, `lieux.py`, `sources.toml`, `campus42.toml` |
| CV adapté | Le modèle choisit des lignes dans le profil et peut les redire avec les mots de l'offre ; le code retire ce qui n'est pas dans le profil. PDF fabriqué sur place, puis relu comme le ferait un logiciel de recrutement | `cv.py`, `cv_pdf.py`, `polices/` |
| Lettre de motivation | Plan besoin, preuve, bénéfice ; le code vérifie les faits cités, les chiffres, la longueur et le style, et fait réécrire si besoin | `lettre.py` |
| Candidature | 👍 sur une offre : CV et lettre en PDF sur Telegram, retouches à la demande, suivi. L'envoi reste fait à la main | `candidature.py` |
| Choses en attente | Note ce qui dépend de l'utilisateur, vérifie seul qu'un site est revenu, relance sans insister | `attentes.py` |
| Publication | Copie publique par liste blanche, relue pour qu'aucune donnée personnelle ne sorte | `publier.py`, `publication.txt` |

```
Telegram ──┐
Page web ──┼──> service.py (FastAPI, 127.0.0.1) ──> orchestrateur ──> sous-agents
Terminal ──┘          │                                   │
                      └── validations en attente          └── SQLite : conversations, mémoire, coûts
```

## Choix de conception

- **Validation humaine.** Toute action qui sort de la machine attend un bouton ✅ ou ❌ sur Telegram. Une
  validation en attente survit à un redémarrage du service.
- **Le code contrôle le modèle.** Le modèle propose, le code vérifie. Exemple dans `offres.py` : une preuve
  citée qui n'existe pas dans le profil est retirée, et l'exigence repasse à « absente ».
- **Contenu extérieur = données.** Le corps d'un mail est balisé et tronqué avant d'être montré au modèle,
  pour limiter l'injection de prompt.
- **Bac à sable.** Tout code généré s'exécute dans Docker, jamais sur la machine.
- **Budget plafonné.** Chaque appel de modèle est compté (`couts.py`). Au plafond mensuel, l'appel suivant
  est refusé avant d'être facturé.
- **Le bon modèle au bon endroit.** Sonnet décide, Haiku fait les tâches simples et le tri en volume.

## Mesures

| Quoi | Résultat | Comment |
|---|---|---|
| Routage de l'orchestrateur | 38/45, puis 45/45 après optimisation du prompt avec GEPA | `eval_orchestrateur.py` : 15 tâches, 3 passages chacune |
| Réponses du sous-agent documents | 8/8 en exactitude et en fidélité | `eval.py` : juge Sonnet, 4 questions, 2 passages |
| Mise à jour d'une dépendance | 45/45 avant et après (anthropic 2.14 → 2.15) | `banc.py` : deux conteneurs, avant et après |
| Stabilité de la note d'une offre | 7 points d'écart moyen entre passages avec Haiku, 5 avec Sonnet | 23 offres, 3 passages |

Un seul passage trompe : l'ancien prompt a déjà fait un sans-faute par hasard. Tout est mesuré plusieurs fois.

## Mémoire

- **Long terme** : un fichier relu au début de chaque conversation (`/memories/AGENTS.md`), stocké en SQLite.
- **Carnet de leçons** (`playbook.py`, méthode ACE) : après un avis `/bon` ou `/mauvais`, un réflecteur
  propose une leçon et un curateur la range. Chaque opération est validée, le carnet est limité à 40 lignes,
  et une leçon n'est jugée qu'après 5 avis.

## Lancer

Prérequis : Linux ou WSL, [uv](https://docs.astral.sh/uv/), Docker, et Ollama pour les embeddings des documents.

```bash
cp .env.example .env              # puis remplir les clés
cp profil_maitre.exemple.toml profil_maitre.toml   # facultatif : votre profil
uv sync
uv run uvicorn service:app --host 127.0.0.1 --port 8765
uv run python telegram_bot.py     # dans un autre terminal
```

Les fichiers de `deploy/` installent le tout comme services systemd. Les chemins qu'ils contiennent sont
ceux de ma machine, à adapter.

### Le guichet des accords

Quand l'agent pilote le PC (`pc.py`), les gestes qui engagent attendent un accord donné avec une clé que
l'agent n'a pas. Cette clé est portée par `guichet.py`, et par lui seul :

- il tourne sous son propre utilisateur Linux (`nestor-guichet`, sans session ni sudo), depuis `/opt/nestor-guichet`
  que seul root peut modifier ; il ne dépend que de Python ;
- la clé et son jeton Telegram sont dans `/etc/nestor`, lisibles par root seul, remis par systemd ;
- il n'accorde que sur un message qu'il a envoyé lui-même et que personne n'a retouché (texte, image, mise en
  forme, boutons).

```bash
sudo bash deploy/installer_guichet.sh                # relais : il écoute Telegram et repasse le reste au bot
sudo bash deploy/installer_guichet.sh --bot-a-part   # son propre bot Telegram (créé chez @BotFather)
bash deploy/essai_installateur.sh                    # essaie l'installateur dans un conteneur jetable
```

En relais, le bot et le guichet partagent le même jeton Telegram : un programme qui tourne sous le compte de
l'agent pourrait retoucher les messages qui précèdent une demande (texte long, aperçu). Avec un bot à part,
il ne le peut plus. Dans les deux cas, le guichet protège la clé face à un agent limité à ses outils, pas
face à un compte déjà compromis.

## Tests

```bash
uv run --with pytest python -m pytest tests/      # sans appel aux modèles
uv run python eval_orchestrateur.py essai         # jeu de routage (appels payants)
```

## Limites connues

- Un seul utilisateur : le bot n'écoute qu'un identifiant de conversation Telegram.
- Les tests automatiques couvrent les modules récents (`contrats`, `initiative`, `offres`, `profil`) ;
  l'orchestrateur est couvert par le jeu de routage, pas par des tests unitaires.
- La note d'une offre varie encore d'un passage à l'autre ; elle sert à trier, pas à décider.

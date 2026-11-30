"""ACE : le playbook que l'orchestrateur enrichit grâce à tes avis.

Les 3 rôles d'ACE (Agentic Context Engineering) :
- générateur : l'orchestrateur lui-même, qui relit /memories/PLAYBOOK.md ;
- réflecteur : reflechir() relit le dernier échange + ton avis, et dit ce qui
  a marché ou raté ;
- curateur  : curer() transforme ce diagnostic en petites opérations
  (ajouter / modifier / fusionner / supprimer UNE ligne). On ne réécrit
  jamais tout le carnet : c'est ce qui évite l'« effondrement du contexte ».

Garde-fous contre la surcharge :
- pas d'avis (/bon ou /mauvais) → pas de leçon ;
- chaque ligne a des compteurs utile / nuisible, alimentés par un barème
  à 5 niveaux (0,2 à 1) selon son rôle dans l'échange ;
- une ligne nuisible est d'abord PRÉCISÉE (nouvelle version, compteurs à 0) ;
- période d'essai : aucune ligne n'est jugée avant AVIS_MIN avis ;
- score = (utile − nuisible) / avis : les points nets par avis, donc
  l'IMPACT moyen. Une leçon à faible impact, même bien notée, laisse sa
  place à une leçon à fort impact ;
- ménage automatique : une ligne déjà précisée, jugée, et plus nuisible
  qu'utile sort ; au-delà de TAILLE_MAX lignes, le plus petit score sort ;
- le carnet est classé par score : les modèles suivent mieux les
  premières consignes d'une liste (IFScale).
"""

import json
import re
from dataclasses import dataclass
from typing import Literal

from deepagents.backends import StoreBackend
from pydantic import BaseModel, Field

from couts import modele as creer_modele

TAILLE_MAX = 40            # choix « M » (voir la recherche du 30/11)
CHEMIN = "/PLAYBOOK.md"    # dans le store ; l'agent le voit comme /memories/PLAYBOOK.md
MODELE = "anthropic:claude-haiku-5-5"


# --- Le carnet : des lignes avec des compteurs -------------------------------

@dataclass
class Ligne:
    id: str
    version: int      # 1 à la création, +1 chaque fois qu'on la précise
    avis: int         # nombre d'étiquettes reçues (depuis la dernière précision)
    utile: float
    nuisible: float
    texte: str

    @property
    def jugee(self) -> bool:
        return self.avis >= AVIS_MIN

    @property
    def score(self) -> float:
        """Points nets par avis : de −1 (toujours cause principale d'un échec) à +1."""
        return (self.utile - self.nuisible) / self.avis if self.avis else 0.0


AVIS_MIN = 5   # période d'essai : pas de jugement avant 5 avis

# Une ligne du fichier ressemble à :
# - [p-007] (v2 · 5 avis · utile 3.2 · nuisible 0.6) Écrire un script → déléguer à code.
MOTIF = re.compile(r"^- \[(p-\d+)\] \(v(\d+) · (\d+) avis · utile ([\d.]+) · nuisible ([\d.]+)\) (.+)$")

# Le barème : des MOTS pour le réflecteur (plus régulier qu'un nombre libre),
# un poids fixe pour le code. Une ligne qui n'a pas joué n'est pas étiquetée (0).
BAREME = {
    "cause principale": 1.0,   # sans elle, le résultat aurait été différent
    "cause importante": 0.8,
    "a contribué": 0.6,
    "a un peu joué": 0.4,
    "a à peine joué": 0.2,
}
Niveau = Literal["cause principale", "cause importante", "a contribué", "a un peu joué", "a à peine joué"]
SEUIL_PRECISER = 0.6   # nuisible à partir de « a contribué » → le curateur doit la préciser

EN_TETE = """\
# Playbook de l'orchestrateur

<!-- Géré par playbook.py (ACE) à partir des avis /bon et /mauvais. Ne pas modifier à la main. -->
Leçons tirées des avis de l'utilisateur sur tes réponses passées. Applique-les.
"""


def _fichier(store) -> StoreBackend:
    # Même espace de noms que /memories/ dans orchestrateur.py.
    return StoreBackend(namespace=lambda rt: ("memoires",), store=store)


def analyser(texte: str) -> list[Ligne]:
    """Texte du fichier → lignes. Sert aussi pour la copie que l'agent a reçue."""
    lignes = []
    for brute in texte.splitlines():
        m = MOTIF.match(brute.strip())
        if m:
            lignes.append(Ligne(m[1], int(m[2]), int(m[3]), float(m[4]), float(m[5]), m[6]))
    return lignes


def lire(store) -> list[Ligne]:
    reponse = _fichier(store).download_files([CHEMIN])[0]
    return analyser(reponse.content.decode("utf-8")) if reponse.content else []


def ids_vus(etat: dict) -> set[str]:
    """Les lignes que l'agent avait VRAIMENT dans son contexte pendant cette conversation.

    deepagents garde dans l'état du thread la copie du playbook chargée au début
    (memory_contents). Une ligne ajoutée après n'y est pas : elle ne peut pas
    avoir aidé ni nui.
    """
    copie = etat.get("memory_contents", {}).get("/memories/PLAYBOOK.md", "")
    return {l.id for l in analyser(copie)}


def formater(lignes: list[Ligne]) -> str:
    corps = "\n".join(f"- [{l.id}] (v{l.version} · {l.avis} avis · utile {l.utile:g} · nuisible {l.nuisible:g}) {l.texte}"
                       for l in lignes)
    return EN_TETE + "\n" + (corps or "(vide pour l'instant)") + "\n"


def ecrire(store, lignes: list[Ligne]) -> None:
    _fichier(store).upload_files([(CHEMIN, formater(lignes).encode("utf-8"))])


def initialiser(store) -> None:
    """Crée un playbook vide s'il n'existe pas : sinon l'agent perd un appel à le chercher."""
    if _fichier(store).download_files([CHEMIN])[0].content is None:
        ecrire(store, [])


def _nouvel_id(lignes: list[Ligne]) -> str:
    n = max((int(l.id[2:]) for l in lignes), default=0) + 1
    return f"p-{n:03d}"


# --- Le dernier échange, en texte lisible pour le réflecteur -----------------

def _texte(contenu) -> str:
    if isinstance(contenu, str):
        return contenu
    return "\n".join(b.get("text", "") for b in contenu if isinstance(b, dict) and b.get("type") == "text")


def trace_dernier_echange(messages: list) -> str:
    """Tout ce qui s'est passé depuis ta dernière demande : décisions, outils, réponse."""
    debut = max((i for i, m in enumerate(messages) if m.type == "human"), default=0)
    morceaux = []
    for m in messages[debut:]:
        if m.type == "human":
            morceaux.append(f"UTILISATEUR : {_texte(m.content)}")
        elif m.type == "ai":
            if texte := _texte(m.content).strip():
                morceaux.append(f"ORCHESTRATEUR : {texte}")
            for appel in getattr(m, "tool_calls", []) or []:
                args = json.dumps(appel["args"], ensure_ascii=False)[:400]
                morceaux.append(f"ORCHESTRATEUR appelle l'outil {appel['name']} : {args}")
        elif m.type == "tool":
            morceaux.append(f"RÉSULTAT de {m.name} : {_texte(m.content)[:500]}")
    return "\n".join(morceaux)


# --- Réflecteur --------------------------------------------------------------

class Etiquette(BaseModel):
    id: str = Field(description="Identifiant d'une ligne existante du playbook, ex. p-003.")
    effet: Literal["utile", "nuisible"]
    niveau: Niveau = Field(description="Le rôle de la ligne dans le résultat, d'après la trace et le commentaire de l'utilisateur.")


class Reflexion(BaseModel):
    diagnostic: str = Field(description="Ce qui a marché ou raté dans l'échange, et POURQUOI. 2 à 4 phrases.")
    lecon: str = Field(description="La leçon générale à retenir pour les prochaines demandes, ou chaîne vide s'il n'y en a pas.")
    etiquettes: list[Etiquette] = Field(
        default_factory=list,
        description="Les lignes du playbook qui ont réellement joué dans cet échange : utile si elles ont aidé, nuisible si elles ont induit en erreur. Vide si aucune n'a joué.",
    )


PROMPT_REFLECTEUR = """\
Tu es le réflecteur d'un système ACE. Un orchestrateur (assistant qui délègue à des sous-agents : recherche, automatisation, code, documents) vient de traiter une demande. L'utilisateur a donné un avis sur le résultat. Analyse la trace à la lumière de cet avis.

Ton travail :
1. Diagnostic : qu'est-ce qui a marché ou raté, et pourquoi (mauvais sous-agent, consigne floue, réponse inventée, trop longue…).
2. Leçon : UNE stratégie générale, réutilisable pour d'autres demandes du même genre. Pas une préférence personnelle de l'utilisateur (langage, ton, style) : celles-là sont gérées ailleurs. Si l'avis est positif et que rien de nouveau n'est à retenir, laisse la leçon vide.
3. Étiquettes : parmi les lignes du playbook que l'orchestrateur avait sous les yeux, celles qui ont vraiment joué dans cet échange. N'étiquette aucune autre ligne. Pour chacune, dis si elle a été utile ou nuisible, et choisis son niveau selon ce barème :
   - cause principale : sans cette ligne, le résultat aurait été différent ;
   - cause importante : elle a pesé lourd, avec d'autres facteurs ;
   - a contribué : elle a joué un rôle réel mais partiel ;
   - a un peu joué : rôle secondaire ;
   - a à peine joué : elle était pertinente mais n'a presque rien changé.
   Appuie-toi d'abord sur le commentaire de l'utilisateur : c'est lui qui dit POURQUOI c'était bon ou mauvais.

Ne te fie qu'à la trace et à l'avis. N'invente pas d'erreur que l'avis ne signale pas."""


def reflechir(trace: str, avis: str, positif: bool, lignes: list[Ligne]) -> Reflexion:
    modele = creer_modele(MODELE, "playbook-reflecteur").with_structured_output(Reflexion)
    return modele.invoke([
        {"role": "system", "content": PROMPT_REFLECTEUR},
        {"role": "user", "content": (
            f"## Playbook que l'orchestrateur avait sous les yeux\n{formater(lignes)}\n"
            f"## Trace de l'échange\n{trace}\n\n"
            f"## Avis de l'utilisateur\n{'👍 BON' if positif else '👎 MAUVAIS'} — {avis or '(sans commentaire)'}"
        )},
    ])


# --- Curateur ----------------------------------------------------------------

class Operation(BaseModel):
    type: Literal["ajouter", "modifier", "fusionner", "supprimer"]
    ids: list[str] = Field(default_factory=list, description="Lignes visées : vide pour ajouter, 1 pour modifier/supprimer, 2 ou plus pour fusionner.")
    texte: str = Field(default="", description="Nouveau texte de la ligne (ajouter, modifier, fusionner). Vide pour supprimer.")


class Curation(BaseModel):
    operations: list[Operation] = Field(default_factory=list, description="0, 1 ou 2 opérations. Vide si la leçon est déjà couverte.")


PROMPT_CURATEUR = f"""\
Tu es le curateur d'un système ACE. Tu tiens le playbook d'un orchestrateur : au plus {TAILLE_MAX} lignes, relues avant chaque conversation.

On te donne le playbook et le diagnostic du réflecteur. Propose au plus 2 petites opérations :
- ajouter : une leçon vraiment nouvelle ;
- modifier : une ligne existante dit presque la même chose, on la précise ;
- fusionner : deux lignes ou plus disent la même chose, on les remplace par une seule ;
- supprimer : une ligne déjà précisée (v2 ou plus) reste fausse d'après le diagnostic.

Ligne signalée nuisible : propose d'abord de la PRÉCISER (modifier), en gardant ce qui marchait et en excluant le cas qui a posé problème. Ne la supprime pas si elle est encore en v1.

Règles pour le texte d'une ligne :
- une seule idée, concrète et actionnable, 25 mots maximum ;
- formulée comme une consigne pour l'orchestrateur (« Quand…, fais… ») ;
- générale : elle doit servir pour d'autres demandes, pas seulement celle-ci ;
- pas de préférence personnelle de l'utilisateur (gérées dans un autre fichier).

Ne réécris jamais tout le playbook. Si la leçon est vide ou déjà couverte, ne propose rien."""


def a_preciser(reflexion: Reflexion, lignes: list[Ligne]) -> list[Ligne]:
    """Les lignes jugées nuisibles assez fort pour qu'on les retravaille."""
    ids = {e.id for e in reflexion.etiquettes if e.effet == "nuisible" and BAREME[e.niveau] >= SEUIL_PRECISER}
    return [l for l in lignes if l.id in ids]


def curer(reflexion: Reflexion, lignes: list[Ligne]) -> Curation:
    modele = creer_modele(MODELE, "playbook-curateur").with_structured_output(Curation)
    signalees = "\n".join(f"- [{l.id}] (v{l.version}) {l.texte}" for l in a_preciser(reflexion, lignes))
    return modele.invoke([
        {"role": "system", "content": PROMPT_CURATEUR},
        {"role": "user", "content": (
            f"## Playbook actuel\n{formater(lignes)}\n"
            f"## Diagnostic\n{reflexion.diagnostic}\n\n## Leçon proposée\n{reflexion.lecon or '(aucune)'}\n\n"
            f"## Lignes signalées nuisibles (à préciser en priorité)\n{signalees or '(aucune)'}"
        )},
    ])


# --- Appliquer les changements (du code simple, pas de modèle) ---------------

def appliquer_etiquettes(lignes: list[Ligne], etiquettes: list[Etiquette]) -> None:
    par_id = {l.id: l for l in lignes}
    for e in etiquettes:
        if ligne := par_id.get(e.id):
            ligne.avis += 1
            poids = BAREME[e.niveau]
            if e.effet == "utile":
                ligne.utile = round(ligne.utile + poids, 2)  # round : 0.2 + 0.4 ≠ 0.6 en virgule flottante
            else:
                ligne.nuisible = round(ligne.nuisible + poids, 2)


def appliquer(lignes: list[Ligne], op: Operation) -> list[Ligne]:
    if op.type == "ajouter":
        return lignes + [Ligne(_nouvel_id(lignes), 1, 0, 0, 0, op.texte)]
    visees = [l for l in lignes if l.id in op.ids]
    if not visees:
        return lignes  # id inconnu : on ignore
    reste = [l for l in lignes if l.id not in op.ids]
    if op.type == "supprimer":
        return reste
    if op.type == "modifier":
        # Préciser = nouvelle version, on repart de zéro pour voir si elle fait mieux.
        ligne = visees[0]
        ligne.texte, ligne.version, ligne.avis, ligne.utile, ligne.nuisible = op.texte, ligne.version + 1, 0, 0, 0
        return lignes
    # fusionner : une seule ligne, qui garde l'id de la première et cumule les compteurs
    fusion = Ligne(visees[0].id, max(l.version for l in visees), sum(l.avis for l in visees),
                   round(sum(l.utile for l in visees), 2), round(sum(l.nuisible for l in visees), 2), op.texte)
    position = lignes.index(visees[0])
    return reste[:position] + [fusion] + reste[position:]


def menage(lignes: list[Ligne], proteger: set[str] = frozenset()) -> tuple[list[Ligne], list[Ligne]]:
    """Retire les lignes nuisibles, fait de la place si besoin, et classe le carnet.

    - Nuisance : seule une ligne déjà précisée (v2+), jugée (AVIS_MIN avis) et
      plus nuisible qu'utile sort. Une v1 nuisible est précisée (voir curer).
    - Place : au-delà de TAILLE_MAX, le plus petit score sort parmi les lignes
      jugées. Les lignes en essai ne sortent que s'il n'y a plus de ligne jugée.
    - `proteger` : les lignes que tu viens d'ajouter ou de préciser.
    """
    retirees = [l for l in lignes if l.version >= 2 and l.jugee and l.nuisible > l.utile]
    gardees = [l for l in lignes if l not in retirees]
    while len(gardees) > TAILLE_MAX:
        candidates = [l for l in gardees if l.id not in proteger and l.jugee] \
            or [l for l in gardees if l.id not in proteger]
        # Plus petit score ; à égalité, la plus ancienne.
        pire = min(candidates, key=lambda l: (l.score, int(l.id[2:])))
        gardees.remove(pire)
        retirees.append(pire)
    # Classement : lignes jugées par score décroissant, puis les lignes en essai.
    gardees.sort(key=lambda l: (not l.jugee, -l.score if l.jugee else int(l.id[2:])))
    return gardees, retirees


def decrire(op: Operation, lignes: list[Ligne]) -> str:
    par_id = {l.id: l.texte for l in lignes}
    anciens = "".join(f"\n     ancien [{i}] {par_id.get(i, '?')}" for i in op.ids)
    nouveau = f"\n     nouveau : {op.texte}" if op.texte else ""
    return f"{op.type.upper()}{anciens}{nouveau}"


# --- La boucle complète, en deux temps (le service attend ta réponse entre les deux)

def proposer(store, messages: list, avis: str, positif: bool, vus: set[str]) -> tuple[Reflexion, list[Operation]]:
    """1er temps : réflecteur → compteurs → curateur. Renvoie les opérations à valider.

    `vus` : ids des lignes que l'agent avait sous les yeux (voir ids_vus).
    """
    lignes = lire(store)
    # Le réflecteur ne peut étiqueter que les lignes que l'agent a lues…
    reflexion = reflechir(trace_dernier_echange(messages), avis, positif, [l for l in lignes if l.id in vus])
    # …et on revérifie quand même : un modèle peut inventer un id.
    appliquer_etiquettes(lignes, [e for e in reflexion.etiquettes if e.id in vus])
    ecrire(store, menage(lignes)[0])  # les compteurs sont gardés même si tu ne réponds jamais
    return reflexion, curer(reflexion, lignes).operations


def appliquer_choix(store, operations: list[Operation]) -> list[Ligne]:
    """2e temps : applique les opérations que tu as acceptées, puis le ménage."""
    lignes = lire(store)
    touchees = set()  # lignes ajoutées ou précisées à l'instant : protégées du ménage
    for op in operations:
        avant = {l.id for l in lignes}
        lignes = appliquer(lignes, op)
        touchees |= ({l.id for l in lignes} - avant) | set(op.ids[:1])
    lignes, retirees = menage(lignes, proteger=touchees)
    ecrire(store, lignes)
    return retirees

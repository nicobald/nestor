"""Le CV adapté à une offre : Nestor CHOISIT dans le profil maître, il n'écrit pas les lignes.

Le modèle rend des identifiants (quels projets, quels faits, dans quel ordre). Le code retire tout ce
qui n'existe pas dans le profil, puis compose le CV avec les textes du profil, mot pour mot. Seuls le
titre et l'accroche sont rédigés par le modèle : ce sont les deux lignes à relire avant d'envoyer.

Mise en page (voir offres/ats_recherche.md) : une seule colonne, titres de rubriques standard,
coordonnées en haut dans le corps, pas de tableau ni d'image : les logiciels de recrutement lisent
dans l'ordre.

    uv run python cv.py 42        le CV pour l'offre numéro 42 de la base (numéro des boutons Telegram)
"""

import json
import sys

from pydantic import BaseModel, Field

import collecte
import offres
import profil as profil_maitre
from couts import modele

MODELE = "anthropic:claude-sonnet-5-5"
FAITS_MAX = {"projets": 4, "experiences": 3}      # peu de lignes pour les expériences hors du métier visé
PROJETS_MAX = 5
COMPETENCES_MAX = 10


class Bloc(BaseModel):
    id: str = Field(description="Identifiant du projet ou de l'expérience, tel qu'écrit dans le profil")
    faits: list[str] = Field(description="Identifiants des faits retenus pour ce bloc, du plus utile au moins utile")


class Selection(BaseModel):
    titre: str = Field(description="Titre du CV : le poste visé, dans les mots de l'offre, puis ce qu'il est vraiment")
    accroche: str = Field(description="Deux phrases au plus. Uniquement ce que le profil dit. Aucun adjectif flatteur.")
    projets: list[Bloc] = Field(description="Les projets à montrer, du plus pertinent au moins pertinent")
    experiences: list[Bloc] = Field(description="Les expériences professionnelles, de la plus récente à la plus ancienne")
    competences: list[str] = Field(description="Noms de compétences, recopiés du profil, les plus demandées d'abord")


PROMPT = """Tu prépares le CV d'un candidat pour UNE offre. Tu ne rédiges pas les lignes : tu choisis, dans son \
profil, les projets, les faits et les compétences à montrer, et dans quel ordre. Tu ne rends que des identifiants \
et des noms qui existent dans le profil.

Ses consignes :
{consignes}

Règles :
- Les projets passent avant tout. Mets en tête ceux qui prouvent ce que l'offre demande.
- Pour chaque exigence de l'offre que le profil prouve, le fait qui la prouve doit être retenu.
- Titre : le poste de l'offre, puis sa situation réelle (étudiant à 42). N'invente ni diplôme ni années d'expérience. \
Ne dis d'aucun diplôme ni d'aucun projet qu'il est obtenu ou validé si le profil ne le dit pas.
- Si l'offre est une alternance, le contrat à nommer est : {contrat_alternance}.
- Accroche : ce qu'il cherche (contrat, début) et ses deux meilleures preuves pour cette offre, avec les mots de \
l'offre quand ils sont vrais pour lui.

## L'offre
{intitule} chez {entreprise} ({contrat}, {lieu})
Exigences :
{exigences}
Mots-clés : {mots_cles}

## Ce qu'il cherche
{recherche}

## Son profil
{profil}

## Ses compétences (noms à recopier tels quels)
{competences}
"""


def _blocs_valides(blocs: list[Bloc], connus: dict[str, dict], maximum: int) -> list[Bloc]:
    """Retire les blocs et les faits que le profil ne contient pas, les doublons, et coupe au maximum."""
    gardes, vus = [], set()
    for bloc in blocs:
        if bloc.id not in connus or bloc.id in vus:
            continue
        vus.add(bloc.id)
        permis = {fait["id"] for fait in connus[bloc.id].get("faits", [])}
        faits = list(dict.fromkeys(f for f in bloc.faits if f in permis))[:connus[bloc.id].get("lignes_max", maximum)]
        if faits:
            gardes.append(Bloc(id=bloc.id, faits=faits))
    return gardes


def controler(selection: Selection, p: dict) -> Selection:
    """Le garde-fou : rien ne sort du profil. Les expériences sont remises de la plus récente à la plus ancienne."""
    projets = {e["id"]: e for e in p.get("projets", [])}
    experiences = {e["id"]: e for e in p.get("experiences", [])}
    noms = [c["nom"] for c in p.get("competences", [])]
    ordre = list(experiences)
    return selection.model_copy(update={
        "projets": _blocs_valides(selection.projets, projets, FAITS_MAX["projets"])[:PROJETS_MAX],
        "experiences": sorted(_blocs_valides(selection.experiences, experiences, FAITS_MAX["experiences"]),
                              key=lambda b: ordre.index(b.id)),
        "competences": list(dict.fromkeys(c for c in selection.competences if c in noms))[:COMPETENCES_MAX],
    })


def choisir(fiche: offres.Fiche, p: dict, modele_) -> Selection:
    brut = offres.demander(modele_, PROMPT.format(
        consignes="\n".join(f"- {c}" for c in p.get("consignes", {}).get("redaction", [])),
        intitule=fiche.intitule, entreprise=fiche.entreprise, contrat=fiche.contrat, lieu=fiche.lieu,
        exigences="\n".join(f"- {e.texte}" for e in fiche.exigences), mots_cles=", ".join(fiche.mots_cles),
        recherche=offres.recherche_en_texte(p), profil=offres.profil_en_texte(p),
        contrat_alternance=p.get("recherche", {}).get("contrat_alternance", "alternance"),
        competences="\n".join(f"- {c['nom']}" for c in p.get("competences", [])),
    ))
    return controler(brut, p)


def periode(debut: str, fin: str) -> str:
    """« 2021 - 2025 (4 ans) » : la durée se lit plus vite que deux dates, et les recruteurs veulent les deux."""
    texte = f"{debut} - {fin}"
    if debut.isdigit() and fin.isdigit() and int(fin) > int(debut):
        ans = int(fin) - int(debut)
        texte += f" ({ans} an{'s' if ans > 1 else ''})"
    return texte


def _lignes_des_blocs(blocs: list[Bloc], connus: dict[str, dict], entete) -> list[str]:
    lignes = []
    for bloc in blocs:
        element = connus[bloc.id]
        textes = {fait["id"]: fait["texte"] for fait in element["faits"]}
        lignes += ["", entete(element)] + [f"- {textes[f]}" for f in bloc.faits]
    return lignes


def en_texte(selection: Selection, p: dict) -> str:
    """Le CV en une colonne, dans l'ordre où une machine doit le lire."""
    i = p["identite"]
    contact = [i.get("ville"), i.get("telephone"), i.get("email"), i.get("linkedin"),
               f"github.com/{i['github']}" if i.get("github") else None]
    lignes = [i["nom"], selection.titre, " | ".join(c for c in contact if c), "", selection.accroche,
              "", "FORMATION"]
    lignes += [", ".join(x for x in (f["titre"], f.get("etablissement")) if x)
               + f" ({' - '.join(x for x in (f.get('debut'), f.get('fin')) if x)})" for f in p.get("formations", [])]
    if selection.competences:
        lignes += ["", "COMPÉTENCES", ", ".join(selection.competences)]
    if selection.projets:
        lignes += ["", "PROJETS"] + _lignes_des_blocs(
            selection.projets, {e["id"]: e for e in p["projets"]},
            lambda e: f"{e['nom']} ({e.get('periode', '')})" + (f" : {', '.join(e['technos'][:8])}" if e.get("technos") else ""))
    if selection.experiences:
        lignes += ["", "EXPÉRIENCE PROFESSIONNELLE"] + _lignes_des_blocs(
            selection.experiences, {e["id"]: e for e in p["experiences"]},
            lambda e: f"{e['poste']}, {e['employeur']}, {e.get('lieu', '')} ({periode(e.get('debut', ''), e.get('fin', ''))})")
    if p.get("langues"):
        lignes += ["", "LANGUES", ", ".join(f"{l['langue']} ({l['niveau']})" for l in p["langues"])]
    return "\n".join(lignes)


def preuves_oubliees(selection: Selection, rapprochement: dict) -> list[str]:
    """Les faits qui prouvent une exigence de l'offre mais que la sélection n'a pas repris."""
    retenus = {f for bloc in selection.projets + selection.experiences for f in bloc.faits}
    blocs = {bloc.id for bloc in selection.projets + selection.experiences}
    cites = {preuve for ligne in rapprochement.get("lignes", []) if ligne.get("statut") == "prouvée"
             for preuve in ligne.get("preuves", [])}
    return sorted(cites - retenus - blocs)


def main(args: list[str]) -> None:
    if len(args) != 1 or not args[0].isdigit():
        sys.exit(__doc__)
    ligne = collecte.db().execute("SELECT resultat FROM offres WHERE rowid = ? AND resultat IS NOT NULL",
                                  (int(args[0]),)).fetchone()
    if not ligne:
        sys.exit(f"Pas d'offre notée numéro {args[0]}.")
    resultat = json.loads(ligne[0])
    p = profil_maitre.charger()
    selection = choisir(offres.Fiche(**resultat["fiche"]), p,
                        modele(MODELE, "alternance-cv", max_tokens=3000).with_structured_output(Selection))
    print(en_texte(selection, p))
    oubliees = preuves_oubliees(selection, resultat["rapprochement"])
    print("\n---\nPreuves d'une exigence non reprises :", ", ".join(oubliees) if oubliees else "aucune")


if __name__ == "__main__":
    main(sys.argv[1:])

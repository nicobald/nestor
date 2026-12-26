"""Le CV adapté à une offre : Nestor choisit dans le profil maître, et peut retoucher une ligne.

Le modèle rend des identifiants (quels projets, quels faits, dans quel ordre). Le code retire tout ce
qui n'existe pas dans le profil. Le modèle peut aussi REFORMULER une ligne avec les mots de l'offre ;
le code n'accepte la retouche que si elle n'ajoute ni chiffre ni technologie absents de la ligne
d'origine (sinon c'est la ligne du profil qui est gardée). Le titre et l'accroche sont rédigés
librement : ce sont les deux lignes à relire avant d'envoyer.

Mise en page (voir offres/ats_recherche.md) : une seule colonne, titres de rubriques standard,
coordonnées en haut dans le corps, pas de tableau ni d'image : les logiciels de recrutement lisent
dans l'ordre.

    uv run python cv.py 42        le CV pour l'offre numéro 42 de la base (numéro des boutons Telegram)
"""

import json
import re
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
ALLONGEMENT_MAX = 1.6        # une retouche ne peut pas rallonger la ligne de plus de 60 %
NOMBRE = re.compile(r"\d+(?:[.,]\d+)?")
MOT = re.compile(r"[A-Za-zÀ-ÿ0-9][\w.+#/-]*")
ADRESSE = re.compile(r"https?://|www\.|\S@\S", re.I)
REPRISES_ENTETE = 1          # le titre et l'accroche sont redemandés une fois quand le contrôle y trouve un défaut


class Bloc(BaseModel):
    id: str = Field(description="Identifiant du projet ou de l'expérience, tel qu'écrit dans le profil")
    faits: list[str] = Field(description="Identifiants des faits retenus pour ce bloc, du plus utile au moins utile")


class Reformulation(BaseModel):
    fait: str = Field(description="Identifiant du fait retouché")
    texte: str = Field(description="La même information, redite avec les mots de l'offre. Rien de plus que la ligne d'origine.")


class Selection(BaseModel):
    titre: str = Field(description="Titre du CV : le poste visé, dans les mots de l'offre, puis ce qu'il est vraiment")
    accroche: str = Field(description="Deux phrases au plus. Uniquement ce que le profil dit. Aucun adjectif flatteur.")
    projets: list[Bloc] = Field(description="Les projets à montrer, du plus pertinent au moins pertinent")
    experiences: list[Bloc] = Field(description="Les expériences professionnelles, de la plus récente à la plus ancienne")
    competences: list[str] = Field(description="Noms de compétences, recopiés du profil, les plus demandées d'abord")
    reformulations: list[Reformulation] = Field(default=[], description="Les lignes retenues à redire avec les mots de l'offre (trois à six, moins si rien ne s'y prête)")


PROMPT = """Tu prépares le CV d'un candidat pour UNE offre. Tu ne rédiges pas les lignes : tu choisis, dans son \
profil, les projets, les faits et les compétences à montrer, et dans quel ordre. Tu ne rends que des identifiants \
et des noms qui existent dans le profil.

Ses consignes :
{consignes}

Règles :
- Les projets passent avant tout. Mets en tête ceux qui prouvent ce que l'offre demande.
- Pour chaque exigence de l'offre que le profil prouve, le fait qui la prouve doit être retenu.
- Adapte le CV à CETTE offre : pour les lignes retenues dont les mots sont loin de ceux de l'offre, propose une \
reformulation (champ reformulations) qui commence par ce qui compte pour ce poste et reprend le vocabulaire de \
l'offre quand il désigne la même chose. Vise trois à six lignes retouchées. Limites strictes : même fait, mêmes \
chiffres, aucune technologie ni compétence ajoutée, pas plus long. Une ligne déjà bien tournée reste telle quelle.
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


def _contient(texte: str, terme: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(terme.lower())}(?!\w)", texte.lower()) is not None


def noms_marques(texte: str) -> set[str]:
    """Les mots qui ont l'allure d'un nom d'outil, de sigle ou de marque : une majuscule ailleurs qu'en début de
    phrase, ou des lettres mêlées de chiffres (AWS, Kubernetes, CI/CD, K8s). Les nombres seuls n'en sont pas."""
    trouves = set()
    for m in MOT.finditer(texte):
        mot = m.group().rstrip(".-/")
        debut_de_phrase = not texte[:m.start()].strip() or texte[:m.start()].rstrip()[-1] in ".!?:"
        capitale_seule = mot[:1].isupper() and not any(x.isupper() or x.isdigit() for x in mot[1:])
        a_majuscule = any(x.isupper() for x in mot)
        melange = any(x.isdigit() for x in mot) and any(x.isalpha() for x in mot)
        if (a_majuscule or melange) and not (capitale_seule and debut_de_phrase):
            trouves.add(mot)
    return trouves


def retouche_acceptable(nouveau: str, origine: str, technos_du_bloc: list[str], termes: set[str]) -> bool:
    """Une retouche ne doit rien AJOUTER : ni chiffre, ni technologie, sigle, nom propre ou mot-clé que la ligne
    d'origine (ou la liste de technos de son projet) ne porte pas déjà, ni longueur."""
    if not nouveau.strip() or len(nouveau) > ALLONGEMENT_MAX * len(origine):
        return False
    if not set(NOMBRE.findall(nouveau)) <= set(NOMBRE.findall(origine)):
        return False
    appui = origine + " " + " ".join(technos_du_bloc)
    if not all(_contient(appui, nom) for nom in noms_marques(nouveau)):
        return False                    # un outil ou un sigle que rien dans la ligne d'origine ne justifie
    return all(_contient(appui, terme) for terme in termes if _contient(nouveau, terme))


def _retouches_valides(selection: Selection, blocs: list[Bloc], p: dict, mots_offre: list[str]) -> list[Reformulation]:
    elements = {e["id"]: e for rubrique in ("projets", "experiences") for e in p.get(rubrique, [])}
    termes = {t for e in elements.values() for t in e.get("technos", [])} | set(mots_offre)
    origine = {fait["id"]: (fait["texte"], elements[bloc.id].get("technos", []))
               for bloc in blocs for fait in elements[bloc.id]["faits"] if fait["id"] in bloc.faits}
    gardees = {}
    for r in selection.reformulations:
        if r.fait in origine and retouche_acceptable(r.texte, *origine[r.fait], termes):
            gardees[r.fait] = Reformulation(fait=r.fait, texte=r.texte.strip())
    return list(gardees.values())


def controler(selection: Selection, p: dict, mots_offre: list[str] | None = None) -> Selection:
    """Le garde-fou : rien ne sort du profil. Les expériences sont remises de la plus récente à la plus ancienne."""
    projets = {e["id"]: e for e in p.get("projets", [])}
    experiences = {e["id"]: e for e in p.get("experiences", [])}
    noms = [c["nom"] for c in p.get("competences", [])]
    ordre = list(experiences)
    blocs_projets = _blocs_valides(selection.projets, projets, FAITS_MAX["projets"])[:PROJETS_MAX]
    blocs_experiences = sorted(_blocs_valides(selection.experiences, experiences, FAITS_MAX["experiences"]),
                               key=lambda b: ordre.index(b.id))
    return selection.model_copy(update={
        "projets": blocs_projets,
        "experiences": blocs_experiences,
        "competences": list(dict.fromkeys(c for c in selection.competences if c in noms))[:COMPETENCES_MAX],
        "reformulations": _retouches_valides(selection, blocs_projets + blocs_experiences, p, mots_offre or []),
    })


def defauts_entete(selection: Selection, p: dict, fiche: offres.Fiche) -> list[str]:
    """Le titre et l'accroche sont écrits librement par le modèle : ce qu'il faut y relire. Mêmes règles que pour
    la lettre : pas de diplôme dit obtenu, pas de chiffre ni d'outil que le profil ne porte pas, pas d'adresse."""
    import lettre                       # importé ici : lettre.py n'a pas à être chargé pour le reste du module

    texte = f"{selection.titre}. {selection.accroche}"
    appui_offre = " ".join([fiche.intitule or "", fiche.entreprise or "", fiche.lieu or "", fiche.contrat or ""])
    identite = p.get("identite", {})
    appui = " ".join([offres.profil_en_texte(p), offres.recherche_en_texte(p), appui_offre, str(identite.get("ville", "")),
                      " ".join(c["nom"] for c in p.get("competences", []))])
    defauts = []
    affirme = sorted({m.group().lower() for m in lettre.DIPLOME_AFFIRME.finditer(texte)})
    if affirme:
        defauts.append("⛔ titre ou accroche : diplôme présenté comme obtenu (" + ", ".join(affirme) + ")")
    chiffres = sorted(set(NOMBRE.findall(texte)) - set(NOMBRE.findall(appui)))
    if chiffres:
        defauts.append("titre ou accroche : chiffres absents du profil (" + ", ".join(chiffres) + ")")
    outils = sorted(nom for nom in noms_marques(texte) if not _contient(appui, nom))
    if outils:
        defauts.append("titre ou accroche : noms absents de ton profil (" + ", ".join(outils) + ")")
    if ADRESSE.search(texte):
        defauts.append("titre ou accroche : une adresse web ou mail y figure")
    return defauts


def retouches_en_clair(selection: Selection, p: dict) -> list[tuple[str, str]]:
    """(ligne du profil, ligne redite) pour chaque retouche gardée : ce qu'il doit pouvoir relire d'un coup d'œil."""
    textes = {fait["id"]: fait["texte"] for rubrique in ("projets", "experiences")
              for bloc in p.get(rubrique, []) for fait in bloc.get("faits", [])}
    return [(textes[r.fait], r.texte) for r in selection.reformulations if r.fait in textes]


def rubrique_demandes(demandes: list[str] | None) -> str:
    """Ce qu'il a demandé de changer pour cette candidature : passe avant les règles générales."""
    if not demandes:
        return ""
    return ("\n\n## Ses demandes pour cette candidature (à suivre en priorité, sans rien inventer pour autant)\n"
            + "\n".join(f"- {d}" for d in demandes))


def choisir(fiche: offres.Fiche, p: dict, modele_, demandes: list[str] | None = None) -> Selection:
    """La sélection contrôlée. Si le titre ou l'accroche ont un défaut, ils sont redemandés une fois, défauts à l'appui ;
    la seconde version n'est gardée que si elle en a moins."""
    selection = _demander_selection(fiche, p, modele_, demandes)
    for _ in range(REPRISES_ENTETE):
        defauts = defauts_entete(selection, p, fiche)
        if not defauts:
            break
        consigne = "Corrige le titre et l'accroche, sans rien y ajouter que le profil ne dise : " + " ; ".join(defauts)
        seconde = _demander_selection(fiche, p, modele_, (demandes or []) + [consigne])
        if len(defauts_entete(seconde, p, fiche)) < len(defauts):
            selection = seconde
    return selection


def _demander_selection(fiche: offres.Fiche, p: dict, modele_, demandes: list[str] | None) -> Selection:
    brut = offres.demander(modele_, PROMPT.format(
        consignes="\n".join(f"- {c}" for c in p.get("consignes", {}).get("redaction", [])),
        intitule=fiche.intitule, entreprise=fiche.entreprise, contrat=fiche.contrat, lieu=fiche.lieu,
        exigences="\n".join(f"- {e.texte}" for e in fiche.exigences), mots_cles=", ".join(fiche.mots_cles),
        recherche=offres.recherche_en_texte(p), profil=offres.profil_en_texte(p),
        contrat_alternance=p.get("recherche", {}).get("contrat_alternance", "alternance"),
        competences="\n".join(f"- {c['nom']}" for c in p.get("competences", [])),
    ) + rubrique_demandes(demandes))
    return controler(brut, p, fiche.mots_cles)


def periode(debut: str, fin: str) -> str:
    """« 2021 - 2025 (4 ans) » : la durée se lit plus vite que deux dates, et les recruteurs veulent les deux."""
    texte = f"{debut} - {fin}"
    if debut.isdigit() and fin.isdigit() and int(fin) > int(debut):
        ans = int(fin) - int(debut)
        texte += f" ({ans} an{'s' if ans > 1 else ''})"
    return texte


def _lignes_des_blocs(blocs: list[Bloc], connus: dict[str, dict], entete, retouches: dict[str, str]) -> list[str]:
    lignes = []
    for bloc in blocs:
        element = connus[bloc.id]
        textes = {fait["id"]: retouches.get(fait["id"], fait["texte"]) for fait in element["faits"]}
        lignes += ["", entete(element)] + [f"- {textes[f]}" for f in bloc.faits]
    return lignes


def en_texte(selection: Selection, p: dict) -> str:
    """Le CV en une colonne, dans l'ordre où une machine doit le lire."""
    i = p["identite"]
    retouches = {r.fait: r.texte for r in selection.reformulations}
    linkedin = (i.get("linkedin") or "").removeprefix("https://").removeprefix("www.").rstrip("/")    # plus court, se lit pareil
    contact = [i.get("ville"), i.get("telephone"), i.get("email"), linkedin,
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
            lambda e: f"{e['nom']} ({e.get('periode', '')})" + (f" : {', '.join(e['technos'][:8])}" if e.get("technos") else ""),
            retouches)
    if selection.experiences:
        lignes += ["", "EXPÉRIENCE PROFESSIONNELLE"] + _lignes_des_blocs(
            selection.experiences, {e["id"]: e for e in p["experiences"]},
            lambda e: f"{e['poste']}, {e['employeur']}, {e.get('lieu', '')} ({periode(e.get('debut', ''), e.get('fin', ''))})",
            retouches)
    if p.get("langues"):
        lignes += ["", "LANGUES", ", ".join(f"{l['langue']} ({l['niveau']})" for l in p["langues"])]
    return "\n".join(lignes)


def preuves_oubliees(selection: Selection, rapprochement: dict, p: dict) -> list[str]:
    """Les faits de projets ou d'expériences qui prouvent une exigence de l'offre mais que la sélection n'a pas repris.
    Formations, langues et compétences sont toujours dans le CV : seules les lignes choisies peuvent manquer."""
    retenus = {f for bloc in selection.projets + selection.experiences for f in bloc.faits}
    faits = {f["id"] for bloc in p.get("projets", []) + p.get("experiences", []) for f in bloc.get("faits", [])}
    cites = {preuve for ligne in rapprochement.get("lignes", []) if ligne.get("couverture") == "prouvée"
             for preuve in ligne.get("preuves", [])}
    return sorted((cites & faits) - retenus)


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
    origine = profil_maitre.faits(p)
    for r in selection.reformulations:
        print(f"\n✏️  {origine.get(r.fait, r.fait)}\n → {r.texte}")
    oubliees = preuves_oubliees(selection, resultat["rapprochement"], p)
    print("\n---\nPreuves d'une exigence non reprises :", ", ".join(oubliees) if oubliees else "aucune")


if __name__ == "__main__":
    main(sys.argv[1:])

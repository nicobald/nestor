"""Sous-agent alternance, étape 2 : la fiche d'une offre et son rapprochement avec le profil.

    texte de l'offre ──Haiku──> Fiche (toujours les mêmes champs)
    Fiche + profil   ──Haiku──> pour chaque exigence ET chaque mission, le fait du profil qui la prouve
    puis le CODE vérifie les preuves citées et calcule la note.

Règle « au culot » : un diplôme exigé, un autre contrat, un rythme imposé ou une date
passée n'éliminent jamais une offre. Ils sont listés dans `ecarts`, et hors de la note.

    uv run python offres.py offres/echantillon      traite chaque .md du dossier
"""

import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

import profil as profil_maitre

MODELE = "anthropic:claude-haiku-5-5"
DOSSIER_FICHES = Path(__file__).parent / "offres" / "fiches"
POIDS_OBLIGATOIRE, POIDS_SOUHAITEE, POIDS_MISSION = 2, 1, 1
MISSIONS_MAX = 6
ESSAIS = 3
# Mesuré le 25/12/2026 sur 23 offres, 3 passages : la note bouge de 7 points en moyenne avec Haiku
# (5 avec Sonnet, 28 fois plus cher). On fait donc 3 passages Haiku et on garde celui du milieu.
PASSAGES = 3
EXIGENCES_MIN = 3       # en dessous, la note repose sur trop peu de choses pour être fiable
VALEUR = {"prouvée": 1.0, "partielle": 0.5, "absente": 0.0}
# Hors de la note : le diplôme et les années d'expérience sont des écarts à traiter de front ;
# les qualités humaines sont demandées par toutes les offres et ne se prouvent pas sur pièce.
HORS_NOTE = {"diplôme", "expérience", "savoir-être"}
# Mesuré le 27/12/2026 sur 177 offres : un tiers reposait sur deux exigences ou moins, parce que beaucoup d'offres
# ne listent que des qualités humaines. Les missions (ce que le poste fait faire) comptent donc aussi dans la note.


class Exigence(BaseModel):
    texte: str = Field(description="L'exigence, courte, dans les mots de l'offre")
    obligatoire: bool = Field(description="Vrai si l'offre l'impose ; faux si c'est un plus ou un souhait")
    type: Literal["technique", "savoir-être", "langue", "diplôme", "expérience", "autre", "mission"]


class Fiche(BaseModel):
    entreprise: str
    intitule: str
    lieu: str = Field(description="Ville, ou « non précisé »")
    pays: str
    teletravail: str | None = Field(description="Ce que l'offre dit du télétravail, sinon null")
    apprentissage_seulement: bool = Field(default=False, description="Vrai SEULEMENT si l'offre impose le contrat "
                                          "d'apprentissage ou une limite d'âge (moins de 30 ans, 18-29 ans) sans accepter le "
                                          "contrat de professionnalisation. « Alternance » sans précision = faux")
    teletravail_complet: bool = Field(default=False, description="Vrai SEULEMENT si l'offre dit que le poste peut se faire "
                                      "entièrement à distance (full remote). Hybride ou quelques jours par semaine = faux")
    contrat: Literal["alternance", "stage", "CDI", "CDD", "étudiant salarié", "autre", "non précisé"] = Field(
        description="Le contrat d'après l'intitulé et le texte de l'offre ; l'en-tête du site ne sert que s'ils ne disent rien "
                    "(intern, trainee, stagiaire = stage ; apprenti, alternant = alternance ; Werkstudent = étudiant salarié)")
    debut: str | None = Field(description="Date ou période de début souhaitée, sinon null")
    duree: str | None
    rythme: str | None = Field(description="Rythme école/entreprise s'il est indiqué, sinon null")
    diplome: str | None = Field(description="Niveau ou diplôme demandé (ex. « Bac+5 en préparation »), sinon null")
    experience: str | None = Field(description="Expérience demandée (ex. « 2 ans »), sinon null")
    domaine: Literal["cybersécurité", "IA", "cybersécurité et IA", "autre"]
    missions: list[str] = Field(description="Les missions, 6 au plus, une ligne chacune")
    exigences: list[Exigence] = Field(description="Tout ce que l'offre demande au candidat, 12 au plus")
    mots_cles: list[str] = Field(description="Technologies, outils, normes et métiers cités, écrits EXACTEMENT comme dans l'offre")
    entreprise_infos: str | None = Field(description="Taille, secteur, produit : seulement ce que l'offre en dit")
    candidature: str | None = Field(description="Comment postuler ou qui contacter, si l'offre le dit")
    signaux: list[str] = Field(description="Incohérences ou alertes : date de début déjà passée, intitulé qui contredit le texte, offre très vague…")


class Ligne(BaseModel):
    exigence: int = Field(description="Numéro de l'exigence dans la fiche, à partir de 0")
    couverture: Literal["prouvée", "partielle", "absente"]
    preuves: list[str] = Field(description="Identifiants du profil qui prouvent l'exigence (vide si absente)")
    commentaire: str = Field(description="Une phrase : pourquoi, ou ce qui manque")


class Rapprochement(BaseModel):
    lignes: list[Ligne]
    angle: str = Field(description="Identifiant de l'angle d'attaque le plus fort pour cette offre")
    raison_angle: str
    ecarts: list[str] = Field(description="Diplôme, contrat, rythme, date, expérience : ce qui ne colle pas et que le mail devra traiter de front")


PROMPT_FICHE = """Tu remplis la fiche d'une offre d'emploi. Tu ne mets que ce que le texte dit : \
si une information n'y est pas, tu réponds null ou une liste vide, jamais une supposition. \
Nous sommes le {aujourd_hui}.

En-tête fourni par le site (son champ « contrat » est souvent faux : l'intitulé et le texte priment) :
{entete}

Texte de l'offre :
{texte}"""

PROMPT_RAPPROCHEMENT = """Tu rapproches une offre du profil d'un candidat. Pour CHAQUE exigence numérotée, \
tu cherches dans le profil les faits qui la prouvent et tu cites leurs identifiants.
- « prouvée » : un fait du profil montre exactement cela.
- « partielle » : un fait voisin (autre outil du même genre, même compétence dans un autre contexte).
- « absente » : rien dans le profil.
Une ligne marquée « mission » est une tâche du poste : elle est « prouvée » si un fait du profil montre que le candidat a déjà fait ce travail, « partielle » s'il a fait un travail voisin.
Tu ne cites que des identifiants présents dans le profil. Tu n'es pas complaisant : en cas de doute, « partielle ».
Dans `ecarts`, tu listes UNIQUEMENT les vrais désaccords entre l'offre et le candidat : diplôme, contrat, rythme, \
date de début, années d'expérience, pays. Une ligne courte par écart. Si l'offre ne précise pas un point, ou si le \
candidat le remplit, tu n'écris rien dessus. Ces écarts n'éliminent jamais l'offre.

CE QUE LE CANDIDAT CHERCHE
{recherche}

PROFIL
{profil}

ANGLES POSSIBLES
{angles}

OFFRE : {intitule} chez {entreprise} ({contrat}, {lieu})
Diplôme demandé : {diplome} · Expérience : {experience} · Rythme : {rythme} · Début : {debut}
EXIGENCES
{exigences}"""


def lire_offre(fichier: Path) -> tuple[dict[str, str], str]:
    """Sépare l'en-tête (clé: valeur) du texte de l'offre, au premier trait « --- »."""
    contenu = fichier.read_text(encoding="utf-8")
    haut, trait, texte = contenu.partition("\n---\n")
    if not trait:
        raise ValueError(f"{fichier.name} : pas de ligne « --- » entre l'en-tête et le texte")
    entete = {}
    for ligne in haut.splitlines():
        cle, deux_points, valeur = ligne.partition(":")
        if deux_points:
            entete[cle.strip()] = valeur.strip()
    if not texte.strip():
        raise ValueError(f"{fichier.name} : texte de l'offre vide")
    return entete, texte.strip()


def profil_en_texte(p: dict) -> str:
    """Le profil tel que le modèle le lit : une ligne par fait, précédée de son identifiant."""
    lignes = []
    for f in p.get("formations", []):
        note = f" [{f['note_redaction']}]" if f.get("note_redaction") else ""
        lignes.append(f"[{f['id']}] Formation : {f['titre']}, {f.get('etablissement', '')} ({f.get('fin', '')}){note}")
    for rubrique in profil_maitre.RUBRIQUES_A_FAITS:
        for e in p.get(rubrique, []):
            nom = e.get("nom") or f"{e.get('poste')} chez {e.get('employeur')}"
            technos = f" · technos : {', '.join(e['technos'])}" if e.get("technos") else ""
            lignes.append(f"[{e['id']}] {nom} ({e.get('periode') or e.get('debut', '') + '-' + e.get('fin', '')}){technos}")
            lignes += [f"    [{fait['id']}] {fait['texte']}" for fait in e.get("faits", [])]
    lignes += [f"[{l['id']}] Langue : {l['langue']} ({l['niveau']})" for l in p.get("langues", [])]
    return "\n".join(lignes)


def recherche_en_texte(p: dict) -> str:
    r = p.get("recherche", {})
    return (f"Contrats acceptés : {', '.join(r.get('contrats', []))} (un stage ou un autre contrat se discute).\n"
            f"Zone : {r.get('zone', 'non précisée')}. Début : {r.get('debut', 'non précisé')}.\n"
            f"Rythmes école/entreprise possibles : {' ; '.join(r.get('rythmes_42', []))}.")


def controler(rapprochement: Rapprochement, fiche: Fiche, ids_connus: set[str], angles: set[str]) -> Rapprochement:
    """Ce que le code impose au modèle : pas de preuve inventée, pas de « prouvée » sans preuve."""
    lignes = []
    for ligne in rapprochement.lignes:
        if not 0 <= ligne.exigence < len(fiche.exigences):
            continue                                   # exigence qui n'existe pas dans la fiche
        preuves = [i for i in ligne.preuves if i in ids_connus]
        couverture = ligne.couverture if preuves else "absente"
        lignes.append(ligne.model_copy(update={"preuves": preuves, "couverture": couverture}))
    angle = rapprochement.angle if rapprochement.angle in angles else ""
    return rapprochement.model_copy(update={"lignes": lignes, "angle": angle})


def note(fiche: Fiche, rapprochement: Rapprochement) -> int | None:
    """Note sur 100. Une exigence obligatoire pèse double ; une exigence non traitée compte zéro."""
    couverture = {ligne.exigence: ligne.couverture for ligne in rapprochement.lignes}
    total = obtenu = 0.0
    for numero, exigence in enumerate(fiche.exigences):
        if exigence.type in HORS_NOTE:
            continue
        poids = POIDS_MISSION if exigence.type == "mission" else POIDS_OBLIGATOIRE if exigence.obligatoire else POIDS_SOUHAITEE
        total += poids
        obtenu += poids * VALEUR[couverture.get(numero, "absente")]
    return round(100 * obtenu / total) if total else None


def avec_missions(fiche: Fiche) -> Fiche:
    """La fiche telle qu'elle est notée : ses exigences, suivies de ses missions (jamais obligatoires)."""
    missions = [Exigence(texte=m.strip(), obligatoire=False, type="mission") for m in fiche.missions if m.strip()]
    return fiche.model_copy(update={"exigences": [*fiche.exigences, *missions[:MISSIONS_MAX]]})


def exigences_notees(fiche: Fiche) -> int:
    """Sur combien d'exigences la note repose : avec une ou deux, elle ne veut pas dire grand-chose."""
    return sum(1 for e in fiche.exigences if e.type not in HORS_NOTE)


def trous(fiche: Fiche, rapprochement: Rapprochement) -> list[str]:
    """Les exigences obligatoires que le profil ne prouve pas du tout."""
    couverture = {ligne.exigence: ligne.couverture for ligne in rapprochement.lignes}
    return [e.texte for n, e in enumerate(fiche.exigences)
            if e.obligatoire and e.type not in HORS_NOTE and couverture.get(n, "absente") == "absente"]


def demander(modele, prompt: str, essais: int = ESSAIS):
    """Interroge le modèle ; s'il rend une réponse mal formée (ça arrive une fois sur dix), on redemande."""
    for essai in range(essais):
        try:
            return modele.invoke(prompt)
        except Exception:
            if essai == essais - 1:
                raise


def faire_fiche(entete: dict, texte: str, modele, aujourd_hui: str) -> Fiche:
    en_tete = "\n".join(f"{cle}: {valeur}" for cle, valeur in entete.items())
    return demander(modele, PROMPT_FICHE.format(aujourd_hui=aujourd_hui, entete=en_tete, texte=texte))


def _etiquette(e: Exigence) -> str:
    return "mission" if e.type == "mission" else f"{'obligatoire' if e.obligatoire else 'souhaitée'}, {e.type}"


def rapprocher(fiche: Fiche, p: dict, modele) -> Rapprochement:
    angles = {a["id"]: a["titre"] for a in p.get("angles", [])}
    brut = demander(modele, PROMPT_RAPPROCHEMENT.format(
        profil=profil_en_texte(p),
        recherche=recherche_en_texte(p),
        angles="\n".join(f"[{i}] {titre}" for i, titre in angles.items()),
        intitule=fiche.intitule, entreprise=fiche.entreprise, contrat=fiche.contrat, lieu=fiche.lieu,
        diplome=fiche.diplome, experience=fiche.experience, rythme=fiche.rythme, debut=fiche.debut,
        exigences="\n".join(f"{n}. [{_etiquette(e)}] {e.texte}" for n, e in enumerate(fiche.exigences)),
    ))
    return controler(brut, fiche, profil_maitre.identifiants(p), set(angles))


def rapprocher_plusieurs(fiche: Fiche, p: dict, modele, passages: int = PASSAGES) -> tuple[Rapprochement, list[int]]:
    """Plusieurs passages ; rend celui dont la note est au milieu, et toutes les notes obtenues."""
    essais = [rapprocher(fiche, p, modele) for _ in range(passages)]
    classes = sorted(essais, key=lambda r: note(fiche, r) or 0)
    return classes[len(classes) // 2], [note(fiche, r) or 0 for r in classes]


def traiter(fichier: Path, p: dict, modele_fiche, modele_rapprochement, aujourd_hui: str) -> dict:
    """Une offre rangée dans un fichier (en-tête, « --- », texte)."""
    entete, texte = lire_offre(fichier)
    return {"fichier": fichier.name, **traiter_texte(entete, texte, p, modele_fiche, modele_rapprochement, aujourd_hui)}


def traiter_texte(entete: dict, texte: str, p: dict, modele_fiche, modele_rapprochement, aujourd_hui: str) -> dict:
    """Une offre déjà en mémoire (collecte.py) : fiche, rapprochement, note."""
    fiche = faire_fiche(entete, texte, modele_fiche, aujourd_hui)
    return evaluer(fiche, p, modele_rapprochement, entete.get("url", ""))


def evaluer(fiche: Fiche, p: dict, modele_rapprochement, url: str = "") -> dict:
    """Rapprochement et note d'une fiche déjà faite. La note porte sur les exigences ET les missions ;
    le rapprochement rangé ne garde que les exigences (le CV et la lettre s'en servent), les missions sont à côté."""
    notee = avec_missions(fiche)
    rapprochement, notes = rapprocher_plusieurs(notee, p, modele_rapprochement)
    nombre = len(fiche.exigences)
    sur_exigences = rapprochement.model_copy(update={"lignes": [l for l in rapprochement.lignes if l.exigence < nombre]})
    missions = [{"mission": notee.exigences[l.exigence].texte, "couverture": l.couverture, "preuves": l.preuves}
                for l in rapprochement.lignes if l.exigence >= nombre]
    return {
        "notes_des_passages": notes, "fiable": exigences_notees(notee) >= EXIGENCES_MIN, "url": url,
        "note": note(notee, rapprochement), "exigences_notees": exigences_notees(notee),
        "trous": trous(notee, rapprochement),
        "fiche": fiche.model_dump(), "rapprochement": sur_exigences.model_dump(), "missions": missions,
    }


def main(args: list[str]) -> None:
    from datetime import date

    from couts import modele       # importé ici : les tests n'ont besoin ni de la clé ni de la base

    if len(args) != 1 or not Path(args[0]).is_dir():
        raise SystemExit(__doc__)
    try:
        p = profil_maitre.charger()
    except (OSError, profil_maitre.ProfilInvalide) as e:
        raise SystemExit(f"❌ {e}")
    modele_fiche = modele(MODELE, "alternance-fiche", max_tokens=4000).with_structured_output(Fiche)
    modele_rapprochement = modele(MODELE, "alternance-rapprochement", max_tokens=4000).with_structured_output(Rapprochement)
    DOSSIER_FICHES.mkdir(parents=True, exist_ok=True)
    for fichier in sorted(Path(args[0]).glob("[0-9]*.md")):
        resultat = None
        for essai in range(ESSAIS):     # le modèle rend parfois une fiche mal formée : on redemande
            try:
                resultat = traiter(fichier, p, modele_fiche, modele_rapprochement, date.today().isoformat())
                break
            except Exception as e:      # une offre illisible ne doit pas arrêter les autres
                print(f"❌ {fichier.name} (essai {essai + 1}/{ESSAIS}) : {type(e).__name__} : {str(e)[:300]}")
        if resultat is None:
            continue
        (DOSSIER_FICHES / f"{fichier.stem}.json").write_text(
            json.dumps(resultat, ensure_ascii=False, indent=2), encoding="utf-8")
        fiche = resultat["fiche"]
        print(f"{fichier.stem} · {resultat['note']}/100 {'' if resultat['fiable'] else '(peu fiable) '}"
              f"sur {resultat['exigences_notees']} exigence(s), passages {resultat['notes_des_passages']} · {fiche['contrat']} · {fiche['entreprise']} · "
              f"{fiche['intitule']} · {fiche['lieu']} · angle {resultat['rapprochement']['angle']} · "
              f"{len(resultat['trous'])} trou(s)")


if __name__ == "__main__":
    main(sys.argv[1:])

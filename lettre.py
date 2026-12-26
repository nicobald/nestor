"""La lettre de motivation et le mail d'accompagnement, pour UNE offre.

Le modèle rédige, mais chaque paragraphe dit sur quels faits du profil il s'appuie. Le code vérifie :
les faits cités existent, aucun chiffre n'apparaît qui ne soit ni dans le profil ni dans l'offre, et la
lettre tient dans la longueur fixée. Ce qui ne passe pas est listé à côté de la lettre : c'est à relire.

    uv run python lettre.py 204        la lettre et le mail pour l'offre 204 de la base
"""

import json
import re
import sys

from pydantic import BaseModel, Field

import collecte
import cv
import offres
import profil as profil_maitre
from couts import modele

MODELE = "anthropic:claude-sonnet-5-5"
MOTS_MAX = 400                       # une page pleine, pas plus
REECRITURES = 2                      # si le contrôle trouve des défauts, le modèle réécrit, deux fois au plus
MOTS_MIN = 300                       # en dessous, elle paraît expédiée (son retour du 26/12/2026)
NOMBRE = re.compile(r"\d+(?:[.,]\d+)?")
# Aucun diplôme n'est acquis tant que le profil ne le dit pas : ces mots-là sont une fausse déclaration.
DIPLOME_AFFIRME = re.compile(r"\b(titulaire|diplômée?|licenciée? en|obtenu ma|obtenu une|obtenu mon|détenteur|validé (?:ma|mon|une?)"
                             r"|(?:licence|master|diplôme|bachelor|titre)(?: \w+){0,3} (?:obtenue?|validée?|acquise?))\b", re.I)
# Tournures qu'il trouve lourdes (26/12/2026) : le pronom « y » à toutes les sauces.
PRONOM_Y = re.compile(r"(?<![\w-])(?:j'y|s'y|n'y|l'y|m'y|t'y|y)(?![\w-])(?! a\b| compris\b| (?:aura|avait|aurait|eut|ait)\b)", re.I)
# La chute demande un entretien pour le poste : il cherche un emploi, il ne vend pas un produit (26/12/2026).
DEMONSTRATION = re.compile(r"\b(démonstration|démo|(?:montrer|présenter) (?:(?:mon|mes|ma|un|une|le|la|les) (?:projets?|application|outil|assistant)|[A-ZÉ]\w+))\b")
REPRISES_MAX = 2                     # une même attaque de phrase ne revient pas plus de deux fois
FORMULES = ("je me permets", "c'est avec", "vivement", "passionné", "dynamique", "force de proposition",
            "n'hésitez pas", "je reste à votre disposition", "—", "–")


class Paragraphe(BaseModel):
    titre: str = Field(default="", description="Facultatif : deux à quatre mots qui annoncent le paragraphe, pour les paragraphes « ce que je vous apporte »")
    texte: str
    preuves: list[str] = Field(description="Identifiants des faits du profil sur lesquels ce paragraphe s'appuie ; vide s'il n'affirme rien sur lui")


class Lettre(BaseModel):
    objet: str = Field(description="Objet du mail : candidature, intitulé exact du poste, type de contrat")
    paragraphes: list[Paragraphe] = Field(description="5 ou 6 paragraphes, sans formule d'appel ni de politesse")
    mail: str = Field(description="Le mail d'accompagnement : 3 phrases, il annonce le CV et la lettre joints")


PROMPT = """Tu écris la lettre de motivation d'un candidat pour UNE offre, à la première personne. {parcours} \
Sa lettre doit se lire comme une bonne proposition commerciale. Elle part du besoin de \
l'entreprise, montre ce qu'il lui apporte, preuve à l'appui, et donne envie de le rencontrer. Le lecteur doit finir \
en se disant « celui-là, je veux le voir ».

Ses consignes :
{consignes}

Le plan (vous, moi, nous) :
1. L'accroche, sans titre : deux ou trois phrases sur CE que l'entreprise cherche à faire, tiré de l'offre, et \
pourquoi il est la bonne personne pour l'y aider. Ne commence ni par « je » ni par sa formation.
2. Trois paragraphes « ce que je vous apporte », chacun avec un titre de deux à quatre mots. Chacun suit le même \
mouvement : votre besoin (une mission ou une exigence de l'offre), ma preuve (un projet ou un fait précis du \
profil), ce que vous y gagnez. Ses projets d'abord. L'un des trois porte sur ce que son premier métier lui a \
donné et que les profils purement techniques ont rarement : {atout}. C'est une force, il ne s'excuse pas de son parcours.
3. Un paragraphe court, sans titre : le contrat ({contrat}), le début possible, le rythme, et s'il manque une \
exigence importante, ce qu'il fait déjà pour la combler, dit avec assurance. Pour un CDI : il est disponible à \
temps plein ; ne mentionne pas que son cursus continue. Pour une alternance : le rythme école/entreprise.
4. La chute, sans titre : il demande un entretien pour parler du POSTE et de ce qu'il peut faire pour l'équipe, \
en une ou deux phrases. C'est lui qu'il propose, pas ses projets : ne propose JAMAIS de présenter, montrer ou \
faire une démonstration de Nestor ou d'un autre projet.

Le style (c'est là qu'il juge la lettre) :
- Un français soigné, celui d'une lettre qu'on a pris le temps d'écrire : phrases complètes, liées entre elles \
(parce que, ce qui, si bien que, d'où), vocabulaire précis et varié, verbes forts. Alterne phrases courtes et \
phrases plus amples. Pas de style télégraphique ni de phrases hachées mises bout à bout.
- N'emploie JAMAIS le pronom « y » (« j'y ai », « j'y suis », « ils y gagnent », « s'y retrouvent ») : nomme la chose. \
Écris « dans ce projet, j'ai suivi les coûts », pas « j'y suis les coûts ». Évite aussi « en » comme pronom vague.
- Ne répète pas la même tournure d'un paragraphe à l'autre : chaque paragraphe finit sur le bénéfice pour \
l'entreprise, dit à chaque fois d'une manière différente (jamais trois fois « Vous gagnez »).
- Concret avant tout : un fait, un chiffre du profil, un nom de projet valent mieux qu'une qualité affirmée.
- Assurance sans vantardise : pas d'adjectif flatteur sur lui-même, pas de formule toute faite, pas de tiret long, \
pas de liste à puces. Le texte doit sembler écrit par lui.

Les limites :
- Tu n'affirmes sur lui que ce que le profil dit. Chaque paragraphe qui parle de lui cite les faits utilisés.
- Aucun chiffre qui ne soit dans le profil ou dans l'offre.
- Ne dis d'aucun diplôme qu'il est obtenu : pas de « titulaire », « diplômé », « licence obtenue ». Respecte les notes \
entre crochets du profil.
- Ne parle ni de nationalité, ni d'autorisation de travail, ni de permis, ni de salaire, sauf si le profil le dit.
- Entre {mots_min} et {mots_max} mots pour toute la lettre. Langue : {langue}.

## L'offre
{intitule} chez {entreprise} ({contrat_offre}, {lieu})
Ce que fait l'entreprise : {entreprise_infos}
Missions :
{missions}
Exigences :
{exigences}
Ce qui lui manque d'après le rapprochement : {trous}

## Ce qu'il cherche
{recherche}

## Son profil
{profil}
"""


def contrat_vise(fiche: offres.Fiche, p: dict) -> str:
    if fiche.contrat == "alternance":
        return p.get("recherche", {}).get("contrat_alternance", "alternance")
    return fiche.contrat


def nombres(texte: str) -> set[str]:
    return {n.replace(",", ".") for n in NOMBRE.findall(texte)}


def texte_de(lettre: Lettre, titres: bool = False) -> str:
    """Le corps de la lettre. Avec `titres`, chaque titre de paragraphe est mis entre ** ** (gras dans le PDF)."""
    return "\n\n".join((f"**{par.titre.strip().rstrip('.')}.** " if titres and par.titre.strip() else "") + par.texte
                       for par in lettre.paragraphes)


def controler(lettre: Lettre, p: dict, texte_offre: str) -> tuple[Lettre, list[str]]:
    """Retire les preuves inventées et rend la liste de ce qui est à relire."""
    connus = profil_maitre.identifiants(p)
    propre = lettre.model_copy(update={"paragraphes": [
        par.model_copy(update={"preuves": [i for i in par.preuves if i in connus]}) for par in lettre.paragraphes]})
    alertes = []
    inventees = sorted({i for par in lettre.paragraphes for i in par.preuves} - connus)
    if inventees:
        alertes.append("preuves inconnues du profil : " + ", ".join(inventees))
    permis = nombres(offres.profil_en_texte(p)) | nombres(texte_offre)
    inconnus = sorted(nombres(texte_de(lettre)) - permis)
    if inconnus:
        alertes.append("chiffres absents du profil et de l'offre : " + ", ".join(inconnus))
    mots = len(texte_de(lettre).split())
    if mots > MOTS_MAX:
        alertes.append(f"{mots} mots au lieu de {MOTS_MAX} au plus")
    if mots < MOTS_MIN:
        alertes.append(f"{mots} mots : lettre trop courte (au moins {MOTS_MIN})")
    affirme = sorted({m.group().lower() for m in DIPLOME_AFFIRME.finditer(texte_de(lettre) + " " + lettre.mail)})
    if affirme:
        alertes.append("⛔ diplôme présenté comme obtenu : " + ", ".join(affirme))
    lourdeurs = PRONOM_Y.findall(texte_de(lettre))
    if lourdeurs:
        alertes.append(f"style : pronom « y » employé {len(lourdeurs)} fois")
    attaques = [" ".join(phrase.split()[:2]).lower() for phrase in re.split(r"(?<=[.!?])\s+", texte_de(lettre)) if phrase.strip()]
    repetees = sorted({a for a in attaques if attaques.count(a) > REPRISES_MAX and len(a) > 3})
    if repetees:
        alertes.append("style : attaque de phrase répétée : " + ", ".join(repetees))
    if DEMONSTRATION.search(texte_de(lettre)):
        alertes.append("la lettre propose de présenter un projet : la chute doit demander un entretien pour le poste")
    formules = [f for f in FORMULES if f in texte_de(lettre).lower() or f in lettre.mail.lower()]
    if formules:
        alertes.append("formules toutes faites : " + ", ".join(formules))
    return propre, alertes


def ecrire(fiche: offres.Fiche, trous: list[str], p: dict, modele_,
           demandes: list[str] | None = None) -> tuple[Lettre, list[str]]:
    exigences = "\n".join(f"- {e.texte}" for e in fiche.exigences)
    missions = "\n".join(f"- {m}" for m in fiche.missions)
    prompt = PROMPT.format(
        consignes="\n".join(f"- {c}" for c in p.get("consignes", {}).get("redaction", [])),
        contrat=contrat_vise(fiche, p), mots_max=MOTS_MAX, mots_min=MOTS_MIN,
        parcours=p.get("consignes", {}).get("lettre_parcours", ""),
        atout=p.get("consignes", {}).get("lettre_atout", "ce que le profil montre de son expérience précédente"),
        langue="celle de l'offre (français par défaut)",
        intitule=fiche.intitule, entreprise=fiche.entreprise, contrat_offre=fiche.contrat, lieu=fiche.lieu,
        entreprise_infos=fiche.entreprise_infos or "non précisé", missions=missions, exigences=exigences,
        trous=" ; ".join(trous) or "rien d'important",
        recherche=offres.recherche_en_texte(p), profil=offres.profil_en_texte(p)) + cv.rubrique_demandes(demandes)
    texte_offre = " ".join([fiche.intitule, fiche.entreprise_infos or "", missions, exigences])
    propre, alertes = controler(offres.demander(modele_, prompt), p, texte_offre)
    for _ in range(REECRITURES):          # le contrôle a trouvé des défauts : on les donne au modèle et il réécrit
        if not alertes:
            break
        reprise = (prompt + "\n\n## Ta version précédente\n" + texte_de(propre, titres=True)
                   + "\n\n## Ses défauts, à corriger sans rien perdre du reste\n" + "\n".join(f"- {a}" for a in alertes))
        propre, alertes = controler(offres.demander(modele_, reprise), p, texte_offre)
    return propre, alertes


def en_texte(lettre: Lettre, p: dict, entreprise: str) -> str:
    i = p["identite"]
    return "\n".join([i["nom"], " | ".join(x for x in (i.get("ville"), i.get("telephone"), i.get("email")) if x), "",
                      f"À l'attention de l'équipe de recrutement de {entreprise}", f"Objet : {lettre.objet}", "",
                      "Madame, Monsieur,", "", texte_de(lettre, titres=True), "",
                      "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.", "", i["nom"]])


def main(args: list[str]) -> None:
    if len(args) != 1 or not args[0].isdigit():
        sys.exit(__doc__)
    ligne = collecte.db().execute("SELECT resultat FROM offres WHERE rowid = ? AND resultat IS NOT NULL",
                                  (int(args[0]),)).fetchone()
    if not ligne:
        sys.exit(f"Pas d'offre notée numéro {args[0]}.")
    resultat, p = json.loads(ligne[0]), profil_maitre.charger()
    fiche = offres.Fiche(**resultat["fiche"])
    lettre, alertes = ecrire(fiche, resultat.get("trous", []), p,
                             modele(MODELE, "alternance-lettre", max_tokens=8000).with_structured_output(Lettre))
    print(en_texte(lettre, p, fiche.entreprise), "\n\n--- mail ---\n" + lettre.mail)
    print("\n--- contrôle ---\n" + ("✅ rien à signaler" if not alertes else "⚠️ " + "\n⚠️ ".join(alertes)))


if __name__ == "__main__":
    main(sys.argv[1:])

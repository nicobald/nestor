"""Le CV en PDF, fabriqué sur place, puis relu comme le ferait un logiciel de recrutement.

    cv.py choisit le contenu  →  en_html() le met en page  →  en_pdf()  →  verifier() relit le PDF

Une colonne, du vrai texte, pas d'image ni de tableau : l'ordre de lecture d'une machine est celui
de la page. verifier() extrait le texte du PDF et dit ce qui cloche (plus d'une page, coordonnées
absentes, rubriques dans le désordre, ligne perdue). Un CV qui ne passe pas n'est pas montré.

    uv run python cv_pdf.py 204          fabrique cv/204.pdf pour l'offre 204 et affiche le contrôle
"""

import io
import json
import re
import sys
from html import escape
from pathlib import Path

import pypdf
import weasyprint

import collecte
import cv
import offres
import profil as profil_maitre
from couts import modele

DOSSIER = Path(__file__).parent / "cv"
PAGES_MAX = 1                # sa demande du 26/12/2026 : une page, comme son ancien CV
PHOTO = Path(__file__).parent / "photo.png"     # fichier personnel, hors du dépôt ; absent = CV sans photo
LIGNES_POUR_UNE_PAGE_DE_MOINS = 4     # on sacrifie au plus quatre lignes pour éviter une page de trois lignes
FAITS_MIN, PROJETS_MIN = 2, 3     # en raccourcissant, on ne descend pas sous deux lignes par projet ni trois projets
POIDS_MAX = 2_000_000        # au-delà, SmartRecruiters refuse le fichier et Greenhouse ne le lit plus
RUBRIQUES = ("FORMATION", "COMPÉTENCES", "PROJETS", "EXPÉRIENCE PROFESSIONNELLE", "LANGUES")

POLICES_DOSSIER = Path(__file__).parent / "polices"      # polices libres (licence OFL), fournies avec le projet
POLICES = "".join(f'@font-face {{ font-family: "{nom}"; src: url("{(POLICES_DOSSIER / fichier).resolve().as_uri()}"); }}\n'
                  for nom, fichier in (("Fraunces", "Fraunces.ttf"), ("Source Serif 4", "SourceSerif4.ttf"),
                                       ("IBM Plex Sans", "IBMPlexSans.ttf")))

# Habillage « éditorial » : nom et titres de blocs en caractères à empattements, texte en linéale, un seul vert.
# Pas d'espacement des lettres dans les titres : un extracteur de texte relirait « F O R M A T I O N ».
STYLE = POLICES + """
@page { size: A4; margin: 13mm 17mm 11mm 17mm; }
body { font-family: "IBM Plex Sans", "Ubuntu Sans", sans-serif; font-size: 8.9pt; line-height: 1.36; color: #1f2530; margin: 0; }
h1, h2, h3, p, ul { margin: 0; }
header { border-bottom: 0.6pt solid #0f5c63; padding-bottom: 7pt; margin-bottom: 7pt; }
.photo { float: right; width: 27mm; height: 27mm; border-radius: 3pt; margin-left: 10mm; }
h1 { font-family: "Fraunces", serif; font-weight: 600; font-size: 27pt; line-height: 1.05; color: #14323a; }
.titre { font-family: "Fraunces", serif; font-style: italic; font-size: 12pt; color: #0f5c63; margin: 3pt 0 6pt; }
.contact { font-size: 8.3pt; color: #55626b; }
.accroche { font-family: "Source Serif 4", serif; font-size: 10.3pt; line-height: 1.42; color: #14323a; margin-bottom: 2pt; }
h2 { font-weight: 600; font-size: 8.4pt; color: #0f5c63; margin: 9pt 0 3pt; padding-bottom: 2pt; border-bottom: 0.5pt solid #b9c9cb; }
h3 { font-family: "Source Serif 4", serif; font-weight: 700; font-size: 10.2pt; color: #14323a; margin: 5pt 0 1.5pt; }
h3 .detail { font-family: "IBM Plex Sans", sans-serif; font-weight: 400; font-size: 8.2pt; color: #6b7880; }
section p { margin-bottom: 1.5pt; }
ul { padding-left: 10pt; }
li { margin-bottom: 1pt; }
li::marker { color: #0f5c63; }
.nb { white-space: nowrap; }
"""


MOT_A_TRAIT = re.compile(r"\w+(?:-\w+)+")


def _h(texte: str) -> str:
    """Échappe le texte et interdit la coupure dans un mot à trait d'union : coupé en fin de ligne,
    « multi-agents » est relu « multiagents » par les machines."""
    return MOT_A_TRAIT.sub(lambda m: f'<span class="nb">{m.group()}</span>', escape(texte))


def _decoupe(texte: str) -> dict:
    """Range le CV en texte (cv.en_texte) par rubrique : c'est la même matière, seule la mise en page change."""
    lignes = texte.split("\n")
    parties, courante = {"entete": lignes[:5]}, None
    for ligne in lignes[5:]:
        if ligne in RUBRIQUES:
            courante = parties.setdefault(ligne, [])
        elif courante is not None and ligne:
            courante.append(ligne)
    return parties


def _titre_et_detail(ligne: str) -> tuple[str, str]:
    """Sépare « Poste, employeur » de « (2021 - 2025 (4 ans)) » ou « (période) : technos » : la coupure est à la
    dernière parenthèse ouvrante dont la suite est équilibrée."""
    for debut in sorted((m.start() for m in re.finditer(r" \(", ligne)), reverse=True):
        reste = ligne[debut + 1:]
        if reste.count("(") == reste.count(")"):
            return ligne[:debut], reste
    return ligne, ""


def _rubrique(nom: str, lignes: list[str]) -> str:
    html, liste = [f"<h2>{escape(nom)}</h2>"], False
    for ligne in lignes:
        puce = ligne.startswith("- ")
        if puce and not liste:
            html.append("<ul>")
        if liste and not puce:
            html.append("</ul>")
        liste = puce
        if puce:
            html.append(f"<li>{_h(ligne[2:])}</li>")
        elif nom in ("PROJETS", "EXPÉRIENCE PROFESSIONNELLE"):
            titre, reste = _titre_et_detail(ligne)
            html.append(f'<h3>{_h(titre)} <span class="detail">{_h(reste)}</span></h3>' if reste else f"<h3>{_h(ligne)}</h3>")
        else:
            html.append(f"<p>{_h(ligne)}</p>")
    return "\n".join(html + (["</ul>"] if liste else []))


def en_html(texte: str, photo: Path | None = None) -> str:
    """`photo` : chemin d'une image. Elle flotte à droite de l'en-tête, hors du fil du texte : la relecture
    par une machine n'en est pas changée (verifier() le contrôle)."""
    parties = _decoupe(texte)
    nom, titre, contact, _, accroche = parties["entete"]
    image = f'<img class="photo" src="{photo.resolve().as_uri()}" alt="">' if photo and photo.exists() else ""
    coordonnees = " | ".join(f'<span class="nb">{escape(c)}</span>' for c in contact.split(" | "))
    entete = (f"<header>{image}<h1>{escape(nom)}</h1>" f'<p class="titre">{escape(titre)}</p>'
              f'<p class="contact">{coordonnees}</p></header>')
    sections = [f"<section>{_rubrique(r, parties[r])}</section>" for r in RUBRIQUES if parties.get(r)]
    return (f'<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>CV {escape(nom)}</title>'
            f"<style>{STYLE}</style></head><body>\n{entete}\n<main>"
            f'<p class="accroche">{_h(accroche)}</p>\n' + "\n".join(sections) + "\n</main></body></html>")


STYLE_LETTRE = POLICES + """
@page { size: A4; margin: 19mm 23mm 17mm; }
body { font-family: "Source Serif 4", serif; font-size: 10.6pt; line-height: 1.46; color: #1f2530; }
p { margin: 0 0 8.5pt; text-align: justify; }
strong { font-family: "IBM Plex Sans", sans-serif; font-size: 9.8pt; color: #0f5c63; }
.nom { font-family: "Fraunces", serif; font-size: 19pt; font-weight: 600; color: #14323a; margin: 0; text-align: left; }
.contact { font-family: "IBM Plex Sans", sans-serif; font-size: 8.6pt; color: #55626b; border-bottom: 0.6pt solid #0f5c63;
           padding-bottom: 7pt; margin-bottom: 20pt; text-align: left; }
.nb { white-space: nowrap; }
"""


def lettre_en_html(texte: str) -> str:
    """La lettre (lettre.en_texte) en page A4 : un paragraphe par bloc séparé d'une ligne vide."""
    nom, contact, *reste = texte.split("\n")
    blocs = [b for b in "\n".join(reste).split("\n\n") if b.strip()]
    corps = [f'<p class="nom">{escape(nom)}</p>', f'<p class="contact">{escape(contact)}</p>']
    gras = lambda html: re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    corps += [f"<p>{'<br>'.join(gras(_h(ligne)) for ligne in bloc.strip().split(chr(10)))}</p>" for bloc in blocs]
    return (f'<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Lettre {escape(nom)}</title>'
            f"<style>{STYLE_LETTRE}</style></head><body>\n" + "\n".join(corps) + "\n</body></html>")


def en_pdf(html: str) -> bytes:
    return weasyprint.HTML(string=html).write_pdf()


def _a_plat(texte: str) -> str:
    """Sans retours à la ligne ni espaces doublés : un PDF coupe les lignes où il veut."""
    return " ".join(texte.replace("\u00a0", " ").split())


def verifier(pdf: bytes, texte: str) -> list[str]:
    """Relit le PDF comme une machine. Rend la liste des défauts ; vide = bon à montrer."""
    lecteur = pypdf.PdfReader(io.BytesIO(pdf))
    lu = _a_plat(" ".join(page.extract_text() for page in lecteur.pages))
    defauts = []
    if len(lecteur.pages) > PAGES_MAX:
        defauts.append(f"{len(lecteur.pages)} pages au lieu de {PAGES_MAX}")
    if len(pdf) > POIDS_MAX:
        defauts.append(f"fichier trop lourd ({len(pdf) // 1000} ko)")
    attendues = [_a_plat(ligne.removeprefix("- ")) for ligne in texte.split("\n") if ligne.strip()]
    position = 0
    for ligne in attendues:
        trouvee = lu.find(ligne, position)
        if trouvee < 0:
            defauts.append(("ligne hors de l'ordre : " if ligne in lu else "ligne perdue : ") + ligne[:60])
        else:
            position = trouvee + len(ligne)
    return defauts


def pages(pdf: bytes) -> int:
    return len(pypdf.PdfReader(io.BytesIO(pdf)).pages)


def raccourcir(selection: cv.Selection) -> cv.Selection | None:
    """Retire UNE ligne, la moins utile : le dernier fait du dernier projet qui en a plus de FAITS_MIN,
    sinon le dernier projet, sinon le dernier fait d'une expérience. None s'il n'y a plus rien à retirer."""
    projets, experiences = list(selection.projets), list(selection.experiences)
    for rang in range(len(projets) - 1, -1, -1):
        if len(projets[rang].faits) > FAITS_MIN:
            projets[rang] = cv.Bloc(id=projets[rang].id, faits=projets[rang].faits[:-1])
            return selection.model_copy(update={"projets": projets})
    if len(projets) > PROJETS_MIN:
        return selection.model_copy(update={"projets": projets[:-1]})
    for rang in range(len(experiences) - 1, -1, -1):
        if len(experiences[rang].faits) > 1:
            experiences[rang] = cv.Bloc(id=experiences[rang].id, faits=experiences[rang].faits[:-1])
            return selection.model_copy(update={"experiences": experiences})
    return None


def ajuster(selection: cv.Selection, p: dict) -> cv.Selection:
    """Raccourcit ligne par ligne jusqu'à tenir sur PAGES_MAX. Le modèle a classé du plus utile au moins utile :
    on coupe par la fin."""
    compter = lambda s: pages(en_pdf(en_html(cv.en_texte(s, p), PHOTO)))
    while compter(selection) > PAGES_MAX:
        plus_court = raccourcir(selection)
        if plus_court is None:
            return selection
        selection = plus_court
    # Une dernière page presque vide fait négligé : si quelques lignes en moins suffisent à l'éviter, on les retire.
    essai, depart = selection, compter(selection)
    for _ in range(LIGNES_POUR_UNE_PAGE_DE_MOINS if depart > 1 else 0):
        essai = raccourcir(essai)
        if essai is None:
            break
        if compter(essai) < depart:
            return essai
    return selection


def fabriquer(numero: int, selection: cv.Selection, p: dict) -> tuple[Path, list[str]]:
    selection = ajuster(selection, p)
    texte = cv.en_texte(selection, p)
    pdf = en_pdf(en_html(texte, PHOTO))
    DOSSIER.mkdir(exist_ok=True)
    fichier = DOSSIER / f"{numero}.pdf"
    fichier.write_bytes(pdf)
    (DOSSIER / f"{numero}.txt").write_text(texte, encoding="utf-8")
    return fichier, verifier(pdf, texte)


def main(args: list[str]) -> None:
    if len(args) != 1 or not args[0].isdigit():
        sys.exit(__doc__)
    ligne = collecte.db().execute("SELECT resultat FROM offres WHERE rowid = ? AND resultat IS NOT NULL",
                                  (int(args[0]),)).fetchone()
    if not ligne:
        sys.exit(f"Pas d'offre notée numéro {args[0]}.")
    p = profil_maitre.charger()
    selection = cv.choisir(offres.Fiche(**json.loads(ligne[0])["fiche"]), p,
                           modele(cv.MODELE, "alternance-cv", max_tokens=3000).with_structured_output(cv.Selection))
    fichier, defauts = fabriquer(int(args[0]), selection, p)
    print(f"{fichier}\n" + ("✅ relu sans défaut" if not defauts else "⚠️ " + "\n⚠️ ".join(defauts)))


if __name__ == "__main__":
    main(sys.argv[1:])

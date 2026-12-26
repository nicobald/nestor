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
PAGES_MAX = 2                # choix du 26/12/2026 : rien ne prouve qu'une page fasse mieux que deux
PHOTO = Path(__file__).parent / "photo.png"     # fichier personnel, hors du dépôt ; absent = CV sans photo
LIGNES_POUR_UNE_PAGE_DE_MOINS = 4     # on sacrifie au plus quatre lignes pour éviter une page de trois lignes
FAITS_MIN, PROJETS_MIN = 2, 3     # en raccourcissant, on ne descend pas sous deux lignes par projet ni trois projets
POIDS_MAX = 2_000_000        # au-delà, SmartRecruiters refuse le fichier et Greenhouse ne le lit plus
RUBRIQUES = ("FORMATION", "COMPÉTENCES", "PROJETS", "EXPÉRIENCE PROFESSIONNELLE", "LANGUES")

STYLE = """
@page { size: A4; margin: 13mm 15mm; }
body { font-family: "Open Sauce One", "Ubuntu Sans", "DejaVu Sans", sans-serif; font-size: 9.2pt; line-height: 1.32; color: #1d2433; }
h1 { font-size: 21pt; margin: 0; color: #25364f; }
.titre { font-size: 11pt; color: #5b6b85; margin: 1pt 0 3pt; }
.contact { font-size: 8.6pt; color: #3a4558; margin: 0 0 6pt; }
.accroche { margin: 0 0 4pt; }
h2 { font-size: 10.5pt; letter-spacing: 0.6pt; color: #25364f; border-bottom: 0.8pt solid #25364f; margin: 8pt 0 3pt; padding-bottom: 1pt; }
h3 { font-size: 9.4pt; margin: 4pt 0 1pt; }
h3 .detail { font-weight: normal; color: #5b6b85; }
p { margin: 0 0 1.5pt; }
ul { margin: 0; padding-left: 11pt; }
li { margin: 0 0 0.8pt; }
.nb { white-space: nowrap; }
.photo { float: right; width: 27mm; height: 27mm; border-radius: 50%; margin: 0 0 4pt 10pt; }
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
    image = [f'<img class="photo" src="{photo.resolve().as_uri()}" alt="">'] if photo and photo.exists() else []
    corps = image + [f"<h1>{escape(nom)}</h1>", f'<p class="titre">{escape(titre)}</p>',
             f'<p class="contact">{escape(contact)}</p>', f'<p class="accroche">{_h(accroche)}</p>']
    corps += [_rubrique(nom_rubrique, parties[nom_rubrique]) for nom_rubrique in RUBRIQUES if parties.get(nom_rubrique)]
    return (f'<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>CV {escape(nom)}</title>'
            f"<style>{STYLE}</style></head><body>\n" + "\n".join(corps) + "\n</body></html>")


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

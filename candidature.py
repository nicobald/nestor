"""Une candidature : le CV et la lettre d'UNE offre, préparés, retouchés à ta demande, puis suivis.

    👍 sur une offre  →  preparer()  →  deux PDF sur Telegram + le lien pour postuler
    « ✏️ Modifier » puis un message  →  preparer() de nouveau, avec toutes tes demandes
    « ✅ Envoyée »  →  marquer() : c'est TOI qui déposes le dossier sur le site, Nestor en garde la trace

Nestor n'envoie rien lui-même : les sites de candidature refusent les robots, et les questions
éliminatoires (droit au travail, dates, diplôme) ne se devinent pas.

Table `candidatures` : une ligne par offre, avec la sélection et la lettre validables telles quelles.

    uv run python candidature.py            les candidatures et leur état
    uv run python candidature.py 204        prépare (ou refait) celle de l'offre 204, sans rien envoyer
"""

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import collecte
import cv
import cv_pdf
import lettre
import offres
import profil as profil_maitre
from couts import modele

ETATS = ("prête", "envoyée", "abandonnée")


class CandidatureRefusee(ValueError):
    """La demande n'a pas de sens (le message dit pourquoi)."""


def db(c: sqlite3.Connection | None = None) -> sqlite3.Connection:
    c = c or collecte.db()
    c.execute("""CREATE TABLE IF NOT EXISTS candidatures (
        offre INTEGER PRIMARY KEY, etat TEXT NOT NULL, selection TEXT NOT NULL, lettre TEXT NOT NULL,
        alertes TEXT NOT NULL, demandes TEXT NOT NULL DEFAULT '[]', creee_le TEXT NOT NULL, modifiee_le TEXT NOT NULL)""")
    return c


def modeles() -> tuple:
    return (modele(cv.MODELE, "alternance-cv", max_tokens=6000).with_structured_output(cv.Selection),
            modele(lettre.MODELE, "alternance-lettre", max_tokens=8000).with_structured_output(lettre.Lettre))


def demandes_de(c: sqlite3.Connection, numero: int) -> list[str]:
    ligne = c.execute("SELECT demandes FROM candidatures WHERE offre = ?", (numero,)).fetchone()
    return json.loads(ligne[0]) if ligne else []


def preparer(c: sqlite3.Connection, numero: int, p: dict, modele_cv, modele_lettre, jour: date,
             demande: str = "", dossier: Path | None = None) -> dict:
    """Fabrique le CV et la lettre de l'offre `numero`. `demande` : une retouche que tu viens de demander ;
    elle s'ajoute aux précédentes, pour qu'une correction ne soit pas perdue à la suivante."""
    ligne = c.execute("SELECT resultat, url, entreprise, intitule FROM offres WHERE rowid = ? AND resultat IS NOT NULL",
                      (numero,)).fetchone()
    if not ligne:
        raise CandidatureRefusee(f"Pas d'offre notée numéro {numero}.")
    resultat, url, entreprise, intitule = json.loads(ligne[0]), *ligne[1:]
    fiche = offres.Fiche(**resultat["fiche"])
    demandes = demandes_de(c, numero) + ([demande.strip()] if demande.strip() else [])

    selection = cv_pdf.ajuster(cv.choisir(fiche, p, modele_cv, demandes), p)
    la_lettre, alertes = lettre.ecrire(fiche, resultat.get("trous", []), p, modele_lettre, demandes)
    fichiers, defauts = ecrire_fichiers(numero, selection, la_lettre, p, entreprise, dossier or cv_pdf.DOSSIER)
    alertes = cv.defauts_entete(selection, p, fiche) + defauts + alertes + [f"preuve non reprise dans le CV : {i}" for i in cv.preuves_oubliees(selection, resultat["rapprochement"], p)]

    c.execute("INSERT INTO candidatures (offre, etat, selection, lettre, alertes, demandes, creee_le, modifiee_le) "
              "VALUES (?, 'prête', ?, ?, ?, ?, ?, ?) ON CONFLICT(offre) DO UPDATE SET etat = 'prête', selection = excluded.selection, "
              "lettre = excluded.lettre, alertes = excluded.alertes, demandes = excluded.demandes, modifiee_le = excluded.modifiee_le",
              (numero, selection.model_dump_json(), la_lettre.model_dump_json(), json.dumps(alertes, ensure_ascii=False),
               json.dumps(demandes, ensure_ascii=False), jour.isoformat(), jour.isoformat()))
    return {"numero": numero, "entreprise": entreprise, "intitule": intitule, "url": url, "fichiers": fichiers,
            "alertes": alertes, "mail": la_lettre.mail, "objet": la_lettre.objet,
            "titre": selection.titre, "accroche": selection.accroche,
            "retouches": cv.retouches_en_clair(selection, p), "demandes": demandes}


def ecrire_fichiers(numero: int, selection: cv.Selection, la_lettre: lettre.Lettre, p: dict, entreprise: str,
                    dossier: Path) -> tuple[list[Path], list[str]]:
    """Écrit le CV et la lettre en PDF. Rend les fichiers et les défauts trouvés à la relecture du CV."""
    dossier.mkdir(exist_ok=True)
    nom = "".join(x for x in p["identite"]["nom"].replace(" ", "_") if x.isalnum() or x == "_")
    texte_cv = cv.en_texte(selection, p)
    pdf_cv = cv_pdf.en_pdf(cv_pdf.en_html(texte_cv, cv_pdf.PHOTO))
    fichier_cv, fichier_lettre = dossier / f"{numero}-CV_{nom}.pdf", dossier / f"{numero}-Lettre_{nom}.pdf"
    fichier_cv.write_bytes(pdf_cv)
    fichier_lettre.write_bytes(cv_pdf.en_pdf(cv_pdf.lettre_en_html(lettre.en_texte(la_lettre, p, entreprise))))
    return [fichier_cv, fichier_lettre], cv_pdf.verifier(pdf_cv, texte_cv)


def marquer(c: sqlite3.Connection, numero: int, etat: str, jour: date) -> None:
    if etat not in ETATS:
        raise CandidatureRefusee(f"État « {etat} » inconnu.")
    if not c.execute("UPDATE candidatures SET etat = ?, modifiee_le = ? WHERE offre = ?",
                     (etat, jour.isoformat(), numero)).rowcount:
        raise CandidatureRefusee(f"Pas de candidature pour l'offre {numero}.")


def message(dossier: dict) -> str:
    """Le message qui accompagne les deux PDF sur Telegram."""
    lignes = [f"📨 Candidature prête : {dossier['entreprise']}", dossier["intitule"], "",
              f"🪪 Titre du CV : {dossier['titre']}", f"Accroche : {dossier['accroche']}", ""]
    if dossier["retouches"]:
        lignes.append(f"✏️ {len(dossier['retouches'])} ligne(s) du CV redites avec les mots de l'offre :")
        for avant, apres in dossier["retouches"]:
            lignes += [f"• avant : {avant}", f"  après : {apres}"]
    else:
        lignes.append("✏️ Aucune ligne du CV redite : ce sont les textes de ton profil.")
    if dossier["demandes"]:
        lignes.append("Tes demandes prises en compte : " + " | ".join(dossier["demandes"]))
    lignes += ["⚠️ À relire : " + a for a in dossier["alertes"]] or ["✅ Relecture automatique : rien à signaler."]
    lignes += ["", "Mail d'accompagnement, si le site le demande :", f"Objet : {dossier['objet']}", dossier["mail"], "",
               "C'est toi qui déposes le dossier. Réponds toi-même aux questions du formulaire (droit au travail, "
               "dates, diplôme).", f"Postuler : {dossier['url']}"]
    return "\n".join(lignes)


def boutons(numero: int) -> list[list[dict]]:
    return [[{"text": "✅ Envoyée", "callback_data": f"ca+:{numero}"},
             {"text": "✏️ Modifier", "callback_data": f"cam:{numero}"},
             {"text": "🗑️ Abandonner", "callback_data": f"ca-:{numero}"}]]


def texte_etat(c: sqlite3.Connection) -> str:
    lignes = c.execute("SELECT k.offre, k.etat, k.modifiee_le, o.entreprise, o.intitule FROM candidatures k "
                       "JOIN offres o ON o.rowid = k.offre ORDER BY k.modifiee_le DESC, k.offre").fetchall()
    if not lignes:
        return "Aucune candidature préparée."
    return "Candidatures :\n" + "\n".join(f"  [{n}] {etat} le {jour} · {entreprise} · {intitule}"
                                           for n, etat, jour, entreprise, intitule in lignes)


def main(args: list[str]) -> None:
    c = db()
    if not args:
        print(texte_etat(c))
        return
    if not args[0].isdigit():
        sys.exit(__doc__)
    dossier = preparer(c, int(args[0]), profil_maitre.charger(), *modeles(), date.today(), " ".join(args[1:]))
    print(message(dossier), "\n\n" + "\n".join(str(f) for f in dossier["fichiers"]))


if __name__ == "__main__":
    main(sys.argv[1:])

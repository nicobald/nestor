"""Profil maître : charge profil_maitre.toml et vérifie qu'il tient debout.

Le CV adapté à une offre ne fait que choisir des faits de ce fichier ; `faits()` donne
l'index qui permettra de vérifier que chaque ligne d'un CV vient bien d'ici.

    uv run python profil.py        vérifie le fichier, puis liste les questions ouvertes
"""

import sys
import tomllib
from pathlib import Path

# Le vrai profil est personnel ; sans lui (dépôt public, premier essai), on prend l'exemple.
EXEMPLE = Path(__file__).parent / "profil_maitre.exemple.toml"
FICHIER = Path(__file__).parent / "profil_maitre.toml"
if not FICHIER.exists():
    FICHIER = EXEMPLE
RUBRIQUES_A_FAITS = ("experiences", "projets")
RUBRIQUES_A_PREUVES = ("competences", "angles")
SOURCES = {"cv", "depot", "dit"}


class ProfilInvalide(ValueError):
    """Le fichier se lit, mais son contenu est incohérent."""


def charger(fichier: Path | None = None) -> dict:
    """Lit et vérifie le profil. Lève ProfilInvalide avec toutes les erreurs trouvées."""
    fichier = fichier or FICHIER
    try:
        profil = tomllib.loads(fichier.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ProfilInvalide(f"{fichier.name} : TOML illisible ({e})") from e
    erreurs = verifier(profil)
    if erreurs:
        raise ProfilInvalide("\n".join(erreurs))
    return profil


def _elements(profil: dict) -> list[tuple[str, dict]]:
    """Tout ce qui porte un id : formations, langues, expériences, projets, et leurs faits."""
    trouves = []
    for rubrique in ("formations", "langues", *RUBRIQUES_A_FAITS):
        for element in profil.get(rubrique, []):
            trouves.append((rubrique, element))
            trouves += [(f"{rubrique}.faits", fait) for fait in element.get("faits", [])]
    return trouves


def verifier(profil: dict) -> list[str]:
    """Renvoie la liste des incohérences (vide si tout va bien)."""
    erreurs, vus = [], set()
    for ou, element in _elements(profil):
        ident = element.get("id")
        if not ident:
            erreurs.append(f"{ou} : un élément n'a pas d'id ({element})")
            continue
        if ident in vus:
            erreurs.append(f"{ou} : l'id « {ident} » est utilisé deux fois")
        vus.add(ident)
        if ou.endswith(".faits"):
            if not element.get("texte", "").strip():
                erreurs.append(f"{ident} : fait sans texte")
            if element.get("source") not in SOURCES:
                erreurs.append(f"{ident} : source « {element.get('source')} » inconnue ({', '.join(sorted(SOURCES))})")
    for rubrique in RUBRIQUES_A_PREUVES:
        for element in profil.get(rubrique, []):
            nom = element.get("nom") or element.get("titre") or "?"
            if not element.get("preuves"):
                erreurs.append(f"{rubrique} « {nom} » : aucune preuve")
            for preuve in element.get("preuves", []):
                if preuve not in vus:
                    erreurs.append(f"{rubrique} « {nom} » : la preuve « {preuve} » n'existe pas")
    return erreurs


def identifiants(profil: dict) -> set[str]:
    """Tous les identifiants citables comme preuve : formations, expériences, projets et faits."""
    return {element["id"] for _, element in _elements(profil)}


def faits(profil: dict) -> dict[str, str]:
    """id du fait → son texte, pour toutes les expériences et tous les projets."""
    return {
        fait["id"]: fait["texte"]
        for rubrique in RUBRIQUES_A_FAITS
        for element in profil.get(rubrique, [])
        for fait in element.get("faits", [])
    }


def questions(profil: dict) -> list[tuple[str, str]]:
    """Les points à confirmer, sous la forme (sujet, question), dans l'ordre du fichier."""
    trouvees = []
    for rubrique, contenu in profil.items():
        elements = contenu if isinstance(contenu, list) else [contenu]
        for element in elements:
            if not isinstance(element, dict):
                continue
            sujet = rubrique
            if isinstance(contenu, list):   # une rubrique simple (identite, recherche) porte son propre nom
                sujet = element.get("nom") or element.get("poste") or element.get("titre") or element.get("langue") or rubrique
            trouvees += [(sujet, question) for question in element.get("a_confirmer", [])]
    return trouvees


def main() -> None:
    try:
        profil = charger()
    except (OSError, ProfilInvalide) as e:
        raise SystemExit(f"❌ {e}")
    ouvertes = questions(profil)
    print(f"✅ Profil valide : {len(faits(profil))} faits, {len(profil.get('competences', []))} compétences, "
          f"{len(ouvertes)} questions ouvertes.")
    for sujet, question in ouvertes:
        print(f"  • [{sujet}] {question}")


if __name__ == "__main__":
    main()

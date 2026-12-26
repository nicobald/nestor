"""Prépare la copie publique du projet : seuls les fichiers de la liste blanche sortent.

    uv run python publier.py DOSSIER        copie dans DOSSIER (un clone du dépôt public), puis contrôle

Trois garde-fous :
- publication.txt est une liste blanche : un fichier qui n'y est pas inscrit n'est jamais copié, même suivi par git ;
- publication_prive.toml (jamais publié, ignoré par git) donne des remplacements à faire dans la copie
  (noms d'utilisateur de la machine) et des mots qui ne doivent pas sortir ;
- après la copie, chaque fichier est relu : si un mot du profil (nom, mail, téléphone, adresse, employeurs) ou
  un mot interdit s'y trouve, la commande échoue et dit où. Rien n'est poussé par cette commande.

Le commit et le push restent faits à la main, dans DOSSIER.
"""

import re
import subprocess
import sys
import tomllib
from fnmatch import fnmatch
from pathlib import Path

PROJET = Path(__file__).resolve().parent
LISTE = PROJET / "publication.txt"
PRIVE = PROJET / "publication_prive.toml"
PROFIL = PROJET / "profil_maitre.toml"
MARQUEUR_MIN = 4                    # en dessous, un mot du profil est trop banal pour servir de marqueur
IDENTITE_SURVEILLEE = ("nom", "email", "telephone", "adresse", "linkedin")


def motifs(fichier: Path) -> list[str]:
    lignes = (ligne.strip() for ligne in fichier.read_text(encoding="utf-8").splitlines())
    return [ligne for ligne in lignes if ligne and not ligne.startswith("#")]


def choisis(suivis: list[str], motifs_: list[str]) -> list[str]:
    """Les fichiers suivis qui sont inscrits sur la liste blanche."""
    return [f for f in suivis if any(fnmatch(f, motif) for motif in motifs_)]


def marqueurs(profil: dict, prive: dict) -> list[str]:
    """Les mots qui ne doivent pas sortir : identité et employeurs du profil, plus la liste privée."""
    identite = profil.get("identite", {})
    mots = [str(identite.get(cle, "")) for cle in IDENTITE_SURVEILLEE]
    mots += [str(identite.get("telephone", "")).replace(" ", "")]
    mots += [e.get("employeur", "") for e in profil.get("experiences", [])]
    mots += prive.get("marqueurs", [])
    return sorted({mot.strip() for mot in mots if len(mot.strip()) >= MARQUEUR_MIN})


def _texte(fichier: Path) -> str | None:
    try:
        return fichier.read_bytes().decode("utf-8")     # octets : les fins de ligne restent telles quelles
    except UnicodeDecodeError:          # police, image : ni remplacement ni relecture
        return None


def fuites(dossier: Path, fichiers: list[str], marqueurs_: list[str]) -> list[tuple[str, str]]:
    """(fichier, mot) pour chaque mot interdit trouvé, en mot entier, sans tenir compte de la casse."""
    trouvees = []
    for nom in fichiers:
        texte = _texte(dossier / nom)
        for mot in marqueurs_ if texte else []:
            if re.search(rf"(?<!\w){re.escape(mot)}(?!\w)", texte, re.I):
                trouvees.append((nom, mot))
    return trouvees


def publier(projet: Path, cible: Path, suivis: list[str], anciens: list[str], motifs_: list[str],
            remplacements: dict[str, str], marqueurs_: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Copie les fichiers choisis dans `cible`, retire ceux qui n'y ont plus leur place, puis relit la copie.
    Rend (fichiers copiés, fuites trouvées)."""
    copies = choisis(suivis, motifs_)
    for nom in copies:
        (cible / nom).parent.mkdir(parents=True, exist_ok=True)
        texte = _texte(projet / nom)
        if texte is None:
            (cible / nom).write_bytes((projet / nom).read_bytes())
            continue
        for avant, apres in remplacements.items():
            texte = texte.replace(avant, apres)
        (cible / nom).write_bytes(texte.encode("utf-8"))
    for nom in set(anciens) - set(copies):
        (cible / nom).unlink(missing_ok=True)
    return copies, fuites(cible, copies, marqueurs_)


def _git(dossier: Path) -> list[str]:
    sortie = subprocess.run(["git", "-C", str(dossier), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
    return [nom for nom in sortie.split("\0") if nom]


def main(args: list[str]) -> None:
    if len(args) != 1 or not (Path(args[0]) / ".git").exists():
        sys.exit(__doc__)
    cible = Path(args[0]).resolve()
    if cible == PROJET:
        sys.exit("❌ La copie publique ne peut pas être le projet lui-même.")
    if not PRIVE.exists() or not PROFIL.exists():
        sys.exit(f"❌ Il faut {PRIVE.name} et {PROFIL.name} pour contrôler la copie : rien n'a été copié.")
    prive = tomllib.loads(PRIVE.read_text(encoding="utf-8"))
    profil = tomllib.loads(PROFIL.read_text(encoding="utf-8"))
    suivis = _git(PROJET)
    copies, trouvees = publier(PROJET, cible, suivis, _git(cible), motifs(LISTE),
                               prive.get("remplacements", {}), marqueurs(profil, prive))
    restes = sorted(set(suivis) - set(copies))
    print(f"{len(copies)} fichiers copiés dans {cible}. {len(restes)} fichiers suivis restent privés :")
    print("   " + ", ".join(restes))
    if trouvees:
        for nom, mot in trouvees:
            print(f"❌ {nom} contient « {mot} »")
        sys.exit("❌ Copie à ne pas pousser : corrige ces fichiers (ou ajoute un remplacement), puis relance.")
    print("✅ Aucun mot personnel dans la copie. Reste à faire dans le dossier : tests, commit, push.")


if __name__ == "__main__":
    main(sys.argv[1:])

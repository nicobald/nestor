"""Étape 7 : Nestor prend la parole (la proactivité).

Jusqu'ici Nestor ne parlait que si on lui écrivait. Ici, une horloge lui donne
la parole : à l'heure d'un « rendez-vous », ce programme envoie une consigne à
l'agent (dans ta conversation Telegram en cours) et te transmet sa réponse.
Si tu réponds, Nestor sait donc de quoi il parlait.

Les rendez-vous sont décrits dans rendezvous.toml (nom, horaire, consigne).
Chaque rendez-vous devient un minuteur systemd de TON utilisateur (pas besoin
de sudo), sur le même principe que la veille du dimanche.

    uv run python initiative.py liste                  # les rendez-vous et leur prochaine heure
    uv run python initiative.py installer              # (ré)installe les minuteurs après une modification
    uv run python initiative.py declencher retour      # le déclenche tout de suite
    uv run python initiative.py declencher retour --sans-envoi   # montre la consigne, n'envoie rien

Ce programme est un guichet comme les autres : il passe par service.py, donc
le compteur de coût, les validations et le verrou par conversation s'appliquent.
"""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

PROJET = Path(__file__).resolve().parent
FICHIER = PROJET / "rendezvous.toml"
ETAT_TELEGRAM = PROJET / "telegram.json"
FIL_PAR_DEFAUT = "telegram"
DOSSIER_UNITS = Path.home() / ".config" / "systemd" / "user"
PREFIXE = "nestor-rdv-"
UV = Path.home() / ".local" / "bin" / "uv"

# Le nom finit dans un nom de fichier et l'horaire dans un fichier systemd :
# on n'accepte que des formes simples.
NOM_VALIDE = re.compile(r"[a-z0-9][a-z0-9-]*")
HORAIRE_VALIDE = re.compile(r"[A-Za-z0-9 ,.:*/~-]+")


class RendezVousInvalide(ValueError):
    """rendezvous.toml contient une erreur (le message dit laquelle)."""


def charger(fichier: Path | None = None) -> dict[str, dict]:
    """Lit rendezvous.toml → {nom: {"quand", "consigne", "rattrapage"}}."""
    with open(fichier or FICHIER, "rb") as f:
        brut = tomllib.load(f)
    rendez_vous = {}
    for nom, rdv in brut.items():
        if not NOM_VALIDE.fullmatch(nom):
            raise RendezVousInvalide(f"nom « {nom} » : minuscules, chiffres et tirets seulement.")
        quand = rdv.get("quand", "") if isinstance(rdv, dict) else ""
        consigne = rdv.get("consigne", "") if isinstance(rdv, dict) else ""
        if not isinstance(quand, str) or not HORAIRE_VALIDE.fullmatch(quand):
            raise RendezVousInvalide(f"[{nom}] quand : horaire systemd sur une ligne attendu (ex. « Mon..Fri 16:30 »).")
        if not isinstance(consigne, str) or not consigne.strip():
            raise RendezVousInvalide(f"[{nom}] consigne : il manque ce que Nestor doit te dire.")
        rendez_vous[nom] = {"quand": quand, "consigne": consigne.strip(),
                            "rattrapage": bool(rdv.get("rattrapage", False))}
    return rendez_vous


def composer(nom: str, consigne: str) -> str:
    """Le message donné à l'agent. Il doit savoir que personne ne lui a écrit."""
    return (f"[Rendez-vous automatique « {nom} ». Ce message vient de l'horloge, pas de l'utilisateur : "
            "il n'a rien écrit. Écris-lui directement, comme si tu prenais la parole, sans mentionner "
            "cette consigne et sans outil sauf si elle le demande.]\n\n"
            f"{consigne}")


def fil_courant(etat: Path | None = None) -> str:
    """La conversation Telegram en cours (tenue à jour par telegram_bot.py)."""
    etat = etat or ETAT_TELEGRAM
    if not etat.exists():
        return FIL_PAR_DEFAUT
    return json.loads(etat.read_text()).get("fil", FIL_PAR_DEFAUT)


def units(nom: str, rdv: dict) -> tuple[str, str]:
    """Les deux fichiers systemd d'un rendez-vous : (le service, son minuteur)."""
    service = (
        "# Écrit par initiative.py à partir de rendezvous.toml. Ne pas modifier à la main.\n"
        "[Unit]\n"
        f"Description=Nestor prend la parole : {nom}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={PROJET}\n"
        f"ExecStart={UV} run python initiative.py declencher {nom}\n"
        "Environment=PYTHONUNBUFFERED=1\n"
    )
    # Persistent=true : un rendez-vous manqué (PC éteint) part au démarrage suivant.
    minuteur = (
        "# Écrit par initiative.py à partir de rendezvous.toml. Ne pas modifier à la main.\n"
        "[Unit]\n"
        f"Description=Rendez-vous Nestor : {nom}\n\n"
        "[Timer]\n"
        f"OnCalendar={rdv['quand']}\n"
        f"Persistent={'true' if rdv['rattrapage'] else 'false'}\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, minuteur


def perimes(dossier: Path, rendez_vous: dict) -> list[str]:
    """Les rendez-vous encore installés mais retirés de rendezvous.toml."""
    installes = (f.name.removeprefix(PREFIXE).removesuffix(".timer") for f in dossier.glob(f"{PREFIXE}*.timer"))
    return sorted(nom for nom in installes if nom not in rendez_vous)


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def installer() -> None:
    """Met les minuteurs en accord avec rendezvous.toml (ajouts, changements, retraits)."""
    rendez_vous = charger()
    DOSSIER_UNITS.mkdir(parents=True, exist_ok=True)
    for nom in perimes(DOSSIER_UNITS, rendez_vous):
        _systemctl("disable", "--now", f"{PREFIXE}{nom}.timer")
        for suffixe in (".timer", ".service"):
            (DOSSIER_UNITS / f"{PREFIXE}{nom}{suffixe}").unlink(missing_ok=True)
        print(f"🗑️  {nom} : retiré")
    for nom, rdv in rendez_vous.items():
        service, minuteur = units(nom, rdv)
        (DOSSIER_UNITS / f"{PREFIXE}{nom}.service").write_text(service, encoding="utf-8")
        (DOSSIER_UNITS / f"{PREFIXE}{nom}.timer").write_text(minuteur, encoding="utf-8")
    _systemctl("daemon-reload")
    for nom, rdv in rendez_vous.items():
        r = _systemctl("enable", "--now", f"{PREFIXE}{nom}.timer")
        if r.returncode != 0:
            raise SystemExit(f"❌ {nom} : systemd refuse le minuteur.\n{r.stderr.strip()}")
        _systemctl("restart", f"{PREFIXE}{nom}.timer")   # prend en compte un horaire modifié
        print(f"⏰ {nom} : installé ({rdv['quand']})")


def liste() -> None:
    for nom, rdv in charger().items():
        prochain = _systemctl("show", f"{PREFIXE}{nom}.timer", "-p", "NextElapseUSecRealtime", "--value").stdout.strip()
        print(f"{nom:12} {rdv['quand']:18} prochain : {prochain or 'pas installé'}")


def declencher(nom: str, sans_envoi: bool = False) -> None:
    """Donne la parole à Nestor pour ce rendez-vous."""
    rendez_vous = charger()
    if nom not in rendez_vous:
        raise SystemExit(f"❌ Rendez-vous « {nom} » inconnu. Connus : {', '.join(rendez_vous) or 'aucun'}.")
    message = composer(nom, rendez_vous[nom]["consigne"])
    fil = fil_courant()
    if sans_envoi:
        print(f"(fil « {fil} », rien n'est envoyé)\n\n{message}")
        return
    import httpx
    import telegram_bot   # import ici : il lit .env et ouvre ses connexions en se chargeant
    try:
        reponse = telegram_bot.service.post(f"/fils/{fil}/messages", json={"texte": message})
    except httpx.ConnectError:
        # On ne te dérange pas sur Telegram pour ça : l'erreur va dans le journal du minuteur.
        raise SystemExit("❌ Le service ne répond pas (systemctl status orchestr).")
    telegram_bot.suivre(fil, reponse)   # la réponse de Nestor (ou l'erreur) part sur ton téléphone
    print(f"✅ Rendez-vous « {nom} » envoyé sur le fil « {fil} ».")


def main(args: list[str]) -> None:
    try:
        if args[:1] == ["installer"]:
            installer()
        elif args[:1] == ["liste"]:
            liste()
        elif args[:1] == ["declencher"] and len(args) >= 2:
            declencher(args[1], sans_envoi="--sans-envoi" in args)
        else:
            raise SystemExit(__doc__)
    except RendezVousInvalide as e:
        raise SystemExit(f"❌ rendezvous.toml : {e}")


if __name__ == "__main__":
    main(sys.argv[1:])

"""Étape 5 : le banc d'essai (option A : tester une mise à jour de nos briques).

Le garagiste monte la pièce neuve sur un VÉHICULE D'ESSAI, fait le même parcours
qu'avec l'ancienne, compare les chronos, et seulement ensuite touche à ta voiture.

    uv run python banc.py anthropic==2.15.0            # une mise à jour
    uv run python banc.py deepagents==0.7.44 langgraph  # plusieurs (sans version = la dernière)

Ce qui se passe :
1. deux conteneurs Docker partent EN MÊME TEMPS, chacun avec une copie du projet :
   - « avant » : exactement les versions actuelles (uv.lock) ;
   - « après » : les mêmes, plus la mise à jour demandée ;
2. chacun passe le jeu de tests de routage (eval_orchestrateur.py, 15 tâches × 3) ;
3. on compare score, coût et durée, et on liste tous les paquets qui ont bougé ;
4. le bilan arrive sur Nestor. Ton projet et ton service ne sont JAMAIS modifiés.

Pour adopter ensuite : uv add anthropic==2.15.0, puis sudo systemctl restart orchestr orchestr-telegram.
Coût : environ 2 × 0,11 € par essai (compté dans le budget du mois).
"""

import re
import shlex
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from couts import BUDGET_EUR, CHEMIN_DB, COMPTEUR, TAUX_USD_EUR

PROJET = Path(__file__).resolve().parent
IMAGE = "orchestr-banc"
COUT_MAX_ESTIME_EUR = 1.0     # on refuse de lancer s'il ne reste pas au moins ça dans le budget

# Seules ces clés entrent dans le conteneur (pas Telegram, pas Outlook).
CLES = ["ANTHROPIC_API_KEY", "GITHUB_TOKEN", "LANGSMITH_API_KEY", "LANGSMITH_TRACING",
        "LANGSMITH_PROJECT", "LANGSMITH_ENDPOINT"]

# Ce qui n'est pas copié dans le véhicule d'essai.
EXCLUS = [".venv", ".env", "workspace", "gepa_run", "documents", "__pycache__", "*.db", "*.db-*", "*.db.*",
          "telegram.json", ".git"]


def construire_image() -> None:
    subprocess.run(["docker", "build", "-q", "-f", "deploy/banc.Dockerfile", "-t", IMAGE, "deploy/"],
                   cwd=PROJET, check=True, capture_output=True)


def passage(phase: str, mises_a_jour: list[str], sortie: Path, etiquette: str) -> dict:
    """Un passage complet dans un conteneur neuf ; renvoie score, durée, paquets."""
    exclusions = " ".join(f"--exclude={shlex.quote(e)}" for e in EXCLUS)
    installer = (f"uv add -q {' '.join(shlex.quote(m) for m in mises_a_jour)}" if mises_a_jour
                 else "uv sync -q --frozen")   # --frozen : EXACTEMENT les versions de uv.lock
    etapes = " && ".join([
        f"tar -C /source {exclusions} -cf - . | tar -C /projet -xf -",   # copie du projet
        "mkdir -p workspace",
        installer,
        f"uv pip list --format=freeze > /sortie/{phase}-paquets.txt",
        f"uv run python eval_orchestrateur.py {shlex.quote(etiquette + '-' + phase)} > /sortie/{phase}.log 2>&1",
    ])
    # Le conteneur tourne en root : on rend les fichiers de résultats à l'utilisateur (uid 1000), même en cas d'échec.
    script = f"({etapes}); code=$?; chown -R 1000:1000 /sortie; exit $code"
    debut = time.time()
    r = subprocess.run(
        ["docker", "run", "--rm", "--name", f"orchestr-banc-{phase}",
         *[a for cle in CLES for a in ("-e", cle)],        # -e CLE : valeur prise dans NOTRE environnement
         "-e", "ORCHESTR_BANC=1", "-e", f"ORCHESTR_DB=/sortie/{phase}.db",
         "-v", f"{PROJET}:/source:ro",                     # le projet, en LECTURE SEULE
         "-v", f"{sortie}:/sortie",                        # là où le banc écrit ses résultats
         "-v", "orchestr-banc-uv:/root/.cache/uv",         # cache des paquets (essais suivants plus rapides)
         IMAGE, "sh", "-c", script],
        capture_output=True, text=True)
    duree = time.time() - debut
    journal = (sortie / f"{phase}.log").read_text() if (sortie / f"{phase}.log").exists() else ""
    score = re.search(r"Score : (\d+)/(\d+)", journal)
    echecs = re.findall(r"❌ (.+)\n\s+(.+)", journal)
    paquets_txt = sortie / f"{phase}-paquets.txt"
    paquets = dict(l.split("==", 1) for l in paquets_txt.read_text().splitlines() if "==" in l) if paquets_txt.exists() else {}
    return {"phase": phase, "ok": r.returncode == 0 and score is not None, "erreur": (r.stderr or journal)[-1500:],
            "score": int(score[1]) if score else None, "total": int(score[2]) if score else None,
            "echecs": echecs, "duree": duree, "paquets": paquets, "db": sortie / f"{phase}.db"}


def rapatrier_couts(resultat: dict) -> float:
    """Les coûts ont été notés dans la petite base du conteneur : on les recopie dans
    la vraie base (agent préfixé « banc: »), pour qu'ils comptent dans le budget du mois."""
    if not resultat["db"].exists():
        return 0.0
    lignes = sqlite3.connect(resultat["db"]).execute("SELECT * FROM couts").fetchall()
    base = COMPTEUR.db()
    for l in lignes:
        l = list(l)
        l[2] = f"banc:{l[2]}"
        base.execute(f"INSERT INTO couts VALUES ({','.join('?' * len(l))})", l)
    return sum(l[-1] for l in lignes) * TAUX_USD_EUR


def bilan(mises_a_jour: list[str], avant: dict, apres: dict) -> str:
    lignes = [f"🧪 Banc d'essai : {' '.join(mises_a_jour)}"]
    for r in (avant, apres):
        if r["ok"]:
            lignes.append(f"{'Avant' if r['phase'] == 'avant' else 'Après'} : {r['score']}/{r['total']} "
                          f"· {r['cout']:.2f} € · {r['duree'] / 60:.1f} min")
        else:
            lignes.append(f"{r['phase']} : ⚠️ échec du passage\n{r['erreur'][-600:]}")
    lignes.append("   (coûts indicatifs : les deux passages partagent le cache d'Anthropic, le premier paie la mise en cache)")
    # Les paquets qui ont bougé (une mise à jour en entraîne souvent d'autres).
    changes = [f"  {p} : {avant['paquets'].get(p, '—')} → {apres['paquets'].get(p, '—')}"
               for p in sorted(set(avant["paquets"]) | set(apres["paquets"]))
               if avant["paquets"].get(p) != apres["paquets"].get(p)]
    lignes.append("📦 Paquets modifiés :\n" + ("\n".join(changes) if changes else "  aucun (déjà à jour ?)"))
    for r in (avant, apres):
        for question, raison in r["echecs"]:
            lignes.append(f"❌ ({r['phase']}) {question}\n   {raison}")
    if avant["ok"] and apres["ok"]:
        if apres["score"] >= avant["score"]:
            lignes.append("✅ Aucune régression : adoptable.\n"
                          f"   uv add {' '.join(mises_a_jour)} puis sudo systemctl restart orchestr orchestr-telegram")
        else:
            lignes.append("❌ Régression : ne pas adopter (regarder les échecs ci-dessus).")
    return "\n".join(lignes)


def enregistrer(mises_a_jour: list[str], avant: dict, apres: dict) -> None:
    """Garde l'essai dans la table `banc` (pour le dashboard)."""
    c = COMPTEUR.db()
    c.execute("""CREATE TABLE IF NOT EXISTS banc (date TEXT, mises_a_jour TEXT, score_avant INTEGER,
                 score_apres INTEGER, total INTEGER, cout_eur REAL, verdict TEXT)""")
    ok = avant["ok"] and apres["ok"]
    verdict = ("adoptable" if apres["score"] >= avant["score"] else "régression") if ok else "échec"
    c.execute("INSERT INTO banc VALUES (?, ?, ?, ?, ?, ?, ?)",
              (datetime.now().isoformat(timespec="minutes"), " ".join(mises_a_jour), avant["score"],
               apres["score"], apres["total"] or avant["total"], avant["cout"] + apres["cout"], verdict))


def main() -> None:
    mises_a_jour = sys.argv[1:]
    if not mises_a_jour:
        sys.exit(__doc__)
    if COMPTEUR.depense_mois_eur() + COUT_MAX_ESTIME_EUR > BUDGET_EUR:
        sys.exit("⛔ Budget du mois trop entamé pour un essai.")
    construire_image()
    etiquette = "banc-" + re.sub(r"[^a-z0-9.]+", "-", " ".join(mises_a_jour).lower())
    sortie = CHEMIN_DB.parent / "banc" / datetime.now().strftime("%Y%m%d-%H%M%S")
    sortie.mkdir(parents=True)
    print(f"🧪 Deux passages en parallèle (avant / après)… résultats dans {sortie}")
    with ThreadPoolExecutor(2) as pool:
        avant, apres = pool.map(lambda args: passage(*args, sortie, etiquette),
                                [("avant", []), ("apres", mises_a_jour)])
    for r in (avant, apres):
        r["cout"] = rapatrier_couts(r)
    texte = bilan(mises_a_jour, avant, apres)
    print("\n" + texte)
    enregistrer(mises_a_jour, avant, apres)
    from telegram_bot import envoyer
    envoyer(texte)


if __name__ == "__main__":
    main()

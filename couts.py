"""Étape 0 : le compteur de coût et le plafond mensuel.

Chaque modèle Claude du projet est créé par `modele()`, qui lui attache le
COMPTEUR. Le compteur est un « callback » LangChain : du code appelé
automatiquement autour de CHAQUE appel du modèle.
- avant l'appel (on_chat_model_start) : si le budget du mois est atteint, on
  lève BudgetDepasse → l'appel n'a pas lieu, donc rien n'est facturé ;
- après l'appel (on_llm_end) : on lit les tokens consommés, on calcule le
  prix, on l'enregistre dans la table `couts` de la base (CHEMIN_DB).

C'est une ESTIMATION à partir des prix publics : la facture qui fait foi reste
celle de la console Anthropic.

Usage :
    uv run python couts.py       # bilan du mois
"""

import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from dotenv import load_dotenv

load_dotenv()  # la clé API est dans .env ; couts.py doit marcher même importé seul

# La base du projet (conversations, mémoire, coûts…). Elle est sur le disque
# LINUX et pas dans le dossier du projet (disque Windows, /mnt/c) : à travers
# la passerelle /mnt/c, SQLite ne voit pas les autres programmes qui ont la
# base ouverte, et le premier qui la ferme supprime le journal (-wal) encore
# utilisé par le service → écritures perdues. Sur le disque Linux, les verrous
# marchent : plusieurs programmes peuvent l'ouvrir en même temps.
CHEMIN_DB = Path(os.environ.get("ORCHESTR_DB", Path.home() / ".local/share/orchestr/agent.db"))
CHEMIN_DB.parent.mkdir(parents=True, exist_ok=True)

DUREE_TACHE = 1800.0    # secondes : une tâche plafonnée oubliée se ferme seule
BUDGET_EUR = 100.0      # plafond mensuel (crédits API du forfait Max)
SEUIL_ALERTE = 0.8      # alerte à 80 %
TAUX_USD_EUR = 0.87     # Anthropic facture en dollars : taux approximatif, à ajuster

# Prix publics en dollars par MILLION de tokens (source : docs Anthropic, nov. 2026).
# entrée, sortie, lecture du cache, écriture cache 5 min, écriture cache 1 h
PRIX_USD = {
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50, 4.00),
    # Haiku 5.5 : 0,10 / 0,50 jusqu'à 100 000 tokens de prompt ; le cache suit
    # la règle générale (lecture 0,1×, écriture 1,25× ou 2×).
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125, 0.20),
}
PRIX_HAIKU_LONG = (0.50, 2.50, 0.05, 0.625, 1.00)  # prompt > 100 000 tokens
PRIX_RECHERCHE_WEB_USD = 10.00 / 1000             # 10 $ les 1 000 recherches


class BudgetDepasse(RuntimeError):
    pass


def prix_appel(modele: str, usage: dict, recherches: int) -> float:
    """Prix en dollars d'un appel, à partir de usage_metadata de LangChain."""
    details = usage.get("input_token_details") or {}
    lu = details.get("cache_read") or 0
    ecrit_5m = details.get("ephemeral_5m_input_tokens") or 0
    ecrit_1h = details.get("ephemeral_1h_input_tokens") or 0
    if not (ecrit_5m or ecrit_1h):            # pas de détail par durée : 5 min par défaut
        ecrit_5m = details.get("cache_creation") or 0
    # LangChain ADDITIONNE déjà le cache dans input_tokens : on le retire.
    normal = usage.get("input_tokens", 0) - lu - ecrit_5m - ecrit_1h
    prix = PRIX_USD.get(modele)
    if prix is None:
        return 0.0                            # modèle inconnu (ou local) : compté gratuit
    if modele == "claude-haiku-5-5" and usage.get("input_tokens", 0) > 100_000:
        prix = PRIX_HAIKU_LONG
    entree, sortie, p_lu, p_5m, p_1h = prix
    tokens = (normal * entree + usage.get("output_tokens", 0) * sortie
              + lu * p_lu + ecrit_5m * p_5m + ecrit_1h * p_1h)
    return tokens / 1_000_000 + recherches * PRIX_RECHERCHE_WEB_USD


class Compteur(BaseCallbackHandler):
    raise_error = True  # sans ça, LangChain avalerait BudgetDepasse et l'appel aurait lieu

    def __init__(self, chemin_db: Path = CHEMIN_DB):
        self.chemin_db = chemin_db
        self.verrou = threading.Lock()  # les sous-agents peuvent appeler en parallèle
        self.agents: dict[UUID, str] = {}
        self.alertes: list = [print]    # plus tard : Telegram
        self.tache: dict | None = None  # une tâche plafonnée en cours (ex. une mission sur le PC)
        self._db = None

    # --- la base -------------------------------------------------------------
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = sqlite3.connect(self.chemin_db, check_same_thread=False, isolation_level=None)
            self._db.execute("""CREATE TABLE IF NOT EXISTS couts (
                horodatage TEXT, mois TEXT, agent TEXT, modele TEXT,
                entree INTEGER, sortie INTEGER, cache_lu INTEGER, cache_ecrit INTEGER,
                recherches_web INTEGER, cout_usd REAL)""")
        return self._db

    def depense_mois_eur(self, mois: str | None = None) -> float:
        mois = mois or datetime.now().strftime("%Y-%m")
        with self.verrou:
            total = self.db().execute("SELECT COALESCE(SUM(cout_usd), 0) FROM couts WHERE mois = ?", (mois,)).fetchone()[0]
        return total * TAUX_USD_EUR

    # --- le plafond d'une tâche ----------------------------------------------
    def ouvrir_tache(self, nom: str, plafond_eur: float, duree_max: float = DUREE_TACHE) -> None:
        """À partir de maintenant, les appels comptent aussi pour cette tâche ; au-delà du plafond, ils sont bloqués.
        Une seule tâche à la fois ; elle se ferme seule après `duree_max` secondes (une tâche oubliée ne bloque pas tout)."""
        with self.verrou:
            self.tache = {"nom": nom, "plafond": plafond_eur, "depense": 0.0, "fin": time.monotonic() + duree_max}

    def fermer_tache(self) -> float:
        """Ferme la tâche en cours et rend ce qu'elle a coûté en euros (0 s'il n'y en avait pas)."""
        with self.verrou:
            tache, self.tache = self.tache, None
        return tache["depense"] if tache else 0.0

    def compter_tache(self, cout_eur: float) -> None:
        with self.verrou:
            if self.tache:
                self.tache["depense"] += cout_eur

    def refus_tache(self) -> str | None:
        """La raison de bloquer l'appel au nom de la tâche en cours, ou None."""
        with self.verrou:
            tache = self.tache
            if tache and time.monotonic() > tache["fin"]:
                tache = self.tache = None
            if tache and tache["depense"] >= tache["plafond"]:
                return (f"Plafond de la tâche « {tache['nom']} » atteint : {tache['depense']:.2f} € / {tache['plafond']:g} €. "
                        "Appel bloqué : arrête-toi et dis où tu en es.")
        return None

    # --- les deux moments de chaque appel ------------------------------------
    def on_chat_model_start(self, serialized, messages, *, run_id, metadata=None, **kwargs):
        depense = self.depense_mois_eur()
        if depense >= BUDGET_EUR:
            raise BudgetDepasse(f"Budget du mois atteint : {depense:.2f} € / {BUDGET_EUR:g} €. Appel bloqué.")
        refus = self.refus_tache()
        if refus:
            raise BudgetDepasse(refus)
        # Qui appelle ? deepagents met le nom du SOUS-agent dans les métadonnées ;
        # les autres appels portent l'étiquette donnée à modele() ; sinon, c'est
        # l'orchestrateur.
        metadata = metadata or {}
        self.agents[run_id] = metadata.get("lc_agent_name") or metadata.get("etiquette") or "orchestrateur"

    def on_llm_end(self, response, *, run_id, **kwargs):
        agent = self.agents.pop(run_id, "?")
        usage_brut = (response.llm_output or {}).get("usage") or {}
        recherches = (usage_brut.get("server_tool_use") or {}).get("web_search_requests") or 0
        for generations in response.generations:
            for g in generations:
                message = getattr(g, "message", None)
                usage = getattr(message, "usage_metadata", None)
                if not usage:
                    continue
                modele = message.response_metadata.get("model_name", "?")
                cout = prix_appel(modele, usage, recherches)
                details = usage.get("input_token_details") or {}
                avant = self.depense_mois_eur()
                maintenant = datetime.now()
                with self.verrou:
                    self.db().execute(
                        "INSERT INTO couts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (maintenant.isoformat(timespec="seconds"), maintenant.strftime("%Y-%m"), agent, modele,
                         usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                         details.get("cache_read") or 0,
                         (details.get("cache_creation") or 0) + (details.get("ephemeral_5m_input_tokens") or 0)
                         + (details.get("ephemeral_1h_input_tokens") or 0),
                         recherches, cout))
                recherches = 0  # une seule fois par réponse
                self.compter_tache(cout * TAUX_USD_EUR)
                apres = avant + cout * TAUX_USD_EUR
                if avant < SEUIL_ALERTE * BUDGET_EUR <= apres:
                    for alerter in self.alertes:
                        alerter(f"⚠️  Budget : {apres:.2f} € dépensés ce mois sur {BUDGET_EUR:g} € (80 %).")


COMPTEUR = Compteur()


def modele(nom: str, etiquette: str | None = None, **options):
    """Crée un modèle Claude avec le compteur attaché. À utiliser partout.

    `etiquette` : le nom affiché dans le bilan (ex. "playbook").
    """
    if etiquette:
        options["metadata"] = {"etiquette": etiquette}
    return init_chat_model(nom, callbacks=[COMPTEUR], **options)


def bilan(mois: str | None = None) -> str:
    mois = mois or datetime.now().strftime("%Y-%m")
    lignes = COMPTEUR.db().execute(
        """SELECT agent, modele, COUNT(*), SUM(entree), SUM(sortie), SUM(cache_lu), SUM(recherches_web), SUM(cout_usd)
           FROM couts WHERE mois = ? GROUP BY agent, modele ORDER BY SUM(cout_usd) DESC""", (mois,)).fetchall()
    depense = COMPTEUR.depense_mois_eur(mois)
    texte = [f"💶 {mois} : {depense:.2f} € / {BUDGET_EUR:g} € ({100 * depense / BUDGET_EUR:.1f} %)"]
    for agent, mod, n, entree, sortie, lu, web, usd in lignes:
        texte.append(f"   {agent:<22} {mod:<18} {n:>4} appels  {entree:>9} entrée ({lu} en cache)  "
                     f"{sortie:>7} sortie  {web} rech.  {usd * TAUX_USD_EUR:.3f} €")
    return "\n".join(texte)


if __name__ == "__main__":
    print(bilan())

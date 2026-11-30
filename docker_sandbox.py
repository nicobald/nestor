"""Bac à sable Docker pour l'agent (étape 4).

Tout ce que fait l'agent (lire, écrire, lancer des commandes) se passe DANS un
conteneur Docker. Seul le dossier ./workspace est partagé avec ta machine,
monté dans le conteneur sous /workspace.

deepagents fournit la classe BaseSandbox : elle sait déjà faire ls, read_file,
grep... à condition qu'on lui dise comment
  - exécuter une commande        -> execute()
  - envoyer un fichier dedans    -> upload_files()
  - récupérer un fichier         -> download_files()
"""

import os
import shlex
import subprocess
from pathlib import Path

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox


class DockerSandbox(BaseSandbox):
    def __init__(self, workspace: Path, image: str = "python:3.12-slim",
                 nom: str = "orchestr-sandbox"):
        self.nom = nom
        # Le conteneur tourne-t-il déjà (programme relancé) ?
        deja = subprocess.run(
            ["docker", "ps", "-q", "--filter", f"name=^{nom}$"],
            capture_output=True, text=True,
        ).stdout.strip()
        if not deja:
            subprocess.run([
                "docker", "run", "-d", "--rm", "--name", nom,
                "-v", f"{workspace.resolve()}:/workspace",  # le SEUL dossier partagé
                "-w", "/workspace",                          # dossier de départ
                "--user", f"{os.getuid()}:{os.getgid()}",    # pas root ; fichiers à ton nom
                "-e", "HOME=/tmp",                           # pip --user a besoin d'un HOME inscriptible
                "--memory", "1g", "--cpus", "1",             # limites de ressources
                image, "sleep", "infinity",                  # reste allumé et attend
            ], check=True, capture_output=True)

    @property
    def id(self) -> str:
        return self.nom

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            r = subprocess.run(
                ["docker", "exec", self.nom, "sh", "-c", command],
                capture_output=True, text=True, timeout=timeout or 120,
            )
        except subprocess.TimeoutExpired:
            return ExecuteResponse(output="Erreur : commande trop longue (timeout).", exit_code=124)
        return ExecuteResponse(output=r.stdout + r.stderr, exit_code=r.returncode)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        reponses = []
        for chemin, contenu in files:
            dossier = shlex.quote(os.path.dirname(chemin) or ".")
            r = subprocess.run(
                ["docker", "exec", "-i", self.nom, "sh", "-c",
                 f"mkdir -p {dossier} && cat > {shlex.quote(chemin)}"],
                input=contenu, capture_output=True,
            )
            erreur = r.stderr.decode(errors="replace") if r.returncode else None
            reponses.append(FileUploadResponse(path=chemin, error=erreur))
        return reponses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        reponses = []
        for chemin in paths:
            r = subprocess.run(["docker", "exec", self.nom, "cat", chemin], capture_output=True)
            if r.returncode:
                reponses.append(FileDownloadResponse(path=chemin, error="file_not_found"))
            else:
                reponses.append(FileDownloadResponse(path=chemin, content=r.stdout))
        return reponses


class SandboxDuBanc(DockerSandbox):
    """Variante pour le banc d'essai (banc.py).

    Le banc fait déjà tourner TOUT le projet dans un conteneur Docker isolé. Là-dedans,
    il n'y a pas de commande `docker` (et on ne veut pas lui donner l'accès au Docker de
    la machine : ce serait lui donner les clés du PC). Les commandes s'exécutent donc
    directement dans le conteneur du banc, dans son dossier workspace.
    Les outils proposés à l'agent restent EXACTEMENT les mêmes : les tests restent comparables.
    """

    def __init__(self, workspace: Path):
        self.nom = "banc"
        self.dossier = workspace.resolve()

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        try:
            r = subprocess.run(["sh", "-c", command], cwd=self.dossier,
                               capture_output=True, text=True, timeout=timeout or 120)
        except subprocess.TimeoutExpired:
            return ExecuteResponse(output="Erreur : commande trop longue (timeout).", exit_code=124)
        return ExecuteResponse(output=r.stdout + r.stderr, exit_code=r.returncode)

    def _chemin(self, chemin: str) -> Path:
        # /workspace/x (vu par l'agent) → <dossier du banc>/x
        return self.dossier / os.path.relpath(chemin, "/workspace") if chemin.startswith("/workspace") \
            else self.dossier / chemin.lstrip("/")

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        reponses = []
        for chemin, contenu in files:
            cible = self._chemin(chemin)
            cible.parent.mkdir(parents=True, exist_ok=True)
            cible.write_bytes(contenu)
            reponses.append(FileUploadResponse(path=chemin, error=None))
        return reponses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return [FileDownloadResponse(path=p, content=self._chemin(p).read_bytes()) if self._chemin(p).is_file()
                else FileDownloadResponse(path=p, error="file_not_found") for p in paths]

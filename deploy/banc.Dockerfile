# Image du banc d'essai (banc.py) : Python 3.12 + uv. Le projet n'est PAS copié
# dans l'image : banc.py le monte en lecture seule et en fait une copie à chaque essai.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /projet

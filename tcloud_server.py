"""Processo da API do TCloud: gunicorn tcloud_server:app, atrás do Caddy."""
import os
import sys

from tcloud.api import create_app

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _segredo() -> str:
    """O mesmo segredo JWT do Mupa Brain, para as imagens aceitarem os tokens daqui. Aqui ele
    nunca é criado: um segredo próprio daria links de foto que o Mupa Brain recusa."""
    valor = os.getenv("JWT_SECRET_KEY", "").strip()
    if valor and valor != "your-jwt-secret-key":
        return valor
    caminho = os.path.join(BASE_DIR, "instance", "jwt_secret.key")
    try:
        with open(caminho, encoding="utf-8") as arquivo:
            salvo = arquivo.read().strip()
    except OSError:
        salvo = ""
    if len(salvo) >= 32:
        return salvo
    sys.exit(f"TCloud: defina JWT_SECRET_KEY ou inicie o Mupa Brain antes, para ele criar {caminho}.")


app = create_app(os.path.join(BASE_DIR, "instance", "tcloud"), BASE_DIR, _segredo(),
                 os.getenv("TCLOUD_IMAGENS_BASE", "").rstrip("/"))

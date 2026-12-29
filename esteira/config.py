"""Configuração lida do ambiente e do `.env` da raiz do projeto."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

MODELO = os.environ.get("GEMINI_MODELO") or "gemini-3.5-flash-lite"
MODELO_RESERVA = os.environ.get("GEMINI_MODELO_RESERVA") or "gemini-2.5-flash"

# 127.0.0.1 em vez de localhost: no Windows, localhost tenta IPv6 antes e cada conexão atrasa.
URL_SISTEMAS = os.environ.get("NIMBUS_SISTEMAS_URL") or "http://127.0.0.1:8100"
URL_DIRETORIO = os.environ.get("NIMBUS_DIRETORIO_URL") or "http://127.0.0.1:8765/mcp"

CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
PASTA_VAR = RAIZ / "var"
BANCO_SESSOES = PASTA_VAR / "sessoes.db"
BANCO_ESTEIRA = PASTA_VAR / "esteira.db"

NOME_APP = "esteira"
USUARIO = "rh"
HOST = "127.0.0.1"
PORTA = 8000

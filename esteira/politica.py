"""Garantia 1: a lista de acessos sai de `dados/politica.json`, por código.

Nada aqui recebe texto do modelo: as entradas são o id do time e o id do nível,
já conferidos no diretório.
"""

import json
from typing import Any, TypedDict

from esteira.config import CAMINHO_POLITICA

# Nome do bloco na política -> sistema que o atende.
SISTEMA_POR_BLOCO = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}
SISTEMAS = ("email", "github", "chat", "nuvem")
CONTA = "conta"


class Acesso(TypedDict):
    sistema: str
    recurso: str


def carregar_politica() -> dict[str, Any]:
    return json.loads(CAMINHO_POLITICA.read_text(encoding="utf-8"))


def _acessos_do_bloco(bloco: dict[str, Any]) -> list[Acesso]:
    acessos: list[Acesso] = []
    if bloco.get("email"):
        acessos.append({"sistema": "email", "recurso": CONTA})
    for chave, sistema in SISTEMA_POR_BLOCO.items():
        acessos += [{"sistema": sistema, "recurso": recurso} for recurso in bloco.get(chave, [])]
    return acessos


def _sem_repetir(acessos: list[Acesso]) -> list[Acesso]:
    return list({(a["sistema"], a["recurso"]): a for a in acessos}.values())


def calcular_acessos(politica: dict[str, Any], time: str, nivel: str) -> tuple[list[Acesso], list[Acesso]]:
    """Soma `todos`, o bloco do time e o do nível, e separa (comuns, sensíveis).

    Time ou nível fora da política é erro, e não uma lista menor de acessos.
    """
    blocos = (politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel])
    previstos = _sem_repetir([acesso for bloco in blocos for acesso in _acessos_do_bloco(bloco)])
    sensiveis = _acessos_do_bloco(politica.get("sensiveis", {}))
    return (
        [a for a in previstos if a not in sensiveis],
        [a for a in previstos if a in sensiveis],
    )


def recursos_conhecidos(politica: dict[str, Any], sistema: str) -> list[str]:
    """Todos os recursos de um sistema citados em qualquer ponto da política."""
    blocos = [
        politica["todos"],
        *politica["por_time"].values(),
        *politica["por_nivel"].values(),
        politica.get("sensiveis", {}),
    ]
    acessos = _sem_repetir([acesso for bloco in blocos for acesso in _acessos_do_bloco(bloco)])
    return [a["recurso"] for a in acessos if a["sistema"] == sistema]

"""Consulta ao diretório da empresa, sempre pelo servidor MCP."""

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira.armazem import armazem
from esteira.config import URL_DIRETORIO


class DiretorioIndisponivel(Exception):
    """O servidor MCP não respondeu. Vale tentar de novo."""


async def consultar(pedido_id: str, *consultas: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Chama as ferramentas em ordem, numa sessão MCP só, e registra cada uma na trilha."""
    respostas: list[dict[str, Any]] = []
    try:
        async with streamable_http_client(URL_DIRETORIO) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                for ferramenta, argumentos in consultas:
                    resultado = await sessao.call_tool(ferramenta, argumentos)
                    if resultado.isError:
                        raise RuntimeError(f"a ferramenta {ferramenta} devolveu erro")
                    respostas.append(json.loads(resultado.content[0].text))
    except Exception as erro:
        # O cliente MCP embrulha falhas de conexão em ExceptionGroup.
        raise DiretorioIndisponivel(f"diretório em {URL_DIRETORIO} não respondeu: {erro!r}") from erro
    for (ferramenta, argumentos), resposta in zip(consultas, respostas):
        armazem.anotar(
            pedido_id,
            "consulta_diretorio",
            {"ferramenta": ferramenta, "argumentos": argumentos, "resposta": resposta},
        )
    return respostas

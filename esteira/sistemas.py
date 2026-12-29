"""Garantias 3 e 5: cada acesso é criado ou revogado uma vez só, com o sistema falhando ou não.

A regra é a mesma para os quatro sistemas: perguntar antes de escrever. Cada
tentativa começa por um GET, que não falha nem tem efeito, e só escreve se o
estado ainda não é o desejado. Assim, a chamada que gravou e respondeu erro é
descoberta na tentativa seguinte, em vez de ser repetida.

Aqui não há laço de repetição: a falha temporária vira `SistemaIndisponivel` e
quem repete é o `RetryConfig` do nó, em `esteira/workflow.py`.
"""

import time
from typing import Any
from urllib.parse import quote

import httpx

from esteira.armazem import agora, armazem
from esteira.config import URL_SISTEMAS
from esteira.politica import CONTA, recursos_conhecidos

# O tempo limite é longo de propósito: desistir de uma escrita que ainda está em
# andamento é o que faria a consulta seguinte não enxergá-la.
cliente = httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=httpx.Timeout(300, connect=5))


class SistemaIndisponivel(Exception):
    """Falha temporária: 5xx, 429 ou conexão perdida. Vale tentar de novo."""


class RespostaInesperada(Exception):
    """O sistema recusou a chamada. Repetir não resolve."""


async def _chamar(
    pedido_id: str,
    sistema: str,
    operacao: str,
    recurso: str,
    metodo: str,
    caminho: str,
    aceitos: tuple[int, ...],
    **opcoes: Any,
) -> httpx.Response:
    """Faz uma chamada e deixa o resultado na trilha, qualquer que seja ele."""
    detalhe = {
        "sistema": sistema,
        "operacao": operacao,
        "recurso": recurso,
        "chamada": f"{metodo} {caminho}",
        "inicio": agora(),
    }
    partida = time.perf_counter()
    try:
        resposta = await cliente.request(metodo, caminho, **opcoes)
    except httpx.TransportError as erro:
        armazem.anotar(
            pedido_id, "chamada_sistema", {**detalhe, "status": None, "resultado": f"sem resposta: {erro!r}"}
        )
        raise SistemaIndisponivel(f"{sistema} não respondeu a {metodo} {caminho}") from erro

    if resposta.status_code in aceitos:
        resultado = "ok"
    elif resposta.status_code >= 500 or resposta.status_code == 429:
        resultado = "falha temporária"
    else:
        resultado = "recusada"
    armazem.anotar(
        pedido_id,
        "chamada_sistema",
        {
            **detalhe,
            "status": resposta.status_code,
            "resultado": resultado,
            "duracao_ms": round((time.perf_counter() - partida) * 1000),
            "resposta": resposta.json() if resposta.content and metodo != "GET" else None,
        },
    )
    if resultado == "falha temporária":
        raise SistemaIndisponivel(f"{sistema} respondeu {resposta.status_code} a {metodo} {caminho}")
    if resultado == "recusada":
        raise RespostaInesperada(f"{sistema} respondeu {resposta.status_code} a {metodo} {caminho}")
    return resposta


def _caminho_membro(sistema: str, recurso: str, email: str | None = None) -> str:
    base = "/github/times" if sistema == "github" else "/chat/canais"
    caminho = f"{base}/{quote(recurso)}/membros"
    return f"{caminho}/{quote(email)}" if email else caminho


async def _consultar(pedido_id: str, sistema: str, recurso: str, email: str) -> bool:
    """Diz se a pessoa tem o recurso agora."""

    async def ler(caminho: str, **opcoes: Any) -> dict[str, Any]:
        resposta = await _chamar(pedido_id, sistema, "consultar", recurso, "GET", caminho, (200,), **opcoes)
        return resposta.json()

    match sistema:
        case "email":
            return email in (await ler("/email/contas"))["contas"]
        case "github":
            return email in (await ler(_caminho_membro(sistema, recurso)))["membros"]
        case "chat":
            return any(r["email"] == email for r in (await ler(_caminho_membro(sistema, recurso)))["registros"])
        case "nuvem":
            atribuicoes = (await ler("/nuvem/papeis", params={"email": email}))["atribuicoes"]
            return any(a["papel"] == recurso for a in atribuicoes)
    raise ValueError(f"sistema desconhecido: {sistema}")


async def _criar(pedido_id: str, sistema: str, recurso: str, email: str) -> None:
    match sistema:
        case "email":
            metodo, caminho, aceitos, opcoes = "POST", "/email/contas", (201, 409), {"json": {"email": email}}
        case "github":
            metodo, caminho, aceitos, opcoes = "PUT", _caminho_membro(sistema, recurso, email), (200,), {}
        case "chat":
            # A chave é a mesma em todas as tentativas do pedido para este canal.
            chave = f"{pedido_id}:{recurso}:{email}"
            metodo, caminho, aceitos = "POST", _caminho_membro(sistema, recurso), (200, 201)
            opcoes = {"json": {"email": email}, "headers": {"Idempotency-Key": chave}}
        case "nuvem":
            # Sem chave de idempotência: a proteção é a consulta feita antes desta chamada.
            metodo, caminho, aceitos = "POST", "/nuvem/papeis", (201,)
            opcoes = {"json": {"email": email, "papel": recurso}}
        case _:
            raise ValueError(f"sistema desconhecido: {sistema}")
    await _chamar(pedido_id, sistema, "criar", recurso, metodo, caminho, aceitos, **opcoes)


async def garantir_acessos(pedido_id: str, sistema: str, email: str, recursos: list[str]) -> None:
    """Deixa a pessoa com cada recurso, sem repetir o que já existe."""
    for recurso in recursos:
        if await _consultar(pedido_id, sistema, recurso, email):
            # Já existe. Só é obra deste pedido se uma tentativa anterior gravou e respondeu erro.
            if recurso not in armazem.recursos_tentados(pedido_id, sistema, "criar"):
                continue
        else:
            await _criar(pedido_id, sistema, recurso, email)
        armazem.registrar_acesso(pedido_id, "criados", sistema, recurso)


async def _revogar_nuvem(pedido_id: str, email: str) -> None:
    resposta = await _chamar(
        pedido_id, "nuvem", "consultar", "*", "GET", "/nuvem/papeis", (200,), params={"email": email}
    )
    atribuicoes = resposta.json()["atribuicoes"]
    ainda_existem = {a["papel"] for a in atribuicoes}
    for papel in armazem.recursos_tentados(pedido_id, "nuvem", "revogar") - ainda_existem:
        armazem.registrar_acesso(pedido_id, "revogados", "nuvem", papel)
    for atribuicao in atribuicoes:
        caminho = f"/nuvem/papeis/{quote(atribuicao['id'])}"
        await _chamar(pedido_id, "nuvem", "revogar", atribuicao["papel"], "DELETE", caminho, (204, 404))
        armazem.registrar_acesso(pedido_id, "revogados", "nuvem", atribuicao["papel"])


async def revogar_acessos(pedido_id: str, sistema: str, email: str, politica: dict[str, Any]) -> None:
    """Tira da pessoa tudo o que ela tem no sistema, sensível ou não.

    A nuvem lista por pessoa, então sai tudo o que ela tiver. GitHub e chat só
    listam por time e canal, então são percorridos todos os que a política cita,
    e não só os do time dela.
    """
    if sistema == "nuvem":
        await _revogar_nuvem(pedido_id, email)
        return
    for recurso in [CONTA] if sistema == "email" else recursos_conhecidos(politica, sistema):
        if await _consultar(pedido_id, sistema, recurso, email):
            caminho = (
                f"/email/contas/{quote(email)}" if sistema == "email" else _caminho_membro(sistema, recurso, email)
            )
            await _chamar(pedido_id, sistema, "revogar", recurso, "DELETE", caminho, (204, 404))
        elif recurso not in armazem.recursos_tentados(pedido_id, sistema, "revogar"):
            continue
        armazem.registrar_acesso(pedido_id, "revogados", sistema, recurso)

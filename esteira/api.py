"""API da esteira, no contrato do desafio. Sobe com `uv run esteira`."""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from google.adk.apps import App
from google.adk.runners import Runner
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from esteira.armazem import armazem
from esteira.config import BANCO_SESSOES, HOST, NOME_APP, PORTA, USUARIO
from esteira.sessoes import SessoesEmDisco
from esteira.sistemas import cliente
from esteira.trilha import PEDIDO_DE_RESPOSTA, TrilhaPlugin, ler_pendencia
from esteira.workflow import esteira

registro = logging.getLogger("esteira")

# A sessão do ADK fica em disco: é dela que o workflow se reconstrói depois de um reinício.
runner = Runner(
    app=App(name=NOME_APP, root_agent=esteira, plugins=[TrilhaPlugin()]),
    session_service=SessoesEmDisco(BANCO_SESSOES),
)
# Um pedido por vez.
em_andamento = asyncio.Lock()


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaTexto(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(min_length=1)


class RespostaAprovacao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aprovado: StrictBool


class Resposta(BaseModel):
    pendencia_id: str
    resposta: RespostaTexto | RespostaAprovacao


async def executar(pedido_id: str, parte: types.Part) -> dict[str, Any]:
    """Roda o workflow até ele concluir ou parar numa pendência, e devolve o pedido."""
    pendencia, concluido = None, False
    try:
        async for evento in runner.run_async(
            user_id=USUARIO, session_id=pedido_id, new_message=types.Content(role="user", parts=[parte])
        ):
            pendencia = ler_pendencia(evento) or pendencia
            concluido = concluido or evento.output == "concluido"
    except Exception as erro:
        registro.exception("pedido %s falhou", pedido_id)
        armazem.anotar(pedido_id, "falha", {"erro": f"{type(erro).__name__}: {erro}"})
        armazem.atualizar(pedido_id, "falhou", None)
    else:
        if concluido:
            armazem.atualizar(pedido_id, "concluido", None)
        elif pendencia:
            armazem.atualizar(pedido_id, "aguardando_resposta", pendencia)
        else:
            armazem.anotar(pedido_id, "falha", {"erro": "o workflow terminou sem concluir e sem pendência"})
            armazem.atualizar(pedido_id, "falhou", None)
    return armazem.ver(pedido_id)


def ver_ou_404(pedido_id: str) -> dict[str, Any]:
    pedido = armazem.ver(pedido_id)
    if pedido is None:
        raise HTTPException(404, "pedido não encontrado")
    return pedido


@asynccontextmanager
async def ciclo_de_vida(_: FastAPI) -> AsyncGenerator[None, None]:
    armazem.encerrar_interrompidos()
    yield
    await cliente.aclose()


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    pedido_id = uuid.uuid4().hex
    async with em_andamento:
        armazem.abrir(pedido_id)
        await runner.session_service.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        return await executar(pedido_id, types.Part(text=corpo.texto))


@app.post("/pedidos/{pedido_id}/respostas")
async def responder(pedido_id: str, corpo: Resposta) -> dict[str, Any]:
    async with em_andamento:
        pendencia = ver_ou_404(pedido_id)["pendencia"]
        if pendencia is None or pendencia["id"] != corpo.pendencia_id:
            raise HTTPException(409, "não existe pendência com esse id nesse pedido")
        if (pendencia["tipo"] == "aprovacao") != isinstance(corpo.resposta, RespostaAprovacao):
            esperado = '{"aprovado": true ou false}' if pendencia["tipo"] == "aprovacao" else '{"texto": "..."}'
            raise HTTPException(422, f"esta pendência espera a resposta no formato {esperado}")
        # A pendência sai antes de executar: a mesma resposta não é aceita duas vezes.
        armazem.atualizar(pedido_id, "aguardando_resposta", None)
        resposta = types.FunctionResponse(
            id=corpo.pendencia_id, name=PEDIDO_DE_RESPOSTA, response=corpo.resposta.model_dump()
        )
        return await executar(pedido_id, types.Part(function_response=resposta))


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> dict[str, Any]:
    return ver_ou_404(pedido_id)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    ver_ou_404(pedido_id)
    return armazem.trilha(pedido_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host=HOST, port=PORTA)


if __name__ == "__main__":
    main()

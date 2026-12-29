"""Plugin do ADK que alimenta a trilha de auditoria com o que passa pelo Runner.

O plugin enxerga pedidos, perguntas, respostas, decisões e erros dos nós. O
restante é anotado na origem: o pedido extraído, já validado, no nó `ler_pedido`,
e as chamadas HTTP e MCP em `esteira/sistemas.py` e `esteira/diretorio.py`.
"""

from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins import BasePlugin
from google.genai import types

from esteira.armazem import armazem

PEDIDO_DE_RESPOSTA = "adk_request_input"


def ler_pendencia(evento: Event) -> dict[str, Any] | None:
    """Extrai do evento a pendência aberta por um `RequestInput`, se houver."""
    for chamada in evento.get_function_calls():
        if chamada.name == PEDIDO_DE_RESPOSTA:
            return {"id": chamada.id, "mensagem": chamada.args["message"], **chamada.args["payload"]}
    return None


class TrilhaPlugin(BasePlugin):
    def __init__(self) -> None:
        super().__init__(name="trilha")

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.function_response:
                resposta = parte.function_response.response or {}
                etapa = "decisao_gestor" if "aprovado" in resposta else "resposta_rh"
                armazem.anotar(pedido_id, etapa, {"pendencia_id": parte.function_response.id, **resposta})
            elif parte.text:
                armazem.anotar(pedido_id, "pedido_recebido", {"texto": parte.text})

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> None:
        pedido_id = invocation_context.session.id
        if pendencia := ler_pendencia(event):
            etapa = "aprovacao_solicitada" if pendencia["tipo"] == "aprovacao" else "pergunta_rh"
            armazem.anotar(pedido_id, etapa, pendencia)
        if event.error_code:
            no = event.node_info.path if event.node_info else event.author
            armazem.anotar(
                pedido_id, "erro_no_no", {"no": no, "erro": event.error_code, "mensagem": event.error_message}
            )

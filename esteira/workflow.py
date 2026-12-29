"""O grafo da esteira: ler, conferir, perguntar, aplicar a política e executar."""

from collections.abc import AsyncGenerator
from typing import Any

from google.adk import Context
from google.adk.events import RequestInput
from google.adk.workflow import START, FunctionNode, JoinNode, RetryConfig, Workflow, node

from esteira import texto
from esteira.agente import PedidoExtraido, leitor, leitor_reserva
from esteira.armazem import armazem
from esteira.diretorio import consultar
from esteira.politica import SISTEMAS, calcular_acessos, carregar_politica
from esteira.sistemas import garantir_acessos, revogar_acessos

# Garantia 3: só a falha temporária é repetida, e a repetição consulta antes de escrever.
INSISTIR_NO_SISTEMA = RetryConfig(
    max_attempts=100, initial_delay=0.5, backoff_factor=2, max_delay=5, jitter=0, exceptions=["SistemaIndisponivel"]
)
INSISTIR_NO_DIRETORIO = RetryConfig(
    max_attempts=8, initial_delay=0.5, backoff_factor=2, max_delay=5, jitter=0, exceptions=["DiretorioIndisponivel"]
)
INSISTIR_NO_MODELO = RetryConfig(max_attempts=6, initial_delay=2, backoff_factor=2, max_delay=30, jitter=0)


# Leitura do pedido


def receber_texto(ctx: Context, node_input: str) -> None:
    ctx.state["conversa"] = [{"autor": "Pedido do RH", "texto": node_input}]


@node(rerun_on_resume=True, retry_config=INSISTIR_NO_MODELO, timeout=180)
async def ler_pedido(ctx: Context, conversa: list[dict[str, str]]) -> dict[str, Any]:
    """Roda o agente e exige um pedido estruturado. Resposta vazia conta como falha e é repetida."""
    agente = leitor if ctx.attempt_count % 2 else leitor_reserva
    entrada = "\n".join(f"{fala['autor']}: {fala['texto']}" for fala in conversa)
    saida = await ctx.run_node(agente, entrada)
    if not saida:
        raise ValueError("o modelo não devolveu o pedido estruturado")
    extraido = PedidoExtraido.model_validate(saida).model_dump()
    armazem.anotar(ctx.session.id, "pedido_extraido", {"modelo": str(agente.model), **extraido})
    return extraido


@node(retry_config=INSISTIR_NO_DIRETORIO)
async def conferir_pedido(ctx: Context, node_input: dict[str, Any], conversa: list[dict[str, str]]) -> None:
    """Troca o que o modelo citou por ids do diretório, consultado por MCP. O que não bate vira pergunta."""
    pedido_id = ctx.session.id
    escrito_pelo_rh = "\n".join(fala["texto"] for fala in conversa if fala["autor"] != "Pergunta ao RH")
    # Um valor que não está no texto do RH foi inventado pelo modelo, e vale como não informado.
    citado = {
        campo: valor if valor and texto.esta_no_texto(valor, escrito_pelo_rh) else None
        for campo, valor in node_input.items()
        if campo != "tipo"
    }
    tipo, pessoa = node_input["tipo"], citado["pessoa"]
    pedido = {"tipo": tipo, "pessoa": pessoa, "time": None, "cargo": None, "nivel": None}
    perguntas: list[str] = []
    email = gestor = None

    if tipo is None:
        perguntas.append("O pedido é de admissão ou de desligamento?")

    if tipo == "desligamento":
        if pessoa is None:
            perguntas.append("Qual é o nome completo de quem está saindo?")
        else:
            [colaborador] = await consultar(pedido_id, ("consultar_colaborador", {"nome_ou_email": pessoa}))
            if colaborador["encontrado"]:
                pedido["pessoa"], email = colaborador["nome"], colaborador["email"]
            else:
                perguntas.append(
                    f"Não encontrei {pessoa} no diretório. Qual é o nome completo ou o e-mail de quem está saindo?"
                )

    if tipo == "admissao":
        email = texto.montar_email(pessoa) if pessoa else None
        if email is None:
            perguntas.append("Qual é o nome completo, com sobrenome, de quem está entrando?")
        [resposta_times, resposta_cargos] = await consultar(pedido_id, ("listar_times", {}), ("listar_cargos", {}))
        niveis = resposta_cargos["niveis"]
        opcoes = {
            "time": [(t["id"], t["nome"]) for t in resposta_times["times"]],
            "cargo": [(c["id"], c["nome"]) for c in resposta_cargos["cargos"]],
            "nivel": [(n, n) for n in niveis],
        }
        if citado["cargo"]:
            citado["cargo"] = texto.sem_palavras(citado["cargo"], niveis) or None
        for campo, rotulo in (("time", "time"), ("cargo", "cargo"), ("nivel", "nível")):
            pedido[campo] = texto.encontrar(citado[campo], opcoes[campo]) if citado[campo] else None
            if pedido[campo] is None:
                nomes = ", ".join(nome for _, nome in opcoes[campo])
                motivo = f'"{citado[campo]}" não existe no diretório. ' if citado[campo] else ""
                perguntas.append(f"{motivo}Qual é o {rotulo} de {pessoa or 'quem está entrando'}? Opções: {nomes}.")
        gestor = next((t["gestor"] for t in resposta_times["times"] if t["id"] == pedido["time"]), None)

    armazem.guardar_pedido(pedido_id, pedido)
    if perguntas:
        ctx.state["pergunta"] = " ".join(perguntas)
        ctx.route = "perguntar"
        return
    ctx.state["email"] = email
    ctx.state["gestor"] = gestor
    ctx.state["pedido"] = pedido
    armazem.anotar(pedido_id, "pedido_conferido", {**pedido, "email": email})
    ctx.route = tipo


async def perguntar_ao_rh(ctx: Context, pergunta: str, conversa: list) -> AsyncGenerator[RequestInput, None]:
    """Pausa o grafo. Nenhum acesso foi criado até aqui, porque a política vem depois da conferência."""
    yield RequestInput(
        interrupt_id=f"{ctx.session.id}-pergunta-{len(conversa)}",
        message=pergunta,
        payload={"tipo": "dado_faltante"},
    )


def juntar_resposta(ctx: Context, node_input: dict[str, Any], conversa: list, pergunta: str) -> None:
    ctx.state["conversa"] = [
        *conversa,
        {"autor": "Pergunta ao RH", "texto": pergunta},
        {"autor": "Resposta do RH", "texto": node_input["texto"]},
    ]


# Admissão


def aplicar_politica(ctx: Context, pedido: dict[str, Any]) -> None:
    """Garantia 1: a lista sai da política, pelos ids de time e nível já conferidos."""
    comuns, sensiveis = calcular_acessos(carregar_politica(), pedido["time"], pedido["nivel"])
    ctx.state["comuns"], ctx.state["sensiveis"] = comuns, sensiveis
    armazem.anotar(ctx.session.id, "politica_aplicada", {"comuns": comuns, "sensiveis": sensiveis})


async def pedir_aprovacao(
    ctx: Context, sensiveis: list, gestor: dict[str, Any], pedido: dict[str, Any]
) -> AsyncGenerator[Any, None]:
    """Garantia 2: com acesso sensível, este ramo para até o gestor responder. Os irmãos seguem."""
    if not sensiveis:
        yield {"aprovado": False}
        return
    lista = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in sensiveis)
    yield RequestInput(
        interrupt_id=f"{ctx.session.id}-aprovacao",
        message=f"{gestor['nome']}, você aprova para {pedido['pessoa']} os acessos sensíveis: {lista}?",
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos": sensiveis},
    )


def aplicar_decisao(ctx: Context, node_input: dict[str, Any], sensiveis: list) -> None:
    """Só o `true` do gestor libera os sensíveis. Qualquer outra coisa deixa a lista vazia."""
    ctx.state["liberados"] = sensiveis if node_input.get("aprovado") is True else []


def _provisionar(sistema: str, lista: str) -> FunctionNode:
    """Cria o nó que atende um sistema, lendo do estado a lista `comuns` ou `liberados`."""

    async def provisionar(ctx: Context) -> int:
        recursos = [a["recurso"] for a in ctx.state[lista] if a["sistema"] == sistema]
        await garantir_acessos(ctx.session.id, sistema, ctx.state["email"], recursos)
        return len(recursos)

    return FunctionNode(func=provisionar, name=f"criar_{lista}_{sistema}", retry_config=INSISTIR_NO_SISTEMA)


# Desligamento


def _revogar(sistema: str) -> FunctionNode:
    async def revogar(ctx: Context, email: str) -> str:
        await revogar_acessos(ctx.session.id, sistema, email, carregar_politica())
        return "revogado"

    return FunctionNode(func=revogar, name=f"revogar_{sistema}", retry_config=INSISTIR_NO_SISTEMA)


def iniciar_desligamento(ctx: Context, email: str) -> None:
    armazem.anotar(ctx.session.id, "desligamento_iniciado", {"email": email, "sistemas": list(SISTEMAS)})


def concluir(ctx: Context) -> str:
    acessos = armazem.ver(ctx.session.id)["acessos"]
    armazem.anotar(ctx.session.id, "pedido_concluido", acessos)
    return "concluido"


# Garantia 4: um nó por sistema, em leque, e uma junção que espera todos.
criar_comuns = tuple(_provisionar(sistema, "comuns") for sistema in SISTEMAS)
criar_liberados = tuple(_provisionar(sistema, "liberados") for sistema in SISTEMAS)
revogar_todos = tuple(_revogar(sistema) for sistema in SISTEMAS)
juntar_admissao = JoinNode(name="juntar_admissao")
juntar_desligamento = JoinNode(name="juntar_desligamento")

esteira = Workflow(
    name="esteira_de_acessos",
    edges=[
        (START, receber_texto, ler_pedido, conferir_pedido),
        (
            conferir_pedido,
            {"perguntar": perguntar_ao_rh, "admissao": aplicar_politica, "desligamento": iniciar_desligamento},
        ),
        (perguntar_ao_rh, juntar_resposta, ler_pedido),
        (aplicar_politica, criar_comuns, juntar_admissao),
        (aplicar_politica, pedir_aprovacao, aplicar_decisao, criar_liberados, juntar_admissao),
        (juntar_admissao, concluir),
        (iniciar_desligamento, revogar_todos, juntar_desligamento, concluir),
    ],
)

# Esteira de acessos da Nimbus

Um pedido do RH em texto livre vira exatamente os acessos previstos na política, criados uma única vez, com aprovação do gestor para o que é sensível. Feito com Google ADK 2.17.1, Gemini e FastAPI.

A ideia que organiza o código: **o modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.**

## Arquitetura

```mermaid
flowchart TD
    S([START]) --> receber_texto --> ler_pedido --> conferir_pedido
    ler_pedido -. ctx.run_node .-> leitor[["leitor_de_pedidos (LlmAgent)"]]
    conferir_pedido -. MCP .-> dir[(diretório)]
    conferir_pedido -->|perguntar| perguntar_ao_rh{{perguntar_ao_rh}}
    perguntar_ao_rh --> juntar_resposta --> ler_pedido
    conferir_pedido -->|admissao| aplicar_politica
    conferir_pedido -->|desligamento| iniciar_desligamento

    aplicar_politica --> CE[criar_comuns_email] --> JA
    aplicar_politica --> CG[criar_comuns_github] --> JA
    aplicar_politica --> CC[criar_comuns_chat] --> JA
    aplicar_politica --> CN[criar_comuns_nuvem] --> JA
    aplicar_politica --> pedir_aprovacao{{pedir_aprovacao}} --> aplicar_decisao
    aplicar_decisao --> LE[criar_liberados_email] --> JA
    aplicar_decisao --> LG[criar_liberados_github] --> JA
    aplicar_decisao --> LC[criar_liberados_chat] --> JA
    aplicar_decisao --> LN[criar_liberados_nuvem] --> JA
    JA[juntar_admissao] --> concluir

    iniciar_desligamento --> RE[revogar_email] --> JD
    iniciar_desligamento --> RG[revogar_github] --> JD
    iniciar_desligamento --> RC[revogar_chat] --> JD
    iniciar_desligamento --> RN[revogar_nuvem] --> JD
    JD[juntar_desligamento] --> concluir
```

Os hexágonos são os nós que esperam uma pessoa. O grafo está em `esteira/workflow.py`, na variável `esteira`.

### O agente

`leitor_de_pedidos` (`esteira/agente.py`) é o único ponto com modelo. Ele recebe a conversa com o RH e devolve um `PedidoExtraido` por `output_schema`: tipo, pessoa, time, cargo e nível, **com as palavras do RH**, ou `null`. Ele não tem ferramentas e não vê a política nem o catálogo do diretório. Foi de propósito: sem a lista de times na frente, ele não tem como "aproximar" um time inexistente de um que existe, e um modelo rápido dá conta da tarefa. `leitor_reserva` é o mesmo agente com o modelo de `GEMINI_MODELO_RESERVA`, usado nas tentativas pares quando o principal falha.

### Os nós

| Nó | O que faz | Por que é assim |
|---|---|---|
| `receber_texto` | Guarda o texto do RH no estado da sessão | A conversa inteira precisa sobreviver a pausas e reinícios |
| `ler_pedido` | Roda o agente com `ctx.run_node` e exige uma saída estruturada | Resposta vazia, erro 429 e erro 503 viram falha do nó, e o `RetryConfig` repete |
| `conferir_pedido` | Descarta o que não está no texto do RH e troca o resto por ids do diretório, via MCP. Escolhe a rota | A conferência é código: compara gênero, plural, acento e abreviação (`esteira/texto.py`) e não aceita parecido |
| `perguntar_ao_rh` | Pausa com `RequestInput` do tipo `dado_faltante` | Vem antes da política, então nada foi criado quando ele pausa |
| `juntar_resposta` | Soma pergunta e resposta à conversa e volta para `ler_pedido` | O laço passa de novo pela conferência, quantas vezes for preciso |
| `aplicar_politica` | Calcula os acessos e separa comuns de sensíveis | Garantia 1 |
| `criar_comuns_*` | Um nó por sistema, para o que não é sensível | Garantias 3 e 4. Rodam enquanto a aprovação espera |
| `pedir_aprovacao` | Pausa com `RequestInput` do tipo `aprovacao`. Sem sensíveis, passa direto | Garantia 2. Uma pausa para só o próprio ramo |
| `aplicar_decisao` | Libera os sensíveis somente com `aprovado: true` | A recusa vira lista vazia, e o pedido segue para a conclusão sem erro |
| `criar_liberados_*` | Um nó por sistema, para os sensíveis aprovados | Genérico: se a política marcar um canal como sensível amanhã, o grafo não muda |
| `juntar_admissao`, `juntar_desligamento` | `JoinNode` que espera todos os ramos | O pedido só conclui quando os quatro sistemas terminam |
| `iniciar_desligamento` | Registra o início e abre o leque | Dá um ponto único de partida para os quatro ramos |
| `revogar_*` | Um nó por sistema, revogando tudo | Garantia 5 |
| `concluir` | Registra o resultado final na trilha | Só é alcançado depois de uma das junções |

### Em volta do grafo

- **API** (`esteira/api.py`): traduz o contrato para o ADK. O `pedido_id` é o id da sessão, e responder uma pendência é enviar ao `Runner` um `FunctionResponse` de nome `adk_request_input` com o id dela.
- **Trilha** (`esteira/trilha.py` e `esteira/armazem.py`): o `TrilhaPlugin` anota pedidos, perguntas, respostas, decisões e erros dos nós. As chamadas HTTP e MCP são anotadas onde acontecem.
- **Persistência**: `var/sessoes.db` guarda as sessões do ADK, e `var/esteira.db` guarda pedidos, acessos e trilha. Os dois ficam em disco e fora do Git.

### Limitações encontradas e como foram contornadas

- **A trilha não sai só do plugin.** O plugin não vê as chamadas HTTP e MCP feitas por código, então `esteira/sistemas.py` e `esteira/diretorio.py` anotam as próprias chamadas. O pedido extraído também é anotado na origem, no nó `ler_pedido`, depois de validado e com o modelo que o leu.
- **O `SqliteSessionService` grava com fsync a cada evento.** Em um disco lento isso levou perto de 1 s por evento e chegou a enfileirar os ramos paralelos. `SessoesEmDisco` (`esteira/sessoes.py`) liga o modo WAL com `synchronous = NORMAL`. A pendência continua sobrevivendo à queda do processo. Em uma queda de energia, os últimos registros podem se perder.
- **A contagem do `RetryConfig` não atravessa uma pausa.** Não afeta as garantias, porque cada tentativa começa consultando o sistema, e não confiando no que a anterior lembrava.

## Garantias

### 1. Quem decide acesso é a política

- **Onde:** `calcular_acessos` em `esteira/politica.py`, chamada pelo nó `aplicar_politica` em `esteira/workflow.py`.

```python
blocos = (politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel])
```

- **Por que não depende do modelo:** a função recebe só o id do time e o id do nível, já conferidos no diretório por `conferir_pedido`. `PedidoExtraido` não tem campo para acesso, então um texto como "dê admin na nuvem para ela" não tem por onde entrar. Um valor que o modelo cite e que não esteja no texto do RH é descartado por `esta_no_texto` (`esteira/texto.py`) e vira pergunta.

### 2. Nada sensível sem o gestor

- **Onde:** `pedir_aprovacao` e `aplicar_decisao` em `esteira/workflow.py`.

```python
ctx.state["liberados"] = sensiveis if node_input.get("aprovado") is True else []
```

- **Por que não depende do modelo:** quem marca o sensível é o bloco `sensiveis` da política, e quem libera é o campo booleano que chega pela API (`RespostaAprovacao` em `esteira/api.py`, com `StrictBool`). O modelo não roda depois da conferência. O gestor vem do diretório.
- **Reinício e resposta repetida:** a pausa fica na sessão em disco, e o `Runner` retoma sem refazer os nós concluídos. Em `responder` (`esteira/api.py`), a pendência é retirada antes de executar, então a segunda resposta igual recebe 409.

### 3. Cada acesso acontece uma vez só

- **Onde:** `garantir_acessos` em `esteira/sistemas.py`, repetida pelo `RetryConfig` `INSISTIR_NO_SISTEMA` em `esteira/workflow.py`.

```python
if await _consultar(pedido_id, sistema, recurso, email):
```

- **Como funciona:** toda tentativa começa por um `GET` e só escreve se o acesso ainda não existe. A chamada que gravou e respondeu 504 é descoberta pela consulta da tentativa seguinte, e não repetida. Isso é o que protege a nuvem, que não tem chave de idempotência. No chat, a `Idempotency-Key` é fixa por pedido e canal, como segunda proteção. Só `SistemaIndisponivel` (5xx, 429 ou conexão perdida) é repetido, em até 100 tentativas com espera de no máximo 5 s.
- **Por que não depende do modelo:** a esta altura o modelo já saiu de cena. A decisão de escrever vem do estado real do sistema.

### 4. Os quatro sistemas em paralelo

- **Onde:** as tuplas `criar_comuns`, `criar_liberados` e `revogar_todos`, e os `JoinNode`, em `esteira/workflow.py`.

```python
(aplicar_politica, criar_comuns, juntar_admissao),
```

- **Por que não depende do modelo:** o paralelismo é o formato do grafo. A tupla vira quatro ramos, e a junção só dispara quando todos chegam. Um sistema instável repete no próprio nó, sem segurar os outros.

### 5. Desligamento não deixa sobra

- **Onde:** `revogar_acessos` em `esteira/sistemas.py` e `recursos_conhecidos` em `esteira/politica.py`.

```python
for recurso in [CONTA] if sistema == "email" else recursos_conhecidos(politica, sistema):
```

- **Como funciona:** GitHub e chat são percorridos em todos os times e canais que a política cita, e não só nos do time da pessoa. Na nuvem sai toda atribuição listada para o e-mail. Se um sistema cai, o mesmo `RetryConfig` insiste.
- **Por que não depende do modelo:** o modelo só informa o nome. O e-mail vem do diretório, por `consultar_colaborador`, e sem correspondência exata o fluxo pergunta ao RH em vez de revogar. Toda remoção leva o e-mail da pessoa ou o id de uma atribuição dela, então ninguém mais é tocado.

## Como rodar

**Pré-requisitos:** Python 3.12 ou superior, [uv](https://docs.astral.sh/uv/getting-started/installation/) e uma chave do [Google AI Studio](https://aistudio.google.com/apikey).

**1. Configure o `.env`:**

```
cp .env.example .env
```

| Variável | Para que serve |
|---|---|
| `GOOGLE_API_KEY` | Chave do Google AI Studio. É a única que você precisa preencher |
| `GOOGLE_GENAI_USE_VERTEXAI` | `FALSE` para usar a API do AI Studio |
| `GEMINI_MODELO` | Modelo do agente que lê o pedido |
| `GEMINI_MODELO_RESERVA` | Modelo das tentativas pares, quando o principal falha ou fica sem cota |

**2. Instale e suba os serviços da Nimbus**, cada um em um terminal, a partir da raiz do projeto:

```
uv sync
uv run nimbus-sistemas     # http://localhost:8100
uv run nimbus-diretorio    # http://localhost:8765/mcp
```

**3. Suba a API**, em um terceiro terminal:

```
uv run esteira             # http://localhost:8000
```

A primeira subida pode demorar, enquanto o Python compila as dependências.

**4. Faça um pedido:**

```
curl -X POST http://localhost:8000/pedidos -H "Content-Type: application/json" -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco."}'
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```

No Windows PowerShell, use `Invoke-RestMethod` ou a página interativa em http://localhost:8000/docs, que evita problemas com aspas e acentos.

| Rota | O que faz |
|---|---|
| `POST /pedidos` | Abre um pedido |
| `POST /pedidos/{pedido_id}/respostas` | Responde uma pendência, com `{"texto": "..."}` ou `{"aprovado": true}` |
| `GET /pedidos/{pedido_id}` | Consulta um pedido |
| `GET /pedidos/{pedido_id}/trilha` | Consulta a trilha de auditoria |

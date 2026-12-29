"""Pedidos, acessos e trilha de auditoria em SQLite, para sobreviver ao reinício da API."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from esteira.config import BANCO_ESTEIRA

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    pedido_id TEXT PRIMARY KEY,
    situacao  TEXT NOT NULL,
    pendencia TEXT,
    pedido    TEXT
);
CREATE TABLE IF NOT EXISTS acessos (
    pedido_id TEXT NOT NULL,
    acao      TEXT NOT NULL,
    sistema   TEXT NOT NULL,
    recurso   TEXT NOT NULL,
    PRIMARY KEY (pedido_id, acao, sistema, recurso)
);
CREATE TABLE IF NOT EXISTS trilha (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL,
    horario   TEXT NOT NULL,
    etapa     TEXT NOT NULL,
    detalhe   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trilha_por_pedido ON trilha (pedido_id, seq);
"""


def agora() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _json(valor: Any) -> str | None:
    return None if valor is None else json.dumps(valor, ensure_ascii=False)


class Armazem:
    def __init__(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self._banco = sqlite3.connect(caminho, isolation_level=None)
        self._banco.row_factory = sqlite3.Row
        # Sem fsync por commit: a trilha é gravada entre chamadas paralelas e não pode segurá-las.
        self._banco.execute("PRAGMA journal_mode = WAL")
        self._banco.execute("PRAGMA synchronous = NORMAL")
        self._banco.executescript(ESQUEMA)

    # Pedidos

    def abrir(self, pedido_id: str) -> None:
        self._banco.execute("INSERT INTO pedidos VALUES (?, 'aguardando_resposta', NULL, NULL)", (pedido_id,))

    def atualizar(self, pedido_id: str, situacao: str, pendencia: dict[str, Any] | None) -> None:
        self._banco.execute(
            "UPDATE pedidos SET situacao = ?, pendencia = ? WHERE pedido_id = ?",
            (situacao, _json(pendencia), pedido_id),
        )

    def guardar_pedido(self, pedido_id: str, pedido: dict[str, Any]) -> None:
        self._banco.execute("UPDATE pedidos SET pedido = ? WHERE pedido_id = ?", (_json(pedido), pedido_id))

    def ver(self, pedido_id: str) -> dict[str, Any] | None:
        """O objeto que as três rotas de pedidos devolvem."""
        linha = self._banco.execute("SELECT * FROM pedidos WHERE pedido_id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        acessos: dict[str, list[dict[str, str]]] = {"criados": [], "revogados": []}
        for acesso in self._banco.execute("SELECT * FROM acessos WHERE pedido_id = ? ORDER BY rowid", (pedido_id,)):
            acessos[acesso["acao"]].append({"sistema": acesso["sistema"], "recurso": acesso["recurso"]})
        return {
            "pedido_id": pedido_id,
            "situacao": linha["situacao"],
            "pendencia": json.loads(linha["pendencia"]) if linha["pendencia"] else None,
            "pedido": json.loads(linha["pedido"]) if linha["pedido"] else None,
            "acessos": acessos,
        }

    def encerrar_interrompidos(self) -> None:
        """Pedido em andamento quando a API caiu, sem pendência aberta, não tem como ser retomado."""
        for linha in self._banco.execute(
            "SELECT pedido_id FROM pedidos WHERE situacao = 'aguardando_resposta' AND pendencia IS NULL"
        ).fetchall():
            self.anotar(linha["pedido_id"], "falha", {"erro": "a API foi encerrada durante o processamento"})
            self.atualizar(linha["pedido_id"], "falhou", None)

    # Acessos

    def registrar_acesso(self, pedido_id: str, acao: str, sistema: str, recurso: str) -> None:
        self._banco.execute(
            "INSERT OR IGNORE INTO acessos VALUES (?, ?, ?, ?)", (pedido_id, acao, sistema, recurso)
        )

    # Trilha

    def anotar(self, pedido_id: str, etapa: str, detalhe: dict[str, Any]) -> None:
        self._banco.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, _json(detalhe)),
        )

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        linhas = self._banco.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        )
        return [{"horario": t["horario"], "etapa": t["etapa"], "detalhe": json.loads(t["detalhe"])} for t in linhas]

    def recursos_tentados(self, pedido_id: str, sistema: str, operacao: str) -> set[str]:
        """Recursos em que este pedido já tentou uma escrita, com qualquer resultado."""
        linhas = self._banco.execute(
            "SELECT DISTINCT json_extract(detalhe, '$.recurso') AS recurso FROM trilha"
            " WHERE pedido_id = ? AND etapa = 'chamada_sistema'"
            " AND json_extract(detalhe, '$.sistema') = ? AND json_extract(detalhe, '$.operacao') = ?",
            (pedido_id, sistema, operacao),
        )
        return {linha["recurso"] for linha in linhas}


armazem = Armazem(BANCO_ESTEIRA)

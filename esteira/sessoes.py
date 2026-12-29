"""Sessões do ADK em SQLite, sem travar o workflow a cada evento gravado.

O `SqliteSessionService` abre e fecha uma conexão por operação, com as opções
padrão do SQLite. Em disco lento cada evento custava perto de um segundo de
fsync, e isso enfileirava os ramos que deveriam andar em paralelo.
"""

import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite
from google.adk.sessions.sqlite_session_service import SqliteSessionService


class SessoesEmDisco(SqliteSessionService):
    def __init__(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(str(caminho))
        # Esta conexão fica aberta de propósito: quando a última conexão de um banco WAL
        # fecha, o SQLite faz um checkpoint com fsync, e isso aconteceria a cada evento.
        self._conexao_aberta = sqlite3.connect(caminho, check_same_thread=False)
        self._conexao_aberta.execute("PRAGMA journal_mode = WAL")

    @asynccontextmanager
    async def _get_db_connection(self) -> AsyncIterator[aiosqlite.Connection]:
        # Com WAL, NORMAL continua resistindo à queda do processo e dispensa o fsync por commit.
        async with super()._get_db_connection() as banco:
            await banco.execute("PRAGMA synchronous = NORMAL")
            yield banco

"""Comparação de texto em português, sem modelo: gênero, plural, acento e abreviação.

É o que permite conferir se "engenheira de software plena" é o cargo e o nível
que existem no diretório, e se o que o modelo citou está mesmo no texto do RH.
"""

import re
import unicodedata
from collections.abc import Iterable

ABREVIACOES = {"jr": "junior", "pl": "pleno", "sr": "senior", "eng": "engenheiro"}
IGNORADAS = {
    "a", "o", "as", "os", "e", "de", "do", "da", "dos", "das", "no", "na", "em",
    "time", "equipe", "area", "squad", "setor", "departamento", "cargo", "nivel",
}  # fmt: skip


def sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _radical(palavra: str) -> str:
    palavra = ABREVIACOES.get(palavra, palavra)
    if len(palavra) > 3:
        palavra = palavra.removesuffix("s")
        if palavra[-1] in "ao":
            palavra = palavra[:-1]
    return palavra


def radicais(texto: str) -> list[str]:
    palavras = re.findall(r"[a-z0-9]+", sem_acentos(texto))
    return [_radical(p) for p in palavras if p not in IGNORADAS]


def esta_no_texto(citado: str, texto: str) -> bool:
    """Diz se todas as palavras citadas aparecem no texto do RH."""
    palavras = radicais(citado)
    return bool(palavras) and set(palavras) <= set(radicais(texto))


def encontrar(citado: str, opcoes: Iterable[tuple[str, str]]) -> str | None:
    """Devolve o id da única opção (id, nome) igual ao que foi citado, ou None."""
    procurado = radicais(citado)
    achados = {id_ for id_, nome in opcoes if procurado and procurado in (radicais(id_), radicais(nome))}
    return achados.pop() if len(achados) == 1 else None


def sem_palavras(citado: str, remover: Iterable[str]) -> str:
    """Tira do trecho citado as palavras de `remover`, como o nível colado no cargo."""
    fora = {r for palavra in remover for r in radicais(palavra)}
    return " ".join(p for p in citado.split() if not (set(radicais(p)) & fora))


def montar_email(nome: str) -> str | None:
    """Primeiro nome e último sobrenome, sem acentos. None quando falta o sobrenome."""
    partes = [re.sub(r"[^a-z0-9-]", "", sem_acentos(p)) for p in nome.split()]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        return None
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"

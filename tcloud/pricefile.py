"""Leitura do arquivo de preços do ERP: código|descrição|preço|promo|clube|...

As regras copiam o price-file.js do tc506-service, para a nuvem e a loja lerem o mesmo
arquivo do mesmo jeito. Preços saem em centavos.
"""
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

# Linhas de cotação de moeda que o ERP põe no mesmo arquivo: não são produto.
COTACOES = {"999998", "999999"}
PRECO_MAXIMO = 999999.99
# Muito acima do uso normal (o arquivo real tem 66.884 linhas): um arquivo errado não pode esgotar
# a memória nem encher o banco.
MAX_LINHAS = 500_000
MAX_CONTEUDO = 200  # caracteres guardados de uma linha recusada


class ArquivoGrande(Exception):
    """O envio tem mais de MAX_LINHAS linhas."""


@dataclass(frozen=True)
class Item:
    codigo: str
    descricao: str
    preco: int
    promo: int | None
    clube: int | None


@dataclass(frozen=True)
class Recusada:
    linha: int
    conteudo: str  # só o começo da linha
    motivo: str
    codigo: str = field(default="", compare=False)  # inteiro, para tirar o produto nas mudanças


@dataclass(frozen=True)
class Leitura:
    itens: dict[str, Item]
    recusadas: list[Recusada]
    codificacao: str


def parse_money(texto: str) -> int | None:
    """'8,49', '8.49', 'R$ 1.234,56', '1,234.56' ou '12' em centavos; None se não for preço."""
    s = re.sub(r"\s+", "", re.sub(r"R\$", "", texto, flags=re.IGNORECASE))
    if not re.fullmatch(r"[0-9][0-9.,]*", s):
        return None
    virgula, ponto = s.rfind(","), s.rfind(".")
    if virgula >= 0 and ponto >= 0:  # o último é o decimal, o outro é milhar
        decimal, milhar = (",", ".") if virgula > ponto else (".", ",")
        s = s.replace(milhar, "").replace(decimal, ".", 1)
    elif virgula >= 0:
        if s.count(",") > 1:
            return None
        s = s.replace(",", ".")
    elif ponto >= 0:
        partes = s.split(".")
        # "1.299" é milhar, "8.49" é decimal
        if len(partes) > 2 or (len(partes[-1]) == 3 and len(partes[0]) <= 3):
            s = "".join(partes)
    try:
        valor = float(s)
    except ValueError:
        return None
    if valor > PRECO_MAXIMO:
        return None
    # Arredonda o número binário, como o Math.round(n * 100) do programa da loja: "1,005" dá 100.
    return int(Decimal(valor * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ler(dados: bytes) -> Leitura:
    """Lê o arquivo inteiro, pulando o cabeçalho se houver."""
    # Antes de decodificar e quebrar em linhas, que é o que gasta memória.
    if dados.count(b"\n") + (not dados.endswith(b"\n")) > MAX_LINHAS:
        raise ArquivoGrande(f"O arquivo tem mais de {MAX_LINHAS} linhas.")
    dados = dados.removeprefix(b"\xef\xbb\xbf")
    try:
        texto, codificacao = dados.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        # replace: cinco bytes não existem no Windows-1252 e não podem derrubar o arquivo
        texto, codificacao = dados.decode("cp1252", errors="replace"), "windows-1252"
    return _ler(re.split(r"\r?\n", texto), codificacao, procurar_cabecalho=True)


def ler_linhas(linhas: list[str]) -> Leitura:
    """Lê só as linhas alteradas (sem cabeçalho); o número da linha é a posição na lista."""
    return _ler(linhas, "utf-8", procurar_cabecalho=False)


def _ler(linhas: list[str], codificacao: str, procurar_cabecalho: bool) -> Leitura:
    itens: dict[str, Item] = {}
    recusadas: list[Recusada] = []
    for numero, bruta in enumerate(linhas, start=1):
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        # Só os cinco primeiros campos valem; o resto fica num pedaço só.
        campos = [c.strip() for c in linha.split("|", 5)] + [""] * 4
        codigo = re.sub(r"\s+", "", campos[0])
        descricao = campos[1]
        normal, segundo, clube = (parse_money(c) for c in campos[2:5])

        if procurar_cabecalho:  # só a primeira linha útil pode ser o cabeçalho
            procurar_cabecalho = False
            if normal is None and segundo is None and not re.fullmatch(r"[0-9]+", codigo):
                continue
        if codigo in COTACOES:
            continue

        preco = segundo if normal is None else normal
        if not codigo:
            motivo = "sem código"
        elif not descricao:
            motivo = "sem descrição"
        elif preco is None:
            motivo = "preço inválido"
        else:
            if codigo in itens:  # vale a última, e a repetição é listada
                recusadas.append(Recusada(numero, linha[:MAX_CONTEUDO], "código repetido", codigo))
            tem_promo = normal is not None and bool(segundo) and segundo != normal
            itens[codigo] = Item(codigo, descricao, preco, segundo if tem_promo else None, clube or None)
            continue
        recusadas.append(Recusada(numero, linha[:MAX_CONTEUDO], motivo, codigo))
    return Leitura(itens, recusadas, codificacao)

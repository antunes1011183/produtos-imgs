"""Tabela de preços de um cliente (clientes/<id>.db): envio, retenção, versões e consulta.

Um banco por cliente. O painel e a API são processos separados e abrem o mesmo arquivo. Cada
escrita é uma transação só, com a trava tomada antes de ler a tabela atual: dois envios ao
mesmo tempo entram um depois do outro. Preços em centavos.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass

from . import pricefile

VERSOES_GUARDADAS = 10
DIAS_DE_HISTORICO = 90
MAX_RECUSADAS = 1000  # linhas recusadas guardadas por versão; a contagem é de todas

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS produtos (
    loja_id INTEGER NOT NULL, codigo TEXT NOT NULL, sem_zeros TEXT NOT NULL, descricao TEXT NOT NULL,
    preco INTEGER NOT NULL, promo INTEGER, clube INTEGER, atualizado_em REAL NOT NULL,
    PRIMARY KEY (loja_id, codigo)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS produtos_sem_zeros ON produtos (loja_id, sem_zeros);
-- AUTOINCREMENT: o número de uma versão apagada nunca volta (o programa da loja guarda o dele).
CREATE TABLE IF NOT EXISTS versoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, loja_id INTEGER NOT NULL, estado TEXT NOT NULL,
    criada_em REAL NOT NULL, total INTEGER NOT NULL, novos INTEGER NOT NULL, alterados INTEGER NOT NULL,
    removidos INTEGER NOT NULL, recusadas INTEGER NOT NULL, hash TEXT NOT NULL, tabela BLOB);
CREATE INDEX IF NOT EXISTS versoes_loja ON versoes (loja_id, estado, id);
CREATE TABLE IF NOT EXISTS recusadas (
    versao INTEGER NOT NULL, linha INTEGER NOT NULL, conteudo TEXT NOT NULL, motivo TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS recusadas_versao ON recusadas (versao);
CREATE TABLE IF NOT EXISTS historico (
    loja_id INTEGER NOT NULL, codigo TEXT NOT NULL, preco INTEGER NOT NULL, promo INTEGER, clube INTEGER,
    em REAL NOT NULL);
CREATE INDEX IF NOT EXISTS historico_idade ON historico (loja_id, em);
"""
_CAMPOS = "SELECT codigo, descricao, preco, promo, clube, atualizado_em FROM produtos"


class BaseDiferente(Exception):
    """As mudanças não podem ser usadas (a base não é a versão atual, ou há uma retida):
    o programa manda o arquivo inteiro."""

    def __init__(self, versao_atual: int):
        super().__init__(f"A versão atual é {versao_atual}.")
        self.versao_atual = versao_atual


class VersaoInvalida(Exception):
    """A versão não é desta loja ou não está no estado que a ação pede."""


@dataclass
class Resultado:
    estado: str  # aplicada, retida, recusada ou igual
    versao: int  # a criada ou a já existente; a recusada só guarda as linhas recusadas
    versao_atual: int
    total: int  # produtos na tabela enviada
    novos: int
    alterados: int  # qualquer campo, inclusive só a descrição
    removidos: int
    recusadas: int
    motivo: str | None


class Precos:
    def __init__(self, data_dir: str, cliente_id: int):
        pasta = os.path.join(data_dir, "clientes")
        os.makedirs(pasta, exist_ok=True)
        self.caminho = os.path.join(pasta, f"{int(cliente_id)}.db")
        self._preparar()

    def _preparar(self):
        # Como no controle.db: o SQLite não respeita o busy_timeout na troca para WAL,
        # e os dois processos podem criar o banco ao mesmo tempo.
        prazo = time.monotonic() + 30
        while True:
            try:
                with self._conectar() as con:
                    con.execute("PRAGMA journal_mode=WAL")
                    con.executescript(_ESQUEMA)
                return
            except sqlite3.OperationalError as erro:
                if "locked" not in str(erro) or time.monotonic() > prazo:
                    raise
                time.sleep(0.05)

    @contextmanager
    def _conectar(self, escrever=False):
        """Uma conexão por operação, sempre fechada. Com `escrever`, tudo é uma transação só;
        uma exceção no meio descarta tudo."""
        con = sqlite3.connect(self.caminho, timeout=30, isolation_level=None)
        try:
            con.row_factory = sqlite3.Row
            if escrever:
                con.execute("BEGIN IMMEDIATE")
            yield con
            if escrever:
                con.execute("COMMIT")
        finally:
            con.close()

    def _ler(self, sql, *args) -> list:
        with self._conectar() as con:
            return con.execute(sql, args).fetchall()

    # Envios do programa da loja

    def aplicar_arquivo(self, loja_id: int, dados: bytes, agora=None) -> Resultado:
        leitura = pricefile.ler(dados)  # fora da transação: não segura a trava
        nova = _tabela(leitura.itens)
        with self._conectar(escrever=True) as con:
            return self._receber(con, loja_id, _atual(con, loja_id), nova, leitura.recusadas, agora,
                                 arquivo_inteiro=True)

    def aplicar_mudancas(self, loja_id: int, base: int, linhas: list[str], removidos: list[str],
                         agora=None) -> Resultado:
        if len(linhas) + len(removidos) > pricefile.MAX_LINHAS:
            raise pricefile.ArquivoGrande(f"Mais de {pricefile.MAX_LINHAS} mudanças: mande o arquivo inteiro.")
        leitura = pricefile.ler_linhas(linhas)
        with self._conectar(escrever=True) as con:
            versao_atual = _versao_atual(con, loja_id)
            # Com uma retida, o arquivo da loja já não parte da tabela atual: só as mudanças a
            # deixariam misturada.
            if base != versao_atual or _retida(con, loja_id):
                raise BaseDiferente(versao_atual)
            atual = _atual(con, loja_id)
            nova = dict(atual)
            # Linha inválida tira o produto, como no arquivo inteiro. As válidas entram depois:
            # código repetido fica com a última válida.
            for codigo in removidos:
                nova.pop(re.sub(r"\s+", "", codigo), None)
            for recusada in leitura.recusadas:  # todas, inclusive as que não vão ser guardadas
                nova.pop(recusada.codigo, None)
            nova.update(_tabela(leitura.itens))
            return self._receber(con, loja_id, atual, nova, leitura.recusadas, agora, arquivo_inteiro=False)

    def _receber(self, con, loja_id, atual, nova, recusadas, agora, arquivo_inteiro) -> Resultado:
        """Decide o que fazer com a tabela recebida. Roda dentro da transação do chamador."""
        agora = time.time() if agora is None else agora
        versao_atual = _versao_atual(con, loja_id)
        novos, alterados, removidos = _diferencas(atual, nova)

        def resultado(estado, versao, motivo=None):
            return Resultado(estado, versao, versao if estado == "aplicada" else versao_atual, len(nova),
                             len(novos), len(alterados), len(removidos), len(recusadas), motivo)

        if not nova:
            motivo = ("Nenhum produto válido no arquivo." if arquivo_inteiro
                      else "As mudanças deixariam a tabela sem nenhum produto.")
            return Resultado("recusada", _registrar_recusa(con, loja_id, recusadas, agora), versao_atual,
                             0, 0, 0, 0, len(recusadas), motivo)
        if nova == atual:
            _descartar_retida(con, loja_id)  # o ERP desfez a mudança
            _listar_recusadas(con, loja_id, versao_atual, recusadas, trocar=arquivo_inteiro)
            return resultado("igual", versao_atual)

        # Só descrição não conta para a retenção.
        precos = sum(1 for c in alterados if nova[c][1:] != atual[c][1:])
        motivo = None
        if (len(removidos) + precos) * 10 > len(atual) * 3:  # primeira carga: atual vazia, nada conta
            motivo = (f"{len(removidos)} produtos removidos e {precos} com preço alterado, mais de 30% "
                      f"dos {len(atual)} da tabela atual.")
        estado = "retida" if motivo else "aplicada"

        conteudo = _conteudo(nova)
        resumo = hashlib.sha256(conteudo).hexdigest()
        if motivo:
            # Reenvio do mesmo arquivo (a resposta se perdeu): continua a mesma versão retida.
            repetida = con.execute("SELECT id FROM versoes WHERE loja_id = ? AND estado = 'retida' AND hash = ?",
                                   (loja_id, resumo)).fetchone()
            if repetida:
                _listar_recusadas(con, loja_id, repetida["id"], recusadas)
                return resultado("retida", repetida["id"], motivo)

        _descartar_retida(con, loja_id)
        versao = _criar_versao(con, loja_id, estado, agora, conteudo, resumo, len(nova), len(novos),
                               len(alterados), len(removidos), len(recusadas))
        _listar_recusadas(con, loja_id, versao, recusadas)
        if not motivo:
            self._gravar_tabela(con, loja_id, atual, nova, agora)
        return resultado(estado, versao, motivo)

    def _gravar_tabela(self, con, loja_id, atual, nova, agora):
        """Passa a tabela atual para `nova`, escrevendo só o que mudou."""
        novos, alterados, removidos = _diferencas(atual, nova)
        con.executemany("DELETE FROM produtos WHERE loja_id = ? AND codigo = ?",
                        [(loja_id, c) for c in removidos])
        con.executemany(
            "INSERT OR REPLACE INTO produtos (loja_id, codigo, sem_zeros, descricao, preco, promo, clube,"
            " atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(loja_id, c, c.lstrip("0"), *nova[c], agora) for c in novos + alterados])
        con.executemany(
            "INSERT INTO historico (loja_id, codigo, preco, promo, clube, em) VALUES (?, ?, ?, ?, ?, ?)",
            [(loja_id, c, *nova[c][1:], agora) for c in alterados if nova[c][1:] != atual[c][1:]])
        self._podar(con, loja_id, agora)

    def _podar(self, con, loja_id, agora):
        con.execute("DELETE FROM historico WHERE loja_id = ? AND em < ?",
                    (loja_id, agora - DIAS_DE_HISTORICO * 86400))
        mais_antiga = con.execute(
            "SELECT id FROM versoes WHERE loja_id = ? AND estado = 'aplicada' ORDER BY id DESC LIMIT 1 OFFSET ?",
            (loja_id, VERSOES_GUARDADAS - 1)).fetchone()
        if mais_antiga:
            args = (loja_id, mais_antiga["id"])
            con.execute("DELETE FROM recusadas WHERE versao IN"
                        " (SELECT id FROM versoes WHERE loja_id = ? AND id < ?)", args)
            con.execute("DELETE FROM versoes WHERE loja_id = ? AND id < ?", args)

    # Decisões do painel

    def confirmar(self, loja_id: int, versao: int):
        """Aplica a versão retida."""
        with self._conectar(escrever=True) as con:
            nova = _tabela_guardada(con, loja_id, versao, "retida")
            atual = _atual(con, loja_id)
            con.execute("UPDATE versoes SET estado = 'aplicada' WHERE loja_id = ? AND id = ?", (loja_id, versao))
            self._gravar_tabela(con, loja_id, atual, nova, time.time())

    def descartar(self, loja_id: int, versao: int):
        with self._conectar(escrever=True) as con:
            _tabela_guardada(con, loja_id, versao, "retida")
            _descartar_retida(con, loja_id)

    def restaurar(self, loja_id: int, versao: int):
        """Volta a uma versão aplicada criando uma versão nova: sem retenção, porque foi alguém que
        mandou, e a retida deixa de valer."""
        with self._conectar(escrever=True) as con:
            nova = _tabela_guardada(con, loja_id, versao, "aplicada")
            atual = _atual(con, loja_id)
            _descartar_retida(con, loja_id)
            if nova == atual:
                return
            agora = time.time()
            conteudo = _conteudo(nova)
            novos, alterados, removidos = _diferencas(atual, nova)
            _criar_versao(con, loja_id, "aplicada", agora, conteudo, hashlib.sha256(conteudo).hexdigest(),
                          len(nova), len(novos), len(alterados), len(removidos), 0)
            self._gravar_tabela(con, loja_id, atual, nova, agora)

    # Leituras

    def versao_atual(self, loja_id: int) -> int:
        with self._conectar() as con:
            return _versao_atual(con, loja_id)

    def retida(self, loja_id: int) -> int | None:
        with self._conectar() as con:
            return _retida(con, loja_id)

    def versoes(self, loja_id: int, limite=20) -> list[dict]:
        """Da mais nova para a mais antiga."""
        return [dict(r) for r in self._ler(
            "SELECT id AS versao, estado, criada_em, total, novos, alterados, removidos, recusadas"
            " FROM versoes WHERE loja_id = ? ORDER BY id DESC LIMIT ?", loja_id, limite)]

    def recusadas(self, versao: int, limite=500) -> list[dict]:
        """Não filtra por loja: quem chama confere antes que a versão está em versoes(loja_id)."""
        return [dict(r) for r in self._ler(
            "SELECT linha, conteudo, motivo FROM recusadas WHERE versao = ? ORDER BY linha LIMIT ?",
            versao, limite)]

    def consultar(self, loja_id: int, codigo: str) -> dict | None:
        """Código exato; sem ele, o único que só difere em zeros à esquerda (dois ou mais: nenhum)."""
        codigo = re.sub(r"\s+", "", codigo)
        if not codigo:
            return None
        with self._conectar() as con:
            linhas = con.execute(f"{_CAMPOS} WHERE loja_id = ? AND codigo = ?", (loja_id, codigo)).fetchall()
            if not linhas:
                # Sem o INDEXED BY o SQLite escolhe a chave primária e lê a loja inteira.
                linhas = con.execute(
                    f"{_CAMPOS} INDEXED BY produtos_sem_zeros WHERE loja_id = ? AND sem_zeros = ? LIMIT 2",
                    (loja_id, codigo.lstrip("0"))).fetchall()
        return dict(linhas[0]) if len(linhas) == 1 else None

    def buscar(self, loja_id: int, termo: str, limite=50) -> list[dict]:
        """Trecho do código ou da descrição; o código exato vem primeiro."""
        termo = termo.strip()
        if not termo:
            return []
        with self._conectar() as con:
            # O LIKE do SQLite não iguala "Ç" e "ç", e trata % e _ como curinga.
            con.create_function("caixa", 1, str.casefold, deterministic=True)
            linhas = con.execute(
                f"{_CAMPOS} WHERE loja_id = ? AND (instr(codigo, ?) > 0 OR instr(caixa(descricao), ?) > 0)"
                " ORDER BY codigo <> ?, descricao, codigo LIMIT ?",
                (loja_id, termo, termo.casefold(), termo, limite)).fetchall()
        return [dict(r) for r in linhas]

    def codigos(self, loja_id: int) -> list[str]:
        return [r["codigo"] for r in self._ler("SELECT codigo FROM produtos WHERE loja_id = ?", loja_id)]


# Uma tabela em memória é {codigo: (descricao, preco, promo, clube)}.

def _tabela(itens: dict[str, pricefile.Item]) -> dict:
    return {c: (i.descricao, i.preco, i.promo, i.clube) for c, i in itens.items()}


def _atual(con, loja_id) -> dict:
    linhas = con.execute("SELECT codigo, descricao, preco, promo, clube FROM produtos WHERE loja_id = ?",
                         (loja_id,))
    return {r[0]: tuple(r[1:]) for r in linhas}


def _diferencas(atual: dict, nova: dict) -> tuple[list, list, list]:
    """Códigos novos, alterados e removidos."""
    return ([c for c in nova if c not in atual],
            [c for c in nova if c in atual and nova[c] != atual[c]],
            [c for c in atual if c not in nova])


def _conteudo(tabela: dict) -> bytes:
    """A tabela como é guardada e comparada: a ordem das linhas do arquivo não importa."""
    linhas = [(c, *tabela[c]) for c in sorted(tabela)]
    return json.dumps(linhas, ensure_ascii=False, separators=(",", ":")).encode()


def _versao_atual(con, loja_id) -> int:
    # A aplicada de maior número: qualquer versão nova descarta a retida, então confirmar
    # nunca aplica uma versão mais antiga que a atual.
    return con.execute("SELECT COALESCE(MAX(id), 0) FROM versoes WHERE loja_id = ? AND estado = 'aplicada'",
                       (loja_id,)).fetchone()[0]


def _retida(con, loja_id) -> int | None:
    linha = con.execute("SELECT id FROM versoes WHERE loja_id = ? AND estado = 'retida'", (loja_id,)).fetchone()
    return linha["id"] if linha else None


def _criar_versao(con, loja_id, estado, agora, conteudo, resumo, total, novos, alterados, removidos,
                  recusadas) -> int:
    return con.execute(
        "INSERT INTO versoes (loja_id, estado, criada_em, total, novos, alterados, removidos, recusadas,"
        " hash, tabela) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (loja_id, estado, agora, total, novos, alterados, removidos, recusadas, resumo,
         None if conteudo is None else zlib.compress(conteudo))).lastrowid


def _listar_recusadas(con, loja_id, versao, recusadas, trocar=True):
    """Grava as linhas recusadas na versão: até MAX_RECUSADAS, mas a contagem é de todas. O arquivo
    inteiro troca a lista; as mudanças (`trocar` falso) só acrescentam o que ainda não estava nela,
    porque não trazem o resto do arquivo."""
    guardadas = contadas = 0
    if trocar:
        con.execute("DELETE FROM recusadas WHERE versao = ?", (versao,))
    else:
        linhas = con.execute("SELECT conteudo, motivo FROM recusadas WHERE versao = ?", (versao,)).fetchall()
        anterior = con.execute("SELECT recusadas FROM versoes WHERE loja_id = ? AND id = ?",
                               (loja_id, versao)).fetchone()
        guardadas, contadas = len(linhas), anterior["recusadas"] if anterior else 0
        listadas = {tuple(r) for r in linhas}
        recusadas = [r for r in recusadas if (r.conteudo, r.motivo) not in listadas]
    con.executemany("INSERT INTO recusadas (versao, linha, conteudo, motivo) VALUES (?, ?, ?, ?)",
                    [(versao, r.linha, r.conteudo, r.motivo) for r in recusadas[:MAX_RECUSADAS - guardadas]])
    # Com a lista cheia não dá para saber quais das que ficaram de fora já foram contadas: o `max`
    # não conta de novo um reenvio.
    con.execute("UPDATE versoes SET recusadas = ? WHERE loja_id = ? AND id = ?",
                (max(contadas, guardadas + len(recusadas)), loja_id, versao))


def _registrar_recusa(con, loja_id, recusadas, agora) -> int:
    """Envio que não vira tabela: fica registrado só com as linhas recusadas."""
    linhas = json.dumps([(r.linha, r.conteudo, r.motivo) for r in recusadas])
    resumo = hashlib.sha256(linhas.encode()).hexdigest()
    ultima = con.execute("SELECT id, estado, hash FROM versoes WHERE loja_id = ? ORDER BY id DESC LIMIT 1",
                         (loja_id,)).fetchone()
    if ultima and ultima["estado"] == "recusada" and ultima["hash"] == resumo:
        return ultima["id"]  # reenvio: a resposta se perdeu
    versao = _criar_versao(con, loja_id, "recusada", agora, None, resumo, 0, 0, 0, 0, len(recusadas))
    _listar_recusadas(con, loja_id, versao, recusadas)
    # A poda normal só roda quando algo é aplicado: um arquivo quebrado não pode encher o disco.
    antigas = "SELECT id FROM versoes WHERE loja_id = ? AND estado = 'recusada' ORDER BY id DESC LIMIT -1 OFFSET ?"
    args = (loja_id, VERSOES_GUARDADAS)
    con.execute(f"DELETE FROM recusadas WHERE versao IN ({antigas})", args)
    con.execute(f"DELETE FROM versoes WHERE id IN ({antigas})", args)
    return versao


def _tabela_guardada(con, loja_id, versao, estado) -> dict:
    linha = con.execute("SELECT tabela FROM versoes WHERE loja_id = ? AND id = ? AND estado = ?",
                        (loja_id, versao, estado)).fetchone()
    if linha is None:
        raise VersaoInvalida(f"A versão {versao} não pode ser usada nesta loja.")
    return {r[0]: tuple(r[1:]) for r in json.loads(zlib.decompress(linha["tabela"]))}


def _descartar_retida(con, loja_id):
    con.execute("UPDATE versoes SET estado = 'descartada', tabela = NULL WHERE loja_id = ? AND estado = 'retida'",
                (loja_id,))

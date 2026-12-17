"""Clientes, lojas, usuários e credenciais (controle.db).

É a fronteira de segurança do TCloud: o cliente e a loja de cada pedido saem da credencial
resolvida aqui. O painel e a API são processos separados e abrem o mesmo banco. Senhas e
tokens ficam só como hash.
"""
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass

from werkzeug.security import check_password_hash, generate_password_hash

VALIDADE_CONVITE = 48 * 3600
VALIDADE_SESSAO = 10 * 60
# Conferido quando o e-mail não existe, para o tempo de resposta não revelar quem tem cadastro.
_HASH_FALSO = generate_password_hash(secrets.token_urlsafe(16))

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY, nome TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1, criado_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS lojas (
    id INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes(id), nome TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1, horas_sem_atualizar INTEGER NOT NULL DEFAULT 24, criado_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes(id), email TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL, senha_hash TEXT, criado_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS convites (
    token_hash TEXT PRIMARY KEY, usuario_id INTEGER NOT NULL REFERENCES usuarios(id), expira_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessoes (
    token_hash TEXT PRIMARY KEY, usuario_id INTEGER NOT NULL REFERENCES usuarios(id), expira_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS programas (
    id INTEGER PRIMARY KEY, loja_id INTEGER NOT NULL REFERENCES lojas(id), token_hash TEXT NOT NULL UNIQUE,
    maquina TEXT, versao TEXT, arquivo_modificado_em REAL, erro TEXT, ultimo_sinal REAL,
    revogado INTEGER NOT NULL DEFAULT 0, criado_em REAL NOT NULL);
CREATE TABLE IF NOT EXISTS terminais (
    id INTEGER PRIMARY KEY, loja_id INTEGER NOT NULL REFERENCES lojas(id), token_hash TEXT NOT NULL UNIQUE,
    revogado INTEGER NOT NULL DEFAULT 0, criado_em REAL NOT NULL);
"""


class ErroSenha(Exception):
    """Link de senha que não vale ou senha fraca; a mensagem pode ir para a tela."""


@dataclass(frozen=True)
class Acesso:
    id: int
    cliente_id: int
    loja_id: int
    bloqueado: bool


def _hash(segredo) -> str:
    return hashlib.sha256(str(segredo or "").encode()).hexdigest()


def _agora(agora):
    return time.time() if agora is None else agora


def _nome(nome) -> str:
    nome = (nome or "").strip()
    if not nome:
        raise ValueError("Informe o nome.")
    return nome


def _email(email) -> str:
    return str(email or "").strip().lower()


def _validar_senha_nova(senha, email):
    """Cópia da regra do app.py: 10+ caracteres, com letra e número, sem o nome do e-mail."""
    senha = senha or ""
    if len(senha) < 10:
        return "A senha precisa ter pelo menos 10 caracteres."
    if not re.search(r"[A-Za-z]", senha) or not re.search(r"\d", senha):
        return "A senha precisa ter letras e números."
    local = (email or "").split("@")[0].lower()
    if local and local in senha.lower():
        return "A senha não pode conter o seu e-mail."
    return None


def _linha(linha, *booleanos) -> dict:
    d = dict(linha)
    for campo in booleanos:
        d[campo] = bool(d[campo])
    return d


def _usuario(linha) -> dict:
    return {campo: linha[campo] for campo in ("id", "cliente_id", "email", "nome")}


class Controle:
    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.caminho = os.path.join(data_dir, "controle.db")
        self._preparar()

    def _preparar(self):
        # Painel e API podem criar o banco ao mesmo tempo, e o SQLite não respeita o
        # busy_timeout na troca para WAL: insiste pelo mesmo prazo.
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
        """Uma conexão por operação, sempre fechada. Com `escrever`, tudo é uma transação só,
        com a trava tomada no começo; uma exceção no meio descarta tudo."""
        con = sqlite3.connect(self.caminho, timeout=30, isolation_level=None)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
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

    def _gravar(self, sql, *args) -> int:
        with self._conectar(escrever=True) as con:
            return con.execute(sql, args).lastrowid

    # Clientes e lojas

    def criar_cliente(self, nome: str) -> int:
        return self._gravar("INSERT INTO clientes (nome, criado_em) VALUES (?, ?)", _nome(nome), time.time())

    def clientes(self) -> list[dict]:
        return [_linha(r, "ativo") for r in self._ler("SELECT * FROM clientes ORDER BY id")]

    def definir_cliente_ativo(self, cliente_id: int, ativo: bool):
        self._gravar("UPDATE clientes SET ativo = ? WHERE id = ?", bool(ativo), cliente_id)

    def criar_loja(self, cliente_id: int, nome: str) -> int:
        return self._gravar("INSERT INTO lojas (cliente_id, nome, criado_em) VALUES (?, ?, ?)",
                            cliente_id, _nome(nome), time.time())

    def lojas(self, cliente_id: int) -> list[dict]:
        return [_linha(r, "ativo") for r in self._ler("SELECT * FROM lojas WHERE cliente_id = ? ORDER BY id",
                                                       cliente_id)]

    def loja(self, loja_id: int) -> dict | None:
        linhas = self._ler("SELECT * FROM lojas WHERE id = ?", loja_id)
        return _linha(linhas[0], "ativo") if linhas else None

    def atualizar_loja(self, loja_id: int, nome=None, ativo=None, horas_sem_atualizar=None):
        """Só muda o que for passado (None deixa como está)."""
        self._gravar(
            "UPDATE lojas SET nome = COALESCE(?, nome), ativo = COALESCE(?, ativo),"
            " horas_sem_atualizar = COALESCE(?, horas_sem_atualizar) WHERE id = ?",
            None if nome is None else _nome(nome), None if ativo is None else bool(ativo),
            horas_sem_atualizar, loja_id)

    # Usuários do cliente, senha e sessão de instalação

    def criar_usuario(self, cliente_id: int, email: str, nome: str) -> int:
        email, nome = _email(email), _nome(nome)
        if not email:
            raise ValueError("Informe o e-mail.")
        try:
            return self._gravar("INSERT INTO usuarios (cliente_id, email, nome, criado_em) VALUES (?, ?, ?, ?)",
                                cliente_id, email, nome, time.time())
        except sqlite3.IntegrityError as erro:
            if "UNIQUE" not in str(erro):
                raise
            raise ValueError("Já existe um usuário com este e-mail.") from None

    def usuarios(self, cliente_id: int) -> list[dict]:
        linhas = self._ler(
            "SELECT id, cliente_id, email, nome, criado_em, senha_hash IS NOT NULL AS tem_senha"
            " FROM usuarios WHERE cliente_id = ? ORDER BY id", cliente_id)
        return [_linha(r, "tem_senha") for r in linhas]

    def criar_convite(self, usuario_id: int, agora=None) -> str:
        token = secrets.token_urlsafe(32)
        with self._conectar(escrever=True) as con:
            con.execute("DELETE FROM convites WHERE usuario_id = ?", (usuario_id,))
            con.execute("INSERT INTO convites (token_hash, usuario_id, expira_em) VALUES (?, ?, ?)",
                        (_hash(token), usuario_id, _agora(agora) + VALIDADE_CONVITE))
        return token

    def definir_senha(self, token: str, senha: str, agora=None):
        with self._conectar(escrever=True) as con:
            convite = con.execute(
                "SELECT u.id, u.email, c.expira_em FROM convites c JOIN usuarios u ON u.id = c.usuario_id"
                " WHERE c.token_hash = ?", (_hash(token),)).fetchone()
            if convite is None or _agora(agora) > convite["expira_em"]:
                raise ErroSenha("Link inválido ou vencido. Peça um novo.")
            problema = _validar_senha_nova(senha, convite["email"])
            if problema:
                raise ErroSenha(problema)  # o link continua valendo
            con.execute("UPDATE usuarios SET senha_hash = ? WHERE id = ?",
                        (generate_password_hash(senha), convite["id"]))
            con.execute("DELETE FROM convites WHERE usuario_id = ?", (convite["id"],))
            con.execute("DELETE FROM sessoes WHERE usuario_id = ?", (convite["id"],))

    def desativar_usuario(self, usuario_id: int) -> bool:
        """Apaga a senha, os links de senha e as entradas abertas; um link novo reativa. Os programas
        já ativados seguem valendo (são revogados à parte). Falso se o usuário não existe."""
        with self._conectar(escrever=True) as con:
            existe = con.execute("UPDATE usuarios SET senha_hash = NULL WHERE id = ?", (usuario_id,)).rowcount
            con.execute("DELETE FROM convites WHERE usuario_id = ?", (usuario_id,))
            con.execute("DELETE FROM sessoes WHERE usuario_id = ?", (usuario_id,))
        return bool(existe)

    def autenticar(self, email: str, senha: str) -> dict | None:
        """Não olha se o cliente está bloqueado: isso é decisão de quem chama."""
        linhas = self._ler("SELECT * FROM usuarios WHERE email = ?", _email(email))
        guardado = linhas[0]["senha_hash"] if linhas else None
        confere = check_password_hash(guardado or _HASH_FALSO, str(senha or ""))
        return _usuario(linhas[0]) if guardado and confere else None

    def criar_sessao(self, usuario_id: int, agora=None) -> str:
        token = secrets.token_urlsafe(32)
        self._gravar("INSERT INTO sessoes (token_hash, usuario_id, expira_em) VALUES (?, ?, ?)",
                     _hash(token), usuario_id, _agora(agora) + VALIDADE_SESSAO)
        return token

    def consumir_sessao(self, token: str, agora=None) -> dict | None:
        with self._conectar(escrever=True) as con:
            linha = con.execute(
                "SELECT u.id, u.cliente_id, u.email, u.nome, s.expira_em FROM sessoes s"
                " JOIN usuarios u ON u.id = s.usuario_id WHERE s.token_hash = ?", (_hash(token),)).fetchone()
            con.execute("DELETE FROM sessoes WHERE token_hash = ?", (_hash(token),))
        if linha is None or _agora(agora) > linha["expira_em"]:
            return None
        return _usuario(linha)

    # Programa da loja

    def criar_programa(self, loja_id: int, maquina: str) -> tuple[int, str]:
        token = secrets.token_urlsafe(32)
        programa_id = self._gravar(
            "INSERT INTO programas (loja_id, token_hash, maquina, criado_em) VALUES (?, ?, ?, ?)",
            loja_id, _hash(token), maquina, time.time())
        return programa_id, token

    def programas(self, loja_id: int) -> list[dict]:
        linhas = self._ler(
            "SELECT id, loja_id, maquina, versao, arquivo_modificado_em, erro, ultimo_sinal, revogado, criado_em"
            " FROM programas WHERE loja_id = ? ORDER BY id", loja_id)
        return [_linha(r, "revogado") for r in linhas]

    def programa_por_token(self, token: str) -> Acesso | None:
        return self._acesso("programas", token)

    def registrar_sinal(self, programa_id: int, versao, arquivo_modificado_em: float | None, erro, agora=None):
        self._gravar(
            "UPDATE programas SET versao = ?, arquivo_modificado_em = ?, erro = ?, ultimo_sinal = ? WHERE id = ?",
            versao, arquivo_modificado_em, erro, _agora(agora), programa_id)

    def revogar_programa(self, programa_id: int):
        self._gravar("UPDATE programas SET revogado = 1 WHERE id = ?", programa_id)

    # Terminais

    def nova_credencial_terminal(self, loja_id: int) -> str:
        """Uma credencial por loja: criar a nova revoga a anterior."""
        credencial = secrets.token_urlsafe(32)
        with self._conectar(escrever=True) as con:
            con.execute("UPDATE terminais SET revogado = 1 WHERE loja_id = ?", (loja_id,))
            con.execute("INSERT INTO terminais (loja_id, token_hash, criado_em) VALUES (?, ?, ?)",
                        (loja_id, _hash(credencial), time.time()))
        return credencial

    def terminal_por_credencial(self, credencial: str) -> Acesso | None:
        return self._acesso("terminais", credencial)

    def _acesso(self, tabela: str, segredo) -> Acesso | None:
        """`tabela` é sempre um nome fixo deste arquivo, nunca texto de fora."""
        linhas = self._ler(
            f"SELECT x.id, l.cliente_id, x.loja_id, l.ativo AND c.ativo AS liberado FROM {tabela} x"
            " JOIN lojas l ON l.id = x.loja_id JOIN clientes c ON c.id = l.cliente_id"
            " WHERE x.token_hash = ? AND x.revogado = 0", _hash(segredo))
        if not linhas:
            return None
        r = linhas[0]
        return Acesso(r["id"], r["cliente_id"], r["loja_id"], not r["liberado"])

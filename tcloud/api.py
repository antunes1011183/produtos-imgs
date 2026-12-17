"""API do TCloud (/tcloud/v1), exposta na internet atrás do Caddy.

Cliente e loja saem sempre da credencial (`g.acesso`), nunca de parâmetro, corpo ou endereço.
Erros saem como {codigo, mensagem}. Senhas, sessões e tokens não vão para log nem mensagem.
"""
import json
import math
import threading
import time
import zlib
from dataclasses import asdict
from datetime import timedelta
from functools import wraps
from types import SimpleNamespace

from flask import Blueprint, Flask, current_app, g, jsonify, render_template_string, request
from flask_jwt_extended import JWTManager, create_access_token
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from . import catalog
from .control import Controle, ErroSenha
from .pricefile import ArquivoGrande
from .prices import BaseDiferente, Precos

LIMITE_CORPO = 50 * 1024 * 1024  # arquivo inteiro, descompactado
LIMITE_MUDANCAS = 10 * 1024 * 1024  # acima disso o programa manda o arquivo inteiro
MAX_MEMBROS = 16  # gzips emendados num corpo só
MARGEM_COMPACTADO = 1024 * 1024  # gzip de dado que não comprime fica um pouco maior que o original
LIMITE_PEQUENO = 64 * 1024  # as demais rotas, inclusive as que não pedem credencial
BLOCO = 64 * 1024
TENTATIVAS_POR_MINUTO = 10
FALHAS_DE_TERMINAL_POR_MINUTO = 30
VALIDADE_IMAGEM = timedelta(hours=1)
MAX_MAQUINA = 100
MAX_VERSAO = 50
MAX_ERRO = 500
ENVIOS_AO_MESMO_TEMPO = 2  # um arquivo grande ocupa centenas de MB enquanto é lido e aplicado

rotas = Blueprint("tcloud_api", __name__)


class Falha(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str, **extra):
        super().__init__(mensagem)
        self.status, self.codigo, self.extra = status, codigo, extra


def _invalido(mensagem: str) -> Falha:
    return Falha(400, "arquivo_invalido", mensagem)


def _grande() -> Falha:
    return Falha(413, "arquivo_grande", "O envio passa do tamanho máximo.")


def _bloqueado() -> Falha:
    return Falha(403, "cliente_bloqueado", "Acesso bloqueado. Fale com a Mupa.")


def _muitas_tentativas() -> Falha:
    return Falha(429, "muitas_tentativas", "Muitas tentativas. Aguarde um minuto.")


class Tentativas:
    """Falhas por IP no último minuto. Fica em memória: a API roda num processo só."""

    def __init__(self, maximo: int, agora):
        self.maximo, self.agora = maximo, agora
        self._marcas: dict[str, list[float]] = {}
        self._trava = threading.Lock()

    def reservar(self, ip: str) -> bool:
        """Conta a tentativa antes de conferir a senha, senão pedidos em paralelo furam o limite."""
        agora = self.agora()
        corte = agora - 60
        with self._trava:
            if len(self._marcas) > 10_000:
                self._marcas = {k: v for k, v in self._marcas.items() if v and v[-1] > corte}
            recentes = [t for t in self._marcas.get(ip, ()) if t > corte]
            self._marcas[ip] = recentes
            if len(recentes) >= self.maximo:
                return False
            recentes.append(agora)
            return True

    def devolver(self, ip: str):
        """A tentativa deu certo: não conta."""
        with self._trava:
            if self._marcas.get(ip):
                self._marcas[ip].pop()


def _tcloud() -> SimpleNamespace:
    return current_app.extensions["tcloud"]


# Quem está chamando

def _exigir(rota, busca: str, falhas: str | None = None):
    """`falhas` é o limite por IP das credenciais erradas. Credencial certa passa sempre: os
    terminais de uma loja saem pelo mesmo IP, e um mal configurado não pode parar os outros."""
    @wraps(rota)
    def protegida(*args, **kwargs):
        tipo, _, segredo = request.headers.get("Authorization", "").partition(" ")
        acesso = None
        if tipo.lower() == "bearer":
            acesso = getattr(_tcloud().controle, busca)(segredo.strip())
        if acesso is None:
            if falhas and not getattr(_tcloud(), falhas).reservar(request.remote_addr or "?"):
                raise _muitas_tentativas()
            raise Falha(401, "nao_autorizado", "Credencial inválida.")
        if acesso.bloqueado:
            raise _bloqueado()
        g.acesso = acesso
        return rota(*args, **kwargs)

    return protegida


def exige_programa(rota):
    return _exigir(rota, "programa_por_token")


def exige_terminal(rota):
    return _exigir(rota, "terminal_por_credencial", falhas="falhas_de_terminal")


# Entrada: nada que venha de fora é usado sem conferir o tipo

def _compactado(limite: int) -> bytes:
    """O corpo como veio. É lido antes de esperar a vaga: um envio lento não segura os outros."""
    if request.headers.get("Content-Encoding", "").strip().lower() != "gzip":
        raise _invalido("Envie o corpo com Content-Encoding: gzip.")
    request.max_content_length = limite + MARGEM_COMPACTADO
    return request.get_data(cache=False)


def _descompactar(compactado: bytes, limite: int) -> bytearray:
    """Descompacta em blocos e para ao passar de `limite`. Os membros do gzip são contados porque um
    membro vazio não produz saída: sem o teto, o limite de tamanho nunca dispararia."""
    entrada = memoryview(compactado)
    dados, lidos = bytearray(), 0
    ruim = _invalido("O gzip está incompleto ou corrompido.")
    try:
        for _ in range(MAX_MEMBROS):
            membro = zlib.decompressobj(wbits=31)  # só gzip, conferindo CRC e tamanho
            while not membro.eof:
                pedaco = membro.unconsumed_tail
                if not pedaco:  # entra aos pedaços: o zlib copia o que sobra a cada chamada
                    pedaco = entrada[lidos:lidos + BLOCO]
                    lidos += len(pedaco)
                saida = membro.decompress(pedaco, BLOCO)
                dados += saida
                if len(dados) > limite:
                    raise _grande()
                if not (pedaco or saida or membro.eof):
                    raise ruim  # acabou no meio
            lidos -= len(membro.unused_data)
            if lidos == len(entrada):
                return dados
    except zlib.error:
        pass
    raise ruim  # corrompido, com lixo no fim ou com membros demais


def _objeto(dados) -> dict:
    try:
        corpo = json.loads(dados)
    except (ValueError, RecursionError):
        raise _invalido("JSON inválido.") from None
    if not isinstance(corpo, dict):
        raise _invalido("O corpo precisa ser um objeto JSON.")
    return corpo


def _eh_texto(valor) -> bool:
    if not isinstance(valor, str):
        return False
    try:
        valor.encode()  # "\ud800" é JSON válido, mas não dá para gravar nem conferir
    except UnicodeEncodeError:
        return False
    return True


def _texto(corpo: dict, campo: str) -> str:
    valor = corpo.get(campo)
    if not _eh_texto(valor):
        raise _invalido(f"O campo {campo} precisa ser um texto.")
    return valor


def _texto_opcional(corpo: dict, campo: str, maximo: int) -> str | None:
    return None if corpo.get(campo) is None else _texto(corpo, campo)[:maximo]


def _textos(corpo: dict, campo: str) -> list[str]:
    valor = corpo.get(campo)
    if not isinstance(valor, list) or not all(map(_eh_texto, valor)):
        raise _invalido(f"O campo {campo} precisa ser uma lista de textos.")
    return valor


def _momento_opcional(corpo: dict, campo: str) -> float | None:
    valor = corpo.get(campo)
    if valor is None:
        return None
    try:
        if type(valor) in (int, float) and math.isfinite(valor):
            return float(valor)
    except OverflowError:  # inteiro grande demais
        pass
    raise _invalido(f"O campo {campo} precisa ser um número.")


# Instalação do programa da loja

def _cliente_liberado(cliente_id: int) -> dict:
    cliente = next(c for c in _tcloud().controle.clientes() if c["id"] == cliente_id)
    if not cliente["ativo"]:
        raise _bloqueado()
    return cliente


@rotas.route("/saude")
def saude():
    return jsonify(ok=True)


@rotas.route("/agente/entrar", methods=["POST"])
def entrar():
    corpo = _objeto(request.get_data())
    email, senha = _texto(corpo, "email"), _texto(corpo, "senha")
    tcloud, ip = _tcloud(), request.remote_addr or "?"
    if not tcloud.tentativas.reservar(ip):
        raise _muitas_tentativas()
    usuario = tcloud.controle.autenticar(email, senha)
    if usuario is None:
        raise Falha(401, "nao_autorizado", "E-mail ou senha inválidos.")
    tcloud.tentativas.devolver(ip)
    cliente = _cliente_liberado(usuario["cliente_id"])
    return jsonify(
        sessao=tcloud.controle.criar_sessao(usuario["id"], agora=tcloud.agora()),
        cliente={"id": cliente["id"], "nome": cliente["nome"]},
        lojas=[{"id": loja["id"], "nome": loja["nome"]} for loja in tcloud.controle.lojas(cliente["id"])])


@rotas.route("/agente/ativar", methods=["POST"])
def ativar():
    corpo = _objeto(request.get_data())
    sessao, maquina = _texto(corpo, "sessao"), _texto(corpo, "maquina")[:MAX_MAQUINA]
    loja_id = corpo.get("loja_id")
    if type(loja_id) is not int or not 0 < loja_id < 2**63:
        raise _invalido("O campo loja_id precisa ser um número inteiro.")
    controle = _tcloud().controle
    usuario = controle.consumir_sessao(sessao, agora=_tcloud().agora())
    if usuario is None:
        raise Falha(401, "nao_autorizado", "A entrada venceu. Entre de novo.")
    cliente = _cliente_liberado(usuario["cliente_id"])
    loja = controle.loja(loja_id)
    # A mesma resposta para loja de outro e loja que não existe: não revela quais existem.
    if loja is None or loja["cliente_id"] != cliente["id"]:
        raise Falha(403, "nao_autorizado", "Esta loja não é da sua conta.")
    if not loja["ativo"]:
        raise _bloqueado()
    _, token = controle.criar_programa(loja_id, maquina)
    return jsonify(token=token, loja={"id": loja_id, "nome": loja["nome"]})


# Programa da loja

def _precos() -> Precos:
    return Precos(_tcloud().data_dir, g.acesso.cliente_id)


def _resultado(r):
    return jsonify(asdict(r)), 422 if r.estado == "recusada" else 200


@rotas.route("/agente/tabela", methods=["PUT"])
@exige_programa
def tabela():
    compactado = _compactado(LIMITE_CORPO)
    with _tcloud().vagas_de_envio:
        r = _precos().aplicar_arquivo(g.acesso.loja_id, _descompactar(compactado, LIMITE_CORPO),
                                      agora=_tcloud().agora())
    return _resultado(r)


@rotas.route("/agente/mudancas", methods=["POST"])
@exige_programa
def mudancas():
    compactado = _compactado(LIMITE_MUDANCAS)
    with _tcloud().vagas_de_envio:
        corpo = _objeto(_descompactar(compactado, LIMITE_MUDANCAS))
        base = corpo.get("base")
        if type(base) is not int:
            raise _invalido("O campo base precisa ser um número inteiro.")
        linhas, removidos = _textos(corpo, "linhas"), _textos(corpo, "removidos")
        try:
            r = _precos().aplicar_mudancas(g.acesso.loja_id, base, linhas, removidos, agora=_tcloud().agora())
        except BaseDiferente as erro:
            raise Falha(409, "base_diferente", "Envie o arquivo inteiro.",
                        versao_atual=erro.versao_atual) from None
    return _resultado(r)


@rotas.route("/agente/sinal", methods=["POST"])
@exige_programa
def sinal():
    corpo = _objeto(request.get_data())
    versao = _texto_opcional(corpo, "versao_programa", MAX_VERSAO)
    modificado = _momento_opcional(corpo, "arquivo_modificado_em")
    erro = _texto_opcional(corpo, "erro", MAX_ERRO)
    _tcloud().controle.registrar_sinal(g.acesso.id, versao, modificado, erro, agora=_tcloud().agora())
    precos = _precos()
    return jsonify(versao_atual=precos.versao_atual(g.acesso.loja_id), retida=precos.retida(g.acesso.loja_id))


# Terminal de preço

@rotas.route("/preco/<codigo>")
@exige_terminal
def preco(codigo):
    tcloud, loja_id = _tcloud(), g.acesso.loja_id
    produto = _precos().consultar(loja_id, codigo)
    if produto is None:
        return jsonify(encontrado=False)
    exibir = produto["preco"] > 1  # R$ 0,01 ou zero: o produto existe, o preço não vai para a tela
    # Pelo código do ERP, não pelo digitado: "00000017" é um EAN válido, o interno "17" não.
    foto, arte = catalog.imagens(tcloud.base_dir, produto["codigo"], request.args.get("orientacao"))
    token = None
    if foto or arte:  # o mesmo token de terminal que o Mupa Brain já aceita nas imagens
        token = create_access_token(identity=f"tcloud-loja-{loja_id}", additional_claims={"tipo": "terminal"},
                                    expires_delta=VALIDADE_IMAGEM)

    def reais(centavos):  # um centavo é marcação em qualquer dos três preços
        return centavos / 100 if exibir and centavos is not None and centavos > 1 else None

    def url(caminho):
        return f"{tcloud.imagens_base}/{caminho}?token={token}" if caminho else None

    return jsonify(
        encontrado=True, codigo=produto["codigo"], descricao=produto["descricao"],
        preco=reais(produto["preco"]), preco_promocional=reais(produto["promo"]),
        preco_clube=reais(produto["clube"]), exibir_preco=exibir, foto_url=url(foto), arte_url=url(arte),
        atualizado_em=produto["atualizado_em"])


# Senha do usuário do cliente: fica aqui para só trafegar em HTTPS

_PAGINA_SENHA = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Definir senha — Mupa TCloud</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:1rem;
         background:#0b1220; color:#e5e7eb; font-family:system-ui, "Segoe UI", sans-serif; }
  main { width:100%; max-width:400px; background:#131b2e; border:1px solid #243049; border-radius:14px; padding:1.6rem; }
  h1 { font-size:1.3rem; margin:0 0 .6rem; }
  p { color:#9aa6bd; line-height:1.5; }
  label { display:block; margin:.8rem 0 .3rem; color:#9aa6bd; font-size:.85rem; }
  input, button { box-sizing:border-box; width:100%; padding:.7rem; border-radius:8px; font-size:1rem; }
  input { border:1px solid #243049; background:#0e1628; color:#e5e7eb; }
  button { margin-top:1.1rem; border:0; background:#6366f1; color:#fff; font-weight:600; cursor:pointer; }
  .erro { color:#f87171; }
</style>
</head>
<body>
<main>
{% if salva %}
  <h1>Senha definida</h1>
  <p>Entre no Mupa TCServer com o seu e-mail e essa senha.</p>
{% elif token %}
  <h1>Definir sua senha</h1>
  <p>Pelo menos 10 caracteres, com letras e números, sem o seu e-mail.</p>
  {% if erro %}<p class="erro" role="alert">{{ erro }}</p>{% endif %}
  <form method="post" action="definir-senha">
    <input type="hidden" name="token" value="{{ token }}">
    <label for="senha">Nova senha</label>
    <input type="password" id="senha" name="senha" autocomplete="new-password" required minlength="10">
    <label for="senha2">Repita a senha</label>
    <input type="password" id="senha2" name="senha2" autocomplete="new-password" required minlength="10">
    <button type="submit">Salvar senha</button>
  </form>
{% else %}
  <h1>Link inválido</h1>
  <p>Peça um novo link à Mupa.</p>
{% endif %}
</main>
</body>
</html>
"""


@rotas.route("/definir-senha", methods=["GET", "POST"])
def definir_senha():
    if request.method == "GET":
        return render_template_string(_PAGINA_SENHA, token=request.args.get("token", ""))
    token, senha = request.form.get("token", ""), request.form.get("senha", "")
    if senha != request.form.get("senha2", ""):
        erro = "As senhas não são iguais."
    else:
        try:
            _tcloud().controle.definir_senha(token, senha, agora=_tcloud().agora())
            return render_template_string(_PAGINA_SENHA, salva=True)
        except ErroSenha as recusa:
            erro = str(recusa)
    return render_template_string(_PAGINA_SENHA, token=token, erro=erro), 400


# Aplicação

def _responder_falha(falha: Falha):
    return jsonify(codigo=falha.codigo, mensagem=str(falha), **falha.extra), falha.status


def _cabecalhos(resposta):
    # Há token e sessão nas respostas e no endereço do link de senha.
    resposta.headers["Cache-Control"] = "no-store"
    resposta.headers["Referrer-Policy"] = "no-referrer"
    resposta.headers["X-Frame-Options"] = "DENY"
    return resposta


def create_app(data_dir: str, base_dir: str, jwt_secret: str, imagens_base: str, agora=time.time) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["JWT_SECRET_KEY"] = jwt_secret
    app.config["MAX_CONTENT_LENGTH"] = LIMITE_PEQUENO
    JWTManager(app)
    # Atrás do Caddy todo acesso chega de 127.0.0.1: o IP real é o último do X-Forwarded-For.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    app.extensions["tcloud"] = SimpleNamespace(
        controle=Controle(data_dir), data_dir=data_dir, base_dir=base_dir, imagens_base=imagens_base,
        agora=agora, vagas_de_envio=threading.BoundedSemaphore(ENVIOS_AO_MESMO_TEMPO),
        tentativas=Tentativas(TENTATIVAS_POR_MINUTO, agora),
        falhas_de_terminal=Tentativas(FALHAS_DE_TERMINAL_POR_MINUTO, agora))
    app.register_blueprint(rotas, url_prefix="/tcloud/v1")
    app.register_error_handler(Falha, _responder_falha)
    for grande_demais in (RequestEntityTooLarge, ArquivoGrande):
        app.register_error_handler(grande_demais, lambda _: _responder_falha(_grande()))
    app.after_request(_cabecalhos)
    return app

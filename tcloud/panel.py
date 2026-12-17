"""Rotas do painel do TCloud (/admin/tcloud), registradas no Mupa Brain.

Toda rota leva `@jwt_required()` logo abaixo do `route` (a auditoria de rotas confere). Quem vê o
painel vê todos os clientes. Erros saem como {message}, o campo que a tela do painel mostra. Os textos
que vêm do computador da loja (máquina, versão do programa, erro) saem só como dados.
"""
import os
import sqlite3
import time

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from . import alerts
from .control import VALIDADE_CONVITE, Controle
from .prices import MAX_RECUSADAS, Precos, VersaoInvalida

MAX_HORAS_SEM_ATUALIZAR = 720


class Falha(Exception):
    def __init__(self, status: int, mensagem: str):
        super().__init__(mensagem)
        self.status = status


# Entrada

def _corpo() -> dict:
    try:
        corpo = request.get_json(silent=True)
    except RecursionError:  # JSON aninhado demais: o `silent` não cobre
        corpo = None
    if not isinstance(corpo, dict):
        raise Falha(400, "O corpo precisa ser um objeto JSON.")
    return corpo


def _obrigatorio(corpo: dict, campo: str, rotulo: str) -> str:
    valor = corpo.get(campo)
    if isinstance(valor, str):
        try:
            valor.encode()  # "\ud800" é JSON válido, mas não dá para gravar
        except UnicodeEncodeError:
            pass
        else:
            if valor.strip():
                return valor.strip()
    raise Falha(400, f"Informe {rotulo}.")


def _booleano(corpo: dict, campo: str) -> bool:
    """Só booleano de verdade: o banco leria "false" como verdadeiro."""
    valor = corpo.get(campo)
    if type(valor) is not bool:
        raise Falha(400, f"O campo {campo} precisa ser true ou false.")
    return valor


def _horas(corpo: dict) -> int:
    valor = corpo.get("horas_sem_atualizar")
    if type(valor) is not int or not 0 <= valor <= MAX_HORAS_SEM_ATUALIZAR:
        raise Falha(400, f"O prazo de aviso vai de 0 a {MAX_HORAS_SEM_ATUALIZAR} horas.")
    return valor


# Existência

def _cliente(controle: Controle, cliente_id: int) -> dict:
    cliente = next((c for c in controle.clientes() if c["id"] == cliente_id), None)
    if cliente is None:
        raise Falha(404, "Cliente não encontrado.")
    return cliente


def _loja(controle: Controle, loja_id: int) -> dict:
    loja = controle.loja(loja_id)
    if loja is None:
        raise Falha(404, "Loja não encontrada.")
    return loja


# Saída

def _com_avisos(controle: Controle, cliente: dict, loja: dict) -> dict:
    """A loja com `sem_sinal` e `arquivo_parado`, pelas mesmas regras dos avisos por WhatsApp."""
    sinais = alerts.sinais(controle, cliente, loja, time.time())
    return {**loja, "sem_sinal": bool(sinais["sinal"]), "arquivo_parado": bool(sinais["arquivo"])}


def _reais(centavos: int | None) -> float | None:
    return None if centavos is None else centavos / 100


def _sem_foto(base_dir: str, codigos: list[str]) -> int:
    """Produtos sem arquivo de foto. A pasta tem milhares de arquivos: é listada uma vez só."""
    try:
        arquivos = os.listdir(os.path.join(base_dir, "static", "processed_images"))
    except FileNotFoundError:
        arquivos = []
    com_foto = {nome[:-4] for nome in arquivos if nome.endswith(".png")}
    return sum(codigo not in com_foto for codigo in codigos)


def criar_blueprint(data_dir: str, base_dir: str, tcloud_url: str) -> Blueprint:
    """`tcloud_url` é o endereço público da API, onde o cliente define a senha."""
    rotas = Blueprint("tcloud_painel", __name__, url_prefix="/admin/tcloud")

    # O banco é aberto a cada pedido, nunca ao carregar o app: um problema nele não derruba o catálogo.
    def controle_():
        return Controle(data_dir)

    def precos_da_loja(loja_id: int) -> Precos:
        return Precos(data_dir, _loja(controle_(), loja_id)["cliente_id"])

    @rotas.errorhandler(Falha)
    def responder_falha(falha):
        return jsonify(message=str(falha)), falha.status

    @rotas.errorhandler(OverflowError)
    def numero_grande_demais(_):  # id que nem cabe no SQLite
        return jsonify(message="Não encontrado."), 404

    @rotas.errorhandler(VersaoInvalida)
    def versao_invalida(erro):
        return jsonify(message=str(erro)), 404

    @rotas.after_request
    def nao_guardar(resposta):  # há link de senha e credencial nas respostas
        resposta.headers["Cache-Control"] = "no-store"
        return resposta

    # Clientes, lojas e usuários

    @rotas.route("/clientes")
    @jwt_required()
    def listar_clientes():
        controle = controle_()
        return jsonify(clientes=[
            {**c, "lojas": [_com_avisos(controle, c, loja) for loja in controle.lojas(c["id"])],
             "usuarios": controle.usuarios(c["id"])}
            for c in controle.clientes()])

    @rotas.route("/clientes", methods=["POST"])
    @jwt_required()
    def criar_cliente():
        nome = _obrigatorio(_corpo(), "nome", "o nome")
        return jsonify(id=controle_().criar_cliente(nome)), 201

    @rotas.route("/clientes/<int:cliente_id>", methods=["PATCH"])
    @jwt_required()
    def alterar_cliente(cliente_id):
        controle = controle_()
        _cliente(controle, cliente_id)
        controle.definir_cliente_ativo(cliente_id, _booleano(_corpo(), "ativo"))
        return jsonify(ok=True)

    @rotas.route("/clientes/<int:cliente_id>/lojas", methods=["POST"])
    @jwt_required()
    def criar_loja(cliente_id):
        controle = controle_()
        _cliente(controle, cliente_id)
        nome = _obrigatorio(_corpo(), "nome", "o nome")
        return jsonify(id=controle.criar_loja(cliente_id, nome)), 201

    @rotas.route("/lojas/<int:loja_id>", methods=["PATCH"])
    @jwt_required()
    def alterar_loja(loja_id):
        controle = controle_()
        _loja(controle, loja_id)
        corpo, mudancas = _corpo(), {}
        # Tudo é conferido antes de gravar: um campo errado não muda nada.
        if "nome" in corpo:
            mudancas["nome"] = _obrigatorio(corpo, "nome", "o nome")
        if "ativo" in corpo:
            mudancas["ativo"] = _booleano(corpo, "ativo")
        if "horas_sem_atualizar" in corpo:
            mudancas["horas_sem_atualizar"] = _horas(corpo)
        if not mudancas:
            raise Falha(400, "Nada para alterar.")
        controle.atualizar_loja(loja_id, **mudancas)
        return jsonify(ok=True)

    @rotas.route("/clientes/<int:cliente_id>/usuarios", methods=["POST"])
    @jwt_required()
    def criar_usuario(cliente_id):
        controle = controle_()
        _cliente(controle, cliente_id)
        corpo = _corpo()
        email = _obrigatorio(corpo, "email", "o e-mail")
        nome = _obrigatorio(corpo, "nome", "o nome")
        try:
            usuario_id = controle.criar_usuario(cliente_id, email, nome)
        except ValueError as erro:  # nome e e-mail já conferidos: sobra o e-mail repetido
            raise Falha(409, str(erro)) from None
        return jsonify(id=usuario_id), 201

    @rotas.route("/usuarios/<int:usuario_id>/convite", methods=["POST"])
    @jwt_required()
    def convidar(usuario_id):
        try:
            token = controle_().criar_convite(usuario_id)
        except sqlite3.IntegrityError:
            raise Falha(404, "Usuário não encontrado.") from None
        link = f"{tcloud_url.rstrip('/')}/tcloud/v1/definir-senha?token={token}"
        return jsonify(link=link, expira_em_horas=VALIDADE_CONVITE // 3600), 201

    @rotas.route("/usuarios/<int:usuario_id>/desativar", methods=["POST"])
    @jwt_required()
    def desativar_usuario(usuario_id):
        if not controle_().desativar_usuario(usuario_id):
            raise Falha(404, "Usuário não encontrado.")
        return jsonify(ok=True)

    # A loja: programa, tabela e versões

    @rotas.route("/lojas/<int:loja_id>")
    @jwt_required()
    def ver_loja(loja_id):
        controle = controle_()
        loja = _loja(controle, loja_id)
        precos = Precos(data_dir, loja["cliente_id"])
        codigos = precos.codigos(loja_id)
        return jsonify(
            loja=_com_avisos(controle, _cliente(controle, loja["cliente_id"]), loja),
            programas=controle.programas(loja_id), versoes=precos.versoes(loja_id),
            versao_atual=precos.versao_atual(loja_id), retida=precos.retida(loja_id),
            total=len(codigos), sem_foto=_sem_foto(base_dir, codigos))

    @rotas.route("/lojas/<int:loja_id>/versoes/<int:versao>/<any(confirmar, descartar, restaurar):acao>",
                 methods=["POST"])
    @jwt_required()
    def decidir_versao(loja_id, versao, acao):
        precos = precos_da_loja(loja_id)
        getattr(precos, acao)(loja_id, versao)  # recusa versão de outra loja ou em outro estado
        return jsonify(versao_atual=precos.versao_atual(loja_id), retida=precos.retida(loja_id))

    @rotas.route("/lojas/<int:loja_id>/versoes/<int:versao>/recusadas")
    @jwt_required()
    def linhas_recusadas(loja_id, versao):
        precos = precos_da_loja(loja_id)
        # `recusadas` não filtra por loja: confere antes que a versão é desta.
        if versao not in (v["versao"] for v in precos.versoes(loja_id, limite=1000)):
            raise Falha(404, "Versão não encontrada nesta loja.")
        return jsonify(recusadas=precos.recusadas(versao, limite=MAX_RECUSADAS))

    @rotas.route("/lojas/<int:loja_id>/produtos")
    @jwt_required()
    def buscar_produtos(loja_id):
        achados = precos_da_loja(loja_id).buscar(loja_id, request.args.get("q", ""))
        return jsonify(produtos=[
            {"codigo": p["codigo"], "descricao": p["descricao"], "preco": _reais(p["preco"]),
             "preco_promocional": _reais(p["promo"]), "preco_clube": _reais(p["clube"]),
             "atualizado_em": p["atualizado_em"]} for p in achados])

    # Acessos da loja

    @rotas.route("/lojas/<int:loja_id>/credencial-terminal", methods=["POST"])
    @jwt_required()
    def credencial_terminal(loja_id):
        controle = controle_()
        _loja(controle, loja_id)
        return jsonify(credencial=controle.nova_credencial_terminal(loja_id)), 201

    @rotas.route("/programas/<int:programa_id>/revogar", methods=["POST"])
    @jwt_required()
    def revogar_programa(programa_id):
        controle = controle_()
        if not any(p["id"] == programa_id
                   for c in controle.clientes() for loja in controle.lojas(c["id"])
                   for p in controle.programas(loja["id"])):
            raise Falha(404, "Programa não encontrado.")
        controle.revogar_programa(programa_id)
        return jsonify(ok=True)

    return rotas

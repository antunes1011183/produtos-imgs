import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from flask import g

from tcloud import api
from tcloud.control import Controle
from tcloud.prices import Precos, Resultado

RAIZ = Path(__file__).resolve().parents[2]
SEGREDO = "segredo-de-teste-com-mais-de-32-caracteres"
SENHA = "senhaForte123"


def linhas(n, preco="5,49", inicio=1):
    return [f"{i}|Produto {i}|{preco}||" for i in range(inicio, inicio + n)]


def arquivo(itens) -> bytes:
    return "\r\n".join(["codbar|descricao|valor|promo|vclube", *itens]).encode()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.relogio = 1_000_000.0
        self.app = api.create_app(self.d, self.d, SEGREDO, "http://imagens.test", agora=lambda: self.relogio)
        self.http = self.app.test_client()
        self.c = Controle(self.d)
        self.cli_a, self.loja_a, self.email_a = self.cadastrar("Mercado A", "ti@a.com")
        self.cli_b, self.loja_b, self.email_b = self.cadastrar("Mercado B", "ti@b.com")

    def cadastrar(self, nome, email):
        cli = self.c.criar_cliente(nome)
        loja = self.c.criar_loja(cli, f"Centro de {nome}")
        usuario = self.c.criar_usuario(cli, email, "TI")
        self.c.definir_senha(self.c.criar_convite(usuario, agora=self.relogio), SENHA, agora=self.relogio)
        return cli, loja, email

    def precos(self, cliente_id):
        return Precos(self.d, cliente_id)

    # Chamadas

    def post(self, rota, corpo=None, **kw):
        if corpo is not None:
            kw["data"] = corpo if isinstance(corpo, (bytes, str)) else json.dumps(corpo)
            kw.setdefault("content_type", "application/json")
        return self.http.post(f"/tcloud/v1{rota}", **kw)

    def entrar(self, email=None, senha=SENHA, ip="10.0.0.1"):
        return self.post("/agente/entrar", {"email": email or self.email_a, "senha": senha},
                         headers={"X-Forwarded-For": ip})

    def sessao(self, email=None) -> str:
        return self.entrar(email).get_json()["sessao"]

    def token(self, email=None, loja=None) -> str:
        r = self.post("/agente/ativar", {"sessao": self.sessao(email), "loja_id": loja or self.loja_a,
                                         "maquina": "PC-CAIXA"})
        return r.get_json()["token"]

    @staticmethod
    def auth(token):
        return {"Authorization": f"Bearer {token}"}

    def enviar(self, token, dados: bytes, comprimido=None):
        corpo = gzip.compress(dados) if comprimido is None else comprimido
        return self.http.put("/tcloud/v1/agente/tabela", data=corpo,
                             headers={**self.auth(token), "Content-Encoding": "gzip"})

    def mudancas(self, token, corpo, **query):
        dados = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
        return self.http.post("/tcloud/v1/agente/mudancas", data=gzip.compress(dados), query_string=query,
                              headers={**self.auth(token), "Content-Encoding": "gzip"})

    def sinal(self, token, corpo):
        return self.post("/agente/sinal", corpo, headers=self.auth(token))

    def assertErro(self, resposta, status, codigo):
        self.assertEqual(resposta.status_code, status, resposta.get_data(as_text=True))
        corpo = resposta.get_json()
        self.assertEqual(corpo["codigo"], codigo, corpo)
        self.assertTrue(corpo["mensagem"])


class SaudeTest(Base):
    def test_saude(self):
        r = self.http.get("/tcloud/v1/saude")
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True}))

    def test_nao_serve_arquivos(self):
        self.assertEqual({r.endpoint.split(".")[0] for r in self.app.url_map.iter_rules()}, {"tcloud_api"})


class InstalacaoTest(Base):
    def test_instalacao_completa(self):
        cli = self.c.criar_cliente("Mercado Novo")
        loja = self.c.criar_loja(cli, "Matriz")
        usuario = self.c.criar_usuario(cli, "novo@mercado.com", "Ana")
        convite = self.c.criar_convite(usuario, agora=self.relogio)

        pagina = self.http.get(f"/tcloud/v1/definir-senha?token={convite}")
        self.assertEqual(pagina.status_code, 200)
        self.assertIn(f'value="{convite}"', pagina.get_data(as_text=True))
        self.assertEqual(pagina.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(pagina.headers["Cache-Control"], "no-store")
        salvo = self.post("/definir-senha", data={"token": convite, "senha": SENHA, "senha2": SENHA})
        self.assertEqual(salvo.status_code, 200)
        self.assertIn("Senha definida", salvo.get_data(as_text=True))

        entrada = self.entrar("Novo@Mercado.com ").get_json()
        self.assertEqual(entrada["cliente"], {"id": cli, "nome": "Mercado Novo"})
        self.assertEqual(entrada["lojas"], [{"id": loja, "nome": "Matriz"}])
        ativacao = self.post("/agente/ativar", {"sessao": entrada["sessao"], "loja_id": loja, "maquina": "PC-1"})
        self.assertEqual(ativacao.status_code, 200)
        self.assertEqual(ativacao.get_json()["loja"], {"id": loja, "nome": "Matriz"})

        envio = self.enviar(ativacao.get_json()["token"], arquivo(linhas(100)))
        self.assertEqual(envio.status_code, 200)
        r = envio.get_json()
        self.assertEqual((r["estado"], r["total"], r["novos"], r["versao_atual"]),
                         ("aplicada", 100, 100, r["versao"]))
        self.assertEqual(self.precos(cli).consultar(loja, "7")["preco"], 549)
        [programa] = self.c.programas(loja)
        self.assertEqual(programa["maquina"], "PC-1")

    def test_definir_senha_recusa(self):
        usuario = self.c.criar_usuario(self.cli_a, "outra@a.com", "Outra")
        convite = self.c.criar_convite(usuario, agora=self.relogio)

        def salvar(token, senha, senha2=None):
            r = self.post("/definir-senha", data={"token": token, "senha": senha, "senha2": senha2 or senha})
            self.assertEqual(r.status_code, 400)
            return r.get_data(as_text=True)

        self.assertIn("não são iguais", salvar(convite, SENHA, SENHA + "x"))
        fraca = salvar(convite, "curta1")
        self.assertIn("pelo menos 10", fraca)
        self.assertIn(f'value="{convite}"', fraca)  # o link continua valendo: o formulário volta
        self.assertNotIn("curta1", fraca)
        self.assertIn("Link inválido", salvar("nao-existe", SENHA))
        self.assertIn("Link inválido", self.http.get("/tcloud/v1/definir-senha").get_data(as_text=True))
        self.assertNotIn("<script>x", self.http.get("/tcloud/v1/definir-senha?token=<script>x")
                         .get_data(as_text=True))
        self.assertIsNone(self.c.autenticar("outra@a.com", SENHA))

    def test_senha_errada_ou_usuario_desconhecido(self):
        self.assertErro(self.entrar(senha="errada"), 401, "nao_autorizado")
        self.assertErro(self.entrar("ninguem@a.com"), 401, "nao_autorizado")

    def test_sessao_vale_uma_vez_e_vence(self):
        corpo = {"sessao": self.sessao(), "loja_id": self.loja_a, "maquina": "PC"}
        self.assertEqual(self.post("/agente/ativar", corpo).status_code, 200)
        self.assertErro(self.post("/agente/ativar", corpo), 401, "nao_autorizado")
        corpo["sessao"] = self.sessao()
        self.relogio += 601
        self.assertErro(self.post("/agente/ativar", corpo), 401, "nao_autorizado")

    def test_nao_ativa_loja_de_outro_cliente(self):
        for loja in (self.loja_b, 999):
            r = self.post("/agente/ativar", {"sessao": self.sessao(), "loja_id": loja, "maquina": "PC"})
            self.assertErro(r, 403, "nao_autorizado")
        self.assertEqual(self.c.programas(self.loja_b), [])

    def test_maquina_longa_e_cortada(self):
        self.post("/agente/ativar", {"sessao": self.sessao(), "loja_id": self.loja_a, "maquina": "M" * 5000})
        self.assertEqual(len(self.c.programas(self.loja_a)[0]["maquina"]), api.MAX_MAQUINA)


class CredencialTest(Base):
    def chamadas(self, token):
        return (self.enviar(token, arquivo(linhas(1))),
                self.mudancas(token, {"base": 0, "linhas": [], "removidos": []}),
                self.sinal(token, {}))

    def test_sem_token_e_token_revogado(self):
        revogado = self.token()
        self.c.revogar_programa(self.c.programas(self.loja_a)[0]["id"])
        terminal = self.c.nova_credencial_terminal(self.loja_a)
        for token in ("", "inventado", revogado, terminal):
            for r in self.chamadas(token):
                self.assertErro(r, 401, "nao_autorizado")
        for cabecalho in ({}, {"Authorization": self.token()}, {"Authorization": f"Basic {self.token()}"}):
            r = self.post("/agente/sinal", {}, headers=cabecalho)
            self.assertErro(r, 401, "nao_autorizado")
        self.assertEqual(self.precos(self.cli_a).versao_atual(self.loja_a), 0)

    def test_cliente_bloqueado(self):
        token, sessao = self.token(), self.sessao()
        self.c.definir_cliente_ativo(self.cli_a, False)
        for r in self.chamadas(token):
            self.assertErro(r, 403, "cliente_bloqueado")
        self.assertErro(self.entrar(), 403, "cliente_bloqueado")
        self.assertErro(self.entrar(senha="errada"), 401, "nao_autorizado")  # sem senha, não conta nada
        r = self.post("/agente/ativar", {"sessao": sessao, "loja_id": self.loja_a, "maquina": "PC"})
        self.assertErro(r, 403, "cliente_bloqueado")
        self.assertEqual(len(self.c.programas(self.loja_a)), 1)

    def test_loja_desativada(self):
        token = self.token()
        self.c.atualizar_loja(self.loja_a, ativo=False)
        self.assertErro(self.sinal(token, {}), 403, "cliente_bloqueado")
        r = self.post("/agente/ativar", {"sessao": self.sessao(), "loja_id": self.loja_a, "maquina": "PC"})
        self.assertErro(r, 403, "cliente_bloqueado")
        self.assertEqual(len(self.c.programas(self.loja_a)), 1)

    def test_exige_terminal(self):
        self.app.add_url_rule("/so-terminal", "so_terminal",
                              api.exige_terminal(lambda: {"loja": g.acesso.loja_id, "cliente": g.acesso.cliente_id}))

        def chamar(credencial):
            return self.http.get("/so-terminal", headers=self.auth(credencial))

        credencial = self.c.nova_credencial_terminal(self.loja_b)
        self.assertEqual(chamar(credencial).get_json(), {"loja": self.loja_b, "cliente": self.cli_b})
        self.assertErro(chamar(self.token()), 401, "nao_autorizado")  # token do programa não é de terminal
        self.c.definir_cliente_ativo(self.cli_b, False)
        self.assertErro(chamar(credencial), 403, "cliente_bloqueado")
        self.c.definir_cliente_ativo(self.cli_b, True)
        self.c.nova_credencial_terminal(self.loja_b)
        self.assertErro(chamar(credencial), 401, "nao_autorizado")


class TabelaTest(Base):
    def setUp(self):
        super().setUp()
        self.t = self.token()

    def tabela(self):
        p = self.precos(self.cli_a)
        return p.versao_atual(self.loja_a), sorted(p.codigos(self.loja_a))

    def test_reenvio_nao_cria_versao(self):
        primeiro = self.enviar(self.t, arquivo(linhas(10))).get_json()
        segundo = self.enviar(self.t, arquivo(linhas(10)))
        self.assertEqual(segundo.status_code, 200)
        self.assertEqual((segundo.get_json()["estado"], segundo.get_json()["versao"]), ("igual", primeiro["versao"]))
        self.assertEqual(len(self.precos(self.cli_a).versoes(self.loja_a)), 1)

    def test_retida_e_200(self):
        self.enviar(self.t, arquivo(linhas(10)))
        r = self.enviar(self.t, arquivo(linhas(2)))
        self.assertEqual((r.status_code, r.get_json()["estado"]), (200, "retida"))
        self.assertTrue(r.get_json()["motivo"])

    def test_recusada_e_422(self):
        self.enviar(self.t, arquivo(linhas(10)))
        antes = self.tabela()
        r = self.enviar(self.t, b"isto nao e uma tabela\r\noutra linha\r\n")
        self.assertEqual(r.status_code, 422)
        self.assertEqual((r.get_json()["estado"], r.get_json()["versao_atual"]), ("recusada", antes[0]))
        self.assertEqual(self.tabela(), antes)

    def test_gzip_truncado(self):
        self.enviar(self.t, arquivo(linhas(100)))
        antes = self.tabela()
        inteiro = gzip.compress(arquivo(linhas(100, preco="9,99")))
        ruins = [inteiro[:len(inteiro) // 2], inteiro[:-1], inteiro[:5], b"", b"nao e gzip",
                 inteiro + b"lixo", inteiro[:-8] + b"\0" * 8]  # o último tem o CRC errado
        for corpo in ruins:
            with self.subTest(tamanho=len(corpo)):
                self.assertErro(self.enviar(self.t, b"", comprimido=corpo), 400, "arquivo_invalido")
        self.assertEqual(self.tabela(), antes)
        self.assertEqual(self.precos(self.cli_a).consultar(self.loja_a, "1")["preco"], 549)

    def test_sem_content_encoding(self):
        r = self.http.put("/tcloud/v1/agente/tabela", data=arquivo(linhas(3)), headers=self.auth(self.t))
        self.assertErro(r, 400, "arquivo_invalido")

    def test_bomba_gzip(self):
        self.enviar(self.t, arquivo(linhas(10)))
        antes = self.tabela()
        bomba = gzip.compress(b"0" * (50 * 1024 * 1024 + 1))
        self.assertErro(self.enviar(self.t, b"", comprimido=bomba), 413, "arquivo_grande")
        self.assertEqual(self.tabela(), antes)

    def test_limite_exato(self):
        dados = arquivo(linhas(3))
        with mock.patch.object(api, "LIMITE_CORPO", len(dados)):
            self.assertEqual(self.enviar(self.t, dados).status_code, 200)
            self.assertErro(self.enviar(self.t, dados + b"\n"), 413, "arquivo_grande")
            # em dois pedaços gzip, cada um abaixo do limite
            dois = gzip.compress(dados) + gzip.compress(b"\n")
            self.assertErro(self.enviar(self.t, b"", comprimido=dois), 413, "arquivo_grande")

    def test_muitos_membros_gzip(self):
        self.enviar(self.t, arquivo(linhas(10)))
        antes = self.tabela()
        vazio, dados = gzip.compress(b""), arquivo(linhas(10, preco="6,00"))
        ruins = [vazio * 5000, gzip.compress(dados) + vazio * 5000, gzip.compress(dados) + vazio * 16]
        for corpo in ruins:
            with self.subTest(tamanho=len(corpo)):
                self.assertErro(self.enviar(self.t, b"", comprimido=corpo), 400, "arquivo_invalido")
        self.assertEqual(self.tabela(), antes)
        self.assertEqual(self.precos(self.cli_a).consultar(self.loja_a, "1")["preco"], 549)
        # até 16 pedaços vale, e o arquivo partido chega inteiro
        partido = gzip.compress(dados[:40]) + gzip.compress(dados[40:]) + vazio * 14
        r = self.enviar(self.t, b"", comprimido=partido)
        self.assertEqual((r.status_code, r.get_json()["total"]), (200, 10))

    def test_arquivo_com_linhas_demais(self):
        self.enviar(self.t, arquivo(linhas(10)))
        antes = self.tabela()
        self.assertErro(self.enviar(self.t, arquivo(linhas(5)) + b"\n" * 500_001), 413, "arquivo_grande")
        self.assertEqual(self.tabela(), antes)
        self.assertEqual(len(self.precos(self.cli_a).versoes(self.loja_a)), 1)

    def test_arquivo_inteiro_passa_de_10_mb(self):
        r = self.enviar(self.t, arquivo(linhas(10)) + b"\n#" + b"x" * (11 * 1024 * 1024))
        self.assertEqual((r.status_code, r.get_json()["total"]), (200, 10))

    def test_corpo_comprimido_grande_demais(self):
        self.assertErro(self.enviar(self.t, b"", comprimido=b"\0" * (52 * 1024 * 1024)), 413, "arquivo_grande")

    def test_rotas_sem_credencial_recusam_corpo_grande(self):
        r = self.post("/agente/entrar", {"email": "a" * 100_000, "senha": "x"})
        self.assertErro(r, 413, "arquivo_grande")


class MudancasTest(Base):
    def setUp(self):
        super().setUp()
        self.t = self.token()
        self.versao = self.enviar(self.t, arquivo(linhas(10))).get_json()["versao"]

    def test_aplica(self):
        r = self.mudancas(self.t, {"base": self.versao, "linhas": ["1|Produto 1|6,00||"], "removidos": ["2"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.get_json()["estado"], r.get_json()["total"]), ("aplicada", 9))
        self.assertEqual(self.precos(self.cli_a).consultar(self.loja_a, "1")["preco"], 600)

    def test_cliente_nao_escreve_no_outro(self):
        token_b = self.token(self.email_b, self.loja_b)
        self.enviar(token_b, arquivo(linhas(10, preco="1,00")))
        b = self.precos(self.cli_b)
        antes = b.versao_atual(self.loja_b), b.consultar(self.loja_b, "1"), len(b.versoes(self.loja_b))
        r = self.mudancas(self.t, {"base": self.versao, "linhas": ["1|Produto 1|6,00||"], "removidos": [],
                                   "loja_id": self.loja_b, "cliente_id": self.cli_b},
                          loja_id=self.loja_b, cliente_id=self.cli_b)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.precos(self.cli_a).consultar(self.loja_a, "1")["preco"], 600)
        self.assertEqual((b.versao_atual(self.loja_b), b.consultar(self.loja_b, "1"),
                          len(b.versoes(self.loja_b))), antes)
        self.assertEqual(self.precos(self.cli_a).codigos(self.loja_b), [])

    def test_base_diferente(self):
        r = self.mudancas(self.t, {"base": self.versao + 5, "linhas": [], "removidos": ["1"]})
        self.assertErro(r, 409, "base_diferente")
        self.assertEqual(r.get_json()["versao_atual"], self.versao)
        self.assertEqual(len(self.precos(self.cli_a).codigos(self.loja_a)), 10)

    def test_com_versao_retida(self):
        self.assertEqual(self.enviar(self.t, arquivo(linhas(2))).get_json()["estado"], "retida")
        r = self.mudancas(self.t, {"base": self.versao, "linhas": [], "removidos": ["1"]})
        self.assertErro(r, 409, "base_diferente")
        self.assertEqual(r.get_json()["versao_atual"], self.versao)

    def test_recusada_e_422(self):
        r = self.mudancas(self.t, {"base": self.versao, "linhas": [],
                                   "removidos": [str(i) for i in range(1, 11)]})
        self.assertEqual((r.status_code, r.get_json()["estado"]), (422, "recusada"))

    def test_grande_demais(self):
        corpos = [{"base": self.versao, "linhas": ["#" * (10 * 1024 * 1024)], "removidos": ["1"]},
                  {"base": self.versao, "linhas": [""] * 250_000, "removidos": ["1"] * 250_001}]
        for corpo in corpos:
            with self.subTest(linhas=len(corpo["linhas"])):
                self.assertErro(self.mudancas(self.t, corpo), 413, "arquivo_grande")
        p = self.precos(self.cli_a)
        self.assertEqual((p.versao_atual(self.loja_a), len(p.codigos(self.loja_a))), (self.versao, 10))

    def test_entrada_invalida(self):
        bom = {"base": self.versao, "linhas": [], "removidos": []}
        ruins = [
            {**bom, "base": str(self.versao)}, {**bom, "base": True}, {**bom, "base": 1.5},
            {**bom, "linhas": "1|x|2"}, {**bom, "linhas": [1]}, {**bom, "linhas": None},
            {**bom, "linhas": ["\ud800|x|1"]}, {**bom, "removidos": {"1": 1}}, {**bom, "removidos": [None]},
            {"base": self.versao, "linhas": []}, [], 1, None,
            b"nao e json", b"\xff\xfe\x00", b"[" * 100_000, b'{"base": ' + b"1" * 5000 + b"}",
        ]
        for corpo in ruins:
            with self.subTest(corpo=str(corpo)[:60]):
                self.assertErro(self.mudancas(self.t, corpo), 400, "arquivo_invalido")
        r = self.http.post("/tcloud/v1/agente/mudancas", data=gzip.compress(json.dumps(bom).encode())[:-4],
                           headers={**self.auth(self.t), "Content-Encoding": "gzip"})
        self.assertErro(r, 400, "arquivo_invalido")
        self.assertEqual(self.precos(self.cli_a).versao_atual(self.loja_a), self.versao)


class EntradaInvalidaTest(Base):
    def test_entrar_e_ativar(self):
        entrar = {"email": self.email_a, "senha": SENHA}
        ativar = {"sessao": self.sessao(), "loja_id": self.loja_a, "maquina": "PC"}
        ruins = [
            ("/agente/entrar", [{**entrar, "email": 1}, {**entrar, "senha": ["x"]}, {**entrar, "senha": "\ud800"},
                                {"email": self.email_a}, [], "nao e json", ""]),
            ("/agente/ativar", [{**ativar, "sessao": None}, {**ativar, "loja_id": str(self.loja_a)},
                                {**ativar, "loja_id": True}, {**ativar, "loja_id": 10 ** 30},
                                {**ativar, "maquina": 7}, {**ativar, "maquina": "\ud800"}, {}]),
        ]
        for rota, corpos in ruins:
            for corpo in corpos:
                with self.subTest(rota=rota, corpo=str(corpo)[:60]):
                    self.assertErro(self.post(rota, corpo), 400, "arquivo_invalido")
        # entrada malformada não queima a sessão
        self.assertEqual(self.post("/agente/ativar", ativar).status_code, 200)

    def test_sinal(self):
        token = self.token()
        ruins = [{"versao_programa": 1}, {"erro": {}}, {"erro": "\udfff"}, {"arquivo_modificado_em": "ontem"},
                 {"arquivo_modificado_em": True}, '{"arquivo_modificado_em": NaN}',
                 '{"arquivo_modificado_em": Infinity}', '{"arquivo_modificado_em": 1' + "0" * 400 + "}", [], "x"]
        for corpo in ruins:
            with self.subTest(corpo=str(corpo)[:60]):
                self.assertErro(self.sinal(token, corpo), 400, "arquivo_invalido")
        self.assertIsNone(self.c.programas(self.loja_a)[0]["ultimo_sinal"])


class LimiteTest(Base):
    def test_limite_conta_o_ip_real(self):
        for _ in range(10):
            self.assertErro(self.entrar(senha="errada", ip="1.1.1.1"), 401, "nao_autorizado")
        self.assertErro(self.entrar(senha="errada", ip="1.1.1.1"), 429, "muitas_tentativas")
        self.assertErro(self.entrar(ip="1.1.1.1"), 429, "muitas_tentativas")
        # o que o cliente escreve antes do endereço posto pelo Caddy não vale
        self.assertErro(self.entrar(ip="9.9.9.9, 1.1.1.1"), 429, "muitas_tentativas")
        self.assertEqual(self.entrar(ip="2.2.2.2").status_code, 200)
        self.relogio += 61
        self.assertEqual(self.entrar(ip="1.1.1.1").status_code, 200)

    def test_acertos_nao_contam(self):
        for _ in range(12):
            self.assertEqual(self.entrar(ip="3.3.3.3").status_code, 200)


class SinalTest(Base):
    def test_sinal(self):
        token = self.token()
        r = self.sinal(token, {"versao_programa": "1.0.0", "arquivo_modificado_em": 999_000, "erro": None})
        self.assertEqual((r.status_code, r.get_json()), (200, {"versao_atual": 0, "retida": None}))
        [p] = self.c.programas(self.loja_a)
        self.assertEqual((p["versao"], p["arquivo_modificado_em"], p["erro"], p["ultimo_sinal"]),
                         ("1.0.0", 999_000.0, None, self.relogio))

        versao = self.enviar(token, arquivo(linhas(10))).get_json()["versao"]
        retida = self.enviar(token, arquivo(linhas(2))).get_json()["versao"]
        self.relogio += 60
        r = self.sinal(token, {"erro": "E" * 5000, "versao_programa": "V" * 500})
        self.assertEqual(r.get_json(), {"versao_atual": versao, "retida": retida})
        [p] = self.c.programas(self.loja_a)
        self.assertEqual((len(p["erro"]), len(p["versao"]), p["arquivo_modificado_em"], p["ultimo_sinal"]),
                         (api.MAX_ERRO, api.MAX_VERSAO, None, self.relogio))


class ServidorTest(unittest.TestCase):
    """tcloud_server numa cópia do projeto, para não escrever no instance/ de verdade."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        shutil.copy(RAIZ / "tcloud_server.py", self.d)
        shutil.copytree(RAIZ / "tcloud", self.d / "tcloud", ignore=shutil.ignore_patterns("__pycache__"))
        self.chave = self.d / "instance" / "jwt_secret.key"

    def importar(self, **ambiente):
        env = {k: v for k, v in os.environ.items() if k not in ("JWT_SECRET_KEY", "TCLOUD_IMAGENS_BASE")}
        codigo = ("import sys, tcloud_server as s; c = s.app.config;"
                  " sys.stdout.write(c['JWT_SECRET_KEY'] + ' ' + s.app.extensions['tcloud'].imagens_base)")
        return subprocess.run([sys.executable, "-c", codigo], cwd=self.d, env={**env, **ambiente},
                              capture_output=True, text=True, timeout=60)

    def test_sem_segredo_encerra_e_nao_gera(self):
        for conteudo in (None, "curto"):
            if conteudo:
                self.chave.parent.mkdir()
                self.chave.write_text(conteudo)
            r = self.importar(JWT_SECRET_KEY="your-jwt-secret-key")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("JWT_SECRET_KEY", r.stderr)
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.chave.read_text(), "curto")
        self.assertFalse((self.d / "instance" / "tcloud").exists())

    def test_segredo_do_arquivo_ou_do_ambiente(self):
        self.chave.parent.mkdir()
        self.chave.write_text(SEGREDO + "\n")
        r = self.importar(TCLOUD_IMAGENS_BASE="http://imagens.test/")
        self.assertEqual((r.returncode, r.stdout), (0, f"{SEGREDO} http://imagens.test"), r.stderr)
        self.assertTrue((self.d / "instance" / "tcloud" / "controle.db").exists())
        r = self.importar(JWT_SECRET_KEY="do-ambiente")
        self.assertEqual((r.returncode, r.stdout), (0, "do-ambiente "), r.stderr)


class VagasTest(Base):
    """Só dois envios por vez são descompactados e aplicados: cada um pode usar centenas de MB."""

    def pedido(self, caminho, token, corpo, respostas):
        metodo = "PUT" if caminho == "tabela" else "POST"
        r = self.app.test_client().open(f"/tcloud/v1/agente/{caminho}", method=metodo, data=corpo,
                                        headers={**self.auth(token), "Content-Encoding": "gzip"})
        respostas.append(r.status_code)

    def test_o_terceiro_envio_espera(self):
        token = self.token()
        tabela = gzip.compress(arquivo(linhas(1)))
        mudancas = gzip.compress(json.dumps({"base": 0, "linhas": [], "removidos": []}).encode())
        dentro, respostas = [], []
        entrou, liberar = threading.Semaphore(0), threading.Event()

        def lento(*args, **kwargs):
            dentro.append(1)
            entrou.release()
            liberar.wait(20)
            return Resultado("aplicada", 1, 1, 1, 1, 0, 0, 0, None)

        with mock.patch.object(Precos, "aplicar_arquivo", lento), \
                mock.patch.object(Precos, "aplicar_mudancas", lento):
            envios = [threading.Thread(target=self.pedido, args=(caminho, token, corpo, respostas), daemon=True)
                      for caminho, corpo in [("tabela", tabela), ("mudancas", mudancas)] * 2]
            try:
                for envio in envios:
                    envio.start()
                self.assertTrue(entrou.acquire(timeout=10))
                self.assertTrue(entrou.acquire(timeout=10))
                self.assertFalse(entrou.acquire(timeout=1))
                self.assertEqual((len(dentro), respostas), (2, []))
            finally:
                liberar.set()
                for envio in envios:
                    envio.join(20)
        self.assertEqual((len(dentro), respostas), (4, [200] * 4))

    def test_envio_ruim_devolve_a_vaga(self):
        token, respostas = self.token(), []
        for _ in range(3):
            self.pedido("tabela", token, b"nao e gzip", respostas)
        bom = threading.Thread(target=self.pedido, args=("tabela", token, gzip.compress(arquivo(linhas(1))),
                                                         respostas), daemon=True)
        bom.start()
        bom.join(20)
        self.assertEqual(respostas, [400, 400, 400, 200])


if __name__ == "__main__":
    unittest.main()

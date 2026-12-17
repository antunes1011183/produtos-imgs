import os
import re
import tempfile
import time
import unittest

from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

from tcloud import panel
from tcloud.control import Controle, ErroSenha
from tcloud.prices import Precos
from tests.tcloud.test_api_agente import SEGREDO, SENHA, arquivo, linhas

URL = "https://tcloud.teste"
ROTAS = {
    ("GET", "/admin/tcloud/clientes"), ("POST", "/admin/tcloud/clientes"),
    ("PATCH", "/admin/tcloud/clientes/1"),
    ("POST", "/admin/tcloud/clientes/1/lojas"), ("PATCH", "/admin/tcloud/lojas/1"),
    ("POST", "/admin/tcloud/clientes/1/usuarios"), ("POST", "/admin/tcloud/usuarios/1/convite"),
    ("POST", "/admin/tcloud/usuarios/1/desativar"),
    ("GET", "/admin/tcloud/lojas/1"),
    ("POST", "/admin/tcloud/lojas/1/versoes/1/confirmar"),
    ("POST", "/admin/tcloud/lojas/1/versoes/1/descartar"),
    ("POST", "/admin/tcloud/lojas/1/versoes/1/restaurar"),
    ("GET", "/admin/tcloud/lojas/1/versoes/1/recusadas"), ("GET", "/admin/tcloud/lojas/1/produtos"),
    ("POST", "/admin/tcloud/lojas/1/credencial-terminal"), ("POST", "/admin/tcloud/programas/1/revogar"),
}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        self.d = os.path.join(tmp.name, "instance", "tcloud")
        self.app = Flask(__name__)
        self.app.config["JWT_SECRET_KEY"] = SEGREDO
        JWTManager(self.app)
        self.app.register_blueprint(panel.criar_blueprint(self.d, self.base, URL + "/"))
        self.http = self.app.test_client()
        with self.app.app_context():
            self.sessao = {"Authorization": f"Bearer {create_access_token(identity='antunes@mupa.app')}"}
        self.c = Controle(self.d)

    # Chamadas

    def chamar(self, metodo, rota, corpo=None, **kw):
        if corpo is not None:
            kw["json"] = corpo
        return self.http.open(f"/admin/tcloud{rota}", method=metodo, headers=self.sessao, **kw)

    def ok(self, metodo, rota, corpo=None, status=200, **kw):
        r = self.chamar(metodo, rota, corpo, **kw)
        self.assertEqual(r.status_code, status, r.get_data(as_text=True))
        return r.get_json()

    def erro(self, status, metodo, rota, corpo=None, **kw):
        mensagem = self.ok(metodo, rota, corpo, status=status, **kw)["message"]  # a tela mostra `message`
        self.assertTrue(mensagem)
        return mensagem

    # Cenário

    def cliente(self, nome="Mercado A"):
        return self.ok("POST", "/clientes", {"nome": nome}, status=201)["id"]

    def loja_nova(self, cliente_id, nome="Centro"):
        return self.ok("POST", f"/clientes/{cliente_id}/lojas", {"nome": nome}, status=201)["id"]

    def cenario(self):
        cli = self.cliente()
        return cli, self.loja_nova(cli)

    def enviar(self, cliente_id, loja_id, itens):
        return Precos(self.d, cliente_id).aplicar_arquivo(loja_id, arquivo(itens))

    def retida(self, cliente_id, loja_id):
        """Carga de 10 produtos e depois um arquivo com 2: a segunda versão fica retida."""
        primeira = self.enviar(cliente_id, loja_id, linhas(10))
        segunda = self.enviar(cliente_id, loja_id, linhas(2))
        self.assertEqual((primeira.estado, segunda.estado), ("aplicada", "retida"))
        return primeira.versao, segunda.versao

    def ver(self, loja_id):
        return self.ok("GET", f"/lojas/{loja_id}")


class SessaoTest(Base):
    def test_todas_as_rotas_exigem_sessao(self):
        acoes = ("confirmar", "descartar", "restaurar")
        achadas = set()
        for regra in self.app.url_map.iter_rules():
            if not regra.rule.startswith("/admin/tcloud"):
                continue
            for acao in acoes if "acao" in regra.arguments else (None,):
                endereco = re.sub(r"<any\([^>]*>", acao or "", regra.rule)
                endereco = re.sub(r"<[^>]*>", "1", endereco)
                for metodo in regra.methods - {"HEAD", "OPTIONS"}:
                    achadas.add((metodo, endereco))
                    with self.subTest(metodo=metodo, endereco=endereco):
                        r = self.http.open(endereco, method=metodo, json={"nome": "X"})
                        self.assertEqual(r.status_code, 401)
        self.assertEqual(achadas, ROTAS)
        self.assertEqual(self.c.clientes(), [])


class CadastroTest(Base):
    def test_fluxo_cliente_loja_usuario(self):
        cli = self.cliente()
        loja = self.loja_nova(cli)
        usuario = self.ok("POST", f"/clientes/{cli}/usuarios", {"email": "TI@a.com", "nome": "Ana"},
                          status=201)["id"]
        convite = self.ok("POST", f"/usuarios/{usuario}/convite", status=201)
        prefixo = f"{URL}/tcloud/v1/definir-senha?token="
        self.assertTrue(convite["link"].startswith(prefixo), convite)
        self.assertEqual(convite["expira_em_horas"], 48)

        [antes] = self.ok("GET", "/clientes")["clientes"]
        self.assertEqual(set(antes), {"id", "nome", "ativo", "criado_em", "lojas", "usuarios"})
        self.assertEqual((antes["id"], antes["nome"], antes["ativo"]), (cli, "Mercado A", True))
        [l] = antes["lojas"]
        self.assertEqual((l["id"], l["nome"], l["ativo"], l["horas_sem_atualizar"]), (loja, "Centro", True, 24))
        [u] = antes["usuarios"]
        self.assertEqual(set(u), {"id", "cliente_id", "email", "nome", "criado_em", "tem_senha"})
        self.assertEqual((u["id"], u["email"], u["tem_senha"]), (usuario, "ti@a.com", False))

        self.c.definir_senha(convite["link"][len(prefixo):], SENHA)
        resposta = self.chamar("GET", "/clientes")
        self.assertTrue(resposta.get_json()["clientes"][0]["usuarios"][0]["tem_senha"])
        for segredo in ("senha_hash", "token_hash", "scrypt"):
            self.assertNotIn(segredo, resposta.get_data(as_text=True))

    def test_cada_cliente_ve_as_suas_lojas_e_usuarios(self):
        a, b = self.cliente("A"), self.cliente("B")
        self.loja_nova(a, "Loja de A")
        self.ok("POST", f"/clientes/{b}/usuarios", {"email": "ti@b.com", "nome": "Bia"}, status=201)
        primeiro, segundo = self.ok("GET", "/clientes")["clientes"]
        self.assertEqual(([l["nome"] for l in primeiro["lojas"]], primeiro["usuarios"]), (["Loja de A"], []))
        self.assertEqual((segundo["lojas"], [u["nome"] for u in segundo["usuarios"]]), ([], ["Bia"]))

    def test_nomes_e_email_obrigatorios(self):
        cli, loja = self.cenario()
        for rota, corpo in [("/clientes", {}), ("/clientes", {"nome": "  "}), ("/clientes", {"nome": 5}),
                            ("/clientes", {"nome": "\ud800"}),
                            (f"/clientes/{cli}/lojas", {"nome": ""}),
                            (f"/clientes/{cli}/usuarios", {"email": "", "nome": "Ana"}),
                            (f"/clientes/{cli}/usuarios", {"email": "a@a.com", "nome": " "}),
                            (f"/clientes/{cli}/usuarios", {"email": ["a@a.com"], "nome": "Ana"})]:
            with self.subTest(rota=rota, corpo=corpo):
                self.erro(400, "POST", rota, corpo)
        self.erro(400, "PATCH", f"/lojas/{loja}", {"nome": " "})
        self.assertEqual([c["nome"] for c in self.c.clientes()], ["Mercado A"])
        self.assertEqual([l["nome"] for l in self.c.lojas(cli)], ["Centro"])
        self.assertEqual(self.c.usuarios(cli), [])

    def test_corpo_que_nao_e_objeto(self):
        for dados in (b"", b"[1]", b"{", b'"nome"', b"[" * 200_000):
            with self.subTest(dados=dados[:20]):
                self.erro(400, "POST", "/clientes", data=dados, content_type="application/json")
        self.assertEqual(self.c.clientes(), [])

    def test_email_repetido(self):
        a, b = self.cliente("A"), self.cliente("B")
        self.ok("POST", f"/clientes/{a}/usuarios", {"email": "ti@a.com", "nome": "Ana"}, status=201)
        mensagem = self.erro(409, "POST", f"/clientes/{b}/usuarios", {"email": " TI@A.com ", "nome": "Bia"})
        self.assertIn("e-mail", mensagem)

    def test_desativar_usuario(self):
        cli = self.cliente()
        usuario = self.ok("POST", f"/clientes/{cli}/usuarios", {"email": "ti@a.com", "nome": "Ana"},
                          status=201)["id"]
        self.c.definir_senha(self.c.criar_convite(usuario), SENHA)
        sessao = self.c.criar_sessao(usuario)
        link = self.ok("POST", f"/usuarios/{usuario}/convite", status=201)["link"]

        self.assertEqual(self.ok("POST", f"/usuarios/{usuario}/desativar"), {"ok": True})
        self.assertFalse(self.ok("GET", "/clientes")["clientes"][0]["usuarios"][0]["tem_senha"])
        self.assertIsNone(self.c.autenticar("ti@a.com", SENHA))
        self.assertIsNone(self.c.consumir_sessao(sessao))
        with self.assertRaises(ErroSenha):
            self.c.definir_senha(link.split("token=")[1], SENHA)

    def test_bloquear_e_liberar_cliente(self):
        cli, _ = self.cenario()
        for ativo in (False, True):
            self.ok("PATCH", f"/clientes/{cli}", {"ativo": ativo})
            self.assertIs(self.c.clientes()[0]["ativo"], ativo)

    def test_ativo_so_com_booleano(self):
        cli, loja = self.cenario()
        self.ok("PATCH", f"/clientes/{cli}", {"ativo": False})
        for valor in ("true", "false", 1, 0, None):
            with self.subTest(valor=valor):
                self.erro(400, "PATCH", f"/clientes/{cli}", {"ativo": valor})
                self.erro(400, "PATCH", f"/lojas/{loja}", {"ativo": valor})
        self.erro(400, "PATCH", f"/clientes/{cli}", {})
        self.assertFalse(self.c.clientes()[0]["ativo"])
        self.assertTrue(self.c.loja(loja)["ativo"])

    def test_alterar_loja(self):
        _, loja = self.cenario()
        self.ok("PATCH", f"/lojas/{loja}", {"horas_sem_atualizar": 0})
        self.assertEqual(self.c.loja(loja)["horas_sem_atualizar"], 0)
        self.ok("PATCH", f"/lojas/{loja}", {"horas_sem_atualizar": 720, "nome": "Matriz", "ativo": False})
        atual = self.c.loja(loja)
        self.assertEqual((atual["horas_sem_atualizar"], atual["nome"], atual["ativo"]), (720, "Matriz", False))

    def test_prazo_de_aviso_invalido_nao_muda_nada(self):
        _, loja = self.cenario()
        for valor in (-1, 721, 1.5, "24", True, None, 10**30):
            with self.subTest(valor=valor):
                self.erro(400, "PATCH", f"/lojas/{loja}", {"horas_sem_atualizar": valor, "nome": "Outro"})
        self.erro(400, "PATCH", f"/lojas/{loja}", {})
        atual = self.c.loja(loja)
        self.assertEqual((atual["horas_sem_atualizar"], atual["nome"]), (24, "Centro"))

    def test_ids_desconhecidos(self):
        self.cenario()
        for numero in (999, 2**63 - 1, 2**70):
            for metodo, rota, corpo in [
                    ("PATCH", "/clientes/{}", {"ativo": False}),
                    ("POST", "/clientes/{}/lojas", {"nome": "X"}),
                    ("PATCH", "/lojas/{}", {"nome": "X"}),
                    ("POST", "/clientes/{}/usuarios", {"email": "x@x.com", "nome": "X"}),
                    ("POST", "/usuarios/{}/convite", None),
                    ("POST", "/usuarios/{}/desativar", None),
                    ("GET", "/lojas/{}", None),
                    ("POST", "/lojas/{}/versoes/1/confirmar", None),
                    ("GET", "/lojas/{}/versoes/1/recusadas", None),
                    ("GET", "/lojas/{}/produtos?q=1", None),
                    ("POST", "/lojas/{}/credencial-terminal", None),
                    ("POST", "/programas/{}/revogar", None),
                    ("POST", "/lojas/1/versoes/{}/confirmar", None),
                    ("GET", "/lojas/1/versoes/{}/recusadas", None)]:
                with self.subTest(rota=rota.format(numero), metodo=metodo):
                    self.erro(404, metodo, rota.format(numero), corpo)


class DestaqueTest(Base):
    """Sem sinal e arquivo parado nas lojas, pelas mesmas regras dos avisos."""

    HORA = 3600

    def setUp(self):
        super().setUp()
        self.cli, self.loja = self.cenario()

    def programa(self, sinal_ha, arquivo_ha):
        agora = time.time()
        programa, _ = self.c.criar_programa(self.loja, "PC")
        self.c.registrar_sinal(programa, "1.0", agora - arquivo_ha, None, agora=agora - sinal_ha)
        return programa

    def destaques(self):
        [cliente] = self.ok("GET", "/clientes")["clientes"]
        [na_lista] = cliente["lojas"]
        na_loja = self.ver(self.loja)["loja"]
        chaves = ("sem_sinal", "arquivo_parado")
        self.assertEqual([na_lista[c] for c in chaves], [na_loja[c] for c in chaves])
        return tuple(na_loja[c] for c in chaves)

    def test_sem_programa(self):
        self.assertEqual(self.destaques(), (False, False))

    def test_em_dia(self):
        self.programa(sinal_ha=60, arquivo_ha=self.HORA)
        self.assertEqual(self.destaques(), (False, False))

    def test_sem_sinal(self):
        self.programa(sinal_ha=self.HORA, arquivo_ha=30 * self.HORA)
        self.assertEqual(self.destaques(), (True, False))  # calado: não dá para saber do arquivo

    def test_arquivo_parado(self):
        self.programa(sinal_ha=60, arquivo_ha=30 * self.HORA)
        self.assertEqual(self.destaques(), (False, True))
        self.ok("PATCH", f"/lojas/{self.loja}", {"horas_sem_atualizar": 0})
        self.assertEqual(self.destaques(), (False, False))

    def test_bloqueado_nao_destaca(self):
        self.programa(sinal_ha=self.HORA, arquivo_ha=30 * self.HORA)
        self.ok("PATCH", f"/lojas/{self.loja}", {"ativo": False})
        self.assertEqual(self.destaques(), (False, False))
        self.ok("PATCH", f"/lojas/{self.loja}", {"ativo": True})
        self.ok("PATCH", f"/clientes/{self.cli}", {"ativo": False})
        self.assertEqual(self.destaques(), (False, False))


class VersaoTest(Base):
    def test_loja_sem_arquivo(self):
        _, loja = self.cenario()
        r = self.ver(loja)
        self.assertEqual(set(r), {"loja", "programas", "versoes", "versao_atual", "retida", "total", "sem_foto"})
        self.assertEqual((r["loja"]["id"], r["loja"]["nome"]), (loja, "Centro"))
        self.assertEqual((r["programas"], r["versoes"], r["versao_atual"], r["retida"], r["total"], r["sem_foto"]),
                         ([], [], 0, None, 0, 0))

    def test_confirmar_versao_retida(self):
        cli, loja = self.cenario()
        atual, retida = self.retida(cli, loja)
        r = self.ver(loja)
        self.assertEqual((r["versao_atual"], r["retida"], r["total"]), (atual, retida, 10))
        nova = r["versoes"][0]
        self.assertEqual(set(nova), {"versao", "estado", "criada_em", "total", "novos", "alterados",
                                     "removidos", "recusadas"})
        self.assertEqual((nova["versao"], nova["estado"], nova["total"], nova["removidos"]),
                         (retida, "retida", 2, 8))

        r = self.ok("POST", f"/lojas/{loja}/versoes/{retida}/confirmar")
        self.assertEqual((r["versao_atual"], r["retida"]), (retida, None))
        self.assertEqual(self.ver(loja)["total"], 2)
        self.erro(404, "POST", f"/lojas/{loja}/versoes/{retida}/confirmar")  # já aplicada

    def test_descartar_e_restaurar(self):
        cli, loja = self.cenario()
        atual, retida = self.retida(cli, loja)
        self.ok("POST", f"/lojas/{loja}/versoes/{retida}/descartar")
        r = self.ver(loja)
        self.assertEqual((r["versoes"][0]["estado"], r["retida"], r["total"]), ("descartada", None, 10))
        for acao in ("confirmar", "descartar", "restaurar"):
            self.erro(404, "POST", f"/lojas/{loja}/versoes/{retida}/{acao}")

        outra = self.enviar(cli, loja, linhas(11)).versao
        r = self.ok("POST", f"/lojas/{loja}/versoes/{atual}/restaurar")
        self.assertGreater(r["versao_atual"], outra)
        self.assertEqual(self.ver(loja)["total"], 10)

    def test_versao_de_outra_loja_nao_confirma(self):
        cli, loja = self.cenario()
        atual, retida = self.retida(cli, loja)
        outro = self.cliente("B")
        for intrusa in (self.loja_nova(cli, "Filial"), self.loja_nova(outro)):
            for versao in (atual, retida):
                for acao in ("confirmar", "descartar", "restaurar"):
                    with self.subTest(loja=intrusa, versao=versao, acao=acao):
                        self.erro(404, "POST", f"/lojas/{intrusa}/versoes/{versao}/{acao}")
                self.erro(404, "GET", f"/lojas/{intrusa}/versoes/{versao}/recusadas")
        r = self.ver(loja)
        self.assertEqual((r["versao_atual"], r["retida"], r["total"]), (atual, retida, 10))

    def test_linhas_recusadas(self):
        cli, loja = self.cenario()
        envio = self.enviar(cli, loja, ["1|Sem preço|abc||"])
        self.assertEqual(envio.estado, "recusada")
        [linha] = self.ok("GET", f"/lojas/{loja}/versoes/{envio.versao}/recusadas")["recusadas"]
        self.assertEqual(set(linha), {"linha", "conteudo", "motivo"})
        self.assertEqual((linha["linha"], linha["conteudo"]), (2, "1|Sem preço|abc||"))
        for acao in ("confirmar", "restaurar"):
            self.erro(404, "POST", f"/lojas/{loja}/versoes/{envio.versao}/{acao}")
        self.assertEqual(self.ver(loja)["versao_atual"], 0)

    def test_sem_foto(self):
        cli, loja = self.cenario()
        self.enviar(cli, loja, linhas(3))
        self.assertEqual(self.ver(loja)["sem_foto"], 3)  # nem a pasta existe
        pasta = os.path.join(self.base, "static", "processed_images")
        os.makedirs(pasta)
        for nome in ("1.png", "2.txt", "999.png"):
            with open(os.path.join(pasta, nome), "wb") as f:
                f.write(b"x")
        r = self.ver(loja)
        self.assertEqual((r["total"], r["sem_foto"]), (3, 2))

    def test_busca_de_produtos(self):
        cli, loja = self.cenario()
        self.enviar(cli, loja, ["1|Açúcar|10|8,99|0,01", "2|Feijão|5,49||"])
        [p] = self.ok("GET", f"/lojas/{loja}/produtos?q=AÇÚ")["produtos"]
        self.assertEqual(p, {"codigo": "1", "descricao": "Açúcar", "preco": 10, "preco_promocional": 8.99,
                             "preco_clube": 0.01, "atualizado_em": p["atualizado_em"]})
        [p] = self.ok("GET", f"/lojas/{loja}/produtos?q=2")["produtos"]
        self.assertEqual((p["preco"], p["preco_promocional"], p["preco_clube"]), (5.49, None, None))
        for query in ("", "?q=", "?q=%20"):
            self.assertEqual(self.ok("GET", f"/lojas/{loja}/produtos{query}"), {"produtos": []})


class AcessoTest(Base):
    def test_programas_e_revogar(self):
        _, loja = self.cenario()
        programa, token = self.c.criar_programa(loja, "<b>PC</b>")
        # tudo aqui é texto ou número escrito pelo computador da loja
        self.c.registrar_sinal(programa, "<v>", 1e308, "<script>alert(1)</script>", agora=1000.0)

        resposta = self.chamar("GET", f"/lojas/{loja}")
        self.assertEqual(resposta.status_code, 200)
        [p] = resposta.get_json()["programas"]
        self.assertEqual(set(p), {"id", "loja_id", "maquina", "versao", "arquivo_modificado_em", "erro",
                                  "ultimo_sinal", "revogado", "criado_em"})
        self.assertEqual((p["maquina"], p["versao"], p["arquivo_modificado_em"], p["erro"], p["ultimo_sinal"]),
                         ("<b>PC</b>", "<v>", 1e308, "<script>alert(1)</script>", 1000.0))
        self.assertNotIn(token, resposta.get_data(as_text=True))

        self.ok("POST", f"/programas/{programa}/revogar")
        self.assertIsNone(self.c.programa_por_token(token))
        self.assertTrue(self.ver(loja)["programas"][0]["revogado"])

    def test_credencial_do_terminal(self):
        _, loja = self.cenario()
        rota = f"/lojas/{loja}/credencial-terminal"
        primeira = self.ok("POST", rota, status=201)["credencial"]
        self.assertEqual(self.c.terminal_por_credencial(primeira).loja_id, loja)
        resposta = self.chamar("POST", rota)
        self.assertEqual(resposta.headers["Cache-Control"], "no-store")
        segunda = resposta.get_json()["credencial"]
        self.assertIsNone(self.c.terminal_por_credencial(primeira))
        self.assertEqual(self.c.terminal_por_credencial(segunda).loja_id, loja)
        self.assertNotIn(segunda, self.chamar("GET", f"/lojas/{loja}").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()

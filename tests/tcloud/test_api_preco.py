import os
import unittest
from urllib.parse import parse_qs, urlsplit

from flask import Flask
from flask_jwt_extended import JWTManager, decode_token

from tcloud import catalog
from tests.tcloud.test_api_agente import SEGREDO, Base, arquivo

EAN = "7891000100103"


class PrecoBase(Base):
    def setUp(self):
        super().setUp()
        self.carregar(self.cli_a, self.loja_a, [f"{EAN}|Leite Condensado|5,49||"])
        self.credencial = self.c.nova_credencial_terminal(self.loja_a)

    def carregar(self, cliente, loja, itens):
        """Põe `itens` como a tabela da loja; a troca inteira fica retida, então confirma."""
        precos = self.precos(cliente)
        envio = precos.aplicar_arquivo(loja, arquivo(itens), agora=self.relogio)
        if envio.estado == "retida":
            precos.confirmar(loja, envio.versao)
        else:
            self.assertEqual(envio.estado, "aplicada")

    def get(self, codigo, credencial=None, ip="10.0.0.1", **query):
        return self.http.get(f"/tcloud/v1/preco/{codigo}", query_string=query,
                             headers={**self.auth(credencial or self.credencial), "X-Forwarded-For": ip})

    def preco(self, codigo, **kw):
        r = self.get(codigo, **kw)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()


class PrecoTest(PrecoBase):
    def test_preco(self):
        self.assertEqual(self.preco(EAN), {
            "encontrado": True, "codigo": EAN, "descricao": "Leite Condensado", "preco": 5.49,
            "preco_promocional": None, "preco_clube": None, "exibir_preco": True, "foto_url": None,
            "arte_url": None, "atualizado_em": self.relogio})

    def test_promocional_e_clube(self):
        self.carregar(self.cli_a, self.loja_a, [f"{EAN}|Leite Condensado|10|8,99|7,5"])
        r = self.preco(EAN)
        self.assertEqual((r["preco"], r["preco_promocional"], r["preco_clube"]), (10, 8.99, 7.5))

    def test_preco_de_um_centavo_nao_aparece(self):
        self.carregar(self.cli_a, self.loja_a, ["1|Um centavo|0,01|3,00|2,00", "2|Zero|0||", "3|Dois|0,02||"])
        for codigo in ("1", "2"):
            with self.subTest(codigo=codigo):
                r = self.preco(codigo)
                self.assertEqual((r["encontrado"], r["exibir_preco"]), (True, False))
                self.assertEqual((r["preco"], r["preco_promocional"], r["preco_clube"]), (None, None, None))
        r = self.preco("3")
        self.assertEqual((r["preco"], r["exibir_preco"]), (0.02, True))

    def test_promocao_e_clube_de_um_centavo_nao_aparecem(self):
        self.carregar(self.cli_a, self.loja_a, [f"{EAN}|Leite Condensado|5,49|0,01|0,01"])
        r = self.preco(EAN)
        self.assertEqual((r["preco"], r["preco_promocional"], r["preco_clube"], r["exibir_preco"]),
                         (5.49, None, None, True))

    def test_nao_encontrado(self):
        self.assertEqual(self.preco("7891000999999"), {"encontrado": False})
        # loja que nunca mandou arquivo
        credencial = self.c.nova_credencial_terminal(self.loja_b)
        self.assertEqual(self.preco(EAN, credencial=credencial), {"encontrado": False})

    def test_zeros_a_esquerda_devolve_o_codigo_do_erp(self):
        self.carregar(self.cli_a, self.loja_a, ["007|Interno|1,00||"])
        self.assertEqual(self.preco("7")["codigo"], "007")

    def test_cada_credencial_ve_so_a_sua_loja(self):
        outra = self.c.criar_loja(self.cli_a, "Filial")
        self.carregar(self.cli_a, outra, [f"{EAN}|Leite na Filial|6,00||"])
        self.carregar(self.cli_b, self.loja_b, [f"{EAN}|Leite no B|7,00||"])
        credenciais = [self.credencial, self.c.nova_credencial_terminal(outra),
                       self.c.nova_credencial_terminal(self.loja_b)]
        esperado = [("Leite Condensado", 5.49), ("Leite na Filial", 6), ("Leite no B", 7)]
        for credencial, par in zip(credenciais, esperado):
            r = self.preco(EAN, credencial=credencial, loja_id=self.loja_b, cliente_id=self.cli_b)
            self.assertEqual((r["descricao"], r["preco"]), par)


class ImagensTest(PrecoBase):
    def criar(self, caminho):
        destino = os.path.join(self.d, "static", *caminho.split("/"))
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        with open(destino, "wb") as f:
            f.write(b"x")

    def assertImagem(self, url, caminho):
        self.assertIsNotNone(url, caminho)
        self.assertTrue(url.startswith(f"http://imagens.test/static/{caminho}?token="), url)

    def test_foto_so_com_ean_valido(self):
        ruim = "7891000100104"  # dígito verificador errado
        internos = ("0000000000000", "0000000000017", "2000000012346")  # dígito certo, mas não é produto
        self.carregar(self.cli_a, self.loja_a,
                      [f"{EAN}|Leite|5,49||", "123|Interno|1,00||", f"{ruim}|Outro|1,00||",
                       *(f"{codigo}|Interno|1,00||" for codigo in internos)])
        for codigo in (EAN, "123", ruim, *internos):
            self.criar(f"processed_images/{codigo}.png")
            self.criar(f"artes_geradas/{codigo}.webp")
        r = self.preco(EAN)
        self.assertImagem(r["foto_url"], f"processed_images/{EAN}.png")
        self.assertImagem(r["arte_url"], f"artes_geradas/{EAN}.webp")
        for codigo in ("123", ruim, *internos):
            r = self.preco(codigo)
            self.assertEqual((r["foto_url"], r["arte_url"]), (None, None), codigo)

    def test_vale_o_codigo_do_erp_e_nao_o_digitado(self):
        self.criar(f"processed_images/{EAN}.png")
        r = self.preco(f"000000{EAN}")  # zeros demais para ser um EAN, mas acha o produto
        self.assertEqual(r["codigo"], EAN)
        self.assertImagem(r["foto_url"], f"processed_images/{EAN}.png")

    def test_orientacao_da_arte(self):
        self.criar(f"artes_geradas/{EAN}.webp")
        self.assertIsNone(self.preco(EAN, orientacao="vertical")["arte_url"])  # sem cair na horizontal
        self.criar(f"artes_geradas/{EAN}_vertical.webp")
        self.assertImagem(self.preco(EAN, orientacao="vertical")["arte_url"],
                          f"artes_geradas/{EAN}_vertical.webp")
        for query in ({}, {"orientacao": "horizontal"}, {"orientacao": "deitado"}):
            with self.subTest(query=query):
                self.assertImagem(self.preco(EAN, **query)["arte_url"], f"artes_geradas/{EAN}.webp")

    def test_token_da_url_vale_no_mupa_brain(self):
        self.criar(f"processed_images/{EAN}.png")
        url = self.preco(EAN)["foto_url"]
        [token] = parse_qs(urlsplit(url).query)["token"]
        outro = Flask("x")
        outro.config["JWT_SECRET_KEY"] = SEGREDO
        JWTManager(outro)
        with outro.app_context():
            dados = decode_token(token)
        self.assertEqual((dados["tipo"], dados["sub"]), ("terminal", f"tcloud-loja-{self.loja_a}"))
        self.assertEqual(dados["exp"] - dados["iat"], 3600)


class CredencialDoTerminalTest(PrecoBase):
    def test_credencial_invalida(self):
        antiga = self.credencial
        self.credencial = self.c.nova_credencial_terminal(self.loja_a)
        for credencial in (antiga, "inventada", self.token()):  # o token do programa não é de terminal
            self.assertErro(self.get(EAN, credencial=credencial), 401, "nao_autorizado")
        self.assertErro(self.http.get(f"/tcloud/v1/preco/{EAN}"), 401, "nao_autorizado")

    def test_cliente_ou_loja_bloqueados(self):
        self.c.atualizar_loja(self.loja_a, ativo=False)
        self.assertErro(self.get(EAN), 403, "cliente_bloqueado")
        self.c.atualizar_loja(self.loja_a, ativo=True)
        self.c.definir_cliente_ativo(self.cli_a, False)
        self.assertErro(self.get(EAN), 403, "cliente_bloqueado")

    def test_30_falhas_por_minuto_por_ip(self):
        for _ in range(30):
            self.assertErro(self.get(EAN, credencial="errada", ip="1.1.1.1"), 401, "nao_autorizado")
        self.assertErro(self.get(EAN, credencial="errada", ip="1.1.1.1"), 429, "muitas_tentativas")
        self.assertErro(self.get(EAN, credencial="errada", ip="9.9.9.9, 1.1.1.1"), 429, "muitas_tentativas")
        self.assertErro(self.get(EAN, credencial="errada", ip="2.2.2.2"), 401, "nao_autorizado")
        # Os terminais de uma loja saem pelo mesmo IP: um mal configurado não pode parar os outros.
        self.assertTrue(self.preco(EAN, ip="1.1.1.1")["encontrado"])
        self.relogio += 61
        self.assertErro(self.get(EAN, credencial="errada", ip="1.1.1.1"), 401, "nao_autorizado")

    def test_consultas_boas_nao_contam(self):
        for _ in range(35):
            self.preco(EAN, ip="3.3.3.3")
        self.assertErro(self.get(EAN, credencial="errada", ip="3.3.3.3"), 401, "nao_autorizado")


class EanTest(unittest.TestCase):
    def test_validos(self):
        # o último é um EAN-8 completado com zeros até 13
        for codigo in ("96385074", "036000291452", EAN, "4006381333931", "17891000100100", "0000096385074"):
            self.assertTrue(catalog.ean_valido(codigo), codigo)

    def test_zerados_e_de_uso_interno_da_loja(self):
        """O dígito verificador está certo em todos: são códigos que a própria loja cria."""
        for codigo in ("00000000", "0000000000000", "00000000000000", "0000000000017", "0000001234565",
                       "2000000012346", "0200000012342", "0400000012346",  # 13 dígitos
                       "200000012342", "400000012346",  # UPC-A
                       "20001230"):  # EAN-8
            self.assertFalse(catalog.ean_valido(codigo), codigo)

    def test_invalidos(self):
        for codigo in ("", "123", "96385075", "7891000100104", "0000000000000000", "36000291452", "789100010010a",
                       f"{EAN}\n", "../../segredo", "٧٨٩١٠٠٠١٠٠"
                       "١٠٣"):  # o EAN em algarismos arábico-índicos
            self.assertFalse(catalog.ean_valido(codigo), repr(codigo))


if __name__ == "__main__":
    unittest.main()

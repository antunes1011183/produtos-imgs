import os
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from tcloud.pricefile import ArquivoGrande
from tcloud.prices import BaseDiferente, Precos, Resultado, VersaoInvalida

DIA = 86400


def arq(n, preco="1,00", inicio=1):
    return "".join(f"{i}|PRODUTO {i}|{preco}|\n" for i in range(inicio, inicio + n)).encode()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()  # no Windows, falha se sobrar conexão aberta
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.p = Precos(self.d, 1)

    def banco(self, sql):
        con = sqlite3.connect(os.path.join(self.d, "clientes", "1.db"))
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()


class EnvioTest(Base):
    def test_primeira_carga_aplica(self):
        self.assertEqual((self.p.versao_atual(1), self.p.retida(1), self.p.codigos(1)), (0, None, []))
        r = self.p.aplicar_arquivo(1, arq(100), agora=1000)
        self.assertEqual(r, Resultado("aplicada", 1, 1, 100, 100, 0, 0, 0, None))
        self.assertEqual(self.p.versao_atual(1), 1)
        self.assertEqual(self.p.consultar(1, "100"),
                         {"codigo": "100", "descricao": "PRODUTO 100", "preco": 100, "promo": None,
                          "clube": None, "atualizado_em": 1000})

    def test_reenvio_igual_nao_cria_versao(self):
        self.p.aplicar_arquivo(1, arq(100))
        r = self.p.aplicar_arquivo(1, arq(100))
        self.assertEqual((r.estado, r.versao, r.versao_atual, r.total), ("igual", 1, 1, 100))
        self.assertEqual((self.p.versao_atual(1), len(self.p.versoes(1))), (1, 1))

    def test_retem_acima_de_30_por_cento(self):
        self.p.aplicar_arquivo(1, arq(100))
        r = self.p.aplicar_arquivo(1, arq(69))  # 31 removidos
        self.assertEqual((r.estado, r.versao_atual, r.total, r.removidos), ("retida", 1, 69, 31))
        self.assertIn("30%", r.motivo)
        self.assertEqual((self.p.versao_atual(1), self.p.retida(1)), (1, r.versao))
        self.assertIsNotNone(self.p.consultar(1, "100"))
        self.p.confirmar(1, r.versao)
        self.assertIsNone(self.p.consultar(1, "100"))
        self.assertEqual((self.p.versao_atual(1), self.p.retida(1), len(self.p.codigos(1))), (r.versao, None, 69))

    def test_exatamente_30_por_cento_aplica(self):
        self.p.aplicar_arquivo(1, arq(100))
        r = self.p.aplicar_arquivo(1, arq(70))
        self.assertEqual((r.estado, r.removidos, r.motivo), ("aplicada", 30, None))

    def test_preco_alterado_conta_junto_com_removido(self):
        self.p.aplicar_arquivo(1, arq(100))
        r = self.p.aplicar_arquivo(1, arq(31, preco="2,00") + arq(69, inicio=32))
        self.assertEqual((r.estado, r.alterados, r.removidos), ("retida", 31, 0))
        r = self.p.aplicar_arquivo(1, arq(15, preco="2,00") + arq(69, inicio=16))  # 15 alterados + 16 removidos
        self.assertEqual((r.estado, r.alterados, r.removidos), ("retida", 15, 16))

    def test_promo_e_clube_contam_como_preco_alterado(self):
        self.p.aplicar_arquivo(1, b"1|A|5,00|\n2|B|5,00|\n")
        for linhas in (b"1|A|5,00|4,00|\n2|B|5,00|\n", b"1|A|5,00||4,00|\n2|B|5,00|\n"):
            self.assertEqual(self.p.aplicar_arquivo(1, linhas).estado, "retida", linhas)

    def test_so_descricao_nao_retem(self):
        self.p.aplicar_arquivo(1, arq(10))
        r = self.p.aplicar_arquivo(1, arq(10).replace(b"PRODUTO", b"ITEM"))
        self.assertEqual((r.estado, r.alterados, r.versao_atual), ("aplicada", 10, 2))
        self.assertEqual(self.p.consultar(1, "3")["descricao"], "ITEM 3")

    def test_arquivo_sem_produto_valido_e_recusado(self):
        self.p.aplicar_arquivo(1, arq(10))
        for dados in (b"lixo\n", b"", b"1|SEM PRECO|abc|\n"):
            r = self.p.aplicar_arquivo(1, dados)
            self.assertEqual((r.estado, r.versao_atual, r.total), ("recusada", 1, 0), dados)
            self.assertIn("arquivo", r.motivo)
        self.assertEqual((self.p.versao_atual(1), len(self.p.codigos(1))), (1, 10))

    def test_envio_recusado_guarda_as_linhas(self):
        self.p.aplicar_arquivo(1, arq(100))
        retida = self.p.aplicar_arquivo(1, arq(10)).versao
        r = self.p.aplicar_arquivo(1, b"1|SEM PRECO|abc|\n2||1,00|\n")
        linha = self.p.versoes(1)[0]
        self.assertEqual((linha["versao"], linha["estado"], linha["total"], linha["recusadas"]),
                         (r.versao, "recusada", 0, 2))
        self.assertEqual([x["motivo"] for x in self.p.recusadas(r.versao)], ["preço inválido", "sem descrição"])
        self.assertEqual((self.p.versao_atual(1), self.p.retida(1), r.recusadas), (1, retida, 2))
        for decidir in (self.p.confirmar, self.p.descartar, self.p.restaurar):
            with self.assertRaises(VersaoInvalida):
                decidir(1, r.versao)
        self.p.confirmar(1, retida)  # a recusada não atrapalha a que estava esperando
        self.assertEqual(self.p.versao_atual(1), retida)

    def test_primeiro_envio_recusado(self):
        r = self.p.aplicar_arquivo(1, b"1|SEM PRECO|abc|\n")
        self.assertEqual((r.estado, r.versao_atual, self.p.versao_atual(1)), ("recusada", 0, 0))
        self.assertEqual(len(self.p.recusadas(r.versao)), 1)

    def test_reenvio_do_recusado_nao_cria_outra_versao_e_guarda_so_dez(self):
        r = self.p.aplicar_arquivo(1, b"1|A|x|\n")
        self.assertEqual(self.p.aplicar_arquivo(1, b"1|A|x|\n"), r)
        self.assertEqual(len(self.p.versoes(1)), 1)
        versoes = [r.versao] + [self.p.aplicar_arquivo(1, f"{i}|A|x|\n".encode()).versao for i in range(2, 13)]
        self.assertEqual([v["versao"] for v in self.p.versoes(1, limite=100)], versoes[:1:-1])
        self.assertEqual(self.p.recusadas(versoes[0]), [])
        self.assertEqual(self.banco("SELECT COUNT(*) FROM recusadas"), [(10,)])

    def test_envio_igual_troca_a_lista_de_recusadas(self):
        v = self.p.aplicar_arquivo(1, arq(10) + b"90||1,00|\n").versao
        r = self.p.aplicar_arquivo(1, arq(10) + b"91|X|abc|\n92||1,00|\n")
        self.assertEqual((r.estado, r.versao, r.recusadas), ("igual", v, 2))
        self.assertEqual([x["linha"] for x in self.p.recusadas(v)], [11, 12])
        self.assertEqual(self.p.versoes(1)[0]["recusadas"], 2)
        self.p.aplicar_arquivo(1, arq(10))  # o ERP corrigiu
        self.assertEqual((self.p.recusadas(v), self.p.versoes(1)[0]["recusadas"]), ([], 0))

    def test_reenvio_da_retida_troca_a_lista_de_recusadas(self):
        self.p.aplicar_arquivo(1, arq(100))
        v = self.p.aplicar_arquivo(1, arq(10) + b"91|X|abc|\n").versao
        r = self.p.aplicar_arquivo(1, arq(10) + b"92||1,00|\n93||1,00|\n")
        self.assertEqual((r.estado, r.versao, r.recusadas), ("retida", v, 2))
        self.assertEqual([x["conteudo"] for x in self.p.recusadas(v)], ["92||1,00|", "93||1,00|"])
        self.assertEqual(self.p.versoes(1)[0]["recusadas"], 2)

    def test_envio_bom_descarta_a_retida(self):
        self.p.aplicar_arquivo(1, arq(100))
        retida = self.p.aplicar_arquivo(1, arq(10)).versao
        r = self.p.aplicar_arquivo(1, arq(99))
        self.assertEqual((r.estado, self.p.retida(1)), ("aplicada", None))
        self.assertEqual({v["versao"]: v["estado"] for v in self.p.versoes(1)}[retida], "descartada")
        with self.assertRaises(VersaoInvalida):
            self.p.confirmar(1, retida)

    def test_retida_nova_descarta_a_anterior(self):
        self.p.aplicar_arquivo(1, arq(100))
        velha = self.p.aplicar_arquivo(1, arq(10)).versao
        nova = self.p.aplicar_arquivo(1, arq(20)).versao
        self.assertEqual(self.p.retida(1), nova)
        with self.assertRaises(VersaoInvalida):
            self.p.confirmar(1, velha)

    def test_reenvio_da_retida_nao_cria_outra_versao(self):
        """A resposta pode se perder no caminho: o programa manda o mesmo arquivo de novo."""
        self.p.aplicar_arquivo(1, arq(100))
        r = self.p.aplicar_arquivo(1, arq(10))
        self.assertEqual(self.p.aplicar_arquivo(1, arq(10)), r)
        self.assertEqual((self.p.retida(1), len(self.p.versoes(1))), (r.versao, 2))

    def test_envio_igual_ao_atual_descarta_a_retida(self):
        self.p.aplicar_arquivo(1, arq(100))
        self.p.aplicar_arquivo(1, arq(10))
        r = self.p.aplicar_arquivo(1, arq(100))
        self.assertEqual((r.estado, self.p.retida(1)), ("igual", None))

    def test_recusadas(self):
        r = self.p.aplicar_arquivo(1, b"1|A|1,00|\n2||1,00|\n3|C|x|\n")
        self.assertEqual((r.estado, r.total, r.recusadas), ("aplicada", 1, 2))
        self.assertEqual(self.p.recusadas(r.versao),
                         [{"linha": 2, "conteudo": "2||1,00|", "motivo": "sem descrição"},
                          {"linha": 3, "conteudo": "3|C|x|", "motivo": "preço inválido"}])
        self.assertEqual(len(self.p.recusadas(r.versao, limite=1)), 1)
        self.assertEqual(self.p.versoes(1)[0]["recusadas"], 2)

    def test_erro_no_meio_nao_deixa_tabela_pela_metade(self):
        self.p.aplicar_arquivo(1, arq(10))
        with mock.patch.object(Precos, "_podar", side_effect=RuntimeError("queda")):
            with self.assertRaises(RuntimeError):
                self.p.aplicar_arquivo(1, arq(9, preco="1,00") + b"50|NOVO|3,00|\n")
        self.assertEqual((self.p.versao_atual(1), len(self.p.versoes(1))), (1, 1))
        self.assertEqual(sorted(self.p.codigos(1), key=int), [str(i) for i in range(1, 11)])


class MudancasTest(Base):
    def test_mudancas(self):
        self.p.aplicar_arquivo(1, arq(10), agora=1000)
        r = self.p.aplicar_mudancas(1, 1, ["3|NOVO NOME|2,00|"], ["4"], agora=2000)
        self.assertEqual((r.estado, r.alterados, r.removidos, r.versao_atual), ("aplicada", 1, 1, 2))
        self.assertEqual((r.total, r.novos), (9, 0))
        self.assertIsNone(self.p.consultar(1, "4"))
        item = self.p.consultar(1, "3")
        self.assertEqual((item["descricao"], item["preco"], item["atualizado_em"]), ("NOVO NOME", 200, 2000))
        self.assertEqual(self.p.consultar(1, "5")["atualizado_em"], 1000)  # quem não mudou fica como estava

    def test_mudancas_com_base_velha(self):
        self.p.aplicar_arquivo(1, arq(10))
        with self.assertRaises(BaseDiferente) as erro:
            self.p.aplicar_mudancas(1, 0, ["3|X|2,00|"], [])
        self.assertEqual(erro.exception.versao_atual, 1)
        self.assertEqual(self.p.versao_atual(1), 1)
        self.assertEqual(self.p.consultar(1, "3")["descricao"], "PRODUTO 3")

    def test_remocao_e_exata_e_linha_nova_vence_a_remocao(self):
        self.p.aplicar_arquivo(1, b"007|B|2,00|\n7|C|3,00|\n8|D|1,00|\n9|E|1,00|\n")
        r = self.p.aplicar_mudancas(1, 1, ["8|D2|1,00|"], ["7", "8", "nao-existe"])
        self.assertEqual((r.estado, r.removidos, r.alterados), ("aplicada", 1, 1))
        self.assertEqual(sorted(self.p.codigos(1)), ["007", "8", "9"])

    def test_linha_recusada_tira_o_produto_como_no_arquivo_inteiro(self):
        self.p.aplicar_arquivo(1, arq(10))
        r = self.p.aplicar_mudancas(1, 1, ["  3 |X|abc|"], [])
        self.assertEqual((r.estado, r.removidos, r.recusadas, r.total), ("aplicada", 1, 1, 9))
        self.assertIsNone(self.p.consultar(1, "3"))
        self.assertEqual(self.p.recusadas(r.versao)[0]["linha"], 1)
        inteiro = arq(2) + b"3|X|abc|\n" + arq(7, inicio=4)
        self.assertEqual(self.p.aplicar_arquivo(1, inteiro).estado, "igual")

    def test_linhas_recusadas_contam_para_os_30_por_cento(self):
        self.p.aplicar_arquivo(1, arq(10))
        r = self.p.aplicar_mudancas(1, 1, [f"{i}|X|abc|" for i in range(1, 5)], [])
        self.assertEqual((r.estado, r.removidos, r.versao_atual), ("retida", 4, 1))
        self.assertEqual(len(self.p.codigos(1)), 10)

    def test_codigo_repetido_nas_mudancas_fica_com_a_ultima_linha_valida(self):
        casos = {"valida depois invalida": (["3|UM|1,00|", "3|X|abc|"], "UM"),
                 "invalida depois valida": (["3|X|abc|", "3|DOIS|1,00|"], "DOIS"),
                 "valida depois valida": (["3|UM|1,00|", "3|DOIS|1,00|"], "DOIS")}
        for loja, (caso, (linhas, esperada)) in enumerate(casos.items(), start=1):
            with self.subTest(caso):
                base = self.p.aplicar_arquivo(loja, arq(10)).versao
                r = self.p.aplicar_mudancas(loja, base, linhas, ["3"])
                self.assertEqual((r.estado, r.removidos, r.recusadas), ("aplicada", 0, 1))
                self.assertEqual(self.p.consultar(loja, "3")["descricao"], esperada)

    def test_mudancas_grandes_ficam_retidas_e_o_reenvio_nao_duplica(self):
        self.p.aplicar_arquivo(1, arq(10))
        r = self.p.aplicar_mudancas(1, 1, [], ["1", "2", "3", "4"])
        self.assertEqual((r.estado, r.versao_atual, r.total), ("retida", 1, 6))
        with self.assertRaises(BaseDiferente):  # a resposta se perdeu: o programa manda o arquivo inteiro
            self.p.aplicar_mudancas(1, 1, [], ["1", "2", "3", "4"])
        self.assertEqual(self.p.aplicar_arquivo(1, arq(6, inicio=5)).versao, r.versao)
        self.assertEqual(len(self.p.versoes(1)), 2)

    def test_mudancas_com_versao_retida_pedem_o_arquivo_inteiro(self):
        self.p.aplicar_arquivo(1, arq(10))
        retida = self.p.aplicar_arquivo(1, arq(5)).versao
        with self.assertRaises(BaseDiferente) as erro:
            self.p.aplicar_mudancas(1, 1, ["1|NOVO|1,00|"], [])
        self.assertEqual(erro.exception.versao_atual, 1)
        self.assertEqual((self.p.retida(1), len(self.p.versoes(1))), (retida, 2))
        self.assertEqual(self.p.consultar(1, "1")["descricao"], "PRODUTO 1")
        self.p.descartar(1, retida)
        self.assertEqual(self.p.aplicar_mudancas(1, 1, ["1|NOVO|1,00|"], []).estado, "aplicada")

    def test_mudancas_que_esvaziam_a_tabela_sao_recusadas(self):
        self.p.aplicar_arquivo(1, arq(2))
        r = self.p.aplicar_mudancas(1, 1, ["1|X|abc|"], ["2"])
        self.assertEqual((r.estado, r.versao_atual, r.recusadas), ("recusada", 1, 1))
        self.assertNotIn("arquivo", r.motivo)
        self.assertEqual(self.p.versoes(1)[0]["estado"], "recusada")
        self.assertEqual(self.p.recusadas(r.versao)[0]["conteudo"], "1|X|abc|")
        self.assertEqual((self.p.versao_atual(1), len(self.p.codigos(1))), (1, 2))

    def test_mudanca_sem_efeito_soma_as_recusadas_na_versao_atual(self):
        v = self.p.aplicar_arquivo(1, arq(10) + b"90||1,00|\n").versao
        for _ in range(2):  # o reenvio não repete a linha
            r = self.p.aplicar_mudancas(1, v, ["91|X|abc|"], [])
            self.assertEqual((r.estado, r.versao, r.recusadas), ("igual", v, 1))
        self.p.aplicar_mudancas(1, v, [], [])  # sem linhas, a lista fica como está
        self.assertEqual([x["conteudo"] for x in self.p.recusadas(v)], ["91|X|abc|", "90||1,00|"])
        self.assertEqual(self.p.versoes(1)[0]["recusadas"], 2)


class DecisaoTest(Base):
    def test_descartar(self):
        self.p.aplicar_arquivo(1, arq(100))
        v = self.p.aplicar_arquivo(1, arq(10)).versao
        self.p.descartar(1, v)
        self.assertEqual((self.p.retida(1), self.p.versao_atual(1), len(self.p.codigos(1))), (None, 1, 100))
        for decidir in (self.p.confirmar, self.p.descartar, self.p.restaurar):
            with self.assertRaises(VersaoInvalida):
                decidir(1, v)

    def test_restaurar_volta_a_tabela(self):
        v1 = self.p.aplicar_arquivo(1, arq(10)).versao
        self.p.aplicar_arquivo(1, arq(10, preco="1,00", inicio=2))
        self.p.restaurar(1, v1)
        self.assertEqual(self.p.versao_atual(1), 3)
        self.assertEqual(sorted(self.p.codigos(1), key=int), [str(i) for i in range(1, 11)])
        nova = self.p.versoes(1)[0]
        self.assertEqual((nova["versao"], nova["estado"], nova["total"], nova["novos"], nova["removidos"]),
                         (3, "aplicada", 10, 1, 1))

    def test_restaurar_nao_passa_pela_retencao_e_descarta_a_retida(self):
        v1 = self.p.aplicar_arquivo(1, arq(10)).versao
        self.p.aplicar_arquivo(1, arq(100))
        self.p.aplicar_arquivo(1, arq(5))
        self.p.restaurar(1, v1)  # remove 90%, mas foi alguém que mandou
        self.assertEqual((len(self.p.codigos(1)), self.p.retida(1)), (10, None))

    def test_restaurar_a_atual_nao_cria_versao(self):
        v1 = self.p.aplicar_arquivo(1, arq(10)).versao
        self.p.restaurar(1, v1)
        self.assertEqual((self.p.versao_atual(1), len(self.p.versoes(1))), (v1, 1))

    def test_versao_de_outra_loja(self):
        v1 = self.p.aplicar_arquivo(1, arq(100)).versao
        self.p.aplicar_arquivo(2, arq(100))
        retida = self.p.aplicar_arquivo(1, arq(10)).versao
        for decidir, v in ((self.p.confirmar, retida), (self.p.descartar, retida), (self.p.restaurar, v1),
                           (self.p.restaurar, 999)):
            with self.assertRaises(VersaoInvalida):
                decidir(2, v)
        self.assertEqual((self.p.retida(1), self.p.retida(2)), (retida, None))

    def test_guarda_as_dez_ultimas_aplicadas(self):
        versoes = [self.p.aplicar_arquivo(1, arq(10) + f"99|N{i}|1,00|\nruim\n".encode()).versao
                   for i in range(12)]
        outra = self.p.aplicar_arquivo(2, arq(3)).versao
        guardadas = [v["versao"] for v in self.p.versoes(1, limite=100)]
        self.assertEqual(guardadas, versoes[:1:-1])  # mais nova primeiro
        self.assertEqual([v["versao"] for v in self.p.versoes(1, limite=2)], versoes[:-3:-1])
        self.assertEqual(self.p.recusadas(versoes[0]), [])
        with self.assertRaises(VersaoInvalida):
            self.p.restaurar(1, versoes[1])
        self.p.restaurar(1, versoes[2])
        self.assertEqual(self.p.consultar(1, "99")["descricao"], "N2")
        self.assertEqual([v["versao"] for v in self.p.versoes(2)], [outra])

    def test_historico_de_precos_por_90_dias(self):
        self.p.aplicar_arquivo(1, arq(10), agora=0)
        self.p.aplicar_arquivo(1, arq(1, preco="2,00") + arq(9, inicio=2), agora=1000)
        self.assertEqual(self.banco("SELECT loja_id, codigo, preco, em FROM historico"), [(1, "1", 200, 1000)])
        self.p.aplicar_arquivo(1, arq(1, preco="3,00") + arq(9, inicio=2), agora=1000 + 91 * DIA)
        self.assertEqual(self.banco("SELECT codigo, preco FROM historico"), [("1", 300)])


class ConsultaTest(Base):
    def test_zeros_a_esquerda(self):
        self.p.aplicar_arquivo(1, b"000123|A|1,00|\n007|B|2,00|\n7|C|3,00|\n0007|D|4,00|\n")
        self.assertEqual(self.p.consultar(1, "123")["descricao"], "A")
        self.assertEqual(self.p.consultar(1, "0000123")["codigo"], "000123")
        self.assertEqual(self.p.consultar(1, "007")["descricao"], "B")  # exato vence
        self.assertEqual(self.p.consultar(1, "7")["descricao"], "C")
        self.assertIsNone(self.p.consultar(1, "00007"))  # ambíguo: não adivinha
        for nada in ("", "  ", "0", "999"):
            self.assertIsNone(self.p.consultar(1, nada), nada)

    def test_consulta_sem_achar_nao_varre_a_loja(self):
        """Código que não existe cai na busca sem zeros: com 66 mil produtos ela precisa do índice."""
        self.p.aplicar_arquivo(1, arq(10))
        consultas, conectar = [], sqlite3.connect

        def espiao(*args, **kwargs):
            con = conectar(*args, **kwargs)
            con.set_trace_callback(consultas.append)
            return con

        with mock.patch.object(sqlite3, "connect", espiao):
            self.assertIsNone(self.p.consultar(1, "999"))
        selects = [c for c in consultas if c.lstrip().startswith("SELECT")]
        self.assertEqual(len(selects), 2)
        for sql in selects:
            [plano] = self.banco(f"EXPLAIN QUERY PLAN {sql}")
            self.assertRegex(plano[-1], r"loja_id=\? AND (codigo|sem_zeros)=\?", sql)

    def test_lojas_e_clientes_separados(self):
        self.p.aplicar_arquivo(1, arq(10))
        outro = Precos(self.d, 2)
        for precos, loja in ((self.p, 2), (outro, 1)):
            self.assertIsNone(precos.consultar(loja, "1"))
            self.assertEqual((precos.versao_atual(loja), precos.codigos(loja), precos.versoes(loja),
                              precos.buscar(loja, "PRODUTO")), (0, [], [], []))
        self.assertEqual(sorted(os.listdir(os.path.join(self.d, "clientes")))[0], "1.db")
        self.assertTrue(os.path.exists(os.path.join(self.d, "clientes", "2.db")))

    def test_buscar(self):
        self.p.aplicar_arquivo(1, "10|MAÇÃ GALA|1,00|\n20|Café 100%|2,00|\n105|ARROZ|3,00|\n".encode())
        self.assertEqual([i["codigo"] for i in self.p.buscar(1, "maçã")], ["10"])
        self.assertEqual([i["codigo"] for i in self.p.buscar(1, "CAFÉ")], ["20"])
        self.assertEqual([i["codigo"] for i in self.p.buscar(1, "%")], ["20"])  # sem curinga
        self.assertEqual([i["codigo"] for i in self.p.buscar(1, "10")], ["10", "105", "20"])  # código exato antes
        self.assertEqual(len(self.p.buscar(1, "10", limite=2)), 2)
        self.assertEqual(self.p.buscar(1, "  "), [])
        self.assertEqual(self.p.buscar(1, "arroz"), [self.p.consultar(1, "105")])


class SimultaneoTest(unittest.TestCase):
    def test_envios_simultaneos(self):
        with tempfile.TemporaryDirectory() as d:
            dados, largada, resultados = arq(5000), threading.Barrier(2), []

            def enviar():
                largada.wait()  # as duas também disputam a criação do banco
                resultados.append(Precos(d, 1).aplicar_arquivo(1, dados))

            threads = [threading.Thread(target=enviar) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sorted(r.estado for r in resultados), ["aplicada", "igual"])
            p = Precos(d, 1)
            self.assertEqual((p.versao_atual(1), len(p.versoes(1)), len(p.codigos(1))), (1, 1, 5000))


class LimitesTest(Base):
    @staticmethod
    def ruins(n):
        return [f"{i}|RUIM|abc|" for i in range(100_000, 100_000 + n)]

    def arquivo_ruim(self, n):
        return "".join(f"{linha}\n" for linha in self.ruins(n)).encode()

    def contagem(self, versao):
        """(recusadas contadas na versão mais nova, linhas guardadas para `versao`)"""
        return self.p.versoes(1)[0]["recusadas"], len(self.p.recusadas(versao, limite=5000))

    def test_guarda_mil_recusadas_e_conta_todas(self):
        r = self.p.aplicar_arquivo(1, arq(10) + self.arquivo_ruim(1500))
        self.assertEqual((r.estado, r.recusadas), ("aplicada", 1500))
        self.assertEqual(self.contagem(r.versao), (1500, 1000))
        self.assertEqual(self.p.recusadas(r.versao, limite=5000)[-1]["linha"], 1010)  # as primeiras mil
        r = self.p.aplicar_arquivo(1, arq(10) + self.arquivo_ruim(1200))  # igual: troca a lista
        self.assertEqual((r.estado, self.contagem(r.versao)), ("igual", (1200, 1000)))

    def test_envio_sem_nenhum_produto_tambem_limita(self):
        r = self.p.aplicar_arquivo(1, self.arquivo_ruim(1500))
        self.assertEqual((r.estado, r.recusadas), ("recusada", 1500))
        self.assertEqual(self.contagem(r.versao), (1500, 1000))

    def test_recusada_alem_da_milesima_ainda_tira_o_produto(self):
        v = self.p.aplicar_arquivo(1, arq(10_000)).versao
        r = self.p.aplicar_mudancas(1, v, [f"{i}|RUIM|abc|" for i in range(1, 1501)], [])
        self.assertEqual((r.estado, r.removidos, r.recusadas, r.total), ("aplicada", 1500, 1500, 8500))
        self.assertIsNone(self.p.consultar(1, "1500"))
        self.assertEqual(self.contagem(r.versao), (1500, 1000))

    def test_codigo_maior_que_o_conteudo_guardado_ainda_e_tirado(self):
        codigo = "7" * 300
        v = self.p.aplicar_arquivo(1, arq(10) + f"{codigo}|LONGO|1,00|\n".encode()).versao
        r = self.p.aplicar_mudancas(1, v, [f"{codigo}|LONGO|abc|"], [])
        self.assertEqual((r.removidos, self.p.consultar(1, codigo)), (1, None))

    def test_mudancas_sem_efeito_com_mais_de_mil_recusadas(self):
        v = self.p.aplicar_arquivo(1, arq(10)).versao
        for _ in range(2):  # o reenvio não pode contar de novo
            r = self.p.aplicar_mudancas(1, v, self.ruins(1500), [])
            self.assertEqual((r.estado, r.recusadas), ("igual", 1500))
            self.assertEqual(self.contagem(v), (1500, 1000))

    def test_mudancas_demais(self):
        v = self.p.aplicar_arquivo(1, arq(10)).versao
        for linhas, removidos in (([""] * 500_001, []), ([""] * 250_000, ["1"] * 250_001)):
            with self.assertRaises(ArquivoGrande):
                self.p.aplicar_mudancas(1, v, linhas, removidos)
        self.assertEqual((len(self.p.codigos(1)), len(self.p.versoes(1))), (10, 1))
        self.assertEqual(self.p.aplicar_mudancas(1, v, [""] * 499_999, ["1"]).removidos, 1)


if __name__ == "__main__":
    unittest.main()

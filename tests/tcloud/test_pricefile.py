import os
import tracemalloc
import unittest

from tcloud.pricefile import ArquivoGrande, Item, ler, ler_linhas, parse_money

ARQ = b"codbar|descricao|valor|promo|vclube\r\n7891000100103|LEITE   |5,49|||x|y\r\n"
AMOSTRA = r"C:\Users\rdpadmin\Documents\PRICETAB.txt"


class DinheiroTest(unittest.TestCase):
    def test_dinheiro(self):
        for txt, esperado in [("8,49", 849), ("8.49", 849), ("R$ 1.234,56", 123456), ("1,234.56", 123456),
                              ("1.299", 129900), ("12", 1200), ("0,01", 1), ("", None), ("abc", None),
                              # como o programa da loja: arredonda o número binário (1,005 * 100 = 100,4999...)
                              ("1,005", 100), ("8,575", 857)]:
            self.assertEqual(parse_money(txt), esperado, txt)

    def test_meio_centavo_exato_sobe(self):
        self.assertEqual(parse_money("0,125"), 13)
        self.assertEqual(parse_money("2,345"), 235)

    def test_texto_que_nao_e_preco(self):
        for txt in ["-1,00", "1,2,3", "1,2.3,4", "1000000", "\u0661,00"]:
            self.assertIsNone(parse_money(txt), txt)


class LerTest(unittest.TestCase):
    def test_cabecalho_nao_conta_e_campos_extras_sao_ignorados(self):
        l = ler(ARQ)
        self.assertEqual(l.itens["7891000100103"], Item("7891000100103", "LEITE", 549, None, None))
        self.assertEqual(l.recusadas, [])

    def test_primeira_linha_com_codigo_numerico_nao_e_cabecalho(self):
        l = ler(b"1|A|abc|\n2|B|1,00|\n")
        self.assertEqual([(r.linha, r.motivo) for r in l.recusadas], [(1, "pre\u00e7o inv\u00e1lido")])

    def test_promo_e_clube(self):
        i = ler(b"1|A|10,00|8,00|7,00|\n").itens["1"]
        self.assertEqual((i.preco, i.promo, i.clube), (1000, 800, 700))
        sem = ler(b"2|B|10,00|10,00|0|\n").itens["2"]
        self.assertEqual((sem.promo, sem.clube), (None, None))

    def test_sem_preco_normal_vale_o_segundo(self):
        i = ler(b"1|A||8,00|\n").itens["1"]
        self.assertEqual((i.preco, i.promo), (800, None))

    def test_preco_zero_e_mantido(self):
        i = ler(b"1|A|0,00|\n").itens["1"]
        self.assertEqual((i.preco, i.promo), (0, None))

    def test_recusadas_com_motivo_e_numero_da_linha(self):
        l = ler(b"|SEM CODIGO|1,00|\n1||1,00|\n2|B|abc|\n3|C|1,00|\n3|C NOVO|2,00|\n")
        self.assertEqual([(r.linha, r.motivo) for r in l.recusadas],
                         [(1, "sem c\u00f3digo"), (2, "sem descri\u00e7\u00e3o"), (3, "pre\u00e7o inv\u00e1lido"),
                          (5, "c\u00f3digo repetido")])
        self.assertEqual(l.itens["3"].preco, 200)   # vale a \u00faltima
        self.assertEqual(l.recusadas[-1].conteudo, "3|C NOVO|2,00|")

    def test_numero_da_linha_conta_brancas_e_comentarios(self):
        l = ler(b"# gerado pelo ERP\r\n\r\ncodbar|descricao|valor\r\n\r\n1|A|abc|\r\n")
        self.assertEqual([(r.linha, r.motivo) for r in l.recusadas], [(5, "pre\u00e7o inv\u00e1lido")])
        self.assertEqual(l.itens, {})

    def test_cotacoes_sao_ignoradas(self):
        l = ler(b"999998|DOLAR|5,34|\n999999|PESO|0,0061|\n")
        self.assertEqual((l.itens, l.recusadas), ({}, []))

    def test_bom_cp1252_e_linhas_em_branco(self):
        self.assertEqual(ler(b"\xef\xbb\xbf\r\n1|P\xc3\x83O|1,00|\r\n\r\n").itens["1"].descricao, "P\u00c3O")
        l = ler("1|P\u00c3O|1,00|\n".encode("cp1252"))
        self.assertEqual((l.itens["1"].descricao, l.codificacao), ("P\u00c3O", "windows-1252"))

    def test_byte_sem_letra_no_cp1252_nao_derruba_o_arquivo(self):
        l = ler(b"1|A\x81|1,00|\n2|B|2,00|\n")
        self.assertEqual((sorted(l.itens), l.codificacao), (["1", "2"], "windows-1252"))

    @unittest.skipUnless(os.path.exists(AMOSTRA), "sem o arquivo de exemplo")
    def test_arquivo_real(self):
        with open(AMOSTRA, "rb") as arquivo:
            l = ler(arquivo.read())
        self.assertEqual((len(l.itens), len(l.recusadas)), (66882, 0))


class LerLinhasTest(unittest.TestCase):
    def test_nao_procura_cabecalho(self):
        l = ler_linhas(["ABC|SEM PRECO|abc|", "1|A|1,00|"])
        self.assertEqual([(r.linha, r.conteudo, r.motivo) for r in l.recusadas],
                         [(1, "ABC|SEM PRECO|abc|", "pre\u00e7o inv\u00e1lido")])
        self.assertEqual(l.itens, {"1": Item("1", "A", 100, None, None)})


class LimitesTest(unittest.TestCase):
    def test_linhas_demais(self):
        self.assertEqual(ler(b"\n" * 500_000).itens, {})
        for dados in (b"\n" * 500_001, b"\n" * 500_000 + b"1|A|1,00"):
            with self.assertRaises(ArquivoGrande):
                ler(dados)

    def test_recusada_guarda_so_o_comeco_da_linha(self):
        codigo = "9" * 300
        [r] = ler_linhas([codigo + "|X|abc|"]).recusadas
        self.assertEqual((r.conteudo, r.codigo), (codigo[:200], codigo))

    def test_linha_com_milhoes_de_campos_nao_estoura_a_memoria(self):
        dados = b"1|A|1,00|" + b"|" * 5_000_000
        tracemalloc.start()
        try:
            leitura = ler(dados)
            _, pico = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(leitura.itens["1"].preco, 100)
        self.assertLess(pico, 40 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

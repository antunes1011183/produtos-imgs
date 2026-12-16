import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from tcloud.control import Acesso, Controle, ErroSenha

HORA = 3600
SENHA = "senhaForte123"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.c = Controle(self.d)
        self.cli = self.c.criar_cliente("Mercado Bom")
        self.loja = self.c.criar_loja(self.cli, "Centro")
        self.u = self.c.criar_usuario(self.cli, " TI@loja.com", "TI")

    def definir(self, senha=SENHA, agora=1000):
        self.c.definir_senha(self.c.criar_convite(self.u, agora=agora), senha, agora=agora)


class DesativarTest(Base):
    def test_desativar_apaga_senha_convites_e_entradas(self):
        self.definir()
        convite = self.c.criar_convite(self.u, agora=1000)
        sessao = self.c.criar_sessao(self.u, agora=1000)
        self.assertIs(self.c.desativar_usuario(self.u), True)
        self.assertIsNone(self.c.autenticar("ti@loja.com", SENHA))
        self.assertFalse(self.c.usuarios(self.cli)[0]["tem_senha"])
        self.assertIsNone(self.c.consumir_sessao(sessao, agora=1000))
        with self.assertRaises(ErroSenha):
            self.c.definir_senha(convite, SENHA, agora=1000)
        self.definir()  # um link novo reativa
        self.assertIsNotNone(self.c.autenticar("ti@loja.com", SENHA))

    def test_desativar_nao_mexe_nos_outros(self):
        outro = self.c.criar_usuario(self.cli, "b@loja.com", "B")
        self.c.definir_senha(self.c.criar_convite(outro, agora=1000), SENHA, agora=1000)
        sessao = self.c.criar_sessao(outro, agora=1000)
        self.c.desativar_usuario(self.u)
        self.assertIsNotNone(self.c.autenticar("b@loja.com", SENHA))
        self.assertEqual(self.c.consumir_sessao(sessao, agora=1000)["id"], outro)

    def test_desativar_usuario_que_nao_existe(self):
        self.assertIs(self.c.desativar_usuario(999), False)

    def test_senha_nova_encerra_as_entradas_abertas(self):
        outro = self.c.criar_usuario(self.cli, "b@loja.com", "B")
        minha, dele = self.c.criar_sessao(self.u, agora=1000), self.c.criar_sessao(outro, agora=1000)
        self.definir()
        self.assertIsNone(self.c.consumir_sessao(minha, agora=1000))
        self.assertIsNotNone(self.c.consumir_sessao(dele, agora=1000))


class CadastroTest(Base):
    def test_listas(self):
        [cli] = self.c.clientes()
        self.assertEqual((cli["id"], cli["nome"], cli["ativo"]), (self.cli, "Mercado Bom", True))
        [loja] = self.c.lojas(self.cli)
        self.assertEqual((loja["id"], loja["cliente_id"], loja["nome"], loja["ativo"], loja["horas_sem_atualizar"]),
                         (self.loja, self.cli, "Centro", True, 24))
        self.assertEqual(self.c.loja(self.loja), loja)
        self.assertIsNone(self.c.loja(999))
        [u] = self.c.usuarios(self.cli)
        self.assertEqual((u["id"], u["email"], u["nome"], u["tem_senha"]), (self.u, "ti@loja.com", "TI", False))
        self.assertNotIn("senha_hash", u)
        self.definir()
        self.assertTrue(self.c.usuarios(self.cli)[0]["tem_senha"])

    def test_atualizar_loja_so_muda_o_que_foi_passado(self):
        self.c.atualizar_loja(self.loja, horas_sem_atualizar=0)
        loja = self.c.loja(self.loja)
        self.assertEqual((loja["nome"], loja["ativo"], loja["horas_sem_atualizar"]), ("Centro", True, 0))
        self.c.atualizar_loja(self.loja, nome=" Bairro ", ativo=False)
        loja = self.c.loja(self.loja)
        self.assertEqual((loja["nome"], loja["ativo"], loja["horas_sem_atualizar"]), ("Bairro", False, 0))

    def test_nome_vazio(self):
        for criar in (lambda: self.c.criar_cliente("  "),
                      lambda: self.c.criar_loja(self.cli, ""),
                      lambda: self.c.criar_usuario(self.cli, "a@b.com", " "),
                      lambda: self.c.atualizar_loja(self.loja, nome=" ")):
            with self.assertRaisesRegex(ValueError, "nome"):
                criar()

    def test_email_vazio_ou_repetido(self):
        with self.assertRaisesRegex(ValueError, "e-mail"):
            self.c.criar_usuario(self.cli, "  ", "Sem e-mail")
        outro = self.c.criar_cliente("Outro")
        with self.assertRaisesRegex(ValueError, "e-mail"):
            self.c.criar_usuario(outro, "Ti@Loja.com ", "Repetido")
        self.assertEqual(self.c.usuarios(outro), [])

    def test_dados_ficam_no_banco_para_o_outro_processo(self):
        self.assertEqual(Controle(self.d).clientes(), self.c.clientes())


class PartidaTest(unittest.TestCase):
    def test_banco_novo_ocupado_pelo_outro_processo(self):
        """O SQLite não espera o busy_timeout para passar a WAL: a partida tem de insistir."""
        with tempfile.TemporaryDirectory() as d:
            outro = sqlite3.connect(os.path.join(d, "controle.db"), isolation_level=None, check_same_thread=False)
            outro.execute("BEGIN IMMEDIATE")
            outro.execute("CREATE TABLE ocupando (x)")
            solta = threading.Timer(0.3, outro.close)  # fechar desfaz a transação
            solta.start()
            try:
                self.assertEqual(Controle(d).clientes(), [])
            finally:
                solta.join()


class SenhaTest(Base):
    def test_convite_define_senha_uma_vez(self):
        t = self.c.criar_convite(self.u, agora=1000)
        self.c.definir_senha(t, SENHA, agora=1001)
        self.assertEqual(self.c.autenticar("TI@Loja.com ", SENHA),
                         {"id": self.u, "cliente_id": self.cli, "email": "ti@loja.com", "nome": "TI"})
        with self.assertRaises(ErroSenha):
            self.c.definir_senha(t, "outraSenha123", agora=1002)

    def test_convite_expira_e_novo_invalida_o_anterior(self):
        t = self.c.criar_convite(self.u, agora=1000)
        with self.assertRaises(ErroSenha):
            self.c.definir_senha(t, SENHA, agora=1000 + 48 * HORA + 1)
        t1 = self.c.criar_convite(self.u, agora=1000)
        t2 = self.c.criar_convite(self.u, agora=1001)
        with self.assertRaises(ErroSenha):
            self.c.definir_senha(t1, SENHA, agora=1002)
        self.c.definir_senha(t2, SENHA, agora=1000 + 48 * HORA)

    def test_senha_fraca(self):
        t = self.c.criar_convite(self.u, agora=1000)
        for fraca in ("curta1", "semnumeroaqui", "1234567890", "", None):
            with self.assertRaises(ErroSenha, msg=fraca):
                self.c.definir_senha(t, fraca, agora=1001)
        maria = self.c.criar_usuario(self.cli, "maria@loja.com", "Maria")
        with self.assertRaisesRegex(ErroSenha, "e-mail"):
            self.c.definir_senha(self.c.criar_convite(maria, agora=1000), "xxMARIA12345", agora=1001)
        self.c.definir_senha(t, SENHA, agora=1002)  # senha recusada não gasta o link

    def test_autenticar_recusa(self):
        self.assertIsNone(self.c.autenticar("ti@loja.com", SENHA))  # ainda sem senha
        self.definir()
        for email, senha in (("ti@loja.com", "senhaErrada123"), ("x@loja.com", SENHA),
                             ("", ""), (None, None), ("ti@loja.com", 123)):
            self.assertIsNone(self.c.autenticar(email, senha), (email, senha))

    def test_sessao_vale_uma_vez_por_dez_minutos(self):
        s = self.c.criar_sessao(self.u, agora=1000)
        self.assertEqual(self.c.consumir_sessao(s, agora=1000 + 600),
                         {"id": self.u, "cliente_id": self.cli, "email": "ti@loja.com", "nome": "TI"})
        self.assertIsNone(self.c.consumir_sessao(s, agora=1001))
        vencida = self.c.criar_sessao(self.u, agora=1000)
        self.assertIsNone(self.c.consumir_sessao(vencida, agora=1000 + 601))
        for lixo in ("nada", "", None, 7):
            self.assertIsNone(self.c.consumir_sessao(lixo, agora=1000), lixo)

    def test_sessao_e_convite_usados_ao_mesmo_tempo_valem_uma_vez(self):
        def disputar(usar):
            largada, ganhou = threading.Barrier(8), []

            def tentar():
                outro = Controle(self.d)
                largada.wait()
                ganhou.append(usar(outro))

            threads = [threading.Thread(target=tentar) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(ganhou), 8)
            return sum(1 for g in ganhou if g)

        def definir(c):
            try:
                c.definir_senha(convite, SENHA)
                return True
            except ErroSenha:
                return False

        convite = self.c.criar_convite(self.u)
        self.assertEqual(disputar(definir), 1)
        sessao = self.c.criar_sessao(self.u)
        self.assertEqual(disputar(lambda c: c.consumir_sessao(sessao)), 1)


class CredencialTest(Base):
    def test_token_de_programa_identifica_cliente_e_loja(self):
        pid, tok = self.c.criar_programa(self.loja, "PC01")
        a = self.c.programa_por_token(tok)
        self.assertEqual(a, Acesso(pid, self.cli, self.loja, False))
        self.c.revogar_programa(a.id)
        self.assertIsNone(self.c.programa_por_token(tok))
        self.assertTrue(self.c.programas(self.loja)[0]["revogado"])

    def test_cada_token_leva_a_sua_loja(self):
        outro = self.c.criar_cliente("Outro")
        outra = self.c.criar_loja(outro, "Matriz")
        _, tok = self.c.criar_programa(self.loja, "PC01")
        _, tok2 = self.c.criar_programa(outra, "PC02")
        cred, cred2 = self.c.nova_credencial_terminal(self.loja), self.c.nova_credencial_terminal(outra)
        for resolver, segredo, esperado in ((self.c.programa_por_token, tok, (self.cli, self.loja)),
                                            (self.c.programa_por_token, tok2, (outro, outra)),
                                            (self.c.terminal_por_credencial, cred, (self.cli, self.loja)),
                                            (self.c.terminal_por_credencial, cred2, (outro, outra))):
            a = resolver(segredo)
            self.assertEqual((a.cliente_id, a.loja_id), esperado)
        # credencial de um tipo não serve como a do outro, e lixo não entra
        self.assertIsNone(self.c.programa_por_token(cred))
        self.assertIsNone(self.c.terminal_por_credencial(tok))
        for lixo in ("", None, "x" * 43):
            self.assertIsNone(self.c.programa_por_token(lixo))
            self.assertIsNone(self.c.terminal_por_credencial(lixo))

    def test_cliente_bloqueado(self):
        _, tok = self.c.criar_programa(self.loja, "PC01")
        cred = self.c.nova_credencial_terminal(self.loja)
        self.c.definir_cliente_ativo(self.cli, False)
        self.assertFalse(self.c.clientes()[0]["ativo"])
        self.assertIs(self.c.programa_por_token(tok).bloqueado, True)
        self.assertIs(self.c.terminal_por_credencial(cred).bloqueado, True)
        self.c.definir_cliente_ativo(self.cli, True)
        self.assertIs(self.c.programa_por_token(tok).bloqueado, False)

    def test_loja_inativa_bloqueia(self):
        _, tok = self.c.criar_programa(self.loja, "PC01")
        self.c.atualizar_loja(self.loja, ativo=False)
        self.assertIs(self.c.programa_por_token(tok).bloqueado, True)

    def test_nova_credencial_revoga_a_anterior(self):
        outra = self.c.criar_loja(self.cli, "Bairro")
        da_outra = self.c.nova_credencial_terminal(outra)
        velha = self.c.nova_credencial_terminal(self.loja)
        nova = self.c.nova_credencial_terminal(self.loja)
        self.assertIsNone(self.c.terminal_por_credencial(velha))
        self.assertEqual(self.c.terminal_por_credencial(nova).loja_id, self.loja)
        self.assertEqual(self.c.terminal_por_credencial(da_outra).loja_id, outra)

    def test_sinal(self):
        pid, _ = self.c.criar_programa(self.loja, "PC01")
        [p] = self.c.programas(self.loja)
        self.assertEqual((p["id"], p["maquina"], p["ultimo_sinal"], p["revogado"]), (pid, "PC01", None, False))
        self.assertNotIn("token_hash", p)
        self.c.registrar_sinal(pid, "1.2", 500.5, "sem arquivo", agora=2000)
        [p] = self.c.programas(self.loja)
        self.assertEqual((p["versao"], p["arquivo_modificado_em"], p["erro"], p["ultimo_sinal"]),
                         ("1.2", 500.5, "sem arquivo", 2000))
        self.c.registrar_sinal(pid, "1.2", None, None, agora=2060)
        [p] = self.c.programas(self.loja)
        self.assertEqual((p["arquivo_modificado_em"], p["erro"], p["ultimo_sinal"]), (None, None, 2060))

    def test_segredos_nao_ficam_em_claro(self):
        convite = self.c.criar_convite(self.u)
        self.c.definir_senha(convite, SENHA)
        convite2 = self.c.criar_convite(self.u)
        sessao = self.c.criar_sessao(self.u)
        _, tok = self.c.criar_programa(self.loja, "PC01")
        credencial = self.c.nova_credencial_terminal(self.loja)
        bruto = b"".join(Path(self.d, f).read_bytes() for f in os.listdir(self.d))
        self.assertIn(b"ti@loja.com", bruto)  # a leitura enxerga o que foi gravado
        for segredo in (convite2, sessao, tok, credencial, SENHA):
            self.assertNotIn(segredo.encode(), bruto)


if __name__ == "__main__":
    unittest.main()

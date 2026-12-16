import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tcloud import alerts, servico
from tcloud.control import Controle
from tcloud.prices import Precos

MIN = 60
HORA = 3600


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)  # no Windows falha se sobrar conexão aberta
        self.d = tmp.name
        self.c = Controle(self.d)
        self.cli = self.c.criar_cliente("Mercado Bom")
        self.loja = self.c.criar_loja(self.cli, "Centro")
        self.agora = time.time()

    def programa(self, loja=None, maquina="PC-01"):
        return self.c.criar_programa(self.loja if loja is None else loja, maquina)

    def sinal(self, programa_id, quando=0, arquivo=None):
        self.c.registrar_sinal(programa_id, "1.0", arquivo, None, agora=self.agora + quando)

    def pendentes(self, quando=0):
        return alerts.pendentes(self.d, self.agora + quando)

    def chaves(self, quando=0):
        return [a.chave for a in self.pendentes(quando)]

    def marcar(self, quando=0):
        for a in self.pendentes(quando):
            alerts.marcar_avisado(self.d, a.chave, self.agora + quando)

    def reter(self, loja=None, cliente=None):
        precos = Precos(self.d, cliente or self.cli)
        loja = loja or self.loja
        precos.aplicar_arquivo(loja, b"1|A|1,00\n2|B|2,00\n")
        r = precos.aplicar_arquivo(loja, b"1|A|9,00\n2|B|9,00\n")
        self.assertEqual(r.estado, "retida")
        return precos, r.versao


class SinalTest(Base):
    def test_sem_sinal_avisa_uma_vez_e_rearma(self):
        programa, _ = self.programa()
        self.sinal(programa)
        self.assertEqual(self.pendentes(15 * MIN), [])
        [alerta] = self.pendentes(16 * MIN)
        self.assertIn("Centro", alerta.texto)
        self.assertIn("Mercado Bom", alerta.texto)
        self.assertIn("15 minutos", alerta.texto)
        # sem marcar, continua pendente (o envio falhou)
        self.assertEqual(self.pendentes(17 * MIN), [alerta])
        alerts.marcar_avisado(self.d, alerta.chave, self.agora + 17 * MIN)
        self.assertEqual(self.pendentes(18 * MIN), [])
        self.sinal(programa, 20 * MIN)
        self.assertEqual(self.pendentes(21 * MIN), [])  # o episódio acabou
        self.assertEqual(self.pendentes(36 * MIN + 1), [])  # outro, mas há menos de 1 h do último envio
        self.assertEqual(self.chaves(17 * MIN + HORA), [alerta.chave])

    def test_programa_que_nunca_mandou_sinal_conta_da_ativacao(self):
        self.programa()
        self.assertEqual(self.pendentes(10 * MIN), [])
        self.assertEqual(len(self.pendentes(16 * MIN)), 1)

    def test_loja_sem_programa_ou_so_com_revogado_nao_avisa(self):
        self.assertEqual(self.pendentes(HORA), [])
        programa, _ = self.programa()
        self.marcar(HORA)
        self.c.revogar_programa(programa)
        self.assertEqual(self.pendentes(2 * HORA), [])
        self.programa()  # instalado de novo: o episódio anterior acabou
        self.assertEqual(len(self.pendentes(2 * HORA)), 1)

    def test_programa_antigo_calado_nao_avisa_se_o_novo_responde(self):
        antigo, _ = self.programa(maquina="PC-velho")
        self.sinal(antigo)
        novo, _ = self.programa(maquina="PC-novo")
        self.sinal(novo, HORA, arquivo=self.agora)
        self.assertEqual(self.pendentes(HORA + MIN), [])


class RetidaTest(Base):
    def test_versao_retida_avisa(self):
        precos, versao = self.reter()
        [alerta] = self.pendentes()
        self.assertIn("retida", alerta.texto)
        self.assertIn("Centro", alerta.texto)
        self.assertIn("Mercado Bom", alerta.texto)
        self.marcar()
        self.assertEqual(self.pendentes(HORA), [])
        precos.descartar(self.loja, versao)
        self.assertEqual(self.pendentes(), [])
        self.reter()  # outra retida: episódio novo, avisado passada 1 hora do último envio
        self.assertEqual(self.pendentes(HORA - 1), [])
        self.assertEqual(self.chaves(HORA), [alerta.chave])


class ArquivoTest(Base):
    def setUp(self):
        super().setUp()
        self.prog, _ = self.programa()

    def test_arquivo_parado(self):
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        [alerta] = self.pendentes()
        self.assertIn("24 h", alerta.texto)
        self.assertIn("Centro", alerta.texto)
        self.assertIn("Mercado Bom", alerta.texto)
        self.c.atualizar_loja(self.loja, horas_sem_atualizar=0)
        self.assertEqual(self.pendentes(), [])

    def test_prazo_da_loja_e_rearme_quando_o_arquivo_muda(self):
        self.c.atualizar_loja(self.loja, horas_sem_atualizar=48)
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.assertEqual(self.pendentes(), [])
        self.sinal(self.prog, arquivo=self.agora - 49 * HORA)
        self.assertEqual(len(self.pendentes()), 1)
        self.marcar()
        self.assertEqual(self.pendentes(), [])
        self.sinal(self.prog, arquivo=self.agora)
        self.assertEqual(self.pendentes(), [])
        self.sinal(self.prog, HORA, arquivo=self.agora - 49 * HORA)
        self.assertEqual(len(self.pendentes(HORA)), 1)

    def test_data_ausente_nao_rearma(self):
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.marcar()
        self.sinal(self.prog, HORA, arquivo=None)  # o programa não conseguiu ler a data desta vez
        self.assertEqual(self.pendentes(HORA), [])
        self.sinal(self.prog, HORA, arquivo=self.agora - 25 * HORA)
        self.assertEqual(self.pendentes(HORA), [])

    def alternar(self, arquivo_do_antigo, arquivo_do_novo):
        """Dois programas vivos na loja, cada hora um fala por último; devolve o que foi mandado."""
        novo, _ = self.programa(maquina="PC-02")
        datas = {self.prog: arquivo_do_antigo, novo: arquivo_do_novo}
        for programa, data in datas.items():
            self.sinal(programa, arquivo=data)
        enviados = []
        for minuto in range(10):
            programa = (self.prog, novo)[minuto % 2]
            self.sinal(programa, minuto * MIN, arquivo=datas[programa])
            alerts.avisar(self.d, enviados.append, self.agora + minuto * MIN)
        return enviados

    def test_dois_programas_um_com_arquivo_novo_nao_avisa(self):
        self.assertEqual(self.alternar(self.agora - 30 * HORA, self.agora - HORA), [])

    def test_dois_programas_com_arquivo_parado_avisam_uma_vez(self):
        [texto] = self.alternar(self.agora - 30 * HORA, self.agora - 26 * HORA)
        self.assertIn("não muda", texto)

    def test_programa_calado_so_avisa_a_falta_de_sinal(self):
        self.sinal(self.prog, arquivo=self.agora)
        [alerta] = self.pendentes(30 * HORA)
        self.assertIn("sinal", alerta.texto)

    def test_datas_absurdas_nao_derrubam_nem_avisam(self):
        outra = self.c.criar_loja(self.cli, "Bairro")
        normal, _ = self.programa(outra)
        self.sinal(normal, arquivo=self.agora - 25 * HORA)
        for valor in (1e308, -1e308, -1.0, 0.0, float("inf"), float("-inf"), float("nan"), None):
            with self.subTest(valor=valor):
                self.sinal(self.prog, arquivo=valor)
                [alerta] = self.pendentes()
                self.assertIn("Bairro", alerta.texto)


    def test_data_mais_de_um_dia_no_futuro_e_ignorada(self):
        # relógio errado num computador não cala o aviso do outro
        adiantado, _ = self.programa(maquina="PC-02")
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.sinal(adiantado, arquivo=self.agora + 25 * HORA)
        [alerta] = self.pendentes()
        self.assertIn("não muda", alerta.texto)

    def test_so_data_no_futuro_nao_cria_nem_encerra_episodio(self):
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.marcar()
        self.sinal(self.prog, HORA, arquivo=self.agora + 30 * HORA)
        self.assertEqual(self.pendentes(HORA), [])
        self.sinal(self.prog, HORA, arquivo=self.agora - 25 * HORA)
        self.assertEqual(self.pendentes(HORA), [])  # o mesmo episódio

    def test_data_ate_um_dia_no_futuro_vale(self):
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.marcar()
        self.sinal(self.prog, HORA, arquivo=self.agora + 20 * HORA)
        self.assertEqual(self.pendentes(HORA), [])  # encerrou o episódio
        self.sinal(self.prog, HORA, arquivo=self.agora - 25 * HORA)
        self.assertEqual(len(self.pendentes(HORA)), 1)


class BloqueioTest(Base):
    def setUp(self):
        super().setUp()
        prog, _ = self.programa()
        self.sinal(prog, arquivo=self.agora - 48 * HORA)
        self.reter()

    def test_bloqueado_nao_avisa(self):
        self.assertEqual(len(self.pendentes()), 2)  # retida e arquivo parado
        self.assertEqual(len(self.pendentes(HORA)), 2)  # retida e sem sinal
        self.marcar()
        self.c.atualizar_loja(self.loja, ativo=False)
        self.assertEqual(self.pendentes(HORA), [])
        self.c.atualizar_loja(self.loja, ativo=True)
        self.assertEqual(len(self.pendentes(HORA)), 2)  # reativada: avisa de novo
        self.c.definir_cliente_ativo(self.cli, False)
        self.assertEqual(self.pendentes(HORA), [])


class FalhaTest(Base):
    def test_base_de_precos_estragada_nao_para_os_outros(self):
        prog, _ = self.programa()
        self.sinal(prog)
        precos, _ = self.reter()
        self.marcar()
        outro = self.c.criar_cliente("Outro Mercado")
        loja = self.c.criar_loja(outro, "Matriz")
        self.reter(loja, outro)
        original = Path(precos.caminho).read_bytes()
        for sobra in ("-wal", "-shm"):
            Path(precos.caminho + sobra).unlink(missing_ok=True)
        Path(precos.caminho).write_bytes(b"isto nao e um banco" * 100)

        with self.assertLogs(level="ERROR") as log:
            textos = [a.texto for a in self.pendentes(HORA)]
        self.assertEqual(len(textos), 2)
        self.assertTrue(any("Matriz" in t for t in textos))
        self.assertTrue(any("sinal" in t and "Centro" in t for t in textos))  # a mesma loja
        self.assertIn(f"loja {self.loja}", "\n".join(log.output))

        Path(precos.caminho).write_bytes(original)  # recuperada: não repete o aviso já mandado
        self.assertFalse(any("retida" in t and "Centro" in t for t in (a.texto for a in self.pendentes(HORA))))


class AvisarTest(Base):
    def setUp(self):
        super().setUp()
        self.tokens = []
        for loja in (self.loja, self.c.criar_loja(self.cli, "Bairro")):
            programa, token = self.programa(loja)
            self.sinal(programa)
            self.tokens.append(token)

    def test_so_marca_o_que_foi_enviado(self):
        enviados = []

        def falha_no_centro(texto):
            if "Centro" in texto:
                raise RuntimeError("sem conexão")
            enviados.append(texto)

        with self.assertLogs(level="ERROR"):
            alerts.avisar(self.d, falha_no_centro, self.agora + HORA)
        self.assertEqual(len(enviados), 1)
        self.assertIn("Bairro", enviados[0])
        alerts.avisar(self.d, enviados.append, self.agora + HORA + MIN)  # o que falhou espera 1 hora
        self.assertEqual(len(enviados), 1)
        [falta] = self.pendentes(2 * HORA)
        self.assertIn("Centro", falta.texto)

        alerts.avisar(self.d, enviados.append, self.agora + 2 * HORA)
        self.assertEqual(len(enviados), 2)
        self.assertEqual(self.pendentes(2 * HORA), [])

    def test_texto_sem_token(self):
        enviados = []
        alerts.avisar(self.d, enviados.append, self.agora + HORA)
        self.assertEqual(len(enviados), 2)
        for token in self.tokens:
            self.assertNotIn(token, "\n".join(enviados))


class ReenvioTest(Base):
    """O mesmo aviso nunca é tentado duas vezes em menos de 1 hora, tenha o envio dado certo ou não."""

    def setUp(self):
        super().setUp()
        programa, _ = self.programa()
        self.sinal(programa)
        self.programa_id = programa
        self.tentados = []

    def enviar_e_falhar(self, texto):
        self.tentados.append(texto)
        raise TimeoutError("a mensagem pode ter chegado")

    def rodar(self, minutos, enviar=None, **kw):
        for minuto in minutos:
            alerts.avisar(self.d, enviar or self.tentados.append, self.agora + minuto * MIN, **kw)

    def test_envio_que_parece_falhar_so_volta_depois_de_uma_hora(self):
        with self.assertLogs(level="ERROR"):
            self.rodar(range(16, 76), self.enviar_e_falhar)
        self.assertEqual(len(self.tentados), 1)
        with self.assertLogs(level="ERROR"):
            self.rodar([76, 77], self.enviar_e_falhar)
        self.assertEqual(len(self.tentados), 2)
        self.rodar([136])  # agora dá certo
        self.rodar([200, 600])
        self.assertEqual(len(self.tentados), 3)  # um aviso por episódio

    def test_tentativa_e_gravada_antes_do_envio(self):
        gravadas = []

        def enviar(texto):
            con = sqlite3.connect(self.c.caminho)
            gravadas.extend(con.execute("SELECT chave FROM alerta").fetchall())
            con.close()
            raise KeyboardInterrupt  # o processo morre no meio do envio

        with self.assertRaises(KeyboardInterrupt):
            self.rodar([16], enviar)
        self.assertEqual(gravadas, [(f"sinal:{self.loja}",)])
        self.rodar([17])  # depois do reinício
        self.assertEqual(self.tentados, [])

    def test_falha_ao_marcar_nao_para_os_outros_nem_repete(self):
        outra = self.c.criar_loja(self.cli, "Bairro")
        self.sinal(self.programa(outra)[0])
        with mock.patch.object(alerts, "marcar_avisado", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertLogs(level="ERROR"):
                self.rodar([16])
        self.assertEqual(len(self.tentados), 2)
        self.rodar([17, 30])
        self.assertEqual(len(self.tentados), 2)

    def test_condicao_que_vai_e_volta_respeita_a_hora(self):
        self.rodar([16])
        self.sinal(self.programa_id, 17 * MIN)
        self.rodar([18, 34, 50, 75])  # calado de novo a partir do minuto 32
        self.assertEqual(len(self.tentados), 1)
        self.rodar([76])
        self.assertEqual(len(self.tentados), 2)


class InicioDoLacoTest(Base):
    """Depois de uma queda do servidor todos os sinais estão velhos, mas as lojas estão bem."""

    def setUp(self):
        super().setUp()
        self.prog, _ = self.programa()
        self.sinal(self.prog, arquivo=self.agora - 25 * HORA)
        self.enviados = []

    def rodar(self, minuto, inicio):
        alerts.avisar(self.d, self.enviados.append, self.agora + minuto * MIN, inicio=self.agora + inicio * MIN)

    def test_sem_sinal_espera_quinze_minutos(self):
        self.reter()
        self.rodar(60, inicio=60)
        self.rodar(74, inicio=60)
        [texto] = self.enviados  # a retida não espera
        self.assertIn("retida", texto)
        self.rodar(75, inicio=60)
        self.assertIn("sinal", self.enviados[-1])
        self.assertEqual(len(self.enviados), 2)

    def test_arquivo_parado_nao_espera(self):
        self.rodar(0, inicio=0)
        [texto] = self.enviados
        self.assertIn("não muda", texto)

    def test_nao_encerra_nem_cria_episodio(self):
        self.rodar(60, inicio=0)
        self.assertEqual(len(self.enviados), 1)
        self.sinal(self.prog, 119 * MIN, arquivo=self.agora)  # voltou a responder
        self.rodar(120, inicio=119)  # reiniciado agora: não mexe no episódio
        con = sqlite3.connect(self.c.caminho)
        [(chave, enviado)] = con.execute(
            "SELECT chave, enviado FROM alerta WHERE chave LIKE 'sinal:%'").fetchall()
        con.close()
        self.assertEqual(enviado, 1)
        self.rodar(134, inicio=119)  # passados os 15 minutos, encerra
        con = sqlite3.connect(self.c.caminho)
        [(enviado,)] = con.execute("SELECT enviado FROM alerta WHERE chave LIKE 'sinal:%'").fetchall()
        con.close()
        self.assertEqual(enviado, 0)


class ChaveTest(Base):
    """Avisos desligados (TCLOUD_AVISOS_ATIVO): nada é mandado nem marcado."""

    def setUp(self):
        super().setUp()
        self.prog, _ = self.programa()
        self.sinal(self.prog)
        self.enviados = []

    def rodar(self, minuto, ligado):
        alerts.avisar(self.d, self.enviados.append, self.agora + minuto * MIN, ligado=ligado)

    def test_desligado_nao_manda_nem_marca(self):
        self.rodar(16, ligado=False)
        self.assertEqual(self.enviados, [])
        self.rodar(17, ligado=True)  # sem esperar 1 hora: não houve tentativa
        self.assertEqual(len(self.enviados), 1)

    def test_episodio_que_acaba_com_o_aviso_desligado_rearma(self):
        self.rodar(16, ligado=True)
        self.sinal(self.prog, 20 * MIN)
        self.rodar(21, ligado=False)
        self.rodar(120, ligado=True)
        self.assertEqual(len(self.enviados), 2)


class ReinicioTest(unittest.TestCase):
    def test_reinicio_so_no_linux(self):
        chamadas = []

        def run(comando, **opcoes):
            chamadas.append(comando)
            self.assertIn("timeout", opcoes)
            return SimpleNamespace(returncode=0, stderr="")

        servico.reiniciar_tcloud(run=run, plataforma="win32")
        servico.reiniciar_tcloud(run=run, plataforma="darwin")
        self.assertEqual(chamadas, [])
        servico.reiniciar_tcloud(run=run, plataforma="linux")
        self.assertEqual(chamadas, [["systemctl", "try-restart", "mupa-tcloud"]])

    def test_falha_nao_impede_o_reinicio_do_app(self):
        for erro in (FileNotFoundError("systemctl"), PermissionError("negado"),
                     subprocess.TimeoutExpired("systemctl", 60)):
            def run(comando, **opcoes):
                raise erro
            with self.subTest(erro=type(erro).__name__), self.assertLogs(level="WARNING"):
                servico.reiniciar_tcloud(run=run, plataforma="linux")

    def test_saida_com_erro_vai_para_o_log(self):
        def run(comando, **opcoes):
            return SimpleNamespace(returncode=5, stderr="Unit mupa-tcloud.service not found.\n")

        with self.assertLogs(level="WARNING") as log:
            servico.reiniciar_tcloud(run=run, plataforma="linux")
        self.assertIn("not found", log.output[0])


if __name__ == "__main__":
    unittest.main()

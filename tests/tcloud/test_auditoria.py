import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("auditoria", RAIZ / "scripts" / "auditoria_seguranca_rotas.py")
auditoria = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auditoria)

PAINEL = """
@rotas.route("/com-sessao")
@jwt_required()
def a(): pass

@rotas.route("/sessao-obrigatoria")
@jwt_required(optional=False)
def b(): pass

@rotas.route("/sessao-opcional")
@jwt_required(optional=True)
def c(): pass

@rotas.route("/opcional-pela-posicao")
@jwt_required(True)
def d(): pass
"""


class PainelTest(unittest.TestCase):
    def test_sessao_opcional_conta_como_sem_guarda(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "panel.py").write_text(PAINEL, encoding="utf-8")
            with mock.patch.object(auditoria, "TCLOUD", tmp):
                erros, protegidas, _ = auditoria.auditar_tcloud()
        sem_guarda = [e for e in erros if e.startswith("ROTA SEM GUARDA")]
        self.assertEqual(protegidas, 2)
        self.assertEqual(len(sem_guarda), 2, sem_guarda)
        self.assertIn("/sessao-opcional", sem_guarda[0])
        self.assertIn("/opcional-pela-posicao", sem_guarda[1])


if __name__ == "__main__":
    unittest.main()

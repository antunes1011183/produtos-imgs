"""O serviço da API das lojas (mupa-tcloud) é outro processo: a atualização automática do
Mupa Brain precisa reiniciá-lo também, senão ele segue com o código antigo."""
import logging
import subprocess
import sys


def reiniciar_tcloud(run=subprocess.run, plataforma=sys.platform):
    """Nunca levanta exceção: o reinício do app vem logo depois e não pode ser impedido.
    `try-restart` não liga um serviço que está parado."""
    if not plataforma.startswith("linux"):
        return
    try:
        resultado = run(["systemctl", "try-restart", "mupa-tcloud"], capture_output=True, text=True,
                        errors="replace", timeout=60)
        if resultado.returncode != 0:
            logging.warning("TCloud: não consegui reiniciar o serviço: %s", (resultado.stderr or "").strip())
    except Exception as erro:
        logging.warning("TCloud: não consegui reiniciar o serviço: %s", erro)

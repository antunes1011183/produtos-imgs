"""Foto e arte de um EAN: os arquivos que o Mupa Brain já guarda. Preço de cliente não entra aqui."""
import os
import re

_EAN = re.compile(r"[0-9]{8}|[0-9]{12,14}")


def ean_valido(codigo: str) -> bool:
    """8, 12, 13 ou 14 dígitos com o dígito verificador GS1 certo."""
    if not _EAN.fullmatch(codigo):
        return False
    # Da direita para a esquerda, a partir do verificador, os pesos alternam 1 e 3.
    return sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(codigo))) % 10 == 0


def imagens(base_dir: str, codigo: str, orientacao) -> tuple[str | None, str | None]:
    """Caminhos da foto e da arte a partir de `base_dir`; None no que não existe. Só EAN válido tem
    imagem: um código interno não pode puxar a foto de outro produto (nem virar outro caminho)."""
    if not ean_valido(codigo):
        return None, None
    sufixo = "_vertical" if orientacao == "vertical" else ""
    foto = f"static/processed_images/{codigo}.png"
    arte = f"static/artes_geradas/{codigo}{sufixo}.webp"
    return tuple(c if os.path.isfile(os.path.join(base_dir, c)) else None for c in (foto, arte))

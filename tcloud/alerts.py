"""Avisos do TCloud: programa sem sinal, versão retida e arquivo parado.

Um aviso por episódio: o que já foi mandado fica na tabela `alerta` do controle.db até a condição
passar. Quem manda a mensagem é o Mupa Brain; aqui só se decide o que avisar.
"""
import logging
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass

from .control import Controle
from .prices import Precos

SEM_SINAL = 15 * 60


@dataclass(frozen=True)
class Alerta:
    chave: str
    texto: str


@contextmanager
def _avisados(controle: Controle):
    con = sqlite3.connect(controle.caminho, timeout=30, isolation_level=None)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS alerta (chave TEXT PRIMARY KEY, avisado_em REAL NOT NULL)")
        yield con
    finally:
        con.close()


def _ultima_vez(programa: dict) -> float:
    """Antes do primeiro sinal, conta da ativação."""
    sinal = programa["ultimo_sinal"]
    return programa["criado_em"] if sinal is None else sinal


def _situacao(controle: Controle, data_dir: str, cliente: dict, loja: dict, agora: float) -> dict:
    """Para cada tipo de aviso: o texto, se a condição vale; False, se não vale; None, se não dá para
    saber (o episódio fica como está)."""
    if not (cliente["ativo"] and loja["ativo"]):
        return dict.fromkeys(("sinal", "retida", "arquivo"), False)
    quem = f"loja {loja['nome']} ({cliente['nome']})"
    situacao = {}

    try:
        retida = Precos(data_dir, cliente["id"]).retida(loja["id"])
    except Exception as erro:
        logging.error("TCloud: não consegui ler os preços da loja %s (cliente %s): %s",
                      loja["id"], cliente["id"], erro)
        situacao["retida"] = None
    else:
        situacao["retida"] = retida is not None and (
            f"Mupa TCloud: a {quem} tem uma versão de preços retida, esperando confirmação no painel. "
            "A tabela anterior continua valendo.")

    # Basta um programa respondendo: os de instalações antigas ficam calados para sempre.
    programas = [p for p in controle.programas(loja["id"]) if not p["revogado"]]
    if not programas:
        situacao["sinal"] = situacao["arquivo"] = False
        return situacao
    calado = agora - max(map(_ultima_vez, programas)) > SEM_SINAL
    situacao["sinal"] = calado and f"Mupa TCloud: o programa da {quem} está sem sinal há mais de 15 minutos."

    # A data mais nova entre os programas que estão respondendo: se olhasse só o último a falar, dois
    # vivos na mesma loja fariam o aviso ir e voltar.
    horas = loja["horas_sem_atualizar"]
    datas = [p["arquivo_modificado_em"] for p in programas if agora - _ultima_vez(p) <= SEM_SINAL]
    # A data vem do computador da loja: pode ser qualquer número.
    datas = [d for d in datas if d is not None and 0 < d < math.inf]
    if horas <= 0:
        situacao["arquivo"] = False
    elif not datas:
        situacao["arquivo"] = None
    else:
        situacao["arquivo"] = agora - max(datas) > horas * 3600 and (
            f"Mupa TCloud: o arquivo de preços da {quem} não muda há mais de {horas} h.")
    return situacao


def pendentes(data_dir: str, agora: float) -> list[Alerta]:
    """O que vale agora e ainda não foi avisado. Apaga os episódios que passaram."""
    controle = Controle(data_dir)
    valem, passaram = [], []
    for cliente in controle.clientes():
        try:
            for loja in controle.lojas(cliente["id"]):
                try:
                    situacao = _situacao(controle, data_dir, cliente, loja, agora)
                except Exception as erro:
                    logging.error("TCloud: avisos da loja %s falharam: %s", loja["id"], erro)
                    continue
                for tipo, texto in situacao.items():
                    chave = f"{tipo}:{loja['id']}"
                    if texto:
                        valem.append(Alerta(chave, texto))
                    elif texto is False:
                        passaram.append((chave,))
        except Exception as erro:
            logging.error("TCloud: avisos do cliente %s falharam: %s", cliente["id"], erro)
    with _avisados(controle) as con:
        con.executemany("DELETE FROM alerta WHERE chave = ?", passaram)
        avisadas = {linha[0] for linha in con.execute("SELECT chave FROM alerta")}
    return [a for a in valem if a.chave not in avisadas]


def marcar_avisado(data_dir: str, chave: str, agora: float):
    with _avisados(Controle(data_dir)) as con:
        con.execute("INSERT OR REPLACE INTO alerta (chave, avisado_em) VALUES (?, ?)", (chave, agora))


def avisar(data_dir: str, enviar, agora: float | None = None):
    """Manda o que está pendente por `enviar(texto)`. O que falhar não é marcado e volta na próxima."""
    agora = time.time() if agora is None else agora
    for alerta in pendentes(data_dir, agora):
        try:
            enviar(alerta.texto)
        except Exception as erro:
            logging.error("TCloud: aviso %s não enviado: %s", alerta.chave, erro)
            continue
        marcar_avisado(data_dir, alerta.chave, agora)

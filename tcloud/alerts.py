"""Avisos do TCloud: programa sem sinal, versão retida e arquivo parado.

Um aviso por episódio, e o mesmo aviso nunca é tentado duas vezes em menos de 1 hora, tenha o envio
dado certo ou não (uma mensagem entregue pode parecer falha). Cada tentativa fica na tabela `alerta`
do controle.db antes do envio. Quem manda a mensagem é o Mupa Brain; aqui só se decide o que avisar.
"""
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass

from .control import Controle
from .prices import Precos

SEM_SINAL = 15 * 60
REENVIO = 60 * 60
# A data do arquivo vem do computador da loja: mais que isto no futuro é relógio errado.
FUTURO_ACEITO = 24 * 60 * 60


@dataclass(frozen=True)
class Alerta:
    chave: str
    texto: str


@contextmanager
def _avisados(controle: Controle):
    con = sqlite3.connect(controle.caminho, timeout=30, isolation_level=None)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS alerta"
                    " (chave TEXT PRIMARY KEY, tentado_em REAL NOT NULL, enviado INTEGER NOT NULL DEFAULT 0)")
        yield con
    finally:
        con.close()


def _ultima_vez(programa: dict) -> float:
    """Antes do primeiro sinal, conta da ativação."""
    sinal = programa["ultimo_sinal"]
    return programa["criado_em"] if sinal is None else sinal


def _quem(cliente: dict, loja: dict) -> str:
    return f"loja {loja['nome']} ({cliente['nome']})"


def sinais(controle: Controle, cliente: dict, loja: dict, agora: float) -> dict:
    """"sinal" (programa sem sinal) e "arquivo" (arquivo parado), com os mesmos valores de
    `_situacao`. O painel usa isto para destacar as lojas: valor verdadeiro = a condição vale."""
    if not (cliente["ativo"] and loja["ativo"]):
        return {"sinal": False, "arquivo": False}
    quem = _quem(cliente, loja)
    situacao = {}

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
    datas = [d for d in datas if d is not None and 0 < d <= agora + FUTURO_ACEITO]
    if horas <= 0:
        situacao["arquivo"] = False
    elif not datas:
        situacao["arquivo"] = None
    else:
        situacao["arquivo"] = agora - max(datas) > horas * 3600 and (
            f"Mupa TCloud: o arquivo de preços da {quem} não muda há mais de {horas} h.")
    return situacao


def _situacao(controle: Controle, data_dir: str, cliente: dict, loja: dict, agora: float) -> dict:
    """Para cada tipo de aviso: o texto, se a condição vale; False, se não vale; None, se não dá para
    saber (o episódio fica como está)."""
    situacao = sinais(controle, cliente, loja, agora)
    if not (cliente["ativo"] and loja["ativo"]):
        return {**situacao, "retida": False}
    try:
        retida = Precos(data_dir, cliente["id"]).retida(loja["id"])
    except Exception as erro:
        logging.error("TCloud: não consegui ler os preços da loja %s (cliente %s): %s",
                      loja["id"], cliente["id"], erro)
        situacao["retida"] = None
    else:
        situacao["retida"] = retida is not None and (
            f"Mupa TCloud: a {_quem(cliente, loja)} tem uma versão de preços retida, esperando "
            "confirmação no painel. A tabela anterior continua valendo.")
    return situacao


def pendentes(data_dir: str, agora: float, inicio: float | None = None) -> list[Alerta]:
    """O que vale agora e pode ser mandado: episódio ainda não avisado e sem tentativa na última hora.
    Encerra os episódios que passaram. `inicio` é quando o laço de avisos começou: nos primeiros 15
    minutos o "sem sinal" fica como está, porque depois de uma queda do servidor todos os sinais são
    velhos com as lojas em ordem."""
    recem_iniciado = inicio is not None and agora - inicio < SEM_SINAL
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
                if recem_iniciado:
                    del situacao["sinal"]
                for tipo, texto in situacao.items():
                    chave = f"{tipo}:{loja['id']}"
                    if texto:
                        valem.append(Alerta(chave, texto))
                    elif texto is False:
                        passaram.append((chave,))
        except Exception as erro:
            logging.error("TCloud: avisos do cliente %s falharam: %s", cliente["id"], erro)
    with _avisados(controle) as con:
        # O episódio acaba; a hora da tentativa fica, para o mesmo aviso não repetir em seguida.
        con.executemany("UPDATE alerta SET enviado = 0 WHERE chave = ?", passaram)
        esperam = {linha[0] for linha in con.execute(
            "SELECT chave FROM alerta WHERE enviado OR tentado_em > ?", (agora - REENVIO,))}
    return [a for a in valem if a.chave not in esperam]


def _gravar_tentativa(data_dir: str, chave: str, agora: float, enviado: bool):
    with _avisados(Controle(data_dir)) as con:
        con.execute("INSERT OR REPLACE INTO alerta (chave, tentado_em, enviado) VALUES (?, ?, ?)",
                    (chave, agora, enviado))


def marcar_avisado(data_dir: str, chave: str, agora: float):
    """O envio deu certo: o episódio está avisado."""
    _gravar_tentativa(data_dir, chave, agora, True)


def avisar(data_dir: str, enviar, agora: float | None = None, inicio: float | None = None, ligado: bool = True):
    """Manda o que está pendente por `enviar(texto)`. O que falhar volta depois de 1 hora; a falha de um
    aviso não para os outros. Desligado (`ligado` falso), não manda nem marca, mas os episódios que
    passaram são encerrados, senão o próximo nunca seria avisado."""
    agora = time.time() if agora is None else agora
    alertas = pendentes(data_dir, agora, inicio)
    if not ligado:
        return
    for alerta in alertas:
        try:
            _gravar_tentativa(data_dir, alerta.chave, agora, False)  # antes: sem registro, não envia
            enviar(alerta.texto)
            marcar_avisado(data_dir, alerta.chave, agora)
        except Exception as erro:
            logging.error("TCloud: aviso %s falhou: %s", alerta.chave, erro)

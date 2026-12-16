"""Auditoria estática de segurança das rotas do app.py e do tcloud/ (não importa nada, não toca no banco).

Falha (exit 1) quando:
  1. existe rota SEM `@jwt_required()` que não esteja na lista `PUBLICAS` abaixo
     (`@jwt_required(optional=True)` conta como sem: atende quem não tem sessão);
  2. a lista `PUBLICAS` tem rota que não existe mais (lista velha esconde buraco novo);
  3. o código volta a ter um segredo padrão conhecido (JWT) ou uma chave de API literal;
  4. uma rota do tcloud/ fica sem guarda: a da API (tcloud/api.py) precisa de `@exige_programa`,
     `@exige_terminal` ou estar em `PUBLICAS_TCLOUD`; as demais (o painel), de `@jwt_required()`.
     Lá a guarda vem abaixo do `route` e o caminho é um texto literal, senão a conferência não vale.

Por que existe: o Swagger (/apidocs) ficou aberto pra internet sem ninguém perceber, e o segredo
JWT padrão permitia forjar token de admin. Rota pública nova precisa ser DECISÃO consciente:
adicione aqui, com o motivo, na mesma mudança que cria a rota.

Uso:  python scripts/auditoria_seguranca_rotas.py
"""
import ast
import os
import re
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(RAIZ, 'app.py')
TCLOUD = os.path.join(RAIZ, 'tcloud')

# rota -> motivo de ser pública
PUBLICAS = {
    '/': 'só redireciona para /configuracoes',
    '/sw.js': 'service worker do PWA (arquivo estático)',
    '/login': 'etapa 1 do login (senha); limitada por IP',
    '/definir-senha': 'página do link de convite (token secreto de uso único, 48h); POST limitado por IP',
    '/login/verificar': 'etapa 2 do login (código por e-mail); limitada por IP',
    '/terminal/token': 'troca a chave do terminal por token de 3600s; limitada por IP',
    '/configuracoes': 'GET devolve só o HTML do painel (sem segredos); o resto exige JWT dentro da função',
    '/miniatura/<pasta>/<arquivo>': 'miniatura de foto/arte pro painel; protegida por token/cookie via before_request, igual às fotos',
    '/produto-imagem/<codbar>': 'consulta dos terminais; protegida por token via before_request (EXIGIR_TOKEN_IMAGENS)',
    '/produto-imagem/<string:codbar>/gerar-arte': 'upload dos terminais; protegida por token via before_request',
}

# rota da API do TCloud (sem o prefixo /tcloud/v1) -> motivo de ser pública
PUBLICAS_TCLOUD = {
    '/saude': 'só diz que o serviço está no ar',
    '/agente/entrar': 'é onde o e-mail e a senha são conferidos (instalação do programa); limitada por IP',
    '/agente/ativar': 'exige o código de sessão de /agente/entrar, de uso único e curto',
    '/definir-senha': 'página do link de convite do cliente (token secreto de uso único, 48h)',
}


# Chaves que já estão no código/histórico do git e ainda dependem de rotação pelo dono da conta
# (o Google Custom Search e o TTS da Azure leem estas constantes direto). Não adicione novas.
LEGADAS_PENDENTES_DE_ROTACAO = ('AIzaSyDcgpSF', "AZURE_SUBSCRIPTION_KEY")


def _nome(dec):
    n = dec.func if isinstance(dec, ast.Call) else dec
    return n.attr if isinstance(n, ast.Attribute) else getattr(n, 'id', '')


def _exige_sessao(dec):
    """`@jwt_required()` de verdade: com `optional` (por nome ou na 1ª posição) a rota não está guardada."""
    if not isinstance(dec, ast.Call) or _nome(dec) != 'jwt_required':
        return False
    opcional = dec.args[:1] + [k.value for k in dec.keywords if k.arg == 'optional']
    return all(isinstance(v, ast.Constant) and v.value is False for v in opcional)


def auditar_tcloud():
    """(erros, rotas com guarda, rotas públicas) dos arquivos do tcloud/."""
    erros, protegidas, publicas = [], 0, set()
    for arquivo in sorted(f for f in os.listdir(TCLOUD) if f.endswith('.py')):
        api = arquivo == 'api.py'
        guardas = ('exige_programa', 'exige_terminal') if api else ('jwt_required',)
        guarda = (lambda d: _nome(d) in guardas) if api else _exige_sessao
        with open(os.path.join(TCLOUD, arquivo), encoding='utf-8') as f:
            arvore = ast.parse(f.read())
        for no in ast.walk(arvore):
            if not isinstance(no, ast.FunctionDef):
                continue
            nomes = [_nome(d) for d in no.decorator_list]
            for i, dec in enumerate(no.decorator_list):
                if not isinstance(dec, ast.Call) or nomes[i] not in ('route', 'get', 'post', 'put', 'patch', 'delete'):
                    continue
                if not (dec.args and isinstance(dec.args[0], ast.Constant)):
                    erros.append(f'tcloud/{arquivo}: rota de {no.name} sem caminho literal')
                    continue
                rota = dec.args[0].value
                if any(map(guarda, no.decorator_list[i + 1:])):  # acima do route a guarda não vale
                    protegidas += 1
                elif api and rota in PUBLICAS_TCLOUD:
                    publicas.add(rota)
                else:
                    pedido = ' ou '.join('@' + g for g in guardas)
                    erros.append(f'ROTA SEM GUARDA: tcloud/{arquivo} {rota}  ({no.name}) — use {pedido} abaixo do route')
    for rota in PUBLICAS_TCLOUD:
        if rota not in publicas:
            erros.append(f'PUBLICAS_TCLOUD desatualizada: {rota} não existe mais (ou agora tem guarda) — remova da lista')
    return erros, protegidas, sorted(publicas)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    fonte = open(APP, encoding='utf-8').read()
    arvore = ast.parse(fonte)
    publicas, protegidas = {}, 0
    for no in ast.walk(arvore):
        if not isinstance(no, ast.FunctionDef):
            continue
        rotas = [d.args[0].value for d in no.decorator_list
                 if isinstance(d, ast.Call) and _nome(d) == 'route' and d.args and isinstance(d.args[0], ast.Constant)]
        if not rotas:
            continue
        if any(map(_exige_sessao, no.decorator_list)):
            protegidas += len(rotas)
        else:
            for r in rotas:
                publicas[r] = no.name

    erros = []
    for rota, fn in sorted(publicas.items()):
        if rota not in PUBLICAS:
            erros.append(f'ROTA PÚBLICA NÃO AUTORIZADA: {rota}  ({fn}) — proteja com @jwt_required() ou justifique em PUBLICAS')
    for rota in PUBLICAS:
        if rota not in publicas:
            erros.append(f'PUBLICAS desatualizada: {rota} não existe mais (ou agora exige JWT) — remova da lista')

    if re.search(r"getenv\(\s*'JWT_SECRET_KEY'\s*,\s*'[^']+'", fonte):
        erros.append("JWT_SECRET_KEY com valor padrão literal no código")
    erros_tcloud, protegidas_tcloud, publicas_tcloud = auditar_tcloud()
    erros += erros_tcloud
    avisos = []
    padroes = r"(sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|getenv\('AZURE_SUBSCRIPTION_KEY',\s*'[0-9a-f]{32}')"
    for m in re.finditer(padroes, fonte):
        trecho = m.group(1)
        linha = fonte[:m.start()].count(chr(10)) + 1
        if any(trecho.startswith(p) or p in trecho for p in LEGADAS_PENDENTES_DE_ROTACAO):
            avisos.append(f'chave literal CONHECIDA (linha {linha}): {trecho[:12]}… — gire a chave no provedor e mova para Config/variável de ambiente')
        else:
            erros.append(f'chave de API literal NOVA no código (linha {linha}): {trecho[:12]}…')

    print(f'Rotas com JWT: {protegidas} | públicas: {len(publicas)}')
    for r, fn in sorted(publicas.items()):
        print(f'  pública  {r:55s} {PUBLICAS.get(r, "??")}')
    print(f'TCloud: rotas com guarda: {protegidas_tcloud} | públicas: {len(publicas_tcloud)}')
    for r in publicas_tcloud:
        print(f'  pública  {"/tcloud/v1" + r:55s} {PUBLICAS_TCLOUD[r]}')
    for a in avisos:
        print('  AVISO:', a)
    if erros:
        print('\nPROBLEMAS:')
        for e in erros:
            print('  -', e)
        return 1
    print('\nOK: nenhuma rota pública fora da lista.')
    return 0


if __name__ == '__main__':
    sys.exit(main())

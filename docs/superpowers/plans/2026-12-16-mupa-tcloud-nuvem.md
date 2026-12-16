# Mupa TCloud (etapa 1: nuvem, painel e contrato) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** O TCloud recebe o arquivo de preços de cada loja, responde o preço por EAN e é administrado pelo painel do Mupa Brain.

**Architecture:** Pacote `tcloud/` sem dependência do `app.py`. A API é um processo próprio (`tcloud_server.py`, gunicorn em `127.0.0.1:5070`, atrás do Caddy com HTTPS); o painel é um blueprint registrado no Mupa Brain. Os dois leem os mesmos SQLite em `instance/tcloud/` (um `controle.db` e um banco de preços por cliente).

**Tech Stack:** Python 3.11 (local) / 3.12 (servidor), Flask 3.1, Flask-JWT-Extended, `sqlite3` puro (sem SQLAlchemy), `unittest`, gunicorn (já instalado no servidor). **Nenhuma dependência nova.**

**Spec:** `docs/superpowers/specs/2026-12-16-mupa-tcloud-design.md`

## Global Constraints

- Trabalhar no branch `feat/tcloud`. **`git push` para `main` publica em produção sozinho** (auto-atualização a cada 5 min): só com autorização do usuário.
- Nada dentro de `tcloud/` importa `app.py` (importar o app carrega rembg e cria pastas e threads).
- Cliente e loja vêm **sempre da credencial** nas rotas `/tcloud/v1`; nunca de parâmetro, corpo ou endereço.
- Preços em centavos (inteiro) no banco; números com 2 casas no JSON.
- Segredos (senha, token, credencial): só hash no banco; nunca em log nem em mensagem.
- Retenção: mais de 30% da tabela atual removida ou com preço alterado. Primeira carga não retém.
- Limites: corpo descomprimido 50 MB; 10 versões aplicadas guardadas por loja; histórico 90 dias.
- Avisos: programa sem sinal há 15 min; versão retida; arquivo sem mudar há 24 h (por loja, 0 desliga).
- Textos de tela, mensagens e commits em português. Todo commit termina com `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Testes: `./venv/Scripts/python.exe -m unittest discover -s tests -v`.
- Antes de todo commit que cria ou altera rota: `./venv/Scripts/python.exe scripts/auditoria_seguranca_rotas.py`.

## Review Focus

1. O programa da loja reenvia o mesmo arquivo (queda no meio da resposta), inclusive duas vezes ao mesmo tempo: uma versão só, tabela íntegra (Tarefas 3 e 4).
2. Corpo gzip truncado ou que incha além de 50 MB: erro claro, tabela anterior intacta (Tarefa 4).
3. Códigos que só diferem em zeros à esquerda (`007` e `7`): nunca devolver o preço do produto errado (Tarefa 3).
4. Arquivo com BOM, Windows-1252 ou linhas em branco: acentos certos e nenhuma linha perdida (Tarefa 1).
5. Atrás do Caddy todo acesso chega de `127.0.0.1`: o limite de tentativas precisa contar o IP real (Tarefa 4).

## Arquivos

| Arquivo | Responsabilidade |
| --- | --- |
| `tcloud/pricefile.py` | Ler o arquivo do ERP |
| `tcloud/control.py` | Clientes, lojas, usuários, credenciais |
| `tcloud/prices.py` | Tabela de preços de um cliente, versões, consulta |
| `tcloud/catalog.py` | Foto e arte do EAN |
| `tcloud/api.py`, `tcloud_server.py` | API `/tcloud/v1` |
| `tcloud/panel.py` | Rotas `/admin/tcloud/*` |
| `tcloud/alerts.py`, `tcloud/servico.py` | Avisos e reinício do serviço |
| `templates/configuracoes.html`, `app.py` | Aba TCloud e ligação |

---

### Task 1: Leitor do arquivo de preços

**Files:**
- Create: `tcloud/__init__.py`, `tcloud/pricefile.py`, `tests/__init__.py`, `tests/tcloud/__init__.py`
- Test: `tests/tcloud/test_pricefile.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) Item(codigo: str, descricao: str, preco: int, promo: int | None, clube: int | None)`; `Recusada(linha: int, conteudo: str, motivo: str)`; `Leitura(itens: dict[str, Item], recusadas: list[Recusada], codificacao: str)`; `parse_money(texto: str) -> int | None` (centavos); `ler(dados: bytes) -> Leitura`; `ler_linhas(linhas: list[str]) -> Leitura`; `codigo_de(linha: str) -> str`.

As regras de preço copiam `parseMoney` e `parseProducts` de `C:\Users\rdpadmin\src\tc506-service\src\price-file.js`, para a nuvem e a loja lerem o mesmo arquivo do mesmo jeito (`preco = campo3 ?? campo4`).

- [ ] **Step 0:** `git checkout -b feat/tcloud`; commitar a spec e este plano (`git add docs/superpowers`, mensagem `docs: especificação e plano do Mupa TCloud`).
- [ ] **Step 1: Testes que falham**

```python
ARQ = b"codbar|descricao|valor|promo|vclube\r\n7891000100103|LEITE   |5,49|||x|y\r\n"

def test_cabecalho_nao_conta_e_campos_extras_sao_ignorados(self):
    l = ler(ARQ)
    self.assertEqual(l.itens["7891000100103"], Item("7891000100103", "LEITE", 549, None, None))
    self.assertEqual(l.recusadas, [])

def test_dinheiro(self):
    for txt, esperado in [("8,49", 849), ("8.49", 849), ("R$ 1.234,56", 123456), ("1,234.56", 123456),
                          ("1.299", 129900), ("12", 1200), ("0,01", 1), ("", None), ("abc", None)]:
        self.assertEqual(parse_money(txt), esperado, txt)

def test_promo_e_clube(self):
    i = ler(b"1|A|10,00|8,00|7,00|\n").itens["1"];  self.assertEqual((i.preco, i.promo, i.clube), (1000, 800, 700))
    self.assertIsNone(ler(b"2|B|10,00|10,00|0|\n").itens["2"].promo)

def test_recusadas_com_motivo_e_numero_da_linha(self):
    l = ler(b"|SEM CODIGO|1,00|\n1||1,00|\n2|B|abc|\n3|C|1,00|\n3|C NOVO|2,00|\n")
    self.assertEqual([(r.linha, r.motivo) for r in l.recusadas],
                     [(1, "sem código"), (2, "sem descrição"), (3, "preço inválido"), (5, "código repetido")])
    self.assertEqual(l.itens["3"].preco, 200)   # vale a última

def test_cotacoes_sao_ignoradas(self):
    self.assertEqual(ler(b"999998|DOLAR|5,34|\n999999|PESO|0,0061|\n").itens, {})

def test_bom_cp1252_e_linhas_em_branco(self):
    self.assertEqual(ler(b"\xef\xbb\xbf\r\n1|P\xc3\x83O|1,00|\r\n\r\n").itens["1"].descricao, "PÃO")
    l = ler("1|PÃO|1,00|\n".encode("cp1252"))
    self.assertEqual((l.itens["1"].descricao, l.codificacao), ("PÃO", "windows-1252"))

@unittest.skipUnless(os.path.exists(AMOSTRA), "sem o arquivo de exemplo")   # C:\Users\rdpadmin\Documents\PRICETAB.txt
def test_arquivo_real(self):
    l = ler(open(AMOSTRA, "rb").read())
    self.assertEqual((len(l.itens), len(l.recusadas)), (66882, 0))
```

- [ ] **Step 2:** rodar os testes. Esperado: FAIL (`No module named tcloud`).
- [ ] **Step 3: Implementar** as assinaturas acima. Linha que começa com `#` é ignorada. Cabeçalho = primeira linha não vazia cujos campos 3 e 4 não são preço e cujo código não é numérico. Arredondamento `ROUND_HALF_UP`.
- [ ] **Step 4:** testes passam. **Step 5:** commit `TCloud: leitor do arquivo de preços`.

### Task 2: Cadastro e credenciais

**Files:**
- Create: `tcloud/control.py`
- Test: `tests/tcloud/test_control.py`

**Interfaces:**
- Produces: `class Controle(data_dir: str)` com
  `criar_cliente(nome) -> int`, `clientes() -> list[dict]`, `definir_cliente_ativo(cliente_id, ativo: bool)`,
  `criar_loja(cliente_id, nome) -> int`, `lojas(cliente_id) -> list[dict]`, `loja(loja_id) -> dict | None`, `atualizar_loja(loja_id, nome=None, ativo=None, horas_sem_atualizar=None)`,
  `criar_usuario(cliente_id, email, nome) -> int`, `usuarios(cliente_id) -> list[dict]`, `criar_convite(usuario_id, agora=None) -> str` (48 h, uso único, o novo invalida o anterior), `definir_senha(token, senha, agora=None)` (levanta `ErroSenha(mensagem)`), `autenticar(email, senha) -> dict | None`,
  `criar_sessao(usuario_id, agora=None) -> str` (10 min), `consumir_sessao(token, agora=None) -> dict | None`,
  `criar_programa(loja_id, maquina) -> tuple[int, str]`, `programas(loja_id) -> list[dict]`, `programa_por_token(token) -> Acesso | None`, `registrar_sinal(programa_id, versao, arquivo_modificado_em, erro, agora=None)`, `revogar_programa(programa_id)`,
  `nova_credencial_terminal(loja_id) -> str` (revoga a anterior), `terminal_por_credencial(credencial) -> Acesso | None`.
  `@dataclass Acesso(id: int, cliente_id: int, loja_id: int, bloqueado: bool)` — `bloqueado` se cliente ou loja inativos.

Banco `controle.db` em modo WAL com `busy_timeout` 30 s. Senha: `werkzeug.security.generate_password_hash` (scrypt); regras iguais a `_validar_senha_nova` do `app.py` (10+, letras e números, sem o nome do e-mail), copiadas aqui. Tokens: `secrets.token_urlsafe(32)`, gravados como SHA-256.

- [ ] **Step 1: Testes que falham** (cada um com `tempfile.TemporaryDirectory`)

```python
def test_convite_define_senha_uma_vez(self):
    t = c.criar_convite(u, agora=1000)
    c.definir_senha(t, "senhaForte123", agora=1001)
    self.assertEqual(c.autenticar("TI@Loja.com ", "senhaForte123")["cliente_id"], cli)
    with self.assertRaises(ErroSenha): c.definir_senha(t, "outraSenha123", agora=1002)

def test_convite_expira_e_novo_invalida_o_anterior(self): ...  # agora + 48h+1 -> ErroSenha; t1 após t2 -> ErroSenha
def test_senha_fraca(self): ...                                # "curta1", "semnumeroaqui" -> ErroSenha
def test_token_de_programa_identifica_cliente_e_loja(self):
    _, tok = c.criar_programa(loja, "PC01")
    a = c.programa_por_token(tok);  self.assertEqual((a.cliente_id, a.loja_id, a.bloqueado), (cli, loja, False))
    c.revogar_programa(a.id);  self.assertIsNone(c.programa_por_token(tok))
def test_cliente_bloqueado(self): ...            # definir_cliente_ativo(False) -> a.bloqueado is True
def test_nova_credencial_revoga_a_anterior(self): ...
def test_segredos_nao_ficam_em_claro(self):
    bruto = b"".join(Path(d, f).read_bytes() for f in os.listdir(d))
    for segredo in (tok, credencial, "senhaForte123"): self.assertNotIn(segredo.encode(), bruto)
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Step 5:** commit `TCloud: clientes, lojas e credenciais`.

### Task 3: Tabela de preços por cliente

**Files:**
- Create: `tcloud/prices.py`
- Test: `tests/tcloud/test_prices.py`

**Interfaces:**
- Consumes: `pricefile.ler`, `ler_linhas`, `Item`.
- Produces: `class Precos(data_dir: str, cliente_id: int)` (arquivo `clientes/<id>.db`) com
  `aplicar_arquivo(loja_id, dados: bytes, agora=None) -> Resultado`,
  `aplicar_mudancas(loja_id, base: int, linhas: list[str], removidos: list[str], agora=None) -> Resultado` (levanta `BaseDiferente(versao_atual)`),
  `confirmar(loja_id, versao)`, `descartar(loja_id, versao)`, `restaurar(loja_id, versao)` (levantam `VersaoInvalida`),
  `versao_atual(loja_id) -> int` (0 sem carga), `retida(loja_id) -> int | None`, `versoes(loja_id, limite=20) -> list[dict]`, `recusadas(versao, limite=500) -> list[dict]`,
  `consultar(loja_id, codigo) -> dict | None` (`codigo, descricao, preco, promo, clube, atualizado_em`), `buscar(loja_id, termo, limite=50) -> list[dict]`, `codigos(loja_id) -> list[str]`.
  `@dataclass Resultado(estado, versao, versao_atual, total, novos, alterados, removidos, recusadas, motivo)`, `estado` ∈ `aplicada | retida | recusada | igual`.

Regras: cada versão aplicada ou retida guarda a tabela resultante compactada (é o que `confirmar` e `restaurar` usam; manter as 10 últimas aplicadas). Envio novo descarta a retida anterior. Conteúdo igual ao atual → `igual`, sem criar versão. Zero produtos válidos → `recusada`. "Alterado" para a retenção = `preco`, `promo` ou `clube` diferentes (só descrição não conta). Toda escrita numa transação `BEGIN IMMEDIATE`. Histórico grava o preço novo de cada item alterado e apaga o que passou de 90 dias.

- [ ] **Step 1: Testes que falham.** Auxiliar `arq(n, preco="1,00", inicio=1)` gera `n` linhas.

```python
def test_primeira_carga_aplica(self):        # arq(100) -> estado "aplicada", versao_atual 1, total 100
def test_reenvio_igual_nao_cria_versao(self):  # mesmo arquivo -> "igual", versao_atual continua 1
def test_retem_acima_de_30_por_cento(self):
    p.aplicar_arquivo(1, arq(100))
    r = p.aplicar_arquivo(1, arq(69))            # 31 removidos
    self.assertEqual((r.estado, p.versao_atual(1)), ("retida", 1));  self.assertIsNotNone(p.consultar(1, "100"))
    p.confirmar(1, r.versao);                    self.assertIsNone(p.consultar(1, "100"))
def test_exatamente_30_por_cento_aplica(self):   # arq(70) após arq(100) -> "aplicada"
def test_arquivo_sem_produto_valido_e_recusado(self):  # b"lixo\n" -> "recusada", tabela intacta
def test_envio_bom_descarta_a_retida(self): ...
def test_mudancas(self):
    p.aplicar_arquivo(1, arq(10))
    r = p.aplicar_mudancas(1, 1, ["3|NOVO NOME|2,00|"], ["4"])
    self.assertEqual((r.alterados, r.removidos, r.versao_atual), (1, 1, 2))
def test_mudancas_com_base_velha(self):          # base 0 após carga -> BaseDiferente, versao_atual == 1
def test_restaurar_volta_a_tabela(self):         # restaurar(1, v1) cria versão nova com o conteúdo da v1
def test_zeros_a_esquerda(self):
    p.aplicar_arquivo(1, b"000123|A|1,00|\n007|B|2,00|\n7|C|3,00|\n0007|D|4,00|\n")
    self.assertEqual(p.consultar(1, "123")["descricao"], "A")
    self.assertEqual(p.consultar(1, "007")["descricao"], "B")   # exato vence
    self.assertIsNone(p.consultar(1, "00007"))                  # ambíguo: não adivinha
def test_lojas_e_clientes_separados(self):       # carga na loja 1 do cliente 1 não aparece na loja 2 nem no cliente 2
def test_envios_simultaneos(self):
    # 2 threads, cada uma com sua instância, aplicando o mesmo arq(5000): uma "aplicada", outra "igual", versao_atual 1
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Step 5:** commit `TCloud: tabela de preços por cliente com retenção`.

### Task 4: API do programa da loja

**Files:**
- Create: `tcloud/api.py`, `tcloud_server.py`
- Test: `tests/tcloud/test_api_agente.py`

**Interfaces:**
- Consumes: `Controle`, `Precos`, `Resultado`.
- Produces: `create_app(data_dir: str, base_dir: str, jwt_secret: str, imagens_base: str, agora=time.time) -> Flask`; decoradores `exige_programa` e `exige_terminal` (colocam o `Acesso` em `flask.g.acesso`); `tcloud_server.app`.

| Rota (prefixo `/tcloud/v1`) | Entrada | Saída |
| --- | --- | --- |
| `GET /saude` | — | `{"ok": true}` |
| `POST /agente/entrar` | `{email, senha}` | `{sessao, cliente{id,nome}, lojas[{id,nome}]}`; 401; 429 após 10 falhas/min por IP |
| `POST /agente/ativar` | `{sessao, loja_id, maquina}` | `{token, loja{id,nome}}`; loja de outro cliente → 403 |
| `PUT /agente/tabela` | arquivo, `Content-Encoding: gzip` | `Resultado` (200; `recusada` → 422) |
| `POST /agente/mudancas` | JSON gzip `{base, linhas, removidos}` | `Resultado`; 409 `{codigo:"base_diferente", versao_atual}` |
| `POST /agente/sinal` | `{versao_programa, arquivo_modificado_em, erro}` | `{versao_atual, retida}` |
| `GET\|POST /definir-senha?token=` | formulário | página HTML simples |

Erros: `{codigo, mensagem}` com `nao_autorizado` 401, `cliente_bloqueado` 403, `muitas_tentativas` 429, `arquivo_invalido` 400, `arquivo_grande` 413. Descompactar em blocos e parar ao passar de 50 MB. `ProxyFix(x_for=1, x_proto=1)`. A página `definir-senha` fica aqui (e não no Mupa Brain) para a senha do cliente só trafegar em HTTPS.

`tcloud_server.py`: `data_dir = instance/tcloud`; segredo = `JWT_SECRET_KEY` do ambiente ou `instance/jwt_secret.key`; **sem segredo, encerra com erro** (nunca gera um novo); `imagens_base` de `TCLOUD_IMAGENS_BASE`.

- [ ] **Step 1: Testes que falham** (`app.test_client()`)

```python
def test_instalacao_completa(self):     # convite -> definir-senha -> entrar -> ativar -> PUT tabela => 200 "aplicada", total 100
def test_sem_token_e_token_revogado(self):       # 401 "nao_autorizado"
def test_cliente_bloqueado(self):                # 403 "cliente_bloqueado"
def test_nao_ativa_loja_de_outro_cliente(self):  # 403
def test_cliente_nao_escreve_no_outro(self):
    # token do cliente A com {"loja_id": loja_B, "cliente_id": B} no corpo de /mudancas: só a tabela de A muda
def test_gzip_truncado(self):    # 400 "arquivo_invalido", tabela anterior intacta
def test_bomba_gzip(self):       # gzip.compress(b"0"*(50*1024*1024+1)) -> 413 "arquivo_grande"
def test_base_diferente(self):   # 409 com versao_atual
def test_limite_conta_o_ip_real(self):
    for _ in range(10): entrar(senha="errada", ip="1.1.1.1")     # header X-Forwarded-For
    self.assertEqual(entrar(senha="errada", ip="1.1.1.1").status_code, 429)
    self.assertEqual(entrar(senha=certa, ip="2.2.2.2").status_code, 200)
def test_sinal(self):            # grava ultimo_sinal e devolve versao_atual / retida
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Step 5:** commit `TCloud: API do programa da loja`.

### Task 5: Consulta de preço pelos terminais

**Files:**
- Create: `tcloud/catalog.py`
- Modify: `tcloud/api.py`
- Test: `tests/tcloud/test_api_preco.py`

**Interfaces:**
- Consumes: `exige_terminal`, `Precos.consultar`.
- Produces: `catalog.ean_valido(codigo: str) -> bool` (8, 12, 13 ou 14 dígitos com dígito GS1); `catalog.imagens(base_dir, codigo, orientacao) -> tuple[str | None, str | None]` (caminhos `static/processed_images/<ean>.png` e `static/artes_geradas/<ean>[_vertical].webp`, só se o arquivo existir e o EAN for válido); rota `GET /tcloud/v1/preco/<codigo>?orientacao=horizontal|vertical`.

Resposta 200: `{encontrado, codigo, descricao, preco, preco_promocional, preco_clube, exibir_preco, foto_url, arte_url, atualizado_em}`; não encontrado: `{"encontrado": false}`. Preço normal ≤ 0,01: `exibir_preco false` e os três preços `null`. `descricao` é sempre a do ERP. URL = `imagens_base/<caminho>?token=<jwt>`, gerado com `flask_jwt_extended.create_access_token(identity="tcloud-loja-<id>", additional_claims={"tipo":"terminal"}, expires_delta=1h)` — o mesmo formato que o Mupa Brain já aceita nas imagens. Credencial inválida: 401; 30 falhas/min por IP → 429.

- [ ] **Step 1: Testes que falham**

```python
def test_preco(self):
    r = get("7891000100103").get_json()
    self.assertEqual((r["preco"], r["preco_promocional"], r["exibir_preco"]), (5.49, None, True))
def test_preco_de_um_centavo_nao_aparece(self):  # exibir_preco False, preco None, encontrado True
def test_nao_encontrado(self):                   # {"encontrado": False}
def test_cada_credencial_ve_so_a_sua_loja(self): # mesmo EAN, preços diferentes em duas lojas/clientes
def test_foto_so_com_ean_valido(self):
    # cria static/processed_images/7891000100103.png e .../123.png no base_dir temporário
    self.assertIn("/static/processed_images/7891000100103.png?token=", r["foto_url"]);  self.assertIsNone(r123["foto_url"])
def test_token_da_url_vale_no_mupa_brain(self):
    outro = Flask("x"); outro.config["JWT_SECRET_KEY"] = SEGREDO; JWTManager(outro)
    with outro.app_context(): self.assertEqual(decode_token(token)["tipo"], "terminal")
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Step 5:** commit `TCloud: consulta de preço pelos terminais`.

### Task 6: Rotas do painel

**Files:**
- Create: `tcloud/panel.py`
- Modify: `app.py` (registrar o blueprint antes do `if __name__ == '__main__'`; frases em `_descrever_acao`), `scripts/auditoria_seguranca_rotas.py`
- Test: `tests/tcloud/test_panel.py`

**Interfaces:**
- Produces: `panel.criar_blueprint(data_dir: str, base_dir: str, tcloud_url: str) -> Blueprint`; `app.py` usa `instance/tcloud` e `os.getenv('TCLOUD_URL', 'https://tcloud.mupa.app')`.

| Rota (prefixo `/admin/tcloud`), todas com `@jwt_required()` | Faz |
| --- | --- |
| `GET\|POST /clientes`, `PATCH /clientes/<id>` | listar (com lojas), criar, ativar/bloquear |
| `POST /clientes/<id>/lojas`, `PATCH /lojas/<id>` | loja, prazo de aviso |
| `POST /clientes/<id>/usuarios`, `POST /usuarios/<id>/convite` | usuário e link `<tcloud_url>/tcloud/v1/definir-senha?token=` |
| `GET /lojas/<id>` | programas, versões, `versao_atual`, `retida`, `total`, `sem_foto` |
| `POST /lojas/<id>/versoes/<v>/<confirmar\|descartar\|restaurar>` | decisão sobre a versão |
| `GET /lojas/<id>/versoes/<v>/recusadas`, `GET /lojas/<id>/produtos?q=` | linhas recusadas; busca de preço |
| `POST /lojas/<id>/credencial-terminal`, `POST /programas/<id>/revogar` | credencial (mostrada uma vez); revogar |

`sem_foto` = produtos cujo código não está no conjunto de arquivos de `static/processed_images` (listar a pasta uma vez).

- [ ] **Step 1: Testes que falham** (app Flask mínimo no teste, com `JWTManager` e o blueprint)

```python
def test_todas_as_rotas_exigem_sessao(self):   # para cada regra /admin/tcloud do url_map: status 401 sem token
def test_fluxo_cliente_loja_usuario(self):     # cria os três; link começa com tcloud_url + "/tcloud/v1/definir-senha?token="
def test_confirmar_versao_retida(self): ...
def test_versao_de_outra_loja_nao_confirma(self):  # 404
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar.
- [ ] **Step 4:** estender a auditoria: toda rota de `tcloud/panel.py` precisa de `@jwt_required()`; toda rota de `tcloud/api.py` precisa de `@exige_programa`, `@exige_terminal` ou estar em `PUBLICAS_TCLOUD = {'/saude', '/agente/entrar', '/agente/ativar', '/definir-senha'}` com o motivo.
- [ ] **Step 5:** testes e auditoria passam (exit 0). Commit `TCloud: rotas do painel`.

### Task 7: Aba TCloud no painel

**Files:**
- Modify: `templates/configuracoes.html`

**Interfaces:**
- Consumes: rotas da Task 6; funções `authHeaders`, `escHtml`, `toast`, `copiarTexto` já existentes.

Item "TCloud" na barra lateral (entre Artes e Acessos), `#tab-tcloud`, `loadTcloud()` no seletor de abas. Três níveis na mesma aba: **clientes** (cartões com lojas, novo cliente/loja/usuário, link para copiar, bloquear com `confirm()` dizendo "as lojas ficam sem consulta de preço"); **loja** (último sinal, máquina, total, sem foto, versões com Confirmar/Descartar/Restaurar e linhas recusadas, credencial do terminal mostrada uma vez, revogar programa, busca de preço). Usar as classes de cartão, tabela e botão do painel; texto vindo do servidor sempre por `escHtml`.

- [ ] **Step 1:** implementar a aba.
- [ ] **Step 2: Conferir no navegador** com `./venv/Scripts/python.exe app.py`: criar cliente "Teste", loja e usuário; enviar um arquivo com 100 linhas e depois um com 50 (chamando `Precos.aplicar_arquivo` num script do scratchpad); ver a versão retida, confirmar, restaurar. Conferir tema claro e escuro, 375 px sem rolagem horizontal da página e console sem erro novo. Apagar `instance/tcloud` ao fim.
- [ ] **Step 3:** commit `TCloud: aba no painel`.

### Task 8: Avisos e reinício do serviço

**Files:**
- Create: `tcloud/alerts.py`, `tcloud/servico.py`
- Modify: `app.py` (agendador de 60 s no `__main__`; chamar `reiniciar_tcloud()` em `_verificar_e_aplicar_atualizacao_github` antes de reiniciar)
- Test: `tests/tcloud/test_alerts.py`

**Interfaces:**
- Consumes: `Controle`, `Precos.retida`.
- Produces: `alerts.pendentes(data_dir, agora) -> list[Alerta(chave: str, texto: str)]`; `alerts.marcar_avisado(data_dir, chave, agora)`; `servico.reiniciar_tcloud(run=subprocess.run, plataforma=sys.platform)` — em Linux roda `systemctl try-restart mupa-tcloud`, sem levantar exceção.

Um aviso por episódio; só marca como avisado se `_enviar_texto_whatsapp` não falhar; quando a condição passa, o episódio é apagado. Cliente ou loja inativos não avisam. `horas_sem_atualizar = 0` desliga o aviso de arquivo parado.

- [ ] **Step 1: Testes que falham**

```python
def test_sem_sinal_avisa_uma_vez_e_rearma(self):  # +16 min -> 1 alerta; marcar -> 0; novo sinal -> 0; +16 min -> 1
def test_versao_retida_avisa(self): ...
def test_arquivo_parado(self):                    # 25 h -> 1; horas=0 -> nenhum
def test_bloqueado_nao_avisa(self): ...
def test_reinicio_so_no_linux(self):              # plataforma "win32" não chama run; "linux" chama ["systemctl","try-restart","mupa-tcloud"]
```

- [ ] **Step 2:** FAIL. **Step 3:** implementar. **Step 4:** PASS. **Step 5:** commit `TCloud: avisos e reinício na atualização`.

### Task 9: Contrato, serviço e publicação

**Files:**
- Create: `docs/tcloud/contrato.md`, `deploy/mupa-tcloud.service`, `deploy/Caddyfile.tcloud`
- Modify: `CLAUDE.md` (seção curta "Mupa TCloud": peças, onde ficam os dados, como publicar)

- [ ] **Step 1:** `contrato.md` com as rotas das Tasks 4 e 5, um exemplo de `curl` por rota e o formato das linhas de `/mudancas` (linhas cruas do arquivo; quem interpreta preço é o servidor). É o que as etapas 2 e 4 vão seguir.
- [ ] **Step 2:** unidade systemd: `WorkingDirectory=/opt/produtos-imgs`, `ExecStart=/opt/produtos-imgs/venv/bin/python -m gunicorn --workers 1 --threads 16 --timeout 120 --bind 127.0.0.1:5070 tcloud_server:app`, `Restart=always`, `Environment=TCLOUD_IMAGENS_BASE=http://2.25.239.153:5050`, saída em `logs/tcloud.log`. Bloco do Caddy:

```
tcloud.2-25-239-153.nip.io {
	import seguranca
	request_body {
		max_size 55MB
	}
	handle /tcloud/* {
		reverse_proxy 127.0.0.1:5070
	}
	handle {
		respond 404
	}
}
```

O nome `nip.io` já dá HTTPS sem esperar DNS; trocar por `tcloud.mupa.app` quando o registro existir.
- [ ] **Step 3:** todos os testes e a auditoria de rotas passam. Commit `TCloud: contrato e arquivos de publicação`.
- [ ] **Step 4: Publicar — só depois de o usuário autorizar.** (a) merge em `main` e push; (b) no servidor: copiar a unidade, `systemctl enable --now mupa-tcloud`, `TCLOUD_URL=https://tcloud.2-25-239-153.nip.io` na unidade `produtos-imgs`; (c) conferir a porta 5070 livre; backup do `/etc/caddy/Caddyfile`, acrescentar o bloco, `caddy validate --config /etc/caddy/Caddyfile` e só então `systemctl reload caddy` (o arquivo atende ARGOS e CRM).
- [ ] **Step 5: Conferir em produção:** `curl https://tcloud.2-25-239-153.nip.io/tcloud/v1/saude` → `{"ok":true}`; cliente de teste enviando o `PRICETAB.txt` → 66.882 produtos, anotando o tempo; consultar 3 EANs; bloquear o cliente de teste ao fim.

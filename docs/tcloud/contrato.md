# Mupa TCloud — contrato da API (`/tcloud/v1`)

Para quem escreve o programa da loja (Mupa TCServer) e o app do terminal de preço. O que está aqui
é o que o servidor faz (`tcloud/api.py`, `prices.py`, `pricefile.py`). Se o código e este documento
divergirem, vale o código: corrija o documento.

## Geral

- **Endereço:** `https://tcloud.2-25-239-153.nip.io/tcloud/v1` (depois de publicado; vai passar a
  `https://tcloud.mupa.app/tcloud/v1` quando o DNS existir). Deixe o endereço configurável e use
  sempre `https://`.
- **Respostas:** JSON em UTF-8, menos a página `/definir-senha`. Todas saem com
  `Cache-Control: no-store`. Ignore campos que não conhecer.
- **Autenticação:** `Authorization: Bearer <segredo>`. O cliente e a loja saem sempre do segredo;
  nenhuma rota aceita que você diga qual é a loja (só a ativação, entre as lojas do próprio cliente).

| Segredo | Quem usa | Como se consegue | Validade |
| --- | --- | --- | --- |
| Sessão de instalação | programa, na instalação | `/agente/entrar` | 10 minutos, um uso |
| Token do programa | programa da loja | `/agente/ativar` | até ser revogado no painel |
| Credencial do terminal | terminais da loja | painel (uma por loja; criar outra revoga a anterior) | até ser trocada |

O token do programa não abre `/preco`, e a credencial do terminal não abre `/agente/*`.

### Erros

Os erros da API saem como `{"codigo": "...", "mensagem": "..."}` (a mensagem pode ir para a tela).

| Status | `codigo` | Quando |
| --- | --- | --- |
| 400 | `arquivo_invalido` | Qualquer entrada malformada, não só o arquivo: JSON inválido, campo com tipo errado, falta de `Content-Encoding: gzip`, gzip incompleto |
| 401 | `nao_autorizado` | Segredo ausente, errado ou revogado; e-mail ou senha errados; sessão vencida ou já usada |
| 403 | `nao_autorizado` | Na ativação: a loja não é da sua conta (ou não existe) |
| 403 | `cliente_bloqueado` | Cliente ou loja bloqueados. O segredo continua valendo quando desbloquearem |
| 409 | `base_diferente` | Só em `/agente/mudancas`; traz também `versao_atual`. Mande o arquivo inteiro |
| 413 | `arquivo_grande` | Passou de um limite de tamanho ou de linhas |
| 429 | `muitas_tentativas` | Muitas falhas do mesmo IP. Sem `Retry-After`: espere 1 minuto |

Fora dessa tabela:

- **422** (envio recusado) **não** tem `codigo` nem `mensagem`: o corpo é o resultado do envio, com
  `"estado": "recusada"` e o texto em `motivo`.
- Endereço inexistente (404), método errado (405), falha do servidor (500) e respostas do proxy
  (502, 503, 404, 413) **não são JSON**. Decida pelo status antes de ler o corpo.

### Limites

| O quê | Limite |
| --- | --- |
| Arquivo em `/agente/tabela`, descompactado | 50 MB (52.428.800 bytes) |
| JSON de `/agente/mudancas`, descompactado | 10 MB (10.485.760 bytes) |
| Corpo compactado dessas duas rotas | o limite acima + 1 MB |
| Membros gzip emendados num corpo | 16 |
| Linhas do arquivo (contando cabeçalho e linhas vazias) | 500.000 |
| `linhas` + `removidos` em `/agente/mudancas` | 500.000 |
| Corpo de qualquer outra rota | 64 KB |
| `/agente/entrar` | 10 falhas por minuto por IP; depois disso responde 429 até para a senha certa |
| `/preco` | 30 credenciais erradas por minuto por IP → 429. A credencial certa **sempre** passa |

As rotas com token do programa não têm limite de tentativas.

## Instalação do programa da loja

Os exemplos usam:

```
BASE=https://tcloud.2-25-239-153.nip.io/tcloud/v1
```

`SESSAO`, `LOJA_ID` e `TOKEN` saem das respostas da instalação; `CREDENCIAL` (terminal) e `CONVITE`
(link de senha), do painel; `BASE_VERSAO` é a base descrita em `/agente/mudancas`.

### `GET /saude`

Sem autenticação. Só diz que o serviço está no ar.

```bash
curl "$BASE/saude"
```

```json
{"ok": true}
```

### `POST /agente/entrar`

Corpo JSON: `email` e `senha` (textos). O e-mail não diferencia maiúsculas.

```bash
curl -X POST "$BASE/agente/entrar" -H 'Content-Type: application/json' \
  -d '{"email": "ti@mercado.com.br", "senha": "SenhaDeExemplo123"}'
```

```json
{"sessao": "Xk3...", "cliente": {"id": 1, "nome": "Mercado Exemplo"},
 "lojas": [{"id": 1, "nome": "Loja Centro"}]}
```

`lojas` traz todas as lojas do cliente, inclusive as bloqueadas (a ativação delas responde 403).
Erros: 400, 401, 403 `cliente_bloqueado`, 413, 429. **Não guarde a senha.**

### `POST /agente/ativar`

Corpo JSON: `sessao` (texto), `loja_id` (número inteiro, não texto) e `maquina` (texto, nome do
computador; são guardados até 100 caracteres).

```bash
curl -X POST "$BASE/agente/ativar" -H 'Content-Type: application/json' \
  -d '{"sessao": "'"$SESSAO"'", "loja_id": '"$LOJA_ID"', "maquina": "PC-GERENCIA"}'
```

```json
{"token": "q9F...", "loja": {"id": 1, "nome": "Loja Centro"}}
```

- A sessão é consumida **mesmo quando a ativação falha** por 403: chame `/agente/entrar` de novo.
- Guarde o `token` protegido (no Windows, DPAPI). Ele não vence e não é mostrado de novo.
- Cada ativação cria um token novo e **não** revoga os anteriores (isso é feito no painel).

Erros: 400, 401 (sessão), 403 (os dois códigos), 413.

## Envio dos preços

Cada loja tem uma **versão atual** (a última aplicada). `versao_atual = 0` quer dizer que a loja ainda
não tem tabela. Os números de versão são inteiros opacos: não são sequenciais por loja; compare só
com igualdade.

`Content-Encoding: gzip` é **obrigatório** nas duas rotas de envio. O `Content-Type` não é conferido.

### `PUT /agente/tabela` — arquivo inteiro

O corpo são os bytes do arquivo do ERP, sem converter nada, compactados com gzip.

```bash
gzip -c PRICETAB.txt | curl -X PUT "$BASE/agente/tabela" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Encoding: gzip' --data-binary @-
```

```json
{"estado": "aplicada", "versao": 1, "versao_atual": 1, "total": 66882, "novos": 66882, "alterados": 0,
 "removidos": 0, "recusadas": 0, "motivo": null}
```

O arquivo inteiro **é** a tabela: produto que não está nele sai.

### Resultado de um envio

| Campo | O que é |
| --- | --- |
| `estado` | `aplicada`, `retida`, `igual` (200) ou `recusada` (422) |
| `versao` | a versão criada ou a que já existia; na recusada, só o registro das linhas recusadas |
| `versao_atual` | a versão que está valendo depois deste envio |
| `total` | produtos na tabela resultante do envio |
| `novos`, `alterados`, `removidos` | em relação à tabela atual; `alterados` inclui mudança só de descrição |
| `recusadas` | linhas recusadas neste envio (aparecem no painel) |
| `motivo` | texto quando `retida` ou `recusada`; senão `null` |

| `estado` | O que aconteceu | O que o programa faz |
| --- | --- | --- |
| `aplicada` | a tabela mudou | passa a usar este arquivo; `base = versao_atual` |
| `igual` | o envio dá a mesma tabela atual (também é a resposta a um reenvio do que já foi aplicado). Se havia uma retida, ela é descartada | passa a usar este arquivo; `base = versao_atual` |
| `retida` | espera alguém confirmar no painel; a tabela anterior continua valendo | mantém a tabela e a base anteriores; guarda este arquivo e o número em `versao` |
| `recusada` | nenhum produto válido no arquivo, ou as mudanças deixariam a tabela vazia; nada muda | mantém a tabela e a base anteriores; avisa na tela e só envia de novo quando o arquivo mudar |

**Retenção:** o envio fica retido quando (produtos removidos + produtos com preço, promoção ou preço
de clube diferentes) passa de **30%** dos produtos da tabela atual (exatamente 30% ainda é aplicado).
Produto novo e mudança só de descrição não contam. A primeira carga nunca é retida. Vale igual para
o arquivo inteiro e para mudanças.

Reenviar o mesmo arquivo enquanto ele está retido devolve a mesma `versao`. Um envio diferente
(de qualquer programa da loja) substitui a retida; um envio **recusado** não: a retida continua
esperando. Depois de alguém **descartar** no painel, reenviar o mesmo arquivo cria outra retida: envie
só quando o arquivo mudar.

Se um envio ficar sem resposta (queda de rede), **repita-o antes de interpretar o próximo `sinal`**:
sem a resposta o programa não sabe o número da versão, e um envio que foi aplicado pareceria uma
restauração feita no painel. Repetir é seguro: o arquivo inteiro repetido não cria versão nova;
mudanças repetidas depois de aplicadas respondem 409 e aí vai o arquivo inteiro.

### `POST /agente/mudancas` — só o que mudou

O corpo é um JSON compactado com gzip:

| Campo | Tipo | O que é |
| --- | --- | --- |
| `base` | inteiro | a `versao_atual` da **última aplicação** (`aplicada` ou `igual`, ou retida confirmada) |
| `linhas` | lista de textos | linhas **cruas** do arquivo, novas ou alteradas; quem interpreta preço é o servidor |
| `removidos` | lista de textos | códigos que saíram do arquivo |

Os três são obrigatórios (as listas podem ser vazias).

```bash
printf '%s' '{"base": '"$BASE_VERSAO"', "linhas": ["7891000100103|LEITE CONDENSADO 395G|7,99||"], "removidos": ["17"]}' \
  | gzip -c | curl -X POST "$BASE/agente/mudancas" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Encoding: gzip' --data-binary @-
```

Numa tabela grande (numa de 3 produtos, este mesmo envio ficaria retido pela regra dos 30%):

```json
{"estado": "aplicada", "versao": 2, "versao_atual": 2, "total": 66881, "novos": 0, "alterados": 1,
 "removidos": 1, "recusadas": 0, "motivo": null}
```

Quando a base não serve (409):

```json
{"codigo": "base_diferente", "mensagem": "Envie o arquivo inteiro.", "versao_atual": 2}
```

Como montar:

- As diferenças são contra o conteúdo da **última versão aplicada**, não contra o último arquivo
  enviado. Um envio retido ou recusado não vira base.
- Com uma versão **retida** pendente, `/agente/mudancas` responde **409 mesmo com a base certa**
  (`versao_atual` igual à base enviada). Mande o arquivo inteiro.
- Para cada código cujas linhas mudaram, mande **todas** as linhas desse código, na ordem do
  arquivo (código repetido: vale a última válida).
- Linha que ficou inválida vai em `linhas`, como está: uma **linha recusada tira o produto**, como
  aconteceria num envio inteiro.
- `removidos` compara o código exato (só os espaços são tirados): `"007"` não remove `"7"`.
- A ordem de aplicação é: `removidos`, depois as recusadas, depois as linhas válidas.
- Decodifique o arquivo pelas regras abaixo antes de pôr as linhas no JSON (sem BOM). Não mande o
  cabeçalho: aqui ele não é reconhecido e vira linha recusada.
- Sem tabela na nuvem (`versao_atual = 0`), mande o arquivo inteiro.
- **409** ou **413** → mande o arquivo inteiro em `/agente/tabela`.

Erros das duas rotas: 400, 401, 403, 413; `/agente/mudancas` também 409. 422 é o envio recusado.

### `POST /agente/sinal` — a cada minuto

Corpo JSON (sem gzip). Os três campos são opcionais, mas **mande sempre todos os que tiver**: o que
faltar é apagado no servidor.

| Campo | Tipo | O que é |
| --- | --- | --- |
| `versao_programa` | texto | versão do programa (até 50 caracteres) |
| `arquivo_modificado_em` | número | data de modificação do arquivo do ERP em **segundos** desde 1970 (no Node, `mtimeMs / 1000`) |
| `erro` | texto ou `null` | o erro local atual (até 500 caracteres), mostrado no painel |

```bash
curl -X POST "$BASE/agente/sinal" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"versao_programa": "1.0.0", "arquivo_modificado_em": 1797422400, "erro": null}'
```

```json
{"versao_atual": 2, "retida": null}
```

`retida` é o número da versão retida esperando confirmação, ou `null`. Depois de um envio retido:

| Resposta do sinal | Significa | O que o programa faz |
| --- | --- | --- |
| `retida` = o seu número | ainda esperando | nada |
| `retida: null` e `versao_atual` = o número retido | confirmaram no painel | passa a usar o arquivo retido; `base` = esse número |
| `retida: null` e `versao_atual` = a sua base | descartaram | continua como está |
| `retida` = outro número | a sua foi substituída por um envio mais novo (por exemplo, de um segundo programa na mesma loja) | esquece o arquivo retido; mantém a tabela e a base, e só envia quando o arquivo mudar |

Se `versao_atual` for outro número (nem a sua base, nem o número retido), alguém **restaurou** uma
versão antiga no painel, ou outro programa da loja enviou. Não há rota para
baixar a tabela da nuvem: a tabela local fica diferente até o arquivo mudar, quando as mudanças
recebem 409 e vai o arquivo inteiro. Não reenvie só por causa disso, ou a restauração é desfeita na
hora.

A Mupa recebe um aviso por WhatsApp quando a loja fica 15 minutos sem sinal, quando há uma versão
retida ou quando `arquivo_modificado_em` passa do prazo da loja (24 h por padrão; 0 desliga). Sem esse
campo, não há o aviso de arquivo parado; uma data mais de 1 dia no futuro (relógio errado no
computador) é ignorada. É um aviso por episódio, e o mesmo aviso nunca sai duas vezes em menos de
1 hora (o que falhar no envio é tentado de novo depois disso). Quando o serviço que avisa reinicia, o
"sem sinal" espera 15 minutos. A chave "Avisos do TCloud por WhatsApp" (painel: Configurações →
Notificações) desliga todos. O painel destaca "Sem sinal" e "Arquivo parado" nas lojas, pelas mesmas
regras, com a chave ligada ou não.

Erros: 400, 401, 403, 413.

## Regras de leitura do arquivo

O servidor lê o arquivo assim. O programa da loja tem que ler **igual**, para o preço respondido na
rede local ser o mesmo da nuvem.

1. **Codificação:** tira o BOM UTF-8 do começo. Se o arquivo inteiro for UTF-8 válido, é UTF-8; senão,
   o arquivo inteiro é Windows-1252 (os bytes `81 8D 8F 90 9D`, que não existem nele, viram U+FFFD).
2. **Linhas:** separadas por `LF` ou `CRLF`. Tira os espaços das pontas; linha vazia ou começada por
   `#` é ignorada.
3. **Campos:** separados por `|`: `código|descrição|preço|promoção|clube`. Cada um é aparado; do sexto
   em diante, ignorados; os que faltarem são vazios.
4. **Código:** todos os espaços são retirados. Fora isso, fica como veio (zeros à esquerda contam).
5. **Cabeçalho:** só a **primeira** linha útil. É cabeçalho (ignorado) quando o 3º e o 4º campos não são
   preço **e** o código não é só dígitos.
6. **Cotações:** códigos `999998` e `999999` são ignorados.
7. **Preço normal:** o 3º campo; se ele não for um preço, o 4º.
8. **Recusadas**, nesta ordem: sem código; sem descrição; preço inválido.
9. **Código repetido:** vale a última linha válida (a repetição é listada como recusada). Uma linha
   inválida depois de uma válida do mesmo código não tira o produto no arquivo inteiro.
10. **Promoção:** o 4º campo, só se o 3º for um preço, o 4º for um preço diferente de zero e os dois
    forem diferentes em centavos. Não se exige que a promoção seja menor.
11. **Clube:** o 5º campo, se for um preço diferente de zero.

### Preço em centavos

1. Retira `R$` (maiúsculo ou minúsculo) e todos os espaços.
2. Tem que casar com `^[0-9][0-9.,]*$` (sem sinal).
3. Com vírgula **e** ponto: o último é o decimal e o outro é milhar (o decimal só pode aparecer uma vez).
4. Só vírgula: é o decimal (duas vírgulas: inválido). `1,299` é 1,299 → 130 centavos.
5. Só ponto: é **milhar** se houver mais de um ponto, ou se sobrarem exatamente 3 dígitos depois dele
   e houver até 3 antes (`1.299` = R$ 1.299,00); senão é decimal (`8.49`, `1234.567`).
6. Acima de 999999,99 é inválido.
7. Centavos = `Math.round(valor * 100)` sobre o número de ponto flutuante (`1,005` → 100, não 101).

| Texto | Centavos |
| --- | --- |
| `8,49`, `8.49`, `R$ 8,49` | 849 |
| `1.234,56`, `1,234.56` | 123456 |
| `1.299` | 129900 |
| `1,299` | 130 |
| `12` | 1200 |
| `-1`, `abc`, vazio | não é preço |

### Consulta por código (vale também na rede local)

1. Tira os espaços do código pedido.
2. Código **exato**.
3. Sem o exato: o produto cujo código é igual ignorando zeros à esquerda, **só se for um único**.
   Dois ou mais: não encontrado.

E, na tela: preço normal de **R$ 0,01 ou zero** → o produto aparece e **nenhum** preço é mostrado.
Promoção ou clube de R$ 0,01 também não são mostrados.

### Diferenças para o `price-file.js` do TC Mupa atual

O leitor do servidor partiu dele (a conta do preço e a regra da promoção são iguais), mas os dois
**não** leem igual. Para o programa da loja, ajustar:

| Ponto | `price-file.js` hoje | Regra do TCloud |
| --- | --- | --- |
| Fallback de codificação | `latin1` (os bytes 80–9F saem errados) | tabela Windows-1252 de verdade |
| Preço de clube (5º campo) | não lê | lê |
| `999998` e `999999` | entram como produto | ignorados |
| Busca sem zeros à esquerda | escolhe um quando há mais de um candidato; também descarta letras do código pedido | só se for um único; só tira espaços |
| Preço de R$ 0,01 ou zero | mostra | não mostra |

Também no programa (da especificação): ele espera o arquivo parar de mudar antes de ler; a tabela
local só troca quando o servidor aplica a versão; sem internet, aplicar a mesma regra dos 30% e
segurar o arquivo suspeito até a conexão voltar.

## Terminal de preço

### `GET /preco/<codigo>?orientacao=horizontal|vertical`

Autenticação: credencial do terminal. Codifique o código na URL (código com `/` não é consultável).
`orientacao` só muda a arte; o padrão (e qualquer valor diferente de `vertical`) é horizontal.

```bash
curl "$BASE/preco/7891000100103?orientacao=vertical" -H "Authorization: Bearer $CREDENCIAL"
```

```json
{"encontrado": true, "codigo": "7891000100103", "descricao": "LEITE CONDENSADO 395G",
 "preco": 7.99, "preco_promocional": null, "preco_clube": null, "exibir_preco": true,
 "foto_url": "http://2.25.239.153:5050/static/processed_images/7891000100103.png?token=eyJ...",
 "arte_url": "http://2.25.239.153:5050/static/artes_geradas/7891000100103_vertical.webp?token=eyJ...",
 "atualizado_em": 1797422460.52}
```

Produto que não está na tabela da loja (status **200**, não 404):

```json
{"encontrado": false}
```

| Campo | Tipo | Observação |
| --- | --- | --- |
| `encontrado` | booleano | quando `false`, não vem mais nada |
| `codigo` | texto | o código **do ERP**, que pode diferir do digitado nos zeros à esquerda |
| `descricao` | texto | a do ERP |
| `preco` | número ou `null` | em reais (`8.49`; pode vir `8.0`): formate com 2 casas. `null` só quando `exibir_preco` é `false` |
| `preco_promocional` | número ou `null` | `null` sem promoção, promoção de até R$ 0,01 ou `exibir_preco` falso |
| `preco_clube` | número ou `null` | idem para o preço de clube |
| `exibir_preco` | booleano | `false` = preço normal de R$ 0,01 ou zero: mostre o produto sem preço nenhum |
| `foto_url` | texto ou `null` | foto PNG do produto |
| `arte_url` | texto ou `null` | arte WEBP (1280x800, ou 1200x1920 na vertical); não traz preço |
| `atualizado_em` | número | quando este produto mudou pela última vez na nuvem, em segundos desde 1970 (UTC), com fração |

**Imagens:** `foto_url` e `arte_url` vêm `null` quando o arquivo não existe no Mupa Brain (a consulta
não dispara busca nem geração) ou quando o código não é um EAN de produto: 8, 12, 13 ou 14 dígitos,
com dígito verificador certo, 8 ou mais dígitos depois dos zeros à esquerda e fora das faixas de uso
da loja (com 8 dígitos, começados por `2`; com 12 ou 13, completados com zero até 13, começados por
`2`, `02` ou `04`). Elas podem vir mesmo com `exibir_preco` falso.

As imagens vêm em `http://`: o app precisa permitir tráfego sem cifra para esse endereço.

- O `?token=` vale **1 hora** e muda a cada consulta. Baixe logo; guarde a imagem em cache pelo
  caminho **sem** o token. Não grave a URL com o token em log.
- **A imagem muda sem o caminho mudar** (arte trocada ou refeita, foto errada ou imprópria
  substituída). Guarde o `ETag` e o `Last-Modified` junto da cópia e revalide com `If-None-Match` /
  `If-Modified-Since`, sempre na URL da consulta mais recente (o token antigo vence): **304** = a cópia
  continua valendo; 200 = troque. O servidor deixa reaproveitar sem perguntar por 2 minutos
  (`Cache-Control: max-age=120`).
- `foto_url` ou `arte_url` `null`: **apague** a cópia guardada daquela imagem e não a mostre.
- O Mupa Brain limita o download de fotos a 600 por minuto por loja (status 429). Revalidação (com um
  dos dois cabeçalhos) não conta.

Erros: 401, 403 `cliente_bloqueado`, 429 (só com credencial errada).

## Página `/definir-senha` (navegador)

Não é para o programa nem para o app: é o link que a Mupa gera no painel para o usuário do cliente
criar a senha (10 caracteres ou mais, com letras e números, sem a parte antes do `@` do e-mail). Vale
48 horas, um uso; gerar outro link invalida o anterior. Responde HTML: 200, ou 400 com a explicação.

Definir a senha encerra as sessões de instalação que o usuário tinha abertas. No painel da Mupa,
**Desativar** um usuário apaga a senha, os links e essas sessões: `/agente/entrar` passa a responder
401, e um link novo reativa. Os programas já ativados continuam valendo até serem revogados.

```bash
curl "$BASE/definir-senha?token=$CONVITE"
curl -X POST "$BASE/definir-senha" --data-urlencode "token=$CONVITE" \
  --data-urlencode 'senha=SenhaDeExemplo123' --data-urlencode 'senha2=SenhaDeExemplo123'
```

# Mupa TCloud — especificação

Data: 16/12/2026. Aprovada pelo usuário ("pode seguir") com base no documento
[Mupa TCloud — desenho inicial e dúvidas](https://claude.ai/artifact/SQf7N19sZq8WYUPSv9yqgr).
Itens marcados **(decisão minha)** não foram discutidos um a um: revisar.

## Intenção

O cliente instala na própria máquina o **Mupa TCServer**, entra com a conta dele e aponta o
arquivo de preços que o ERP já gera. Cada mudança no arquivo sobe para o **Mupa TCloud**
(dentro do Mupa Brain), e os terminais de preço consultam ali. **Cada cliente tem a própria
tabela e nunca vê a de outro.**

## Metas

- Preço do ERP disponível no terminal em até 1 minuto.
- Separação física dos preços por cliente.
- Um arquivo ruim nunca apaga a tabela boa.
- A loja continua consultando preço sem internet (pela rede local).

## Não são metas (nesta versão)

- Outros formatos de arquivo além do abaixo (o leitor deve ser trocável).
- Etiqueta de balança (peso/preço dentro do código).
- Cotações de moeda (linhas 999998/999999 são ignoradas).
- Cobrança automática; cadastro pelo próprio cliente.
- Linux e Windows anterior ao 10 / Server 2016.

## Seria fracasso se

- Um cliente vir preço de outro.
- A tela mostrar preço velho sem ninguém saber que o envio parou.
- Instalar o TCloud exigir mudar o ERP.

## Restrições do que já existe

- Mupa Brain: Flask + SQLite, `app.py` com ~8.000 linhas, roda como `python app.py` (servidor de
  desenvolvimento) no serviço `produtos-imgs`, porta 5050, VPS de 2 vCPU e 7,8 GB, com histórico
  de falta de memória. Há auto-atualização por `git pull`.
- HTTPS: o servidor tem um Caddy com hosts do ARGOS; o Mupa Brain é acessado em HTTP puro.
- TC Mupa (`C:\Users\rdpadmin\src\tc506-service`, Node): já é serviço do Windows com bandeja,
  instalador, painel local, login e leitor do arquivo (`src/price-file.js`, relê quando muda).
  A instalação como serviço nunca foi executada em uma máquina (doc de 16/11/2026) e o `.exe`
  não é assinado.
- Device Tools (`C:\Users\rdpadmin\src\PACOTE_ARGOS\ARGOS_Device_Tools`, Electron).
- App Android (`C:\Users\rdpadmin\src\mplayer`): já tem a integração `integra-tcserver`
  (HTTP `GET /barcode?param=<ean>`). O repositório tem mudanças não commitadas.

## Formato do arquivo

`código|descrição|preço|preço_promocional|preço_clube|...` — UTF-8 (ou Windows-1252), `|`, CRLF.
Exemplo real: 66.884 produtos, 6,8 MB, cabeçalho `codbar|descricao|valor|promo|vclube`, 14 campos
por linha (do 6º em diante: ignorados).

- O ERP regrava o arquivo inteiro: **código que sumiu sai da tabela**.
- Preço promocional preenchido: mostrar os dois; vale enquanto estiver no arquivo.
- `vclube` preenchido: preço de clube, mostrado à parte.
- Preço normal de R$ 0,01 ou zero: o produto é encontrado, mas **o preço não é mostrado**.
- Código: guardar como veio; na consulta, achar também sem os zeros à esquerda.
- Linha sem código, descrição ou preço válido: listada como recusada, com o motivo.
- Código repetido no mesmo arquivo: vale a última linha, e a repetição é listada **(decisão minha)**.

## Caminhos considerados

| Caminho | Ganha | Perde |
| --- | --- | --- |
| Só nuvem | Mais simples | Sem internet, só o cache do terminal |
| **Híbrido (escolhido)** | Preço não para; painel central | Mais trabalho no programa da loja |
| Local com espelho na nuvem | Independe da internet | Nuvem vira relatório; suporte loja a loja |

Onde guardar preços: tabela única com coluna de cliente; **um arquivo SQLite por cliente
(escolhido)**; Postgres com regra por linha.

Programa da loja: novo do zero; dentro do Device Tools (só roda aberto, leva ADB e reset de
fábrica); **a partir do TC Mupa (escolhido)**, com o Device Tools só instalando e mostrando estado.

## Peças

### 1. TCloud (repositório `produtos-imgs`)

- Pacote próprio `tcloud/` (não crescer o `app.py`): armazenamento, leitura do arquivo,
  aplicação de versão, API do programa de loja e dos terminais.
- **API em processo separado** (serviço `mupa-tcloud`, mesmo servidor, porta local, atrás do Caddy
  com HTTPS). Assim uma queda ou reinício do catálogo não derruba o preço.
- **Painel** dentro do Mupa Brain (aba "TCloud" em `/configuracoes`), com o login e o 2FA que já
  existem. As rotas do painel usam o mesmo pacote.
- Endereço: subdomínio próprio (ex.: `tcloud.mupa.app`); exige DNS criado pelo usuário.

Dados:

- `instance/tcloud/controle.db`: clientes (ativo/bloqueado), lojas, usuários do cliente (senha só
  como hash scrypt), programas de loja (hash do token, máquina, versão, último sinal, revogado),
  credenciais de terminal (hash, loja, revogado).
- `instance/tcloud/clientes/<id>.db`: produtos por loja (preços em centavos), versões recebidas
  (quando, hash, contagens, estado aplicada/retida/descartada), linhas recusadas, histórico de
  preços por 90 dias.
- Os arquivos das últimas 10 versões de cada loja ficam guardados comprimidos, para voltar
  atrás **(decisão minha: 10)**.

Regras de separação:

- Cliente e loja vêm **sempre da credencial**, nunca de parâmetro, corpo ou endereço.
- O catálogo compartilhado guarda nome, foto e arte; preço de cliente nunca entra nele.
- Descrições de clientes só alimentam o catálogo comum depois de previsto em contrato
  (desligado por padrão).

Proteção contra arquivo ruim (decidida no servidor):

- Arquivo sem nenhum produto válido: recusado.
- Versão que removeria ou mudaria o preço de mais de 30% da tabela atual: fica **retida** até
  alguém confirmar no painel; a tabela anterior continua valendo. A primeira carga não é retida.
- Corpo limitado a 50 MB descomprimidos.

Avisos, no painel e por WhatsApp pelo canal que o Mupa Brain já usa: programa de loja sem sinal por
mais de 15 minutos; versão retida; **arquivo do ERP sem mudar há mais de 24 horas** (prazo por loja,
ajustável, 0 desliga). **(decisão minha: 15 minutos, 24 horas, e aviso só para a Mupa)**

Contas: só a Mupa cria cliente, loja e usuário; a senha é definida por link de uso único, como no
painel atual. Cobrança por loja, com bloqueio manual. Cliente bloqueado não envia nem consulta
**(decisão minha: confirmar antes de ligar, porque a loja fica sem preço)**.

### 2. Contrato entre o programa de loja, os terminais e o TCloud

Todas as rotas em `/tcloud/v1`, só HTTPS, JSON, limite de tentativas por IP nas que aceitam senha.

| Rota | Quem chama | Faz |
| --- | --- | --- |
| `POST /agente/entrar` | instalação | e-mail + senha do cliente; devolve as lojas e um código de sessão curto |
| `POST /agente/ativar` | instalação | sessão + loja + nome da máquina; devolve o token do programa |
| `PUT /agente/tabela` | programa | arquivo inteiro, gzip; responde aplicada, retida ou recusada, com contagens |
| `POST /agente/mudancas` | programa | versão base + itens novos/alterados + removidos; se a base não bate, 409 e o programa manda o arquivo inteiro |
| `POST /agente/sinal` | programa, a cada minuto | versão instalada, data do arquivo, erro local |
| `GET /preco/<ean>` | terminal | `encontrado`, `descricao`, `preco`, `preco_promocional`, `preco_clube`, `exibir_preco`, `foto_url`, `arte_url`, `atualizado_em` |

- O token do programa é aleatório, guardado no servidor só como hash, ligado a um cliente e uma
  loja, revogável no painel. No Windows é protegido com DPAPI. A senha não é guardada.
- A credencial do terminal é **uma por loja**, criada no painel, informada na configuração do app e
  revogável **(decisão minha)**.
- `descricao`: **nesta versão, sempre a do ERP** **(decisão minha)**. A regra aprovada é usar o nome
  do catálogo Mupa quando conferido, mas o catálogo não tem marca de "nome conferido"; criar essa
  marca e a revisão de nomes fica para depois.
- `foto_url`/`arte_url`: as imagens continuam no Mupa Brain, com a proteção que já têm. O TCloud
  entrega o endereço já com um token de terminal de 1 hora (`?token=`, que o Mupa Brain aceita hoje),
  então o terminal usa uma credencial só **(decisão minha; conferir o formato do token no plano)**.
- Foto do catálogo só é ligada a um produto quando o código é um EAN com dígito verificador válido,
  para um código interno não puxar a foto de outro produto **(decisão minha)**.

### 3. Mupa TCServer (a partir do TC Mupa)

- É a **próxima versão do TC Mupa**, um programa só: o TCloud entra como opção a mais e o que ele
  já faz continua **(decisão minha)**.
- Com o TCloud ligado, a tabela local (TC 506M e reserva do Android) só troca depois que o servidor
  aplica a versão. Versão retida ou recusada mantém a anterior. Sem internet, o programa aplica a
  mesma regra dos 30% e segura o arquivo suspeito até a conexão voltar **(decisão minha)**.
- Entrada com a conta do cliente e escolha da loja; caminho do arquivo local ou de rede.
- Espera o arquivo parar de mudar antes de ler; envia só o que mudou; reenvia o inteiro quando
  necessário; guarda o último estado enviado para sobreviver a reinício.
- Usa o proxy do Windows quando houver.
- Continua atendendo o TC 506M.
- Responde os terminais Android na rede local quando a internet cair, com a última tabela lida
  do arquivo.

### 4. Device Tools

Botão "Mupa TCloud": baixar o instalador, instalar no computador e ver o estado do serviço.

### 5. App Android

Integração nova `integra-tcloud`: consulta `GET /preco/<ean>`, com o cache que já existe e, sem
internet, o Mupa TCServer da rede local.

## Ordem de entrega (um plano por etapa)

1. TCloud (nuvem + painel + contrato).
2. Mupa TCServer.
3. Botão no Device Tools.
4. Integração no app Android.
5. Piloto em uma loja, ao lado do TC Server da Gertec, comparando preços.
6. Reserva pela rede local no Android e painel de leitura para o cliente.

## Fica a cargo de quem constrói

Organização interna do pacote, nomes de tabelas e colunas, desenho das telas seguindo o painel
atual, escolha do servidor WSGI (o `gunicorn` já está nas dependências) e a estrutura dos testes.

## Pendências com o usuário (não travam a etapa 1)

- Criar o DNS do subdomínio do TCloud.
- Quantidade esperada de lojas no primeiro ano (dimensionamento).
- Teto mensal para busca de fotos (95% dos EANs do exemplo não têm foto).
- Confirmar o efeito do bloqueio de um cliente.
- De quanto em quanto tempo o ERP gera o arquivo, e se o cliente também recebe os avisos.

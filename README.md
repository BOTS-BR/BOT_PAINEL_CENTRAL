# Painel Central de Bots

Plataforma multi-cliente de bots de vendas no Telegram, em Python, rodando
em **um único serviço** (um único processo) na Railway — capaz de hospedar
**milhares de bots de clientes** sem precisar criar um serviço novo para
cada cliente.

A dona da plataforma tem um **bot principal**. O cliente conversa com esse
bot e cria o bot dele (com o token que ele mesmo gera no BotFather). Ao
criar, ele ganha **5 minutos de teste grátis com acesso total** ao bot
dele — `/start`, `/admin`, personalizar e até vender — para ver se gostou.
Passados os 5 minutos sem pagar, o bot **trava por completo** (não vende,
o dono não mexe em nada, clientes finais também bloqueados) e só volta
quando ele paga **uma taxa única de ativação permanente** (padrão
**R$ 10,00**, editável pela dona; se o valor mudar, quem ainda não pagou
vê o valor novo nos lembretes e no próximo Pix gerado). Pagou uma vez,
nunca mais paga: sem mensalidade, bot online para sempre dentro da mesma
plataforma. Cada cliente configura tudo sozinho no próprio bot:
produtos, estoque, preços e a conta Pix dele. Uma pessoa pode ter
**quantos bots quiser** — cada bot paga a sua própria taxa única.

---

## Tipos de bot

Cada bot de cliente é montado combinando módulos:

| Módulo | O que faz |
| --- | --- |
| **Store** | Loja de telas/streaming/assinaturas, com estoque e entrega **manual ou automática** |
| **Recargas** | Recarga de celular (Vivo, Claro, Tim etc.), sem estoque — o cliente final informa o número |
| **Gigas** | Venda de pacotes de dados/gigas |
| **eSIM** | Chip virtual (eSIM) Vivo, Claro e Tim — linha de verdade sem cartão físico, ativada por QR Code ou código; nome/valor personalizáveis, estoque de QR Codes/códigos e lista de aparelhos compatíveis no bot |

Combinações prontas oferecidas na criação, por exemplo:

- só **Store**
- só **Recargas**
- só **Gigas**
- só **eSIM**
- **trio**: Recargas + Gigas + eSIM
- **completo**: os quatro módulos juntos

---

## Arquitetura

- **Um processo só.** O `main.py` sobe um servidor HTTP que atende o bot
  principal e **todos** os bots dos clientes ao mesmo tempo. Não existe um
  serviço/processo por cliente.
- **Webhook multiplexado.** O Telegram entrega as mensagens de cada bot
  numa rota própria, identificada por um segredo:
  - Bot principal: `POST /webhook/master/<segredo>`
  - Bot de cada cliente: `POST /webhook/tenant/<id>/<segredo>`
  - Saúde do serviço: `GET /health`
- **SQLite em modo WAL**, gravado na pasta `DATA_DIR` (na Railway, o volume
  montado em `/data`). Todas as tabelas de clientes carregam `tenant_id`,
  então os dados de cada cliente ficam isolados: produtos, estoque,
  carteira/saldo e configuração Pix de um não aparecem para o outro.
- **Segredos criptografados.** Os tokens dos bots dos clientes e as
  credenciais Pix deles são guardados no banco **criptografados com
  Fernet** (biblioteca `cryptography`), usando a chave `ENCRYPTION_KEY`.
  Quem olhar o banco não vê token nem credencial em texto puro.
- **Polling só para teste local.** Em produção é sempre webhook. O modo
  polling existe apenas para desenvolver/testar na sua máquina, sem
  precisar de URL pública.

---

## Fluxo do cliente

1. **Canal obrigatório** — ao abrir o bot principal, o cliente precisa
   entrar no canal de notificações da plataforma antes de usar os botões.
   O bot confere se ele é membro do canal. Na **primeira vez** que ele
   passa na verificação, o canal recebe um post de "novo usuário" com
   nome/@ e data/hora (uma única vez por usuário).
2. **Wizard de criação** — passo a passo guiado:
   - instruções para criar o bot no **@BotFather** (o username precisa
     terminar em `bot`);
   - colar o **token** do bot criado;
   - escolher o **tipo** do bot (store/recarga/gigas/eSIM e combinações);
   - informar o **nome de vendas** do bot;
   - enviar uma **imagem** opcional (usada como boas-vindas do bot — veja
     as limitações abaixo);
   - informar um **@ de suporte** opcional (para tickets/atendimento).
3. **Teste grátis de 5 minutos** — assim que o token é conectado, começa o
   teste com **acesso total** ao bot dele (vender, `/admin`, personalizar).
   O dono vê o horário em que o teste termina e recebe um aviso quando
   falta 1 minuto.
4. **Trava + lembretes** — acabou o teste sem pagar, o bot trava por
   completo. Chega lembrete no bot principal **no fim do teste, 1h depois
   e então a cada 24h** (intervalo editável no ADM da dona, em
   **⏰ Lembretes**), sempre com o valor atual da taxa, as instruções de
   pagamento único/permanente e dois botões: **Pagar agora** (gera o Pix
   no bot principal) e **Desistir e excluir a criação** (para os lembretes;
   voltar depois com o mesmo bot não ganha outro teste grátis).
5. **Pagamento da taxa única** — Pix da taxa de ativação (padrão R$ 10,00)
   pelos mesmos gateways: **Mercado Pago, MisticPay ou WyzeCash**. Pode
   pagar durante ou depois do teste. É **uma vez só, permanente**: sem
   mensalidade. Ao Pix é somada a **taxa de processamento** (padrão
   R$ 1,60, editável/zerável no ADM), para a dona receber a taxa líquida;
   ela só aparece na tela do Pix gerado, com a composição
   (ativação + processamento = total).
6. **Ativação automática** — pagou, o bot dele ativa na hora, para sempre.
   O canal de notificações recebe um post bonito de "novo bot contratado",
   com tipo do bot, data e hora. **Só dois eventos postam no canal:**
   usuário novo que passou na verificação e contratação com taxa paga.
   Criar bot/iniciar teste não posta, e ativação manual gratuita
   (cortesia) também não.
7. **PDF de instruções** — o cliente recebe um PDF por tipo de bot,
   explicando como usar o bot (`/start` para os clientes dele e `/admin`
   para ele administrar produtos, estoque e Pix).

---

## ADM da dona (bot principal)

Quem tem o ID em `MASTER_ADMIN_ID` acessa o painel administrativo no bot
principal:

- **Usuários / Clientes / Banidos** — listas paginadas com **cada pessoa
  clicável**: abre o perfil (nome, @, ID, cadastro, verificado no canal
  ou não, banido ou não) com **todos os bots dela e o plano de cada um
  bem claro**: 🎁 em teste grátis (com tempo restante, ainda não pagou),
  🔒 travado aguardando pagamento, 💎 pago permanente, 🎁 grátis
  permanente (cortesia) ou ⏸️ suspenso. Tem **🔎 Pesquisar usuário** por
  ID ou @username. A origem da ativação fica registrada
  (`activation_kind`: pago no Pix, marcado como pago no ADM ou cortesia);
  ativações antigas com Pix pago são reconhecidas automaticamente.
- **✏️ Editar plano** (perfil → bot → editar plano, tudo com confirmação
  e valendo na hora, avisando o dono): dar teste grátis (10 min a 7
  dias), estender o teste, ativar permanente grátis, marcar como pago,
  tirar o acesso (suspender), reativar, revogar, excluir a criação e
  banir/desbanir só aquele bot.
- **Banir pessoa com escolha de alcance**: (a) **só a pessoa** — banida
  do bot principal e removida/banida do canal de notificações
  (`banChatMember`), com os bots dela **continuando a funcionar**; ou
  (b) **pessoa + bots** — além disso todos os bots são suspensos.
  **Desbanir** restaura o acesso, desbane do canal (a pessoa entra de
  novo pelo link) e reativa os bots suspensos pelo banimento. Se o canal
  não estiver configurado ou o bot principal não for ADM dele, o ADM
  avisa sem travar o resto. Banir um bot específico continua existindo.
- **Canal** — trocar o canal, definir o link de entrada ou remover.
- **Editar a taxa** de ativação (valor padrão inicial vem de
  `ACTIVATION_FEE_CENTS`) e a **taxa de processamento** somada ao Pix
  (padrão R$ 1,60; 0 desliga). Os valores novos valem também para quem
  já criou o bot e ainda não pagou.
- **Pagamentos e gateways** — painel completo dos gateways que recebem a
  taxa no bot principal (veja a seção Pix): ativo marcado, credenciais
  mascaradas, configurar/editar/excluir, ver por 30 segundos,
  ativar/desativar, webhook exclusivo e Pix pagos.
- **Lembretes** — intervalo (em horas) dos lembretes de pagamento depois
  do fim do teste grátis e do lembrete de 1h (padrão: 24h).
- **Ativação manual** — gratuita (cortesia) ou marcada como paga, pelo
  Editar plano do bot. Não posta no canal (só contratação paga no Pix
  posta).
- **Backup geral** — gerar na hora um ZIP com o banco completo de todos
  os clientes (veja a seção Backup abaixo), ligar/desligar e mudar o
  horário do backup automático diário, e restaurar um backup.
- Suspender/revogar/banir prevalecem sobre teste grátis e pagamento;
  reativar um bot suspenso durante o teste volta para "aguardando
  pagamento" (não vira ativação gratuita).

---

## Backup geral, automático e restauração

No ADM do bot principal, em **🗄️ Backup geral**:

- **📥 Gerar backup agora** — o bot envia na hora um arquivo
  `backup-painel-AAAAMMDD-HHMMSS.zip` (horário de Brasília) com o banco
  SQLite completo e consistente (cópia via backup API do SQLite),
  `manifest.json` e um `LEIA-ME.txt`. **É sigiloso**: contém os dados de
  todos os clientes. Não compartilhe.
- **🔔 Backup automático** — ligado por padrão: todo dia às **21:00**
  (America/Sao_Paulo) o bot principal envia o backup geral para a dona
  (`MASTER_ADMIN_ID`). Dá para **desligar/ligar** e **mudar o horário**
  no ADM. Envia uma vez por dia (se o serviço subir depois do horário,
  envia no mesmo dia); se o envio falhar, tenta de novo após 30 minutos.
- **♻️ Restaurar backup** — envie o ZIP do backup no ADM; o painel valida
  o arquivo (formato, integridade do banco, tabelas e se a chave
  descriptografa os tokens), mostra um resumo e pede **confirmação
  explícita**. Antes de substituir, salva um backup do estado atual em
  `backups/` dentro do volume (`/data/backups/pre-restauracao-*.zip`).
  Nada é alterado até confirmar, e cancelar não mexe em nada.

**Chave de criptografia no backup:** se a chave vive em arquivo
(`encryption.key` no `DATA_DIR`, quando `ENCRYPTION_KEY` não é definida),
ela vai **dentro** do ZIP. Se a chave vem da variável `ENCRYPTION_KEY`,
ela **não** entra no backup — o `LEIA-ME.txt` avisa que o valor precisa
ser guardado à parte; sem a chave certa, os tokens/credenciais do banco
não descriptografam e a restauração é recusada.

**Limites do Telegram:** enviar documento pelo bot aceita até ~50 MB e
baixar arquivo enviado aceita até 20 MB. Se o backup passar disso, o
envio/restauração pelo Telegram falha (o automático registra o erro e
tenta de novo); nesse caso, copie o banco direto do volume `/data`.

---

## Pix — painel de gateways e webhook por cliente

Somente três gateways são suportados: **MisticPay**, **Mercado Pago** e
**WyzeCash**. **Cada cliente configura a própria conta** dentro do bot
dele — o dinheiro das vendas cai direto na conta dele. A taxa de ativação
usa os **mesmos três gateways**, na conta da dona configurada no ADM do
bot principal. Credenciais ficam criptografadas no banco (Fernet).

### Painel "💳 Pagamentos e gateways" (master e cliente, igual)

Nos dois ADMs o painel é o mesmo, com dados isolados por escopo:

- Lista os três gateways com o **ativo marcado (✅)**, os configurados
  (🔑) e os não configurados (⚪), e mostra **"Ativo: X"**.
- No detalhe de cada gateway, cada credencial aparece **mascarada**
  (ex.: `pk_145c8••••••a01d`) ou como *não configurado*, com a ajuda de
  onde pegar cada campo (MisticPay: Client ID `pk_...` e Client Secret
  `sk_...` do par atual — legado `ci_`/`cs_` é recusado; Mercado Pago:
  Access Token; WyzeCash: API Key).
- Por credencial: **configurar/editar** (a mensagem com o valor é apagada
  ao salvar), **excluir** com confirmação e **ver por 30 segundos** (a
  mensagem com o valor se apaga sozinha, ou na hora pelo botão).
- **Ativar** exige credenciais completas; **desativar** mantém as
  credenciais salvas. Excluir credencial do gateway ativo desativa ele.
- **💸 Pix pagos**: lista recente dos pagamentos confirmados daquele
  escopo (no master, as taxas; no cliente, os depósitos da loja dele),
  com valor, data/hora e referência — sem dados sensíveis.

### Webhook Pix exclusivo por cliente

Cada escopo tem a **sua URL secreta própria** (botão **🔗 Configurar
webhook** no painel, com botão de copiar e passo a passo):

- Bot principal: `POST /pix/master/<segredo>`
- Bot de cada cliente: `POST /pix/tenant/<id>/<segredo próprio>`

O segredo é gerado por escopo, guardado **criptografado** no banco, nunca
vai para log e pode ser **trocado** no painel (gerar novo segredo invalida
a URL antiga na hora). A URL que o cliente vê é só a dele — não expõe a
do master nem a de outros clientes. A rota antiga compartilhada
`/pix/webhook` foi **removida** (produção ainda sem clientes usando ela).

**Como a confirmação funciona (e por que a URL não é um risco):**

1. O gateway avisa na URL exclusiva do escopo (na MisticPay ela já vai na
   criação da cobrança, no campo `projectWebhook`; nos outros, cadastre a
   URL no painel do gateway).
2. Segredo errado → **403** e nada acontece. Segredo certo → o painel só
   dispara a **consulta ao provedor** dos pagamentos pendentes **daquele
   escopo**. O corpo do callback é ignorado por completo.
3. A liquidação só acontece se a API do provedor, consultada com as
   credenciais do dono, confirmar status, referência e valor exatos.
   **Nunca se credita pelo conteúdo do aviso** — conhecer a URL não
   permite falsificar pagamento.
4. Mesmo sem webhook configurado no gateway, o poller confirma os
   pendentes consultando o provedor a cada 20 segundos.

---

## Paginação, menu de comandos e textos

- **Paginação em todas as listas grandes** (10 itens por página, com
  botões **⬅️ Anterior / Página X de Y / Próxima ➡️**): no ADM da dona,
  Usuários, Clientes, Banidos e Bots; no bot do cliente, Produtos,
  Pedidos pendentes, Tickets e o histórico **Meus pedidos** do cliente
  final; e **Pix pagos** nos dois painéis de gateways. Também **Meus
  bots** no bot principal. Página fora do intervalo volta para a última
  página válida. Os callbacks antigos (sem número de página) continuam
  funcionando e abrem a primeira página.
- **`/admin` invisível para o público.** O menu de comandos é registrado
  com escopos do Telegram (`setMyCommands`): o escopo padrão, que todo
  mundo vê, tem só **`/start`**; o escopo de chat específico do dono
  (bot do cliente) ou da dona (bot principal) tem `/start` + `/admin`.
  O botão **👑 ADM** também só aparece para o dono/admin, e `/admin`
  digitado por um estranho recebe uma resposta discreta, sem abrir
  painel nenhum. Os escopos são aplicados ao registrar o webhook/conectar
  o bot e, para bots já criados, na primeira interação do dono depois de
  cada reinício do serviço. O botão **ADM não aparece no `/start` de
  ninguém** — nem da dona no bot principal, nem do dono no bot dele:
  o acesso é só digitando `/admin` ou pelo botão **Menu** lateral.
- **Textos espaçados e explicativos.** Boas-vindas do bot principal
  explicando a plataforma (escolher tipo → criar no BotFather → colar
  token → teste grátis → taxa única permanente), wizard de criação em
  **6 passos numerados** (tipo, BotFather/token, nome de vendas, imagem,
  suporte, resumo), e menus da loja/carteira/Pix/ADM com parágrafos
  curtos separados por linha em branco. O PDF de instruções traz o mesmo
  passo a passo de criação. Valores de taxa e tempo de teste são sempre
  lidos das configurações, nunca fixos no texto.

---

## Paridade com BOT_STORE e BOT_RECARGA_1 (bot do cliente)

O bot de cada cliente replica as funções dos bots da dona
(`BOTS-BR/BOT_STORE` e `BOTS-BR/BOT_RECARGA_1`, somente leitura como
referência). Inventário completo, função a função, em
`INVENTARIO-PARIDADE.md`. Resumo:

- **Cliente final (`/start`)**: módulos Store/Recargas/Gigas/eSIM com
  categorias, ⚡ Ofertas (promoções), 🔎 Buscar produto, 💰 Carteira
  (saldo, depósito Pix com mínimo configurável, histórico, resgatar
  brinde), compra com **saldo ou Pix direto** (sem depositar antes),
  cupom de desconto, 🧾 Meus pedidos (detalhe com a entrega),
  🧾 Histórico Pix, 📜 Regras (texto editável), 👤 Meu perfil
  (inclui receber/parar anúncios) e 💬 Suporte com tickets por assunto
  e conversa contínua. Canal obrigatório da loja opcional e modo
  manutenção (loja fechada).
- **ADM do dono (`/admin`, só dele)**: cada função com seu botão —
  Pedidos (abas, detalhe, concluir, cancelar/reembolsar, reenviar
  entrega), Tickets, Catálogo e categorias (CRUD por módulo), Produtos
  com edição completa (nome, descrição, preço, promoção, bônus,
  categoria, entrega auto/manual, operadora, validade, valor do
  crédito, pedir dados do cliente, duplicar, excluir), Novo produto
  guiado por botões, Estoque (adicionar, ver, apagar item, limpar,
  importar/exportar TXT; eSIM por QR/código), Usuários e saldo (busca,
  filtros, adicionar/remover saldo, mensagem, bloquear), Estatísticas,
  Cupons, Brindes (gerar/publicar no canal), Pagamentos e gateways,
  Canal de notificações (com teste), Canal obrigatório, Textos e
  imagem (nome, boas-vindas com marcadores, regras, suporte),
  Configurações (manutenção, depósito mínimo, comprovantes no canal),
  Aviso aos clientes, Anúncios automáticos (canal ou privado opt-in,
  por intervalo de horas), Backup da loja e Exportar catálogo.
- **Tempo de teste ajustável** no ADM da dona e mensagem de tempo
  restante do trial **separada** da mensagem do `/start` do dono.

Segunda leva (prints dos bots da dona): **carteiras separadas por
módulo** (Loja/Recargas/Gigas/eSIM, migração do saldo antigo para
Store ou primeiro módulo), tela Adicionar saldo por carteira, compra
com Pix direto/saldo do módulo/adicionar saldo, eSIM com planos por
operadora (TIM 35GB, Vivo 60/80GB, Claro 100GB, preços editáveis),
DDD desejado e entrega com número/SM-DP+/códigos/referência/QR,
Minhas contratações por módulo, regras por assunto, Central de
Atendimento (instruções, banner/GIF/vídeo, grupo de suporte),
notificações de novo usuário verificado e pedido entregue com botão
Abrir pedido, financeiro (Pix pendentes/pagos/arquivados, sequências,
**saldo em dobro por faixas**), usuários verificados/ativos/recentes,
pedidos por módulo com contadores, números bloqueados, automação de
pedidos reais, resumo diário real com envio 23h55, personalização
(botões do menu, tema Natal, divulgação de serviços/outros bots),
ofertas relâmpago, operadoras, estoque geral por categoria e
**backup criptografado do tenant** com restauração confirmada, chave
de recuperação e automático diário às 03h (America/Sao_Paulo), sem
credenciais de gateway e sem afetar outros tenants.

Fora por decisão/regra: gateways além de MisticPay, Mercado Pago e
WyzeCash; catálogo fixo de marcas do BOT_STORE (aqui o dono cria as
categorias/produtos dele); notificações simuladas de vendas ("fake
24h") e conclusão automática aleatória de pedidos — não replicados
por serem simulação enganosa para os clientes.

---

## Deploy na Railway (passo a passo)

### 1. Criar o repositório no GitHub

1. No GitHub, crie um **repositório novo e vazio** (privado), sem README.
2. Suba o código deste projeto para ele (pelo site do GitHub, com
   "uploading an existing file", ou via `git push`).

> Nunca suba o arquivo `.env` nem o banco `.db` para o GitHub — o
> `.gitignore` já bloqueia isso.

### 2. Criar o bot principal e o canal no Telegram

1. Fale com o **@BotFather**, crie o bot principal e guarde o **token**.
2. Crie o **canal de notificações** (público, para ter link `t.me/...`).
3. Adicione o **bot principal como administrador do canal**. Isso é
   obrigatório: é assim que ele consegue **verificar se o cliente entrou
   no canal** e **postar as notificações** (usuário novo verificado e
   "novo bot contratado" de quem pagou a taxa — só esses dois).
4. Anote o **ID do canal** (começa com `-100...`) e o **link** dele.

### 3. Criar o projeto na Railway

1. Na Railway: **New Project → Deploy from GitHub repo** e escolha o
   repositório criado no passo 1. A Railway lê o `railway.json` e builda
   pelo `Dockerfile` automaticamente.
2. No serviço criado, adicione um **Volume** e monte em **`/data`**
   (Settings → Volumes → Mount Path: `/data`). É lá que fica o banco de
   dados — sem volume, os dados somem a cada deploy.
3. Em **Settings → Networking**, clique em **Generate Domain** para gerar
   o domínio público do serviço.

### 4. Configurar as variáveis

No serviço, em **Variables**, cadastre (veja também o `.env.example`):

| Variável | Valor |
| --- | --- |
| `MASTER_BOT_TOKEN` | Token do bot principal (BotFather) |
| `MASTER_ADMIN_ID` | Seu ID numérico do Telegram |
| `DATA_DIR` | `/data` |
| `PUBLIC_URL` | `https://` + domínio gerado, **sem barra no final** |
| `ENCRYPTION_KEY` | Chave Fernet gerada por você (veja abaixo) |
| `CHANNEL_ID` | ID do canal (começa com `-100`) |
| `CHANNEL_URL` | Link do canal, ex.: `https://t.me/seucanal` |
| `ACTIVATION_FEE_CENTS` | `1000` (= R$ 10,00) |

A `PORT` a Railway define sozinha — não precisa cadastrar.

Gere a `ENCRYPTION_KEY` uma única vez, no seu computador:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 5. Conferir se subiu

1. Aguarde o deploy terminar e abra `https://SEU-DOMINIO/health` no
   navegador — deve responder OK.
2. Abra o bot principal no Telegram, envie `/start` e teste o fluxo:
   entrar no canal → criar um bot de teste → pagar/ativar.
3. Confira se os posts de "novo usuário" e "novo bot contratado"
   apareceram no canal, e teste **ADM → 🗄️ Backup geral → Gerar backup
   agora**.

Pronto: a partir daí, cada cliente novo entra sozinho pelo bot principal,
sem você precisar criar serviço, subir código ou mexer na Railway.

---

## Rodar localmente / testes

Requisitos: Python 3.12+.

```bash
pip install -r requirements.txt
cp .env.example .env   # preencha os valores (use um bot de teste!)
python main.py
```

Localmente, sem URL pública, use o modo **polling** (só para teste). Em
produção, sempre webhook com `PUBLIC_URL` configurada.

Testes automatizados:

```bash
python -m unittest discover -s tests -v
```

(Se o `pytest` estiver instalado, `python -m pytest` também funciona.)

---

## Limitações honestas

- **Foto de perfil do bot:** a Bot API do Telegram nem sempre permite
  trocar a foto de perfil de um bot programaticamente. Por isso, a imagem
  enviada pelo cliente no wizard vira a **imagem de boas-vindas** do bot
  dele, e o PDF de instruções mostra como ele mesmo troca a foto no
  BotFather (`/setuserpic`), se quiser.
- **Escala:** um único serviço aguenta muitos bots (o trabalho pesado é
  responder mensagens, que é leve). Se a plataforma crescer muito — muitos
  milhares de bots ativos ao mesmo tempo — o caminho é **aumentar os
  recursos (CPU/memória) do serviço** na Railway. Não é preciso criar um
  serviço por cliente.
- **Backup é essencial:** o painel já envia o **backup geral automático**
  todo dia (padrão 21:00, configurável no ADM) e permite gerar/restaurar
  pelo bot principal — guarde esses arquivos em lugar seguro, fora da
  Railway também. Sem a chave de criptografia certa, os tokens e
  credenciais guardados no banco **não descriptografam**: se você usa a
  variável `ENCRYPTION_KEY`, guarde o valor dela à parte do backup; trocar
  a chave com dados já gravados quebra o acesso a eles.

---

## Estrutura do projeto

```
painel-central-bots/
├── main.py            # ponto de entrada (sobe o servidor)
├── painel/            # código da plataforma
├── tests/             # testes automatizados
├── requirements.txt   # dependências Python
├── Dockerfile         # imagem usada pela Railway
├── railway.json       # configuração de deploy da Railway
├── .env.example       # modelo das variáveis de ambiente
└── README.md          # este arquivo
```


## Módulo eSIM (chip virtual)

O módulo interno `sim` é o **eSIM**: venda de chip virtual das
operadoras Vivo, Claro e Tim. Não é número temporário — é uma linha
de verdade, igual à do chip físico, mas integrada ao aparelho e
ativada por **QR Code** ou **código de ativação**.

- **Aparelhos compatíveis:** botão "📱 Aparelhos compatíveis com eSIM"
  no bot do cliente (iPhone XR em diante, Galaxy S21 em diante,
  Motorola Edge 40 em diante etc.), com o passo a passo para conferir
  no aparelho (Ajustes/Configurações ou `*#06#` → EID) e avisos
  (modelos China/Hong Kong, aparelho bloqueado). Antes de comprar,
  o cliente vê o aviso de compatibilidade e confirma.
- **Estoque do dono** (`/admin` → produto eSIM → Adicionar estoque eSIM):
  - 📷 **QR Code:** o dono envia a foto/imagem do QR (um por vez),
    com legenda opcional `numero|iccid`; guarda o `file_id`.
  - 🔑 **Código de ativação:** um código por linha (vários de uma vez),
    formato opcional `codigo|numero|iccid`; código e extras ficam
    criptografados como os demais estoques.
  - Adicionar estoque ativa a entrega automática; sem estoque, a
    compra é bloqueada. A entrega manual continua possível (o dono
    envia a foto do QR ou o código ao concluir o pedido).
- **Entrega automática:** o cliente recebe a foto do QR Code ou o
  código, número da linha/ICCID quando cadastrados, instruções de
  ativação iPhone/Android e aviso de uso único. O item sai do estoque
  e tudo é isolado por tenant.

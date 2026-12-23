"""Geração do PDF de instruções do bot contratado.

O documento é montado com reportlab, em português, usando a fonte padrão
Helvetica. Todo o texto é compatível com latin-1 (acentos do português
incluídos), para não quebrar nenhum caractere no PDF.
"""

from __future__ import annotations

import io
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

__all__ = ["make_instructions_pdf"]

# Ordem fixa de apresentação dos módulos no documento.
_ORDEM_MODULOS = ("store", "recarga", "gigas", "sim")

_NOMES_MODULOS = {
    "store": "Store (loja de produtos e telas)",
    "recarga": "Recargas",
    "gigas": "Gigas (internet)",
    "sim": "eSIM (chip virtual)",
}

_COR_PRINCIPAL = colors.HexColor("#14532d")
_COR_DESTAQUE = colors.HexColor("#16a34a")
_COR_TEXTO = colors.HexColor("#1f2937")
_COR_SUAVE = colors.HexColor("#4b5563")
_COR_FUNDO = colors.HexColor("#ecfdf5")
_COR_LINHA = colors.HexColor("#bbf7d0")


def _seguro(texto) -> str:
    """Texto do usuário seguro para Helvetica/latin-1 e para o Paragraph."""
    texto = str(texto or "")
    texto = (
        texto.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u2026", "...")
        .replace("\u2192", "->")
    )
    # Remove qualquer caractere fora do latin-1 (ex.: emojis no nome do bot).
    texto = texto.encode("latin-1", "ignore").decode("latin-1")
    texto = " ".join(texto.split())
    return escape(texto)


def _estilos():
    return {
        "titulo": ParagraphStyle(
            "titulo",
            fontName="Helvetica-Bold",
            fontSize=22,
            leading=26,
            textColor=colors.white,
            alignment=TA_LEFT,
        ),
        "subtitulo": ParagraphStyle(
            "subtitulo",
            fontName="Helvetica",
            fontSize=12,
            leading=16,
            textColor=colors.white,
            alignment=TA_LEFT,
        ),
        "h1": ParagraphStyle(
            "h1",
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=19,
            textColor=_COR_PRINCIPAL,
            spaceBefore=16,
            spaceAfter=6,
            keepWithNext=True,
        ),
        "h2": ParagraphStyle(
            "h2",
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=15,
            textColor=_COR_TEXTO,
            spaceBefore=10,
            spaceAfter=4,
            keepWithNext=True,
        ),
        "corpo": ParagraphStyle(
            "corpo",
            fontName="Helvetica",
            fontSize=10.5,
            leading=15,
            textColor=_COR_TEXTO,
            spaceAfter=6,
        ),
        "item": ParagraphStyle(
            "item",
            fontName="Helvetica",
            fontSize=10.5,
            leading=15,
            textColor=_COR_TEXTO,
            leftIndent=14,
            firstLineIndent=0,
            bulletIndent=4,
            spaceAfter=3,
        ),
        "nota": ParagraphStyle(
            "nota",
            fontName="Helvetica-Oblique",
            fontSize=10,
            leading=14,
            textColor=_COR_SUAVE,
            spaceAfter=6,
        ),
    }


def _secao(estilos, titulo, intro=None):
    elementos = [Paragraph(titulo, estilos["h1"])]
    elementos.append(
        HRFlowable(width="100%", thickness=1, color=_COR_LINHA, spaceAfter=8)
    )
    if intro:
        elementos.append(Paragraph(intro, estilos["corpo"]))
    return elementos


def _itens(estilos, itens):
    return [
        Paragraph(item, estilos["item"], bulletText="-") for item in itens
    ]


def _subsecao(estilos, titulo, itens):
    return [Paragraph(titulo, estilos["h2"])] + _itens(estilos, itens)


# ---------------------------------------------------------------------------
# Conteúdo de cada módulo: (intro, itens do cliente /start, itens do dono /admin)
# ---------------------------------------------------------------------------

_CONTEUDO = {
    "store": (
        "A loja vende produtos digitais, como telas, contas e assinaturas, "
        "organizados por categorias e com estoque próprio.",
        [
            "No /start, toque em <b>Store</b> (ou <b>Loja</b>) e escolha uma <b>categoria</b>.",
            "Dentro da categoria, escolha o <b>produto</b> e, quando houver, o plano ou a variação (por exemplo, 30, 60 ou 90 dias).",
            "Confira a descrição, o preço e se há estoque antes de confirmar a compra.",
            "Pague com o <b>saldo da carteira</b> ou <b>direto no Pix</b> na tela de confirmar a compra (cupom de desconto também é aplicado ali).",
            "Na <b>entrega automática</b>, o produto (login, tela, link ou código) é enviado no próprio bot logo após a confirmação do pagamento.",
            "Na <b>entrega manual</b>, o pedido fica aguardando e você recebe o produto pelo bot assim que o dono entregar.",
            "Acompanhe tudo em <b>Meus pedidos</b>.",
        ],
        [
            "Em <b>/admin</b>, abra <b>Produtos</b> e use <b>Novo produto</b> para cadastrar itens por categoria (ex.: Streaming, Música, Jogos).",
            "Cada produto tem nome, categoria, preço e entrega; variações (30/60/90 dias) são produtos separados.",
            "No produto, toque em <b>Adicionar estoque</b> e cole os itens, um por linha (login, tela, link ou código).",
            "Escolha a entrega de cada produto: <b>automática</b> (o bot envia um item do estoque ao confirmar o pagamento) ou <b>manual</b> (você envia depois da venda).",
            "Ative ou desative produtos quando quiser pausar as vendas sem apagar nada; renomeie e edite o preço quando quiser.",
            "Em <b>Pedidos</b>, veja os pedidos pendentes, faça a entrega manual, conclua ou cancele quando necessário.",
            "Reponha o estoque antes que ele acabe: produto sem estoque não vende na entrega automática.",
        ],
    ),
    "recarga": (
        "Recargas de celular das operadoras Vivo, Claro e Tim. Não há estoque: "
        "o cliente informa o número e você faz a recarga após o pagamento.",
        [
            "No /start, toque em <b>Recarga</b> e escolha a <b>operadora</b>: Vivo, Claro ou Tim.",
            "Escolha o <b>plano</b> ou o valor da recarga.",
            "Informe o <b>número</b> que vai receber a recarga, com DDD, e confira com atenção antes de confirmar.",
            "Pague com o <b>saldo da carteira</b> ou <b>direto no Pix</b> na tela de confirmar a compra (cupom de desconto também é aplicado ali).",
            "Aguarde a conclusão: o bot avisa quando a recarga for feita, e o pedido fica em <b>Meus pedidos</b>.",
            "Se o número estiver errado ou algo der problema, chame o <b>Suporte</b> pelo próprio bot.",
        ],
        [
            "Em <b>/admin</b> → <b>Produtos</b>, os planos de recarga de cada operadora (Vivo, Claro e Tim) já vêm prontos: edite preço/nome ou crie novos em <b>Novo produto</b>.",
            "Ative ou desative planos quando os valores mudarem ou quando quiser pausar uma operadora.",
            "Em <b>Pedidos</b>, cada venda mostra operadora, plano e o número informado pelo cliente.",
            "Faça a recarga no número indicado e toque em <b>Concluir pedido</b>: o cliente é avisado pelo bot.",
            "Se não for possível recarregar (número errado, operadora fora do ar), toque em <b>Cancelar pedido</b> e avise o cliente pelo suporte.",
            "Confira os pedidos pendentes com frequência para ninguém ficar esperando.",
        ],
    ),
    "gigas": (
        "Pacotes de internet móvel (gigas) ativados no número do cliente.",
        [
            "No /start, toque em <b>Gigas</b> e veja os <b>planos de internet</b> disponíveis, com quantidade de gigas, validade e preço.",
            "Escolha o plano ideal e informe o <b>número</b> que vai receber os gigas, com DDD.",
            "Confira o número e o plano antes de confirmar a compra.",
            "Pague com o <b>saldo da carteira</b> ou <b>direto no Pix</b> e aguarde a ativação.",
            "O bot avisa quando os gigas forem ativados, e o pedido fica em <b>Meus pedidos</b>.",
        ],
        [
            "Em <b>/admin</b> → <b>Produtos</b>, os planos de gigas já vêm prontos por operadora: edite nome/preço ou crie novos em <b>Novo produto</b>.",
            "Edite preços e validade quando a operadora mudar as condições, e ative ou desative planos conforme a disponibilidade.",
            "Em <b>Pedidos</b>, veja o plano comprado e o número informado pelo cliente.",
            "Ative os gigas no número indicado e toque em <b>Concluir pedido</b> para avisar o cliente.",
            "Se não for possível ativar, toque em <b>Cancelar pedido</b> e fale com o cliente pelo suporte.",
        ],
    ),
    "sim": (
        "Venda de eSIM (chip virtual) das operadoras Vivo, Claro e Tim. "
        "O eSIM é uma linha de verdade, igual à do chip físico, mas sem "
        "cartão: o cliente ativa escaneando um QR Code ou digitando o "
        "código de ativação no aparelho. Só funciona em aparelhos "
        "compatíveis com eSIM.",
        [
            "No /start, toque em <b>eSIM (chip virtual)</b> e escolha a <b>operadora</b>: Vivo, Claro ou Tim.",
            "Antes de comprar, toque em <b>Aparelhos compatíveis com eSIM</b> e confira se o seu aparelho está na lista: iPhone XR, XS, XS Max, SE (2a e 3a geração), 11, 12, 13, 14, 15, 16, 17 e mais novos (iPhone X e anteriores não têm eSIM); Samsung Galaxy S21 em diante, Z Flip3 e Z Fold3 em diante, Note 20 Ultra e A54/A55/A56 em versões selecionadas; Motorola Edge 40 em diante, Razr, Moto G35, G55, G56 5G, G75 e G86 5G; Google Pixel 3 em diante; Xiaomi 13, 14 e 15 (versão global/Brasil); OnePlus 11 em diante.",
            "Para conferir no aparelho: no iPhone, <b>Ajustes - Celular - Adicionar eSIM</b>; no Android, <b>Configurações - Conexões/Rede - Gerenciador de SIM - Adicionar eSIM</b>. Outra forma é discar <b>*#06#</b> e procurar o código <b>EID</b>. Modelos da China/Hong Kong podem não ter eSIM, e aparelho bloqueado por operadora pode recusar.",
            "Escolha o eSIM, confirme que o aparelho é compatível e pague com o <b>saldo da carteira</b> ou <b>direto no Pix</b>.",
            "Na <b>entrega automática</b>, você recebe na hora a <b>foto do QR Code</b> ou o <b>código de ativação</b>, com o número da linha e o ICCID quando cadastrados, e as instruções de ativação.",
            "Para ativar no iPhone: <b>Ajustes - Celular - Adicionar eSIM - Usar QR Code</b> (ou inserir o código manualmente). No Android: <b>Configurações - Conexões/Rede - Gerenciador de SIM - Adicionar eSIM</b> e escaneie o QR Code ou digite o código.",
            "O QR Code/código é de <b>uso único</b>: não compartilhe. Na <b>entrega manual</b>, aguarde o envio pelo bot após a confirmação do pedido. A compra fica registrada em <b>Meus pedidos</b>.",
        ],
        [
            "Em <b>/admin</b> - <b>Produtos</b>, os eSIM já vêm por operadora (Vivo, Claro e Tim). Personalize o <b>nome</b> (Renomear) e o <b>valor</b> (Editar preço) de cada um, ou crie novos em <b>Novo produto</b> usando o módulo <b>esim</b>.",
            "Para abastecer o estoque, abra o produto e toque em <b>Adicionar estoque eSIM</b>. Você escolhe: <b>QR Code</b> (envie a foto/imagem do QR Code, um por vez, com legenda opcional numero|iccid) ou <b>código de ativação</b> (cole um código por linha, vários de uma vez, no formato codigo|numero|iccid se quiser incluir número e ICCID).",
            "Ao adicionar estoque, a <b>entrega automática</b> é ativada: na compra, o cliente recebe a foto do QR Code ou o código, com as instruções de ativação. Sem estoque, a compra é bloqueada automaticamente.",
            "Se preferir <b>entrega manual</b>, não abasteça o estoque: cada venda vira um pedido pendente e, ao concluir, você envia a foto do QR Code ou o código de ativação para o cliente.",
            "Ative ou desative operadoras e opções sem estoque, e acompanhe as vendas em <b>Pedidos</b>.",
        ],
    ),
}


def make_instructions_pdf(modules: list[str], bot_name: str, username: str) -> bytes:
    """Gera o PDF de instruções do bot e devolve os bytes do arquivo.

    modules: subconjunto de ['store', 'recarga', 'gigas', 'sim'].
    """
    if modules is None:
        modules = []
    pedidos = [str(m).strip().lower() for m in modules]
    desconhecidos = [m for m in pedidos if m not in _ORDEM_MODULOS]
    if desconhecidos:
        raise ValueError(
            "Módulo desconhecido: " + ", ".join(desconhecidos)
            + ". Use apenas store, recarga, gigas e sim."
        )
    # Sem repetição e sempre na mesma ordem de apresentação.
    selecionados = [m for m in _ORDEM_MODULOS if m in pedidos]

    nome = _seguro(bot_name) or "Meu Bot"
    usuario = _seguro(username).lstrip("@")
    usuario_exibicao = f"@{usuario}" if usuario else ""
    hoje = date.today().strftime("%d/%m/%Y")

    estilos = _estilos()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title=f"Instruções do bot {nome}",
        author=nome,
    )

    elementos = []

    # Cabeçalho
    linhas_cabecalho = [
        [Paragraph("Instruções do seu bot", estilos["titulo"])],
        [Paragraph(f"{nome} {usuario_exibicao}".strip(), estilos["subtitulo"])],
    ]
    if selecionados:
        nomes = ", ".join(_NOMES_MODULOS[m] for m in selecionados)
        linhas_cabecalho.append(
            [Paragraph(f"Módulos contratados: {nomes}", estilos["subtitulo"])]
        )
    linhas_cabecalho.append(
        [Paragraph(f"Gerado em {hoje}", estilos["subtitulo"])]
    )
    cabecalho = Table(linhas_cabecalho, colWidths=[doc.width])
    cabecalho.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _COR_PRINCIPAL),
                ("LEFTPADDING", (0, 0), (-1, -1), 16),
                ("RIGHTPADDING", (0, 0), (-1, -1), 16),
                ("TOPPADDING", (0, 0), (0, 0), 14),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 14),
                ("TOPPADDING", (0, 1), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -2), 2),
                ("ROUNDEDCORNERS", [8, 8, 8, 8]),
            ]
        )
    )
    elementos.append(cabecalho)
    elementos.append(Spacer(1, 14))
    elementos.append(
        Paragraph(
            "Este guia explica, passo a passo, como configurar o seu bot e "
            "como os seus clientes compram nele. Guarde este arquivo: ele "
            "serve tanto para você, dono do bot, quanto para tirar dúvidas "
            "do dia a dia.",
            estilos["corpo"],
        )
    )

    # Como o bot foi criado (mesmo passo a passo do bot principal)
    elementos += _secao(
        estilos,
        "Como o seu bot foi criado (passo a passo)",
        "Este é o mesmo passo a passo que você seguiu no bot principal. "
        "Guarde para quando quiser criar outro bot: cada bot novo segue "
        "estas mesmas etapas.",
    )
    elementos += _itens(
        estilos,
        [
            "<b>Passo 1 - Escolher o tipo do bot:</b> Store (telas, streaming e assinaturas com estoque), Recargas (crédito Vivo, Claro e Tim), Gigas (internet), eSIM (chip virtual Vivo, Claro e Tim), Trio (Recargas + Gigas + eSIM) ou Completo (todos os módulos).",
            "<b>Passo 2 - Criar o bot no BotFather:</b> abra o @BotFather no Telegram, envie /newbot, informe o nome do negócio e depois o nome de usuário do bot, que precisa terminar com a palavra <b>bot</b> (ex.: MinhaLojaBot). O BotFather responde com o <b>token</b> do bot.",
            "<b>Passo 3 - Colar o token:</b> copie o token e cole no bot principal. Ele fica criptografado e a mensagem com o token é apagada na hora. Nunca envie o token para outras pessoas: ele é a chave do seu bot.",
            "<b>Passo 4 - Nome de vendas e imagem:</b> escolha o nome que os clientes veem ao abrir o bot e, se quiser, envie uma imagem (a logo da loja) para a tela de boas-vindas.",
            "<b>Passo 5 - Suporte:</b> informe o seu @username de suporte, para onde os clientes são direcionados ao tocar em Suporte. Se ainda não tiver username, crie em Configurações do Telegram, Editar perfil, Nome de usuário.",
            "<b>Passo 6 - Teste grátis e ativação:</b> ao conectar o token, você ganha um teste grátis com acesso total ao bot. Depois, a ativação é uma taxa única e permanente: pagou uma vez, nunca mais paga, sem mensalidade.",
        ],
    )

    # Primeiros passos
    elementos += _secao(estilos, "Primeiros passos (para o dono do bot)")
    elementos += _itens(
        estilos,
        [
            f"Abra o seu bot no Telegram{(' (' + usuario_exibicao + ')') if usuario_exibicao else ''} e envie <b>/start</b> para ver a loja como o cliente vê.",
            "Envie <b>/admin</b> para abrir o painel do dono. É lá que você configura tudo; só você tem acesso a ele. O comando /admin e o botão ADM só aparecem para você: os seus clientes veem apenas o menu da loja.",
            "<b>Configure o Pix</b> no /admin → <b>Pagamentos e gateways</b> antes de vender: escolha o seu provedor (MisticPay, Mercado Pago ou WyzeCash), cole as credenciais da <b>sua</b> conta e ative. O dinheiro das vendas cai direto na sua conta.",
            "Confira o <b>suporte</b> no /admin: deixe o seu @ de atendimento cadastrado para o cliente conseguir falar com você.",
            "Cadastre os produtos, planos e preços dos módulos contratados (detalhes nas próximas páginas).",
            "Faça um <b>teste real</b>: deposite um valor pequeno via Pix, compre um item e confira a entrega e o histórico.",
            "Só depois do teste, divulgue o link do bot para os clientes.",
            "Nunca compartilhe o token do bot nem as credenciais do seu Pix com ninguém.",
        ],
    )

    # Como o cliente usa
    elementos += _secao(
        estilos,
        "Como o cliente compra (/start)",
        "Ao enviar /start, o cliente vê o menu principal com os módulos "
        "contratados e os botões abaixo:",
    )
    elementos += _itens(
        estilos,
        [
            "<b>Carteira</b>: mostra o saldo, o histórico, o depósito via Pix e o resgate de brindes.",
            "<b>Meus pedidos</b>: lista as compras com status; abrindo um pedido, o cliente revê a entrega.",
            "<b>Regras</b>: o texto de regras da sua loja, editável no /admin.",
            "<b>Ofertas</b>: produtos com preço promocional. <b>Buscar produto</b> e <b>Meu perfil</b> também ficam no menu.",
            "<b>Histórico Pix</b>: depósitos e compras pagas via Pix.",
            "<b>Suporte</b>: abre ticket (geral, de pedidos ou de pagamentos) com conversa contínua dentro do bot.",
            "Na compra, o cliente paga com <b>saldo da carteira</b> ou <b>direto no Pix</b>, sem precisar depositar antes, e pode usar <b>cupom de desconto</b>.",
            "Os botões dos módulos contratados (Store, Recarga, Gigas e/ou eSIM), explicados um a um neste guia.",
        ],
    )

    # Módulos contratados
    for modulo in selecionados:
        intro, itens_cliente, itens_dono = _CONTEUDO[modulo]
        elementos += _secao(estilos, _NOMES_MODULOS[modulo], intro)
        elementos += _subsecao(
            estilos, "Para o cliente, no /start", itens_cliente
        )
        elementos += _subsecao(
            estilos, "Para você, dono, no /admin", itens_dono
        )

    # ADM completo do dono
    elementos += _secao(
        estilos,
        "Painel do dono (/admin) — todas as funções",
        "O /admin só aparece para você (comando /admin ou botão Menu "
        "lateral). Cada função tem o seu botão:",
    )
    elementos += _itens(
        estilos,
        [
            "<b>Pedidos</b>: abas pendentes/concluídos/cancelados, detalhe de cada pedido, concluir com entrega, cancelar com reembolso na carteira, reembolsar pedido concluído e reenviar a entrega.",
            "<b>Tickets</b>: conversa contínua com o cliente, responder, fechar e reabrir.",
            "<b>Catálogo e categorias</b>: criar, renomear, ocultar e excluir categorias de cada módulo; os produtos da categoria aparecem dentro dela.",
            "<b>Produtos</b> e <b>Novo produto</b> guiado por botões (módulo, categoria, nome, descrição, preço, entrega, operadora, validade). No produto você edita tudo: nome, descrição, preço, promoção, bônus, categoria, entrega automática/manual, operadora, validade, valor do crédito, pedir dados do cliente (ex.: ID do jogo), ativar/desativar, duplicar e excluir.",
            "<b>Estoque</b>: adicionar (colar itens ou importar arquivo TXT), ver itens, apagar item, limpar estoque e exportar TXT. Para eSIM, estoque por foto do QR Code ou código de ativação.",
            "<b>Usuários e saldo</b>: lista de clientes com busca e filtros (compradores, Pix pagos, bloqueados, recentes), ficha com saldo/pedidos, adicionar ou remover saldo, enviar mensagem e bloquear/desbloquear.",
            "<b>Estatísticas</b>: vendas de hoje, 7 e 30 dias e total, clientes, depósitos, saldo em carteiras, estoque e mais vendidos.",
            "<b>Cupons</b> de desconto (porcentagem ou valor fixo, com limite de usos) e <b>Brindes</b> (códigos de saldo para distribuir e publicar no canal).",
            "<b>Pagamentos e gateways</b>: MisticPay, Mercado Pago e WyzeCash com credenciais mascaradas, webhook exclusivo e Pix pagos.",
            "<b>Canal de notificações</b>: vendas, pedidos e tickets avisados no seu canal, com teste de envio. <b>Canal obrigatório</b>: o cliente só usa a loja depois de entrar no canal.",
            "<b>Textos e imagem</b>: nome da loja, boas-vindas (aceita {nome}, {usuario}, {id} e {saldo}), regras, imagem de boas-vindas e suporte.",
            "<b>Configurações</b>: fechar a loja para manutenção, depósito mínimo e comprovantes no canal ligados/desligados.",
            "<b>Aviso aos clientes</b> (mensagem para quem já abriu o bot), <b>Anúncios automáticos</b> (repetem no canal ou no privado de quem aceita anúncios), <b>Backup da loja</b> e <b>Exportar catálogo</b>.",
        ],
    )

    # Carteira e depósito Pix
    elementos += _secao(estilos, "Carteira e depósito Pix")
    elementos += _subsecao(
        estilos,
        "Para o cliente, no /start",
        [
            "Toque em <b>Carteira</b> para ver o saldo atual.",
            "Toque em <b>Depositar</b>, informe o valor e o bot gera um <b>Pix copia e cola</b>.",
            "Pague o Pix no aplicativo do banco dentro do prazo mostrado na tela.",
            "Assim que o pagamento é confirmado, o saldo entra na carteira automaticamente e o bot avisa.",
            "Com saldo na carteira, as compras são concluídas na hora, sem gerar um novo Pix.",
            "Não pague o mesmo código duas vezes e guarde o comprovante até o saldo aparecer.",
        ],
    )
    elementos += _subsecao(
        estilos,
        "Para você, dono, no /admin",
        [
            "Em <b>/admin</b> → <b>Pagamentos e gateways</b> você vê qual gateway está <b>ativo</b> e quais estão configurados. Toque em um gateway para ver as credenciais <b>mascaradas</b>, configurar/editar/excluir cada uma, ver por 30 segundos (a mensagem se apaga sozinha) e ativar ou desativar. Ativar exige as credenciais completas; desativar mantém tudo salvo.",
            "Credenciais ficam <b>criptografadas</b> e a mensagem que você envia com o valor é apagada na hora. Nunca compartilhe suas chaves com ninguém.",
            "Em <b>Configurar webhook</b> fica a <b>URL exclusiva do seu bot</b>, pronta para copiar e colar no painel do gateway (Webhooks/Notificações, eventos de pagamento confirmado). Cada cliente tem a sua URL com segredo próprio: ela não mostra nada dos outros bots nem do painel.",
            "<b>Segurança do webhook:</b> o aviso do gateway só faz o bot <b>consultar a API do provedor</b> com as suas credenciais e conferir referência e valor. O bot nunca credita pelo conteúdo do aviso, então mesmo quem conhecer a sua URL <b>não consegue falsificar um pagamento</b>. Se o aviso não chegar, a confirmação automática por consulta continua funcionando.",
            "Se desconfiar que a URL vazou, use <b>Gerar novo segredo</b> na tela do webhook e cole a URL nova no painel do gateway: a antiga para de valer na hora.",
            "Em <b>Pix pagos</b> você confere os depósitos recentes confirmados da sua loja (valor, data e referência).",
            "Se trocar de conta ou de provedor, atualize as credenciais, ative o gateway certo e faça um depósito de teste antes de divulgar.",
        ],
    )

    # Suporte e tickets
    elementos += _secao(estilos, "Suporte e tickets")
    elementos += _itens(
        estilos,
        [
            "No /start, o cliente toca em <b>Suporte</b> e abre um <b>ticket</b> descrevendo o problema (pedido, pagamento, entrega).",
            "Você recebe o ticket e responde pelo <b>/admin</b>; a resposta chega para o cliente no próprio bot.",
            "Peça sempre o número do pedido ou a data da compra para localizar o caso nos pedidos.",
            "Responda o quanto antes e feche o ticket quando o caso estiver resolvido.",
            "Se você cadastrou um @ de suporte, o cliente também pode chamar nesse contato.",
        ],
    )

    # Histórico
    elementos += _secao(estilos, "Meus pedidos")
    elementos += _itens(
        estilos,
        [
            "Em <b>Meus pedidos</b>, no /start, o cliente vê as compras e os pedidos dele, do mais recente para o mais antigo, com botões para passar de página quando há muitos pedidos.",
            "Cada pedido mostra o que foi comprado, o valor, a data e o status (pendente, concluído ou cancelado).",
            "No /admin, você acompanha os <b>pedidos pendentes</b> de todos os módulos e conclui ou cancela cada um.",
            "Pedido pendente por muito tempo costuma ser entrega manual esquecida: confira essa lista todos os dias.",
        ],
    )

    # Resumo de comandos e boas práticas
    elementos += _secao(estilos, "Resumo dos comandos")
    elementos += _itens(
        estilos,
        [
            "<b>/start</b>: menu do cliente, com os módulos, carteira, meus pedidos e suporte. É o único comando que aparece no menu dos clientes.",
            "<b>/admin</b>: painel do dono, com configurações, Pix, produtos, planos, estoque, pedidos e tickets. Só você acessa, e ele só aparece no seu menu de comandos.",
        ],
    )
    elementos += _secao(estilos, "Boas práticas")
    elementos += _itens(
        estilos,
        [
            "Teste cada módulo depois de configurar e depois de qualquer mudança de preço ou de Pix.",
            "Mantenha estoque, planos e preços sempre atualizados; desative o que estiver sem estoque.",
            "Confira os pedidos pendentes e os tickets abertos todos os dias.",
            "Guarde suas credenciais em segurança e nunca passe o token do bot para terceiros.",
            "Boas vendas!",
        ],
    )

    def _rodape(canvas, documento):
        canvas.saveState()
        canvas.setStrokeColor(_COR_LINHA)
        canvas.setLineWidth(1)
        canvas.line(
            documento.leftMargin,
            documento.bottomMargin - 14,
            A4[0] - documento.rightMargin,
            documento.bottomMargin - 14,
        )
        canvas.setFont("Helvetica", 8.5)
        canvas.setFillColor(_COR_SUAVE)
        canvas.drawString(
            documento.leftMargin,
            documento.bottomMargin - 28,
            f"Instruções do bot {nome} {usuario_exibicao}".strip(),
        )
        canvas.drawRightString(
            A4[0] - documento.rightMargin,
            documento.bottomMargin - 28,
            f"Página {documento.page}",
        )
        canvas.restoreState()

    doc.build(elementos, onFirstPage=_rodape, onLaterPages=_rodape)
    return buffer.getvalue()

# Inventário de paridade — BOT_STORE + BOT_RECARGA_1 → bot do cliente

Pesquisa somente leitura nos repositórios `BOTS-BR/BOT_STORE` e
`BOTS-BR/BOT_RECARGA_1` (nada foi modificado neles). Status de cada
função no painel central:

- ✅ **já tinha** — existia antes desta rodada
- 🆕 **implementada agora** — entrou nesta rodada de paridade
- ⛔ **não se aplica / fora** — com o motivo

## Ajustes pedidos pela dona (bot principal e cliente)

| Função | Status |
| --- | --- |
| Tempo de teste ajustável no ADM da dona (5/10/20/30/60 min ou digitado) | 🆕 |
| Botão ADM fora do /start (principal e cliente; só /admin ou Menu lateral) | 🆕 |
| Mensagem de tempo restante do trial separada do /start | 🆕 |
| Botão 📜 Regras no /start, texto editável pelo dono | 🆕 |
| Catálogo/categorias de verdade (CRUD por módulo) | 🆕 |
| Produto: editar nome/descrição/preço/promoção/bônus/categoria/entrega/operadora/validade/plano | 🆕 |
| Novo produto guiado por botões (sem depender do formato com \|) | 🆕 |
| Dono adicionar/remover saldo de usuário | 🆕 |
| Cliente pagar com saldo OU Pix direto na compra | 🆕 |
| Canal de notificações do cliente (vendas/pedidos/tickets) com teste | 🆕 |

## BOT_STORE — cliente final

| Função (BOT_STORE) | Status |
| --- | --- |
| Registro automático, banido bloqueado | ✅ (banido da loja: 🆕) |
| Modo manutenção (loja fechada) | 🆕 |
| Canal/grupo obrigatório com verificar entrada | 🆕 |
| Boas-vindas editável + nome/usuário/ID/saldo | ✅ / marcadores {nome} {usuario} {id} {saldo} 🆕 |
| Áreas/categorias → produtos paginados, preço/estoque | ✅ categorias CRUD 🆕 |
| Produto: descrição, preço, estoque, comprar | ✅ promoção/bônus 🆕 |
| Confirmar compra | ✅ + cupom 🆕 + Pix direto 🆕 (BOT_STORE não tinha Pix direto) |
| Entrega automática imediata / manual | ✅ |
| Jogo: pedir dados (ID/tag/usuário) antes de entregar | 🆕 genérico "pedir dados do cliente" por produto |
| ⚡ Ofertas + preferências de anúncios (opt-in/out) | 🆕 |
| Adicionar saldo: valor mínimo configurável, nome+CPF/e-mail por gateway | ✅ mínimo editável 🆕, máximo R$ 1.000 e anti-spam 1/min 🆕 |
| Pix QR + copia-e-cola + verificar pagamento | ✅ |
| Confirmação só consultando o provedor (webhook nunca credita) | ✅ |
| 🧾 Histórico Pix | 🆕 |
| 🎁 Resgatar gift (crédito na carteira) | 🆕 multiuso, 1 resgate por usuário |
| 📦 Minhas compras + abrir pedido e rever entrega | ✅ detalhe 🆕 |
| 📖 Regras | 🆕 texto único editável (BOT_STORE: 7 páginas fixas) |
| Suporte por tipo (geral/pedidos/pagamentos) + meus atendimentos | 🆕 |
| Chat do ticket contínuo | 🆕 (sem grupo de tópicos; conversa no próprio bot) |
| Catálogo fixo de marcas (13 streaming, 11 gift cards, jogos) | ⛔ aqui cada dono cria categorias/produtos dele; seed inicial editável já existia ✅ |

## BOT_STORE — ADM

| Função (BOT_STORE) | Status |
| --- | --- |
| Produtos: preço, descrição, ativar/desativar, oferta | ✅ edição completa 🆕 |
| Criar/excluir produto e categoria (não existia no BOT_STORE) | 🆕 (pedido pela dona) |
| Estoque: adicionar itens um por linha | ✅ |
| Gerenciar estoque: ver itens, apagar item, limpar disponível | 🆕 |
| Importar estoque de arquivo TXT / exportar TXT | 🆕 (BOT_STORE também tinha PDF e formatos em massa por marca: ⛔ formato específico da loja dela) |
| Estoque geral streaming/gift cards em massa com cabeçalhos | ⛔ formato específico do catálogo fixo dela |
| Dados da recarga de jogos (valor original, bônus, método, formato ID) | 🆕 equivalente: promoção, bônus, pedir dados |
| Clientes: listas/filtros, pesquisar | 🆕 (compradores, Pix pagos, bloqueados, recentes, busca) |
| Ficha do cliente: dar/retirar saldo, pedidos, banir/desbanir | 🆕 |
| Pedidos: filtros por status, detalhe, concluir, cancelar, estornar | 🆕 (pendentes já existiam ✅) |
| Reenviar entrega | 🆕 |
| Pagamentos: gateways mascarados, editar, ver 30s, webhook, ativar | ✅ (só MisticPay/Mercado Pago/WyzeCash; ObyPay/Wyvi/PurinCash ⛔ por regra da dona) |
| Excluir credencial | ✅ (BOT_STORE não tinha) |
| Pix pagos | ✅ |
| Gifts: criar código, valor, usos, publicar no canal, desativar | 🆕 gerar/publicar/excluir; código multiuso |
| Tickets ADM: listar, detalhe, responder, fechar | ✅ conversa contínua/reabrir 🆕 |
| Ticket em tópico de grupo de suporte, ban/estorno dentro do tópico | ⛔ sem grupo de tópicos; ações equivalentes na ficha/pedido 🆕 |
| Relatórios/estatísticas | 🆕 |
| Canal obrigatório + link, canal de notificações | 🆕 |
| Anunciar no canal / aviso aos clientes | 🆕 |
| Anúncios automáticos (canal ou privado opt-in, por intervalo) | 🆕 simplificado (sem mídia/horários fixos) |
| Comprovantes no canal ON/OFF | 🆕 |
| Testar modelos de comprovante fictícios | ⛔ cosmético |
| Sequências de numeração de pedidos/Pix | ⛔ cosmético |
| Manutenção on/off | 🆕 |
| Processamento de jogos com prazo | ⛔ específico do fluxo de jogos dela |
| Depósito mínimo configurável | 🆕 |
| Personalização: boas-vindas, imagem, nome, suporte | ✅ textos 🆕 |
| Tema Natal, emojis Premium personalizados, artes de notificação (46 artes), banner de catálogo | ⛔ personalização visual específica da marca dela |
| 🎭 Notificações 24h fake (vendas simuladas no canal) | ⛔ **não replicado**: simulação de vendas para enganar clientes |
| Auto-real: concluir/cancelar pedidos reais aleatoriamente | ⛔ **não replicado**: mexeria em pedidos reais sem o dono |
| Backup Telegram (gerar/restaurar com chave) | 🆕 backup/exportação da loja (sem restauração automática; backup geral da plataforma já existia ✅) |

## Prints da dona (3 levas) — implementado

Fonte: prints enviados pela Leticia (RECARGA CRÉDITO + Leãozinho
Store), além dos repositórios. Nenhum dado real dos prints foi
reproduzido.

| Função (prints) | Status |
| --- | --- |
| Carteiras separadas Recargas/Gigas/eSIM (+Loja), tela Adicionar saldo por carteira | 🆕 |
| Compra: Pix direto / pagar com saldo do módulo / adicionar saldo do módulo | 🆕 |
| eSIM planos por operadora com GB/preço/estoque, DDD desejado | 🆕 seed TIM 35GB, Vivo 60/80GB, Claro 100GB (preços editáveis) |
| eSIM entrega: número, SM-DP+, código ativação/confirmação, referência, QR, não compartilhe | 🆕 estoque aceita todos os campos |
| Minhas contratações por módulo, Menu/Voltar | 🆕 |
| Gigas: operadora, saldo exclusivo, adicionar saldo, contratações | 🆕 |
| Regras por assunto (gerais/Store/Recargas/Gigas/eSIM) editáveis | 🆕 |
| Central de Atendimento: motivos, Meus tickets, Instruções, banner/GIF/vídeo configurável | 🆕 |
| Notificação NOVO USUÁRIO VERIFICADO ao dono com botão Ver perfil no ADM | 🆕 |
| Notificação pedido entregue/novo com produto/plano/valor/data/cliente/destino + Abrir pedido | 🆕 |
| Backup e restauração do cliente: gerar, restaurar com confirmação, chave de recuperação, automático diário 03h | 🆕 criptografado, só dados do tenant, sem credenciais |
| Produtos/estoque por categorias + estoque geral por categoria (cabeçalhos === produto ===) | 🆕 |
| Clientes: Todos/Recentes/Ativos 30d/Verificados/Pix pagos/Compradores/Banidos/Pesquisar | 🆕 |
| Pedidos: Buscar/Todos/Pendentes/Entregues/Cancelados/Estornados + por módulo com contadores | 🆕 |
| Relatório geral + botões Clientes/Pedidos/Pix pagos | 🆕 |
| Configurações: canal obrigatório, link, grupo suporte, notificações, Anunciar, anúncios automáticos, comprovantes, sequências, manutenção, processamento/prazo, depósito mínimo, backup | 🆕 |
| ADM Store: Produtos/Clientes/Relatórios/Pedidos/Pagamentos/Personalização/Notificações/Gifts/Tickets/Configurações/Backup | 🆕 |
| /start Store: perfil, categorias, Ofertas, Adicionar saldo, Minhas compras, Histórico Pix, Suporte, Resgatar gift, Regras | 🆕 |
| Recarga ADM: manutenção, prazo, bloqueios de números, backup, suporte | 🆕 |
| Resumo diário real (verificados, depósitos, Pix diretos, total; só clientes reais), atualizar, auto 23h55, relatórios | 🆕 |
| Personalização: tema Natal, botões do menu mostrar/ocultar, boas-vindas, regras, comprovantes | 🆕 (emojis premium ⛔ cosmético da marca) |
| Catálogo e preços: planos, gigas/eSIM, contratação de bots/serviços, outros bots divulgação, ofertas relâmpago, operadoras | 🆕 textos configuráveis pelo dono |
| Financeiro: numeração pedidos/Pix, plataformas, Pix pendentes/pagos/arquivados, contratações pagas, depósito mínimo | 🆕 |
| Saldo em dobro/bônus por faixas (%/mínimo 1ª e 2ª faixa, ativar cada uma), texto no /start | 🆕 multiplicador configurável (2x, 3x...) |
| Usuários: meu perfil ADM, verificados, clientes, cadastros recentes, banidos/indisponíveis | 🆕 (compradores de bots/hospedagem = categorias configuráveis de serviços) |
| Central ADM: grupo, abertos/encerrados, buscar ticket, instruções, GIF/vídeo, configurar grupo | 🆕 |
| Pedidos por módulo/status com contadores, números bloqueados/concluídos, históricos, automação de pedidos reais on/off | 🆕 automação conclui recarga/gigas pendentes |
| ADM Recarga: manutenção, automações, pedidos, central, usuários, financeiro, catálogo/promoções, personalização, comunicação, resumo, relatórios, configurações; cabeçalho estado/notificações/automação | 🆕 |
| /start Recarga: tema sazonal, perfil, saldos das carteiras, promoção detalhada, ofertas, módulos, adicionar saldo, pedidos, regras, suporte, contratar bots, outros bots | 🆕 |
| Automações 24h fake (vendas simuladas) | ⛔ não replicado: simulação enganosa |

## BOT_RECARGA_1 (repositório) — status

| Função | Status |
| --- | --- |
| Canal obrigatório, manutenção, boas-vindas editável, menu ocultável, tema natalino | 🆕 |
| Recarga Vivo/Claro/TIM planos editáveis, repetir última recarga, corrigir número, número bloqueado recusado | 🆕 (planos seed editáveis; cadastro nome/CPF só quando gateway exige) |
| Ofertas relâmpago/promoções | 🆕 via preço promocional + lista de ofertas (campanha 24h/vagas: parcial) |
| Gigas operadora/modalidade/pacote, carteira exclusiva, prazo | 🆕 produtos editáveis por categoria |
| eSIM estoque por DDD, entrega automática QR/dados, rever em Meus pedidos | 🆕 |
| 3 carteiras, depósito mínimo configurável, Pix copia/QR/verificar, bônus saldo em dobro | 🆕 |
| Meus pedidos/contratações, detalhe, repetir recarga | 🆕 (comprovante em imagem: ⛔ texto equivalente) |
| Regras gerais/gigas/eSIM | 🆕 por assunto editáveis |
| Tickets por motivo, meus tickets, instruções, GIF/vídeo, grupo suporte | 🆕 (tópicos do grupo: parcial, aviso no grupo) |
| Contratar bots/serviços e outros bots | 🆕 textos/catálogo configuráveis pelo dono, sem marca dela |
| ADM pedidos: buscar, abas por módulo/status, atender, concluir, queimado/inativo/não possível com estorno+bloqueio do número, cancelar/estornar | 🆕 |
| Usuários: perfil ADM, verificados, clientes, recentes, banidos, pesquisar, dar/tirar saldo por carteira, mensagem, bloquear | 🆕 (ban com prazo/silencioso: parcial) |
| Financeiro: numeração, plataformas (só 3 permitidas), Pix pendentes/pagos/arquivados, aprovar Pix manualmente, suspender novos Pix, diagnóstico, contratações pagas, depósito mínimo, saldo em dobro 2 faixas | 🆕 (saldo da plataforma/monitor saque: ⛔ específico de gateway) |
| Catálogo: planos/preços, operadoras, promoções, ofertas relâmpago, gigas/eSIM catálogo+estoque, serviços, divulgação | 🆕 (estoque eSIM por PDF: ⛔ TXT/QR/código) |
| Personalização: tema, botões menu, boas-vindas, regras, comprovantes on/off | 🆕 (emojis premium/molduras: ⛔ cosmético) |
| Comunicação: canal notificações, broadcast com confirmação, anúncios automáticos, lembrete recompra | 🆕 parcial (anúncios por intervalo; horários/mídia: parcial) |
| Automações reais (concluir pedidos) | 🆕 toggle (probabilidades queimado/inativo: ⛔ desfecho manual pelo dono) |
| Notificações 24h fake | ⛔ não replicado: simulação enganosa |
| Relatórios/resumo diário | 🆕 (imagem: ⛔ texto) |
| Configurações: manutenção, prazo recargas, bloqueios com prazo, backup/restauração, suporte | 🆕 |

"""ADM do dono do bot cliente: paridade com BOT_STORE + BOT_RECARGA_1.

Cada função tem seu botão: pedidos, tickets, catálogo/categorias,
produtos (edição completa), estoque, usuários/saldo, cupons, brindes,
estatísticas, canal de notificações, textos, configurações e aviso
para clientes. Tudo isolado por tenant.
"""
import json
import re
import secrets
from datetime import timedelta

from . import pix
from .catalog import OPERATORS
from .common import (PAGE_SIZE, esc, fmt_phone, money, now_iso, page_window,
                     pagination_rows, parse_page)
from .db import parse_money
from .esim import ESIM_ACTIVATION
from .tenant import MODULE_ICON, MODULE_TITLE
from .telegram import TelegramError

MODULE_LABEL = {"store": "Store", "recarga": "Recargas",
                "gigas": "Gigas", "sim": "eSIM (chip virtual)"}
ORDER_LABEL = {"pending": "⏳ pendente", "processing": "🔵 em atendimento",
               "completed": "✅ concluído", "canceled": "❌ cancelado"}


class TenantAdminMixin:
    # --- entrada ---------------------------------------------------------
    def _tenant_admin(self, ctx, state, data):
        db, tenant, cb = self.db, ctx.tenant, ctx.callback
        tid = tenant["id"]
        if cb in ("adm:home", "") or ctx.text.startswith("/admin"):
            return self._adm_home(ctx)
        if self.handle_gateway_callback(ctx, tid, cb):
            return
        handler = self._adm_route(ctx, cb)
        if handler is not None:
            return handler
        return self._adm_home(ctx)

    def _adm_route(self, ctx, cb):
        tid = ctx.tenant["id"]
        parts = cb.split(":")
        if cb.startswith("adm2:"):
            return self._adm2_route(ctx, cb)
        # pedidos
        if cb == "adm:orders" or re.fullmatch(r"adm:orders:\d+", cb):
            return self._adm_orders(ctx, "pending",
                                    parse_page(parts, 2))
        if cb.startswith("adm:ordtab:"):
            return self._adm_orders(ctx, parts[2], parse_page(parts, 3))
        if cb.startswith("adm:order:"):
            return self._adm_order_detail(ctx, int(parts[2]))
        if cb.startswith("adm:done:"):
            return self._adm_order_done(ctx, int(parts[2]))
        if cb.startswith("adm:cancel:"):
            return self._adm_order_cancel(ctx, int(parts[2]))
        if cb.startswith("adm:refund:"):
            return self._adm_order_refund(ctx, int(parts[2]))
        if cb.startswith("adm:resend:"):
            return self._adm_order_resend(ctx, int(parts[2]))
        # tickets
        if cb == "adm:tickets" or cb.startswith("adm:tickets:"):
            return self._adm_tickets(ctx, parse_page(parts, 2))
        if cb.startswith("adm:ticketclose:"):
            return self._adm_ticket_close(ctx, int(parts[2]), close=True)
        if cb.startswith("adm:ticketreopen:"):
            return self._adm_ticket_close(ctx, int(parts[2]), close=False)
        if cb.startswith("adm:ticketreply:"):
            ticket_id = int(parts[2])
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_ticket_reply", {"ticket_id": ticket_id})
            return ctx.show(f"💬 Envie a resposta do ticket #{ticket_id}:")
        if cb.startswith("adm:ticket:"):
            return self._adm_ticket_view(ctx, int(parts[2]))
        # catálogo / categorias
        if cb == "adm:catalog":
            return self._adm_catalog(ctx)
        if cb.startswith("adm:catmod:"):
            return self._adm_categories(ctx, parts[2])
        if cb.startswith("adm:cat:"):
            return self._adm_category_detail(ctx, int(parts[2]))
        if cb.startswith("adm:newcat:"):
            module = parts[2]
            self.db.set_session("tenant", tid, ctx.user_id, "adm_newcat",
                                {"module": module})
            return ctx.show(
                f"➕ <b>Nova categoria — {MODULE_LABEL.get(module, module)}</b>"
                "\n\nEnvie o nome da categoria (pode ter emoji).\n\n"
                "Exemplos: <code>🎬 Streaming</code>, <code>Vivo</code>, "
                "<code>🔥 Promoções</code>")
        if cb.startswith("adm:catrename:"):
            self.db.set_session("tenant", tid, ctx.user_id, "adm_catrename",
                                {"category_id": int(parts[2])})
            return ctx.show("✏️ Envie o novo nome da categoria:")
        if cb.startswith("adm:cattoggle:"):
            cat_id = int(parts[2])
            self.db.x("UPDATE categories SET active=1-active WHERE id=? "
                      "AND tenant_id=?", (cat_id, tid))
            return self._adm_category_detail(ctx, cat_id)
        if cb.startswith("adm:catdelyes:"):
            return self._adm_category_delete(ctx, int(parts[2]))
        if cb.startswith("adm:catdel:"):
            cat = self._category(ctx, int(parts[2]))
            if not cat:
                return ctx.show("Categoria não encontrada.")
            return ctx.show(
                f"🗑️ Excluir a categoria <b>{esc(cat['name'])}</b>?\n\n"
                "Os produtos dela não são apagados: eles vão para "
                "“Sem categoria”.",
                [[("✅ Sim, excluir", f"adm:catdelyes:{cat['id']}")],
                 [("❌ Cancelar", f"adm:cat:{cat['id']}")]])
        # produtos
        if cb == "adm:products" or cb.startswith("adm:products:"):
            return self._adm_products(ctx, parse_page(parts, 2))
        if cb.startswith("adm:prod:"):
            return self._adm_product_detail(ctx, int(parts[2]))
        if cb == "adm:newproduct":
            return self._adm_new_product_start(ctx)
        if cb == "adm:newproduct:text":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_newproduct", {})
            labels = {"store": "store", "recarga": "recarga",
                      "gigas": "gigas", "sim": "esim"}
            modules = "/".join(labels.get(m, m)
                               for m in ctx.tenant["modules"].split(","))
            return ctx.show(
                "➕ <b>Novo produto (atalho por texto)</b>\n\n"
                "Envie os dados neste formato, separados por <b>|</b>:\n\n"
                "<code>modulo|categoria|nome|preco|entrega|operadora|"
                "validade</code>\n\n"
                f"Módulos do seu bot: <b>{modules}</b>\n\n"
                "Entrega: <b>auto</b> (estoque) ou <b>manual</b>.\n\n"
                "<code>store|🎬 Streaming|Netflix tela 30 dias|14,90|auto|"
                "|30 dias</code>")
        if cb.startswith("adm:npmod:"):
            return self._adm_np_category(ctx, parts[2])
        if cb.startswith("adm:npcat:"):
            return self._adm_np_name(ctx, int(parts[2]))
        if cb == "adm:npnewcat":
            state, data = self.db.session("tenant", tid, ctx.user_id)
            self.db.set_session("tenant", tid, ctx.user_id, "adm_np_newcat",
                                data)
            return ctx.show("➕ Envie o nome da nova categoria:")
        if cb.startswith("adm:npdel:"):
            return self._adm_np_delivery(ctx, parts[2])
        if cb.startswith("adm:nop:"):
            return self._adm_np_operator(ctx, parts[2])
        # edição de produto
        edit_prompts = {
            "adm:rename": ("adm_rename", "✏️ Envie o novo nome do produto/plano:"),
            "adm:desc": ("adm_desc", "📝 Envie a nova descrição do produto "
                                     "(ou <b>-</b> para apagar):"),
            "adm:price": ("adm_price", "💲 Envie o novo preço (ex.: 14,90):"),
            "adm:promo": ("adm_promo", "🔥 Envie o preço promocional "
                                       "(ex.: 9,90) ou <b>0</b> para tirar "
                                       "a promoção:"),
            "adm:bonus": ("adm_bonus", "🎁 Envie o texto do bônus "
                                       "(ex.: +5GB de bônus) ou <b>-</b> "
                                       "para apagar:"),
            "adm:validity": ("adm_validity", "📅 Envie a validade "
                                             "(ex.: 30 dias) ou <b>-</b>:"),
            "adm:recharge": ("adm_recharge", "📱 Envie o valor do crédito "
                                             "da recarga (ex.: 20):"),
        }
        for prefix, (state_name, prompt) in edit_prompts.items():
            if cb.startswith(prefix + ":"):
                self.db.set_session("tenant", tid, ctx.user_id, state_name,
                                    {"product_id": int(parts[2])})
                return ctx.show(prompt)
        if cb.startswith("adm:prodcat:"):
            return self._adm_product_category(ctx, int(parts[2]))
        if cb.startswith("adm:setcat:"):
            pid, cat_id = int(parts[2]), int(parts[3])
            cat = self._category(ctx, cat_id)
            if cat:
                self.db.x("UPDATE products SET category=? WHERE id=? "
                          "AND tenant_id=?", (cat["name"], pid, tid))
            return self._adm_product_detail(ctx, pid)
        if cb.startswith("adm:delivery:"):
            pid = int(parts[2])
            p = self._product(ctx, pid)
            if p:
                new = "manual" if p["delivery"] == "auto" else "auto"
                self.db.x("UPDATE products SET delivery=? WHERE id=? "
                          "AND tenant_id=?", (new, pid, tid))
            return self._adm_product_detail(ctx, pid)
        if cb.startswith("adm:operator:"):
            pid = int(parts[2])
            rows = [[(op, f"adm:setop:{pid}:{op}")] for op in OPERATORS]
            rows.append([("Sem operadora", f"adm:setop:{pid}:-")])
            rows.append([("⬅️ Produto", f"adm:prod:{pid}")])
            return ctx.show("📡 <b>Operadora do produto</b>\n\n"
                            "Escolha a operadora:", rows)
        if cb.startswith("adm:setop:"):
            pid = int(parts[2])
            operator = "" if parts[3] == "-" else parts[3]
            self.db.x("UPDATE products SET operator=? WHERE id=? "
                      "AND tenant_id=?", (operator, pid, tid))
            return self._adm_product_detail(ctx, pid)
        if cb.startswith("adm:toggle:"):
            pid = int(parts[2])
            self.db.x("UPDATE products SET active=1-active WHERE id=? "
                      "AND tenant_id=?", (pid, tid))
            return self._adm_product_detail(ctx, pid)
        if cb.startswith("adm:dup:"):
            return self._adm_product_duplicate(ctx, int(parts[2]))
        if cb.startswith("adm:delyes:"):
            pid = int(parts[2])
            self.db.x("DELETE FROM stock WHERE tenant_id=? AND product_id=?",
                      (tid, pid))
            self.db.x("DELETE FROM products WHERE id=? AND tenant_id=?",
                      (pid, tid))
            return ctx.show("🗑️ Produto excluído.",
                            [[("⬅️ Produtos", "adm:products")]])
        if cb.startswith("adm:del:"):
            p = self._product(ctx, int(parts[2]))
            if not p:
                return ctx.show("Produto não encontrado.")
            return ctx.show(
                f"🗑️ Excluir <b>{esc(p['name'])}</b>?\n\n"
                "O estoque dele também é apagado. Isso não tem volta.",
                [[("✅ Sim, excluir", f"adm:delyes:{p['id']}")],
                 [("❌ Cancelar", f"adm:prod:{p['id']}")]])
        # estoque
        if cb.startswith("adm:stockview:"):
            return self._adm_stock_view(ctx, int(parts[2]),
                                        parse_page(parts, 3))
        if cb.startswith("adm:stockitemdel:"):
            item_id = int(parts[2])
            row = self.db.one(
                "SELECT product_id FROM stock WHERE id=? AND tenant_id=? "
                "AND status='available'", (item_id, tid))
            self.db.x("DELETE FROM stock WHERE id=? AND tenant_id=? "
                      "AND status='available'", (item_id, tid))
            if row:
                return self._adm_stock_view(ctx, row["product_id"])
            return ctx.show("Item de estoque não encontrado.")
        if cb.startswith("adm:stockclearyes:"):
            pid = int(parts[2])
            self.db.x("DELETE FROM stock WHERE tenant_id=? AND product_id=? "
                      "AND status='available'", (tid, pid))
            return ctx.show("🗑️ Estoque disponível apagado.",
                            [[("⬅️ Produto", f"adm:prod:{pid}")]])
        if cb.startswith("adm:stockclear:"):
            pid = int(parts[2])
            return ctx.show(
                "🗑️ Apagar todo o estoque disponível deste produto?",
                [[("✅ Sim, apagar", f"adm:stockclearyes:{pid}")],
                 [("❌ Cancelar", f"adm:prod:{pid}")]])
        if cb.startswith("adm:stockqr:") or cb.startswith("adm:stockcode:"):
            return self._adm_stock_esim(ctx, parts)
        if cb.startswith("adm:stock:"):
            return self._adm_stock_start(ctx, int(parts[2]))
        # usuários / saldo
        if cb == "adm:users" or cb.startswith("adm:users:"):
            return self._adm_users(ctx, parse_page(parts, 2))
        if cb.startswith("adm:userorders:"):
            return self._adm_user_orders(ctx, int(parts[2]),
                                         parse_page(parts, 3))
        if cb.startswith("adm:useradd:") or cb.startswith("adm:userremove:"):
            add = cb.startswith("adm:useradd:")
            uid = int(parts[2])
            modules = [m for m in ctx.tenant["modules"].split(",") if m]
            if len(modules) > 1:
                from .tenant import WALLET_TITLE
                rows = [[(WALLET_TITLE[m],
                          f"adm2:balmod:{'add' if add else 'remove'}:"
                          f"{uid}:{m}")] for m in modules]
                rows.append([("⬅️ Cliente", f"adm:user:{uid}")])
                return ctx.show(
                    f"{'➕ Adicionar' if add else '➖ Remover'} saldo — "
                    "escolha a carteira:", rows)
            self.db.set_session(
                "tenant", tid, ctx.user_id,
                "adm_user_balance",
                {"user_id": int(parts[2]), "sign": 1 if add else -1})
            return ctx.show(
                ("➕ <b>Adicionar saldo</b>" if add
                 else "➖ <b>Remover saldo</b>")
                + f"\n\nCliente: {parts[2]}\n\nEnvie o valor (ex.: 10 ou "
                  "29,90):")
        if cb.startswith("adm:userban:"):
            uid = int(parts[2])
            self.db.touch_tenant_user(tid, uid)
            self.db.x("UPDATE tenant_users SET banned=1-banned WHERE "
                      "tenant_id=? AND user_id=?", (tid, uid))
            return self._adm_user_detail(ctx, uid)
        if cb.startswith("adm:usermsg:"):
            self.db.set_session("tenant", tid, ctx.user_id, "adm_user_msg",
                                {"user_id": int(parts[2])})
            return ctx.show(f"💬 Envie a mensagem para o cliente {parts[2]}:")
        if cb.startswith("adm:user:"):
            return self._adm_user_detail(ctx, int(parts[2]))
        # cupons e brindes
        if cb == "adm:coupons" or cb.startswith("adm:coupons:"):
            return self._adm_coupons(ctx, parse_page(parts, 2))
        if cb == "adm:newcoupon":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_coupon_code", {})
            return ctx.show("🎟️ <b>Novo cupom</b>\n\nEnvie o código do "
                            "cupom (ex.: <code>PROMO10</code>):")
        if cb.startswith("adm:couponkind:"):
            state, data = self.db.session("tenant", tid, ctx.user_id)
            data["kind"] = parts[2]
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_coupon_value", data)
            return ctx.show(
                "🎟️ Envie o valor do desconto:\n\n"
                + ("Ex.: <code>10</code> para 10% de desconto."
                   if parts[2] == "percent"
                   else "Ex.: <code>5</code> para R$ 5,00 de desconto."))
        if cb.startswith("adm:coupontoggle:"):
            self.db.x("UPDATE coupons SET active=1-active WHERE id=? "
                      "AND tenant_id=?", (int(parts[2]), tid))
            return self._adm_coupons(ctx)
        if cb.startswith("adm:coupondel:"):
            self.db.x("DELETE FROM coupons WHERE id=? AND tenant_id=?",
                      (int(parts[2]), tid))
            return self._adm_coupons(ctx)
        if cb == "adm:gifts" or cb.startswith("adm:gifts:"):
            return self._adm_gifts(ctx, parse_page(parts, 2))
        if cb == "adm:newgift":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_gift", {})
            return ctx.show(
                "🎁 <b>Gerar códigos de brinde</b>\n\n"
                "Envie o valor e a quantidade, assim:\n\n"
                "<code>10 5</code>\n\n"
                "Isso gera 5 códigos de R$ 10,00 de saldo para você "
                "distribuir. O cliente resgata em Carteira → Resgatar "
                "brinde.")
        if cb.startswith("adm:giftdel:"):
            self.db.x("DELETE FROM gift_codes WHERE id=? AND tenant_id=? "
                      "AND status='available'", (int(parts[2]), tid))
            return self._adm_gifts(ctx)
        # estatísticas, canal, textos, configurações, aviso, exportar
        if cb == "adm:stats":
            return self._adm_stats(ctx)
        if cb == "adm:channel":
            return self._adm_channel(ctx)
        if cb == "adm:channelset":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_channel", {})
            return ctx.show(
                "📣 <b>Canal de notificações da loja</b>\n\n"
                "Envie o canal: <code>@meucanal</code> ou o ID numérico "
                "(<code>-1001234567890</code>).\n\n"
                "⚠️ Adicione este bot como <b>administrador</b> do canal, "
                "com permissão de postar mensagens.")
        if cb == "adm:channeltest":
            ok = self.notify_tenant_channel(
                ctx.tenant,
                "📣 <b>Teste do canal de notificações</b>\n\n"
                "Funcionando! As vendas e pedidos da loja serão avisados "
                "aqui. 🎉", force=True)
            return ctx.show(
                "✅ Mensagem de teste enviada ao canal!" if ok else
                "⚠️ Não consegui postar no canal.\n\nConfira se o canal "
                "está certo e se este bot é administrador dele com "
                "permissão de postar.",
                [[("⬅️ Canal", "adm:channel")]])
        if cb == "adm:channeldel":
            self.db.tset(tid, "notify_channel", "")
            return self._adm_channel(ctx)
        if cb == "adm:texts":
            return self._adm_texts(ctx)
        if cb == "adm:rules":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_rules", {})
            return ctx.show("📜 Envie o novo texto de <b>regras</b> da loja "
                            "(aparece no botão Regras do cliente):")
        if cb == "adm:welcome":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_welcome",
                                {})
            return ctx.show("✏️ Envie o texto de boas-vindas da sua loja:")
        if cb == "adm:storename":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_storename",
                                {})
            return ctx.show("🏪 Envie o novo nome de vendas da loja:")
        if cb == "adm:welcomeimage":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_welcome_image", {})
            return ctx.show("🖼️ Envie a nova imagem de boas-vindas "
                            "(foto/logo da loja):")
        if cb == "adm:welcomeimagedel":
            self.db.x("UPDATE tenants SET welcome_image='' WHERE id=?",
                      (tid,))
            return ctx.show("🗑️ Imagem de boas-vindas removida.",
                            [[("⬅️ Textos", "adm:texts")]])
        if cb == "adm:support":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_support",
                                {})
            return ctx.show("💬 Envie o @username de suporte "
                            "(ex.: @minhaloja) ou <b>-</b> para remover:")
        if cb == "adm:settings":
            return self._adm_settings(ctx)
        if cb == "adm:storeclosed":
            closed = self.db.tget(tid, "store_closed") == "1"
            self.db.tset(tid, "store_closed", "0" if closed else "1")
            return self._adm_settings(ctx)
        if cb == "adm:deadline":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_deadline", {})
            return ctx.show("⏱️ Envie o prazo estimado das recargas/"
                            "pedidos manuais (ex.: <code>até 30 minutos</code>) "
                            "ou <b>-</b> para remover:")
        if cb == "adm:mindeposit":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_mindeposit", {})
            return ctx.show("💰 Envie o depósito mínimo da carteira "
                            "(ex.: 5 ou 10,50):")
        if cb == "adm:broadcast":
            total = self.db.one(
                "SELECT COUNT(*) c FROM tenant_users WHERE tenant_id=? "
                "AND banned=0", (tid,))["c"]
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_broadcast", {})
            return ctx.show(
                "📣 <b>Aviso para os clientes</b>\n\n"
                f"Clientes que já abriram o bot: <b>{total}</b>\n\n"
                "Envie o texto do aviso. Você confirma antes de enviar.")
        if cb == "adm:broadcastyes":
            return self._adm_broadcast_send(ctx)
        if cb == "adm:export":
            return self._adm_export(ctx)
        if cb == "adm:storebackup":
            return self._adm_store_backup(ctx)
        if cb == "adm:announcements":
            return self._adm_announcements(ctx)
        if cb == "adm:newannounce":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_announce_title", {})
            return ctx.show("🔔 <b>Novo anúncio automático</b>\n\n"
                            "Envie um título interno para identificar "
                            "(ex.: Promo sexta):")
        if cb.startswith("adm:announcedest:"):
            state, data = self.db.session("tenant", tid, ctx.user_id)
            data["destination"] = parts[2]
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_announce_hours", data)
            return ctx.show("🔔 De quantas em quantas horas o anúncio "
                            "repete?\n\nEnvie o número de horas "
                            "(ex.: 6, 12, 24):")
        if cb.startswith("adm:announcetoggle:"):
            self.db.x("UPDATE announcements SET active=1-active WHERE "
                      "id=? AND tenant_id=?", (int(parts[2]), tid))
            return self._adm_announcements(ctx)
        if cb.startswith("adm:announcedel:"):
            self.db.x("DELETE FROM announcements WHERE id=? AND tenant_id=?",
                      (int(parts[2]), tid))
            return self._adm_announcements(ctx)
        if cb == "adm:reqchannel":
            return self._adm_required_channel(ctx)
        if cb == "adm:reqchannelset":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_reqchannel", {})
            return ctx.show(
                "📢 <b>Canal obrigatório da loja</b>\n\n"
                "Envie o canal/grupo: <code>@meucanal</code> ou ID "
                "numérico.\n\n"
                "O cliente só usa a loja depois de entrar nele. Este bot "
                "precisa ser administrador do canal.")
        if cb == "adm:reqchanneldel":
            self.db.tset(tid, "required_channel", "")
            self.db.tset(tid, "required_channel_url", "")
            return self._adm_required_channel(ctx)
        if cb == "adm:receipts":
            current = self.db.tget(tid, "receipts_channel", "1") == "1"
            self.db.tset(tid, "receipts_channel", "0" if current else "1")
            return self._adm_settings(ctx)
        if cb.startswith("adm:askinfo:"):
            self.db.set_session("tenant", tid, ctx.user_id, "adm_askinfo",
                                {"product_id": int(parts[2])})
            return ctx.show(
                "🎮 <b>Pedir dados do cliente</b>\n\n"
                "Envie o que o cliente deve informar antes de comprar "
                "(ex.: <code>ID do jogador</code>, "
                "<code>usuário do Roblox</code>).\n\n"
                "Envie <b>-</b> para não pedir nada.")
        if cb.startswith("adm:stockimport:"):
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_stock_import",
                                {"product_id": int(parts[2])})
            return ctx.show(
                "📥 <b>Importar estoque de arquivo TXT</b>\n\n"
                "Envie o arquivo .txt com <b>um item por linha</b> "
                "(login:senha, código...).")
        if cb.startswith("adm:stockexport:"):
            return self._adm_stock_export(ctx, int(parts[2]))
        if cb == "adm:usersearch":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_user_search", {})
            return ctx.show("🔎 Envie nome, @username ou ID do cliente:")
        if cb.startswith("adm:userfilter:"):
            return self._adm_users_filter(ctx, parts[2],
                                          parse_page(parts, 3))
        if cb.startswith("adm:giftpublish:"):
            gift = self.db.one("SELECT * FROM gift_codes WHERE id=? AND "
                               "tenant_id=?", (int(parts[2]), tid))
            if not gift:
                return ctx.show("Brinde não encontrado.")
            ok = self.notify_tenant_channel(
                ctx.tenant,
                f"🎁 <b>Brinde liberado!</b>\n\n"
                f"Código: <code>{esc(gift['code'])}</code>\n\n"
                f"Valor: <b>{money(gift['amount'])}</b> de saldo\n\n"
                "Resgate no bot em Carteira → Resgatar brinde. Corre! 🏃",
                force=True)
            return ctx.show("✅ Brinde publicado no canal!" if ok else
                            "⚠️ Configure o canal de notificações antes.",
                            [[("⬅️ Brindes", "adm:gifts")]])
        return None

    def _category(self, ctx, category_id):
        return self.db.one(
            "SELECT * FROM categories WHERE id=? AND tenant_id=?",
            (category_id, ctx.tenant["id"]))

    # --- dashboard ---------------------------------------------------------
    def _adm_home(self, ctx):
        db, tenant = self.db, ctx.tenant
        tid = tenant["id"]
        self.db.clear_session("tenant", tid, ctx.user_id)
        pending = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                         "AND status='pending'", (tid,))["c"]
        tickets = db.one("SELECT COUNT(*) c FROM tickets WHERE tenant_id=? "
                         "AND status='open'", (tid,))["c"]
        revenue = db.one("SELECT COALESCE(SUM(price),0) s FROM orders "
                         "WHERE tenant_id=? AND status='completed'",
                         (tid,))["s"]
        users = db.one("SELECT COUNT(*) c FROM tenant_users WHERE "
                       "tenant_id=?", (tid,))["c"]
        gateway = self.tenant_gateway(tid)
        closed = db.tget(tid, "store_closed") == "1"
        return ctx.show(
            f"👑 <b>ADM — {esc(tenant['sales_name'] or tenant['username'])}</b>"
            "\n\nEste é o painel de controle da sua loja.\n"
            "Só você tem acesso a ele.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            f"🛎️ Pedidos pendentes: <b>{pending}</b>\n\n"
            f"🎫 Tickets abertos: <b>{tickets}</b>\n\n"
            f"👥 Clientes da loja: <b>{users}</b>\n\n"
            f"💰 Vendas concluídas: <b>{money(revenue)}</b>\n\n"
            f"🏦 Pix: {esc(pix.GATEWAYS[gateway][0] if gateway in pix.GATEWAYS else 'não configurado')}\n\n"
            f"🏪 Estado do bot: {'⏸️ manutenção' if closed else '🟢 ativo'}\n\n"
            f"🔔 Notificações: {esc(self.db.tget(tid, 'notify_channel') or 'sem canal')}\n\n"
            f"🤖 Automação de pedidos: "
            f"{'🟢 ativa' if self.db.tget(tid, 'auto_process') == '1' else '⛔ inativa'}\n\n"
            "Escolha uma opção:",
            [[("🛎️ Pedidos", "adm:orders"), ("🎫 Tickets", "adm:tickets")],
             [("🗂️ Catálogo e categorias", "adm:catalog")],
             [("📦 Produtos", "adm:products"),
              ("➕ Novo produto", "adm:newproduct")],
             [("👥 Usuários e clientes", "adm2:users2"),
              ("📊 Relatório geral", "adm:stats")],
             [("💰 Financeiro e pagamentos", "adm2:finance"),
              ("📅 Resumo diário (hoje)", "adm2:daily")],
             [("🎟️ Cupons", "adm:coupons"), ("🎁 Brindes", "adm:gifts")],
             [("💳 Pagamentos e gateways", "adm:gateway")],
             [("📣 Canal de notificações", "adm:channel"),
              ("💬 Suporte", "adm:support")],
             [("✏️ Textos e imagem", "adm:texts"),
              ("⚙️ Configurações", "adm:settings")],
             [("📣 Aviso aos clientes", "adm:broadcast"),
              ("🔔 Anúncios automáticos", "adm:announcements")],
             [("🎨 Personalização do bot", "adm2:personalize"),
              ("⚡ Ofertas relâmpago", "adm2:flashoffers")],
             [("📡 Operadoras", "adm2:operators"),
              ("📥 Exportar catálogo", "adm:export")],
             [("💾 Backup e restauração", "adm2:backupmenu")],
             [("🏠 Ver loja", "t:home")]])

    # --- pedidos -----------------------------------------------------------
    def _adm_orders(self, ctx, status, page=1):
        db, tid = self.db, ctx.tenant["id"]
        if status not in ORDER_LABEL:
            status = "pending"
        total = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                       "AND status=?", (tid, status))["c"]
        page, pages, offset = page_window(total, page)
        order = "ASC" if status == "pending" else "DESC"
        orders = db.q("SELECT * FROM orders WHERE tenant_id=? AND status=? "
                      f"ORDER BY id {order} LIMIT ? OFFSET ?",
                      (tid, status, PAGE_SIZE, offset))
        tabs = [(("• " if status == key else "") + label,
                 f"adm:ordtab:{key}:1")
                for key, label in ORDER_LABEL.items()]
        lines = [f"🛎️ <b>Pedidos — {ORDER_LABEL[status]}</b>"]
        rows = [tabs]
        for o in orders:
            lines.append(
                f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                f"{esc(o['title'])} — {money(o['price'])}\n\n"
                f"Cliente: {o['user_id']}"
                + (f"\n\n📱 Número: {fmt_phone(o['phone'])}"
                   if o["phone"] else "")
                + f"\n\n{(o['created_at'] or '')[:16].replace('T', ' ')}")
            row = [(f"🧾 Pedido #{o['id']}", f"adm:order:{o['id']}")]
            if status == "pending":
                row += [(f"✅ Concluir", f"adm:done:{o['id']}"),
                        (f"❌ Cancelar", f"adm:cancel:{o['id']}")]
            rows.append(row)
        if not orders:
            lines.append("Nenhum pedido aqui. 🎉")
        rows += pagination_rows(page, pages, f"adm:ordtab:{status}")
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _order(self, ctx, order_id):
        return self.db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?",
                           (order_id, ctx.tenant["id"]))

    def _adm_order_detail(self, ctx, order_id):
        o = self._order(ctx, order_id)
        if not o:
            return ctx.show("Pedido não encontrado.")
        lines = [f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                 f"{esc(o['title'])}\n\n"
                 f"Valor: <b>{money(o['price'])}</b>"
                 + (f"\n\n🎟️ Cupom: {esc(o['coupon_code'])} "
                    f"(-{money(o['discount'])})" if o["coupon_code"] else "")
                 + f"\n\nPagamento: "
                   f"{'Pix direto' if o['payment_method'] == 'pix' else 'saldo da carteira'}"
                 + f"\n\nStatus: {ORDER_LABEL.get(o['status'], o['status'])}"
                 + f"\n\nCliente: {o['user_id']}"
                 + (f"\n\n📱 Número: {fmt_phone(o['phone'])}"
                    if o["phone"] else "")
                 + f"\n\nCriado: {(o['created_at'] or '')[:16].replace('T', ' ')}"]
        rows = []
        if o["status"] in ("pending", "processing"):
            rows.append([("✅ Concluir", f"adm:done:{o['id']}"),
                         ("❌ Cancelar e reembolsar", f"adm:cancel:{o['id']}")])
            if o["status"] == "pending":
                rows.append([("🔵 Atender pedido",
                              f"adm2:orderattend:{o['id']}")])
            if o["module"] in ("recarga", "gigas"):
                rows.append([("🔥 Queimado", f"adm2:orderfail:{o['id']}:burned"),
                             ("🔴 Inativo", f"adm2:orderfail:{o['id']}:inactive")])
                rows.append([("⚠️ Não foi possível",
                              f"adm2:orderfail:{o['id']}:unable")])
        if o["status"] == "completed":
            rows.append([("↩️ Reembolsar na carteira",
                          f"adm:refund:{o['id']}")])
            if o["delivery_text"]:
                rows.append([("🔁 Reenviar entrega", f"adm:resend:{o['id']}")])
        rows.append([(f"👤 Cliente {o['user_id']}", f"adm:user:{o['user_id']}")])
        rows.append([("⬅️ Pedidos", f"adm:ordtab:{o['status']}:1")])
        return ctx.show("\n\n".join(lines), rows)

    def _adm_order_done(self, ctx, order_id):
        order = self._order(ctx, order_id)
        if not order or order["status"] != "pending":
            return ctx.show("Pedido não está mais pendente.")
        if order["module"] == "sim":
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                                "adm_delivery", {"order_id": order_id})
            return ctx.show(
                f"📲 <b>Entregar o eSIM do pedido #{order_id}</b>\n\n"
                "Envie a <b>foto do QR Code</b> do eSIM, ou envie o "
                "<b>código de ativação</b> em texto.\n\n"
                "O cliente recebe na hora, com as instruções de ativação.")
        if order["module"] == "store":
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                                "adm_delivery", {"order_id": order_id})
            return ctx.show(f"Envie o texto de entrega do pedido #{order_id} "
                            "(login, código...) ou envie <b>-</b> para "
                            "concluir sem texto:")
        return self._finish_order(ctx, order, "")

    def _adm_order_cancel(self, ctx, order_id):
        order = self._order(ctx, order_id)
        if not order or order["status"] != "pending":
            return ctx.show("Pedido não está mais pendente.")
        cur = self.db.x(
            "UPDATE orders SET status='canceled', finished_at=? WHERE id=? "
            "AND status='pending'", (now_iso(), order_id))
        if cur.rowcount == 1:
            self.db.credit(ctx.tenant["id"], order["user_id"],
                           order["price"], f"Estorno pedido #{order_id}",
                           f"REFUND{order_id}", module=order["module"])
            try:
                ctx.client.send_message(
                    order["user_id"],
                    f"❌ Pedido #{order_id} cancelado. "
                    f"{money(order['price'])} voltou para sua carteira.")
            except TelegramError:
                pass
        return ctx.show(f"❌ Pedido #{order_id} cancelado e valor devolvido "
                        "à carteira do cliente.",
                        [[("⬅️ Pedidos", "adm:orders")],
                         [("👑 ADM", "adm:home")]])

    def _adm_order_refund(self, ctx, order_id):
        order = self._order(ctx, order_id)
        if not order or order["status"] != "completed":
            return ctx.show("Só dá para reembolsar pedido concluído.")
        cur = self.db.x(
            "UPDATE orders SET status='canceled', finished_at=? WHERE id=? "
            "AND status='completed'", (now_iso(), order_id))
        if cur.rowcount == 1:
            self.db.credit(ctx.tenant["id"], order["user_id"],
                           order["price"], f"Reembolso pedido #{order_id}",
                           f"REFUND{order_id}", module=order["module"])
            try:
                ctx.client.send_message(
                    order["user_id"],
                    f"↩️ Pedido #{order_id} reembolsado: "
                    f"{money(order['price'])} voltou para sua carteira.")
            except TelegramError:
                pass
        return ctx.show(f"↩️ Pedido #{order_id} reembolsado na carteira do "
                        "cliente.", [[("⬅️ Pedidos", "adm:orders")]])

    def _adm_order_resend(self, ctx, order_id):
        order = self._order(ctx, order_id)
        if not order or not order["delivery_text"]:
            return ctx.show("Este pedido não tem entrega salva.")
        try:
            raw = self.db.decrypt(order["delivery_text"])
            payload = json.loads(raw)
            if isinstance(payload, dict) and payload.get("esim"):
                if payload.get("kind") == "qr" and payload.get("file_id"):
                    ctx.client.send_photo_id(
                        order["user_id"], payload["file_id"],
                        f"📷 QR Code do eSIM — pedido #{order_id}")
                elif payload.get("code"):
                    ctx.client.send_message(
                        order["user_id"],
                        f"🔑 Código de ativação do eSIM (pedido "
                        f"#{order_id}):\n\n<code>{esc(payload['code'])}</code>")
                ctx.client.send_message(order["user_id"], ESIM_ACTIVATION)
            else:
                raise ValueError
        except Exception:
            try:
                ctx.client.send_message(
                    order["user_id"],
                    f"🔐 Sua entrega (pedido #{order_id}):\n\n"
                    f"<code>{esc(self.db.decrypt(order['delivery_text']))}</code>")
            except TelegramError:
                return ctx.show("⚠️ Não consegui enviar ao cliente.")
        return ctx.show(f"🔁 Entrega do pedido #{order_id} reenviada.",
                        [[("⬅️ Pedido", f"adm:order:{order_id}")]])

    def _finish_order(self, ctx, order, delivery_text):
        db = self.db
        cur = db.x("UPDATE orders SET status='completed', finished_at=?, "
                   "delivery_text=? WHERE id=? AND status='pending'",
                   (now_iso(),
                    db.encrypt(delivery_text) if delivery_text else "",
                    order["id"]))
        if cur.rowcount != 1:
            return ctx.show("Pedido não está mais pendente.")
        msg = (f"🎉 <b>Pedido #{order['id']} concluído!</b>\n"
               f"{esc(order['title'])}"
               + (f"\n📱 {fmt_phone(order['phone'])}" if order["phone"] else ""))
        if delivery_text:
            msg += f"\n\n🔐 Sua entrega:\n<code>{esc(delivery_text)}</code>"
        try:
            ctx.client.send_message(order["user_id"], msg)
        except TelegramError:
            pass
        ctx.show(f"✅ Pedido #{order['id']} concluído e cliente avisado.",
                 [[("⬅️ Pedidos", "adm:orders")], [("👑 ADM", "adm:home")]])

    # --- tickets -------------------------------------------------------------
    def _adm_tickets(self, ctx, page=1):
        db, tid = self.db, ctx.tenant["id"]
        total = db.one("SELECT COUNT(*) c FROM tickets WHERE tenant_id=? "
                       "AND status='open'", (tid,))["c"]
        page, pages, offset = page_window(total, page)
        tickets = db.q("SELECT * FROM tickets WHERE tenant_id=? "
                       "AND status='open' ORDER BY id LIMIT ? OFFSET ?",
                       (tid, PAGE_SIZE, offset))
        lines, rows = ["🎫 <b>Tickets abertos</b>"], []
        for t in tickets:
            last = db.one("SELECT text FROM ticket_messages WHERE "
                          "ticket_id=? ORDER BY id DESC", (t["id"],))
            lines.append(f"🎫 <b>Ticket #{t['id']}</b>\n\n"
                         f"Cliente: {t['user_id']}\n\n"
                         f"{esc((last['text'] if last else '')[:120])}")
            rows.append([(f"💬 Ticket #{t['id']}", f"adm:ticket:{t['id']}"),
                         (f"✅ Fechar #{t['id']}",
                          f"adm:ticketclose:{t['id']}")])
        if not tickets:
            lines.append("Nenhum ticket aberto. 🎉")
        rows += pagination_rows(page, pages, "adm:tickets")
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_ticket_view(self, ctx, ticket_id):
        ticket = self.db.one(
            "SELECT * FROM tickets WHERE id=? AND tenant_id=?",
            (ticket_id, ctx.tenant["id"]))
        if not ticket:
            return ctx.show("Ticket não encontrado.")
        messages = self.db.q(
            "SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id",
            (ticket_id,))
        lines = [f"🎫 <b>Ticket #{ticket_id}</b> — "
                 f"{'🟢 aberto' if ticket['status'] == 'open' else '⚪ fechado'}"
                 f"\n\nCliente: {ticket['user_id']}"]
        for m in messages[-20:]:
            who = "🏪 Você" if m["sender_id"] == ctx.user_id else "🙋 Cliente"
            lines.append(f"{who}:\n{esc(m['text'])}")
        rows = []
        if ticket["status"] == "open":
            rows.append([("💬 Responder", f"adm:ticketreply:{ticket_id}"),
                         ("✅ Fechar", f"adm:ticketclose:{ticket_id}")])
        else:
            rows.append([("🔁 Reabrir", f"adm:ticketreopen:{ticket_id}")])
        rows.append([("⬅️ Tickets", "adm:tickets")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_ticket_close(self, ctx, ticket_id, close=True):
        self.db.x("UPDATE tickets SET status=? WHERE id=? AND tenant_id=?",
                  ("closed" if close else "open", ticket_id,
                   ctx.tenant["id"]))
        return ctx.show(
            f"{'✅ Ticket fechado' if close else '🔁 Ticket reaberto'} "
            f"#{ticket_id}.", [[("⬅️ Tickets", "adm:tickets")]])

    # --- catálogo / categorias -----------------------------------------------
    def _adm_catalog(self, ctx):
        tenant = ctx.tenant
        rows = []
        lines = ["🗂️ <b>Catálogo e categorias</b>\n\n"
                 "Escolha o módulo para gerenciar as categorias e os "
                 "produtos/planos dele."]
        for module in tenant["modules"].split(","):
            cats = self.db.one(
                "SELECT COUNT(*) c FROM categories WHERE tenant_id=? "
                "AND module=?", (tenant["id"], module))["c"]
            prods = self.db.one(
                "SELECT COUNT(*) c FROM products WHERE tenant_id=? "
                "AND module=?", (tenant["id"], module))["c"]
            lines.append(f"{MODULE_TITLE[module]}\n\n"
                         f"Categorias: {cats} • Produtos: {prods}")
            rows.append([(MODULE_TITLE[module], f"adm:catmod:{module}")])
        rows.append([("➕ Novo produto", "adm:newproduct")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_categories(self, ctx, module):
        tid = ctx.tenant["id"]
        cats = self.db.q(
            "SELECT * FROM categories WHERE tenant_id=? AND module=? "
            "ORDER BY sort,name", (tid, module))
        lines = [f"🗂️ <b>Categorias — {MODULE_LABEL.get(module, module)}</b>"]
        rows = []
        for c in cats:
            prods = self.db.one(
                "SELECT COUNT(*) c FROM products WHERE tenant_id=? "
                "AND module=? AND category=?",
                (tid, module, c["name"]))["c"]
            lines.append(f"📂 <b>{esc(c['name'])}</b>\n\n"
                         f"Produtos: {prods}"
                         + ("" if c["active"] else "\n\n⛔ Oculta do cliente"))
            rows.append([(f"📂 {c['name'][:34]}", f"adm:cat:{c['id']}")])
        if not cats:
            lines.append("Nenhuma categoria ainda. Crie a primeira abaixo.")
        rows.append([("➕ Nova categoria", f"adm:newcat:{module}")])
        rows.append([("➕ Novo produto", "adm:newproduct")])
        rows.append([("⬅️ Catálogo", "adm:catalog")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_category_detail(self, ctx, category_id):
        cat = self._category(ctx, category_id)
        if not cat:
            return ctx.show("Categoria não encontrada.")
        tid = ctx.tenant["id"]
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND module=? "
            "AND category=? ORDER BY price LIMIT 20",
            (tid, cat["module"], cat["name"]))
        lines = [f"📂 <b>{esc(cat['name'])}</b>\n\n"
                 f"Módulo: {MODULE_LABEL.get(cat['module'], cat['module'])}\n\n"
                 f"Status: {'🟢 visível' if cat['active'] else '⛔ oculta'}\n\n"
                 f"Produtos: {len(products)}"]
        rows = [[(f"⚙️ {p['name'][:30]} — {money(self.effective_price(p))}",
                  f"adm:prod:{p['id']}")] for p in products]
        rows.append([("✏️ Renomear categoria", f"adm:catrename:{cat['id']}"),
                     ("⛔ Ocultar" if cat["active"] else "✅ Mostrar",
                      f"adm:cattoggle:{cat['id']}")])
        rows.append([("➕ Novo produto", "adm:newproduct"),
                     ("🗑️ Excluir categoria", f"adm:catdel:{cat['id']}")])
        rows.append([("📥 Estoque geral da categoria",
                      f"adm2:catstock:{cat['id']}")])
        rows.append([("⬅️ Categorias", f"adm:catmod:{cat['module']}")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_category_delete(self, ctx, category_id):
        cat = self._category(ctx, category_id)
        if not cat:
            return ctx.show("Categoria não encontrada.")
        tid = ctx.tenant["id"]
        self.db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,"
                  "created_at) VALUES(?,?,?,?)",
                  (tid, cat["module"], "Sem categoria", now_iso()))
        self.db.x("UPDATE products SET category='Sem categoria' WHERE "
                  "tenant_id=? AND module=? AND category=?",
                  (tid, cat["module"], cat["name"]))
        self.db.x("DELETE FROM categories WHERE id=? AND tenant_id=?",
                  (category_id, tid))
        return ctx.show("🗑️ Categoria excluída. Os produtos foram para "
                        "“Sem categoria”.",
                        [[("⬅️ Categorias", f"adm:catmod:{cat['module']}")]])

    # --- produtos --------------------------------------------------------------
    def _adm_products(self, ctx, page=1):
        db, tid = self.db, ctx.tenant["id"]
        total = db.one("SELECT COUNT(*) c FROM products WHERE tenant_id=?",
                       (tid,))["c"]
        page, pages, offset = page_window(total, page)
        products = db.q("SELECT * FROM products WHERE tenant_id=? "
                        "ORDER BY module,category,price LIMIT ? OFFSET ?",
                        (tid, PAGE_SIZE, offset))
        lines, rows = ["📦 <b>Produtos</b>"], []
        for p in products:
            stock = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? "
                           "AND product_id=? AND status='available'",
                           (tid, p["id"]))["c"]
            lines.append(
                f"{MODULE_ICON.get(p['module'], '')} <b>#{p['id']} "
                f"{esc(p['name'])}</b>\n\n"
                f"Categoria: {esc(p['category'])}\n\n"
                f"Preço: {money(self.effective_price(p))}"
                + (f" (promoção de {money(p['price'])})"
                   if self.effective_price(p) < p["price"] else "")
                + f"\n\nEntrega: {p['delivery']}"
                + (f"\n\nEstoque: {stock}" if p["delivery"] == "auto" else "")
                + ("\n\n⛔ Inativo" if not p["active"] else ""))
            rows.append([(f"⚙️ #{p['id']} {p['name'][:30]}",
                          f"adm:prod:{p['id']}")])
        if not products:
            lines.append("Nenhum produto cadastrado ainda.")
        rows += pagination_rows(page, pages, "adm:products")
        rows.append([("➕ Novo produto", "adm:newproduct")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_product_detail(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        tid = ctx.tenant["id"]
        stock = self.db.one(
            "SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
            "AND status='available'", (tid, p["id"]))["c"]
        stock_info = f"\n\n📥 Estoque disponível: <b>{stock}</b>"
        if p["module"] == "sim":
            counts = {r["kind"]: r["c"] for r in self.db.q(
                "SELECT kind, COUNT(*) c FROM stock WHERE tenant_id=? "
                "AND product_id=? AND status='available' GROUP BY kind",
                (tid, p["id"]))}
            stock_info = (f"\n\n📥 Estoque eSIM: <b>{sum(counts.values())}</b> "
                          f"(📷 QR Code: {counts.get('qr', 0)} • "
                          f"🔑 códigos: {counts.get('code', 0)})")
        price = self.effective_price(p)
        return ctx.show(
            f"📦 <b>{esc(p['name'])}</b> (#{p['id']})\n\n"
            f"{esc(p['description'])}\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            f"Módulo: {MODULE_LABEL.get(p['module'], p['module'])}\n\n"
            f"Categoria: {esc(p['category'])}\n\n"
            f"Preço: <b>{money(p['price'])}</b>"
            + (f"\n\n🔥 Promoção: <b>{money(price)}</b>"
               if price < p["price"] else "")
            + (f"\n\n🎁 Bônus: {esc(p['bonus_text'])}"
               if p["bonus_text"] else "")
            + f"\n\nEntrega: {'automática ⚡' if p['delivery'] == 'auto' else 'manual 👤'}"
            + (f"\n\nOperadora: {esc(p['operator'])}" if p["operator"] else "")
            + (f"\n\nValidade: {esc(p['validity'])}" if p["validity"] else "")
            + (f"\n\nCrédito da recarga: {money(p['recharge_amount'])}"
               if p["module"] == "recarga" and p["recharge_amount"] else "")
            + f"\n\nStatus: {'🟢 ativo' if p['active'] else '⛔ inativo'}"
            + stock_info
            + "\n\nTudo aqui é editável pelos botões abaixo:",
            [[("✏️ Nome", f"adm:rename:{p['id']}"),
              ("📝 Descrição", f"adm:desc:{p['id']}")],
             [("💲 Preço", f"adm:price:{p['id']}"),
              ("🔥 Promoção", f"adm:promo:{p['id']}")],
             [("🗂️ Categoria", f"adm:prodcat:{p['id']}"),
              ("🎁 Bônus", f"adm:bonus:{p['id']}")],
             [("🚚 Entrega: " + ("manual" if p["delivery"] == "auto"
                                 else "automática"),
               f"adm:delivery:{p['id']}"),
              ("📡 Operadora", f"adm:operator:{p['id']}")],
             [("📅 Validade", f"adm:validity:{p['id']}")]
             + ([("📱 Valor do crédito", f"adm:recharge:{p['id']}")]
                if p["module"] == "recarga" else []),
             [("📥 Adicionar estoque eSIM" if p["module"] == "sim"
               else "📥 Adicionar estoque", f"adm:stock:{p['id']}")],
             [("👀 Ver estoque", f"adm:stockview:{p['id']}"),
              ("🗑️ Limpar estoque", f"adm:stockclear:{p['id']}")],
             [("📥 Importar estoque TXT", f"adm:stockimport:{p['id']}"),
              ("📤 Exportar estoque TXT", f"adm:stockexport:{p['id']}")],
             [("🎮 Pedir dados do cliente", f"adm:askinfo:{p['id']}")],
             [("⛔ Desativar" if p["active"] else "✅ Ativar",
               f"adm:toggle:{p['id']}"),
              ("📄 Duplicar", f"adm:dup:{p['id']}")],
             [("🗑️ Excluir produto", f"adm:del:{p['id']}")],
             [("⬅️ Produtos", "adm:products")]])

    def _adm_product_category(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        cats = self.db.q(
            "SELECT * FROM categories WHERE tenant_id=? AND module=? "
            "ORDER BY sort,name", (ctx.tenant["id"], p["module"]))
        rows = [[(c["name"], f"adm:setcat:{product_id}:{c['id']}")]
                for c in cats]
        rows.append([("⬅️ Produto", f"adm:prod:{product_id}")])
        return ctx.show("🗂️ <b>Categoria do produto</b>\n\n"
                        "Escolha a categoria:", rows)

    def _adm_product_duplicate(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        cur = self.db.x(
            "INSERT INTO products(tenant_id,module,category,name,description,"
            "price,delivery,operator,validity,recharge_amount,active,"
            "promo_price,bonus_text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ctx.tenant["id"], p["module"], p["category"],
             p["name"] + " (cópia)", p["description"], p["price"],
             p["delivery"], p["operator"], p["validity"],
             p["recharge_amount"], 0, p["promo_price"], p["bonus_text"]))
        return ctx.show("📄 Produto duplicado (inativo, sem estoque). "
                        "Edite e ative quando quiser.",
                        [[("⚙️ Abrir cópia", f"adm:prod:{cur.lastrowid}")],
                         [("⬅️ Produtos", "adm:products")]])

    # --- novo produto guiado -----------------------------------------------------
    def _adm_new_product_start(self, ctx):
        tenant = ctx.tenant
        self.db.clear_session("tenant", tenant["id"], ctx.user_id)
        rows = [[(MODULE_TITLE[m], f"adm:npmod:{m}")]
                for m in tenant["modules"].split(",")]
        rows.append([("⌨️ Criar pelo atalho de texto", "adm:newproduct:text")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show(
            "➕ <b>Novo produto</b>\n\n"
            "Vamos criar passo a passo, só tocando nos botões.\n\n"
            "<b>Passo 1:</b> em qual módulo o produto entra?", rows)

    def _adm_np_category(self, ctx, module):
        tenant = ctx.tenant
        if module not in tenant["modules"].split(","):
            return self._adm_new_product_start(ctx)
        self.db.set_session("tenant", tenant["id"], ctx.user_id,
                            "adm_np_category", {"module": module})
        cats = self.db.q(
            "SELECT * FROM categories WHERE tenant_id=? AND module=? "
            "ORDER BY sort,name", (tenant["id"], module))
        rows = [[(c["name"], f"adm:npcat:{c['id']}")] for c in cats]
        rows.append([("➕ Nova categoria", "adm:npnewcat")])
        rows.append([("⬅️ Voltar", "adm:newproduct")])
        return ctx.show(
            f"➕ <b>Novo produto — {MODULE_LABEL.get(module, module)}</b>\n\n"
            "<b>Passo 2:</b> escolha a categoria (ou crie uma nova):", rows)

    def _adm_np_name(self, ctx, category_id):
        cat = self._category(ctx, category_id)
        if not cat:
            return ctx.show("Categoria não encontrada.")
        self.db.set_session(
            "tenant", ctx.tenant["id"], ctx.user_id, "adm_np_name",
            {"module": cat["module"], "category": cat["name"]})
        return ctx.show(
            "➕ <b>Novo produto</b>\n\n"
            f"Categoria: <b>{esc(cat['name'])}</b>\n\n"
            "<b>Passo 3:</b> envie o nome do produto/plano.\n\n"
            "Exemplos: <code>Netflix tela 30 dias</code>, "
            "<code>Recarga Vivo R$ 20</code>, <code>eSIM Claro 50GB</code>")

    def _adm_np_delivery(self, ctx, delivery):
        state, data = self.db.session("tenant", ctx.tenant["id"],
                                      ctx.user_id)
        data["delivery"] = "auto" if delivery == "auto" else "manual"
        if data.get("module") in ("recarga", "gigas", "sim"):
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                                "adm_np_operator", data)
            rows = [[(op, f"adm:nop:{op}")] for op in OPERATORS]
            rows.append([("⬅️ Voltar", "adm:newproduct")])
            return ctx.show("➕ <b>Novo produto</b>\n\n"
                            "<b>Passo 7:</b> qual é a operadora?", rows)
        data["operator"] = ""
        return self._adm_np_validity(ctx, data)

    def _adm_np_operator(self, ctx, operator):
        state, data = self.db.session("tenant", ctx.tenant["id"],
                                      ctx.user_id)
        data["operator"] = operator if operator in OPERATORS else ""
        if not data.get("category"):
            data["category"] = operator
        return self._adm_np_validity(ctx, data)

    def _adm_np_validity(self, ctx, data):
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                            "adm_np_validity", data)
        return ctx.show(
            "➕ <b>Novo produto</b>\n\n"
            "<b>Último passo:</b> envie a validade do produto/plano.\n\n"
            "Exemplos: <code>30 dias</code>, <code>24 horas</code>\n\n"
            "Se não tiver validade, envie <b>-</b>.")

    def _adm_np_create(self, ctx, data):
        tid = ctx.tenant["id"]
        module = data["module"]
        price = data["price"]
        recharge = price if module == "recarga" else 0
        self.db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,"
                  "created_at) VALUES(?,?,?,?)",
                  (tid, module, data["category"], now_iso()))
        cur = self.db.x(
            "INSERT INTO products(tenant_id,module,category,name,description,"
            "price,delivery,operator,validity,recharge_amount,active) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,1)",
            (tid, module, data["category"], data["name"],
             data.get("description", ""), price, data["delivery"],
             data.get("operator", ""), data.get("validity", ""), recharge))
        self.db.clear_session("tenant", tid, ctx.user_id)
        return ctx.show(
            f"✅ <b>Produto criado!</b>\n\n{esc(data['name'])}\n\n"
            f"Categoria: {esc(data['category'])}\n\n"
            f"Preço: <b>{money(price)}</b>\n\n"
            f"Entrega: {data['delivery']}"
            + ("\n\n📥 Agora adicione o estoque para a entrega automática "
               "funcionar." if data["delivery"] == "auto" else ""),
            [[("⚙️ Abrir produto", f"adm:prod:{cur.lastrowid}")],
             [("📥 Adicionar estoque", f"adm:stock:{cur.lastrowid}")],
             [("⬅️ Produtos", "adm:products")]])

    # --- estoque -------------------------------------------------------------------
    def _adm_stock_start(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        if p["module"] == "sim":
            return ctx.show(
                "📥 <b>Adicionar estoque de eSIM</b>\n\n"
                f"Produto: <b>{esc(p['name'])}</b>\n\n"
                "Como você quer abastecer o estoque?\n\n"
                "📷 <b>QR Code</b> — envie a foto do QR Code do eSIM.\n\n"
                "🔑 <b>Código de ativação</b> — cole o código "
                "(pode ser vários, um por linha).\n\n"
                "Na compra, o cliente recebe automaticamente, com as "
                "instruções de ativação.",
                [[("📷 QR Code (foto)", f"adm:stockqr:{product_id}")],
                 [("🔑 Código de ativação", f"adm:stockcode:{product_id}")],
                 [("⬅️ Produto", f"adm:prod:{product_id}")]])
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                            "adm_stock", {"product_id": product_id})
        return ctx.show("📥 <b>Adicionar estoque</b>\n\n"
                        f"Produto: <b>{esc(p['name'])}</b>\n\n"
                        "Envie <b>uma entrega por linha</b>:\n\n"
                        "login:senha, código...\n\n"
                        "Pode colar várias linhas de uma vez.")

    def _adm_stock_esim(self, ctx, parts):
        kind = "qr" if parts[1] == "stockqr" else "code"
        pid = int(parts[2])
        p = self._product(ctx, pid)
        if not p or p["module"] != "sim":
            return ctx.show("Produto não encontrado.")
        tid = ctx.tenant["id"]
        if kind == "qr":
            self.db.set_session("tenant", tid, ctx.user_id, "adm_stock_qr",
                                {"product_id": pid})
            return ctx.show(
                "📷 <b>Estoque eSIM — QR Code</b>\n\n"
                f"Produto: <b>{esc(p['name'])}</b>\n\n"
                "Envie a <b>foto/imagem do QR Code</b> do eSIM "
                "(um QR Code por vez).\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                "Se quiser, escreva na <b>legenda da foto</b> o número "
                "da linha e o ICCID, neste formato:\n\n"
                "<code>11999998888|8955012345678901234</code>\n\n"
                "A legenda é opcional.")
        self.db.set_session("tenant", tid, ctx.user_id, "adm_stock_code",
                            {"product_id": pid})
        return ctx.show(
            "🔑 <b>Estoque eSIM — código de ativação</b>\n\n"
            f"Produto: <b>{esc(p['name'])}</b>\n\n"
            "Envie <b>um código por linha</b> "
            "(ex.: <code>LPA:1$...</code> ou a chave da operadora).\n\n"
            "Pode colar vários códigos de uma vez.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "Para incluir o número da linha e o ICCID, use:\n\n"
            "<code>codigo|numero|iccid|smdp|confirmacao|ddd|referencia</code>")

    def _adm_stock_view(self, ctx, product_id, page=1):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        tid = ctx.tenant["id"]
        total = self.db.one(
            "SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
            "AND status='available'", (tid, product_id))["c"]
        page, pages, offset = page_window(total, page)
        items = self.db.q(
            "SELECT * FROM stock WHERE tenant_id=? AND product_id=? "
            "AND status='available' ORDER BY id LIMIT ? OFFSET ?",
            (tid, product_id, PAGE_SIZE, offset))
        lines = [f"👀 <b>Estoque — {esc(p['name'])}</b>\n\n"
                 f"Disponível: <b>{total}</b>"]
        rows = []
        for item in items:
            if item["kind"] == "qr":
                label = "📷 QR Code"
                extra = self._stock_extra(item)
                if extra.get("line"):
                    label += f" — {extra['line']}"
            else:
                try:
                    content = self.db.decrypt(item["content_enc"])
                except Exception:
                    content = "•••"
                label = f"🔑 {content[:40]}"
            lines.append(f"#{item['id']} {esc(label)}")
            rows.append([(f"🗑️ Apagar #{item['id']}",
                          f"adm:stockitemdel:{item['id']}")])
        if not items:
            lines.append("Estoque vazio.")
        rows += pagination_rows(page, pages, f"adm:stockview:{product_id}")
        rows.append([("📥 Adicionar estoque", f"adm:stock:{product_id}")])
        rows.append([("⬅️ Produto", f"adm:prod:{product_id}")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- usuários e saldo ------------------------------------------------------
    def _adm_users(self, ctx, page=1):
        db, tid = self.db, ctx.tenant["id"]
        total = db.one("SELECT COUNT(*) c FROM tenant_users WHERE "
                       "tenant_id=?", (tid,))["c"]
        page, pages, offset = page_window(total, page)
        users = db.q("SELECT * FROM tenant_users WHERE tenant_id=? "
                     "ORDER BY last_seen DESC LIMIT ? OFFSET ?",
                     (tid, PAGE_SIZE, offset))
        lines, rows = ["👥 <b>Usuários e saldo</b>\n\n"
                       "Clientes que já abriram o seu bot."], []
        for u in users:
            balance = db.balance(tid, u["user_id"])
            lines.append(
                f"👤 <b>{esc(u['first_name'] or '-')}</b> "
                f"(@{esc(u['username'] or '-')})\n\n"
                f"ID: {u['user_id']}\n\nSaldo: {money(balance)}"
                + ("\n\n🚫 Bloqueado" if u["banned"] else ""))
            rows.append([(f"👤 {u['first_name'] or u['user_id']}",
                          f"adm:user:{u['user_id']}")])
        if not users:
            lines.append("Nenhum cliente ainda.")
        rows += pagination_rows(page, pages, "adm:users")
        rows.append([("🔎 Pesquisar cliente", "adm:usersearch")])
        rows.append([("🛒 Compradores", "adm:userfilter:buyers:1"),
                     ("💳 Pix pagos", "adm:userfilter:pix:1")])
        rows.append([("🚫 Bloqueados", "adm:userfilter:banned:1"),
                     ("🆕 Recentes", "adm:userfilter:recent:1")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_user_detail(self, ctx, user_id):
        db, tid = self.db, ctx.tenant["id"]
        db.touch_tenant_user(tid, user_id)
        u = db.tenant_user(tid, user_id)
        balance = db.balance(tid, user_id)
        orders = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                        "AND user_id=?", (tid, user_id))["c"]
        spent = db.one("SELECT COALESCE(SUM(price),0) s FROM orders WHERE "
                       "tenant_id=? AND user_id=? AND status='completed'",
                       (tid, user_id))["s"]
        deposits = db.one("SELECT COALESCE(SUM(amount),0) s FROM payments "
                          "WHERE tenant_id=? AND user_id=? AND status='paid' "
                          "AND purpose='deposit'", (tid, user_id))["s"]
        return ctx.show(
            f"👤 <b>{esc(u['first_name'] or '-')}</b> "
            f"(@{esc(u['username'] or '-')})\n\n"
            f"ID: <code>{user_id}</code>\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "💰 Saldos: " + " • ".join(
                f"{m}: <b>{money(db.balance(tid, user_id, m))}</b>"
                for m in ctx.tenant["modules"].split(",") if m)
            + "\n\n"
            f"🧾 Pedidos: {orders} • Comprado: {money(spent)}\n\n"
            f"💳 Depositado via Pix: {money(deposits)}\n\n"
            f"Primeiro acesso: {(u['first_seen'] or '')[:16].replace('T', ' ')}\n\n"
            f"Status: {'🚫 bloqueado' if u['banned'] else '🟢 ativo'}",
            [[("➕ Adicionar saldo", f"adm:useradd:{user_id}"),
              ("➖ Remover saldo", f"adm:userremove:{user_id}")],
             [("🧾 Pedidos do cliente", f"adm:userorders:{user_id}")],
             [("💬 Enviar mensagem", f"adm:usermsg:{user_id}")],
             [("✅ Desbloquear" if u["banned"] else "🚫 Bloquear cliente",
               f"adm:userban:{user_id}")],
             [("⬅️ Usuários", "adm:users")]])

    def _adm_user_orders(self, ctx, user_id, page=1):
        tid = ctx.tenant["id"]
        total = self.db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                            "AND user_id=?", (tid, user_id))["c"]
        page, pages, offset = page_window(total, page)
        orders = self.db.q("SELECT * FROM orders WHERE tenant_id=? AND "
                           "user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                           (tid, user_id, PAGE_SIZE, offset))
        lines = [f"🧾 <b>Pedidos do cliente {user_id}</b>"]
        rows = []
        for o in orders:
            lines.append(f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                         f"{esc(o['title'])} — {money(o['price'])}\n\n"
                         f"{ORDER_LABEL.get(o['status'], o['status'])}")
            rows.append([(f"🧾 Pedido #{o['id']}", f"adm:order:{o['id']}")])
        if not orders:
            lines.append("Nenhum pedido.")
        rows += pagination_rows(page, pages, f"adm:userorders:{user_id}")
        rows.append([("⬅️ Cliente", f"adm:user:{user_id}")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- cupons e brindes ---------------------------------------------------------
    def _adm_coupons(self, ctx, page=1):
        tid = ctx.tenant["id"]
        total = self.db.one("SELECT COUNT(*) c FROM coupons WHERE "
                            "tenant_id=?", (tid,))["c"]
        page, pages, offset = page_window(total, page)
        coupons = self.db.q("SELECT * FROM coupons WHERE tenant_id=? "
                            "ORDER BY id DESC LIMIT ? OFFSET ?",
                            (tid, PAGE_SIZE, offset))
        lines, rows = ["🎟️ <b>Cupons de desconto</b>\n\n"
                       "O cliente usa o cupom na tela de confirmar a "
                       "compra."], []
        for c in coupons:
            value = (f"{c['value']}%" if c["kind"] == "percent"
                     else money(c["value"]))
            uses = f"{c['uses']}" + (f"/{c['max_uses']}"
                                     if c["max_uses"] else "")
            lines.append(f"🎟️ <b>{esc(c['code'])}</b> — {value} de desconto"
                         f"\n\nUsos: {uses}\n\n"
                         f"{'🟢 ativo' if c['active'] else '⛔ inativo'}")
            rows.append([(f"{'⛔ Desativar' if c['active'] else '✅ Ativar'} "
                          f"{c['code']}", f"adm:coupontoggle:{c['id']}"),
                         (f"🗑️ Excluir {c['code']}",
                          f"adm:coupondel:{c['id']}")])
        if not coupons:
            lines.append("Nenhum cupom ainda.")
        rows += pagination_rows(page, pages, "adm:coupons")
        rows.append([("➕ Novo cupom", "adm:newcoupon")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_gifts(self, ctx, page=1):
        tid = ctx.tenant["id"]
        total = self.db.one("SELECT COUNT(*) c FROM gift_codes WHERE "
                            "tenant_id=?", (tid,))["c"]
        page, pages, offset = page_window(total, page)
        gifts = self.db.q("SELECT * FROM gift_codes WHERE tenant_id=? "
                          "ORDER BY id DESC LIMIT ? OFFSET ?",
                          (tid, PAGE_SIZE, offset))
        lines, rows = ["🎁 <b>Brindes (códigos de saldo)</b>\n\n"
                       "Gere códigos e distribua: o cliente resgata em "
                       "Carteira → Resgatar brinde."], []
        for g in gifts:
            lines.append(f"🎁 <code>{esc(g['code'])}</code> — "
                         f"{money(g['amount'])}\n\n"
                         f"{'🟢 disponível' if g['status'] == 'available' else '✅ resgatado'}")
            if g["status"] == "available":
                rows.append([(f"📢 Publicar {g['code']}",
                              f"adm:giftpublish:{g['id']}"),
                             (f"🗑️ Excluir {g['code']}",
                              f"adm:giftdel:{g['id']}")])
        if not gifts:
            lines.append("Nenhum brinde ainda.")
        rows += pagination_rows(page, pages, "adm:gifts")
        rows.append([("➕ Gerar brindes", "adm:newgift")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- estatísticas ---------------------------------------------------------------
    def _adm_stats(self, ctx):
        db, tid = self.db, ctx.tenant["id"]
        now = self.now()

        def sales_since(days=None):
            if days is None:
                row = db.one("SELECT COUNT(*) c, COALESCE(SUM(price),0) s "
                             "FROM orders WHERE tenant_id=? AND "
                             "status='completed'", (tid,))
            else:
                since = (now - timedelta(days=days)).isoformat(
                    timespec="seconds")
                row = db.one("SELECT COUNT(*) c, COALESCE(SUM(price),0) s "
                             "FROM orders WHERE tenant_id=? AND "
                             "status='completed' AND created_at>=?",
                             (tid, since))
            return row["c"], row["s"]

        today_c, today_s = sales_since(1)
        week_c, week_s = sales_since(7)
        month_c, month_s = sales_since(30)
        total_c, total_s = sales_since()
        users = db.one("SELECT COUNT(*) c FROM tenant_users WHERE "
                       "tenant_id=?", (tid,))["c"]
        buyers = db.one("SELECT COUNT(DISTINCT user_id) c FROM orders WHERE "
                        "tenant_id=? AND status='completed'", (tid,))["c"]
        pending = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                         "AND status='pending'", (tid,))["c"]
        canceled = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                          "AND status='canceled'", (tid,))["c"]
        deposits = db.one("SELECT COUNT(*) c, COALESCE(SUM(amount),0) s "
                          "FROM payments WHERE tenant_id=? AND "
                          "status='paid' AND purpose='deposit'", (tid,))
        wallets = db.one("SELECT COALESCE(SUM(balance),0) s FROM wallets "
                         "WHERE tenant_id=?", (tid,))["s"]
        stock = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND "
                       "status='available'", (tid,))["c"]
        top = db.q("SELECT title, COUNT(*) c, SUM(price) s FROM orders "
                   "WHERE tenant_id=? AND status='completed' "
                   "GROUP BY title ORDER BY c DESC LIMIT 5", (tid,))
        lines = ["📊 <b>Relatório geral</b>",
                 f"📅 <b>Hoje (24h):</b> {today_c} vendas — {money(today_s)}\n\n"
                 f"📅 <b>7 dias:</b> {week_c} vendas — {money(week_s)}\n\n"
                 f"📅 <b>30 dias:</b> {month_c} vendas — {money(month_s)}\n\n"
                 f"🏆 <b>Total:</b> {total_c} vendas — {money(total_s)}",
                 f"👥 Clientes: <b>{users}</b> ({buyers} já compraram)\n\n"
                 f"🛎️ Pendentes: <b>{pending}</b> • "
                 f"❌ Cancelados: <b>{canceled}</b>\n\n"
                 f"💳 Depósitos Pix: {deposits['c']} — "
                 f"{money(deposits['s'])}\n\n"
                 f"👛 Saldo nas carteiras: {money(wallets)}\n\n"
                 f"📥 Estoque disponível: {stock} itens"]
        if top:
            lines.append("🏆 <b>Mais vendidos</b>\n\n" + "\n\n".join(
                f"• {esc(t['title'])} — {t['c']}x ({money(t['s'])})"
                for t in top))
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines),
                        [[("👥 Clientes", "adm2:users2"),
                          ("🛎️ Pedidos", "adm2:ordersmod")],
                         [("💳 Pix pagos", "adm2:pixlist:paid:1"),
                          ("📅 Resumo diário", "adm2:daily")],
                         [("⬅️ ADM", "adm:home")]])

    # --- canal / textos / configurações ----------------------------------------------
    def _adm_channel(self, ctx):
        channel = self.db.tget(ctx.tenant["id"], "notify_channel")
        return ctx.show(
            "📣 <b>Canal de notificações da loja</b>\n\n"
            f"Canal atual: <b>{esc(channel or 'não configurado')}</b>\n\n"
            "Com o canal configurado, cada venda, pedido e ticket novo "
            "é avisado lá — ótimo para você acompanhar e para mostrar "
            "movimento aos clientes.\n\n"
            "⚠️ Este bot precisa ser <b>administrador</b> do canal, com "
            "permissão de postar mensagens.",
            [[("📣 Configurar canal", "adm:channelset")],
             [("🧪 Testar envio", "adm:channeltest"),
              ("🗑️ Remover canal", "adm:channeldel")],
             [("⬅️ ADM", "adm:home")]])

    def _adm_texts(self, ctx):
        tenant = ctx.tenant
        return ctx.show(
            "✏️ <b>Textos e imagem da loja</b>\n\n"
            "Tudo que o cliente lê pode ser editado aqui:\n\n"
            f"🏪 Nome da loja: <b>{esc(tenant['sales_name'] or '-')}</b>\n\n"
            f"💬 Suporte: <b>@{esc(tenant['support_username'] or '-')}</b>\n\n"
            f"🖼️ Imagem de boas-vindas: "
            f"{'configurada' if tenant['welcome_image'] else 'nenhuma'}",
            [[("🏪 Nome da loja", "adm:storename")],
             [("✏️ Texto de boas-vindas", "adm:welcome")],
             [("📜 Texto das regras", "adm:rules")],
             [("🖼️ Imagem de boas-vindas", "adm:welcomeimage")],
             [("🗑️ Remover imagem", "adm:welcomeimagedel")],
             [("💬 Suporte @username", "adm:support")],
             [("⬅️ ADM", "adm:home")]])

    def _adm_settings(self, ctx):
        tid = ctx.tenant["id"]
        closed = self.db.tget(tid, "store_closed") == "1"
        return ctx.show(
            "⚙️ <b>Configurações da loja</b>\n\n"
            f"🏪 Estado do bot: {'⏸️ manutenção' if closed else '🟢 ativo'}\n\n"
            f"🔔 Notificações: {esc(self.db.tget(tid, 'notify_channel') or 'sem canal')}\n\n"
            f"🤖 Automação de pedidos: "
            f"{'🟢 ativa' if self.db.tget(tid, 'auto_process') == '1' else '⛔ inativa'}\n\n"
            f"💰 Depósito mínimo: <b>{money(self._min_deposit(tid))}</b>\n\n"
            f"📣 Canal de notificações: "
            f"{esc(self.db.tget(tid, 'notify_channel') or 'não configurado')}",
            [[("🟢 Abrir a loja" if closed else "⏸️ Fechar p/ manutenção",
               "adm:storeclosed")],
             [("💰 Depósito mínimo", "adm:mindeposit")],
             [("📣 Canal de notificações", "adm:channel")],
             [("📢 Canal obrigatório", "adm:reqchannel")],
             [("🧾 Comprovantes no canal: "
               + ("ON" if self.db.tget(tid, "receipts_channel", "1") == "1"
                  else "OFF"), "adm:receipts")],
             [("💳 Pagamentos e gateways", "adm:gateway")],
             [("⏱️ Prazo das recargas", "adm:deadline"),
              ("🚫 Bloqueios de números", "adm2:blocked")],
             [("👥 Grupo de suporte", "adm2:supportgroup"),
              ("💾 Backup e restauração", "adm2:backupmenu")],
             [("⬅️ ADM", "adm:home")]])

    def _adm_broadcast_send(self, ctx):
        state, data = self.db.session("tenant", ctx.tenant["id"],
                                      ctx.user_id)
        text = data.get("broadcast_text", "")
        self.db.clear_session("tenant", ctx.tenant["id"], ctx.user_id)
        if not text:
            return ctx.show("Nenhum aviso para enviar.")
        users = self.db.q(
            "SELECT user_id FROM tenant_users WHERE tenant_id=? AND "
            "banned=0 AND user_id<>?", (ctx.tenant["id"],
                                         ctx.tenant["owner_id"]))
        sent = failed = 0
        for u in users:
            try:
                ctx.client.send_message(u["user_id"], text)
                sent += 1
            except TelegramError:
                failed += 1
        return ctx.show(f"📣 Aviso enviado para <b>{sent}</b> clientes"
                        + (f" ({failed} não receberam)" if failed else "")
                        + ".", [[("⬅️ ADM", "adm:home")]])

    def _adm_export(self, ctx):
        tid = ctx.tenant["id"]
        data = {
            "loja": ctx.tenant["sales_name"],
            "categorias": [dict(r) for r in self.db.q(
                "SELECT module,name,active FROM categories WHERE "
                "tenant_id=?", (tid,))],
            "produtos": [dict(r) for r in self.db.q(
                "SELECT module,category,name,description,price,promo_price,"
                "delivery,operator,validity,recharge_amount,active,"
                "bonus_text FROM products WHERE tenant_id=?", (tid,))],
            "cupons": [dict(r) for r in self.db.q(
                "SELECT code,kind,value,max_uses,uses,active FROM coupons "
                "WHERE tenant_id=?", (tid,))],
            "estoque_disponivel": [dict(r) for r in self.db.q(
                "SELECT product_id,COUNT(*) quantidade FROM stock WHERE "
                "tenant_id=? AND status='available' GROUP BY product_id",
                (tid,))],
        }
        content = json.dumps(data, ensure_ascii=False, indent=2).encode()
        try:
            ctx.client.send_document_bytes(
                ctx.chat_id, "catalogo-da-loja.json", content,
                "📥 Catálogo da loja exportado (categorias, produtos, "
                "cupons e quantidades de estoque).",
                content_type="application/json")
        except TelegramError:
            return ctx.show("⚠️ Não consegui enviar o arquivo.")
        return ctx.show("📥 Catálogo exportado e enviado aqui.",
                        [[("⬅️ ADM", "adm:home")]])

    # --- textos do ADM ---------------------------------------------------------
    def _tenant_admin_text(self, ctx, state, data):
        db, tenant = self.db, ctx.tenant
        tid, text = tenant["id"], ctx.text
        if state == "adm_delivery":
            return self._adm_delivery_text(ctx, data)
        if state == "adm_gw_cred":
            return self.handle_gateway_text(ctx, tid, data)
        # edição de produto
        product_edits = {
            "adm_rename": ("name", lambda t: t.strip()[:120]
                           if len(t.strip()) >= 2 else None,
                           "Nome inválido. Envie o novo nome:"),
            "adm_desc": ("description",
                         lambda t: "" if t.strip() == "-" else t.strip()[:1500],
                         None),
            "adm_bonus": ("bonus_text",
                          lambda t: "" if t.strip() == "-" else t.strip()[:200],
                          None),
            "adm_validity": ("validity",
                             lambda t: "" if t.strip() == "-" else t.strip()[:60],
                             None),
        }
        if state in product_edits:
            column, parse, error = product_edits[state]
            value = parse(text)
            if value is None:
                return ctx.show(error)
            db.x(f"UPDATE products SET {column}=? WHERE id=? AND tenant_id=?",
                 (value, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Produto atualizado.",
                            [[("⚙️ Produto", f"adm:prod:{data['product_id']}")],
                             [("⬅️ Produtos", "adm:products")]])
        if state in ("adm_price", "adm_promo", "adm_recharge"):
            if state == "adm_promo" and text.strip() in ("0", "0,00"):
                value = 0
            else:
                value = parse_money(text)
            if value is None:
                return ctx.show("Valor inválido. Envie ex.: 14,90")
            column = {"adm_price": "price", "adm_promo": "promo_price",
                      "adm_recharge": "recharge_amount"}[state]
            db.x(f"UPDATE products SET {column}=? WHERE id=? AND tenant_id=?",
                 (value, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Atualizado para {money(value)}.",
                            [[("⚙️ Produto", f"adm:prod:{data['product_id']}")],
                             [("⬅️ Produtos", "adm:products")]])
        # estoque
        if state in ("adm_stock_qr", "adm_stock_code", "adm_stock"):
            return self._adm_stock_text(ctx, state, data)
        # categorias
        if state == "adm_newcat":
            name = text.strip()[:60]
            if len(name) < 2:
                return ctx.show("Nome inválido. Envie o nome da categoria:")
            db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,"
                 "created_at) VALUES(?,?,?,?)",
                 (tid, data["module"], name, now_iso()))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Categoria <b>{esc(name)}</b> criada.",
                            [[("⬅️ Categorias",
                               f"adm:catmod:{data['module']}")]])
        if state == "adm_catrename":
            cat = self._category(ctx, data["category_id"])
            name = text.strip()[:60]
            if not cat or len(name) < 2:
                return ctx.show("Nome inválido. Envie o novo nome:")
            db.x("UPDATE products SET category=? WHERE tenant_id=? AND "
                 "module=? AND category=?",
                 (name, tid, cat["module"], cat["name"]))
            db.x("UPDATE categories SET name=? WHERE id=? AND tenant_id=?",
                 (name, cat["id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Categoria renomeada para <b>{esc(name)}</b>.",
                            [[("⬅️ Categoria", f"adm:cat:{cat['id']}")]])
        # novo produto guiado
        if state == "adm_np_newcat":
            name = text.strip()[:60]
            if len(name) < 2:
                return ctx.show("Nome inválido. Envie o nome da categoria:")
            db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,"
                 "created_at) VALUES(?,?,?,?)",
                 (tid, data["module"], name, now_iso()))
            cat = db.one("SELECT * FROM categories WHERE tenant_id=? AND "
                         "module=? AND name=?", (tid, data["module"], name))
            return self._adm_np_name(ctx, cat["id"])
        if state == "adm_np_name":
            name = text.strip()[:120]
            if len(name) < 2:
                return ctx.show("Nome inválido. Envie o nome do produto:")
            data["name"] = name
            db.set_session("tenant", tid, ctx.user_id, "adm_np_desc", data)
            return ctx.show(
                "➕ <b>Novo produto</b>\n\n"
                f"Nome: <b>{esc(name)}</b>\n\n"
                "<b>Passo 4:</b> envie a descrição do produto.\n\n"
                "É o texto que o cliente lê antes de comprar.\n\n"
                "Se não quiser descrição, envie <b>-</b>.")
        if state == "adm_np_desc":
            data["description"] = "" if text.strip() == "-" else text.strip()[:1500]
            db.set_session("tenant", tid, ctx.user_id, "adm_np_price", data)
            return ctx.show(
                "➕ <b>Novo produto</b>\n\n"
                "<b>Passo 5:</b> envie o preço de venda.\n\n"
                "Exemplos: <code>14,90</code> ou <code>20</code>")
        if state == "adm_np_price":
            price = parse_money(text)
            if not price:
                return ctx.show("Preço inválido. Envie ex.: 14,90")
            data["price"] = price
            db.set_session("tenant", tid, ctx.user_id, "adm_np_delivery",
                           data)
            return ctx.show(
                "➕ <b>Novo produto</b>\n\n"
                f"Preço: <b>{money(price)}</b>\n\n"
                "<b>Passo 6:</b> como é a entrega?\n\n"
                "⚡ <b>Automática</b> — usa estoque: na compra, o cliente "
                "recebe na hora.\n\n"
                "👤 <b>Manual</b> — você conclui cada pedido no painel "
                "(recargas, gigas e serviços).",
                [[("⚡ Automática (estoque)", "adm:npdel:auto")],
                 [("👤 Manual", "adm:npdel:manual")]])
        if state == "adm_np_validity":
            data["validity"] = "" if text.strip() == "-" else text.strip()[:60]
            return self._adm_np_create(ctx, data)
        if state == "adm_newproduct":
            return self._adm_new_product_text(ctx, text)
        # usuários
        if state == "adm_user_balance":
            amount = parse_money(text)
            if not amount:
                return ctx.show("Valor inválido. Envie ex.: 10 ou 29,90")
            uid = data["user_id"]
            sign = data.get("sign", 1 if data.get("add", True) else -1)
            module = data.get("module") or "store"
            db.clear_session("tenant", tid, ctx.user_id)
            if sign > 0:
                db.credit(tid, uid, amount, "Saldo adicionado pela loja",
                          f"ADM{secrets.token_hex(6)}".upper(),
                          module=module)
                try:
                    ctx.client.send_message(
                        uid, f"💰 A loja adicionou <b>{money(amount)}</b> "
                             "na sua carteira!\n\n"
                             f"Saldo atual: {money(db.balance(tid, uid, module))}")
                except TelegramError:
                    pass
                msg = f"✅ {money(amount)} adicionados ao cliente {uid}."
            else:
                if not db.debit(tid, uid, amount,
                                "Saldo removido pela loja",
                                f"ADM{secrets.token_hex(6)}".upper(),
                                module=module):
                    return ctx.show(
                        "⚠️ O cliente não tem saldo suficiente para remover "
                        f"{money(amount)} (saldo: {money(db.balance(tid, uid, module))}).",
                        [[("⬅️ Cliente", f"adm:user:{uid}")]])
                msg = f"✅ {money(amount)} removidos do cliente {uid}."
            return ctx.show(msg, [[("⬅️ Cliente", f"adm:user:{uid}")]])
        if state == "adm_user_msg":
            uid = data["user_id"]
            db.clear_session("tenant", tid, ctx.user_id)
            try:
                ctx.client.send_message(
                    uid, f"💬 <b>Mensagem da loja</b>\n\n{esc(text[:1500])}")
            except TelegramError:
                return ctx.show("⚠️ Não consegui enviar (cliente pode ter "
                                "bloqueado o bot).")
            return ctx.show("✅ Mensagem enviada.",
                            [[("⬅️ Cliente", f"adm:user:{uid}")]])
        # cupons / brindes
        if state == "adm_coupon_code":
            code = re.sub(r"[^A-Za-z0-9_-]", "", text.strip()).upper()[:30]
            if len(code) < 3:
                return ctx.show("Código inválido. Envie ex.: PROMO10")
            if db.one("SELECT id FROM coupons WHERE tenant_id=? AND code=?",
                      (tid, code)):
                return ctx.show("⚠️ Já existe um cupom com esse código. "
                                "Envie outro:")
            db.set_session("tenant", tid, ctx.user_id, "adm_coupon_kind",
                           {"code": code})
            return ctx.show(
                f"🎟️ Cupom <b>{esc(code)}</b>\n\n"
                "O desconto é em porcentagem ou valor fixo?",
                [[("％ Porcentagem", "adm:couponkind:percent")],
                 [("💲 Valor fixo", "adm:couponkind:fixed")]])
        if state == "adm_coupon_value":
            if data.get("kind") == "percent":
                try:
                    value = int(re.sub(r"\D", "", text) or 0)
                except ValueError:
                    value = 0
                if not 1 <= value <= 100:
                    return ctx.show("Envie a porcentagem entre 1 e 100:")
            else:
                value = parse_money(text)
                if not value:
                    return ctx.show("Valor inválido. Envie ex.: 5")
            data["value"] = value
            db.set_session("tenant", tid, ctx.user_id, "adm_coupon_uses",
                           data)
            return ctx.show(
                "🎟️ Quantas vezes esse cupom pode ser usado no total?\n\n"
                "Envie o número (ex.: <code>50</code>) ou <b>0</b> para "
                "usos ilimitados.")
        if state == "adm_coupon_uses":
            try:
                max_uses = int(re.sub(r"\D", "", text) or 0)
            except ValueError:
                max_uses = 0
            db.x("INSERT INTO coupons(tenant_id,code,kind,value,max_uses,"
                 "created_at) VALUES(?,?,?,?,?,?)",
                 (tid, data["code"], data["kind"], data["value"], max_uses,
                  now_iso()))
            db.clear_session("tenant", tid, ctx.user_id)
            value = (f"{data['value']}%" if data["kind"] == "percent"
                     else money(data["value"]))
            return ctx.show(
                f"✅ Cupom <b>{esc(data['code'])}</b> criado: {value} de "
                "desconto"
                + (f", até {max_uses} usos." if max_uses else ", sem limite "
                   "de usos."),
                [[("⬅️ Cupons", "adm:coupons")]])
        if state == "adm_gift":
            parts = text.replace(",", ".").split()
            amount = parse_money(parts[0]) if parts else None
            qty = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            if not amount or not 1 <= qty <= 500:
                return ctx.show("Formato inválido. Envie assim: "
                                "<code>10 5</code> (valor e quantidade, "
                                "até 500).")
            codes = []
            for _ in range(qty):
                code = "GIFT-" + secrets.token_hex(4).upper()
                module = (tenant["modules"].split(",")[0]
                          if tenant["modules"] else "store")
                db.x("INSERT OR IGNORE INTO gift_codes(tenant_id,code,"
                     "amount,created_at,module) VALUES(?,?,?,?,?)",
                     (tid, code, amount, now_iso(), module))
                codes.append(code)
            db.clear_session("tenant", tid, ctx.user_id)
            listing = "\n".join(f"<code>{c}</code>" for c in codes[:50])
            return ctx.show(
                f"🎁 <b>{len(codes)} brinde(s) de {money(amount)} "
                "gerado(s)!</b>\n\n" + listing
                + ("\n\n…e mais códigos na lista de brindes."
                   if len(codes) > 50 else "")
                + "\n\nDistribua os códigos: o cliente resgata em "
                  "Carteira → Resgatar brinde.",
                [[("⬅️ Brindes", "adm:gifts")]])
        # canal / textos / configurações
        if state == "adm_channel":
            ch = text.strip()
            if not (ch.startswith("@") or re.fullmatch(r"-?\d+", ch)):
                return ctx.show("Envie @username ou ID numérico do canal "
                                "(ex.: @minhaloja ou -1001234567890).")
            db.tset(tid, "notify_channel", ch)
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(
                f"✅ Canal configurado: <b>{esc(ch)}</b>\n\n"
                "Lembre: este bot precisa ser administrador do canal.\n\n"
                "Toque em Testar envio para confirmar.",
                [[("🧪 Testar envio", "adm:channeltest")],
                 [("⬅️ Canal", "adm:channel")]])
        if state == "adm_support":
            username = "" if text.strip() == "-" else text.strip().lstrip("@")
            if username and not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
                return ctx.show("Username inválido. Envie como @minhaloja.")
            db.x("UPDATE tenants SET support_username=? WHERE id=?",
                 (username, tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Suporte atualizado.",
                            [[("⬅️ ADM", "adm:home")]])
        if state == "adm_welcome":
            db.tset(tid, "welcome", text[:700])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Boas-vindas atualizada.",
                            [[("⬅️ Textos", "adm:texts")]])
        if state == "adm_rules":
            db.tset(tid, "rules", text[:3000])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Regras atualizadas.",
                            [[("⬅️ Textos", "adm:texts")]])
        if state == "adm_storename":
            name = text.strip()[:64]
            if len(name) < 2:
                return ctx.show("Nome inválido. Envie o nome da loja:")
            db.x("UPDATE tenants SET sales_name=? WHERE id=?", (name, tid))
            try:
                ctx.client.set_my_name(name)
            except TelegramError:
                pass
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Nome da loja: <b>{esc(name)}</b>",
                            [[("⬅️ Textos", "adm:texts")]])
        if state == "adm_welcome_image":
            if not ctx.photo_file_id:
                return ctx.show("🖼️ Envie a imagem como foto:")
            db.x("UPDATE tenants SET welcome_image=? WHERE id=?",
                 (ctx.photo_file_id, tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Imagem de boas-vindas atualizada.",
                            [[("⬅️ Textos", "adm:texts")]])
        if state == "adm_deadline":
            db.tset(tid, "processing_deadline",
                    "" if text.strip() == "-" else text.strip()[:80])
            db.clear_session("tenant", tid, ctx.user_id)
            return self._adm_settings(ctx)
        if state == "adm_mindeposit":
            value = parse_money(text)
            if not value:
                return ctx.show("Valor inválido. Envie ex.: 5")
            db.tset(tid, "min_deposit", value)
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Depósito mínimo: <b>{money(value)}</b>",
                            [[("⬅️ Configurações", "adm:settings")]])
        if state == "adm_broadcast":
            db.set_session("tenant", tid, ctx.user_id, "adm_broadcast_ok",
                           {"broadcast_text": text[:2000]})
            total = db.one("SELECT COUNT(*) c FROM tenant_users WHERE "
                           "tenant_id=? AND banned=0 AND user_id<>?",
                           (tid, tenant["owner_id"]))["c"]
            return ctx.show(
                "📣 <b>Confirmar aviso</b>\n\n"
                f"{esc(text[:1000])}\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"Enviar para <b>{total}</b> clientes?",
                [[("✅ Enviar agora", "adm:broadcastyes")],
                 [("❌ Cancelar", "adm:home")]])
        if state == "adm_askinfo":
            value = "" if text.strip() == "-" else text.strip()[:120]
            db.x("UPDATE products SET ask_info=? WHERE id=? AND tenant_id=?",
                 (value, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Configuração salva.",
                            [[("⚙️ Produto",
                               f"adm:prod:{data['product_id']}")]])
        if state == "adm_stock_import":
            if not ctx.document_file_id:
                return ctx.show("📥 Envie o arquivo .txt do estoque:")
            try:
                raw = ctx.client.download_file(ctx.document_file_id)
            except Exception:
                return ctx.show("⚠️ Não consegui baixar o arquivo. "
                                "Envie de novo:")
            if len(raw) > 5_000_000:
                return ctx.show("⚠️ Arquivo muito grande (máx. 5 MB).")
            lines = [ln.strip() for ln in
                     raw.decode("utf-8", "ignore").splitlines() if ln.strip()]
            lines = lines[:10000]
            for line in lines:
                db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                     "created_at) VALUES(?,?,?,?)",
                     (tid, data["product_id"], db.encrypt(line), now_iso()))
            db.x("UPDATE products SET delivery='auto' WHERE id=? AND "
                 "tenant_id=?", (data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(
                f"📥 <b>{len(lines)} item(ns) importado(s)</b> do arquivo "
                "para o estoque!",
                [[("⚙️ Produto", f"adm:prod:{data['product_id']}")]])
        if state == "adm_user_search":
            db.clear_session("tenant", tid, ctx.user_id)
            return self._adm_users_filter(ctx, "search", 1, text.strip())
        if state == "adm_reqchannel":
            ch = text.strip()
            if not (ch.startswith("@") or re.fullmatch(r"-?\d+", ch)):
                return ctx.show("Envie @username ou ID numérico do canal:")
            db.tset(tid, "required_channel", ch)
            if ch.startswith("@"):
                db.tset(tid, "required_channel_url", "https://t.me/" + ch[1:])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Canal obrigatório: <b>{esc(ch)}</b>",
                            [[("⬅️ Canal obrigatório", "adm:reqchannel")]])
        if state == "adm_announce_title":
            db.set_session("tenant", tid, ctx.user_id, "adm_announce_text",
                           {"title": text.strip()[:80]})
            return ctx.show("🔔 Envie o texto do anúncio:")
        if state == "adm_announce_text":
            data["text"] = text[:2000]
            db.set_session("tenant", tid, ctx.user_id, "adm_announce_dest",
                           data)
            return ctx.show(
                "🔔 Onde o anúncio vai ser postado?",
                [[("📢 Canal de notificações", "adm:announcedest:channel")],
                 [("👤 Privado dos clientes", "adm:announcedest:private")]])
        if state == "adm_announce_hours":
            try:
                hours = int(re.sub(r"\D", "", text) or 0)
            except ValueError:
                hours = 0
            if not 1 <= hours <= 24 * 30:
                return ctx.show("Envie as horas entre 1 e 720 (ex.: 24):")
            db.x("INSERT INTO announcements(tenant_id,title,text,"
                 "destination,interval_hours,created_at) VALUES(?,?,?,?,?,?)",
                 (tid, data.get("title", ""), data.get("text", ""),
                  data.get("destination", "channel"), hours, now_iso()))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(
                f"✅ Anúncio criado! Repete a cada <b>{hours}h</b>.",
                [[("⬅️ Anúncios", "adm:announcements")]])
        if state == "adm_ticket_reply":
            ticket = db.one("SELECT * FROM tickets WHERE id=? AND tenant_id=?",
                            (data["ticket_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            if not ticket:
                return ctx.show("Ticket não encontrado.")
            db.x("INSERT INTO ticket_messages(ticket_id,sender_id,text,"
                 "created_at) VALUES(?,?,?,?)",
                 (ticket["id"], ctx.user_id, text[:2000], now_iso()))
            try:
                ctx.client.send_message(
                    ticket["user_id"],
                    f"💬 <b>Resposta do suporte</b> (ticket #{ticket['id']}):"
                    f"\n\n{esc(text[:1000])}")
            except TelegramError:
                pass
            return ctx.show("✅ Resposta enviada ao cliente.",
                            [[("🎫 Ticket", f"adm:ticket:{ticket['id']}")],
                             [("⬅️ Tickets", "adm:tickets")]])
        return self._adm_home(ctx)

    def _adm_new_product_text(self, ctx, text):
        db, tenant = self.db, ctx.tenant
        tid = tenant["id"]
        parts = [x.strip() for x in text.split("|")]
        if len(parts) < 5:
            return ctx.show("Formato inválido. Use: "
                            "<code>modulo|categoria|nome|preco|entrega|"
                            "operadora|validade</code>")
        module, category, name, price_text, delivery = parts[:5]
        if module.lower() == "esim":
            module = "sim"
        operator = parts[5] if len(parts) > 5 else ""
        validity = parts[6] if len(parts) > 6 else ""
        price = parse_money(price_text)
        if module not in tenant["modules"].split(","):
            labels = {"store": "store", "recarga": "recarga",
                      "gigas": "gigas", "sim": "esim"}
            validos = "/".join(labels.get(m, m)
                               for m in tenant["modules"].split(","))
            return ctx.show(f"Módulo inválido para seu bot. Use: {validos}")
        if not price or not name:
            return ctx.show("Nome/preço inválido.")
        if module in ("recarga", "gigas", "sim") \
                and operator not in OPERATORS:
            operator = category if category in OPERATORS else operator
        delivery = "auto" if delivery.lower().startswith("auto") else "manual"
        recharge = price if module == "recarga" else 0
        category = category or operator or "Produtos"
        db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,"
             "created_at) VALUES(?,?,?,?)", (tid, module, category, now_iso()))
        cur = db.x("INSERT INTO products(tenant_id,module,category,name,"
                   "price,delivery,operator,validity,recharge_amount) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (tid, module, category, name, price, delivery, operator,
                    validity, recharge))
        db.clear_session("tenant", tid, ctx.user_id)
        return ctx.show(f"✅ Produto <b>{esc(name)}</b> criado por "
                        f"{money(price)}.",
                        [[("⚙️ Abrir produto", f"adm:prod:{cur.lastrowid}")],
                         [("⬅️ Produtos", "adm:products")]])

    def _adm_stock_text(self, ctx, state, data):
        db, tenant = self.db, ctx.tenant
        tid, text = tenant["id"], ctx.text
        p = self._product(ctx, data["product_id"])
        if not p:
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("Produto não encontrado.")
        if state == "adm_stock_qr":
            if p["module"] != "sim":
                db.clear_session("tenant", tid, ctx.user_id)
                return ctx.show("Produto não encontrado.")
            if not ctx.photo_file_id:
                return ctx.show(
                    "📷 Envie a <b>foto/imagem do QR Code</b> do eSIM.\n\n"
                    "Legenda opcional: <code>numero|iccid|smdp|confirmacao|ddd|referencia</code>")
            parts = [x.strip() for x in text.split("|")]
            extra = {"line": parts[0] if len(parts) > 1 else "",
                     "iccid": parts[1] if len(parts) > 1 else "",
                     "smdp": parts[2] if len(parts) > 2 else "",
                     "confirm_code": parts[3] if len(parts) > 3 else "",
                     "ddd": parts[4] if len(parts) > 4 else "",
                     "reference": parts[5] if len(parts) > 5 else "",
                     "caption": "" if len(parts) > 1 else text.strip()}
            db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                 "created_at,kind,file_id,extra_enc) VALUES(?,?,?,?,?,?,?)",
                 (tid, p["id"], db.encrypt(""), now_iso(), "qr",
                  ctx.photo_file_id, db.encrypt(json.dumps(extra))))
            added = 1
        elif state == "adm_stock_code":
            if p["module"] != "sim":
                db.clear_session("tenant", tid, ctx.user_id)
                return ctx.show("Produto não encontrado.")
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                return ctx.show("Envie pelo menos um código de ativação, "
                                "um por linha:")
            for line in lines:
                parts = [x.strip() for x in line.split("|")]
                extra = {"line": parts[1] if len(parts) > 1 else "",
                         "iccid": parts[2] if len(parts) > 2 else "",
                         "smdp": parts[3] if len(parts) > 3 else "",
                         "confirm_code": parts[4] if len(parts) > 4 else "",
                         "ddd": parts[5] if len(parts) > 5 else "",
                         "reference": parts[6] if len(parts) > 6 else "",
                         "caption": ""}
                db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                     "created_at,kind,file_id,extra_enc) "
                     "VALUES(?,?,?,?,?,?,?)",
                     (tid, p["id"], db.encrypt(parts[0]), now_iso(), "code",
                      "", db.encrypt(json.dumps(extra))))
            added = len(lines)
        else:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                return ctx.show("Envie pelo menos um item, um por linha:")
            for line in lines:
                db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                     "created_at) VALUES(?,?,?,?)",
                     (tid, p["id"], db.encrypt(line), now_iso()))
            added = len(lines)
        db.x("UPDATE products SET delivery='auto' WHERE id=? AND tenant_id=?",
             (p["id"], tid))
        db.clear_session("tenant", tid, ctx.user_id)
        total = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND "
                       "product_id=? AND status='available'",
                       (tid, p["id"]))["c"]
        return ctx.show(
            f"📥 <b>{added} {'eSIM' if p['module'] == 'sim' else 'item(ns)'} "
            "adicionado(s) ao estoque!</b>\n\n"
            f"Produto: <b>{esc(p['name'])}</b>\n\n"
            f"Estoque disponível agora: <b>{total}</b>\n\n"
            "Entrega automática ativada neste produto.",
            [[("📥 Adicionar mais estoque", f"adm:stock:{p['id']}")],
             [("⚙️ Produto", f"adm:prod:{p['id']}")],
             [("⬅️ Produtos", "adm:products")]])

    def _adm_delivery_text(self, ctx, data):
        db, tenant = self.db, ctx.tenant
        tid, text = tenant["id"], ctx.text
        order = db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?",
                       (data["order_id"], tid))
        if not order or order["status"] != "pending":
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("Pedido não está mais pendente.")
        if order["module"] == "sim" and ctx.photo_file_id:
            db.clear_session("tenant", tid, ctx.user_id)
            payload = {"esim": True, "kind": "qr", "code": "",
                       "file_id": ctx.photo_file_id, "line": "",
                       "iccid": "", "caption": text.strip()}
            cur = db.x("UPDATE orders SET status='completed', finished_at=?, "
                       "delivery_text=? WHERE id=? AND status='pending'",
                       (now_iso(), db.encrypt(json.dumps(payload)),
                        order["id"]))
            if cur.rowcount != 1:
                return ctx.show("Pedido não está mais pendente.")
            try:
                ctx.client.send_photo_id(
                    order["user_id"], ctx.photo_file_id,
                    f"🎉 <b>Pedido #{order['id']} concluído!</b>\n\n"
                    f"{esc(order['title'])}\n\n"
                    "📷 <b>Este é o QR Code do seu eSIM.</b>")
                ctx.client.send_message(order["user_id"], ESIM_ACTIVATION)
            except TelegramError:
                pass
            return ctx.show(f"✅ eSIM do pedido #{order['id']} entregue ao "
                            "cliente.", [[("⬅️ Pedidos", "adm:orders")]])
        if order["module"] == "sim" and text.strip() and text.strip() != "-":
            db.clear_session("tenant", tid, ctx.user_id)
            payload = {"esim": True, "kind": "code", "code": text.strip(),
                       "file_id": "", "line": "", "iccid": "", "caption": ""}
            cur = db.x("UPDATE orders SET status='completed', finished_at=?, "
                       "delivery_text=? WHERE id=? AND status='pending'",
                       (now_iso(), db.encrypt(json.dumps(payload)),
                        order["id"]))
            if cur.rowcount != 1:
                return ctx.show("Pedido não está mais pendente.")
            try:
                ctx.client.send_message(
                    order["user_id"],
                    f"🎉 <b>Pedido #{order['id']} concluído!</b>\n\n"
                    f"{esc(order['title'])}\n\n"
                    "🔑 <b>Seu código de ativação do eSIM:</b>\n\n"
                    f"<code>{esc(text.strip())}</code>\n\n"
                    "━━━━━━━━━━━━━━━\n\n" + ESIM_ACTIVATION)
            except TelegramError:
                pass
            return ctx.show(f"✅ eSIM do pedido #{order['id']} entregue ao "
                            "cliente.", [[("⬅️ Pedidos", "adm:orders")]])
        db.clear_session("tenant", tid, ctx.user_id)
        return self._finish_order(ctx, order,
                                  "" if text.strip() == "-" else text.strip())

    # --- anúncios automáticos / canal obrigatório / backup ----------------------
    def _adm_announcements(self, ctx):
        tid = ctx.tenant["id"]
        items = self.db.q("SELECT * FROM announcements WHERE tenant_id=? "
                          "ORDER BY id DESC LIMIT 30", (tid,))
        lines = ["🔔 <b>Anúncios automáticos</b>\n\n"
                 "Mensagens que repetem sozinhas no canal ou no privado "
                 "dos clientes que aceitam anúncios."]
        rows = []
        for a in items:
            dest = "📢 canal" if a["destination"] == "channel" else "👤 privado"
            lines.append(f"🔔 <b>{esc(a['title'] or 'Anúncio')}</b>\n\n"
                         f"{esc(a['text'][:120])}\n\n"
                         f"{dest} • a cada {a['interval_hours']}h • "
                         f"{'✅ ativo' if a['active'] else '⏸️ pausado'}")
            rows.append([(f"{'⏸️ Pausar' if a['active'] else '▶️ Ativar'} "
                          f"#{a['id']}", f"adm:announcetoggle:{a['id']}"),
                         (f"🗑️ Excluir #{a['id']}",
                          f"adm:announcedel:{a['id']}")])
        if not items:
            lines.append("Nenhum anúncio ainda.")
        rows.append([("➕ Adicionar anúncio", "adm:newannounce")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_required_channel(self, ctx):
        channel = self.db.tget(ctx.tenant["id"], "required_channel")
        return ctx.show(
            "📢 <b>Canal obrigatório da loja</b>\n\n"
            f"Atual: <b>{esc(channel or 'desligado')}</b>\n\n"
            "Com o canal obrigatório ligado, o cliente só usa a loja "
            "depois de entrar no canal/grupo.\n\n"
            "⚠️ Este bot precisa ser administrador do canal.",
            [[("📢 Configurar canal obrigatório", "adm:reqchannelset")],
             [("🗑️ Desligar", "adm:reqchanneldel")],
             [("⬅️ Configurações", "adm:settings")]])

    def _adm_users_filter(self, ctx, kind, page=1, term=""):
        db, tid = self.db, ctx.tenant["id"]
        where = "tenant_id=?"
        args = [tid]
        titles = {"buyers": "🛒 Compradores", "pix": "💳 Pix pagos",
                  "banned": "🚫 Bloqueados", "recent": "🆕 Recentes",
                  "search": "🔎 Resultado da busca"}
        if kind == "buyers":
            where += (" AND user_id IN (SELECT user_id FROM orders WHERE "
                      "tenant_id=? AND status='completed')")
            args.append(tid)
        elif kind == "pix":
            where += (" AND user_id IN (SELECT user_id FROM payments WHERE "
                      "tenant_id=? AND status='paid')")
            args.append(tid)
        elif kind == "banned":
            where += " AND banned=1"
        elif kind == "search" and term:
            where += (" AND (first_name LIKE ? OR username LIKE ? OR "
                      "CAST(user_id AS TEXT) LIKE ?)")
            like = f"%{term}%"
            args += [like, like, like]
        total = db.one(f"SELECT COUNT(*) c FROM tenant_users WHERE {where}",
                       args)["c"]
        page, pages, offset = page_window(total, page)
        users = db.q(f"SELECT * FROM tenant_users WHERE {where} "
                     "ORDER BY last_seen DESC LIMIT ? OFFSET ?",
                     args + [PAGE_SIZE, offset])
        lines, rows = [f"👥 <b>{titles.get(kind, 'Usuários')}</b>"], []
        for u in users:
            lines.append(f"👤 <b>{esc(u['first_name'] or '-')}</b> "
                         f"(@{esc(u['username'] or '-')})\n\n"
                         f"ID: {u['user_id']} • "
                         f"Saldo: {money(db.balance(tid, u['user_id']))}")
            rows.append([(f"👤 {u['first_name'] or u['user_id']}",
                          f"adm:user:{u['user_id']}")])
        if not users:
            lines.append("Ninguém aqui.")
        if kind != "search":
            rows += pagination_rows(page, pages, f"adm:userfilter:{kind}")
        rows.append([("⬅️ Usuários", "adm:users")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm_stock_export(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto não encontrado.")
        items = self.db.q(
            "SELECT * FROM stock WHERE tenant_id=? AND product_id=? AND "
            "status='available' ORDER BY id", (ctx.tenant["id"], product_id))
        lines = []
        for item in items:
            if item["kind"] == "qr":
                extra = self._stock_extra(item)
                lines.append(f"QR Code | {extra.get('line', '')} | "
                             f"{extra.get('iccid', '')}")
            else:
                try:
                    lines.append(self.db.decrypt(item["content_enc"]))
                except Exception:
                    pass
        content = ("\n".join(lines) + "\n").encode()
        try:
            ctx.client.send_document_bytes(
                ctx.chat_id, f"estoque-{product_id}.txt", content,
                f"📤 Estoque disponível de {p['name']} "
                f"({len(lines)} itens). 🔒 Confidencial: não compartilhe.",
                content_type="text/plain")
        except TelegramError:
            return ctx.show("⚠️ Não consegui enviar o arquivo.")
        return ctx.show("📤 Estoque exportado (o estoque continua na loja).",
                        [[("⬅️ Produto", f"adm:prod:{product_id}")]])

    def _adm_store_backup(self, ctx):
        import io
        import zipfile
        tid = ctx.tenant["id"]
        db = self.db
        data = {
            "loja": ctx.tenant["sales_name"],
            "categorias": [dict(r) for r in db.q(
                "SELECT module,name,active FROM categories WHERE tenant_id=?",
                (tid,))],
            "produtos": [dict(r) for r in db.q(
                "SELECT module,category,name,description,price,promo_price,"
                "delivery,operator,validity,recharge_amount,active,"
                "bonus_text,ask_info FROM products WHERE tenant_id=?",
                (tid,))],
            "cupons": [dict(r) for r in db.q(
                "SELECT code,kind,value,max_uses,uses,active FROM coupons "
                "WHERE tenant_id=?", (tid,))],
            "clientes": [dict(r) for r in db.q(
                "SELECT user_id,username,first_name,banned FROM "
                "tenant_users WHERE tenant_id=?", (tid,))],
            "carteiras": [dict(r) for r in db.q(
                "SELECT user_id,balance FROM wallets WHERE tenant_id=?",
                (tid,))],
            "pedidos": [dict(r) for r in db.q(
                "SELECT id,user_id,title,price,status,phone,created_at "
                "FROM orders WHERE tenant_id=?", (tid,))],
            "configuracoes": {r["k"]: r["v"] for r in db.q(
                "SELECT k,v FROM tenant_settings WHERE tenant_id=? AND "
                "k NOT LIKE 'pix:%'", (tid,))},
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("backup-loja.json",
                        json.dumps(data, ensure_ascii=False, indent=2))
        try:
            ctx.client.send_document_bytes(
                ctx.chat_id, "backup-da-loja.zip", buf.getvalue(),
                "💾 Backup da loja: catálogo, clientes, carteiras, pedidos "
                "e configurações (sem credenciais de gateway nem conteúdo "
                "do estoque). Guarde em lugar seguro.",
                content_type="application/zip")
        except TelegramError:
            return ctx.show("⚠️ Não consegui enviar o backup.")
        return ctx.show("💾 Backup da loja enviado aqui.",
                        [[("⬅️ ADM", "adm:home")]])

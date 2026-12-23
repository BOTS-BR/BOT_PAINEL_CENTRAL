"""Bot do cliente (tenant): loja/recarga/gigas/eSIM, carteira, tickets, /admin do dono."""
import json
import re

from . import pix
from .catalog import MODULES, OPERATORS
from .common import (PAGE_SIZE, clean_phone, esc, fmt_phone, money, new_ref,
                     now_iso, page_window, pagination_rows, parse_page, qr_png)
from .db import parse_money
from .esim import ESIM_ACTIVATION, ESIM_DEVICES, ESIM_EXPLAIN
from .telegram import TelegramError

MODULE_ICON = {"store": "🛍️", "recarga": "📱", "gigas": "🌐", "sim": "📲"}
MODULE_TITLE = {"store": "🛍️ Loja", "recarga": "📱 Recargas de crédito",
                "gigas": "🌐 Gigas de internet", "sim": "📲 eSIM (chip virtual)"}
MODULE_LABEL_WALLET = {"store": "da Loja", "recarga": "de Recargas",
                       "gigas": "de Gigas", "sim": "de eSIM"}
def tenant_modules(tenant):
    return [m for m in (tenant["modules"] or "").split(",") if m]


WALLET_TITLE = {"store": "🛍️ Saldo da Loja", "recarga": "📱 Saldo de Recargas",
                "gigas": "🌐 Saldo de Gigas", "sim": "📲 Saldo de eSIM"}


class TenantMixin:
    # --- entrada -----------------------------------------------------------
    def handle_tenant(self, ctx):
        db, tenant = self.db, ctx.tenant
        db.touch_user(ctx.user_id, ctx.username, ctx.first_name)
        db.touch_tenant_user(tenant["id"], ctx.user_id, ctx.username,
                             ctx.first_name)
        if ctx.callback_id:
            ctx.client.answer_callback(ctx.callback_id)
        owner = ctx.user_id == tenant["owner_id"]
        if owner and tenant["status"] not in ("revoked", "deleted"):
            # /admin só aparece no menu do dono (escopo de chat dele);
            # bots criados antes desta regra são corrigidos aqui
            self.ensure_owner_commands(f"tenant:{tenant['id']}", ctx.client,
                                       tenant["owner_id"],
                                       "Abrir a loja", "ADM da loja")
        owner_row = db.user(tenant["owner_id"])
        # banir só a pessoa (escopo 'person') NÃO bloqueia o bot dela;
        # só o escopo 'bots' (ou banimento antigo) tira o bot do ar
        owner_bots_banned = bool(owner_row and owner_row["banned"] and
                                 (owner_row["ban_scope"] or "bots") == "bots")
        if tenant["status"] in ("revoked", "deleted") or tenant["banned"]:
            return ctx.show("🚫 Este bot está indisponível no momento.")
        if tenant["status"] == "suspended":
            return ctx.show("⏸️ Este bot está temporariamente suspenso.")
        if owner_bots_banned:
            return ctx.show("🚫 Este bot está indisponível no momento.")
        if self.trial_locked(tenant):
            # teste grátis acabou e a taxa não foi paga: trava total
            # (dono não mexe em nada, cliente final também bloqueado)
            if owner:
                fee = money(self.fee_cents())
                rows = []
                master = self.master_username()
                if master:
                    rows.append([(f"💳 Pagar {fee} no bot principal",
                                  f"url:https://t.me/{master}")])
                return ctx.show(
                    "🔒 <b>Seu teste grátis acabou e o bot travou.</b>\n\n"
                    f"Para liberar tudo de novo, pague a taxa única de <b>{fee}</b> "
                    "no bot principal (Meus bots → Pagar).\n\n"
                    "✅ É pagamento <b>único e permanente</b>: pagou, nunca mais paga, "
                    "sem mensalidade. Seu bot já está online e configurado — assim que "
                    "o Pix confirmar, ele volta a funcionar para sempre.", rows)
            return ctx.show("🔒 Esta loja está temporariamente indisponível. "
                            "Volte em breve!")
        store_user = db.tenant_user(tenant["id"], ctx.user_id)
        if store_user and store_user["banned"] and not owner:
            return ctx.show("🚫 Seu acesso a esta loja foi bloqueado. "
                            "Fale com o suporte da loja.")
        state, data = db.session("tenant", tenant["id"], ctx.user_id)
        ctx.data = data
        required = db.tget(tenant["id"], "required_channel")
        if required and not owner:
            try:
                member = ctx.client.get_chat_member(required, ctx.user_id)
                inside = (member or {}).get("status") in (
                    "member", "administrator", "creator")
            except TelegramError:
                inside = False
            if inside and store_user and not store_user["verified_at"]:
                db.x("UPDATE tenant_users SET verified_at=? WHERE "
                     "tenant_id=? AND user_id=?",
                     (now_iso(), tenant["id"], ctx.user_id))
                try:
                    from painel.telegram import kb as _kb
                    ctx.client.send_message(
                        tenant["owner_id"],
                        "✅ <b>NOVO USUÁRIO VERIFICADO</b>\n\n"
                        f"Nome: {esc(ctx.first_name or '-')}\n\n"
                        f"Usuário: @{esc(ctx.username or '-')}\n\n"
                        f"ID: <code>{ctx.user_id}</code>\n\n"
                        f"Data/hora: {now_iso()[:16].replace('T', ' ')}",
                        _kb([[("👤 Ver perfil no ADM",
                               f"adm:user:{ctx.user_id}")]]))
                except TelegramError:
                    pass
            if not inside:
                link = db.tget(tenant["id"], "required_channel_url")
                if not link and required.startswith("@"):
                    link = "https://t.me/" + required[1:]
                rows = []
                if link:
                    rows.append([("📢 Entrar no canal", "url:" + link)])
                rows.append([("✅ Já entrei, verificar", "t:home")])
                return ctx.show(
                    "📢 <b>Verificação obrigatória</b>\n\n"
                    "Para usar esta loja, você precisa estar no nosso "
                    "canal.\n\n"
                    "1️⃣ Toque em <b>Entrar no canal</b>.\n\n"
                    "2️⃣ Entre no canal.\n\n"
                    "3️⃣ Volte aqui e toque em <b>Já entrei, verificar</b>.",
                    rows)
        cb, text = ctx.callback, ctx.text
        if not owner and (text.startswith("/admin")
                          or cb.startswith(("adm:", "adm2:"))):
            # comando/botão administrativo não existe para o público
            return ctx.show("Não entendi esse comando. 😊\n\n"
                            "Toque em uma das opções do menu para continuar.",
                            [[("🏠 Início", "t:home")]])
        if owner and (cb.startswith(("adm:", "adm2:"))
                      or text.startswith("/admin")):
            return self._tenant_admin(ctx, state, data)
        if cb == "t:home" or text.startswith("/start"):
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            return self._tenant_home(ctx)
        if cb.startswith("t:mod:"):
            return self._module_categories(ctx, cb.split(":")[2])
        if cb.startswith("t:catp:"):
            _, _, module, page, cat = cb.split(":", 4)
            return self._category_products(ctx, module, cat,
                                           parse_page([page], 0))
        if cb.startswith("t:cat:"):
            _, _, module, cat = cb.split(":", 3)
            return self._category_products(ctx, module, cat)
        if cb.startswith("t:prod:"):
            return self._product_detail(ctx, int(cb.split(":")[2]))
        if cb == "t:esimdevices":
            return ctx.show(ESIM_DEVICES, [[("⬅️ Voltar", "t:mod:sim")],
                                            [("🏠 Início", "t:home")]])
        if cb.startswith("t:esimok:"):
            p = self._product(ctx, int(cb.split(":")[2]))
            if not p or not p["active"]:
                return ctx.show("Produto indisponível.")
            self.db.set_session("tenant", tenant["id"], ctx.user_id,
                                "esim_ddd", {"product_id": p["id"]})
            return ctx.show(
                "📲 <b>Qual DDD você quer?</b>\n\n"
                "Digite o <b>DDD desejado</b> para a sua linha eSIM "
                "(2 dígitos).\n\nExemplo: <code>11</code>\n\n"
                "A entrega procura uma linha desse DDD no estoque.")
        if cb.startswith("t:buy:"):
            return self._buy_start(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:confirm:"):
            return self._buy_confirm(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:paypix:"):
            return self._buy_pix_start(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:checkbuy:"):
            return self._check_purchase(ctx, int(cb.split(":")[2]))
        if cb == "t:coupon":
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "coupon_code", data)
            return ctx.show("🎟️ <b>Cupom de desconto</b>\n\n"
                            "Envie o código do cupom:")
        if cb == "t:offers" or cb.startswith("t:offers:"):
            return self._offers(ctx, parse_page(cb.split(":"), 2))
        if cb == "t:pixhistory" or cb.startswith("t:pixhistory:"):
            return self._pix_history(ctx, parse_page(cb.split(":"), 2))
        if cb.startswith("t:order:"):
            return self._my_order_detail(ctx, int(cb.split(":")[2]))
        if cb == "t:announceopt":
            db.touch_tenant_user(tenant["id"], ctx.user_id)
            db.x("UPDATE tenant_users SET announce_optin=1-announce_optin "
                 "WHERE tenant_id=? AND user_id=?",
                 (tenant["id"], ctx.user_id))
            return self._profile(ctx)
        if cb.startswith("t:tickettype:"):
            kind = cb.split(":")[2]
            labels = {"geral": "🎧 Suporte geral",
                      "pedido": "📦 Suporte de pedidos",
                      "pagamento": "💳 Suporte de pagamentos"}
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "ticket_msg", {"subject": labels.get(kind, "")})
            return ctx.show(
                f"🎫 <b>{labels.get(kind, 'Suporte')}</b>\n\n"
                "Descreva seu problema ou dúvida em uma mensagem.\n\n"
                "Se for sobre um pedido, informe o número dele.")
        if cb == "t:rules" or cb.startswith("t:rules:"):
            return self._rules(ctx, cb.split(":")[2]
                               if cb.startswith("t:rules:") else "")
        if cb in ("t:services", "t:otherbots"):
            key = "services_text" if cb == "t:services" else "other_bots_text"
            title = ("🤖 <b>Contratar bots e serviços</b>"
                     if cb == "t:services" else "🤖 <b>Outros bots</b>")
            return ctx.show(
                title + "\n\n" + esc(self.db.tget(ctx.tenant["id"], key)
                                      or ""),
                [[("💬 Suporte", "t:support")], [("⬅️ Voltar", "t:home")]])
        if cb == "t:search":
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "search_product", {})
            return ctx.show("🔎 <b>Buscar produto</b>\n\n"
                            "Envie o nome ou parte do nome do produto:")
        if cb == "t:profile":
            return self._profile(ctx)
        if cb == "t:history" or cb.startswith("t:history:"):
            return self._wallet_history(ctx, parse_page(cb.split(":"), 2))
        if cb == "t:gift":
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "gift_code", {})
            return ctx.show("🎁 <b>Resgatar brinde</b>\n\n"
                            "Envie o código do brinde que você recebeu:")
        if cb == "t:mytickets" or cb.startswith("t:mytickets:"):
            return self._my_tickets(ctx, parse_page(cb.split(":"), 2))
        if cb.startswith("t:ticketview:"):
            return self._ticket_view(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:ticketreply:"):
            ticket_id = int(cb.split(":")[2])
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "ticket_reply", {"ticket_id": ticket_id})
            return ctx.show(f"💬 Envie sua mensagem no ticket #{ticket_id}:")
        if cb == "t:wallet":
            return self._wallet(ctx)
        if cb == "t:deposit" or cb.startswith("t:deposit:"):
            module = cb.split(":")[2] if cb.startswith("t:deposit:") else ""
            return self._deposit_start(ctx, module)
        if cb.startswith("t:myorders:"):
            parts = cb.split(":")
            return self._my_orders(ctx, parse_page(parts, 3), parts[2])
        if cb.startswith("t:checkdep:"):
            return self._check_deposit(ctx, int(cb.split(":")[2]))
        if cb == "t:orders" or cb.startswith("t:orders:"):
            return self._my_orders(ctx, parse_page(cb.split(":"), 2))
        if cb == "t:support":
            return self._support(ctx)
        if cb == "t:ticketinstructions":
            instructions = self.db.tget(
                tenant["id"], "ticket_instructions") or (
                "1️⃣ Escolha o motivo do atendimento.\n\n"
                "2️⃣ Descreva o problema com detalhes (número do pedido, "
                "valor, horário).\n\n"
                "3️⃣ A loja responde aqui mesmo, na conversa do ticket.\n\n"
                "4️⃣ Não abra vários tickets para o mesmo assunto.")
            return ctx.show("📖 <b>Instruções de atendimento</b>\n\n"
                            + esc(instructions),
                            [[("🎫 Abrir ticket", "t:ticket:new")],
                             [("⬅️ Voltar", "t:support")]])
        if cb == "t:ticket:new":
            return ctx.show(
                "🎫 <b>Abrir ticket</b>\n\nQual é o assunto?",
                [[("🎧 Suporte geral", "t:tickettype:geral")],
                 [("📦 Suporte de pedidos", "t:tickettype:pedido")],
                 [("💳 Suporte de pagamentos", "t:tickettype:pagamento")],
                 [("⬅️ Suporte", "t:support")]])
        if state and (text or ctx.photo_file_id or ctx.document_file_id
                      or ctx.animation_file_id or ctx.video_file_id):
            return self._tenant_text(ctx, state, data)
        return self._tenant_home(ctx)

    def _trial_banner(self, tenant):
        """Aviso de teste grátis (só para o dono)."""
        expires = self.trial_expires_at(tenant)
        remaining = max(1, round((expires - self.now()).total_seconds() / 60))
        return (f"🎁 <b>Teste grátis ativo até às {self.fmt_brt(expires)}</b> "
                f"(faltam ~{remaining} min).\n\n"
                "Você tem acesso total: venda, personalize e configure tudo "
                "no seu painel.\n\n"
                "Depois o bot trava até pagar a taxa única de "
                f"<b>{money(self.fee_cents())}</b> no bot principal.\n\n"
                "É pagamento permanente: pagou, nunca mais paga.\n\n"
                "━━━━━━━━━━━━━━━\n\n")

    def _tenant_home(self, ctx):
        tenant = ctx.tenant
        modules = tenant["modules"].split(",")
        owner = ctx.user_id == tenant["owner_id"]
        name = tenant["sales_name"] or tenant["username"]
        if self.db.tget(tenant["id"], "store_closed") == "1" and not owner:
            return ctx.show(
                f"👋 <b>{esc(name)}</b>\n\n"
                "⏸️ <b>Loja temporariamente fechada</b>\n\n"
                "Estamos em manutenção e voltamos já já.\n\n"
                "Se precisar, fale com o suporte ou veja as regras da loja.",
                [[("📜 Regras", "t:rules"), ("💬 Suporte", "t:support")]])
        hidden = set((self.db.tget(tenant["id"], "menu_hidden")
                      or "").split(","))
        rows = [[(MODULE_TITLE[m], f"t:mod:{m}")] for m in modules]
        pair = []
        if "wallet" not in hidden:
            pair.append(("💰 Adicionar saldo", "t:wallet"))
        if "orders" not in hidden:
            pair.append(("🧾 Meus pedidos", "t:orders"))
        if pair:
            rows.append(pair)
        pair = []
        if "rules" not in hidden:
            pair.append(("📜 Regras", "t:rules"))
        if "support" not in hidden:
            pair.append(("💬 Suporte", "t:support"))
        if pair:
            rows.append(pair)
        pair = []
        if "offers" not in hidden:
            pair.append(("⚡ Ofertas relâmpago", "t:offers"))
        if "search" not in hidden:
            pair.append(("🔎 Buscar produto", "t:search"))
        if pair:
            rows.append(pair)
        pair = []
        if "pixhistory" not in hidden:
            pair.append(("🧾 Histórico Pix", "t:pixhistory"))
        if "profile" not in hidden:
            pair.append(("👤 Meu perfil", "t:profile"))
        if pair:
            rows.append(pair)
        if self.db.tget(tenant["id"], "services_text"):
            rows.append([("🤖 Contratar bots e serviços", "t:services")])
        if self.db.tget(tenant["id"], "other_bots_text"):
            rows.append([("🤖 Outros bots", "t:otherbots")])
        # ADM não aparece no /start nem para o dono: só /admin ou Menu lateral
        welcome = self.db.tget(tenant["id"], "welcome") or (
            "Seja bem-vindo(a) à nossa loja! 🛍️\n\n"
            "Aqui você compra com saldo da carteira ou pagando direto "
            "no Pix.\n\n"
            "Escolha uma opção abaixo para começar:")
        balance = self.db.balance(tenant["id"], ctx.user_id)
        welcome = (welcome.replace("{nome}", ctx.first_name or "")
                   .replace("{usuario}", "@" + ctx.username
                            if ctx.username else "")
                   .replace("{id}", str(ctx.user_id))
                   .replace("{saldo}", money(balance)))
        saldos = "\n".join(
            f"{WALLET_TITLE[m]}: <b>"
            f"{money(self.db.balance(tenant['id'], ctx.user_id, m))}</b>"
            for m in modules)
        promo = self._balance_promo_text(tenant["id"])
        theme = "🎄 " if self.db.tget(tenant["id"], "theme") == "natal" \
            else ""
        text = (f"{theme}👋 <b>{esc(name)}</b>\n\n{esc(welcome)}\n\n"
                f"👤 {esc(ctx.first_name or '')} "
                f"(@{esc(ctx.username or '-')}) · ID "
                f"<code>{ctx.user_id}</code>\n\n{saldos}"
                + (f"\n\n{promo}" if promo else ""))
        sent_home = False
        if tenant["welcome_image"] and ctx.text.startswith("/start"):
            try:
                ctx.client.send_photo_id(
                    ctx.chat_id, tenant["welcome_image"], text,
                    __import__("painel.telegram", fromlist=["kb"]).kb(rows))
                sent_home = True
            except TelegramError:
                pass
        if not sent_home:
            ctx.show(text, rows)
        if owner and self.in_trial(tenant):
            # tempo restante em mensagem SEPARADA, nunca colada no /start
            ctx.send(self._trial_banner(tenant).rstrip("━\n "),
                     [[("💳 Pagar a taxa no bot principal",
                        "url:https://t.me/" + self.master_username())]]
                     if self.master_username() else None)

    def _balance_promo_text(self, tenant_id):
        if self.db.tget(tenant_id, "balance_promo_on") != "1":
            return ""
        parts = ["🎁 <b>Promoção de saldo ativa!</b>"]
        for n in (1, 2):
            if self.db.tget(tenant_id, f"balance_promo{n}_on") == "1":
                try:
                    minimum = int(self.db.tget(
                        tenant_id, f"balance_promo{n}_min") or 0)
                    mult = int(self.db.tget(
                        tenant_id, f"balance_promo{n}_mult") or 2)
                except ValueError:
                    continue
                parts.append(f"• Depositando a partir de "
                             f"<b>{money(minimum)}</b>, o saldo entra "
                             f"<b>{mult}x</b> na carteira.")
        return "\n".join(parts) if len(parts) > 1 else ""

    def _rules(self, ctx, subject=""):
        tenant = ctx.tenant
        name = tenant["sales_name"] or tenant["username"]
        subjects = [("geral", "📜 Regras gerais")]
        for module in tenant_modules(tenant):
            subjects.append((module, f"📜 Regras {MODULE_LABEL_WALLET[module]}"))
        if not subject:
            rows = [[(label, f"t:rules:{key}")] for key, label in subjects]
            rows.append([("⬅️ Voltar", "t:home")])
            return ctx.show(
                f"📜 <b>Regras — {esc(name)}</b>\n\n"
                "Escolha o assunto para ler as regras:", rows)
        default = (
            "1️⃣ Confira o produto, o valor e os dados informados antes "
            "de confirmar a compra.\n\n"
            "2️⃣ Pagamentos são feitos via Pix ou com o saldo da "
            "carteira do serviço. O saldo não expira.\n\n"
            "3️⃣ Entregas automáticas chegam na hora, aqui no bot. "
            "Entregas manuais são processadas pela loja e você é "
            "avisado nesta conversa.\n\n"
            "4️⃣ Guarde os dados da sua entrega (login, código, QR "
            "Code). Não compartilhe com ninguém.\n\n"
            "5️⃣ Em caso de problema com um pedido, abra um ticket em "
            "Suporte informando o número do pedido.\n\n"
            "6️⃣ Compras concluídas e entregues não são reembolsadas, "
            "salvo quando a loja não consegue entregar — nesse caso o "
            "valor volta para a sua carteira.")
        rules = (self.db.tget(tenant["id"], f"rules_{subject}")
                 or (self.db.tget(tenant["id"], "rules")
                     if subject == "geral" else "")
                 or default)
        label = dict(subjects).get(subject, "📜 Regras")
        ctx.show(f"{label} — <b>{esc(name)}</b>\n\n{esc(rules)}",
                 [[("📜 Outras regras", "t:rules")],
                  [("⬅️ Voltar", "t:home")]])

    def _profile(self, ctx):
        tenant = ctx.tenant
        balance = self.db.balance(tenant["id"], ctx.user_id)
        orders = self.db.one(
            "SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND user_id=?",
            (tenant["id"], ctx.user_id))["c"]
        done = self.db.one(
            "SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND user_id=? "
            "AND status='completed'", (tenant["id"], ctx.user_id))["c"]
        ctx.show(
            "👤 <b>Meu perfil</b>\n\n"
            f"Nome: {esc(ctx.first_name or '-')}\n\n"
            f"Usuário: @{esc(ctx.username or '-')}\n\n"
            f"ID: <code>{ctx.user_id}</code>\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            f"💰 Saldo da carteira: <b>{money(balance)}</b>\n\n"
            f"🧾 Pedidos: <b>{orders}</b> ({done} concluídos)",
            [[("💰 Carteira", "t:wallet"), ("🧾 Meus pedidos", "t:orders")],
             [("🔕 Parar anúncios" if self._announce_optin(ctx)
               else "🔔 Receber anúncios", "t:announceopt")],
             [("⬅️ Voltar", "t:home")]])

    def _announce_optin(self, ctx):
        row = self.db.tenant_user(ctx.tenant["id"], ctx.user_id)
        return bool(row and row["announce_optin"])

    def _offers(self, ctx, page=1):
        tid = ctx.tenant["id"]
        total = self.db.one(
            "SELECT COUNT(*) c FROM products WHERE tenant_id=? AND active=1 "
            "AND promo_price>0 AND promo_price<price", (tid,))["c"]
        page, pages, offset = page_window(total, page)
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND active=1 "
            "AND promo_price>0 AND promo_price<price ORDER BY price "
            "LIMIT ? OFFSET ?", (tid, PAGE_SIZE, offset))
        lines = ["⚡ <b>Ofertas</b>"]
        rows = []
        for p in products:
            off = round(100 - self.effective_price(p) * 100 / p["price"])
            lines.append(f"⚡ <b>{esc(p['name'])}</b>\n\n"
                         f"<s>{money(p['price'])}</s> → "
                         f"<b>{money(self.effective_price(p))}</b> "
                         f"(-{off}%)")
            rows.append([(f"⚡ {p['name'][:30]} — "
                          f"{money(self.effective_price(p))}",
                          f"t:prod:{p['id']}")])
        if not products:
            lines.append("Nenhuma oferta no momento. Volte em breve!")
        rows += pagination_rows(page, pages, "t:offers")
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _pix_history(self, ctx, page=1):
        tid = ctx.tenant["id"]
        total = self.db.one(
            "SELECT COUNT(*) c FROM payments WHERE tenant_id=? AND "
            "user_id=? AND purpose IN ('deposit','purchase')",
            (tid, ctx.user_id))["c"]
        page, pages, offset = page_window(total, page)
        payments = self.db.q(
            "SELECT * FROM payments WHERE tenant_id=? AND user_id=? AND "
            "purpose IN ('deposit','purchase') ORDER BY id DESC "
            "LIMIT ? OFFSET ?", (tid, ctx.user_id, PAGE_SIZE, offset))
        labels = {"paid": "✅ pago", "pending": "⏳ pendente"}
        lines = ["🧾 <b>Histórico Pix</b>"]
        for pay in payments:
            kind = ("Depósito" if pay["purpose"] == "deposit"
                    else "Compra")
            lines.append(f"💳 <b>{kind} #{pay['id']}</b> — "
                         f"{money(pay['amount'])}\n\n"
                         f"{labels.get(pay['status'], pay['status'])}\n\n"
                         f"{(pay['created_at'] or '')[:16].replace('T', ' ')}")
        if not payments:
            lines.append("Nenhum Pix ainda.")
        rows = pagination_rows(page, pages, "t:pixhistory")
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _my_order_detail(self, ctx, order_id):
        o = self.db.one(
            "SELECT * FROM orders WHERE id=? AND tenant_id=? AND user_id=?",
            (order_id, ctx.tenant["id"], ctx.user_id))
        if not o:
            return ctx.show("Pedido não encontrado.")
        labels = {"pending": "⏳ pendente", "completed": "✅ concluído",
                  "canceled": "❌ cancelado"}
        text = (f"🧾 <b>Pedido #{o['id']}</b>\n\n{esc(o['title'])}\n\n"
                f"Valor: <b>{money(o['price'])}</b>\n\n"
                f"Status: {labels.get(o['status'], o['status'])}"
                + (f"\n\n📱 Número: {fmt_phone(o['phone'])}"
                   if o["phone"] else ""))
        if o["status"] == "completed" and o["delivery_text"]:
            try:
                raw = self.db.decrypt(o["delivery_text"])
                payload = json.loads(raw)
                if isinstance(payload, dict) and payload.get("esim"):
                    text += "\n\n📲 <b>Seu eSIM</b>"
                    if payload.get("line"):
                        text += (f"\n\n📞 Linha: "
                                 f"<code>{esc(payload['line'])}</code>")
                    if payload.get("code"):
                        text += (f"\n\n🔑 Código:\n"
                                 f"<code>{esc(payload['code'])}</code>")
                    if payload.get("kind") == "qr":
                        text += ("\n\n📷 O QR Code foi enviado nesta "
                                 "conversa na hora da compra.")
                else:
                    raise ValueError
            except Exception:
                try:
                    text += ("\n\n🔐 Sua entrega:\n"
                             f"<code>{esc(self.db.decrypt(o['delivery_text']))}</code>")
                except Exception:
                    pass
        ctx.show(text, [[("🎫 Suporte deste pedido", "t:tickettype:pedido")],
                        [("⬅️ Meus pedidos", "t:orders")]])

    def _search_products(self, ctx, term):
        tenant = ctx.tenant
        like = f"%{term.strip()}%"
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND active=1 "
            "AND (name LIKE ? OR category LIKE ? OR description LIKE ?) "
            "ORDER BY price LIMIT 20", (tenant["id"], like, like, like))
        rows = [[(f"{p['name']} — {money(self.effective_price(p))}",
                  f"t:prod:{p['id']}")] for p in products]
        rows.append([("🔎 Buscar de novo", "t:search")])
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show(
            f"🔎 <b>Resultados para “{esc(term.strip())}”</b>\n\n"
            + ("Toque em um produto para ver os detalhes."
               if products else
               "Nenhum produto encontrado. Tente outro nome ou navegue "
               "pelas categorias no início."),
            rows)

    # --- catálogo / compra ---------------------------------------------------
    def _module_categories(self, ctx, module):
        tenant = ctx.tenant
        if module not in tenant["modules"].split(","):
            return self._tenant_home(ctx)
        cats = self.db.q(
            "SELECT name FROM categories WHERE tenant_id=? AND module=? "
            "AND active=1 ORDER BY sort,name", (tenant["id"], module))
        if not cats:  # bot antigo sem categorias semeadas
            cats = [{"name": c["category"]} for c in self.db.q(
                "SELECT DISTINCT category FROM products WHERE tenant_id=? "
                "AND module=? AND active=1 ORDER BY category",
                (tenant["id"], module))]
        rows = [[(c["name"] or "Produtos", f"t:cat:{module}:{c['name']}")]
                for c in cats]
        balance = self.db.balance(tenant["id"], ctx.user_id, module)
        rows.append([(f"💰 Adicionar saldo {MODULE_LABEL_WALLET[module]}",
                      f"t:deposit:{module}"),
                     ("🧾 Minhas contratações", f"t:myorders:{module}")])
        if module == "recarga":
            last = self.db.one(
                "SELECT * FROM orders WHERE tenant_id=? AND user_id=? AND "
                "module='recarga' AND product_id IS NOT NULL ORDER BY id "
                "DESC", (tenant["id"], ctx.user_id))
            if last:
                rows.insert(0, [("🔁 Repetir última recarga",
                                 f"t:buy:{last['product_id']}")])
        rows.append([("🏠 Menu", "t:home"), ("⬅️ Voltar", "t:home")])
        saldo_txt = (f"\n\n{WALLET_TITLE[module]}: "
                     f"<b>{money(balance)}</b>")
        if module == "sim":
            rows.insert(len(rows) - 2,
                        [("📱 Aparelhos compatíveis com eSIM",
                          "t:esimdevices")])
            return ctx.show(ESIM_EXPLAIN + saldo_txt
                            + "\n\n━━━━━━━━━━━━━━━\n\n"
                            "Escolha a <b>operadora</b> do seu eSIM abaixo:",
                            rows)
        ctx.show(f"{MODULE_TITLE[module]}{saldo_txt}\n\n"
                 "Escolha uma categoria ou operadora abaixo:\n\n"
                 "Depois é só escolher o produto e confirmar a compra "
                 "com o saldo desta carteira ou direto no Pix.", rows)

    def _category_products(self, ctx, module, category, page=1):
        total = self.db.one(
            "SELECT COUNT(*) c FROM products WHERE tenant_id=? AND module=? "
            "AND category=? AND active=1",
            (ctx.tenant["id"], module, category))["c"]
        page, pages, offset = page_window(total, page)
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND module=? AND category=? AND active=1 "
            "ORDER BY price LIMIT ? OFFSET ?",
            (ctx.tenant["id"], module, category, PAGE_SIZE, offset))
        rows = []
        for p in products:
            stock = ""
            if p["delivery"] == "auto":
                n = self.db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
                                "AND status='available'", (ctx.tenant["id"], p["id"]))["c"]
                stock = f" • estoque {n}"
            rows.append([(f"{p['name']} — {money(self.effective_price(p))}{stock}",
                          f"t:prod:{p['id']}")])
        if pages > 1:
            nav = []
            if page > 1:
                nav.append(("⬅️ Anterior", f"t:catp:{module}:{page - 1}:{category}"))
            nav.append((f"Página {page} de {pages}",
                        f"t:catp:{module}:{page}:{category}"))
            if page < pages:
                nav.append(("Próxima ➡️", f"t:catp:{module}:{page + 1}:{category}"))
            rows.append(nav)
        rows.append([("⬅️ Voltar", f"t:mod:{module}")])
        ctx.show(f"{MODULE_ICON.get(module, '')} <b>{esc(category)}</b>\n\n"
                 "Escolha um produto abaixo:"
                 if products else "Nenhum produto disponível aqui ainda.\n\n"
                 "Volte em breve ou fale com o suporte.", rows)

    @staticmethod
    def effective_price(p):
        promo = p["promo_price"] if "promo_price" in p.keys() else 0
        return promo if promo and 0 < promo < p["price"] else p["price"]

    def _product(self, ctx, product_id):
        return self.db.one("SELECT * FROM products WHERE id=? AND tenant_id=?",
                           (product_id, ctx.tenant["id"]))

    def _product_detail(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p or not p["active"]:
            return ctx.show("Produto indisponível.")
        extra = ""
        if p["operator"]:
            extra += f"\n\nOperadora: {esc(p['operator'])}"
        if p["validity"]:
            extra += f"\n\nValidade: {esc(p['validity'])}"
        if p["module"] == "recarga" and p["recharge_amount"]:
            extra += f"\n\nCrédito: {money(p['recharge_amount'])}"
        extra += "\n\nEntrega: " + ("automática ⚡" if p["delivery"] == "auto"
                                   else "manual 👤")
        if p["bonus_text"]:
            extra += f"\n\n🎁 Bônus: {esc(p['bonus_text'])}"
        price = self.effective_price(p)
        price_text = (f"<s>{money(p['price'])}</s> <b>{money(price)}</b> 🔥"
                      if price < p["price"] else f"<b>{money(price)}</b>")
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id, p["module"])
        rows = [[("🛒 Comprar", f"t:buy:{p['id']}")],
                [("💰 Adicionar saldo", f"t:deposit:{p['module']}")],
                [("⬅️ Voltar", f"t:cat:{p['module']}:{p['category']}")]]
        aviso = ""
        if p["module"] == "sim":
            aviso = ("\n\n⚠️ <b>eSIM é chip virtual:</b> ativado por QR Code "
                     "ou código, sem cartão físico.\n\n"
                     "Só funciona em aparelhos compatíveis — confira antes "
                     "de comprar.")
            rows.insert(1, [("📱 Aparelhos compatíveis com eSIM",
                             "t:esimdevices")])
        ctx.show(f"{MODULE_ICON.get(p['module'], '')} <b>{esc(p['name'])}</b>\n\n"
                 f"{esc(p['description'])}\n\n"
                 "━━━━━━━━━━━━━━━\n\n"
                 f"💰 Preço: {price_text}{extra}\n\n"
                 f"👛 Saldo {MODULE_LABEL_WALLET.get(p['module'], '')}: "
                 f"{money(balance)}" + aviso, rows)

    def _buy_start(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto indisponível.")
        if p["module"] in ("recarga", "gigas"):
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "await_phone",
                                {"product_id": product_id})
            return ctx.show("📱 <b>Qual número vai receber?</b>\n\n"
                            f"Informe o número com DDD que vai receber "
                            f"<b>{esc(p['name'])}</b>.\n\n"
                            "Exemplo: <code>11999998888</code>\n\n"
                            "Confira o número com atenção antes de enviar.")
        if p["ask_info"]:
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                                "await_info", {"product_id": product_id})
            return ctx.show(
                f"🎮 <b>{esc(p['name'])}</b>\n\n"
                f"Informe: <b>{esc(p['ask_info'])}</b>\n\n"
                "Confira os dados com atenção: a entrega é feita "
                "exatamente para o que você informar.")
        if p["module"] == "sim":
            return ctx.show(
                "⚠️ <b>Antes de comprar o eSIM, confira!</b>\n\n"
                "O eSIM é o <b>chip virtual</b> da operadora: não vem "
                "cartão físico.\n\n"
                "A ativação é feita escaneando um <b>QR Code</b> ou "
                "digitando o <b>código de ativação</b> no aparelho.\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                "📱 Ele só funciona em <b>aparelhos compatíveis</b> "
                "(iPhone XR em diante, Galaxy S21 em diante e outros).\n\n"
                "Se o seu aparelho não tiver eSIM, a linha não vai ativar.\n\n"
                "Confira a lista e confirme que o seu aparelho é compatível:",
                [[("📱 Ver aparelhos compatíveis", "t:esimdevices")],
                 [("✅ Meu aparelho é compatível, continuar",
                   f"t:esimok:{p['id']}")],
                 [("❌ Cancelar", "t:home")]])
        return self._buy_confirm_screen(ctx, p, "")

    def _coupon_discount(self, tenant_id, code, price):
        """(cupom, desconto) ou (None, 0) se inválido/esgotado."""
        if not code:
            return None, 0
        coupon = self.db.one(
            "SELECT * FROM coupons WHERE tenant_id=? AND code=? AND active=1",
            (tenant_id, code.strip().upper()))
        if not coupon:
            return None, 0
        if coupon["max_uses"] and coupon["uses"] >= coupon["max_uses"]:
            return None, 0
        if coupon["kind"] == "percent":
            discount = price * min(coupon["value"], 100) // 100
        else:
            discount = min(coupon["value"], price)
        return coupon, max(0, min(discount, price))

    def _buy_confirm_screen(self, ctx, p, phone, coupon_code=""):
        tenant = ctx.tenant
        price = self.effective_price(p)
        coupon, discount = self._coupon_discount(tenant["id"], coupon_code,
                                                 price)
        total = price - discount
        balance = self.db.balance(tenant["id"], ctx.user_id, p["module"])
        text = (f"🛒 <b>Confirmar compra</b>\n\n{esc(p['name'])}\n\n"
                f"💰 Valor: <b>{money(price)}</b>")
        if discount:
            text += (f"\n\n🎟️ Cupom {esc(coupon['code'])}: "
                     f"-{money(discount)}\n\n"
                     f"🧾 Total: <b>{money(total)}</b>")
        text += (f"\n\n👛 Saldo {MODULE_LABEL_WALLET.get(p['module'], '')}: "
                 f"{money(balance)}")
        if phone:
            text += f"\n\n📱 Número: {fmt_phone(phone)}"
        text += ("\n\nComo você quer pagar?\n\n"
                 "Com o <b>saldo da carteira</b> ou direto no <b>Pix</b>, "
                 "sem precisar depositar antes.")
        self.db.set_session(
            "tenant", tenant["id"], ctx.user_id, "confirm_buy",
            {"product_id": p["id"], "phone": phone,
             "coupon": coupon["code"] if coupon else ""})
        rows = []
        if balance >= total:
            rows.append([("✅ Pagar com saldo", f"t:confirm:{p['id']}")])
        if self.tenant_gateway_ready(tenant["id"]):
            rows.append([("💳 Pagar via Pix direto", f"t:paypix:{p['id']}")])
        rows.append([("💰 Adicionar saldo", f"t:deposit:{p['module']}")])
        rows.append([("🎟️ Usar cupom de desconto", "t:coupon")])
        if p["module"] in ("recarga", "gigas"):
            rows.append([("✏️ Corrigir número", f"t:buy:{p['id']}")])
        rows.append([("❌ Cancelar", "t:home")])
        ctx.show(text, rows)

    def _stock_extra(self, row):
        try:
            return json.loads(self.db.decrypt(row["extra_enc"])) \
                if row["extra_enc"] else {}
        except Exception:
            return {}

    def _esim_delivery(self, ctx, order_id, p, stock_row):
        """Entrega automática de eSIM: foto do QR e/ou código + ativação."""
        db = self.db
        extra = self._stock_extra(stock_row)
        kind = stock_row["kind"] or "text"
        code = "" if kind == "qr" else db.decrypt(stock_row["content_enc"])
        payload = {"esim": True, "kind": kind, "code": code,
                   "file_id": stock_row["file_id"] or "",
                   "line": extra.get("line", ""), "iccid": extra.get("iccid", ""),
                   "caption": extra.get("caption", "")}
        db.x("UPDATE orders SET delivery_text=? WHERE id=?",
             (db.encrypt(json.dumps(payload)), order_id))
        lines = [f"🎉 <b>Compra concluída!</b> Pedido #{order_id}",
                 esc(p["name"])]
        if payload["line"]:
            lines.append(f"📞 Número da linha: <code>{esc(payload['line'])}</code>")
        if payload["iccid"]:
            lines.append(f"🔢 ICCID: <code>{esc(payload['iccid'])}</code>")
        if payload["caption"]:
            lines.append(esc(payload["caption"]))
        rows = [[("🧾 Meus pedidos", "t:orders")], [("🏠 Início", "t:home")]]
        if kind == "qr" and payload["file_id"]:
            caption = "\n\n".join(lines + [
                "📷 <b>Este é o QR Code do seu eSIM.</b>",
                "Escaneie com o aparelho onde a linha vai ficar."])
            try:
                ctx.client.send_photo_id(ctx.chat_id, payload["file_id"],
                                         caption[:1024])
            except TelegramError:
                pass
            return ctx.show(ESIM_ACTIVATION, rows)
        lines.append("🔑 <b>Seu código de ativação do eSIM:</b>")
        lines.append(f"<code>{esc(code)}</code>")
        return ctx.show("\n\n".join(lines) + "\n\n━━━━━━━━━━━━━━━\n\n"
                        + ESIM_ACTIVATION, rows)

    def notify_tenant_channel(self, tenant, text, force=False):
        """Avisa no canal de notificações do dono (se configurado)."""
        if not force and self.db.tget(
                tenant["id"], "receipts_channel", "1") != "1":
            return False
        channel = self.db.tget(tenant["id"], "notify_channel")
        if not channel:
            return False
        try:
            self.tenant_client(tenant).send_message(channel, text)
            return True
        except TelegramError:
            return False

    def _notify_sale(self, tenant, order_id, p, price, user_id, phone=""):
        store = esc(tenant["sales_name"] or tenant["username"])
        customer = self.db.tenant_user(tenant["id"], user_id)
        delivered = p["delivery"] == "auto"
        title = ("✅ <b>PEDIDO ENTREGUE</b>" if delivered
                 else "🛎️ <b>NOVO PEDIDO</b>")
        text = (f"{title} — {store}\n\n"
                f"🧾 Pedido #{order_id}\n\n"
                f"📦 Produto: {esc(p['name'])}\n\n"
                + (f"📋 Plano: {esc(p['validity'])}\n\n"
                   if p["validity"] else "")
                + f"💰 Valor pago: {money(price)}\n\n"
                f"🗓️ Data/hora: {now_iso()[:16].replace('T', ' ')}\n\n"
                f"👤 Nome: {esc((customer['first_name'] if customer else '') or '-')}\n\n"
                f"Usuário: @{esc((customer['username'] if customer else '') or '-')}\n\n"
                f"ID: <code>{user_id}</code>"
                + (f"\n\n📱 Destino: {esc(phone)}" if phone else ""))
        self.notify_tenant_channel(tenant, text)
        try:
            from painel.telegram import kb as _kb
            self.tenant_client(tenant).send_message(
                tenant["owner_id"], text,
                _kb([[("🧾 Abrir pedido", f"adm:order:{order_id}")]]))
        except TelegramError:
            pass

    def _create_order(self, tenant, user_id, p, phone, method,
                      coupon_code="", discount=0):
        """Cria pedido já pago (saldo ou Pix confirmado) e entrega.

        Retorna (order_id, erro). Entrega automática consome estoque;
        manual fica pendente e avisa o dono + canal.
        """
        db = self.db
        price = self.effective_price(p) - discount
        stock_row = None
        if p["delivery"] == "auto":
            candidates = db.q(
                "SELECT * FROM stock WHERE tenant_id=? AND product_id=? "
                "AND status='available' ORDER BY id LIMIT 50",
                (tenant["id"], p["id"]))
            stock_row = candidates[0] if candidates else None
            if p["module"] == "sim" and phone.startswith("DDD "):
                ddd = phone[4:6]
                for cand in candidates:
                    extra = self._stock_extra(cand)
                    if extra.get("ddd") == ddd or \
                            re.sub(r"\D", "", extra.get("line", ""))[:2] \
                            == ddd:
                        stock_row = cand
                        break
            if not stock_row:
                return None, "sem_estoque"
        status = "completed" if p["delivery"] == "auto" else "pending"
        cur = db.x(
            "INSERT INTO orders(tenant_id,user_id,product_id,module,title,"
            "price,status,phone,created_at,finished_at,coupon_code,discount,"
            "payment_method) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tenant["id"], user_id, p["id"], p["module"], p["name"], price,
             status, phone, now_iso(),
             now_iso() if status == "completed" else None,
             coupon_code or "", discount, method))
        order_id = cur.lastrowid
        if coupon_code:
            db.x("UPDATE coupons SET uses=uses+1 WHERE tenant_id=? AND code=?",
                 (tenant["id"], coupon_code))
        self._notify_sale(tenant, order_id, p, price, user_id, phone)
        if stock_row:
            claimed = db.x(
                "UPDATE stock SET status='sold', order_id=? WHERE id=? "
                "AND status='available'", (order_id, stock_row["id"]))
            if claimed.rowcount != 1:
                db.x("UPDATE orders SET status='canceled' WHERE id=?",
                     (order_id,))
                return None, "sem_estoque"
            self._deliver_stock(tenant, user_id, order_id, p, stock_row)
        else:
            try:
                self.tenant_client(tenant).send_message(
                    user_id,
                    f"✅ <b>Pedido #{order_id} recebido!</b>\n\n"
                    f"{esc(p['name'])} — {money(price)}\n"
                    + (f"📱 Número: {fmt_phone(phone)}\n" if phone else "")
                    + "⏳ Aguardando processamento"
                    + (f" (prazo estimado: "
                       f"{esc(self.db.tget(tenant['id'], 'processing_deadline'))})"
                       if self.db.tget(tenant["id"],
                                       "processing_deadline") else "")
                    + ". Você será avisado aqui quando concluir.")
            except TelegramError:
                pass
        return order_id, ""

    def _deliver_stock(self, tenant, user_id, order_id, p, stock_row):
        db = self.db
        client = self.tenant_client(tenant)
        if p["module"] == "sim":
            extra = self._stock_extra(stock_row)
            kind = stock_row["kind"] or "text"
            code = "" if kind == "qr" else db.decrypt(stock_row["content_enc"])
            payload = {"esim": True, "kind": kind, "code": code,
                       "file_id": stock_row["file_id"] or "",
                       "line": extra.get("line", ""),
                       "iccid": extra.get("iccid", ""),
                       "smdp": extra.get("smdp", ""),
                       "confirm_code": extra.get("confirm_code", ""),
                       "ddd": extra.get("ddd", ""),
                       "reference": extra.get("reference", ""),
                       "caption": extra.get("caption", "")}
            db.x("UPDATE orders SET delivery_text=? WHERE id=?",
                 (db.encrypt(json.dumps(payload)), order_id))
            lines = [f"🎉 <b>Compra concluída!</b> Pedido #{order_id}",
                     esc(p["name"])]
            if payload["line"]:
                lines.append(
                    f"📞 Número da linha: <code>{esc(payload['line'])}</code>")
            if payload["smdp"]:
                lines.append(f"🌐 SM-DP+: <code>{esc(payload['smdp'])}</code>")
            if code:
                lines.append(
                    f"🔑 Código de ativação: <code>{esc(code)}</code>")
            if payload["confirm_code"]:
                lines.append("✅ Código de confirmação: "
                             f"<code>{esc(payload['confirm_code'])}</code>")
            if payload["iccid"]:
                lines.append(f"🔢 ICCID: <code>{esc(payload['iccid'])}</code>")
            if payload["reference"]:
                lines.append(f"🧾 Referência: {esc(payload['reference'])}")
            if payload["caption"]:
                lines.append(esc(payload["caption"]))
            lines.append("⚠️ Não compartilhe estes dados com ninguém.")
            try:
                if kind == "qr" and payload["file_id"]:
                    caption = "\n\n".join(lines + [
                        "📷 <b>Este é o QR Code do seu eSIM.</b>",
                        "Escaneie com o aparelho onde a linha vai ficar."])
                    client.send_photo_id(user_id, payload["file_id"],
                                         caption[:1024])
                    client.send_message(user_id, ESIM_ACTIVATION)
                else:
                    client.send_message(
                        user_id, "\n\n".join(lines)
                        + "\n\n━━━━━━━━━━━━━━━\n\n" + ESIM_ACTIVATION,
                        __import__("painel.telegram", fromlist=["kb"]).kb(
                            [[("🧾 Meus pedidos", "t:orders")],
                             [("🏠 Início", "t:home")]]))
            except TelegramError:
                pass
            return
        content = db.decrypt(stock_row["content_enc"])
        db.x("UPDATE orders SET delivery_text=? WHERE id=?",
             (db.encrypt(content), order_id))
        try:
            client.send_message(
                user_id,
                f"🎉 <b>Compra concluída!</b> Pedido #{order_id}\n\n"
                f"{esc(p['name'])}\n\n🔐 Sua entrega:\n"
                f"<code>{esc(content)}</code>",
                __import__("painel.telegram", fromlist=["kb"]).kb(
                    [[("🧾 Meus pedidos", "t:orders")],
                     [("🏠 Início", "t:home")]]))
        except TelegramError:
            pass

    def _buy_confirm(self, ctx, product_id):
        db, tenant = self.db, ctx.tenant
        p = self._product(ctx, product_id)
        if not p or not p["active"]:
            return ctx.show("Produto indisponível.")
        phone = ctx.data.get("phone", "")
        if (p["module"] in ("recarga", "gigas") or p["ask_info"]) \
                and not phone:
            return self._buy_start(ctx, product_id)
        coupon, discount = self._coupon_discount(
            tenant["id"], ctx.data.get("coupon", ""),
            self.effective_price(p))
        total = self.effective_price(p) - discount
        if p["delivery"] == "auto" and not db.one(
                "SELECT id FROM stock WHERE tenant_id=? AND product_id=? "
                "AND status='available' LIMIT 1", (tenant["id"], p["id"])):
            return ctx.show("⚠️ Sem estoque no momento. Tente mais tarde ou "
                            "fale com o suporte.", [[("⬅️ Voltar", "t:home")]])
        ref = new_ref("ORD")
        if total > 0 and not db.debit(tenant["id"], ctx.user_id, total,
                                      f"Compra {p['name']}", ref,
                                      module=p["module"]):
            return ctx.show("⚠️ Saldo insuficiente.",
                            [[("💰 Depositar Pix", "t:deposit")],
                             [("💳 Pagar com Pix direto",
                               f"t:paypix:{p['id']}")]])
        order_id, erro = self._create_order(
            tenant, ctx.user_id, p, phone, "saldo",
            coupon["code"] if coupon else "", discount)
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        if erro:
            if total > 0:
                db.credit(tenant["id"], ctx.user_id, total,
                          "Estorno sem estoque", ref + "R",
                          module=p["module"])
            return ctx.show("⚠️ O estoque acabou de acabar. Seu saldo foi "
                            "devolvido.", [[("⬅️ Voltar", "t:home")]])
        # entrega/confirmação já enviada por _create_order (com botões)
        return None

    def _buy_pix_start(self, ctx, product_id):
        """Pix direto na compra: gera cobrança do produto, sem depositar."""
        db, tenant = self.db, ctx.tenant
        p = self._product(ctx, product_id)
        if not p or not p["active"]:
            return ctx.show("Produto indisponível.")
        phone = ctx.data.get("phone", "")
        if p["module"] in ("recarga", "gigas") and not phone:
            return self._buy_start(ctx, product_id)
        if self.db.tget(tenant["id"], "pix_suspended") == "1":
            return ctx.show("⏸️ Novos Pix estão suspensos nesta loja. "
                            "Pague com saldo ou fale com o suporte.",
                            [[("💬 Suporte", "t:support")]])
        if not self.tenant_gateway_ready(tenant["id"]):
            return ctx.show("⚠️ Pix ainda não configurado nesta loja. "
                            "Fale com o suporte.",
                            [[("💬 Suporte", "t:support")]])
        coupon, discount = self._coupon_discount(
            tenant["id"], ctx.data.get("coupon", ""),
            self.effective_price(p))
        total = self.effective_price(p) - discount
        if total <= 0:
            return self._buy_confirm(ctx, product_id)
        data = {"product_id": p["id"], "phone": phone,
                "coupon": coupon["code"] if coupon else "",
                "discount": discount, "amount": total, "purpose": "purchase"}
        gateway = self.tenant_gateway(tenant["id"])
        if pix.needs_payer(gateway) == "none":
            return self._purchase_payer(ctx, data, "")
        db.set_session("tenant", tenant["id"], ctx.user_id,
                       "purchase_payer", data)
        if pix.needs_payer(gateway) == "name_doc":
            return ctx.show("💳 Para gerar o Pix, envie o seu "
                            "<b>nome completo e CPF</b> neste formato:\n\n"
                            "<code>Maria Silva;12345678901</code>")
        return ctx.show("💳 Para gerar o Pix, envie o seu <b>e-mail</b>:")

    def _purchase_payer(self, ctx, data, payer_text):
        db, tenant = self.db, ctx.tenant
        gateway = self.tenant_gateway(tenant["id"])
        name = doc = email = ""
        if pix.needs_payer(gateway) == "name_doc":
            parts = [x.strip() for x in payer_text.split(";")]
            name = parts[0] if parts else ""
            doc = re.sub(r"\D", "", parts[1]) if len(parts) > 1 else ""
            if len(name) < 3 or len(doc) != 11:
                return ctx.show(
                    "Envie no formato: <code>Nome Completo;12345678901</code>")
        elif pix.needs_payer(gateway) == "email":
            email = payer_text.strip()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                return ctx.show("E-mail inválido. Envie um e-mail válido:")
        p = self._product(ctx, data["product_id"])
        ref = new_ref("BUY")
        desc = f"Compra {p['name'] if p else ''} {tenant['sales_name'] or ''}"
        try:
            external, copy_paste = self.pix_create(
                gateway, self.tenant_creds(tenant["id"], gateway), ref,
                data["amount"], desc[:80], payer_name=name, payer_doc=doc,
                payer_email=email,
                webhook_url=self.pix_webhook_url(tenant["id"]))
        except pix.PixError as exc:
            return ctx.show(f"⚠️ {esc(exc)} Tente novamente em instantes.")
        cur = db.x(
            "INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,"
            "ref,gateway,external_id,amount,status,copy_paste,created_at,"
            "product_id,phone,coupon_code,discount) "
            "VALUES(?,NULL,?,'purchase',?,?,?,?,'pending',?,?,?,?,?,?)",
            (tenant["id"], ctx.user_id, ref, gateway, external,
             data["amount"], copy_paste, now_iso(), data["product_id"],
             data.get("phone", ""), data.get("coupon", ""),
             data.get("discount", 0)))
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        png = qr_png(copy_paste)
        if png:
            try:
                ctx.client.send_photo_bytes(ctx.chat_id, png,
                                            "📷 QR Code do Pix")
            except TelegramError:
                pass
        ctx.send(
            f"💳 <b>Pix de {money(data['amount'])}</b>\n\n"
            f"Produto: {esc(p['name']) if p else ''}\n\n"
            "Copie o código abaixo e pague no aplicativo do seu banco:\n\n"
            f"<code>{esc(copy_paste)}</code>\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "Assim que o Pix confirmar, o pedido é criado e entregue "
            "automaticamente aqui.\n\n"
            "Se quiser, toque em <b>Já paguei, verificar</b>.",
            [[("✅ Já paguei, verificar", f"t:checkbuy:{cur.lastrowid}")],
             [("🏠 Início", "t:home")]])

    def _check_purchase(self, ctx, payment_id):
        payment = self.db.one(
            "SELECT * FROM payments WHERE id=? AND tenant_id=? "
            "AND purpose='purchase'", (payment_id, ctx.tenant["id"]))
        if not payment:
            return ctx.show("Cobrança não encontrada.")
        if payment["status"] == "paid" or self.settle_payment(payment):
            return ctx.show("✅ Pagamento confirmado! Veja o pedido em "
                            "<b>Meus pedidos</b>.",
                            [[("🧾 Meus pedidos", "t:orders")],
                             [("🏠 Início", "t:home")]])
        ctx.show("⏳ Pagamento ainda não identificado. Aguarde alguns "
                 "segundos e verifique de novo.",
                 [[("✅ Verificar de novo", f"t:checkbuy:{payment_id}")]])

    def fulfill_purchase(self, payment):
        """Pix direto confirmado: cria o pedido e entrega (idempotente)."""
        db = self.db
        if payment["order_id"]:
            return payment["order_id"]
        tenant = db.tenant(payment["tenant_id"])
        p = db.one("SELECT * FROM products WHERE id=? AND tenant_id=?",
                   (payment["product_id"], payment["tenant_id"]))
        if not tenant or not p:
            db.credit(payment["tenant_id"], payment["user_id"],
                      payment["amount"], "Estorno Pix (produto indisponível)",
                      "REF" + payment["ref"],
                      module=p["module"] if p else "store")
            return None
        order_id, erro = self._create_order(
            tenant, payment["user_id"], p, payment["phone"] or "", "pix",
            payment["coupon_code"] or "", payment["discount"] or 0)
        if erro:  # sem estoque: devolve como saldo da carteira
            db.credit(payment["tenant_id"], payment["user_id"],
                      payment["amount"], "Estorno Pix (sem estoque)",
                      "REF" + payment["ref"], module=p["module"])
            try:
                self.tenant_client(tenant).send_message(
                    payment["user_id"],
                    "⚠️ O produto ficou sem estoque depois do pagamento.\n\n"
                    f"O valor de <b>{money(payment['amount'])}</b> foi "
                    "devolvido como saldo na sua carteira.")
            except TelegramError:
                pass
            return None
        db.x("UPDATE payments SET order_id=? WHERE id=?",
             (order_id, payment["id"]))
        return order_id

    def _my_orders(self, ctx, page=1, module=''):
        total = self.db.one(
            "SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND user_id=?",
            (ctx.tenant["id"], ctx.user_id))["c"]
        page, pages, offset = page_window(total, page)
        orders = self.db.q(
            "SELECT * FROM orders WHERE tenant_id=? AND user_id=? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (ctx.tenant["id"], ctx.user_id, PAGE_SIZE, offset))
        labels = {"pending": "⏳ pendente", "completed": "✅ concluído",
                  "canceled": "❌ cancelado"}
        lines = ["🧾 <b>Meus pedidos</b>"]
        for o in orders:
            entry = (f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                     f"{esc(o['title'])}\n\n"
                     f"Valor: {money(o['price'])}\n\n"
                     f"Status: {labels.get(o['status'], o['status'])}")
            if o["status"] == "completed" and o["delivery_text"]:
                try:
                    raw = self.db.decrypt(o["delivery_text"])
                    payload = json.loads(raw)
                    if not (isinstance(payload, dict) and payload.get("esim")):
                        raise ValueError
                    entry += "\n\n📲 <b>Seu eSIM</b>"
                    if payload.get("line"):
                        entry += (f"\n\n📞 Número da linha: "
                                  f"<code>{esc(payload['line'])}</code>")
                    if payload.get("iccid"):
                        entry += (f"\n\n🔢 ICCID: "
                                  f"<code>{esc(payload['iccid'])}</code>")
                    if payload.get("code"):
                        entry += ("\n\n🔑 Código de ativação:\n"
                                  f"<code>{esc(payload['code'])}</code>")
                    if payload.get("kind") == "qr":
                        entry += ("\n\n📷 O QR Code foi enviado nesta "
                                  "conversa na hora da compra.")
                except Exception:
                    try:
                        entry += ("\n\n🔐 Sua entrega:\n"
                                  f"<code>{esc(self.db.decrypt(o['delivery_text']))}</code>")
                    except Exception:
                        pass
            lines.append(entry)
        if not orders:
            lines.append("Você ainda não fez nenhum pedido.\n\n"
                         "Volte ao início e escolha um produto para começar!")
        rows = [[(f"🧾 Pedido #{o['id']}", f"t:order:{o['id']}")]
                for o in orders]
        rows += pagination_rows(page, pages, "t:orders")
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- carteira / depósito ---------------------------------------------------
    def _wallet(self, ctx):
        modules = tenant_modules(ctx.tenant)
        lines = ["💰 <b>Adicionar saldo</b>", "",
                 "Cada serviço tem a sua carteira separada. Escolha qual "
                 "saldo você quer abastecer:", ""]
        rows = []
        for module in modules:
            balance = self.db.balance(ctx.tenant["id"], ctx.user_id, module)
            lines.append(f"{WALLET_TITLE[module]}: <b>{money(balance)}</b>")
            rows.append([(f"➕ {WALLET_TITLE[module]}",
                          f"t:deposit:{module}")])
        lines += ["", "O saldo não expira. Na compra você também pode "
                  "pagar direto no Pix, sem depositar antes."]
        rows.append([("🎁 Resgatar brinde", "t:gift"),
                     ("🧾 Histórico", "t:history")])
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("\n".join(lines), rows)

    def _wallet_history(self, ctx, page=1):
        total = self.db.one(
            "SELECT COUNT(*) c FROM ledger WHERE tenant_id=? AND user_id=?",
            (ctx.tenant["id"], ctx.user_id))["c"]
        page, pages, offset = page_window(total, page)
        entries = self.db.q(
            "SELECT * FROM ledger WHERE tenant_id=? AND user_id=? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (ctx.tenant["id"], ctx.user_id, PAGE_SIZE, offset))
        lines = ["🧾 <b>Histórico da carteira</b>"]
        for e in entries:
            sign = "➕" if e["amount"] >= 0 else "➖"
            lines.append(f"{sign} <b>{money(abs(e['amount']))}</b>\n\n"
                         f"{esc(e['reason'] or 'Movimentação')} "
                         f"({WALLET_TITLE.get(e['module'] or 'store', '')})\n\n"
                         f"{(e['created_at'] or '')[:16].replace('T', ' ')}")
        if not entries:
            lines.append("Nenhuma movimentação ainda.")
        rows = pagination_rows(page, pages, "t:history")
        rows.append([("⬅️ Carteira", "t:wallet")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _redeem_gift(self, ctx, code):
        db, tenant = self.db, ctx.tenant
        gift = db.one("SELECT * FROM gift_codes WHERE tenant_id=? AND code=?",
                      (tenant["id"], code.strip().upper()))
        if gift and db.one("SELECT 1 FROM gift_redemptions WHERE "
                           "gift_id=? AND user_id=?",
                           (gift["id"], ctx.user_id)):
            return ctx.show("⚠️ Você já resgatou esse brinde.",
                            [[("⬅️ Carteira", "t:wallet")]])
        if not gift or gift["status"] != "available" \
                or gift["uses"] >= (gift["max_uses"] or 1):
            return ctx.show("⚠️ Código de brinde inválido ou já resgatado.",
                            [[("🎁 Tentar de novo", "t:gift")],
                             [("⬅️ Carteira", "t:wallet")]])
        cur = db.x("UPDATE gift_codes SET uses=uses+1, redeemed_by=?, "
                   "redeemed_at=?, status=CASE WHEN uses+1>=(max_uses) "
                   "THEN 'redeemed' ELSE status END WHERE id=? AND "
                   "status='available' AND uses<max_uses",
                   (ctx.user_id, now_iso(), gift["id"]))
        if cur.rowcount != 1:
            return ctx.show("⚠️ Esse brinde acabou de esgotar.")
        db.x("INSERT OR IGNORE INTO gift_redemptions(gift_id,tenant_id,"
             "user_id,created_at) VALUES(?,?,?,?)",
             (gift["id"], tenant["id"], ctx.user_id, now_iso()))
        db.credit(tenant["id"], ctx.user_id, gift["amount"],
                  "Brinde resgatado", f"GIFT{gift['id']}",
                  module=gift["module"] or "store")
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        balance = db.balance(tenant["id"], ctx.user_id)
        ctx.show(f"🎁 <b>Brinde resgatado!</b>\n\n"
                 f"Você ganhou <b>{money(gift['amount'])}</b> de saldo.\n\n"
                 f"Saldo atual: <b>{money(balance)}</b>",
                 [[("🏠 Início", "t:home")]])

    def _min_deposit(self, tenant_id):
        try:
            return max(100, int(self.db.tget(tenant_id, "min_deposit")
                                or 100))
        except ValueError:
            return 100

    def _deposit_start(self, ctx, module=''):
        if self.db.tget(ctx.tenant["id"], "pix_suspended") == "1":
            return ctx.show("⏸️ Novos Pix estão suspensos nesta loja no "
                            "momento. Seu saldo continua valendo.",
                            [[("💬 Suporte", "t:support")]])
        if not self.tenant_gateway_ready(ctx.tenant["id"]):
            return ctx.show("⚠️ Depósito Pix ainda não configurado nesta loja. "
                            "Fale com o suporte.", [[("💬 Suporte", "t:support")]])
        modules = tenant_modules(ctx.tenant)
        if module not in modules:
            module = modules[0] if modules else "store"
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id,
                            "deposit_amount", {"wallet_module": module})
        minimum = self._min_deposit(ctx.tenant["id"])
        ctx.show(f"💰 <b>Adicionar saldo — {WALLET_TITLE[module]}</b>\n\n"
                 "Quanto você quer depositar nesta carteira?\n\n"
                 "Envie só o valor.\n\n"
                 f"Valor mínimo: <b>{money(minimum)}</b>\n\n"
                 "Exemplos: <code>20</code> ou <code>29,90</code>")

    def _deposit_payer(self, ctx, data, payer_text):
        db, tenant = self.db, ctx.tenant
        gateway = self.tenant_gateway(tenant["id"])
        name = doc = email = ""
        if pix.needs_payer(gateway) == "name_doc":
            parts = [p.strip() for p in payer_text.split(";")]
            name = parts[0] if parts else ""
            doc = re.sub(r"\D", "", parts[1]) if len(parts) > 1 else ""
            if len(name) < 3 or len(doc) != 11:
                return ctx.show("Envie no formato: <code>Nome Completo;12345678901</code>")
        elif pix.needs_payer(gateway) == "email":
            email = payer_text.strip()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                return ctx.show("E-mail inválido. Envie um e-mail válido:")
        ref = new_ref("DEP")
        amount = data["amount"]
        desc = f"Deposito {tenant['sales_name'] or tenant['username']}"
        try:
            external, copy_paste = self.pix_create(
                gateway, self.tenant_creds(tenant["id"], gateway), ref, amount, desc,
                payer_name=name, payer_doc=doc, payer_email=email,
                webhook_url=self.pix_webhook_url(tenant["id"]))
        except pix.PixError as exc:
            return ctx.show(f"⚠️ {esc(exc)} Tente novamente em instantes.")
        cur = db.x("INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,ref,gateway,"
                   "external_id,amount,status,copy_paste,created_at,"
                   "wallet_module) "
                   "VALUES(?,NULL,?,'deposit',?,?,?,?, 'pending',?,?,?)",
                   (tenant["id"], ctx.user_id, ref, gateway, external, amount,
                    copy_paste, now_iso(),
                    data.get("wallet_module") or "store"))
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        png = qr_png(copy_paste)
        if png:
            try:
                ctx.client.send_photo_bytes(ctx.chat_id, png, "📷 QR Code do Pix")
            except TelegramError:
                pass
        ctx.send(f"💳 <b>Pix de {money(amount)}</b>\n\n"
                 "Copie o código abaixo e pague no aplicativo do seu banco:\n\n"
                 f"<code>{esc(copy_paste)}</code>\n\n"
                 "━━━━━━━━━━━━━━━\n\n"
                 "Após pagar, o saldo cai na sua carteira automaticamente.\n\n"
                 "Se quiser, toque em <b>Já paguei, verificar</b> para "
                 "confirmar na hora.",
                 [[("✅ Já paguei, verificar", f"t:checkdep:{cur.lastrowid}")],
                  [("💰 Carteira", "t:wallet")]])

    def _check_deposit(self, ctx, payment_id):
        payment = self.db.one("SELECT * FROM payments WHERE id=? AND tenant_id=?",
                              (payment_id, ctx.tenant["id"]))
        if not payment:
            return ctx.show("Depósito não encontrado.")
        if payment["status"] == "paid" or self.settle_payment(payment):
            balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
            return ctx.show(f"✅ Depósito confirmado! Saldo: <b>{money(balance)}</b>",
                            [[("🏠 Início", "t:home")]])
        ctx.show("⏳ Pagamento ainda não identificado. Aguarde alguns segundos e verifique de novo.",
                 [[("✅ Verificar de novo", f"t:checkdep:{payment_id}")]])

    # --- suporte / tickets -------------------------------------------------------
    def _support(self, ctx):
        tenant = ctx.tenant
        open_count = self.db.one(
            "SELECT COUNT(*) c FROM tickets WHERE tenant_id=? AND user_id=? "
            "AND status='open'", (tenant["id"], ctx.user_id))["c"]
        rows = []
        if tenant["support_username"]:
            rows.append([(f"💬 @{tenant['support_username']}",
                          f"url:https://t.me/{tenant['support_username']}")])
        rows.append([("🎫 Abrir ticket", "t:ticket:new")])
        rows.append([(f"📂 Meus tickets ({open_count} abertos)",
                      "t:mytickets")])
        rows.append([("📖 Instruções", "t:ticketinstructions")])
        rows.append([("🏠 Menu", "t:home"), ("⬅️ Voltar", "t:home")])
        banner = self.db.tget(tenant["id"], "ticket_banner")
        text = ("🎧 <b>Central de Atendimento</b>\n\n"
                 "Precisa de ajuda com um pedido ou pagamento?\n\n"
                 "Fale com a loja pelo username de suporte ou abra um "
                 "ticket aqui mesmo no bot.\n\n"
                 "A conversa do ticket fica salva e você pode continuar "
                 "respondendo por ela.")
        if banner:
            try:
                from painel.telegram import kb as _kb
                if banner.startswith("anim:"):
                    ctx.client.send_animation_id(
                        ctx.chat_id, banner[5:], text, _kb(rows))
                elif banner.startswith("video:"):
                    ctx.client.send_video_id(ctx.chat_id, banner[6:],
                                             text, _kb(rows))
                else:
                    ctx.client.send_photo_id(ctx.chat_id, banner, text,
                                             _kb(rows))
                return
            except (TelegramError, AttributeError):
                pass
        ctx.show(text, rows)

    def _my_tickets(self, ctx, page=1):
        tenant = ctx.tenant
        total = self.db.one(
            "SELECT COUNT(*) c FROM tickets WHERE tenant_id=? AND user_id=?",
            (tenant["id"], ctx.user_id))["c"]
        page, pages, offset = page_window(total, page)
        tickets = self.db.q(
            "SELECT * FROM tickets WHERE tenant_id=? AND user_id=? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (tenant["id"], ctx.user_id, PAGE_SIZE, offset))
        lines, rows = ["🎫 <b>Meus tickets</b>"], []
        for t in tickets:
            last = self.db.one(
                "SELECT text FROM ticket_messages WHERE ticket_id=? "
                "ORDER BY id DESC", (t["id"],))
            lines.append(
                f"🎫 <b>Ticket #{t['id']}</b> — "
                f"{'🟢 aberto' if t['status'] == 'open' else '⚪ fechado'}"
                f"\n\n{esc((last['text'] if last else '')[:120])}")
            rows.append([(f"💬 Ticket #{t['id']}",
                          f"t:ticketview:{t['id']}")])
        if not tickets:
            lines.append("Você ainda não abriu nenhum ticket.")
        rows += pagination_rows(page, pages, "t:mytickets")
        rows.append([("🎫 Abrir ticket", "t:ticket:new")])
        rows.append([("⬅️ Suporte", "t:support")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _ticket_view(self, ctx, ticket_id):
        tenant = ctx.tenant
        ticket = self.db.one(
            "SELECT * FROM tickets WHERE id=? AND tenant_id=? AND user_id=?",
            (ticket_id, tenant["id"], ctx.user_id))
        if not ticket:
            return ctx.show("Ticket não encontrado.")
        messages = self.db.q(
            "SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id",
            (ticket_id,))
        lines = [f"🎫 <b>Ticket #{ticket_id}</b> — "
                 f"{'🟢 aberto' if ticket['status'] == 'open' else '⚪ fechado'}"]
        for m in messages[-20:]:
            who = "🙋 Você" if m["sender_id"] == ctx.user_id else "🏪 Loja"
            lines.append(f"{who}:\n{esc(m['text'])}")
        rows = []
        if ticket["status"] == "open":
            rows.append([("💬 Responder", f"t:ticketreply:{ticket_id}")])
        rows.append([("⬅️ Meus tickets", "t:mytickets")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _tenant_text(self, ctx, state, data):
        db, tenant = self.db, ctx.tenant
        if ctx.user_id == tenant["owner_id"] and state.startswith("adm2_"):
            return self._adm2_text(ctx, state, data)
        if ctx.user_id == tenant["owner_id"] and state.startswith("adm_"):
            return self._tenant_admin_text(ctx, state, data)
        if state == "await_info":
            info = ctx.text.strip()[:120]
            if len(info) < 2:
                return ctx.show("Dados inválidos. Envie novamente:")
            p = self._product(ctx, data["product_id"])
            return self._buy_confirm_screen(ctx, p, info)
        if state == "esim_ddd":
            ddd = re.sub(r"\D", "", ctx.text)
            if len(ddd) != 2:
                return ctx.show("Digite só o DDD com 2 dígitos. "
                                "Exemplo: <code>11</code>")
            p = self._product(ctx, data.get("product_id"))
            if not p:
                return self._tenant_home(ctx)
            data["phone"] = f"DDD {ddd}"
            db.set_session("tenant", tenant["id"], ctx.user_id,
                           "confirm_buy", data)
            ctx.data = data
            return self._buy_confirm_screen(ctx, p, data["phone"])
        if state == "await_phone":
            phone = clean_phone(ctx.text)
            if not phone:
                return ctx.show("Número inválido. Envie com DDD, ex.: 11999998888")
            if db.one("SELECT 1 FROM blocked_numbers WHERE tenant_id=? "
                      "AND phone=? AND (expires_at IS NULL OR "
                      "expires_at>datetime('now'))",
                      (tenant["id"], phone)):
                db.clear_session("tenant", tenant["id"], ctx.user_id)
                return ctx.show(
                    "🚫 Este número está bloqueado para recargas nesta "
                    "loja. Fale com o suporte se precisar.",
                    [[("💬 Suporte", "t:support")],
                     [("⬅️ Voltar", "t:home")]])
            p = self._product(ctx, data["product_id"])
            return self._buy_confirm_screen(ctx, p, phone)
        if state == "deposit_amount":
            amount = parse_money(ctx.text)
            minimum = self._min_deposit(tenant["id"])
            if amount and amount > 100000:
                return ctx.show("Valor máximo por depósito: "
                                "<b>R$ 1.000,00</b>. Envie outro valor:")
            recent = db.one(
                "SELECT id FROM payments WHERE tenant_id=? AND user_id=? "
                "AND purpose='deposit' AND status='pending' AND "
                "created_at>=datetime('now','-1 minute')",
                (tenant["id"], ctx.user_id))
            if recent:
                return ctx.show("⏳ Você já tem um Pix de depósito "
                                "pendente. Pague ele ou aguarde 1 minuto "
                                "para gerar outro.")
            if not amount or amount < minimum:
                return ctx.show(
                    f"Valor inválido (mínimo {money(minimum)}). "
                    "Envie ex.: 20")
            data = {"amount": amount,
                    "wallet_module": data.get("wallet_module") or "store"}
            gateway = self.tenant_gateway(tenant["id"])
            if pix.needs_payer(gateway) == "none":
                return self._deposit_payer(ctx, data, "")
            db.set_session("tenant", tenant["id"], ctx.user_id, "deposit_payer", data)
            if pix.needs_payer(gateway) == "name_doc":
                return ctx.show("💳 Para gerar o Pix, envie o seu "
                                "<b>nome completo e CPF</b> neste formato:\n\n"
                                "<code>Maria Silva;12345678901</code>")
            return ctx.show("💳 Para gerar o Pix, envie o seu <b>e-mail</b>:")
        if state == "deposit_payer":
            return self._deposit_payer(ctx, data, ctx.text)
        if state == "purchase_payer":
            return self._purchase_payer(ctx, data, ctx.text)
        if state == "coupon_code":
            p = self._product(ctx, data.get("product_id"))
            if not p:
                db.clear_session("tenant", tenant["id"], ctx.user_id)
                return self._tenant_home(ctx)
            coupon, discount = self._coupon_discount(
                tenant["id"], ctx.text, self.effective_price(p))
            if not coupon:
                return ctx.show(
                    "⚠️ Cupom inválido ou esgotado. Envie outro código ou "
                    "volte para confirmar sem cupom.",
                    [[("🛒 Voltar à compra", f"t:buy:{p['id']}")]])
            return self._buy_confirm_screen(
                ctx, p, data.get("phone", ""), coupon["code"])
        if state == "gift_code":
            return self._redeem_gift(ctx, ctx.text)
        if state == "search_product":
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            return self._search_products(ctx, ctx.text)
        if state == "ticket_reply":
            ticket = db.one(
                "SELECT * FROM tickets WHERE id=? AND tenant_id=? "
                "AND user_id=? AND status='open'",
                (data["ticket_id"], tenant["id"], ctx.user_id))
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            if not ticket:
                return ctx.show("Esse ticket não está mais aberto.")
            db.x("INSERT INTO ticket_messages(ticket_id,sender_id,text,"
                 "created_at) VALUES(?,?,?,?)",
                 (ticket["id"], ctx.user_id, ctx.text[:2000], now_iso()))
            try:
                self.tenant_client(tenant).send_message(
                    tenant["owner_id"],
                    f"🎫 <b>Resposta no ticket #{ticket['id']}</b>\n\n"
                    f"Cliente: {ctx.user_id}\n\n{esc(ctx.text[:500])}\n\n"
                    "Responda no seu painel, em <b>Tickets</b>.")
            except TelegramError:
                pass
            return ctx.show(f"💬 Mensagem enviada no ticket #{ticket['id']}.",
                            [[("🎫 Ver ticket",
                               f"t:ticketview:{ticket['id']}")],
                             [("🏠 Início", "t:home")]])
        if state == "ticket_msg":
            cur = db.x("INSERT INTO tickets(tenant_id,user_id,status,"
                       "created_at,subject) VALUES(?,?,'open',?,?)",
                       (tenant["id"], ctx.user_id, now_iso(),
                        data.get("subject", "")))
            ticket_id = cur.lastrowid
            db.x("INSERT INTO ticket_messages(ticket_id,sender_id,text,created_at) VALUES(?,?,?,?)",
                 (ticket_id, ctx.user_id, ctx.text[:2000], now_iso()))
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            try:
                self.tenant_client(tenant).send_message(
                    tenant["owner_id"],
                    f"🎫 <b>Novo ticket #{ticket_id}</b>\n\n"
                    f"Cliente: {ctx.user_id}\n\n{esc(ctx.text[:500])}\n\n"
                    "Responda no seu painel, em <b>Tickets</b>.")
            except TelegramError:
                pass
            self.notify_tenant_channel(
                tenant, f"🎫 <b>Novo ticket #{ticket_id}</b>\n\n"
                        f"Cliente: {ctx.user_id}\n\n{esc(ctx.text[:300])}")
            group = db.tget(tenant["id"], "support_group")
            if group:
                try:
                    self.tenant_client(tenant).send_message(
                        group, f"🎫 <b>Novo ticket #{ticket_id}</b>\n\n"
                               f"Cliente: {ctx.user_id}\n\n"
                               f"{esc(ctx.text[:300])}")
                except TelegramError:
                    pass
            return ctx.show(f"🎫 Ticket #{ticket_id} aberto! A loja responde por aqui.",
                            [[("🏠 Início", "t:home")]])
        return self._tenant_home(ctx)


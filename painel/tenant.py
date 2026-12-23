"""Bot do cliente (tenant): loja/recarga/gigas/SIM, carteira, tickets, /admin do dono."""
import re

from . import pix
from .catalog import MODULES, OPERATORS
from .common import clean_phone, esc, fmt_phone, money, new_ref, now_iso, qr_png
from .db import parse_money
from .telegram import TelegramError

MODULE_ICON = {"store": "🛍️", "recarga": "📱", "gigas": "🌐", "sim": "📲"}
MODULE_TITLE = {"store": "🛍️ Loja", "recarga": "📱 Recargas de crédito",
                "gigas": "🌐 Gigas de internet", "sim": "📲 SIM / Números virtuais"}


class TenantMixin:
    # --- configuração do tenant ------------------------------------------
    def tenant_gateway(self, tenant_id):
        return self.db.tget(tenant_id, "gateway") or ""

    def tenant_creds(self, tenant_id, gateway):
        creds = {}
        for field in pix.GATEWAYS[gateway][1]:
            v = self.db.tget(tenant_id, f"pix:{gateway}:{field}")
            creds[field] = self.db.decrypt(v) if v else ""
        return creds

    def tenant_gateway_ready(self, tenant_id):
        g = self.tenant_gateway(tenant_id)
        return bool(g and g in pix.GATEWAYS and all(self.tenant_creds(tenant_id, g).values()))

    # --- entrada -----------------------------------------------------------
    def handle_tenant(self, ctx):
        db, tenant = self.db, ctx.tenant
        db.touch_user(ctx.user_id, ctx.username, ctx.first_name)
        if ctx.callback_id:
            ctx.client.answer_callback(ctx.callback_id)
        owner = ctx.user_id == tenant["owner_id"]
        owner_row = db.user(tenant["owner_id"])
        if tenant["status"] in ("revoked", "deleted") or tenant["banned"] \
                or (owner_row and owner_row["banned"]):
            return ctx.show("🚫 Este bot está indisponível no momento.")
        if tenant["status"] == "suspended":
            return ctx.show("⏸️ Este bot está temporariamente suspenso.")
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
        state, data = db.session("tenant", tenant["id"], ctx.user_id)
        ctx.data = data
        cb, text = ctx.callback, ctx.text
        if owner and (cb.startswith("adm:") or text.startswith("/admin")):
            return self._tenant_admin(ctx, state, data)
        if cb == "t:home" or text.startswith("/start"):
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            return self._tenant_home(ctx)
        if cb.startswith("t:mod:"):
            return self._module_categories(ctx, cb.split(":")[2])
        if cb.startswith("t:cat:"):
            _, _, module, cat = cb.split(":", 3)
            return self._category_products(ctx, module, cat)
        if cb.startswith("t:prod:"):
            return self._product_detail(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:buy:"):
            return self._buy_start(ctx, int(cb.split(":")[2]))
        if cb.startswith("t:confirm:"):
            return self._buy_confirm(ctx, int(cb.split(":")[2]))
        if cb == "t:wallet":
            return self._wallet(ctx)
        if cb == "t:deposit":
            return self._deposit_start(ctx)
        if cb.startswith("t:checkdep:"):
            return self._check_deposit(ctx, int(cb.split(":")[2]))
        if cb == "t:orders":
            return self._my_orders(ctx)
        if cb == "t:support":
            return self._support(ctx)
        if cb == "t:ticket:new":
            db.set_session("tenant", tenant["id"], ctx.user_id, "ticket_msg", {})
            return ctx.show("🎫 Descreva seu problema ou dúvida em uma mensagem:")
        if state and text:
            return self._tenant_text(ctx, state, data)
        return self._tenant_home(ctx)

    def _trial_banner(self, tenant):
        """Aviso de teste grátis (só para o dono)."""
        expires = self.trial_expires_at(tenant)
        remaining = max(1, round((expires - self.now()).total_seconds() / 60))
        return (f"🎁 <b>Teste grátis ativo até às {self.fmt_brt(expires)}</b> "
                f"(faltam ~{remaining} min) — acesso total: venda, personalize, "
                f"use o /admin. Depois o bot trava até pagar a taxa única de "
                f"<b>{money(self.fee_cents())}</b> (permanente, nunca mais paga) "
                "no bot principal.\n\n")

    def _tenant_home(self, ctx):
        tenant = ctx.tenant
        modules = tenant["modules"].split(",")
        in_trial = self.in_trial(tenant)
        rows = [[(MODULE_TITLE[m], f"t:mod:{m}")] for m in modules]
        rows.append([("💰 Carteira", "t:wallet"), ("🧾 Meus pedidos", "t:orders")])
        rows.append([("💬 Suporte", "t:support")])
        if ctx.user_id == tenant["owner_id"]:
            rows.append([("👑 ADM da loja", "adm:home")])
        name = tenant["sales_name"] or tenant["username"]
        welcome = self.db.tget(tenant["id"], "welcome") or \
            "Escolha uma opção abaixo e aproveite! 🛍️"
        text = f"👋 <b>{esc(name)}</b>\n\n{esc(welcome)}"
        if in_trial and ctx.user_id == tenant["owner_id"]:
            text = self._trial_banner(tenant) + text
        if tenant["welcome_image"] and ctx.text.startswith("/start"):
            try:
                ctx.client.send_photo_id(ctx.chat_id, tenant["welcome_image"], text,
                                         __import__("painel.telegram", fromlist=["kb"]).kb(rows))
                return
            except TelegramError:
                pass
        ctx.show(text, rows)

    # --- catálogo / compra ---------------------------------------------------
    def _module_categories(self, ctx, module):
        tenant = ctx.tenant
        if module not in tenant["modules"].split(","):
            return self._tenant_home(ctx)
        cats = self.db.q("SELECT DISTINCT category FROM products WHERE tenant_id=? AND module=? "
                         "AND active=1 ORDER BY category", (tenant["id"], module))
        rows = [[(c["category"] or "Produtos", f"t:cat:{module}:{c['category']}")] for c in cats]
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show(f"{MODULE_TITLE[module]}\n\nEscolha uma categoria/operadora:", rows)

    def _category_products(self, ctx, module, category):
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND module=? AND category=? AND active=1 "
            "ORDER BY price", (ctx.tenant["id"], module, category))
        rows = []
        for p in products:
            stock = ""
            if p["delivery"] == "auto":
                n = self.db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
                                "AND status='available'", (ctx.tenant["id"], p["id"]))["c"]
                stock = f" • estoque {n}"
            rows.append([(f"{p['name']} — {money(p['price'])}{stock}", f"t:prod:{p['id']}")])
        rows.append([("⬅️ Voltar", f"t:mod:{module}")])
        ctx.show(f"{MODULE_ICON.get(module, '')} <b>{esc(category)}</b>\n\nEscolha um produto:"
                 if products else "Nenhum produto disponível aqui ainda.", rows)

    def _product(self, ctx, product_id):
        return self.db.one("SELECT * FROM products WHERE id=? AND tenant_id=?",
                           (product_id, ctx.tenant["id"]))

    def _product_detail(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p or not p["active"]:
            return ctx.show("Produto indisponível.")
        extra = ""
        if p["operator"]:
            extra += f"\nOperadora: {esc(p['operator'])}"
        if p["validity"]:
            extra += f"\nValidade: {esc(p['validity'])}"
        if p["module"] == "recarga" and p["recharge_amount"]:
            extra += f"\nCrédito: {money(p['recharge_amount'])}"
        extra += "\nEntrega: " + ("automática ⚡" if p["delivery"] == "auto" else "manual 👤")
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        ctx.show(f"{MODULE_ICON.get(p['module'], '')} <b>{esc(p['name'])}</b>\n"
                 f"{esc(p['description'])}\n\n💰 Preço: <b>{money(p['price'])}</b>{extra}\n"
                 f"👛 Seu saldo: {money(balance)}",
                 [[("🛒 Comprar com saldo", f"t:buy:{p['id']}")],
                  [("💰 Depositar Pix", "t:deposit")],
                  [("⬅️ Voltar", f"t:cat:{p['module']}:{p['category']}")]])

    def _buy_start(self, ctx, product_id):
        p = self._product(ctx, product_id)
        if not p:
            return ctx.show("Produto indisponível.")
        if p["module"] in ("recarga", "gigas"):
            self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "await_phone",
                                {"product_id": product_id})
            return ctx.show(f"📱 Informe o número com DDD que vai receber "
                            f"<b>{esc(p['name'])}</b> (ex.: 11999998888):")
        return self._buy_confirm_screen(ctx, p, "")

    def _buy_confirm_screen(self, ctx, p, phone):
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        text = (f"🛒 <b>Confirmar compra</b>\n\n{esc(p['name'])}\n"
                f"💰 Valor: <b>{money(p['price'])}</b>\n👛 Saldo: {money(balance)}")
        if phone:
            text += f"\n📱 Número: {fmt_phone(phone)}"
        if balance < p["price"]:
            return ctx.show(text + "\n\n⚠️ Saldo insuficiente. Deposite via Pix primeiro.",
                            [[("💰 Depositar Pix", "t:deposit")], [("⬅️ Voltar", "t:home")]])
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "confirm_buy",
                            {"product_id": p["id"], "phone": phone})
        ctx.show(text, [[("✅ Confirmar e pagar com saldo", f"t:confirm:{p['id']}")],
                        [("❌ Cancelar", "t:home")]])

    def _buy_confirm(self, ctx, product_id):
        db, tenant = self.db, ctx.tenant
        p = self._product(ctx, product_id)
        if not p or not p["active"]:
            return ctx.show("Produto indisponível.")
        phone = ctx.data.get("phone", "")
        if p["module"] in ("recarga", "gigas") and not phone:
            return self._buy_start(ctx, product_id)
        # reserva estoque antes de debitar (entrega automática)
        stock_row = None
        if p["delivery"] == "auto":
            stock_row = db.one("SELECT * FROM stock WHERE tenant_id=? AND product_id=? "
                               "AND status='available' ORDER BY id LIMIT 1",
                               (tenant["id"], p["id"]))
            if not stock_row:
                return ctx.show("⚠️ Sem estoque no momento. Tente mais tarde ou fale "
                                "com o suporte.", [[("⬅️ Voltar", "t:home")]])
        ref = new_ref("ORD")
        if not db.debit(tenant["id"], ctx.user_id, p["price"], f"Compra {p['name']}", ref):
            return ctx.show("⚠️ Saldo insuficiente.", [[("💰 Depositar Pix", "t:deposit")]])
        status = "completed" if p["delivery"] == "auto" else "pending"
        cur = db.x("INSERT INTO orders(tenant_id,user_id,product_id,module,title,price,status,"
                   "phone,created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (tenant["id"], ctx.user_id, p["id"], p["module"], p["name"], p["price"],
                    status, phone, now_iso(), now_iso() if status == "completed" else None))
        order_id = cur.lastrowid
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        if stock_row:
            claimed = db.x("UPDATE stock SET status='sold', order_id=? WHERE id=? AND status='available'",
                           (order_id, stock_row["id"]))
            if claimed.rowcount != 1:  # corrida: devolve o saldo
                db.credit(tenant["id"], ctx.user_id, p["price"], "Estorno sem estoque",
                          ref + "R")
                db.x("UPDATE orders SET status='canceled' WHERE id=?", (order_id,))
                return ctx.show("⚠️ O estoque acabou de acabar. Seu saldo foi devolvido.")
            content = db.decrypt(stock_row["content_enc"])
            db.x("UPDATE orders SET delivery_text=? WHERE id=?", (db.encrypt(content), order_id))
            return ctx.show(f"🎉 <b>Compra concluída!</b> Pedido #{order_id}\n\n"
                            f"{esc(p['name'])}\n\n🔐 Sua entrega:\n<code>{esc(content)}</code>",
                            [[("🧾 Meus pedidos", "t:orders")], [("🏠 Início", "t:home")]])
        # entrega manual: avisa o dono
        try:
            self.tenant_client(tenant).send_message(
                tenant["owner_id"],
                f"🛎️ <b>Novo pedido #{order_id}</b>\n{esc(p['name'])} — {money(p['price'])}\n"
                + (f"📱 Número: {fmt_phone(phone)}\n" if phone else "")
                + f"Cliente: {ctx.user_id}\nConclua ou cancele no /admin → Pedidos.")
        except TelegramError:
            pass
        ctx.show(f"✅ <b>Pedido #{order_id} recebido!</b>\n\n{esc(p['name'])} — {money(p['price'])}\n"
                 + (f"📱 Número: {fmt_phone(phone)}\n" if phone else "")
                 + "⏳ Aguardando processamento. Você será avisado aqui quando concluir.",
                 [[("🧾 Meus pedidos", "t:orders")], [("🏠 Início", "t:home")]])

    def _my_orders(self, ctx):
        orders = self.db.q("SELECT * FROM orders WHERE tenant_id=? AND user_id=? "
                           "ORDER BY id DESC LIMIT 15", (ctx.tenant["id"], ctx.user_id))
        labels = {"pending": "⏳ pendente", "completed": "✅ concluído", "canceled": "❌ cancelado"}
        lines = ["🧾 <b>Meus pedidos</b>\n"]
        for o in orders:
            lines.append(f"#{o['id']} {esc(o['title'])} — {money(o['price'])} • "
                         f"{labels.get(o['status'], o['status'])}")
            if o["status"] == "completed" and o["delivery_text"]:
                try:
                    lines.append(f"🔐 <code>{esc(self.db.decrypt(o['delivery_text']))}</code>")
                except Exception:
                    pass
        if not orders:
            lines.append("Nenhum pedido ainda.")
        ctx.show("\n".join(lines), [[("⬅️ Voltar", "t:home")]])

    # --- carteira / depósito ---------------------------------------------------
    def _wallet(self, ctx):
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        ctx.show(f"💰 <b>Carteira</b>\n\nSaldo: <b>{money(balance)}</b>\n"
                 "O saldo não expira e é usado nas compras desta loja.",
                 [[("➕ Depositar via Pix", "t:deposit")], [("⬅️ Voltar", "t:home")]])

    def _deposit_start(self, ctx):
        if not self.tenant_gateway_ready(ctx.tenant["id"]):
            return ctx.show("⚠️ Depósito Pix ainda não configurado nesta loja. "
                            "Fale com o suporte.", [[("💬 Suporte", "t:support")]])
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "deposit_amount", {})
        ctx.show("💰 Quanto você quer depositar? Envie o valor (ex.: 20 ou 29,90):")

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
                webhook_url=self.public_url + "/pix/webhook" if self.public_url else "")
        except pix.PixError as exc:
            return ctx.show(f"⚠️ {esc(exc)} Tente novamente em instantes.")
        cur = db.x("INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,ref,gateway,"
                   "external_id,amount,status,copy_paste,created_at) "
                   "VALUES(?,NULL,?,'deposit',?,?,?,?, 'pending',?,?)",
                   (tenant["id"], ctx.user_id, ref, gateway, external, amount,
                    copy_paste, now_iso()))
        db.clear_session("tenant", tenant["id"], ctx.user_id)
        png = qr_png(copy_paste)
        if png:
            try:
                ctx.client.send_photo_bytes(ctx.chat_id, png, "📷 QR Code do Pix")
            except TelegramError:
                pass
        ctx.send(f"💳 <b>Pix de {money(amount)}</b>\n\nCopia e cola:\n"
                 f"<code>{esc(copy_paste)}</code>\n\nApós pagar, o saldo cai automaticamente. "
                 "Você também pode verificar:",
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
        rows = [[("🎫 Abrir ticket", "t:ticket:new")]]
        if tenant["support_username"]:
            rows.insert(0, [(f"💬 @{tenant['support_username']}",
                             f"url:https://t.me/{tenant['support_username']}")])
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("💬 <b>Suporte</b>\n\nFale com a loja pelo username ou abra um ticket aqui "
                 "mesmo no bot.", rows)

    def _tenant_text(self, ctx, state, data):
        db, tenant = self.db, ctx.tenant
        if ctx.user_id == tenant["owner_id"] and state.startswith("adm_"):
            return self._tenant_admin_text(ctx, state, data)
        if state == "await_phone":
            phone = clean_phone(ctx.text)
            if not phone:
                return ctx.show("Número inválido. Envie com DDD, ex.: 11999998888")
            p = self._product(ctx, data["product_id"])
            return self._buy_confirm_screen(ctx, p, phone)
        if state == "deposit_amount":
            amount = parse_money(ctx.text)
            if not amount or amount < 100:
                return ctx.show("Valor inválido (mínimo R$ 1,00). Envie ex.: 20")
            data = {"amount": amount}
            gateway = self.tenant_gateway(tenant["id"])
            if pix.needs_payer(gateway) == "none":
                return self._deposit_payer(ctx, data, "")
            db.set_session("tenant", tenant["id"], ctx.user_id, "deposit_payer", data)
            if pix.needs_payer(gateway) == "name_doc":
                return ctx.show("Envie seu <b>nome completo e CPF</b> assim:\n"
                                "<code>Maria Silva;12345678901</code>")
            return ctx.show("Envie seu <b>e-mail</b>:")
        if state == "deposit_payer":
            return self._deposit_payer(ctx, data, ctx.text)
        if state == "ticket_msg":
            cur = db.x("INSERT INTO tickets(tenant_id,user_id,status,created_at) VALUES(?,?,'open',?)",
                       (tenant["id"], ctx.user_id, now_iso()))
            ticket_id = cur.lastrowid
            db.x("INSERT INTO ticket_messages(ticket_id,sender_id,text,created_at) VALUES(?,?,?,?)",
                 (ticket_id, ctx.user_id, ctx.text[:2000], now_iso()))
            db.clear_session("tenant", tenant["id"], ctx.user_id)
            try:
                self.tenant_client(tenant).send_message(
                    tenant["owner_id"],
                    f"🎫 <b>Novo ticket #{ticket_id}</b> de {ctx.user_id}:\n{esc(ctx.text[:500])}\n"
                    "Responda no /admin → Tickets.")
            except TelegramError:
                pass
            return ctx.show(f"🎫 Ticket #{ticket_id} aberto! A loja responde por aqui.",
                            [[("🏠 Início", "t:home")]])
        return self._tenant_home(ctx)

    # --- ADM do dono ---------------------------------------------------------------
    def _tenant_admin(self, ctx, state, data):
        db, tenant, cb = self.db, ctx.tenant, ctx.callback
        tid = tenant["id"]
        if cb in ("adm:home", "") or ctx.text.startswith("/admin"):
            db.clear_session("tenant", tid, ctx.user_id)
            pending = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND status='pending'",
                             (tid,))["c"]
            tickets = db.one("SELECT COUNT(*) c FROM tickets WHERE tenant_id=? AND status='open'",
                             (tid,))["c"]
            revenue = db.one("SELECT COALESCE(SUM(price),0) s FROM orders WHERE tenant_id=? "
                             "AND status='completed'", (tid,))["s"]
            gateway = self.tenant_gateway(tid)
            return ctx.show(
                (self._trial_banner(tenant) if self.in_trial(tenant) else "")
                + f"👑 <b>ADM — {esc(tenant['sales_name'] or tenant['username'])}</b>\n\n"
                f"🛎️ Pedidos pendentes: {pending} • 🎫 Tickets abertos: {tickets}\n"
                f"💰 Vendas concluídas: {money(revenue)}\n"
                f"🏦 Pix: {esc(pix.GATEWAYS[gateway][0] if gateway in pix.GATEWAYS else 'não configurado')}",
                [[("🛎️ Pedidos pendentes", "adm:orders"), ("🎫 Tickets", "adm:tickets")],
                 [("📦 Produtos", "adm:products"), ("➕ Novo produto", "adm:newproduct")],
                 [("🏦 Configurar Pix", "adm:gateway"), ("💬 Suporte @username", "adm:support")],
                 [("✏️ Texto de boas-vindas", "adm:welcome")],
                 [("🏠 Ver loja", "t:home")]])
        if cb == "adm:orders":
            orders = db.q("SELECT * FROM orders WHERE tenant_id=? AND status='pending' "
                          "ORDER BY id LIMIT 20", (tid,))
            lines, rows = ["🛎️ <b>Pedidos pendentes</b>\n"], []
            for o in orders:
                lines.append(f"#{o['id']} {esc(o['title'])} — {money(o['price'])} • cliente "
                             f"{o['user_id']}" + (f" • 📱 {fmt_phone(o['phone'])}" if o["phone"] else ""))
                rows.append([(f"✅ Concluir #{o['id']}", f"adm:done:{o['id']}"),
                             (f"❌ Cancelar #{o['id']}", f"adm:cancel:{o['id']}")])
            if not orders:
                lines.append("Nenhum pedido pendente. 🎉")
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("\n".join(lines), rows)
        if cb.startswith("adm:done:"):
            order_id = int(cb.split(":")[2])
            order = db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?", (order_id, tid))
            if not order or order["status"] != "pending":
                return ctx.show("Pedido não está mais pendente.")
            if order["module"] in ("store", "sim"):
                db.set_session("tenant", tid, ctx.user_id, "adm_delivery", {"order_id": order_id})
                return ctx.show(f"Envie o texto de entrega do pedido #{order_id} "
                                "(login, número, código...) ou envie <b>-</b> para concluir "
                                "sem texto:")
            return self._finish_order(ctx, order, "")
        if cb.startswith("adm:cancel:"):
            order_id = int(cb.split(":")[2])
            order = db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?", (order_id, tid))
            if not order or order["status"] != "pending":
                return ctx.show("Pedido não está mais pendente.")
            cur = db.x("UPDATE orders SET status='canceled', finished_at=? WHERE id=? AND status='pending'",
                       (now_iso(), order_id))
            if cur.rowcount == 1:
                db.credit(tid, order["user_id"], order["price"], f"Estorno pedido #{order_id}",
                          f"REFUND{order_id}")
                try:
                    ctx.client.send_message(order["user_id"],
                                            f"❌ Pedido #{order_id} cancelado. "
                                            f"{money(order['price'])} voltou para sua carteira.")
                except TelegramError:
                    pass
            return ctx.show(f"❌ Pedido #{order_id} cancelado e valor devolvido à carteira "
                            "do cliente.", [[("⬅️ ADM", "adm:home")]])
        if cb == "adm:products":
            products = db.q("SELECT * FROM products WHERE tenant_id=? ORDER BY module,category,price "
                            "LIMIT 40", (tid,))
            lines, rows = ["📦 <b>Produtos</b>\n"], []
            for p in products:
                stock = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
                               "AND status='available'", (tid, p["id"]))["c"]
                lines.append(f"#{p['id']} {MODULE_ICON.get(p['module'], '')} {esc(p['name'])} — "
                             f"{money(p['price'])} • {p['delivery']}"
                             + (f" • estoque {stock}" if p["delivery"] == "auto" else "")
                             + ("" if p["active"] else " • ⛔ inativo"))
                rows.append([(f"⚙️ #{p['id']}", f"adm:prod:{p['id']}")])
            rows.append([("➕ Novo produto", "adm:newproduct")])
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("\n".join(lines), rows)
        if cb.startswith("adm:prod:"):
            p = self._product(ctx, int(cb.split(":")[2]))
            if not p:
                return ctx.show("Produto não encontrado.")
            return ctx.show(
                f"📦 <b>{esc(p['name'])}</b> (#{p['id']})\n{esc(p['description'])}\n"
                f"Módulo: {p['module']} • Categoria: {esc(p['category'])} • "
                f"Preço: {money(p['price'])} • Entrega: {p['delivery']}"
                + (f" • Operadora: {esc(p['operator'])}" if p["operator"] else "")
                + (f" • Validade: {esc(p['validity'])}" if p["validity"] else ""),
                [[("💲 Editar preço", f"adm:price:{p['id']}"),
                  ("📥 Adicionar estoque", f"adm:stock:{p['id']}")],
                 [("⛔ Desativar" if p["active"] else "✅ Ativar", f"adm:toggle:{p['id']}"),
                  ("🗑️ Excluir", f"adm:del:{p['id']}")],
                 [("⬅️ Produtos", "adm:products")]])
        if cb.startswith("adm:price:"):
            db.set_session("tenant", tid, ctx.user_id, "adm_price",
                           {"product_id": int(cb.split(":")[2])})
            return ctx.show("Envie o novo preço (ex.: 14,90):")
        if cb.startswith("adm:stock:"):
            db.set_session("tenant", tid, ctx.user_id, "adm_stock",
                           {"product_id": int(cb.split(":")[2])})
            return ctx.show("📥 Envie o estoque: <b>uma entrega por linha</b> "
                            "(login:senha, código, número...). Pode colar várias linhas de uma vez.")
        if cb.startswith("adm:toggle:"):
            pid = int(cb.split(":")[2])
            db.x("UPDATE products SET active=1-active WHERE id=? AND tenant_id=?", (pid, tid))
            return self._tenant_admin(ctx, "", {})
        if cb.startswith("adm:del:"):
            pid = int(cb.split(":")[2])
            db.x("DELETE FROM stock WHERE tenant_id=? AND product_id=?", (tid, pid))
            db.x("DELETE FROM products WHERE id=? AND tenant_id=?", (pid, tid))
            return ctx.show("🗑️ Produto excluído.", [[("⬅️ Produtos", "adm:products")]])
        if cb == "adm:newproduct":
            db.set_session("tenant", tid, ctx.user_id, "adm_newproduct", {})
            modules = "/".join(tenant["modules"].split(","))
            return ctx.show(
                "➕ <b>Novo produto</b> — envie neste formato:\n"
                "<code>modulo|categoria|nome|preco|entrega|operadora|validade</code>\n\n"
                f"Módulos do seu bot: {modules}\n"
                "Entrega: auto (estoque) ou manual.\n"
                "Exemplos:\n"
                "<code>store|🎬 Streaming|Netflix tela 30 dias|14,90|auto||30 dias</code>\n"
                "<code>recarga|Vivo|Recarga Vivo R$ 20|20|manual|Vivo|30 dias</code>\n"
                "<code>sim|Claro|SIM Claro 50GB|25|manual|Claro|30 dias</code>")
        if cb == "adm:gateway":
            rows = [[(pix.GATEWAYS[g][0], f"adm:gw:{g}")] for g in pix.GATEWAYS]
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("🏦 Qual gateway Pix sua loja usa? (o dinheiro cai na sua conta)", rows)
        if cb.startswith("adm:gw:"):
            gateway = cb.split(":")[2]
            fields = list(pix.GATEWAYS[gateway][1])
            db.tset(tid, "gateway", gateway)
            db.set_session("tenant", tid, ctx.user_id, "adm_gw_creds",
                           {"gateway": gateway, "fields": fields, "creds": {}})
            return ctx.show(f"Envie o valor de <b>{fields[0]}</b> do {pix.GATEWAYS[gateway][0]}:")
        if cb == "adm:support":
            db.set_session("tenant", tid, ctx.user_id, "adm_support", {})
            return ctx.show("Envie o @username de suporte (ex.: @minhaloja) ou <b>-</b> para remover:")
        if cb == "adm:welcome":
            db.set_session("tenant", tid, ctx.user_id, "adm_welcome", {})
            return ctx.show("Envie o texto de boas-vindas da sua loja:")
        if cb == "adm:tickets":
            tickets = db.q("SELECT * FROM tickets WHERE tenant_id=? AND status='open' ORDER BY id",
                           (tid,))
            lines, rows = ["🎫 <b>Tickets abertos</b>\n"], []
            for t in tickets:
                last = db.one("SELECT text FROM ticket_messages WHERE ticket_id=? ORDER BY id DESC",
                              (t["id"],))
                lines.append(f"#{t['id']} cliente {t['user_id']}: {esc((last['text'] if last else '')[:120])}")
                rows.append([(f"💬 Responder #{t['id']}", f"adm:ticket:{t['id']}"),
                             (f"✅ Fechar #{t['id']}", f"adm:ticketclose:{t['id']}")])
            if not tickets:
                lines.append("Nenhum ticket aberto. 🎉")
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("\n".join(lines), rows)
        if cb.startswith("adm:ticketclose:"):
            ticket_id = int(cb.split(":")[2])
            db.x("UPDATE tickets SET status='closed' WHERE id=? AND tenant_id=?", (ticket_id, tid))
            return ctx.show(f"✅ Ticket #{ticket_id} fechado.", [[("⬅️ ADM", "adm:home")]])
        if cb.startswith("adm:ticket:"):
            ticket_id = int(cb.split(":")[2])
            db.set_session("tenant", tid, ctx.user_id, "adm_ticket_reply", {"ticket_id": ticket_id})
            return ctx.show(f"Envie a resposta do ticket #{ticket_id}:")
        return self._tenant_admin(ctx, "", {})

    def _finish_order(self, ctx, order, delivery_text):
        db, tenant = self.db, ctx.tenant
        cur = db.x("UPDATE orders SET status='completed', finished_at=?, delivery_text=? "
                   "WHERE id=? AND status='pending'",
                   (now_iso(), db.encrypt(delivery_text) if delivery_text else "", order["id"]))
        if cur.rowcount != 1:
            return ctx.show("Pedido não está mais pendente.")
        msg = (f"🎉 <b>Pedido #{order['id']} concluído!</b>\n{esc(order['title'])}"
               + (f"\n📱 {fmt_phone(order['phone'])}" if order["phone"] else ""))
        if delivery_text:
            msg += f"\n\n🔐 Sua entrega:\n<code>{esc(delivery_text)}</code>"
        try:
            ctx.client.send_message(order["user_id"], msg)
        except TelegramError:
            pass
        ctx.show(f"✅ Pedido #{order['id']} concluído e cliente avisado.",
                 [[("⬅️ ADM", "adm:home")]])

    def _tenant_admin_text(self, ctx, state, data):
        db, tenant = self.db, ctx.tenant
        tid, text = tenant["id"], ctx.text
        if state == "adm_delivery":
            order = db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?",
                           (data["order_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return self._finish_order(ctx, order, "" if text.strip() == "-" else text.strip())
        if state == "adm_price":
            value = parse_money(text)
            if not value:
                return ctx.show("Preço inválido. Envie ex.: 14,90")
            db.x("UPDATE products SET price=? WHERE id=? AND tenant_id=?",
                 (value, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Preço atualizado para {money(value)}.",
                            [[("⬅️ Produtos", "adm:products")]])
        if state == "adm_stock":
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            for line in lines:
                db.x("INSERT INTO stock(tenant_id,product_id,content_enc,created_at) VALUES(?,?,?,?)",
                     (tid, data["product_id"], db.encrypt(line), now_iso()))
            db.x("UPDATE products SET delivery='auto' WHERE id=? AND tenant_id=?",
                 (data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"📥 {len(lines)} item(ns) de estoque adicionado(s). "
                            "Entrega automática ativada neste produto.",
                            [[("⬅️ Produtos", "adm:products")]])
        if state == "adm_newproduct":
            parts = [p.strip() for p in text.split("|")]
            if len(parts) < 5:
                return ctx.show("Formato inválido. Use: "
                                "<code>modulo|categoria|nome|preco|entrega|operadora|validade</code>")
            module, category, name, price_text, delivery = parts[:5]
            operator = parts[5] if len(parts) > 5 else ""
            validity = parts[6] if len(parts) > 6 else ""
            price = parse_money(price_text)
            if module not in tenant["modules"].split(","):
                return ctx.show(f"Módulo inválido para seu bot. Use: {tenant['modules']}")
            if not price or not name:
                return ctx.show("Nome/preço inválido.")
            if module in ("recarga", "gigas", "sim") and operator not in OPERATORS:
                operator = category if category in OPERATORS else operator
            delivery = "auto" if delivery.lower().startswith("auto") else "manual"
            recharge = price if module == "recarga" else 0
            db.x("INSERT INTO products(tenant_id,module,category,name,price,delivery,operator,"
                 "validity,recharge_amount) VALUES(?,?,?,?,?,?,?,?,?)",
                 (tid, module, category or operator or "Produtos", name, price, delivery,
                  operator, validity, recharge))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Produto <b>{esc(name)}</b> criado por {money(price)}.",
                            [[("⬅️ Produtos", "adm:products")]])
        if state == "adm_gw_creds":
            fields, creds = data["fields"], data["creds"]
            creds[fields[len(creds)]] = text.strip()
            if ctx.message_id:
                ctx.client.delete_message(ctx.chat_id, ctx.message_id)
            if len(creds) < len(fields):
                db.set_session("tenant", tid, ctx.user_id, "adm_gw_creds",
                               {"gateway": data["gateway"], "fields": fields, "creds": creds})
                return ctx.show(f"Envie o valor de <b>{fields[len(creds)]}</b>:")
            for k, v in creds.items():
                db.tset(tid, f"pix:{data['gateway']}:{k}", db.encrypt(v))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Pix {pix.GATEWAYS[data['gateway']][0]} configurado! "
                            "Os depósitos dos clientes caem na sua conta.",
                            [[("⬅️ ADM", "adm:home")]])
        if state == "adm_support":
            username = "" if text.strip() == "-" else text.strip().lstrip("@")
            if username and not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
                return ctx.show("Username inválido. Envie como @minhaloja.")
            db.x("UPDATE tenants SET support_username=? WHERE id=?", (username, tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Suporte atualizado.", [[("⬅️ ADM", "adm:home")]])
        if state == "adm_welcome":
            db.tset(tid, "welcome", text[:500])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("✅ Boas-vindas atualizada.", [[("⬅️ ADM", "adm:home")]])
        if state == "adm_ticket_reply":
            ticket = db.one("SELECT * FROM tickets WHERE id=? AND tenant_id=?",
                            (data["ticket_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            if not ticket:
                return ctx.show("Ticket não encontrado.")
            db.x("INSERT INTO ticket_messages(ticket_id,sender_id,text,created_at) VALUES(?,?,?,?)",
                 (ticket["id"], ctx.user_id, text[:2000], now_iso()))
            try:
                ctx.client.send_message(ticket["user_id"],
                                        f"💬 <b>Resposta do suporte</b> (ticket #{ticket['id']}):\n"
                                        f"{esc(text[:1000])}")
            except TelegramError:
                pass
            return ctx.show("✅ Resposta enviada ao cliente.", [[("⬅️ ADM", "adm:home")]])
        return self._tenant_admin(ctx, "", {})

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


class TenantMixin:
    # --- entrada -----------------------------------------------------------
    def handle_tenant(self, ctx):
        db, tenant = self.db, ctx.tenant
        db.touch_user(ctx.user_id, ctx.username, ctx.first_name)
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
        if not owner and (text.startswith("/admin") or cb.startswith("adm:")):
            # comando/botão administrativo não existe para o público
            return ctx.show("Não entendi esse comando. 😊\n\n"
                            "Toque em uma das opções do menu para continuar.",
                            [[("🏠 Início", "t:home")]])
        if owner and (cb.startswith("adm:") or text.startswith("/admin")):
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
            return self._buy_confirm_screen(ctx, p, "")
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
        if cb == "t:orders" or cb.startswith("t:orders:"):
            return self._my_orders(ctx, parse_page(cb.split(":"), 2))
        if cb == "t:support":
            return self._support(ctx)
        if cb == "t:ticket:new":
            db.set_session("tenant", tenant["id"], ctx.user_id, "ticket_msg", {})
            return ctx.show("🎫 Descreva seu problema ou dúvida em uma mensagem:")
        if state and (text or ctx.photo_file_id):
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
        in_trial = self.in_trial(tenant)
        rows = [[(MODULE_TITLE[m], f"t:mod:{m}")] for m in modules]
        rows.append([("💰 Carteira", "t:wallet"), ("🧾 Meus pedidos", "t:orders")])
        rows.append([("💬 Suporte", "t:support")])
        if ctx.user_id == tenant["owner_id"]:
            rows.append([("👑 ADM da loja", "adm:home")])
        name = tenant["sales_name"] or tenant["username"]
        welcome = self.db.tget(tenant["id"], "welcome") or (
            "Seja bem-vindo(a) à nossa loja! 🛍️\n\n"
            "Aqui você compra com saldo da carteira: deposite via Pix e "
            "aproveite as ofertas.\n\n"
            "Escolha uma opção abaixo para começar:")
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
        if module == "sim":
            rows.append([("📱 Aparelhos compatíveis com eSIM", "t:esimdevices")])
            rows.append([("⬅️ Voltar", "t:home")])
            return ctx.show(ESIM_EXPLAIN + "\n\n━━━━━━━━━━━━━━━\n\n"
                            "Escolha a <b>operadora</b> do seu eSIM abaixo:",
                            rows)
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show(f"{MODULE_TITLE[module]}\n\n"
                 "Escolha uma categoria ou operadora abaixo:\n\n"
                 "Depois é só escolher o produto e confirmar a compra "
                 "com o saldo da sua carteira.", rows)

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
            rows.append([(f"{p['name']} — {money(p['price'])}{stock}", f"t:prod:{p['id']}")])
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
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        rows = [[("🛒 Comprar com saldo", f"t:buy:{p['id']}")],
                [("💰 Depositar Pix", "t:deposit")],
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
                 f"💰 Preço: <b>{money(p['price'])}</b>{extra}\n\n"
                 f"👛 Seu saldo: {money(balance)}" + aviso, rows)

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

    def _buy_confirm_screen(self, ctx, p, phone):
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        text = (f"🛒 <b>Confirmar compra</b>\n\n{esc(p['name'])}\n\n"
                f"💰 Valor: <b>{money(p['price'])}</b>\n\n"
                f"👛 Seu saldo: {money(balance)}")
        if phone:
            text += f"\n\n📱 Número: {fmt_phone(phone)}"
        if balance < p["price"]:
            return ctx.show(text + "\n\n⚠️ <b>Saldo insuficiente.</b>\n\n"
                            "Deposite via Pix primeiro e depois volte aqui "
                            "para concluir a compra.",
                            [[("💰 Depositar Pix", "t:deposit")], [("⬅️ Voltar", "t:home")]])
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "confirm_buy",
                            {"product_id": p["id"], "phone": phone})
        ctx.show(text, [[("✅ Confirmar e pagar com saldo", f"t:confirm:{p['id']}")],
                        [("❌ Cancelar", "t:home")]])

    # --- eSIM: estoque/entrega ------------------------------------------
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
            if p["module"] == "sim":
                return self._esim_delivery(ctx, order_id, p, stock_row)
            content = db.decrypt(stock_row["content_enc"])
            db.x("UPDATE orders SET delivery_text=? WHERE id=?", (db.encrypt(content), order_id))
            return ctx.show(f"🎉 <b>Compra concluída!</b> Pedido #{order_id}\n\n"
                            f"{esc(p['name'])}\n\n🔐 Sua entrega:\n<code>{esc(content)}</code>",
                            [[("🧾 Meus pedidos", "t:orders")], [("🏠 Início", "t:home")]])
        # entrega manual: avisa o dono
        try:
            self.tenant_client(tenant).send_message(
                tenant["owner_id"],
                f"🛎️ <b>Novo pedido #{order_id}</b>\n\n"
                f"{esc(p['name'])} — {money(p['price'])}\n\n"
                + (f"📱 Número: {fmt_phone(phone)}\n\n" if phone else "")
                + f"Cliente: {ctx.user_id}\n\n"
                "Conclua ou cancele no seu painel, em <b>Pedidos pendentes</b>.")
        except TelegramError:
            pass
        ctx.show(f"✅ <b>Pedido #{order_id} recebido!</b>\n\n{esc(p['name'])} — {money(p['price'])}\n"
                 + (f"📱 Número: {fmt_phone(phone)}\n" if phone else "")
                 + "⏳ Aguardando processamento. Você será avisado aqui quando concluir.",
                 [[("🧾 Meus pedidos", "t:orders")], [("🏠 Início", "t:home")]])

    def _my_orders(self, ctx, page=1):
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
        rows = pagination_rows(page, pages, "t:orders")
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- carteira / depósito ---------------------------------------------------
    def _wallet(self, ctx):
        balance = self.db.balance(ctx.tenant["id"], ctx.user_id)
        ctx.show("💰 <b>Carteira</b>\n\n"
                 f"Seu saldo: <b>{money(balance)}</b>\n\n"
                 "O saldo não expira.\n\n"
                 "Ele é usado para pagar as suas compras aqui na loja, "
                 "sem precisar gerar um Pix a cada compra.",
                 [[("➕ Depositar via Pix", "t:deposit")],
                  [("⬅️ Voltar", "t:home")]])

    def _deposit_start(self, ctx):
        if not self.tenant_gateway_ready(ctx.tenant["id"]):
            return ctx.show("⚠️ Depósito Pix ainda não configurado nesta loja. "
                            "Fale com o suporte.", [[("💬 Suporte", "t:support")]])
        self.db.set_session("tenant", ctx.tenant["id"], ctx.user_id, "deposit_amount", {})
        ctx.show("💰 <b>Depositar via Pix</b>\n\n"
                 "Quanto você quer depositar na sua carteira?\n\n"
                 "Envie só o valor.\n\n"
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
        rows = [[("🎫 Abrir ticket", "t:ticket:new")]]
        if tenant["support_username"]:
            rows.insert(0, [(f"💬 @{tenant['support_username']}",
                             f"url:https://t.me/{tenant['support_username']}")])
        rows.append([("⬅️ Voltar", "t:home")])
        ctx.show("💬 <b>Suporte</b>\n\n"
                 "Precisa de ajuda com um pedido ou pagamento?\n\n"
                 "Fale com a loja pelo username de suporte ou abra um "
                 "ticket aqui mesmo no bot.\n\n"
                 "A loja responde por esta conversa.", rows)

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
                return ctx.show("💳 Para gerar o Pix, envie o seu "
                                "<b>nome completo e CPF</b> neste formato:\n\n"
                                "<code>Maria Silva;12345678901</code>")
            return ctx.show("💳 Para gerar o Pix, envie o seu <b>e-mail</b>:")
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
                    f"🎫 <b>Novo ticket #{ticket_id}</b>\n\n"
                    f"Cliente: {ctx.user_id}\n\n{esc(ctx.text[:500])}\n\n"
                    "Responda no seu painel, em <b>Tickets</b>.")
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
                "Este é o painel de controle da sua loja.\n"
                "Só você tem acesso a ele.\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"🛎️ Pedidos pendentes: <b>{pending}</b>\n\n"
                f"🎫 Tickets abertos: <b>{tickets}</b>\n\n"
                f"💰 Vendas concluídas: <b>{money(revenue)}</b>\n\n"
                f"🏦 Pix: {esc(pix.GATEWAYS[gateway][0] if gateway in pix.GATEWAYS else 'não configurado')}\n\n"
                "Escolha uma opção:",
                [[("🛎️ Pedidos pendentes", "adm:orders"), ("🎫 Tickets", "adm:tickets")],
                 [("📦 Produtos", "adm:products"), ("➕ Novo produto", "adm:newproduct")],
                 [("💳 Pagamentos e gateways", "adm:gateway"), ("💬 Suporte @username", "adm:support")],
                 [("✏️ Texto de boas-vindas", "adm:welcome")],
                 [("🏠 Ver loja", "t:home")]])
        if cb == "adm:orders" or cb.startswith("adm:orders:"):
            total = db.one("SELECT COUNT(*) c FROM orders WHERE tenant_id=? "
                           "AND status='pending'", (tid,))["c"]
            page, pages, offset = page_window(
                total, parse_page(cb.split(":"), 2))
            orders = db.q("SELECT * FROM orders WHERE tenant_id=? AND status='pending' "
                          "ORDER BY id LIMIT ? OFFSET ?", (tid, PAGE_SIZE, offset))
            lines, rows = ["🛎️ <b>Pedidos pendentes</b>"], []
            for o in orders:
                lines.append(
                    f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                    f"{esc(o['title'])} — {money(o['price'])}\n\n"
                    f"Cliente: {o['user_id']}"
                    + (f"\n\n📱 Número: {fmt_phone(o['phone'])}"
                       if o["phone"] else ""))
                rows.append([(f"✅ Concluir #{o['id']}", f"adm:done:{o['id']}"),
                             (f"❌ Cancelar #{o['id']}", f"adm:cancel:{o['id']}")])
            if not orders:
                lines.append("Nenhum pedido pendente. 🎉\n\n"
                             "Quando um cliente comprar, o pedido aparece aqui.")
            rows += pagination_rows(page, pages, "adm:orders")
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)
        if cb.startswith("adm:done:"):
            order_id = int(cb.split(":")[2])
            order = db.one("SELECT * FROM orders WHERE id=? AND tenant_id=?", (order_id, tid))
            if not order or order["status"] != "pending":
                return ctx.show("Pedido não está mais pendente.")
            if order["module"] == "sim":
                db.set_session("tenant", tid, ctx.user_id, "adm_delivery", {"order_id": order_id})
                return ctx.show(
                    f"📲 <b>Entregar o eSIM do pedido #{order_id}</b>\n\n"
                    "Envie a <b>foto do QR Code</b> do eSIM, ou envie o "
                    "<b>código de ativação</b> em texto.\n\n"
                    "O cliente recebe na hora, com as instruções de ativação.")
            if order["module"] == "store":
                db.set_session("tenant", tid, ctx.user_id, "adm_delivery", {"order_id": order_id})
                return ctx.show(f"Envie o texto de entrega do pedido #{order_id} "
                                "(login, código...) ou envie <b>-</b> para concluir "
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
        if cb == "adm:products" or cb.startswith("adm:products:"):
            total = db.one("SELECT COUNT(*) c FROM products WHERE tenant_id=?",
                           (tid,))["c"]
            page, pages, offset = page_window(
                total, parse_page(cb.split(":"), 2))
            products = db.q("SELECT * FROM products WHERE tenant_id=? "
                            "ORDER BY module,category,price LIMIT ? OFFSET ?",
                            (tid, PAGE_SIZE, offset))
            lines, rows = ["📦 <b>Produtos</b>"], []
            for p in products:
                stock = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND product_id=? "
                               "AND status='available'", (tid, p["id"]))["c"]
                lines.append(
                    f"{MODULE_ICON.get(p['module'], '')} <b>#{p['id']} "
                    f"{esc(p['name'])}</b>\n\n"
                    f"Preço: {money(p['price'])}\n\n"
                    f"Entrega: {p['delivery']}"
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
        if cb.startswith("adm:prod:"):
            p = self._product(ctx, int(cb.split(":")[2]))
            if not p:
                return ctx.show("Produto não encontrado.")
            module_label = {"store": "Store", "recarga": "Recargas",
                            "gigas": "Gigas", "sim": "eSIM (chip virtual)"}
            stock_info = ""
            if p["module"] == "sim":
                counts = {r["kind"]: r["c"] for r in db.q(
                    "SELECT kind, COUNT(*) c FROM stock WHERE tenant_id=? "
                    "AND product_id=? AND status='available' GROUP BY kind",
                    (tid, p["id"]))}
                stock_info = (f"\n\n📥 Estoque eSIM: <b>{sum(counts.values())}</b> "
                              f"(📷 QR Code: {counts.get('qr', 0)} • "
                              f"🔑 códigos: {counts.get('code', 0)})")
            return ctx.show(
                f"📦 <b>{esc(p['name'])}</b> (#{p['id']})\n\n"
                f"{esc(p['description'])}\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"Módulo: {module_label.get(p['module'], p['module'])}\n\n"
                f"Categoria: {esc(p['category'])}\n\n"
                f"Preço: <b>{money(p['price'])}</b>\n\n"
                f"Entrega: {p['delivery']}"
                + (f"\n\nOperadora: {esc(p['operator'])}" if p["operator"] else "")
                + (f"\n\nValidade: {esc(p['validity'])}" if p["validity"] else "")
                + stock_info,
                [[("✏️ Renomear", f"adm:rename:{p['id']}"),
                  ("💲 Editar preço", f"adm:price:{p['id']}")],
                 [("📥 Adicionar estoque eSIM" if p["module"] == "sim"
                   else "📥 Adicionar estoque", f"adm:stock:{p['id']}")],
                 [("⛔ Desativar" if p["active"] else "✅ Ativar", f"adm:toggle:{p['id']}"),
                  ("🗑️ Excluir", f"adm:del:{p['id']}")],
                 [("⬅️ Produtos", "adm:products")]])
        if cb.startswith("adm:rename:"):
            db.set_session("tenant", tid, ctx.user_id, "adm_rename",
                           {"product_id": int(cb.split(":")[2])})
            return ctx.show("Envie o novo nome do produto/plano:")
        if cb.startswith("adm:price:"):
            db.set_session("tenant", tid, ctx.user_id, "adm_price",
                           {"product_id": int(cb.split(":")[2])})
            return ctx.show("Envie o novo preço (ex.: 14,90):")
        if cb.startswith("adm:stockqr:") or cb.startswith("adm:stockcode:"):
            kind = "qr" if cb.startswith("adm:stockqr:") else "code"
            pid = int(cb.split(":")[2])
            p = self._product(ctx, pid)
            if not p or p["module"] != "sim":
                return ctx.show("Produto não encontrado.")
            if kind == "qr":
                db.set_session("tenant", tid, ctx.user_id, "adm_stock_qr",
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
            db.set_session("tenant", tid, ctx.user_id, "adm_stock_code",
                           {"product_id": pid})
            return ctx.show(
                "🔑 <b>Estoque eSIM — código de ativação</b>\n\n"
                f"Produto: <b>{esc(p['name'])}</b>\n\n"
                "Envie <b>um código por linha</b> "
                "(ex.: <code>LPA:1$...</code> ou a chave da operadora).\n\n"
                "Pode colar vários códigos de uma vez.\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                "Para incluir o número da linha e o ICCID, use:\n\n"
                "<code>codigo|numero|iccid</code>")
        if cb.startswith("adm:stock:"):
            pid = int(cb.split(":")[2])
            p = self._product(ctx, pid)
            if p and p["module"] == "sim":
                return ctx.show(
                    "📥 <b>Adicionar estoque de eSIM</b>\n\n"
                    f"Produto: <b>{esc(p['name'])}</b>\n\n"
                    "Como você quer abastecer o estoque?\n\n"
                    "📷 <b>QR Code</b> — envie a foto do QR Code do eSIM.\n\n"
                    "🔑 <b>Código de ativação</b> — cole o código "
                    "(pode ser vários, um por linha).\n\n"
                    "Na compra, o cliente recebe automaticamente, com as "
                    "instruções de ativação.",
                    [[("📷 QR Code (foto)", f"adm:stockqr:{pid}")],
                     [("🔑 Código de ativação", f"adm:stockcode:{pid}")],
                     [("⬅️ Produto", f"adm:prod:{pid}")]])
            db.set_session("tenant", tid, ctx.user_id, "adm_stock",
                           {"product_id": pid})
            return ctx.show("📥 <b>Adicionar estoque</b>\n\n"
                            "Envie <b>uma entrega por linha</b>:\n\n"
                            "login:senha, código...\n\n"
                            "Pode colar várias linhas de uma vez.")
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
            labels = {"store": "store", "recarga": "recarga",
                      "gigas": "gigas", "sim": "esim"}
            modules = "/".join(labels.get(m, m)
                               for m in tenant["modules"].split(","))
            return ctx.show(
                "➕ <b>Novo produto</b>\n\n"
                "Envie os dados neste formato, separados por <b>|</b>:\n\n"
                "<code>modulo|categoria|nome|preco|entrega|operadora|validade</code>\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"Módulos do seu bot: <b>{modules}</b>\n\n"
                "Entrega: <b>auto</b> (usa estoque) ou <b>manual</b> "
                "(você entrega depois da venda).\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                "<b>Exemplos</b> — copie e adapte:\n\n"
                "<code>store|🎬 Streaming|Netflix tela 30 dias|14,90|auto||30 dias</code>\n\n"
                "<code>recarga|Vivo|Recarga Vivo R$ 20|20|manual|Vivo|30 dias</code>\n\n"
                "<code>esim|Claro|eSIM Claro 50GB|25|manual|Claro|30 dias</code>")
        if self.handle_gateway_callback(ctx, tid, cb):
            return
        if cb == "adm:support":
            db.set_session("tenant", tid, ctx.user_id, "adm_support", {})
            return ctx.show("Envie o @username de suporte (ex.: @minhaloja) ou <b>-</b> para remover:")
        if cb == "adm:welcome":
            db.set_session("tenant", tid, ctx.user_id, "adm_welcome", {})
            return ctx.show("Envie o texto de boas-vindas da sua loja:")
        if cb == "adm:tickets" or cb.startswith("adm:tickets:"):
            total = db.one("SELECT COUNT(*) c FROM tickets WHERE tenant_id=? "
                           "AND status='open'", (tid,))["c"]
            page, pages, offset = page_window(
                total, parse_page(cb.split(":"), 2))
            tickets = db.q("SELECT * FROM tickets WHERE tenant_id=? AND status='open' "
                           "ORDER BY id LIMIT ? OFFSET ?", (tid, PAGE_SIZE, offset))
            lines, rows = ["🎫 <b>Tickets abertos</b>"], []
            for t in tickets:
                last = db.one("SELECT text FROM ticket_messages WHERE ticket_id=? ORDER BY id DESC",
                              (t["id"],))
                lines.append(
                    f"🎫 <b>Ticket #{t['id']}</b>\n\n"
                    f"Cliente: {t['user_id']}\n\n"
                    f"{esc((last['text'] if last else '')[:120])}")
                rows.append([(f"💬 Responder #{t['id']}", f"adm:ticket:{t['id']}"),
                             (f"✅ Fechar #{t['id']}", f"adm:ticketclose:{t['id']}")])
            if not tickets:
                lines.append("Nenhum ticket aberto. 🎉")
            rows += pagination_rows(page, pages, "adm:tickets")
            rows.append([("⬅️ ADM", "adm:home")])
            return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)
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
            if not order or order["status"] != "pending":
                db.clear_session("tenant", tid, ctx.user_id)
                return ctx.show("Pedido não está mais pendente.")
            if order["module"] == "sim" and ctx.photo_file_id:
                # entrega manual de eSIM com foto do QR Code
                db.clear_session("tenant", tid, ctx.user_id)
                payload = {"esim": True, "kind": "qr", "code": "",
                           "file_id": ctx.photo_file_id, "line": "",
                           "iccid": "", "caption": text.strip()}
                cur = db.x("UPDATE orders SET status='completed', finished_at=?, "
                           "delivery_text=? WHERE id=? AND status='pending'",
                           (now_iso(), db.encrypt(json.dumps(payload)), order["id"]))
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
                return ctx.show(f"✅ eSIM do pedido #{order['id']} entregue ao cliente.",
                                [[("⬅️ ADM", "adm:home")]])
            if order["module"] == "sim" and text.strip() and text.strip() != "-":
                db.clear_session("tenant", tid, ctx.user_id)
                payload = {"esim": True, "kind": "code", "code": text.strip(),
                           "file_id": "", "line": "", "iccid": "", "caption": ""}
                cur = db.x("UPDATE orders SET status='completed', finished_at=?, "
                           "delivery_text=? WHERE id=? AND status='pending'",
                           (now_iso(), db.encrypt(json.dumps(payload)), order["id"]))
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
                return ctx.show(f"✅ eSIM do pedido #{order['id']} entregue ao cliente.",
                                [[("⬅️ ADM", "adm:home")]])
            db.clear_session("tenant", tid, ctx.user_id)
            return self._finish_order(ctx, order, "" if text.strip() == "-" else text.strip())
        if state == "adm_rename":
            name = text.strip()[:120]
            if len(name) < 2:
                return ctx.show("Nome inválido. Envie o novo nome:")
            db.x("UPDATE products SET name=? WHERE id=? AND tenant_id=?",
                 (name, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Nome atualizado para <b>{esc(name)}</b>.",
                            [[("⬅️ Produtos", "adm:products")]])
        if state == "adm_price":
            value = parse_money(text)
            if not value:
                return ctx.show("Preço inválido. Envie ex.: 14,90")
            db.x("UPDATE products SET price=? WHERE id=? AND tenant_id=?",
                 (value, data["product_id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show(f"✅ Preço atualizado para {money(value)}.",
                            [[("⬅️ Produtos", "adm:products")]])
        if state in ("adm_stock_qr", "adm_stock_code"):
            p = self._product(ctx, data["product_id"])
            if not p or p["module"] != "sim":
                db.clear_session("tenant", tid, ctx.user_id)
                return ctx.show("Produto não encontrado.")
            if state == "adm_stock_qr":
                if not ctx.photo_file_id:
                    return ctx.show(
                        "📷 Envie a <b>foto/imagem do QR Code</b> do eSIM.\n\n"
                        "Legenda opcional: <code>numero|iccid</code>")
                parts = [x.strip() for x in text.split("|")]
                extra = {"line": parts[0] if len(parts) > 1 else "",
                         "iccid": parts[1] if len(parts) > 1 else "",
                         "caption": "" if len(parts) > 1 else text.strip()}
                db.x("INSERT INTO stock(tenant_id,product_id,content_enc,created_at,"
                     "kind,file_id,extra_enc) VALUES(?,?,?,?,?,?,?)",
                     (tid, p["id"], db.encrypt(""), now_iso(), "qr",
                      ctx.photo_file_id, db.encrypt(json.dumps(extra))))
                added = 1
            else:
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                if not lines:
                    return ctx.show("Envie pelo menos um código de ativação, "
                                    "um por linha:")
                for line in lines:
                    parts = [x.strip() for x in line.split("|")]
                    extra = {"line": parts[1] if len(parts) > 1 else "",
                             "iccid": parts[2] if len(parts) > 2 else "",
                             "caption": ""}
                    db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                         "created_at,kind,file_id,extra_enc) VALUES(?,?,?,?,?,?,?)",
                         (tid, p["id"], db.encrypt(parts[0]), now_iso(), "code",
                          "", db.encrypt(json.dumps(extra))))
                added = len(lines)
            db.x("UPDATE products SET delivery='auto' WHERE id=? AND tenant_id=?",
                 (p["id"], tid))
            db.clear_session("tenant", tid, ctx.user_id)
            total = db.one("SELECT COUNT(*) c FROM stock WHERE tenant_id=? "
                           "AND product_id=? AND status='available'",
                           (tid, p["id"]))["c"]
            return ctx.show(
                f"📥 <b>{added} eSIM adicionado(s) ao estoque!</b>\n\n"
                f"Produto: <b>{esc(p['name'])}</b>\n\n"
                f"Estoque disponível agora: <b>{total}</b>\n\n"
                "Entrega automática ativada: na compra, o cliente recebe "
                "o QR Code/código com as instruções de ativação.",
                [[("📥 Adicionar mais estoque", f"adm:stock:{p['id']}")],
                 [("⬅️ Produtos", "adm:products")]])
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
        if state == "adm_gw_cred":
            return self.handle_gateway_text(ctx, tid, data)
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

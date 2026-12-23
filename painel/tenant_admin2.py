"""ADM do cliente — segunda leva de paridade (prints BOT_STORE/Recarga).

Financeiro (Pix pendentes/arquivados, sequências, saldo em dobro),
usuários (verificados/ativos/recentes), central de atendimento ADM,
pedidos por módulo, números bloqueados, resumo diário, personalização
(botões do menu, tema, divulgação, regras por assunto), ofertas
relâmpago, operadoras, estoque geral por categoria e backup
criptografado do tenant com restauração e chave de recuperação.
Tudo isolado por tenant.
"""
import json
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken

from .common import (PAGE_SIZE, esc, fmt_phone, money, now_iso, page_window,
                     pagination_rows, parse_page)
from .db import parse_money
from .tenant import WALLET_TITLE, tenant_modules
from .tenant_admin import MODULE_LABEL, ORDER_LABEL
from .telegram import TelegramError

MENU_TOGGLES = [("wallet", "💰 Adicionar saldo"), ("orders", "🧾 Meus pedidos"),
                ("rules", "📜 Regras"), ("support", "💬 Suporte"),
                ("offers", "⚡ Ofertas relâmpago"),
                ("search", "🔎 Buscar produto"),
                ("pixhistory", "🧾 Histórico Pix"),
                ("profile", "👤 Meu perfil")]


class TenantAdmin2Mixin:
    # --- rotas adm2: ----------------------------------------------------
    def _adm2_route(self, ctx, cb):
        tid = ctx.tenant["id"]
        parts = cb.split(":")
        if cb == "adm2:finance":
            return self._adm2_finance(ctx)
        if cb.startswith("adm2:pixlist:"):
            return self._adm2_pixlist(ctx, parts[2], parse_page(parts, 3))
        if cb.startswith("adm2:pixarchive:"):
            self.db.x("UPDATE payments SET status='archived' WHERE id=? "
                      "AND tenant_id=? AND status='pending'",
                      (int(parts[2]), tid))
            return self._adm2_pixlist(ctx, "pending", 1)
        if cb == "adm2:sequences":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_sequences", {})
            return ctx.show(
                "🔢 <b>Numeração de pedidos e Pix</b>\n\n"
                "Envie os números iniciais exibidos, no formato:\n\n"
                "<code>pedidos pix</code>\n\nExemplo: <code>1000 5000</code> "
                "(o próximo pedido aparece como #1001). Envie <b>0 0</b> "
                "para voltar ao padrão.")
        if cb == "adm2:balpromo":
            return self._adm2_balpromo(ctx)
        if cb.startswith("adm2:balpromotoggle:"):
            key = {"all": "balance_promo_on", "1": "balance_promo1_on",
                   "2": "balance_promo2_on"}[parts[2]]
            current = self.db.tget(tid, key) == "1"
            self.db.tset(tid, key, "0" if current else "1")
            return self._adm2_balpromo(ctx)
        if cb.startswith("adm2:balpromoset:"):
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_balpromo", {"tier": parts[2]})
            return ctx.show(
                f"🎁 <b>Faixa {parts[2]} do saldo em dobro</b>\n\n"
                "Envie o valor mínimo e o multiplicador:\n\n"
                "<code>15 2</code> = depositando a partir de R$ 15, o "
                "saldo entra em dobro.\n\n<code>50 3</code> = a partir de "
                "R$ 50, entra em triplo.")
        if cb == "adm2:users2":
            return self._adm2_users_menu(ctx)
        if cb == "adm2:myprofile":
            return self._adm_user_detail(ctx, ctx.user_id)
        if cb.startswith("adm2:userlist:"):
            return self._adm2_userlist(ctx, parts[2], parse_page(parts, 3))
        if cb == "adm2:supportadm":
            return self._adm2_support(ctx)
        if cb.startswith("adm2:tickets:"):
            return self._adm2_tickets(ctx, parts[2], parse_page(parts, 3))
        if cb == "adm2:ticketsearch":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_ticketsearch", {})
            return ctx.show("🔎 Envie o número do ticket ou o ID do cliente:")
        if cb == "adm2:ticketinstructions":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_ticketinstructions", {})
            return ctx.show("📖 Envie o texto de <b>instruções</b> da "
                            "central de atendimento:")
        if cb == "adm2:ticketbanner":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_ticketbanner", {})
            return ctx.show("🖼️ Envie a <b>imagem, GIF ou vídeo</b> da "
                            "central de atendimento (ou <b>-</b> para "
                            "remover):")
        if cb == "adm2:supportgroup":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_supportgroup", {})
            return ctx.show(
                "👥 <b>Grupo de suporte</b>\n\nEnvie o ID do grupo "
                "(<code>-1001234567890</code>) ou <b>-</b> para remover.\n\n"
                "Novos tickets também são avisados lá. Este bot precisa "
                "estar no grupo.")
        if cb == "adm2:ordersmod":
            return self._adm2_orders_menu(ctx)
        if cb.startswith("adm2:ordlist:"):
            return self._adm2_orderlist(ctx, parts[2], parts[3],
                                        parse_page(parts, 4))
        if cb == "adm2:ordersearch":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_ordersearch", {})
            return ctx.show("🔎 Envie o número do pedido:")
        if cb == "adm2:blocked":
            return self._adm2_blocked(ctx)
        if cb == "adm2:blockadd":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_blockadd", {})
            return ctx.show("🚫 Envie o número com DDD para bloquear "
                            "(ex.: 11999998888):")
        if cb.startswith("adm2:blockdel:"):
            self.db.x("DELETE FROM blocked_numbers WHERE tenant_id=? "
                      "AND phone=?", (tid, parts[2]))
            return self._adm2_blocked(ctx)
        if cb == "adm2:automation":
            current = self.db.tget(tid, "auto_process") == "1"
            self.db.tset(tid, "auto_process", "0" if current else "1")
            return self._adm2_orders_menu(ctx)
        if cb == "adm2:daily":
            return self._adm2_daily(ctx)
        if cb == "adm2:dailytoggle":
            current = self.db.tget(tid, "daily_summary_on", "1") == "1"
            self.db.tset(tid, "daily_summary_on", "0" if current else "1")
            return self._adm2_daily(ctx)
        if cb == "adm2:personalize":
            return self._adm2_personalize(ctx)
        if cb.startswith("adm2:menutoggle:"):
            hidden = set((self.db.tget(tid, "menu_hidden") or "").split(","))
            key = parts[2]
            hidden.discard(key) if key in hidden else hidden.add(key)
            self.db.tset(tid, "menu_hidden",
                         ",".join(sorted(h for h in hidden if h)))
            return self._adm2_personalize(ctx)
        if cb == "adm2:theme":
            theme = self.db.tget(tid, "theme")
            self.db.tset(tid, "theme", "" if theme == "natal" else "natal")
            return self._adm2_personalize(ctx)
        if cb in ("adm2:services", "adm2:otherbots"):
            key = "services" if cb.endswith("services") else "otherbots"
            self.db.set_session("tenant", tid, ctx.user_id,
                                f"adm2_{key}", {})
            label = ("contratação de bots e serviços" if key == "services"
                     else "outros bots (divulgação)")
            return ctx.show(
                f"🤖 Envie o texto de <b>{label}</b> que aparece no menu "
                "do cliente (você cadastra o que vende). Envie <b>-</b> "
                "para esconder o botão:")
        if cb == "adm2:rulesmenu":
            rows = [[("📜 Regras gerais", "adm2:rules:geral")]]
            for module in tenant_modules(ctx.tenant):
                rows.append([(f"📜 Regras {MODULE_LABEL[module]}",
                              f"adm2:rules:{module}")])
            rows.append([("⬅️ Personalização", "adm2:personalize")])
            return ctx.show("📜 <b>Regras por assunto</b>\n\nEscolha qual "
                            "texto editar:", rows)
        if cb.startswith("adm2:rules:"):
            self.db.set_session("tenant", tid, ctx.user_id, "adm2_rules",
                                {"subject": parts[2]})
            return ctx.show(f"📜 Envie o novo texto de regras "
                            f"(<b>{esc(parts[2])}</b>):")
        if cb == "adm2:flashoffers":
            return self._adm2_flashoffers(ctx)
        if cb == "adm2:operators":
            return self._adm2_operators(ctx)
        if cb.startswith("adm2:optoggle:"):
            cat = self.db.one("SELECT * FROM categories WHERE id=? AND "
                              "tenant_id=?", (int(parts[2]), tid))
            if cat:
                self.db.x("UPDATE categories SET active=1-active WHERE "
                          "id=?", (cat["id"],))
            return self._adm2_operators(ctx)
        if cb.startswith("adm2:catstock:"):
            cat = self.db.one("SELECT * FROM categories WHERE id=? AND "
                              "tenant_id=?", (int(parts[2]), tid))
            if not cat:
                return ctx.show("Categoria não encontrada.")
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_catstock", {"category_id": cat["id"]})
            return ctx.show(
                f"📥 <b>Estoque geral — {esc(cat['name'])}</b>\n\n"
                "Envie o estoque de vários produtos de uma vez, com o "
                "nome do produto como cabeçalho:\n\n"
                "<code>=== Netflix 30 dias ===\nlogin:senha\n"
                "login2:senha2\n=== Disney+ 30 dias ===\n"
                "login:senha</code>\n\n"
                "Pode enviar como texto ou arquivo .txt.")
        if cb == "adm2:backupmenu":
            return self._adm2_backup_menu(ctx)
        if cb == "adm2:backupgen":
            return self._adm2_backup_generate(ctx)
        if cb == "adm2:backupkey":
            key = self._tenant_backup_key(ctx.tenant)
            return ctx.show(
                "🔑 <b>Chave de recuperação do backup</b>\n\n"
                f"<code>{esc(key)}</code>\n\n"
                "Guarde esta chave: ela abre o backup criptografado da "
                "sua loja. Não compartilhe com ninguém.",
                [[("⬅️ Backup", "adm2:backupmenu")]])
        if cb == "adm2:backupauto":
            current = self.db.tget(tid, "tenant_backup_auto", "1") == "1"
            self.db.tset(tid, "tenant_backup_auto", "0" if current else "1")
            return self._adm2_backup_menu(ctx)
        if cb == "adm2:restore":
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm2_restore", {})
            return ctx.show(
                "♻️ <b>Restaurar backup da loja</b>\n\n"
                "Envie o arquivo de backup (.bin) gerado aqui.\n\n"
                "⚠️ A restauração substitui catálogo, clientes, "
                "carteiras e pedidos <b>só desta loja</b>, com confirmação "
                "antes. Credenciais de gateway não são alteradas.")
        if cb == "adm2:restoreyes":
            return self._adm2_restore_apply(ctx)
        if cb.startswith("adm2:orderfail:"):
            return self._adm2_order_fail(ctx, int(parts[2]), parts[3])
        if cb.startswith("adm2:orderattend:"):
            self.db.x("UPDATE orders SET status='processing' WHERE id=? "
                      "AND tenant_id=? AND status='pending'",
                      (int(parts[2]), tid))
            return self._adm_order_detail(ctx, int(parts[2]))
        if cb.startswith("adm2:pixapprove:"):
            payment = self.db.one(
                "SELECT * FROM payments WHERE id=? AND tenant_id=? AND "
                "status='pending'", (int(parts[2]), tid))
            if payment:
                # aprovação manual: marca pago e liquida pelo fluxo normal
                self.db.x("UPDATE payments SET status='paid', paid_at=? "
                          "WHERE id=? AND status='pending'",
                          (now_iso(), payment["id"]))
                if payment["purpose"] == "purchase":
                    self.fulfill_purchase(payment)
                elif payment["purpose"] == "deposit":
                    self.db.credit(
                        tid, payment["user_id"], payment["amount"],
                        "Depósito Pix (aprovação manual)",
                        "PIX" + payment["ref"],
                        module=payment["wallet_module"] or "store")
            return self._adm2_pixlist(ctx, "pending", 1)
        if cb == "adm2:pixsuspend":
            current = self.db.tget(tid, "pix_suspended") == "1"
            self.db.tset(tid, "pix_suspended", "0" if current else "1")
            return self._adm2_finance(ctx)
        if cb == "adm2:pixdiag":
            gateway = self.tenant_gateway(tid)
            ready = self.tenant_gateway_ready(tid)
            return ctx.show(
                "🩺 <b>Diagnóstico Pix</b>\n\n"
                f"Plataforma ativa: <b>{esc(gateway or 'nenhuma')}</b>\n\n"
                f"Credenciais: {'✅ configuradas' if ready else '⚠️ incompletas'}\n\n"
                "A confirmação é sempre consultando a plataforma; o "
                "webhook só acelera o aviso.",
                [[("⬅️ Financeiro", "adm2:finance")]])
        if cb.startswith("adm2:balmod:"):
            # adm2:balmod:add|remove:uid:module
            add = parts[2] == "add"
            self.db.set_session("tenant", tid, ctx.user_id,
                                "adm_user_balance",
                                {"user_id": int(parts[3]), "add": add,
                                 "module": parts[4]})
            return ctx.show(
                f"{'➕ Adicionar' if add else '➖ Remover'} saldo "
                f"<b>{esc(WALLET_TITLE.get(parts[4], parts[4]))}</b> "
                f"do cliente {parts[3]}.\n\nEnvie o valor (ex.: 10 ou "
                "10,50):")
        return None

    # --- financeiro -------------------------------------------------------
    def _adm2_finance(self, ctx):
        tid = ctx.tenant["id"]
        counts = {s: self.db.one(
            "SELECT COUNT(*) c FROM payments WHERE tenant_id=? AND "
            "status=?", (tid, s))["c"]
            for s in ("pending", "paid", "archived")}
        paid_total = self.db.one(
            "SELECT COALESCE(SUM(amount),0) s FROM payments WHERE "
            "tenant_id=? AND status='paid'", (tid,))["s"]
        wallets = self.db.one(
            "SELECT COALESCE(SUM(balance),0) s FROM wallets WHERE "
            "tenant_id=?", (tid,))["s"]
        promo = "🟢 ativa" if self.db.tget(
            tid, "balance_promo_on") == "1" else "⛔ desativada"
        return ctx.show(
            "💰 <b>Financeiro e pagamentos</b>\n\n"
            f"Pix pendentes: <b>{counts['pending']}</b>\n\n"
            f"Pix pagos: <b>{counts['paid']}</b> ({money(paid_total)})\n\n"
            f"Pix arquivados: <b>{counts['archived']}</b>\n\n"
            f"Saldo nas carteiras: <b>{money(wallets)}</b>\n\n"
            f"🎁 Promoção de saldo: {promo}",
            [[("⏳ Pix pendentes", "adm2:pixlist:pending:1"),
              ("✅ Pix pagos", "adm2:pixlist:paid:1")],
             [("🗄️ Pix arquivados", "adm2:pixlist:archived:1"),
              ("🧾 Contratações pagas", "adm2:pixlist:purchase:1")],
             [("🏦 Plataformas de pagamento", "adm:gateway")],
             [("🎁 Saldo em dobro / bônus", "adm2:balpromo")],
             [("🔢 Numeração de pedidos e Pix", "adm2:sequences"),
              ("💰 Depósito mínimo", "adm:mindeposit")],
             [("⏸️ Suspender/retomar novos Pix", "adm2:pixsuspend"),
              ("🩺 Diagnóstico Pix", "adm2:pixdiag")],
             [("⬅️ ADM", "adm:home")]])

    def _adm2_pixlist(self, ctx, kind, page=1):
        tid = ctx.tenant["id"]
        where = "tenant_id=?"
        args = [tid]
        titles = {"pending": "⏳ Pix pendentes", "paid": "✅ Pix pagos",
                  "archived": "🗄️ Pix arquivados",
                  "purchase": "🧾 Contratações pagas via Pix"}
        if kind == "purchase":
            where += " AND purpose='purchase' AND status='paid'"
        else:
            where += " AND status=?"
            args.append(kind)
        total = self.db.one(f"SELECT COUNT(*) c FROM payments WHERE {where}",
                            args)["c"]
        page, pages, offset = page_window(total, page)
        rows_pay = self.db.q(
            f"SELECT * FROM payments WHERE {where} ORDER BY id DESC "
            "LIMIT ? OFFSET ?", args + [PAGE_SIZE, offset])
        lines, rows = [f"<b>{titles.get(kind, 'Pix')}</b>"], []
        for p in rows_pay:
            lines.append(
                f"💳 <b>{money(p['amount'])}</b> — {esc(p['purpose'])}\n\n"
                f"Cliente: {p['user_id']} • {esc(p['gateway'] or '')}\n\n"
                f"{(p['created_at'] or '')[:16].replace('T', ' ')}")
            if kind == "pending":
                rows.append([(f"✅ Aprovar Pix #{p['id']} manualmente",
                              f"adm2:pixapprove:{p['id']}"),
                             (f"🗄️ Arquivar", f"adm2:pixarchive:{p['id']}")])
        if not rows_pay:
            lines.append("Nenhum Pix aqui.")
        rows += pagination_rows(page, pages, f"adm2:pixlist:{kind}")
        rows.append([("⬅️ Financeiro", "adm2:finance")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm2_balpromo(self, ctx):
        tid = ctx.tenant["id"]

        def tier(n):
            on = self.db.tget(tid, f"balance_promo{n}_on") == "1"
            minimum = self.db.tget(tid, f"balance_promo{n}_min") or "0"
            mult = self.db.tget(tid, f"balance_promo{n}_mult") or "2"
            try:
                minimum = money(int(minimum))
            except ValueError:
                pass
            return (f"Faixa {n}: {'🟢' if on else '⛔'} a partir de "
                    f"<b>{minimum}</b> o saldo entra <b>{mult}x</b>")
        on = self.db.tget(tid, "balance_promo_on") == "1"
        return ctx.show(
            "🎁 <b>Saldo em dobro / bônus de depósito</b>\n\n"
            f"Promoção: {'🟢 ativa' if on else '⛔ desativada'}\n\n"
            f"{tier(1)}\n\n{tier(2)}\n\n"
            "Vale para depósitos Pix nas carteiras. O texto da promoção "
            "aparece no /start do cliente.",
            [[("⛔ Desativar promoção" if on else "✅ Ativar promoção",
               "adm2:balpromotoggle:all")],
             [("⚙️ Configurar faixa 1", "adm2:balpromoset:1"),
              ("🔁 Ligar/desligar faixa 1", "adm2:balpromotoggle:1")],
             [("⚙️ Configurar faixa 2", "adm2:balpromoset:2"),
              ("🔁 Ligar/desligar faixa 2", "adm2:balpromotoggle:2")],
             [("⬅️ Financeiro", "adm2:finance")]])

    # --- usuários -----------------------------------------------------------
    def _adm2_users_menu(self, ctx):
        tid = ctx.tenant["id"]
        total = self.db.one("SELECT COUNT(*) c FROM tenant_users WHERE "
                            "tenant_id=?", (tid,))["c"]
        verified = self.db.one(
            "SELECT COUNT(*) c FROM tenant_users WHERE tenant_id=? AND "
            "verified_at IS NOT NULL", (tid,))["c"]
        return ctx.show(
            "👥 <b>Usuários e clientes</b>\n\n"
            f"Total: <b>{total}</b> • Verificados: <b>{verified}</b>",
            [[("👤 Meu perfil ADM", "adm2:myprofile")],
             [("👥 Todos os usuários", "adm:users"),
              ("✅ Usuários verificados", "adm2:userlist:verified:1")],
             [("🛒 Clientes/compradores", "adm:userfilter:buyers:1"),
              ("🟢 Ativos (30 dias)", "adm2:userlist:active30:1")],
             [("🆕 Cadastros recentes", "adm:userfilter:recent:1"),
              ("🚫 Banidos/indisponíveis", "adm:userfilter:banned:1")],
             [("🔎 Pesquisar", "adm:usersearch")],
             [("⬅️ ADM", "adm:home")]])

    def _adm2_userlist(self, ctx, kind, page=1):
        tid = ctx.tenant["id"]
        where = "tenant_id=?"
        args = [tid]
        title = "👥 Usuários"
        if kind == "verified":
            where += " AND verified_at IS NOT NULL"
            title = "✅ Usuários verificados"
        elif kind == "active30":
            where += " AND last_seen>=datetime('now','-30 days')"
            title = "🟢 Ativos (30 dias)"
        total = self.db.one(
            f"SELECT COUNT(*) c FROM tenant_users WHERE {where}", args)["c"]
        page, pages, offset = page_window(total, page)
        users = self.db.q(
            f"SELECT * FROM tenant_users WHERE {where} ORDER BY last_seen "
            "DESC LIMIT ? OFFSET ?", args + [PAGE_SIZE, offset])
        lines, rows = [f"<b>{title}</b>"], []
        for u in users:
            lines.append(
                f"👤 <b>{esc(u['first_name'] or '-')}</b> "
                f"(@{esc(u['username'] or '-')})\n\nID: {u['user_id']} • "
                f"Saldo: {money(self.db.balance(tid, u['user_id']))}")
            rows.append([(f"👤 {u['first_name'] or u['user_id']}",
                          f"adm:user:{u['user_id']}")])
        if not users:
            lines.append("Ninguém aqui.")
        rows += pagination_rows(page, pages, f"adm2:userlist:{kind}")
        rows.append([("⬅️ Usuários", "adm2:users2")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- central de atendimento ADM -----------------------------------------
    def _adm2_support(self, ctx):
        tid = ctx.tenant["id"]
        open_c = self.db.one("SELECT COUNT(*) c FROM tickets WHERE "
                             "tenant_id=? AND status='open'", (tid,))["c"]
        closed_c = self.db.one("SELECT COUNT(*) c FROM tickets WHERE "
                               "tenant_id=? AND status!='open'", (tid,))["c"]
        group = self.db.tget(tid, "support_group") or "não configurado"
        return ctx.show(
            "🎧 <b>Central de atendimento</b>\n\n"
            f"🎫 Abertos: <b>{open_c}</b> • Encerrados: <b>{closed_c}</b>\n\n"
            f"👥 Grupo de suporte: {esc(group)}",
            [[("🎫 Tickets abertos", "adm:tickets"),
              ("✅ Tickets encerrados", "adm2:tickets:closed:1")],
             [("🔎 Buscar ticket", "adm2:ticketsearch")],
             [("📖 Editar instruções", "adm2:ticketinstructions"),
              ("🖼️ Imagem/GIF/vídeo", "adm2:ticketbanner")],
             [("👥 Configurar grupo", "adm2:supportgroup")],
             [("⬅️ ADM", "adm:home")]])

    def _adm2_tickets(self, ctx, status, page=1):
        tid = ctx.tenant["id"]
        where = "tenant_id=? AND status" + ("='open'" if status == "open"
                                           else "!='open'")
        total = self.db.one(f"SELECT COUNT(*) c FROM tickets WHERE {where}",
                            (tid,))["c"]
        page, pages, offset = page_window(total, page)
        tickets = self.db.q(
            f"SELECT * FROM tickets WHERE {where} ORDER BY id DESC "
            "LIMIT ? OFFSET ?", (tid, PAGE_SIZE, offset))
        lines = ["🎫 <b>Tickets encerrados</b>"]
        rows = []
        for t in tickets:
            lines.append(f"🎫 <b>Ticket #{t['id']}</b> — "
                         f"{esc(t['subject'] or 'geral')}\n\n"
                         f"Cliente: {t['user_id']}")
            rows.append([(f"🎫 Ticket #{t['id']}", f"adm:ticket:{t['id']}")])
        if not tickets:
            lines.append("Nenhum ticket aqui.")
        rows += pagination_rows(page, pages, f"adm2:tickets:{status}")
        rows.append([("⬅️ Central", "adm2:supportadm")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- pedidos por módulo ---------------------------------------------------
    def _adm2_orders_menu(self, ctx):
        tid = ctx.tenant["id"]
        lines = ["🛎️ <b>Pedidos por módulo</b>"]
        rows = []
        for module in tenant_modules(ctx.tenant):
            counts = {}
            for status in ORDER_LABEL:
                counts[status] = self.db.one(
                    "SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND "
                    "module=? AND status=?", (tid, module, status))["c"]
            lines.append(
                f"{MODULE_LABEL[module]}: ⏳ {counts['pending']} abertos • "
                f"✅ {counts['completed']} concluídos • "
                f"↩️ {counts['canceled']} estornados/cancelados")
            rows.append([
                (f"⏳ {MODULE_LABEL[module]} abertos",
                 f"adm2:ordlist:{module}:pending:1"),
                (f"✅ {MODULE_LABEL[module]} concluídos",
                 f"adm2:ordlist:{module}:completed:1")])
            rows.append([
                (f"↩️ {MODULE_LABEL[module]} estornados",
                 f"adm2:ordlist:{module}:canceled:1"),
                (f"🧾 Histórico {MODULE_LABEL[module]}",
                 f"adm2:ordlist:{module}:all:1")])
        auto = self.db.tget(tid, "auto_process") == "1"
        blocked = self.db.one("SELECT COUNT(*) c FROM blocked_numbers "
                              "WHERE tenant_id=?", (tid,))["c"]
        lines.append(f"🤖 Automação de pedidos reais: "
                     f"{'🟢 ativa' if auto else '⛔ inativa'} (conclui "
                     "recargas/gigas pendentes automaticamente)")
        rows.append([("🔎 Buscar pedido", "adm2:ordersearch"),
                     (f"🚫 Números bloqueados ({blocked})", "adm2:blocked")])
        rows.append([("🤖 Automação: " + ("desativar" if auto else "ativar"),
                      "adm2:automation")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n".join(lines), rows)

    def _adm2_orderlist(self, ctx, module, status, page=1):
        tid = ctx.tenant["id"]
        where = "tenant_id=? AND module=?"
        args = [tid, module]
        if status in ORDER_LABEL:
            where += " AND status=?"
            args.append(status)
        total = self.db.one(f"SELECT COUNT(*) c FROM orders WHERE {where}",
                            args)["c"]
        page, pages, offset = page_window(total, page)
        orders = self.db.q(
            f"SELECT * FROM orders WHERE {where} ORDER BY id DESC "
            "LIMIT ? OFFSET ?", args + [PAGE_SIZE, offset])
        label = ORDER_LABEL.get(status, "histórico")
        lines = [f"🛎️ <b>{MODULE_LABEL.get(module, module)} — {label}</b>"]
        rows = []
        for o in orders:
            lines.append(f"🧾 <b>Pedido #{o['id']}</b>\n\n"
                         f"{esc(o['title'])} — {money(o['price'])}\n\n"
                         f"Cliente: {o['user_id']}"
                         + (f"\n\n📱 {esc(o['phone'])}" if o["phone"] else ""))
            rows.append([(f"🧾 Pedido #{o['id']}", f"adm:order:{o['id']}")])
        if not orders:
            lines.append("Nenhum pedido aqui.")
        rows += pagination_rows(page, pages,
                                f"adm2:ordlist:{module}:{status}")
        rows.append([("⬅️ Pedidos", "adm2:ordersmod")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm2_blocked(self, ctx):
        tid = ctx.tenant["id"]
        numbers = self.db.q("SELECT * FROM blocked_numbers WHERE "
                            "tenant_id=? ORDER BY phone LIMIT 30", (tid,))
        lines = ["🚫 <b>Números bloqueados</b>\n\nEstes números não "
                 "recebem recarga/gigas nesta loja."]
        rows = []
        for n in numbers:
            lines.append(f"📱 {fmt_phone(n['phone'])}")
            rows.append([(f"✅ Desbloquear {fmt_phone(n['phone'])}",
                          f"adm2:blockdel:{n['phone']}")])
        if not numbers:
            lines.append("Nenhum número bloqueado.")
        rows.append([("➕ Bloquear número", "adm2:blockadd")])
        rows.append([("⬅️ Pedidos", "adm2:ordersmod")])
        return ctx.show("\n\n".join(lines), rows)

    # --- resumo diário ---------------------------------------------------------
    def daily_summary_text(self, tenant):
        tid = tenant["id"]
        today = now_iso()[:10]
        owner = tenant["owner_id"]
        new_verified = self.db.one(
            "SELECT COUNT(*) c FROM tenant_users WHERE tenant_id=? AND "
            "verified_at LIKE ? AND user_id!=?",
            (tid, today + "%", owner))["c"]
        total_verified = self.db.one(
            "SELECT COUNT(*) c FROM tenant_users WHERE tenant_id=? AND "
            "verified_at IS NOT NULL AND user_id!=?", (tid, owner))["c"]
        deposits = self.db.one(
            "SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM payments "
            "WHERE tenant_id=? AND status='paid' AND purpose='deposit' "
            "AND paid_at LIKE ? AND user_id!=?",
            (tid, today + "%", owner))
        direct = self.db.one(
            "SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM payments "
            "WHERE tenant_id=? AND status='paid' AND purpose='purchase' "
            "AND paid_at LIKE ? AND user_id!=?",
            (tid, today + "%", owner))
        return ("📅 <b>Resumo diário real</b>\n\n"
                f"✅ Novos verificados hoje: <b>{new_verified}</b>\n\n"
                f"👥 Total de verificados: <b>{total_verified}</b>\n\n"
                f"💳 Depósitos Pix hoje: <b>{deposits['c']}</b> "
                f"({money(deposits['s'])})\n\n"
                f"💳 Pix diretos hoje: <b>{direct['c']}</b> "
                f"({money(direct['s'])})\n\n"
                f"💰 Total Pix do dia: "
                f"<b>{money(deposits['s'] + direct['s'])}</b>\n\n"
                "Contagem só de clientes reais (ADM fora).")

    def _adm2_daily(self, ctx):
        tid = ctx.tenant["id"]
        auto = self.db.tget(tid, "daily_summary_on", "1") == "1"
        return ctx.show(
            self.daily_summary_text(ctx.tenant)
            + f"\n\n🕚 Envio automático 23h55: "
              f"{'🟢 ativo' if auto else '⛔ desativado'}",
            [[("🔄 Atualizar resumo", "adm2:daily")],
             [("⛔ Desativar envio 23h55" if auto
               else "✅ Ativar envio 23h55", "adm2:dailytoggle")],
             [("📊 Relatórios completos", "adm:stats")],
             [("⬅️ ADM", "adm:home")]])

    # --- personalização ---------------------------------------------------------
    def _adm2_personalize(self, ctx):
        tid = ctx.tenant["id"]
        hidden = set((self.db.tget(tid, "menu_hidden") or "").split(","))
        rows = []
        for key, label in MENU_TOGGLES:
            rows.append([(f"{'⛔ Oculto' if key in hidden else '🟢 Visível'}"
                          f" — {label}", f"adm2:menutoggle:{key}")])
        theme = self.db.tget(tid, "theme") == "natal"
        rows.append([("🎄 Tema Natal: " + ("desativar" if theme else "ativar"),
                      "adm2:theme")])
        rows.append([("✏️ Editar boas-vindas", "adm:welcome"),
                     ("📜 Regras por assunto", "adm2:rulesmenu")])
        rows.append([("🤖 Contratação de bots/serviços", "adm2:services"),
                     ("🤖 Outros bots — divulgação", "adm2:otherbots")])
        rows.append([("🧾 Comprovantes no canal", "adm:receipts"),
                     ("✏️ Textos e imagem", "adm:texts")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show(
            "🎨 <b>Personalização do bot</b>\n\n"
            "Botões do menu do cliente (toque para mostrar/ocultar), "
            "tema sazonal, boas-vindas, regras e divulgação:", rows)

    def _adm2_flashoffers(self, ctx):
        tid = ctx.tenant["id"]
        products = self.db.q(
            "SELECT * FROM products WHERE tenant_id=? AND active=1 AND "
            "promo_price>0 AND promo_price<price ORDER BY price LIMIT 30",
            (tid,))
        lines = ["⚡ <b>Ofertas relâmpago</b>\n\nProdutos com preço "
                 "promocional ativo. Edite a promoção em cada produto."]
        rows = []
        for p in products:
            lines.append(f"⚡ <b>{esc(p['name'])}</b>\n\n"
                         f"<s>{money(p['price'])}</s> → "
                         f"<b>{money(p['promo_price'])}</b>")
            rows.append([(f"⚙️ {p['name'][:28]}", f"adm:prod:{p['id']}")])
        if not products:
            lines.append("Nenhuma oferta ativa. Abra um produto e defina "
                         "o preço promocional.")
        rows.append([("📦 Produtos", "adm:products")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _adm2_operators(self, ctx):
        tid = ctx.tenant["id"]
        cats = self.db.q(
            "SELECT * FROM categories WHERE tenant_id=? AND module IN "
            "('recarga','gigas','sim') ORDER BY module,name", (tid,))
        lines = ["📡 <b>Operadoras</b>\n\nAtive/desative cada operadora "
                 "por módulo:"]
        rows = []
        for c in cats:
            lines.append(f"{MODULE_LABEL[c['module']]} — {esc(c['name'])}: "
                         f"{'🟢 ativa' if c['active'] else '⛔ oculta'}")
            rows.append([(f"{'⛔ Ocultar' if c['active'] else '✅ Mostrar'} "
                          f"{MODULE_LABEL[c['module']]} {c['name']}",
                          f"adm2:optoggle:{c['id']}")])
        rows.append([("⬅️ ADM", "adm:home")])
        return ctx.show("\n\n".join(lines), rows)

    # --- backup criptografado do tenant -----------------------------------------
    def _tenant_backup_key(self, tenant):
        key = self.db.tget(tenant["id"], "backup_key_enc")
        if key:
            try:
                return self.db.decrypt(key)
            except Exception:
                pass
        key = Fernet.generate_key().decode()
        self.db.tset(tenant["id"], "backup_key_enc", self.db.encrypt(key))
        return key

    def _tenant_backup_payload(self, tenant):
        tid = tenant["id"]
        db = self.db
        stock = []
        for item in db.q("SELECT * FROM stock WHERE tenant_id=? AND "
                         "status='available'", (tid,)):
            try:
                content = db.decrypt(item["content_enc"])
                extra = json.loads(db.decrypt(item["extra_enc"])) \
                    if item["extra_enc"] else {}
            except Exception:
                continue
            stock.append({"product_id": item["product_id"], "kind":
                          item["kind"], "file_id": item["file_id"],
                          "content": content, "extra": extra})
        return {
            "tenant_id": tid, "gerado_em": now_iso(),
            "categorias": [dict(r) for r in db.q(
                "SELECT id,module,name,active,sort FROM categories WHERE "
                "tenant_id=?", (tid,))],
            "produtos": [dict(r) for r in db.q(
                "SELECT id,module,category,name,description,price,"
                "promo_price,delivery,operator,validity,recharge_amount,"
                "active,bonus_text,ask_info FROM products WHERE "
                "tenant_id=?", (tid,))],
            "estoque": stock,
            "cupons": [dict(r) for r in db.q(
                "SELECT code,kind,value,max_uses,uses,active FROM coupons "
                "WHERE tenant_id=?", (tid,))],
            "brindes": [dict(r) for r in db.q(
                "SELECT code,amount,status,max_uses,uses,module FROM "
                "gift_codes WHERE tenant_id=?", (tid,))],
            "clientes": [dict(r) for r in db.q(
                "SELECT user_id,username,first_name,banned,announce_optin,"
                "verified_at,first_seen,last_seen FROM tenant_users WHERE "
                "tenant_id=?", (tid,))],
            "carteiras": [dict(r) for r in db.q(
                "SELECT user_id,module,balance FROM wallets WHERE "
                "tenant_id=?", (tid,))],
            "pedidos": [dict(r) for r in db.q(
                "SELECT user_id,product_id,module,title,price,status,phone,"
                "created_at,finished_at,coupon_code,discount,"
                "payment_method FROM orders WHERE tenant_id=?", (tid,))],
            "configuracoes": {r["k"]: r["v"] for r in db.q(
                "SELECT k,v FROM tenant_settings WHERE tenant_id=? AND "
                "k NOT LIKE 'pix:%' AND k!='backup_key_enc' AND "
                "k!='pix_webhook_secret'", (tid,))},
        }

    def _adm2_backup_menu(self, ctx):
        tid = ctx.tenant["id"]
        auto = self.db.tget(tid, "tenant_backup_auto", "1") == "1"
        return ctx.show(
            "💾 <b>Backup e restauração da loja</b>\n\n"
            "Backup criptografado só dos dados desta loja (catálogo, "
            "estoque, clientes, carteiras, pedidos e configurações).\n\n"
            f"🕒 Backup automático diário (03h Brasília): "
            f"{'🟢 ativo' if auto else '⛔ desativado'}",
            [[("💾 Gerar backup agora", "adm2:backupgen")],
             [("♻️ Restaurar backup", "adm2:restore")],
             [("🔑 Chave de recuperação", "adm2:backupkey")],
             [("⛔ Desativar backup automático" if auto
               else "✅ Ativar backup automático", "adm2:backupauto")],
             [("⬅️ ADM", "adm:home")]])

    def _adm2_backup_generate(self, ctx, automatic=False):
        tenant = ctx.tenant
        key = self._tenant_backup_key(tenant)
        payload = json.dumps(self._tenant_backup_payload(tenant),
                             ensure_ascii=False).encode()
        blob = Fernet(key.encode()).encrypt(payload)
        try:
            ctx.client.send_document_bytes(
                ctx.chat_id, "backup-loja-criptografado.bin", blob,
                "💾 Backup criptografado da loja"
                + (" (automático)" if automatic else "")
                + ". Guarde junto com a chave de recuperação.",
                content_type="application/octet-stream")
        except TelegramError:
            return ctx.show("⚠️ Não consegui enviar o backup.")
        if automatic:
            return None
        return ctx.show("💾 Backup gerado e enviado aqui.",
                        [[("⬅️ Backup", "adm2:backupmenu")]])

    def _adm2_restore_apply(self, ctx):
        state, data = self.db.session("tenant", ctx.tenant["id"],
                                      ctx.user_id)
        payload = data.get("restore_payload")
        if not payload:
            return ctx.show("Nenhum backup aguardando confirmação.",
                            [[("⬅️ Backup", "adm2:backupmenu")]])
        tid = ctx.tenant["id"]
        db = self.db
        if payload.get("tenant_id") != tid:
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("⚠️ Este backup é de outra loja e não pode "
                            "ser restaurado aqui.")
        with db.lock:
            for table in ("stock", "products", "categories", "coupons",
                          "gift_codes", "wallets", "orders",
                          "tenant_users"):
                db.conn.execute(f"DELETE FROM {table} WHERE tenant_id=?",
                                (tid,))
            for c in payload.get("categorias", []):
                db.conn.execute(
                    "INSERT INTO categories(id,tenant_id,module,name,"
                    "active,sort,created_at) VALUES(?,?,?,?,?,?,?)",
                    (c["id"], tid, c["module"], c["name"], c["active"],
                     c.get("sort") or 0, now_iso()))
            for p in payload.get("produtos", []):
                db.conn.execute(
                    "INSERT INTO products(id,tenant_id,module,category,"
                    "name,description,price,promo_price,delivery,operator,"
                    "validity,recharge_amount,active,bonus_text,ask_info) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p["id"], tid, p["module"], p["category"], p["name"],
                     p["description"], p["price"], p.get("promo_price") or 0,
                     p["delivery"], p["operator"], p["validity"],
                     p["recharge_amount"], p["active"],
                     p.get("bonus_text") or "", p.get("ask_info") or ""))
            for item in payload.get("estoque", []):
                db.conn.execute(
                    "INSERT INTO stock(tenant_id,product_id,content_enc,"
                    "created_at,kind,file_id,extra_enc) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (tid, item["product_id"],
                     db.encrypt(item.get("content") or ""), now_iso(),
                     item.get("kind") or "text", item.get("file_id") or "",
                     db.encrypt(json.dumps(item.get("extra") or {}))))
            for c in payload.get("cupons", []):
                db.conn.execute(
                    "INSERT INTO coupons(tenant_id,code,kind,value,"
                    "max_uses,uses,active) VALUES(?,?,?,?,?,?,?)",
                    (tid, c["code"], c["kind"], c["value"], c["max_uses"],
                     c["uses"], c["active"]))
            for g in payload.get("brindes", []):
                db.conn.execute(
                    "INSERT INTO gift_codes(tenant_id,code,amount,status,"
                    "max_uses,uses,module) VALUES(?,?,?,?,?,?,?)",
                    (tid, g["code"], g["amount"], g["status"],
                     g.get("max_uses") or 1, g.get("uses") or 0,
                     g.get("module") or "store"))
            for u in payload.get("clientes", []):
                db.conn.execute(
                    "INSERT INTO tenant_users(tenant_id,user_id,username,"
                    "first_name,banned,announce_optin,verified_at,"
                    "first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?)",
                    (tid, u["user_id"], u["username"], u["first_name"],
                     u["banned"], u.get("announce_optin", 1),
                     u.get("verified_at"), u.get("first_seen"),
                     u.get("last_seen")))
            for w in payload.get("carteiras", []):
                db.conn.execute(
                    "INSERT INTO wallets(tenant_id,user_id,module,balance) "
                    "VALUES(?,?,?,?)",
                    (tid, w["user_id"], w.get("module") or "store",
                     w["balance"]))
            for o in payload.get("pedidos", []):
                db.conn.execute(
                    "INSERT INTO orders(tenant_id,user_id,product_id,"
                    "module,title,price,status,phone,created_at,"
                    "finished_at,coupon_code,discount,payment_method) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, o["user_id"], o["product_id"], o["module"],
                     o["title"], o["price"], o["status"], o["phone"],
                     o["created_at"], o["finished_at"],
                     o.get("coupon_code") or "", o.get("discount") or 0,
                     o.get("payment_method") or "saldo"))
            for k, v in (payload.get("configuracoes") or {}).items():
                db.conn.execute(
                    "INSERT INTO tenant_settings(tenant_id,k,v) "
                    "VALUES(?,?,?) ON CONFLICT(tenant_id,k) DO UPDATE "
                    "SET v=excluded.v", (tid, k, v))
            db.conn.commit()
        db.clear_session("tenant", tid, ctx.user_id)
        return ctx.show("♻️ <b>Backup restaurado!</b>\n\nCatálogo, "
                        "estoque, clientes, carteiras e pedidos voltaram "
                        "ao ponto do backup.",
                        [[("⬅️ ADM", "adm:home")]])

    def _adm2_order_fail(self, ctx, order_id, kind):
        """Queimado/inativo/não foi possível: cancela, estorna p/ carteira
        do módulo, bloqueia o número pelo prazo e avisa o cliente."""
        from datetime import datetime, timedelta, timezone
        order = self._order(ctx, order_id)
        if not order or order["status"] not in ("pending", "processing"):
            return ctx.show("Pedido não está mais aberto.")
        labels = {"burned": ("🔥 queimado", 30),
                  "inactive": ("🔴 inativo", 30),
                  "unable": ("⚠️ não foi possível", 15)}
        label, days = labels.get(kind, labels["unable"])
        cur = self.db.x(
            "UPDATE orders SET status='canceled', finished_at=? WHERE "
            "id=? AND status IN ('pending','processing')",
            (now_iso(), order_id))
        if cur.rowcount != 1:
            return ctx.show("Pedido não está mais aberto.")
        self.db.credit(ctx.tenant["id"], order["user_id"], order["price"],
                       f"Estorno pedido #{order_id} ({label})",
                       f"REFUND{order_id}", module=order["module"])
        if order["phone"] and order["module"] in ("recarga", "gigas"):
            expires = (datetime.now(timezone.utc)
                       + timedelta(days=days)).isoformat(timespec="seconds")
            self.db.x(
                "INSERT INTO blocked_numbers(tenant_id,phone,created_at,"
                "expires_at,reason) VALUES(?,?,?,?,?) ON CONFLICT"
                "(tenant_id,phone) DO UPDATE SET expires_at="
                "excluded.expires_at, reason=excluded.reason",
                (ctx.tenant["id"], order["phone"], now_iso(), expires,
                 label))
        try:
            ctx.client.send_message(
                order["user_id"],
                f"⚠️ <b>Pedido #{order_id}: {label}</b>\n\n"
                f"{esc(order['title'])}\n\n"
                f"O valor de <b>{money(order['price'])}</b> voltou para "
                "a sua carteira.")
        except TelegramError:
            pass
        return ctx.show(f"✅ Pedido #{order_id} marcado como {label}, "
                        "valor estornado para a carteira do cliente.",
                        [[("⬅️ Pedidos", "adm2:ordersmod")]])

    # --- textos adm2 -------------------------------------------------------------
    def _adm2_text(self, ctx, state, data):
        db, tenant, tid, text = self.db, ctx.tenant, ctx.tenant["id"], ctx.text
        if state == "adm2_sequences":
            nums = re.findall(r"\d+", text)
            if len(nums) < 2:
                return ctx.show("Envie no formato: <code>1000 5000</code>")
            db.tset(tid, "order_seq_offset", nums[0])
            db.tset(tid, "pix_seq_offset", nums[1])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("🔢 Numeração atualizada.",
                            [[("⬅️ Financeiro", "adm2:finance")]])
        if state == "adm2_balpromo":
            parts = text.replace(",", ".").split()
            minimum = parse_money(parts[0]) if parts else None
            try:
                mult = int(parts[1]) if len(parts) > 1 else 0
            except ValueError:
                mult = 0
            if not minimum or mult < 2 or mult > 10:
                return ctx.show("Envie ex.: <code>15 2</code> (mínimo e "
                                "multiplicador de 2 a 10).")
            tier = data.get("tier", "1")
            db.tset(tid, f"balance_promo{tier}_min", str(minimum))
            db.tset(tid, f"balance_promo{tier}_mult", str(mult))
            db.tset(tid, f"balance_promo{tier}_on", "1")
            db.clear_session("tenant", tid, ctx.user_id)
            return self._adm2_balpromo(ctx)
        if state == "adm2_ticketsearch":
            db.clear_session("tenant", tid, ctx.user_id)
            digits = re.sub(r"\D", "", text)
            ticket = None
            if digits:
                ticket = db.one("SELECT * FROM tickets WHERE tenant_id=? "
                                "AND (id=? OR user_id=?) ORDER BY id DESC",
                                (tid, int(digits), int(digits)))
            if not ticket:
                return ctx.show("Ticket não encontrado.",
                                [[("⬅️ Central", "adm2:supportadm")]])
            return self._adm_ticket_view(ctx, ticket["id"])
        if state == "adm2_ticketinstructions":
            db.tset(tid, "ticket_instructions", text.strip()[:2000])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("📖 Instruções atualizadas.",
                            [[("⬅️ Central", "adm2:supportadm")]])
        if state == "adm2_ticketbanner":
            if text.strip() == "-":
                db.tset(tid, "ticket_banner", "")
            elif ctx.photo_file_id:
                db.tset(tid, "ticket_banner", ctx.photo_file_id)
            elif getattr(ctx, "animation_file_id", ""):
                db.tset(tid, "ticket_banner",
                        "anim:" + ctx.animation_file_id)
            elif getattr(ctx, "video_file_id", ""):
                db.tset(tid, "ticket_banner", "video:" + ctx.video_file_id)
            else:
                return ctx.show("Envie imagem, GIF ou vídeo (ou -):")
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("🖼️ Mídia da central atualizada.",
                            [[("⬅️ Central", "adm2:supportadm")]])
        if state == "adm2_supportgroup":
            db.tset(tid, "support_group",
                    "" if text.strip() == "-" else text.strip())
            db.clear_session("tenant", tid, ctx.user_id)
            return self._adm2_support(ctx)
        if state == "adm2_ordersearch":
            db.clear_session("tenant", tid, ctx.user_id)
            digits = re.sub(r"\D", "", text)
            order = db.one("SELECT * FROM orders WHERE tenant_id=? AND "
                           "id=?", (tid, int(digits))) if digits else None
            if not order:
                return ctx.show("Pedido não encontrado.",
                                [[("⬅️ Pedidos", "adm2:ordersmod")]])
            return self._adm_order_detail(ctx, order["id"])
        if state == "adm2_blockadd":
            from .common import clean_phone
            phone = clean_phone(text)
            if not phone:
                return ctx.show("Número inválido. Envie com DDD:")
            db.x("INSERT OR IGNORE INTO blocked_numbers(tenant_id,phone,"
                 "created_at) VALUES(?,?,?)", (tid, phone, now_iso()))
            db.clear_session("tenant", tid, ctx.user_id)
            return self._adm2_blocked(ctx)
        if state in ("adm2_services", "adm2_otherbots"):
            key = ("services_text" if state == "adm2_services"
                   else "other_bots_text")
            db.tset(tid, key, "" if text.strip() == "-"
                    else text.strip()[:2000])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("🤖 Texto atualizado.",
                            [[("⬅️ Personalização", "adm2:personalize")]])
        if state == "adm2_rules":
            subject = data.get("subject", "geral")
            db.tset(tid, f"rules_{subject}", text.strip()[:4000])
            if subject == "geral":
                db.tset(tid, "rules", text.strip()[:4000])
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("📜 Regras atualizadas.",
                            [[("⬅️ Personalização", "adm2:personalize")]])
        if state == "adm2_catstock":
            return self._adm2_catstock_apply(ctx, data, text)
        if state == "adm2_restore":
            return self._adm2_restore_receive(ctx)
        return self._adm_home(ctx)

    def _adm2_catstock_apply(self, ctx, data, text):
        db, tid = self.db, ctx.tenant["id"]
        cat = db.one("SELECT * FROM categories WHERE id=? AND tenant_id=?",
                     (data.get("category_id"), tid))
        if not cat:
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("Categoria não encontrada.")
        content = text
        if ctx.document_file_id:
            try:
                content = ctx.client.download_file(
                    ctx.document_file_id).decode("utf-8", "ignore")
            except Exception:
                return ctx.show("⚠️ Não consegui baixar o arquivo.")
        blocks = re.split(r"^===\s*(.+?)\s*===\s*$", content,
                          flags=re.MULTILINE)
        added, missing = 0, []
        # blocks: [pre, nome, corpo, nome, corpo...]
        for i in range(1, len(blocks) - 1, 2):
            name, body = blocks[i].strip(), blocks[i + 1]
            product = db.one(
                "SELECT * FROM products WHERE tenant_id=? AND category=? "
                "AND lower(name)=lower(?)", (tid, cat["name"], name))
            if not product:
                missing.append(name)
                continue
            for line in body.splitlines():
                line = line.strip()
                if line:
                    db.x("INSERT INTO stock(tenant_id,product_id,"
                         "content_enc,created_at) VALUES(?,?,?,?)",
                         (tid, product["id"], db.encrypt(line), now_iso()))
                    added += 1
            db.x("UPDATE products SET delivery='auto' WHERE id=?",
                 (product["id"],))
        db.clear_session("tenant", tid, ctx.user_id)
        msg = f"📥 <b>Estoque geral abastecido!</b>\n\n{added} item(ns) " \
              f"adicionado(s) na categoria {esc(cat['name'])}."
        if missing:
            msg += ("\n\n⚠️ Produtos não encontrados: "
                    + esc(", ".join(missing)))
        return ctx.show(msg, [[("⬅️ Catálogo", "adm:catalog")]])

    def _adm2_restore_receive(self, ctx):
        db, tid = self.db, ctx.tenant["id"]
        blob = None
        if ctx.document_file_id:
            try:
                blob = ctx.client.download_file(ctx.document_file_id)
            except Exception:
                blob = None
        if not blob:
            return ctx.show("Envie o arquivo de backup (.bin) como "
                            "documento:")
        key = self._tenant_backup_key(ctx.tenant)
        try:
            payload = json.loads(Fernet(key.encode()).decrypt(blob))
        except (InvalidToken, ValueError):
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("⚠️ Não consegui abrir este backup com a "
                            "chave desta loja. Confira o arquivo.",
                            [[("⬅️ Backup", "adm2:backupmenu")]])
        if payload.get("tenant_id") != tid:
            db.clear_session("tenant", tid, ctx.user_id)
            return ctx.show("⚠️ Este backup é de outra loja.")
        db.set_session("tenant", tid, ctx.user_id, "adm2_restore_confirm",
                       {"restore_payload": payload})
        return ctx.show(
            "♻️ <b>Confirmar restauração?</b>\n\n"
            f"Backup de {(payload.get('gerado_em') or '')[:16]} com "
            f"{len(payload.get('produtos', []))} produtos, "
            f"{len(payload.get('clientes', []))} clientes e "
            f"{len(payload.get('pedidos', []))} pedidos.\n\n"
            "⚠️ Isso substitui os dados atuais desta loja.",
            [[("✅ Sim, restaurar", "adm2:restoreyes")],
             [("❌ Cancelar", "adm2:backupmenu")]])

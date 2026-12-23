"""Painel "Pagamentos e Gateways" (bot principal e ADM de cada cliente).

O mesmo comportamento nos dois escopos, com dados totalmente isolados:
- escopo 0  = bot principal (taxa de ativação, conta da dona)
- escopo >0 = bot do cliente (depósitos da loja, conta do próprio dono)

Somente MisticPay, Mercado Pago e WyzeCash. Credenciais ficam
criptografadas (Fernet) e só aparecem mascaradas; "ver por 30 segundos"
mostra o valor numa mensagem que se apaga sozinha.

Webhook Pix exclusivo por escopo (URL secreta própria de cada um):
- master:  PUBLIC_URL/pix/master/<segredo>
- cliente: PUBLIC_URL/pix/tenant/<id>/<segredo próprio>
O segredo fica criptografado no banco e nunca vai para log. O callback
só dispara a consulta ao provedor dos pagamentos pendentes daquele
escopo — o corpo do callback NUNCA credita nada: a confirmação é sempre
consultando a API do provedor com as credenciais do dono e casando
referência/valor. Conhecer a URL, portanto, não permite falsificar um
pagamento. Além do webhook, o poller confirma pendentes a cada 20s.
"""
import hmac
import logging
import secrets
import threading
from datetime import timezone
from zoneinfo import ZoneInfo

from . import pix
from .common import (PAGE_SIZE, esc, money, page_window, pagination_rows,
                     parse_iso, parse_page)

log = logging.getLogger("painel.gateways")

# gateway -> campo -> (rótulo, padrão esperado, ajuda)
FIELD_META = {
    "MISTIC": {
        "clientId": (
            "Client ID", "pk_...",
            "API → Chaves de Acesso. Use a chave pública do par atual; "
            "ci_ é legado e é recusado."),
        "clientSecret": (
            "Client Secret", "sk_...",
            "Chave secreta do mesmo par pk_/sk_. Escopos "
            "TRANSACTION_CREATE e TRANSACTION_READ. cs_ é legado e é recusado."),
    },
    "MERCADO": {
        "accessToken": (
            "Access Token", "APP_USR-...",
            "Mercado Pago → Suas integrações → sua aplicação → Credenciais "
            "de produção → Access Token (começa com APP_USR-)."),
    },
    "WYZE": {
        "apiKey": (
            "API Key", "chave da API",
            "WyzeCash → painel da sua conta → API → gere/copie a sua "
            "chave de API (API Key)."),
    },
}

# tempo que a mensagem com a credencial aberta fica visível
VIEW_SECONDS = 30


def mask_credential(value):
    """pk_145c8••••••a01d — início e fim, miolo escondido."""
    v = str(value or "")
    if not v:
        return ""
    if len(v) > 14:
        return v[:8] + "••••••" + v[-4:]
    if len(v) > 6:
        return v[:3] + "••••••" + v[-2:]
    return "••••••"


class GatewayMixin:
    # --- armazenamento por escopo -----------------------------------------
    def _gw_get(self, scope, key, default=""):
        if scope == 0:
            return self.db.get(key, default)
        return self.db.tget(scope, key, default)

    def _gw_set(self, scope, key, value):
        if scope == 0:
            self.db.set(key, value)
        else:
            self.db.tset(scope, key, value)

    def _gw_active_key(self, scope):
        return "master_gateway" if scope == 0 else "gateway"

    def _gw_cred_key(self, scope, gateway, field):
        if scope == 0:
            return f"master_pix:{gateway}:{field}"
        return f"pix:{gateway}:{field}"

    def gw_active(self, scope):
        g = self._gw_get(scope, self._gw_active_key(scope)) or ""
        return g if g in pix.GATEWAYS else ""

    def gw_creds(self, scope, gateway):
        creds = {}
        for field in pix.GATEWAYS[gateway][1]:
            v = self._gw_get(scope, self._gw_cred_key(scope, gateway, field))
            try:
                creds[field] = self.db.decrypt(v) if v else ""
            except Exception:
                creds[field] = ""
        return creds

    def gw_configured(self, scope, gateway):
        return all(self.gw_creds(scope, gateway).values())

    def gw_ready(self, scope):
        g = self.gw_active(scope)
        return bool(g and self.gw_configured(scope, g))

    # compatibilidade com o código existente (master/tenant)
    def master_gateway(self):
        return self.gw_active(0)

    def master_creds(self, gateway):
        return self.gw_creds(0, gateway)

    def master_gateway_ready(self):
        return self.gw_ready(0)

    def tenant_gateway(self, tenant_id):
        return self.gw_active(tenant_id)

    def tenant_creds(self, tenant_id, gateway):
        return self.gw_creds(tenant_id, gateway)

    def tenant_gateway_ready(self, tenant_id):
        return self.gw_ready(tenant_id)

    # --- webhook Pix exclusivo por escopo ----------------------------------
    def pix_webhook_secret(self, scope, create=True):
        """Segredo da URL de webhook Pix do escopo (criptografado no banco)."""
        raw = self._gw_get(scope, "pix_webhook_secret")
        if raw:
            try:
                return self.db.decrypt(raw)
            except Exception:
                return ""
        if not create:
            return ""
        secret = secrets.token_urlsafe(32)
        self._gw_set(scope, "pix_webhook_secret", self.db.encrypt(secret))
        return secret

    def pix_webhook_url(self, scope):
        if not self.public_url:
            return ""
        secret = self.pix_webhook_secret(scope)
        if scope == 0:
            return f"{self.public_url}/pix/master/{secret}"
        return f"{self.public_url}/pix/tenant/{scope}/{secret}"

    def pix_webhook_secret_valid(self, scope, presented):
        expected = self.pix_webhook_secret(scope, create=False)
        return bool(expected and presented
                    and hmac.compare_digest(str(presented), expected))

    def rotate_pix_webhook_secret(self, scope):
        secret = secrets.token_urlsafe(32)
        self._gw_set(scope, "pix_webhook_secret", self.db.encrypt(secret))
        return secret

    # --- telas --------------------------------------------------------------
    def _gw_prefix(self, scope):
        return "a:" if scope == 0 else "adm:"

    def _gw_home_cb(self, scope):
        return "a:home" if scope == 0 else "adm:home"

    def gateway_panel(self, ctx, scope):
        p = self._gw_prefix(scope)
        active = self.gw_active(scope)
        active_name = pix.GATEWAYS[active][0] if active else "nenhum"
        rows, row = [], []
        for gateway, (name, _fields) in pix.GATEWAYS.items():
            if gateway == active:
                label = f"✅ {name}"
            elif self.gw_configured(scope, gateway):
                label = f"🔑 {name}"
            else:
                label = f"⚪ {name}"
            row.append((label, f"{p}gw:{gateway}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([("💸 Pix pagos", f"{p}gwpix")])
        rows.append([("⬅️ ADM", self._gw_home_cb(scope))])
        scope_text = ("Recebe a <b>taxa de ativação</b> dos bots na sua conta."
                      if scope == 0 else
                      "Recebe os <b>depósitos Pix</b> dos seus clientes na "
                      "<b>sua</b> conta — o dinheiro cai direto para você.")
        ctx.show(
            "💳 <b>PAGAMENTOS E GATEWAYS</b>\n\n"
            f"Ativo: <b>{esc(active_name)}</b>\n\n"
            f"{scope_text}\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "✅ ativo\n\n"
            "🔑 configurado\n\n"
            "⚪ não configurado\n\n"
            "Toque em um gateway para ver as credenciais, o webhook e ativar.",
            rows)

    def gateway_detail(self, ctx, scope, gateway, notice=""):
        if gateway not in pix.GATEWAYS:
            return self.gateway_panel(ctx, scope)
        p = self._gw_prefix(scope)
        name, fields = pix.GATEWAYS[gateway]
        active = self.gw_active(scope) == gateway
        configured = self.gw_configured(scope, gateway)
        creds = self.gw_creds(scope, gateway)
        status = ("✅ <b>Ativo</b> — é este gateway que está recebendo."
                  if active else
                  "🔑 Configurado, mas não ativo." if configured else
                  "⚪ Não configurado ainda.")
        lines = [f"🏦 <b>{esc(name)}</b>", status, ""]
        for field in fields:
            label, pattern, help_text = FIELD_META[gateway][field]
            value = creds.get(field) or ""
            shown = (f"<code>{esc(mask_credential(value))}</code>" if value
                     else "<i>não configurado</i>")
            lines.append(f"<b>{esc(label)}</b> • {esc(pattern)}")
            lines.append(shown)
            lines.append(esc(help_text))
            lines.append("")
        lines.append("Selecione uma credencial para consultar ou editar.")
        rows = []
        for field in fields:
            label = FIELD_META[gateway][field][0]
            rows.append([(f"🔑 {label.upper()}", f"{p}gwfield:{gateway}:{field}")])
        rows.append([("🔗 Configurar webhook", f"{p}gwhook:{gateway}")])
        if active:
            rows.append([("⛔ Desativar", f"{p}gwdeact:{gateway}")])
        else:
            rows.append([("✅ Ativar este gateway", f"{p}gwact:{gateway}")])
        rows.append([("💸 Pix pagos", f"{p}gwpix")])
        rows.append([("⬅️ Gateways", f"{p}gateway")])
        text = (notice + "\n\n" if notice else "") + "\n".join(lines)
        ctx.show(text, rows)

    def gateway_field(self, ctx, scope, gateway, field, notice=""):
        if gateway not in pix.GATEWAYS or field not in pix.GATEWAYS[gateway][1]:
            return self.gateway_panel(ctx, scope)
        p = self._gw_prefix(scope)
        name = pix.GATEWAYS[gateway][0]
        label, pattern, help_text = FIELD_META[gateway][field]
        value = self.gw_creds(scope, gateway).get(field) or ""
        shown = (f"<code>{esc(mask_credential(value))}</code>" if value
                 else "<i>não configurado</i>")
        rows = [[(("✏️ Editar" if value else "⚙️ Configurar"),
                  f"{p}gwedit:{gateway}:{field}")]]
        if value:
            rows.append([(f"👁️ Ver por {VIEW_SECONDS} segundos",
                          f"{p}gwview:{gateway}:{field}")])
            rows.append([("🗑️ Excluir", f"{p}gwdel:{gateway}:{field}")])
        rows.append([("⬅️ " + name, f"{p}gw:{gateway}")])
        text = ((notice + "\n\n") if notice else "") + (
            f"🔑 <b>{esc(name)} — {esc(label)}</b> • {esc(pattern)}\n\n"
            f"{shown}\n\n{esc(help_text)}\n\n"
            "🔒 A credencial fica criptografada e só aparece mascarada. "
            "Ao enviar um valor novo, a sua mensagem é apagada na hora.")
        ctx.show(text, rows)

    def gateway_webhook(self, ctx, scope, gateway, notice=""):
        if gateway not in pix.GATEWAYS:
            return self.gateway_panel(ctx, scope)
        p = self._gw_prefix(scope)
        name = pix.GATEWAYS[gateway][0]
        url = self.pix_webhook_url(scope)
        rows = []
        if url:
            rows.append([("📋 COPIAR WEBHOOK", "copy:" + url)])
        rows.append([("♻️ Gerar novo segredo (invalida a URL atual)",
                      f"{p}gwhooknew:{gateway}")])
        rows.append([("⬅️ " + name, f"{p}gw:{gateway}")])
        url_text = (f"<code>{esc(url)}</code>" if url else
                    "<i>URL disponível quando o serviço estiver com domínio "
                    "público (PUBLIC_URL) configurado.</i>")
        scope_text = ("Esta URL é <b>exclusiva do bot principal</b>."
                      if scope == 0 else
                      "Esta URL é <b>exclusiva do seu bot</b> — cada cliente "
                      "tem a sua, com segredo próprio. Ela não mostra nada "
                      "dos outros bots nem do painel.")
        text = ((notice + "\n\n") if notice else "") + (
            f"🔗 <b>CONFIGURAR WEBHOOK • {esc(name)}</b>\n\n"
            f"{url_text}\n\n"
            "1️⃣ Copie a URL acima.\n\n"
            "2️⃣ No painel oficial do gateway, abra "
            "<b>Webhooks/Notificações</b> e cadastre a URL HTTPS.\n\n"
            "3️⃣ Selecione os eventos de pagamento/cobrança confirmada.\n\n"
            "4️⃣ Se houver segredo de assinatura, copie-o para o campo "
            "correspondente.\n\n"
            "5️⃣ Faça um teste de baixo valor para confirmar.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            f"{scope_text}\n\n"
            "🔒 <b>Segurança:</b> o aviso do gateway só faz o bot "
            "<b>consultar a API do provedor</b> com as suas credenciais e "
            "conferir referência e valor — o bot nunca credita pelo "
            "conteúdo do aviso. Ou seja: mesmo quem conhecer esta URL "
            "<b>não consegue falsificar um pagamento</b>. E, se o aviso "
            "não chegar, a confirmação automática por consulta continua "
            "funcionando do mesmo jeito.")
        ctx.show(text, rows)

    def gateway_paid_list(self, ctx, scope, page=1):
        p = self._gw_prefix(scope)
        if scope == 0:
            where, args = "p.purpose='activation' AND p.status='paid'", ()
            title = "💸 <b>Pix pagos — taxas de ativação</b>"
            empty = "Nenhuma taxa paga ainda."
        else:
            where = "p.purpose='deposit' AND p.tenant_id=? AND p.status='paid'"
            args = (scope,)
            title = "💸 <b>Pix pagos — depósitos da sua loja</b>"
            empty = "Nenhum depósito Pix confirmado ainda."
        total = self.db.one(
            f"SELECT COUNT(*) c FROM payments p WHERE {where}", args)["c"]
        page, pages, offset = page_window(total, page)
        payments = self.db.q(
            "SELECT p.*, t.username AS target_username FROM payments p "
            "LEFT JOIN tenants t ON t.id=p.target_tenant_id "
            f"WHERE {where} ORDER BY p.paid_at DESC, p.id DESC "
            "LIMIT ? OFFSET ?", args + (PAGE_SIZE, offset))
        lines = [title]
        for pay in payments:
            when = parse_iso(pay["paid_at"])
            when_text = (when.astimezone(ZoneInfo("America/Sao_Paulo"))
                         .strftime("%d/%m/%Y %H:%M") if when else "-")
            gateway = pix.GATEWAYS.get(pay["gateway"], (pay["gateway"] or "-",))[0]
            extra = (f"\n\nBot: @{esc(pay['target_username'])}"
                     if pay["target_username"] else "")
            proc = pay["processing_fee"] if "processing_fee" in pay.keys() else 0
            if scope == 0 and proc:
                extra += (f"\n\nAtivação: {money(pay['amount'] - proc)} + "
                          f"processamento: {money(proc)}")
            lines.append(f"✅ <b>{money(pay['amount'])}</b>\n\n"
                         f"Data: {when_text}\n\n"
                         f"Gateway: {esc(gateway)}{extra}\n\n"
                         f"Referência: <code>{esc(pay['ref'])}</code>")
        if not payments:
            lines.append(empty)
        rows = pagination_rows(page, pages, f"{p}gwpix")
        rows.append([("⬅️ Gateways", f"{p}gateway")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    # --- ações (callbacks) ---------------------------------------------------
    def handle_gateway_callback(self, ctx, scope, cb):
        """True se o callback era do painel de gateways."""
        p = self._gw_prefix(scope)
        if cb == f"{p}gateway":
            self.gateway_panel(ctx, scope)
            return True
        if cb == f"{p}gwpix" or cb.startswith(f"{p}gwpix:"):
            self.gateway_paid_list(ctx, scope, parse_page(cb.split(":"), 2))
            return True
        parts = cb.split(":")
        # master: a:gw:... (3+ partes) | tenant: adm:gw:... (3+ partes)
        if len(parts) < 3 or parts[1] not in (
                "gw", "gwfield", "gwedit", "gwdel", "gwdelyes", "gwview",
                "gwviewdel", "gwact", "gwdeact", "gwhook", "gwhooknew",
                "gwhooknewyes"):
            return False
        action = parts[1]
        if action == "gwviewdel":
            if ctx.message_id:
                ctx.client.delete_message(ctx.chat_id, ctx.message_id)
            gateway = parts[2] if len(parts) > 2 else ""
            if gateway in pix.GATEWAYS:
                self.gateway_detail(ctx, scope, gateway,
                                    notice="🗑️ Mensagem com a credencial apagada.")
            else:
                self.gateway_panel(ctx, scope)
            return True
        gateway = parts[2]
        if gateway not in pix.GATEWAYS:
            self.gateway_panel(ctx, scope)
            return True
        field = parts[3] if len(parts) > 3 else ""
        name = pix.GATEWAYS[gateway][0]
        if action == "gw":
            self.gateway_detail(ctx, scope, gateway)
        elif action == "gwfield":
            self.gateway_field(ctx, scope, gateway, field)
        elif action == "gwedit":
            if field not in pix.GATEWAYS[gateway][1]:
                self.gateway_detail(ctx, scope, gateway)
                return True
            label, pattern, help_text = FIELD_META[gateway][field]
            state = "admin_gw_cred" if scope == 0 else "adm_gw_cred"
            session_scope = "master" if scope == 0 else "tenant"
            self.db.set_session(session_scope, scope, ctx.user_id, state,
                                {"gateway": gateway, "field": field})
            ctx.show(
                f"🔑 Envie o novo valor de <b>{esc(label)}</b> ({esc(pattern)}) "
                f"do {esc(name)}.\n\n{esc(help_text)}\n\n"
                "🔒 A sua mensagem com o valor é apagada assim que salvar. "
                "Envie <b>cancelar</b> para desistir.",
                [[("⬅️ Voltar", f"{p}gwfield:{gateway}:{field}")]])
        elif action == "gwdel":
            label = FIELD_META[gateway][field][0] if field in FIELD_META[gateway] else field
            warn = ""
            if self.gw_active(scope) == gateway:
                warn = ("\n\n⚠️ Este é o gateway <b>ativo</b>: ao excluir a "
                        "credencial ele será <b>desativado</b> até você "
                        "configurar e ativar de novo.")
            ctx.show(
                f"🗑️ Excluir <b>{esc(label)}</b> do {esc(name)}?{warn}",
                [[("🗑️ Sim, excluir", f"{p}gwdelyes:{gateway}:{field}")],
                 [("⬅️ Voltar", f"{p}gwfield:{gateway}:{field}")]])
        elif action == "gwdelyes":
            self._gw_set(scope, self._gw_cred_key(scope, gateway, field), "")
            notice = "🗑️ Credencial excluída."
            if self.gw_active(scope) == gateway and not self.gw_configured(scope, gateway):
                self._gw_set(scope, self._gw_active_key(scope), "")
                notice += f" O {name} foi desativado (credenciais incompletas)."
            self.gateway_detail(ctx, scope, gateway, notice=notice)
        elif action == "gwview":
            value = self.gw_creds(scope, gateway).get(field) or ""
            if not value:
                self.gateway_field(ctx, scope, gateway, field,
                                   notice="⚠️ Credencial não configurada.")
                return True
            label = FIELD_META[gateway][field][0]
            sent = ctx.send(
                f"👁️ <b>{esc(name)} — {esc(label)}</b>\n\n"
                f"<code>{esc(value)}</code>\n\n"
                f"⏳ Esta mensagem se apaga sozinha em {VIEW_SECONDS} segundos.",
                [[("🗑️ Apagar agora", f"{p}gwviewdel:{gateway}")]])
            message_id = (sent or {}).get("message_id") if isinstance(sent, dict) else None
            if message_id:
                self._schedule_delete(ctx.client, ctx.chat_id, message_id)
        elif action == "gwact":
            if not self.gw_configured(scope, gateway):
                self.gateway_detail(
                    ctx, scope, gateway,
                    notice="⚠️ Configure todas as credenciais antes de ativar "
                           f"o {name}.")
            else:
                self._gw_set(scope, self._gw_active_key(scope), gateway)
                self.gateway_detail(ctx, scope, gateway,
                                    notice=f"✅ {name} ativado! É ele que recebe "
                                           "os Pix agora.")
        elif action == "gwdeact":
            if self.gw_active(scope) == gateway:
                self._gw_set(scope, self._gw_active_key(scope), "")
            self.gateway_detail(
                ctx, scope, gateway,
                notice=f"⛔ {name} desativado. As credenciais continuam "
                       "salvas — ative de novo quando quiser.")
        elif action == "gwhook":
            self.gateway_webhook(ctx, scope, gateway)
        elif action == "gwhooknew":
            ctx.show(
                "♻️ <b>Gerar novo segredo de webhook?</b>\n\n"
                "A URL atual para de funcionar na hora e você precisará "
                "colar a URL nova no painel do gateway. Os pagamentos "
                "continuam confirmando pela consulta automática enquanto "
                "isso.",
                [[("♻️ Sim, gerar novo segredo", f"{p}gwhooknewyes:{gateway}")],
                 [("⬅️ Voltar", f"{p}gwhook:{gateway}")]])
        elif action == "gwhooknewyes":
            self.rotate_pix_webhook_secret(scope)
            self.gateway_webhook(
                ctx, scope, gateway,
                notice="♻️ Novo segredo gerado! Cole a URL nova no painel "
                       "do gateway — a antiga não vale mais.")
        return True

    def _schedule_delete(self, client, chat_id, message_id, delay=None):
        timer = threading.Timer(
            VIEW_SECONDS if delay is None else delay,
            lambda: client.delete_message(chat_id, message_id))
        timer.daemon = True
        timer.start()
        return timer

    # --- texto (envio de credencial) ------------------------------------------
    def handle_gateway_text(self, ctx, scope, data):
        """True se consumiu o texto como credencial de gateway."""
        gateway, field = data.get("gateway", ""), data.get("field", "")
        if gateway not in pix.GATEWAYS or field not in pix.GATEWAYS[gateway][1]:
            return False
        session_scope = "master" if scope == 0 else "tenant"
        # apaga a mensagem com a credencial imediatamente, sempre
        if ctx.message_id:
            ctx.client.delete_message(ctx.chat_id, ctx.message_id)
        value = (ctx.text or "").strip()
        if value.lower() == "cancelar":
            self.db.clear_session(session_scope, scope, ctx.user_id)
            self.gateway_field(ctx, scope, gateway, field,
                               notice="↩️ Edição cancelada, nada foi alterado.")
            return True
        error = self._validate_credential(gateway, field, value)
        if error:
            self.gateway_field(ctx, scope, gateway, field, notice=f"⚠️ {error}")
            return True
        self._gw_set(scope, self._gw_cred_key(scope, gateway, field),
                     self.db.encrypt(value))
        self.db.clear_session(session_scope, scope, ctx.user_id)
        label = FIELD_META[gateway][field][0]
        name = pix.GATEWAYS[gateway][0]
        notice = f"✅ {label} do {name} salvo (criptografado)."
        if self.gw_configured(scope, gateway) and self.gw_active(scope) != gateway:
            notice += " Credenciais completas — toque em Ativar para usar este gateway."
        self.gateway_detail(ctx, scope, gateway, notice=notice)
        return True

    @staticmethod
    def _validate_credential(gateway, field, value):
        if not value or len(value) < 4 or any(c.isspace() for c in value):
            return "Valor inválido. Envie a credencial completa, sem espaços."
        if gateway == "MISTIC" and field == "clientId":
            if value.startswith("ci_"):
                return ("Credencial legada ci_ não é aceita. Use o Client ID "
                        "atual, que começa com pk_.")
            if not value.startswith("pk_"):
                return "O Client ID da MisticPay deve começar com pk_."
        if gateway == "MISTIC" and field == "clientSecret":
            if value.startswith("cs_"):
                return ("Credencial legada cs_ não é aceita. Use o Client "
                        "Secret atual, que começa com sk_.")
            if not value.startswith("sk_"):
                return "O Client Secret da MisticPay deve começar com sk_."
        return ""

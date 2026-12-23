"""Painel central: um processo para o bot principal + todos os bots dos clientes."""
import logging
import secrets
from datetime import datetime, timezone

from . import pix
from .common import parse_update
from .db import parse_iso
from .gateways import GatewayMixin
from .master import MasterMixin
from .telegram import TelegramClient, TelegramError
from .tenant import TenantMixin

log = logging.getLogger("painel")


class Panel(GatewayMixin, MasterMixin, TenantMixin):
    def __init__(self, db, master_token, master_admin_id, public_url="",
                 channel_id="", channel_url="", default_fee=1000,
                 telegram_factory=None, pix_create=None, pix_check=None, clock=None):
        self.db = db
        self.master_token = master_token
        self.master_admin_id = int(master_admin_id or 0)
        self.public_url = (public_url or "").rstrip("/")
        self.channel_id = channel_id or ""
        self.channel_url_env = channel_url or ""
        self.default_fee = int(default_fee or 1000)
        self.telegram_factory = telegram_factory or (lambda token: TelegramClient(token))
        self.pix_create = pix_create or pix.create_charge
        self.pix_check = pix_check or pix.check_paid
        # relógio injetável (testes avançam o tempo sem sleep)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._clients = {}
        self._master_username = None
        self._pending_restore = {}  # admin_id -> bytes aguardando confirmação
        self._command_scopes_done = set()  # escopos de comandos já aplicados

    def now(self):
        dt = self.clock()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def trial_expires_at(self, tenant):
        return parse_iso(tenant["trial_expires_at"]) if tenant else None

    def in_trial(self, tenant):
        """Teste grátis vigente: pendente de pagamento e dentro dos 5 minutos."""
        if not tenant or tenant["status"] != "pending_payment":
            return False
        expires = self.trial_expires_at(tenant)
        return bool(expires and self.now() < expires)

    def trial_locked(self, tenant):
        """Pendente e teste vencido (ou sem prazo, banco antigo): travado."""
        return bool(tenant and tenant["status"] == "pending_payment"
                    and not self.in_trial(tenant))

    def master_username(self):
        if self._master_username is None:
            try:
                me = self.master_client().get_me() or {}
                self._master_username = me.get("username") or ""
            except TelegramError:
                self._master_username = ""
        return self._master_username

    # --- clientes Telegram -------------------------------------------------
    def master_client(self):
        if "master" not in self._clients:
            self._clients["master"] = self.telegram_factory(self.master_token)
        return self._clients["master"]

    def tenant_client(self, tenant):
        key = f"tenant:{tenant['id']}"
        if key not in self._clients:
            self._clients[key] = self.telegram_factory(self.db.tenant_token(tenant))
        return self._clients[key]

    def master_secret(self):
        secret = self.db.get("master_webhook_secret")
        if not secret:
            secret = secrets.token_urlsafe(24)
            self.db.set("master_webhook_secret", secret)
        return secret

    # --- menu de comandos (/admin só para o dono) ------------------------------
    def apply_commands(self, client, owner_id, start_desc, admin_desc):
        """Público só vê /start; o dono/admin vê /start + /admin.

        O escopo padrão vale para todo mundo; o escopo de chat específico
        (chat_id do dono) sobrescreve só na conversa dele. Assim o /admin
        não aparece no menu de nenhum cliente final.
        """
        client.set_my_commands([("start", start_desc)],
                               scope={"type": "default"})
        if owner_id:
            client.set_my_commands(
                [("start", start_desc), ("admin", admin_desc)],
                scope={"type": "chat", "chat_id": int(owner_id)})

    def ensure_owner_commands(self, key, client, owner_id, start_desc, admin_desc):
        """Aplica os escopos uma vez por processo (bots já criados também).

        Chamado quando o dono/admin interage: se o bot foi criado antes
        desta regra (ou o serviço reiniciou), o menu dele é corrigido na
        primeira conversa, sem custo nas seguintes.
        """
        if key in self._command_scopes_done:
            return
        try:
            self.apply_commands(client, owner_id, start_desc, admin_desc)
        except Exception:
            return  # tenta de novo na próxima interação
        self._command_scopes_done.add(key)

    # --- webhooks ------------------------------------------------------------
    def register_webhooks(self):
        try:
            self.apply_commands(self.master_client(), self.master_admin_id,
                                "Menu principal", "ADM do painel")
            self._command_scopes_done.add("master")
        except Exception:
            pass
        if self.public_url:
            try:
                self.master_client().set_webhook(
                    f"{self.public_url}/webhook/master/{self.master_secret()}",
                    self.master_secret())
            except TelegramError as exc:
                log.warning("webhook master: %s", exc)
        for tenant in self.db.q(
                "SELECT * FROM tenants WHERE status NOT IN ('revoked','deleted')"):
            self.register_tenant_webhook(tenant)

    def register_tenant_webhook(self, tenant):
        if not tenant:
            return
        try:
            self.apply_commands(self.tenant_client(tenant), tenant["owner_id"],
                                "Abrir a loja", "ADM da loja")
            self._command_scopes_done.add(f"tenant:{tenant['id']}")
        except Exception:
            pass
        if not self.public_url:
            return
        try:
            self.tenant_client(tenant).set_webhook(
                f"{self.public_url}/webhook/tenant/{tenant['id']}/{tenant['webhook_secret']}",
                tenant["webhook_secret"])
        except TelegramError as exc:
            log.warning("webhook tenant %s: %s", tenant["id"], exc)

    # --- despacho de updates ---------------------------------------------------
    def dispatch_master(self, update):
        ctx = parse_update(self, self.master_client(), update)
        if ctx:
            self.handle_master(ctx)

    def dispatch_tenant(self, tenant_id, update):
        tenant = self.db.tenant(tenant_id)
        if not tenant:
            return False
        ctx = parse_update(self, self.tenant_client(tenant), update, tenant=tenant)
        if ctx:
            self.handle_tenant(ctx)
        return True

    # --- pagamentos (idempotente) ------------------------------------------------
    def settle_payment(self, payment):
        """Consulta o provedor e liquida uma única vez. True se está pago."""
        db = self.db
        if payment["status"] == "paid":
            return True
        if payment["status"] != "pending":
            return False
        gateway = payment["gateway"]
        if payment["purpose"] == "activation":
            creds, desc = self.master_creds(gateway), ""
            tenant = db.tenant(payment["target_tenant_id"])
            if tenant:
                desc = f"Ativacao de bot @{tenant['username']}"
        else:
            creds = self.tenant_creds(payment["tenant_id"], gateway)
            tenant = db.tenant(payment["tenant_id"])
            desc = f"Deposito {tenant['sales_name'] or tenant['username']}" if tenant else ""
        try:
            paid = self.pix_check(gateway, creds, payment["ref"], payment["external_id"],
                                  payment["amount"], desc)
        except pix.PixError:
            return False
        if not paid:
            return False
        from .db import now_iso
        cur = db.x("UPDATE payments SET status='paid', paid_at=? WHERE id=? AND status='pending'",
                   (now_iso(), payment["id"]))
        if cur.rowcount != 1:
            return True  # outro caminho já liquidou
        if payment["purpose"] == "activation":
            self.activate_tenant(payment["target_tenant_id"])
        else:
            db.credit(payment["tenant_id"], payment["user_id"], payment["amount"],
                      "Depósito Pix", "PIX" + payment["ref"])
            try:
                tenant = db.tenant(payment["tenant_id"])
                self.tenant_client(tenant).send_message(
                    payment["user_id"],
                    f"✅ Depósito confirmado! Saldo atual: "
                    f"<b>{__import__('painel.db', fromlist=['money']).money(db.balance(payment['tenant_id'], payment['user_id']))}</b>")
            except TelegramError:
                pass
        return True

    def poll_pending_payments(self, limit=50, scope=None):
        """Confirma pendentes consultando o provedor. scope=None: todos;
        scope=0: só taxas (master); scope>0: só depósitos daquele tenant.
        É o único caminho de confirmação — callback Pix nunca credita
        pelo corpo, só dispara esta consulta no escopo dele."""
        settled = 0
        if scope is None:
            rows = self.db.q(
                "SELECT * FROM payments WHERE status='pending' ORDER BY id LIMIT ?",
                (limit,))
        elif scope == 0:
            rows = self.db.q(
                "SELECT * FROM payments WHERE status='pending' "
                "AND purpose='activation' ORDER BY id LIMIT ?", (limit,))
        else:
            rows = self.db.q(
                "SELECT * FROM payments WHERE status='pending' "
                "AND purpose='deposit' AND tenant_id=? ORDER BY id LIMIT ?",
                (scope, limit))
        for payment in rows:
            try:
                if self.settle_payment(payment):
                    settled += 1
            except Exception:
                log.exception("poll pagamento %s", payment["id"])
        return settled

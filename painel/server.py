"""Servidor HTTP: /health, webhooks multiplexados e fallback de polling local."""
import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .telegram import TelegramError

log = logging.getLogger("painel.server")


def make_handler(panel):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # não logar URLs (contêm segredos)
            pass

        def _reply(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") in ("/health", ""):
                tenants = panel.db.one(
                    "SELECT COUNT(*) c FROM tenants WHERE status='active'")["c"]
                return self._reply(200, {"ok": True, "active_bots": tenants})
            return self._reply(404, {"ok": False})

        def do_POST(self):
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
                update = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, TypeError):
                return self._reply(400, {"ok": False})
            parts = [p for p in self.path.split("/") if p]
            try:
                if parts[:1] == ["pix"]:  # callback Pix: só dispara consulta ao provedor
                    threading.Thread(target=panel.poll_pending_payments, daemon=True).start()
                    return self._reply(200, {"ok": True})
                if len(parts) == 3 and parts[:2] == ["webhook", "master"]:
                    if not hmac.compare_digest(parts[2], panel.master_secret()):
                        return self._reply(403, {"ok": False})
                    panel.dispatch_master(update)
                    return self._reply(200, {"ok": True})
                if len(parts) == 4 and parts[:2] == ["webhook", "tenant"]:
                    tenant = panel.db.tenant(int(parts[2]))
                    if not tenant or not hmac.compare_digest(parts[3], tenant["webhook_secret"]):
                        return self._reply(403, {"ok": False})
                    panel.dispatch_tenant(tenant["id"], update)
                    return self._reply(200, {"ok": True})
            except Exception:
                log.exception("erro ao processar update")
                return self._reply(200, {"ok": True})  # evita retry infinito do Telegram
            return self._reply(404, {"ok": False})

    return Handler


def serve(panel, port):
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(panel))
    log.info("servidor ouvindo na porta %s", port)
    return server


def payment_poller(panel, interval=20):
    """Confirma Pix pendentes, cuida do teste grátis (aviso de 1 min e
    lembretes de pagamento da taxa) e envia o backup automático diário."""
    while True:
        try:
            panel.poll_pending_payments()
        except Exception:
            log.exception("poller de pagamentos")
        try:
            panel.process_trial_reminders()
        except Exception:
            log.exception("lembretes do teste grátis")
        try:
            panel.process_auto_backup()
        except Exception:
            log.exception("backup automático")
        time.sleep(interval)


def polling_fallback(panel, interval=1.0):
    """APENAS teste local sem domínio público. Não recomendado em escala:
    use PUBLIC_URL + webhook (um endpoint para todos os bots)."""
    log.warning("POLLING local ativo (sem PUBLIC_URL). Não use em produção/escala.")
    offsets = {}
    while True:
        targets = [("master", panel.master_client(), None)]
        for tenant in panel.db.q(
                "SELECT * FROM tenants WHERE status NOT IN ('revoked','deleted')"):
            targets.append((f"tenant:{tenant['id']}", panel.tenant_client(tenant), tenant["id"]))
        for key, client, tenant_id in targets:
            try:
                updates = client.call("getUpdates", offset=offsets.get(key, 0), timeout=0,
                                      allowed_updates=["message", "callback_query"]) or []
            except TelegramError:
                continue
            for update in updates:
                offsets[key] = update["update_id"] + 1
                try:
                    if tenant_id is None:
                        panel.dispatch_master(update)
                    else:
                        panel.dispatch_tenant(tenant_id, update)
                except Exception:
                    log.exception("polling %s", key)
        time.sleep(interval)

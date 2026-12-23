"""Painel central de bots — um único serviço para todos os clientes.

Variáveis: MASTER_BOT_TOKEN, MASTER_ADMIN_ID, DATA_DIR, PUBLIC_URL, PORT,
ENCRYPTION_KEY, CHANNEL_ID, CHANNEL_URL, ACTIVATION_FEE_CENTS.
"""
import logging
import os
import threading

from painel.app import Panel
from painel.db import DB
from painel.server import payment_poller, polling_fallback, serve

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx loga URLs com token: silenciar
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("painel.main")


def main():
    master_token = os.environ.get("MASTER_BOT_TOKEN", "").strip()
    master_admin = os.environ.get("MASTER_ADMIN_ID", "").strip()
    if not master_token or not master_admin:
        log.error("Configure MASTER_BOT_TOKEN e MASTER_ADMIN_ID nas variáveis do serviço.")
        return
    data_dir = os.environ.get("DATA_DIR", "/data")
    public_url = os.environ.get("PUBLIC_URL", "").strip()
    if not public_url and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        public_url = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    db = DB(data_dir, os.environ.get("ENCRYPTION_KEY", ""))
    panel = Panel(
        db, master_token, int(master_admin), public_url=public_url,
        channel_id=os.environ.get("CHANNEL_ID", ""),
        channel_url=os.environ.get("CHANNEL_URL", ""),
        default_fee=int(os.environ.get("ACTIVATION_FEE_CENTS", "1000") or 1000))
    port = int(os.environ.get("PORT", "8080"))
    server = serve(panel, port)
    threading.Thread(target=payment_poller, args=(panel,), daemon=True).start()
    if public_url:
        panel.register_webhooks()
        log.info("webhooks registrados para %s", public_url)
    else:
        threading.Thread(target=polling_fallback, args=(panel,), daemon=True).start()
    log.info("painel central no ar (porta %s)", port)
    server.serve_forever()


if __name__ == "__main__":
    main()

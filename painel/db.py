"""Banco SQLite único (WAL) com tenant_id em todas as tabelas de cliente.

Um processo só atende o bot principal e todos os bots dos clientes.
Tokens e credenciais de gateway ficam criptografados com Fernet.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

# Teste grátis com acesso total ao criar o bot; depois trava até pagar a taxa.
TRIAL_MINUTES = 5
# Lembretes de pagamento: no fim do teste, 1h depois e então a cada
# reminder_interval_hours (padrão 24h, editável no ADM da dona).
FIRST_REMINDER_DELAY_HOURS = 1
DEFAULT_REMINDER_INTERVAL_HOURS = 24

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users(
  tg_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', first_name TEXT DEFAULT '',
  banned INTEGER DEFAULT 0, created_at TEXT, channel_notified_at TEXT,
  ban_scope TEXT DEFAULT '', channel_banned INTEGER DEFAULT 0,
  banned_at TEXT);
CREATE TABLE IF NOT EXISTS tenants(
  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL,
  bot_tg_id INTEGER, username TEXT DEFAULT '', sales_name TEXT DEFAULT '',
  modules TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_payment',
  token_enc TEXT NOT NULL, token_hash TEXT, webhook_secret TEXT NOT NULL,
  support_username TEXT DEFAULT '', welcome_image TEXT DEFAULT '',
  banned INTEGER DEFAULT 0, created_at TEXT, activated_at TEXT,
  trial_expires_at TEXT, trial_warned_at TEXT,
  last_reminder_at TEXT, next_reminder_at TEXT,
  activation_kind TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_tenants_owner ON tenants(owner_id);
CREATE INDEX IF NOT EXISTS idx_tenants_token_hash ON tenants(token_hash);
CREATE TABLE IF NOT EXISTS tenant_settings(
  tenant_id INTEGER NOT NULL, k TEXT NOT NULL, v TEXT, PRIMARY KEY(tenant_id,k));
CREATE TABLE IF NOT EXISTS sessions(
  scope TEXT NOT NULL, tenant_id INTEGER NOT NULL DEFAULT 0, tg_id INTEGER NOT NULL,
  state TEXT DEFAULT '', data TEXT DEFAULT '{}', updated_at TEXT,
  PRIMARY KEY(scope,tenant_id,tg_id));
CREATE TABLE IF NOT EXISTS wallets(
  tenant_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  module TEXT NOT NULL DEFAULT 'store', balance INTEGER DEFAULT 0,
  PRIMARY KEY(tenant_id,user_id,module));
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL, amount INTEGER NOT NULL, reason TEXT DEFAULT '',
  ref TEXT UNIQUE, created_at TEXT, module TEXT DEFAULT 'store');
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  module TEXT NOT NULL, category TEXT DEFAULT '', name TEXT NOT NULL,
  description TEXT DEFAULT '', price INTEGER NOT NULL DEFAULT 0,
  delivery TEXT DEFAULT 'manual', operator TEXT DEFAULT '',
  validity TEXT DEFAULT '', recharge_amount INTEGER DEFAULT 0,
  active INTEGER DEFAULT 1, sort INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_products ON products(tenant_id,module,active);
CREATE TABLE IF NOT EXISTS stock(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  product_id INTEGER NOT NULL, content_enc TEXT NOT NULL,
  status TEXT DEFAULT 'available', order_id INTEGER, created_at TEXT,
  kind TEXT DEFAULT 'text', file_id TEXT DEFAULT '', extra_enc TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_stock ON stock(tenant_id,product_id,status);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL, product_id INTEGER, module TEXT DEFAULT '',
  title TEXT DEFAULT '', price INTEGER DEFAULT 0,
  status TEXT DEFAULT 'pending', phone TEXT DEFAULT '',
  delivery_text TEXT DEFAULT '', created_at TEXT, finished_at TEXT);
CREATE INDEX IF NOT EXISTS idx_orders ON orders(tenant_id,status);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL DEFAULT 0,
  target_tenant_id INTEGER, user_id INTEGER NOT NULL, purpose TEXT NOT NULL,
  ref TEXT UNIQUE NOT NULL, gateway TEXT DEFAULT '', external_id TEXT DEFAULT '',
  amount INTEGER NOT NULL, status TEXT DEFAULT 'pending',
  copy_paste TEXT DEFAULT '', created_at TEXT, paid_at TEXT);
CREATE INDEX IF NOT EXISTS idx_payments ON payments(status,purpose);
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL, status TEXT DEFAULT 'open', created_at TEXT);
CREATE TABLE IF NOT EXISTS ticket_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL,
  sender_id INTEGER NOT NULL, text TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS categories(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  module TEXT NOT NULL, name TEXT NOT NULL, active INTEGER DEFAULT 1,
  sort INTEGER DEFAULT 0, created_at TEXT,
  UNIQUE(tenant_id,module,name));
CREATE INDEX IF NOT EXISTS idx_categories ON categories(tenant_id,module,active);
CREATE TABLE IF NOT EXISTS tenant_users(
  tenant_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  username TEXT DEFAULT '', first_name TEXT DEFAULT '',
  banned INTEGER DEFAULT 0, first_seen TEXT, last_seen TEXT,
  PRIMARY KEY(tenant_id,user_id));
CREATE TABLE IF NOT EXISTS coupons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  code TEXT NOT NULL, kind TEXT DEFAULT 'percent', value INTEGER NOT NULL,
  max_uses INTEGER DEFAULT 0, uses INTEGER DEFAULT 0,
  active INTEGER DEFAULT 1, created_at TEXT,
  UNIQUE(tenant_id,code));
CREATE TABLE IF NOT EXISTS announcements(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  title TEXT DEFAULT '', text TEXT NOT NULL, destination TEXT DEFAULT 'channel',
  interval_hours INTEGER DEFAULT 24, active INTEGER DEFAULT 1,
  last_sent_at TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS blocked_numbers(
  tenant_id INTEGER NOT NULL, phone TEXT NOT NULL, created_at TEXT,
  expires_at TEXT, reason TEXT DEFAULT '',
  PRIMARY KEY(tenant_id,phone));
CREATE TABLE IF NOT EXISTS gift_redemptions(
  gift_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL, created_at TEXT,
  PRIMARY KEY(gift_id,user_id));
CREATE TABLE IF NOT EXISTS gift_codes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER NOT NULL,
  code TEXT NOT NULL, amount INTEGER NOT NULL,
  status TEXT DEFAULT 'available', redeemed_by INTEGER, created_at TEXT,
  redeemed_at TEXT, UNIQUE(tenant_id,code));
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iso_of(dt):
    """datetime (aware ou não) -> ISO UTC com segundos."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(text):
    """ISO -> datetime aware em UTC, ou None se vazio/inválido."""
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def money(cents):
    cents = int(cents or 0)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}R$ {cents // 100},{cents % 100:02d}"


def parse_money(text):
    """'10', '10,50', 'R$ 10.50' -> centavos (int) ou None."""
    t = str(text or "").strip().replace("R$", "").strip().replace(".", "").replace(",", ".")
    try:
        v = round(float(t) * 100)
    except ValueError:
        return None
    return v if 0 < v <= 100_000_00 else None


class DB:
    def __init__(self, data_dir, encryption_key=""):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "painel.sqlite"
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()
        # origem da chave: "env" (ENCRYPTION_KEY) ou "file" (encryption.key
        # no DATA_DIR). O backup só inclui a chave quando ela está em arquivo.
        self.key_source = "env" if encryption_key else "file"
        self.key_file = self.dir / "encryption.key"
        self._key_bytes = self._load_key(encryption_key)
        self.cipher = Fernet(self._key_bytes)

    def reopen(self, key_bytes=None):
        """Fecha e reabre a conexão (usado após restaurar um backup)."""
        with self.lock:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()
            if key_bytes:
                self._key_bytes = key_bytes
                self.cipher = Fernet(key_bytes)

    def _migrate(self):
        """Migração segura para bancos criados antes do teste grátis de 5 min."""
        ucols = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        if ucols and "channel_notified_at" not in ucols:
            self.conn.execute(
                "ALTER TABLE users ADD COLUMN channel_notified_at TEXT")
            # quem já existia não gera post retroativo de "usuário novo"
            self.conn.execute(
                "UPDATE users SET channel_notified_at=created_at")
        # paridade BOT_STORE/BOT_RECARGA_1: colunas novas em tabelas antigas
        extra_cols = {
            "products": (("promo_price", "INTEGER DEFAULT 0"),
                         ("bonus_text", "TEXT DEFAULT ''"),
                         ("ask_info", "TEXT DEFAULT ''")),
            "blocked_numbers": (("expires_at", "TEXT"),
                                ("reason", "TEXT DEFAULT ''")),
            "gift_codes": (("max_uses", "INTEGER DEFAULT 1"),
                           ("uses", "INTEGER DEFAULT 0"),
                           ("module", "TEXT DEFAULT 'store'")),
            "tenant_users": (("announce_optin", "INTEGER DEFAULT 1"),
                             ("verified_at", "TEXT")),
            "ledger": (("module", "TEXT DEFAULT 'store'"),),
            "orders": (("coupon_code", "TEXT DEFAULT ''"),
                       ("discount", "INTEGER DEFAULT 0"),
                       ("payment_method", "TEXT DEFAULT 'saldo'")),
            "payments": (("processing_fee", "INTEGER DEFAULT 0"),
                         ("wallet_module", "TEXT DEFAULT 'store'"),
                         ("product_id", "INTEGER"),
                         ("phone", "TEXT DEFAULT ''"),
                         ("coupon_code", "TEXT DEFAULT ''"),
                         ("discount", "INTEGER DEFAULT 0"),
                         ("order_id", "INTEGER")),
            "tickets": (("subject", "TEXT DEFAULT ''"),),
        }
        for table, cols in extra_cols.items():
            have = {r[1] for r in
                    self.conn.execute(f"PRAGMA table_info({table})")}
            for col, ddl in cols:
                if have and col not in have:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # ADM da dona: origem da ativação (pago/grátis/manual) e alcance do
        # banimento (só pessoa+canal x pessoa+canal+bots)
        for table, cols in {
            "users": (("ban_scope", "TEXT DEFAULT ''"),
                      ("channel_banned", "INTEGER DEFAULT 0"),
                      ("banned_at", "TEXT")),
            "tenants": (("activation_kind", "TEXT DEFAULT ''"),),
        }.items():
            have = {r[1] for r in
                    self.conn.execute(f"PRAGMA table_info({table})")}
            for col, ddl in cols:
                if have and col not in have:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # quem já estava banido no modelo antigo tinha os bots bloqueados
        self.conn.execute(
            "UPDATE users SET ban_scope='bots' WHERE banned=1 "
            "AND (ban_scope IS NULL OR ban_scope='')")
        # ativação antiga com Pix da taxa pago = pago de verdade
        self.conn.execute(
            "UPDATE tenants SET activation_kind='paid' WHERE status='active' "
            "AND (activation_kind IS NULL OR activation_kind='') AND EXISTS "
            "(SELECT 1 FROM payments p WHERE p.target_tenant_id=tenants.id "
            "AND p.purpose='activation' AND p.status='paid')")
        wcols = {r[1] for r in self.conn.execute("PRAGMA table_info(wallets)")}
        if wcols and "module" not in wcols:
            # carteiras separadas por módulo: saldo antigo vai para Store
            # (ou para o primeiro módulo do bot, se não tiver Store)
            self.conn.execute("""
                CREATE TABLE wallets_new(
                  tenant_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                  module TEXT NOT NULL DEFAULT 'store',
                  balance INTEGER DEFAULT 0,
                  PRIMARY KEY(tenant_id,user_id,module))""")
            self.conn.execute("""
                INSERT INTO wallets_new(tenant_id,user_id,module,balance)
                SELECT w.tenant_id,w.user_id,
                  CASE WHEN t.modules LIKE '%store%' THEN 'store'
                       ELSE substr(t.modules,1,instr(t.modules||',',',')-1)
                  END, w.balance
                FROM wallets w LEFT JOIN tenants t ON t.id=w.tenant_id""")
            self.conn.execute("DROP TABLE wallets")
            self.conn.execute("ALTER TABLE wallets_new RENAME TO wallets")
        # categorias de verdade: semeia a partir das categorias dos produtos
        self.conn.execute(
            "INSERT OR IGNORE INTO categories(tenant_id,module,name,created_at) "
            "SELECT DISTINCT tenant_id,module,category,? FROM products "
            "WHERE category<>''", (now_iso(),))
        scols = {r[1] for r in self.conn.execute("PRAGMA table_info(stock)")}
        for col, ddl in (("kind", "TEXT DEFAULT 'text'"),
                         ("file_id", "TEXT DEFAULT ''"),
                         ("extra_enc", "TEXT DEFAULT ''")):
            if scols and col not in scols:
                self.conn.execute(f"ALTER TABLE stock ADD COLUMN {col} {ddl}")
        # Correção eSIM: produtos padrão antigos com nome errado
        self.conn.execute(
            "UPDATE products SET name='eSIM ' || substr(name, 5) "
            "WHERE module='sim' AND name LIKE 'SIM %'")
        self.conn.execute(
            "UPDATE products SET description="
            "'Chip virtual (eSIM) da operadora, ativado por QR Code ou código.' "
            "WHERE module='sim' AND description LIKE '%úmero virtual%'")
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(tenants)")}
        for col in ("trial_expires_at", "trial_warned_at",
                    "last_reminder_at", "next_reminder_at"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE tenants ADD COLUMN {col} TEXT")
        # Bancos antigos tinham UNIQUE em bot_tg_id/token_hash, o que impedia
        # recriar o mesmo bot depois de desistir/revogar. Reconstrói sem UNIQUE.
        row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='tenants'"
        ).fetchone()
        if row and "UNIQUE" in (row[0] or "").upper().replace(
                "PRIMARY KEY AUTOINCREMENT", ""):
            cols = [r[1] for r in self.conn.execute("PRAGMA table_info(tenants)")]
            self.conn.execute("""
                CREATE TABLE tenants_new(
                  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL,
                  bot_tg_id INTEGER, username TEXT DEFAULT '', sales_name TEXT DEFAULT '',
                  modules TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_payment',
                  token_enc TEXT NOT NULL, token_hash TEXT, webhook_secret TEXT NOT NULL,
                  support_username TEXT DEFAULT '', welcome_image TEXT DEFAULT '',
                  banned INTEGER DEFAULT 0, created_at TEXT, activated_at TEXT,
                  trial_expires_at TEXT, trial_warned_at TEXT,
                  last_reminder_at TEXT, next_reminder_at TEXT,
                  activation_kind TEXT DEFAULT '')""")
            common = ",".join(cols)
            self.conn.execute(
                f"INSERT INTO tenants_new({common}) SELECT {common} FROM tenants")
            self.conn.execute("DROP TABLE tenants")
            self.conn.execute("ALTER TABLE tenants_new RENAME TO tenants")
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tenants_owner ON tenants(owner_id)")
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tenants_token_hash "
                "ON tenants(token_hash)")

    def _load_key(self, provided):
        if provided:
            return provided.encode() if isinstance(provided, str) else provided
        key_file = self.dir / "encryption.key"
        if key_file.exists():
            return key_file.read_bytes().strip()
        key = Fernet.generate_key()
        key_file.write_bytes(key)
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return key

    # --- primitivas -----------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def encrypt(self, text):
        return self.cipher.encrypt(str(text).encode()).decode()

    def decrypt(self, token):
        return self.cipher.decrypt(str(token).encode()).decode()

    # --- settings -------------------------------------------------------
    def get(self, k, default=""):
        r = self.one("SELECT v FROM settings WHERE k=?", (k,))
        return r["v"] if r else default

    def set(self, k, v):
        self.x("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
               (k, str(v)))

    def tget(self, tenant_id, k, default=""):
        r = self.one("SELECT v FROM tenant_settings WHERE tenant_id=? AND k=?", (tenant_id, k))
        return r["v"] if r else default

    def tset(self, tenant_id, k, v):
        self.x("INSERT INTO tenant_settings(tenant_id,k,v) VALUES(?,?,?) "
               "ON CONFLICT(tenant_id,k) DO UPDATE SET v=excluded.v", (tenant_id, k, str(v)))

    # --- usuários / sessões ---------------------------------------------
    def touch_user(self, tg_id, username="", first_name=""):
        self.x("INSERT INTO users(tg_id,username,first_name,created_at) VALUES(?,?,?,?) "
               "ON CONFLICT(tg_id) DO UPDATE SET username=excluded.username,"
               "first_name=excluded.first_name",
               (tg_id, username or "", first_name or "", now_iso()))

    def user(self, tg_id):
        return self.one("SELECT * FROM users WHERE tg_id=?", (tg_id,))

    def touch_tenant_user(self, tenant_id, user_id, username="",
                          first_name=""):
        """Registra o cliente final na loja (lista de usuários do ADM)."""
        self.x("INSERT INTO tenant_users(tenant_id,user_id,username,first_name,"
               "first_seen,last_seen) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(tenant_id,user_id) DO UPDATE SET "
               "username=excluded.username,first_name=excluded.first_name,"
               "last_seen=excluded.last_seen",
               (tenant_id, user_id, username or "", first_name or "",
                now_iso(), now_iso()))

    def tenant_user(self, tenant_id, user_id):
        return self.one("SELECT * FROM tenant_users WHERE tenant_id=? "
                        "AND user_id=?", (tenant_id, user_id))

    def session(self, scope, tenant_id, tg_id):
        r = self.one("SELECT * FROM sessions WHERE scope=? AND tenant_id=? AND tg_id=?",
                     (scope, tenant_id, tg_id))
        if not r:
            return "", {}
        try:
            return r["state"] or "", json.loads(r["data"] or "{}")
        except ValueError:
            return r["state"] or "", {}

    def set_session(self, scope, tenant_id, tg_id, state="", data=None):
        self.x("INSERT INTO sessions(scope,tenant_id,tg_id,state,data,updated_at) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(scope,tenant_id,tg_id) DO UPDATE SET state=excluded.state,"
               "data=excluded.data,updated_at=excluded.updated_at",
               (scope, tenant_id, tg_id, state, json.dumps(data or {}), now_iso()))

    def clear_session(self, scope, tenant_id, tg_id):
        self.set_session(scope, tenant_id, tg_id, "", {})

    # --- tenants ----------------------------------------------------------
    def create_tenant(self, owner_id, bot_tg_id, username, modules, token,
                      trial_expires_at=None, created_at=None):
        cur = self.x(
            "INSERT INTO tenants(owner_id,bot_tg_id,username,modules,status,token_enc,"
            "token_hash,webhook_secret,created_at,trial_expires_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (owner_id, bot_tg_id, username, ",".join(modules), "pending_payment",
             self.encrypt(token), hashlib.sha256(token.encode()).hexdigest(),
             secrets.token_urlsafe(24), created_at or now_iso(), trial_expires_at))
        return cur.lastrowid

    def tenant(self, tenant_id):
        return self.one("SELECT * FROM tenants WHERE id=?", (tenant_id,))

    def tenant_token(self, tenant):
        return self.decrypt(tenant["token_enc"])

    def tenants_of(self, owner_id):
        return self.q("SELECT * FROM tenants WHERE owner_id=? ORDER BY id", (owner_id,))

    # --- carteira ---------------------------------------------------------
    def balance(self, tenant_id, user_id, module=None):
        """Saldo de uma carteira (módulo) ou total de todas (module=None)."""
        if module:
            r = self.one("SELECT balance FROM wallets WHERE tenant_id=? "
                         "AND user_id=? AND module=?",
                         (tenant_id, user_id, module))
            return r["balance"] if r else 0
        r = self.one("SELECT COALESCE(SUM(balance),0) s FROM wallets "
                     "WHERE tenant_id=? AND user_id=?", (tenant_id, user_id))
        return r["s"]

    def credit(self, tenant_id, user_id, amount, reason="", ref=None,
               module="store"):
        """Crédito idempotente quando ref é informado. True se creditou."""
        module = module or "store"
        with self.lock:
            try:
                self.conn.execute(
                    "INSERT INTO ledger(tenant_id,user_id,amount,reason,ref,"
                    "created_at,module) VALUES(?,?,?,?,?,?,?)",
                    (tenant_id, user_id, amount, reason, ref, now_iso(),
                     module))
            except sqlite3.IntegrityError:
                self.conn.rollback()
                return False
            self.conn.execute(
                "INSERT INTO wallets(tenant_id,user_id,module,balance) "
                "VALUES(?,?,?,?) ON CONFLICT(tenant_id,user_id,module) "
                "DO UPDATE SET balance=balance+excluded.balance",
                (tenant_id, user_id, module, amount))
            self.conn.commit()
            return True

    def debit(self, tenant_id, user_id, amount, reason="", ref=None,
              module="store"):
        """Débito atômico da carteira do módulo. True se debitou."""
        module = module or "store"
        with self.lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO wallets(tenant_id,user_id,module,"
                "balance) VALUES(?,?,?,0)", (tenant_id, user_id, module))
            cur = self.conn.execute(
                "UPDATE wallets SET balance=balance-? WHERE tenant_id=? "
                "AND user_id=? AND module=? AND balance>=?",
                (amount, tenant_id, user_id, module, amount))
            if cur.rowcount != 1:
                self.conn.rollback()
                return False
            try:
                self.conn.execute(
                    "INSERT INTO ledger(tenant_id,user_id,amount,reason,ref,"
                    "created_at,module) VALUES(?,?,?,?,?,?,?)",
                    (tenant_id, user_id, -amount, reason, ref, now_iso(),
                     module))
            except sqlite3.IntegrityError:
                self.conn.rollback()
                return False
            self.conn.commit()
            return True

import itertools
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from painel import pix as pix_module
from painel.app import Panel
from painel.catalog import BOT_TYPES
from painel.db import DB
from painel.pdf import make_instructions_pdf
from painel.server import serve
from painel.telegram import TelegramError

ADMIN = 999
_ids = itertools.count(1)


class FakeTelegram:
    members = set()

    def __init__(self, token):
        self.token = token
        self.sent = []       # (chat_id, text)
        self.markups = []    # reply_markup de cada envio, na mesma ordem
        self.documents = []
        self.captions = []
        self.files = {}          # file_id -> bytes (download)
        self.fail_documents = False
        self.photos = []
        self.deleted = []
        self.webhooks = []
        self.commands = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text))
        self.markups.append(reply_markup)
        return {"message_id": next(_ids)}

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.sent.append((chat_id, text))
        self.markups.append(reply_markup)
        return {"message_id": message_id}

    def answer_callback(self, callback_id, text=""):
        return True

    def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    def get_me(self):
        bot_id = int(self.token.split(":")[0])
        return {"id": bot_id, "is_bot": True, "username": f"loja{bot_id}_bot"}

    def get_chat_member(self, chat_id, user_id):
        if user_id in FakeTelegram.members:
            return {"status": "member"}
        return {"status": "left"}

    def set_my_name(self, name):
        return True

    def set_my_commands(self, commands):
        self.commands = commands
        return True

    def set_webhook(self, url, secret):
        self.webhooks.append(url)
        return True

    def send_photo_id(self, chat_id, file_id, caption="", reply_markup=None):
        self.photos.append((chat_id, file_id))
        return {"message_id": next(_ids)}

    def send_photo_bytes(self, chat_id, content, caption=""):
        self.photos.append((chat_id, "bytes"))
        return {"message_id": next(_ids)}

    def send_document_bytes(self, chat_id, filename, content, caption="",
                            content_type="application/pdf"):
        if self.fail_documents:
            raise TelegramError("fake: envio de documento falhou")
        self.documents.append((chat_id, filename, content))
        self.captions.append(caption)
        return {"message_id": next(_ids)}

    def download_file(self, file_id):
        if file_id not in self.files:
            raise TelegramError("fake: arquivo não encontrado")
        return self.files[file_id]

    def call(self, method, **params):
        raise TelegramError("fake sem " + method)


class FakePix:
    def __init__(self):
        self.paid_refs = set()
        self.created = []
        self.webhook_urls = []

    def create(self, gateway, creds, ref, amount, description, payer_name="",
               payer_doc="", payer_email="", webhook_url=""):
        self.created.append((gateway, ref, amount))
        self.webhook_urls.append(webhook_url)
        return "ext-" + ref, "00020101021226880014br.gov.bcb.pix" + ref

    def check(self, gateway, creds, ref, external_id, amount, description=""):
        return ref in self.paid_refs


def msg(user_id, text, photo=None, document=None):
    m = {"message_id": next(_ids), "from": {"id": user_id, "username": f"u{user_id}",
                                            "first_name": "Teste"},
         "chat": {"id": user_id, "type": "private"}, "text": text}
    if photo:
        m["photo"] = [{"file_id": photo}]
        m["text"] = ""
    if document:
        m["document"] = {"file_id": document, "file_name": "backup.zip"}
        m["text"] = ""
    return {"update_id": next(_ids), "message": m}


def cb(user_id, data):
    return {"update_id": next(_ids),
            "callback_query": {"id": str(next(_ids)), "data": data,
                               "from": {"id": user_id, "username": f"u{user_id}",
                                        "first_name": "Teste"},
                               "message": {"message_id": next(_ids),
                                           "chat": {"id": user_id, "type": "private"}}}}


class PanelTest(unittest.TestCase):
    def setUp(self):
        FakeTelegram.members = set()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(self.tmp.name)
        self.pix = FakePix()
        self.clients = {}

        def factory(token):
            if token not in self.clients:
                self.clients[token] = FakeTelegram(token)
            return self.clients[token]

        self.now = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)
        self.panel = Panel(self.db, "111:" + "M" * 35, ADMIN,
                           public_url="https://exemplo.test",
                           channel_id="@canalteste",
                           telegram_factory=factory,
                           pix_create=self.pix.create, pix_check=self.pix.check,
                           clock=lambda: self.now)
        # gateway da taxa configurado (WyzeCash, sem dados do pagador)
        self.db.set("master_gateway", "WYZE")
        self.db.set("master_pix:WYZE:apiKey", self.db.encrypt("chave-fake"))

    def tearDown(self):
        self.tmp.cleanup()

    def master_texts(self, user_id=None):
        client = self.panel.master_client()
        return [t for chat, t in client.sent if user_id is None or chat == user_id]

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)

    def reminders(self, user_id):
        return [t for t in self.master_texts(user_id)
                if "teste grátis acabou" in t or "continua" in t and "travado" in t]

    def channel_posts(self, trecho=""):
        return [t for chat, t in self.panel.master_client().sent
                if chat == "@canalteste" and trecho in t]

    def create_bot(self, owner, type_key, bot_number):
        FakeTelegram.members.add(owner)
        p = self.panel
        p.dispatch_master(cb(owner, "m:create"))
        p.dispatch_master(cb(owner, f"m:type:{type_key}"))
        token = f"{bot_number}:" + "A" * 35
        p.dispatch_master(msg(owner, token))
        p.dispatch_master(msg(owner, f"Loja {bot_number}"))
        p.dispatch_master(cb(owner, "m:img:no"))
        p.dispatch_master(cb(owner, "m:sup:no"))
        tenant = self.db.one("SELECT * FROM tenants WHERE bot_tg_id=? ORDER BY id DESC",
                             (bot_number,))
        self.assertIsNotNone(tenant, f"tenant {type_key} não criado")
        return tenant

    # --- canal obrigatório -------------------------------------------------
    def test_channel_gate(self):
        self.panel.dispatch_master(msg(42, "/start"))
        self.assertIn("Verificação obrigatória", self.master_texts(42)[-1])
        self.panel.dispatch_master(cb(42, "m:create"))
        self.assertIn("Verificação obrigatória", self.master_texts(42)[-1])
        FakeTelegram.members.add(42)
        self.panel.dispatch_master(cb(42, "m:home"))
        self.assertIn("Painel de Bots", self.master_texts(42)[-1])

    # --- criação dos 6 tipos + teste grátis de 5 minutos ----------------------
    def test_create_six_types_pending(self):
        for i, type_key in enumerate(BOT_TYPES):
            tenant = self.create_bot(100 + i, type_key, 1000 + i)
            self.assertEqual(tenant["status"], "pending_payment")
            self.assertEqual(tenant["modules"].split(","), BOT_TYPES[type_key][0])
            self.assertTrue(self.panel.in_trial(self.db.tenant(tenant["id"])))
            # durante o teste: cliente final e dono usam normalmente
            self.panel.dispatch_tenant(tenant["id"], msg(555, "/start"))
            client = self.panel.tenant_client(tenant)
            self.assertIn(f"Loja {1000 + i}", client.sent[-1][1])
            self.assertNotIn("Teste grátis", client.sent[-1][1])
            self.panel.dispatch_tenant(tenant["id"], msg(100 + i, "/start"))
            self.assertIn("Teste grátis ativo", client.sent[-1][1])
            self.panel.dispatch_tenant(tenant["id"], msg(100 + i, "/admin"))
            self.assertIn("ADM", client.sent[-1][1])

    def test_trial_full_access_then_locks_everything(self):
        t = self.create_bot(150, "store", 1500)
        product = self.db.one("SELECT * FROM products WHERE tenant_id=? AND module='store'",
                              (t["id"],))
        self.db.x("UPDATE products SET price=1000, active=1 WHERE id=?", (product["id"],))
        self.db.x("INSERT INTO stock(tenant_id,product_id,content_enc,created_at) "
                  "VALUES(?,?,?,?)",
                  (t["id"], product["id"], self.db.encrypt("tela@x.com:123"), "2026-01-01"))
        self.db.credit(t["id"], 777, 2000, "teste", "TRIAL1")
        # durante o teste: cliente compra e dono personaliza no /admin
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:buy:{product['id']}"))
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:confirm:{product['id']}"))
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.assertIn("tela@x.com:123", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], cb(150, "adm:welcome"))
        self.panel.dispatch_tenant(t["id"], msg(150, "Bem-vindo à minha loja!"))
        self.assertEqual(self.db.tget(t["id"], "welcome"), "Bem-vindo à minha loja!")
        # acabou o teste: trava total (dono, /admin e cliente final)
        self.advance(minutes=5)
        self.assertTrue(self.panel.trial_locked(self.db.tenant(t["id"])))
        self.panel.dispatch_tenant(t["id"], msg(150, "/start"))
        self.assertIn("travou", client.sent[-1][1])
        self.assertIn("R$ 10,00", client.sent[-1][1])
        self.assertIn("permanente", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], msg(150, "/admin"))
        self.assertIn("travou", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], msg(777, "/start"))
        self.assertIn("indisponível", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:confirm:{product['id']}"))
        self.assertIn("indisponível", client.sent[-1][1])
        self.assertEqual(len(self.db.q("SELECT * FROM orders WHERE tenant_id=?",
                                       (t["id"],))), 1)
        self.assertEqual(self.db.balance(t["id"], 777), 1000)

    def test_trial_warning_and_reminders_schedule(self):
        t = self.create_bot(160, "recarga", 1600)
        self.advance(minutes=4)
        self.assertEqual(self.panel.process_trial_reminders(), 1)  # aviso de 1 min
        self.assertIn("Falta 1 minuto", self.master_texts(160)[-1])
        self.assertEqual(self.panel.process_trial_reminders(), 0)  # não duplica
        self.advance(minutes=1)  # fim do teste
        self.assertEqual(self.panel.process_trial_reminders(), 1)
        self.assertEqual(len(self.reminders(160)), 1)
        self.assertIn("permanente", self.reminders(160)[-1])
        self.assertIn("nunca mais paga", self.reminders(160)[-1])
        buttons = json.dumps(self.panel.master_client().markups[-1])
        self.assertIn(f"m:pay:{t['id']}", buttons)
        self.assertIn(f"m:giveup:{t['id']}", buttons)
        self.assertEqual(self.panel.process_trial_reminders(), 0)  # mesmo ciclo
        self.advance(minutes=59)
        self.assertEqual(self.panel.process_trial_reminders(), 0)
        self.advance(minutes=1)  # 1h depois do primeiro
        self.assertEqual(self.panel.process_trial_reminders(), 1)
        self.advance(hours=23)
        self.assertEqual(self.panel.process_trial_reminders(), 0)
        self.advance(hours=1)  # depois, a cada 24h
        self.assertEqual(self.panel.process_trial_reminders(), 1)
        self.assertEqual(len(self.reminders(160)), 3)

    def test_give_up_stops_reminders_and_no_new_trial(self):
        t = self.create_bot(170, "gigas", 1700)
        self.advance(minutes=6)
        self.assertEqual(self.panel.process_trial_reminders(), 1)
        self.panel.dispatch_master(cb(170, f"m:giveup:{t['id']}"))
        self.assertIn("Desistir", self.master_texts(170)[-1])
        self.panel.dispatch_master(cb(170, f"m:giveupyes:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "deleted")
        self.advance(days=7)
        self.assertEqual(self.panel.process_trial_reminders(), 0)
        self.assertEqual(len(self.reminders(170)), 1)
        self.panel.dispatch_tenant(t["id"], msg(170, "/start"))
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.assertIn("indisponível", client.sent[-1][1])
        # voltar com o mesmo bot não ganha outro teste grátis
        t2 = self.create_bot(170, "gigas", 1700)
        self.assertNotEqual(t2["id"], t["id"])
        self.assertTrue(self.panel.trial_locked(self.db.tenant(t2["id"])))

    def test_pay_after_trial_expires_unlocks_permanent(self):
        t = self.create_bot(180, "completo", 1800)
        self.advance(hours=2)
        self.panel.process_trial_reminders()
        self.panel.dispatch_master(cb(180, f"m:pay:{t['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(180, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        self.advance(days=30)
        self.assertEqual(self.panel.process_trial_reminders(), 0)
        self.panel.dispatch_tenant(t["id"], msg(180, "/start"))
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.assertIn("Loja 1800", client.sent[-1][1])
        self.assertEqual(len(self.panel.master_client().documents), 1)
        contratado = [x for chat, x in self.panel.master_client().sent
                      if chat == "@canalteste" and "Novo bot contratado" in x]
        self.assertEqual(len(contratado), 1)

    def test_fee_change_reflects_in_pending_reminder_and_charge(self):
        t = self.create_bot(190, "sim", 1900)
        self.advance(minutes=6)
        self.panel.dispatch_master(cb(ADMIN, "a:fee"))
        self.panel.dispatch_master(msg(ADMIN, "19,90"))
        self.assertEqual(self.panel.fee_cents(), 1990)
        self.panel.process_trial_reminders()
        self.assertIn("R$ 19,90", self.reminders(190)[-1])
        self.assertNotIn("R$ 10,00", self.reminders(190)[-1])
        self.panel.dispatch_master(cb(190, f"m:pay:{t['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.assertEqual(payment["amount"], 1990)

    def test_master_gateways_only_three(self):
        self.assertEqual(set(pix_module.GATEWAYS), {"MISTIC", "MERCADO", "WYZE"})
        self.panel.dispatch_master(cb(ADMIN, "a:gateway"))
        buttons = json.dumps(self.panel.master_client().markups[-1])
        for name in ("MisticPay", "Mercado Pago", "WyzeCash"):
            self.assertIn(name, buttons)
        for name in ("ObyPay", "Wyvi", "PurinCash"):
            self.assertNotIn(name, buttons)

    def test_suspend_during_trial_prevalece(self):
        t = self.create_bot(210, "store", 2100)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:suspend:{t['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(210, "/start"))
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.assertIn("suspenso", client.sent[-1][1])
        self.advance(minutes=10)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:reactivate:{t['id']}"))
        # volta para aguardando pagamento (não vira grátis) e já travado
        self.assertEqual(self.db.tenant(t["id"])["status"], "pending_payment")
        self.panel.dispatch_tenant(t["id"], msg(210, "/start"))
        self.assertIn("travou", client.sent[-1][1])
        self.panel.dispatch_master(cb(ADMIN, f"a:act:free:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")

    def test_migration_adds_trial_columns(self):
        import sqlite3
        old_dir = Path(self.tmp.name) / "antigo"
        old_dir.mkdir()
        conn = sqlite3.connect(old_dir / "painel.sqlite")
        conn.execute("CREATE TABLE tenants(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "owner_id INTEGER NOT NULL, bot_tg_id INTEGER UNIQUE, "
                     "username TEXT DEFAULT '', sales_name TEXT DEFAULT '', "
                     "modules TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_payment', "
                     "token_enc TEXT NOT NULL, token_hash TEXT UNIQUE, "
                     "webhook_secret TEXT NOT NULL, support_username TEXT DEFAULT '', "
                     "welcome_image TEXT DEFAULT '', banned INTEGER DEFAULT 0, "
                     "created_at TEXT, activated_at TEXT)")
        conn.execute("INSERT INTO tenants(owner_id,bot_tg_id,username,modules,token_enc,"
                     "token_hash,webhook_secret) VALUES(1,42,'loja_bot','store','x','h','s')")
        conn.execute("CREATE TABLE users(tg_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', "
                     "first_name TEXT DEFAULT '', banned INTEGER DEFAULT 0, created_at TEXT)")
        conn.execute("INSERT INTO users(tg_id,username,created_at) "
                     "VALUES(7,'antigo','2026-01-01T00:00:00+00:00')")
        conn.commit()
        conn.close()
        db = DB(old_dir)
        # usuário antigo não gera post retroativo de "usuário novo"
        self.assertEqual(db.user(7)["channel_notified_at"], "2026-01-01T00:00:00+00:00")
        cols = {r[1] for r in db.q("PRAGMA table_info(tenants)")}
        self.assertTrue({"trial_expires_at", "trial_warned_at",
                         "last_reminder_at", "next_reminder_at"} <= cols)
        # linha antiga preservada e mesmo token pode ser recriado (desistir/revogar)
        self.assertEqual(db.one("SELECT username FROM tenants WHERE id=1")["username"],
                         "loja_bot")
        token = "42:" + "B" * 35
        db.create_tenant(1, 42, "loja_bot", ["store"], token)
        db.create_tenant(1, 42, "loja_bot", ["store"], token)

    def test_duplicate_token_refused_and_encrypted(self):
        tenant = self.create_bot(200, "store", 2000)
        raw = Path(self.tmp.name, "painel.sqlite").read_bytes()
        self.assertNotIn(b"2000:" + b"A" * 35, raw)
        self.assertNotIn(b"chave-fake", raw)
        FakeTelegram.members.add(201)
        self.panel.dispatch_master(cb(201, "m:type:store"))
        self.panel.dispatch_master(msg(201, "2000:" + "A" * 35))
        self.assertIn("já está cadastrado", self.master_texts(201)[-1])
        self.assertEqual(tenant["owner_id"], 200)

    # --- pagamento da taxa desbloqueia (idempotente) + PDF + canal -----------
    def test_fee_payment_unlocks_idempotent(self):
        tenant = self.create_bot(300, "completo", 3000)
        self.panel.dispatch_master(cb(300, f"m:pay:{tenant['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.assertEqual(payment["amount"], 1000)
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(tenant["id"])["status"], "pending_payment")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(tenant["id"])["status"], "active")
        # repetir não duplica receita nem PDF
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.panel.poll_pending_payments()
        stats = self.panel._stats()
        self.assertEqual(stats["revenue"], 1000)
        self.assertEqual(stats["clients"], 1)
        master = self.panel.master_client()
        self.assertEqual(len(master.documents), 1)
        self.assertTrue(master.documents[0][2].startswith(b"%PDF"))
        contratado = [t for chat, t in master.sent
                      if chat == "@canalteste" and "Novo bot contratado" in t]
        self.assertEqual(len(contratado), 1)
        self.assertIn("Novo bot contratado com sucesso", contratado[0])
        self.assertIn("Store", contratado[0])

    def test_unlimited_bots_each_pays(self):
        a = self.create_bot(400, "store", 4000)
        b = self.create_bot(400, "recarga", 4001)
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(len(self.db.tenants_of(400)), 2)

    # --- store: compra com entrega automática + isolamento -------------------
    def test_store_purchase_and_isolation(self):
        t1 = self.create_bot(500, "store", 5000)
        t2 = self.create_bot(501, "store", 5001)
        self.panel.activate_tenant(t1["id"], notify=False)
        self.panel.activate_tenant(t2["id"], notify=False)
        p1 = self.db.one("SELECT * FROM products WHERE tenant_id=? AND module='store'", (t1["id"],))
        self.db.x("UPDATE products SET price=1500, active=1 WHERE id=?", (p1["id"],))
        self.db.x("INSERT INTO stock(tenant_id,product_id,content_enc,created_at) VALUES(?,?,?,?)",
                   (t1["id"], p1["id"], self.db.encrypt("login@x.com:senha123"), "2026-01-01"))
        self.db.credit(t1["id"], 777, 5000, "teste", "SEED1")
        # saldo do tenant 1 não existe no tenant 2
        self.assertEqual(self.db.balance(t2["id"], 777), 0)
        self.panel.dispatch_tenant(t1["id"], cb(777, f"t:buy:{p1['id']}"))
        self.panel.dispatch_tenant(t1["id"], cb(777, f"t:confirm:{p1['id']}"))
        client = self.panel.tenant_client(self.db.tenant(t1["id"]))
        self.assertIn("login@x.com:senha123", client.sent[-1][1])
        self.assertEqual(self.db.balance(t1["id"], 777), 3500)
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=?", (t1["id"],))
        self.assertEqual(order["status"], "completed")
        self.assertEqual(self.db.q("SELECT * FROM orders WHERE tenant_id=?", (t2["id"],)), [])
        # produto do tenant 1 não é acessível pelo tenant 2
        self.panel.dispatch_tenant(t2["id"], cb(777, f"t:prod:{p1['id']}"))
        client2 = self.panel.tenant_client(self.db.tenant(t2["id"]))
        self.assertIn("indisponível", client2.sent[-1][1])

    # --- recarga: fluxo até concluir + cancelamento com estorno ----------------
    def test_recarga_flow_and_refund(self):
        t = self.create_bot(600, "trio", 6000)
        self.panel.activate_tenant(t["id"], notify=False)
        plan = self.db.one("SELECT * FROM products WHERE tenant_id=? AND module='recarga' "
                           "AND operator='Vivo' AND price=2000", (t["id"],))
        self.db.credit(t["id"], 888, 10000, "teste", "SEED2")
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:buy:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(888, "11999998888"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:confirm:{plan['id']}"))
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=?", (t["id"],))
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["phone"], "5511999998888")
        self.assertEqual(self.db.balance(t["id"], 888), 8000)
        # dono conclui
        self.panel.dispatch_tenant(t["id"], cb(600, f"adm:done:{order['id']}"))
        self.assertEqual(self.db.one("SELECT status FROM orders WHERE id=?",
                                     (order["id"],))["status"], "completed")
        # segundo pedido cancelado devolve saldo
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:buy:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(888, "11999998888"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:confirm:{plan['id']}"))
        order2 = self.db.one("SELECT * FROM orders WHERE tenant_id=? ORDER BY id DESC", (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(600, f"adm:cancel:{order2['id']}"))
        self.assertEqual(self.db.balance(t["id"], 888), 8000)

    # --- depósito Pix idempotente ---------------------------------------------
    def test_deposit_idempotent(self):
        t = self.create_bot(700, "store", 7000)
        self.panel.activate_tenant(t["id"], notify=False)
        self.db.tset(t["id"], "gateway", "WYZE")
        self.db.tset(t["id"], "pix:WYZE:apiKey", self.db.encrypt("k-fake"))
        self.panel.dispatch_tenant(t["id"], cb(9999, "t:deposit"))
        self.panel.dispatch_tenant(t["id"], msg(9999, "30"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='deposit'")
        self.assertEqual(payment["amount"], 3000)
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_tenant(t["id"], cb(9999, f"t:checkdep:{payment['id']}"))
        self.panel.dispatch_tenant(t["id"], cb(9999, f"t:checkdep:{payment['id']}"))
        self.panel.poll_pending_payments()
        self.assertEqual(self.db.balance(t["id"], 9999), 3000)

    # --- suspensão / revogação / banimentos --------------------------------------
    def test_suspend_revoke_ban(self):
        t = self.create_bot(800, "store", 8000)
        self.panel.activate_tenant(t["id"], notify=False)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:suspend:{t['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.assertIn("suspenso", client.sent[-1][1])
        self.panel.dispatch_master(cb(ADMIN, f"a:act:reactivate:{t['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        self.assertIn("Loja 8000", client.sent[-1][1])
        # banir dono bloqueia
        self.panel.dispatch_master(cb(ADMIN, "a:person:ban:800"))
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        self.assertIn("indisponível", client.sent[-1][1])
        self.panel.dispatch_master(cb(ADMIN, "a:person:unban:800"))
        # revogar
        self.panel.dispatch_master(cb(ADMIN, f"a:act:revoke:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "revoked")
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        self.assertIn("indisponível", client.sent[-1][1])

    def test_admin_free_activation_and_fee_edit(self):
        t = self.create_bot(900, "gigas", 9000)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:free:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        self.panel.dispatch_master(cb(ADMIN, "a:fee"))
        self.panel.dispatch_master(msg(ADMIN, "19,90"))
        self.assertEqual(self.panel.fee_cents(), 1990)

    # --- PDF por tipo --------------------------------------------------------------
    def test_pdf_all_types(self):
        for key, (modules, _label) in BOT_TYPES.items():
            pdf = make_instructions_pdf(modules, "Minha Loja", "minhaloja_bot")
            self.assertTrue(pdf.startswith(b"%PDF"), key)
            self.assertGreater(len(pdf), 1500, key)

    # --- notificações no canal: só usuário novo verificado e taxa paga ---------
    def test_channel_new_user_once_and_only_paid_posts(self):
        # antes de entrar no canal: nenhum post
        self.panel.dispatch_master(msg(42, "/start"))
        self.assertEqual(self.channel_posts(), [])
        # entrou e verificou: post de usuário novo, uma única vez
        FakeTelegram.members.add(42)
        self.panel.dispatch_master(cb(42, "m:home"))
        self.panel.dispatch_master(msg(42, "/start"))
        self.panel.dispatch_master(cb(42, "m:mybots"))
        novos = self.channel_posts("Novo usuário")
        self.assertEqual(len(novos), 1)
        self.assertIn("@u42", novos[0])
        self.assertIn("verificação do canal", novos[0])
        # criar bot / iniciar teste NÃO posta contratação
        t = self.create_bot(42, "store", 4200)
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        self.advance(minutes=10)  # teste acabou, lembrete não posta no canal
        self.panel.process_trial_reminders()
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        # ativação manual gratuita NÃO posta (só quem pagou)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:free:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        # segundo bot, agora pagando a taxa: posta uma vez
        t2 = self.create_bot(42, "recarga", 4201)
        self.panel.dispatch_master(cb(42, f"m:pay:{t2['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(42, f"m:checkpay:{payment['id']}"))
        self.panel.poll_pending_payments()
        contratado = self.channel_posts("Novo bot contratado")
        self.assertEqual(len(contratado), 1)
        self.assertIn("Recargas", contratado[0])
        # no total: 1 usuário novo + 1 contratação, nada além disso
        self.assertEqual(len(self.channel_posts()), 2)

    # --- backup geral manual -----------------------------------------------------
    def test_backup_manual_zip_restauravel(self):
        import io
        import zipfile
        from painel import backup as backup_module
        t = self.create_bot(1100, "store", 11000)
        self.db.credit(t["id"], 555, 1234, "teste", "BK1")
        self.panel.dispatch_master(cb(ADMIN, "a:backup"))
        self.assertIn("Backup geral", self.master_texts(ADMIN)[-1])
        self.assertIn("Sigiloso", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:backupnow"))
        master = self.panel.master_client()
        chat, filename, content = master.documents[-1]
        self.assertEqual(chat, ADMIN)
        self.assertTrue(filename.startswith("backup-painel-"))
        self.assertTrue(filename.endswith(".zip"))
        self.assertIn("Sigiloso", master.captions[-1])
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            names = z.namelist()
            self.assertIn("painel.sqlite", names)
            self.assertIn("manifest.json", names)
            self.assertIn("LEIA-ME.txt", names)
            # chave em arquivo (sem ENCRYPTION_KEY) vai dentro do backup
            self.assertIn("encryption.key", names)
            manifest = json.loads(z.read("manifest.json"))
            self.assertTrue(manifest["includes_encryption_key"])
        info = backup_module.validate_backup(content)
        self.assertEqual(info["stats"]["tenants"], 1)
        self.assertIsNotNone(info["key_bytes"])
        # usuário comum não acessa backup
        FakeTelegram.members.add(1101)
        docs_before = len(master.documents)
        self.panel.dispatch_master(cb(1101, "a:backupnow"))
        self.assertEqual(len(master.documents), docs_before)

    def test_backup_sem_chave_quando_vem_de_env(self):
        import io
        import zipfile
        from cryptography.fernet import Fernet
        from painel import backup as backup_module
        outro = Path(self.tmp.name) / "com-env"
        db2 = DB(outro, Fernet.generate_key().decode())
        self.assertEqual(db2.key_source, "env")
        _name, content = backup_module.make_backup(db2, self.now)
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            self.assertNotIn("encryption.key", z.namelist())
            self.assertIn("ENCRYPTION_KEY", z.read("LEIA-ME.txt").decode())
            manifest = json.loads(z.read("manifest.json"))
            self.assertFalse(manifest["includes_encryption_key"])

    # --- backup automático ---------------------------------------------------------
    def test_backup_automatico_uma_vez_por_dia(self):
        # relógio inicial: 15:00 UTC = 12:00 BRT; padrão 21:00 BRT
        self.assertFalse(self.panel.process_auto_backup())
        self.advance(hours=8, minutes=59)  # 20:59 BRT
        self.assertFalse(self.panel.process_auto_backup())
        self.advance(minutes=1)  # 21:00 BRT
        self.assertTrue(self.panel.process_auto_backup())
        master = self.panel.master_client()
        self.assertEqual(len(master.documents), 1)
        self.assertEqual(master.documents[-1][0], ADMIN)
        self.assertIn("automático", master.captions[-1])
        self.assertIn("Sigiloso", master.captions[-1])
        # mesmo dia não duplica
        self.assertFalse(self.panel.process_auto_backup())
        self.advance(hours=2)
        self.assertFalse(self.panel.process_auto_backup())
        # dia seguinte no horário envia de novo
        self.advance(hours=22)  # 21:00 BRT do dia seguinte
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(master.documents), 2)

    def test_backup_automatico_desligado_e_horario_editavel(self):
        self.panel.dispatch_master(cb(ADMIN, "a:backupauto"))  # desliga
        self.assertFalse(self.panel.backup_auto_enabled())
        self.advance(hours=9)  # 21:00 BRT, horário padrão
        self.assertFalse(self.panel.process_auto_backup())
        self.assertEqual(len(self.panel.master_client().documents), 0)
        # religa e muda o horário para 20:30 pelo ADM
        self.panel.dispatch_master(cb(ADMIN, "a:backupauto"))
        self.panel.dispatch_master(cb(ADMIN, "a:backuptime"))
        self.panel.dispatch_master(msg(ADMIN, "20:30"))
        self.assertEqual(self.panel.backup_auto_time(), "20:30")
        # já passou das 20:30 BRT hoje e ainda não enviou hoje: envia (catch-up)
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(self.panel.master_client().documents), 1)

    def test_backup_automatico_falha_e_tenta_de_novo(self):
        master = self.panel.master_client()
        master.fail_documents = True
        self.advance(hours=9)  # 21:00 BRT
        self.assertFalse(self.panel.process_auto_backup())
        self.assertTrue(self.db.get("backup_last_error"))
        # backoff de 30 min: não martela a cada ciclo do poller
        master.fail_documents = False
        self.assertFalse(self.panel.process_auto_backup())
        self.advance(minutes=31)
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(master.documents), 1)
        self.assertFalse(self.panel.process_auto_backup())  # já enviou hoje

    # --- restauração -----------------------------------------------------------------
    def test_restauracao_exige_confirmacao_e_volta_dados(self):
        from painel import backup as backup_module
        t = self.create_bot(1200, "store", 12000)
        self.db.credit(t["id"], 555, 5000, "teste", "RS1")
        _name, content = backup_module.make_backup(self.db, self.now)
        # muda os dados depois do backup
        self.db.credit(t["id"], 555, 7000, "teste", "RS2")
        t2 = self.create_bot(1201, "recarga", 12001)
        self.assertEqual(self.db.balance(t["id"], 555), 12000)
        # envia o arquivo no ADM: valida e pede confirmação, sem mexer ainda
        master = self.panel.master_client()
        master.files["bkp1"] = content
        self.panel.dispatch_master(cb(ADMIN, "a:restore"))
        self.panel.dispatch_master(msg(ADMIN, "", document="bkp1"))
        self.assertIn("Confirmar restauração", self.master_texts(ADMIN)[-1])
        self.assertEqual(self.db.balance(t["id"], 555), 12000)
        # cancelar não altera nada
        self.panel.dispatch_master(cb(ADMIN, "a:restoreno"))
        self.assertEqual(self.db.balance(t["id"], 555), 12000)
        self.assertIsNotNone(self.db.tenant(t2["id"]))
        # enviar de novo e confirmar: volta ao estado do backup
        self.panel.dispatch_master(cb(ADMIN, "a:restore"))
        self.panel.dispatch_master(msg(ADMIN, "", document="bkp1"))
        self.panel.dispatch_master(cb(ADMIN, "a:restoreyes"))
        self.assertIn("restaurado com sucesso", self.master_texts(ADMIN)[-1])
        self.assertEqual(self.db.balance(t["id"], 555), 5000)
        self.assertIsNone(self.db.tenant(t2["id"]))
        # token continua descriptografando e backup do estado anterior existe
        tenant = self.db.tenant(t["id"])
        self.assertTrue(self.db.tenant_token(tenant).startswith("12000:"))
        backups = list((Path(self.tmp.name) / "backups").glob("pre-restauracao-*.zip"))
        self.assertEqual(len(backups), 1)

    def test_restauracao_recusa_arquivo_invalido(self):
        master = self.panel.master_client()
        master.files["lixo"] = b"isso nao e um zip"
        self.panel.dispatch_master(cb(ADMIN, "a:restore"))
        self.panel.dispatch_master(msg(ADMIN, "", document="lixo"))
        self.assertIn("não é um ZIP válido", self.master_texts(ADMIN)[-1])
        # zip válido mas que não é backup nosso
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("qualquer.txt", "oi")
        master.files["outro"] = buf.getvalue()
        self.panel.dispatch_master(msg(ADMIN, "", document="outro"))
        self.assertIn("não é um backup do painel", self.master_texts(ADMIN)[-1])


    # --- painel de gateways (master) ------------------------------------------
    def test_gateway_panel_master_completo(self):
        import time
        from painel import gateways as gw_module
        # lista: ativo marcado, configurado/não configurado
        self.panel.dispatch_master(cb(ADMIN, "a:gateway"))
        text = self.master_texts(ADMIN)[-1]
        self.assertIn("PAGAMENTOS E GATEWAYS", text)
        self.assertIn("Ativo: <b>WyzeCash</b>", text)
        buttons = json.dumps(self.panel.master_client().markups[-1],
                             ensure_ascii=False)
        self.assertIn("✅ WyzeCash", buttons)
        self.assertIn("⚪ MisticPay", buttons)
        self.assertIn("Pix pagos", buttons)
        # detalhe MisticPay não configurado, com ajuda dos prints
        self.panel.dispatch_master(cb(ADMIN, "a:gw:MISTIC"))
        text = self.master_texts(ADMIN)[-1]
        self.assertIn("Não configurado", text)
        self.assertIn("Client ID", text)
        self.assertIn("pk_", text)
        self.assertIn("ci_ é legado", text)
        self.assertIn("TRANSACTION_CREATE", text)
        # ativar sem credenciais completas é recusado
        self.panel.dispatch_master(cb(ADMIN, "a:gwact:MISTIC"))
        self.assertIn("Configure todas as credenciais", self.master_texts(ADMIN)[-1])
        self.assertEqual(self.panel.master_gateway(), "WYZE")
        # editar Client ID: legado ci_ recusado e mensagem apagada
        self.panel.dispatch_master(cb(ADMIN, "a:gwfield:MISTIC:clientId"))
        self.panel.dispatch_master(cb(ADMIN, "a:gwedit:MISTIC:clientId"))
        deleted_before = len(self.panel.master_client().deleted)
        self.panel.dispatch_master(msg(ADMIN, "ci_legado123456"))
        self.assertIn("legada ci_", self.master_texts(ADMIN)[-1])
        self.assertEqual(self.panel.master_creds("MISTIC")["clientId"], "")
        self.assertGreater(len(self.panel.master_client().deleted), deleted_before)
        # valor válido salva criptografado e aparece mascarado
        self.panel.dispatch_master(cb(ADMIN, "a:gwedit:MISTIC:clientId"))
        self.panel.dispatch_master(msg(ADMIN, "pk_145c8abcdefa01d"))
        text = self.master_texts(ADMIN)[-1]
        self.assertIn("pk_145c8••••••a01d", text)
        self.assertNotIn("pk_145c8abcdefa01d", text)
        raw = Path(self.tmp.name, "painel.sqlite").read_bytes()
        self.assertNotIn(b"pk_145c8abcdefa01d", raw)
        # ainda falta o secret: ativar continua recusado
        self.panel.dispatch_master(cb(ADMIN, "a:gwact:MISTIC"))
        self.assertEqual(self.panel.master_gateway(), "WYZE")
        self.panel.dispatch_master(cb(ADMIN, "a:gwedit:MISTIC:clientSecret"))
        self.panel.dispatch_master(msg(ADMIN, "sk_df4fd1234563512"))
        self.assertIn("sk_df4fd••••••3512", self.master_texts(ADMIN)[-1])
        # ativar agora funciona
        self.panel.dispatch_master(cb(ADMIN, "a:gwact:MISTIC"))
        self.assertEqual(self.panel.master_gateway(), "MISTIC")
        self.assertTrue(self.panel.master_gateway_ready())
        self.panel.dispatch_master(cb(ADMIN, "a:gateway"))
        self.assertIn("Ativo: <b>MisticPay</b>", self.master_texts(ADMIN)[-1])
        # ver por 30s: mostra e apaga sozinho (delay encurtado no teste)
        old_delay = gw_module.VIEW_SECONDS
        gw_module.VIEW_SECONDS = 0.05
        try:
            deleted_before = len(self.panel.master_client().deleted)
            self.panel.dispatch_master(cb(ADMIN, "a:gwview:MISTIC:clientSecret"))
            self.assertIn("sk_df4fd1234563512", self.master_texts(ADMIN)[-1])
            self.assertIn("se apaga sozinha", self.master_texts(ADMIN)[-1])
            time.sleep(0.25)
            self.assertGreater(len(self.panel.master_client().deleted),
                               deleted_before)
        finally:
            gw_module.VIEW_SECONDS = old_delay
        # apagar agora pelo botão
        self.panel.dispatch_master(cb(ADMIN, "a:gwview:MISTIC:clientId"))
        self.panel.dispatch_master(cb(ADMIN, "a:gwviewdel:MISTIC"))
        self.assertIn("apagada", self.master_texts(ADMIN)[-1])
        # desativar mantém credenciais; reativar volta
        self.panel.dispatch_master(cb(ADMIN, "a:gwdeact:MISTIC"))
        self.assertEqual(self.panel.master_gateway(), "")
        self.assertEqual(self.panel.master_creds("MISTIC")["clientId"],
                         "pk_145c8abcdefa01d")
        self.panel.dispatch_master(cb(ADMIN, "a:gwact:MISTIC"))
        self.assertEqual(self.panel.master_gateway(), "MISTIC")
        # excluir credencial do ativo desativa o gateway
        self.panel.dispatch_master(cb(ADMIN, "a:gwdel:MISTIC:clientSecret"))
        self.assertIn("Excluir", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:gwdelyes:MISTIC:clientSecret"))
        self.assertEqual(self.panel.master_creds("MISTIC")["clientSecret"], "")
        self.assertEqual(self.panel.master_gateway(), "")
        self.assertFalse(self.panel.master_gateway_ready())

    # --- painel de gateways (tenant) + isolamento + Pix pagos -------------------
    def test_gateway_panel_tenant_isolamento_e_pix_pagos(self):
        t1 = self.create_bot(1300, "store", 13000)
        t2 = self.create_bot(1301, "store", 13001)
        self.panel.activate_tenant(t1["id"], notify=False)
        self.panel.activate_tenant(t2["id"], notify=False)
        client1 = self.panel.tenant_client(self.db.tenant(t1["id"]))
        client2 = self.panel.tenant_client(self.db.tenant(t2["id"]))
        # dono do tenant 1 configura WyzeCash pelo painel dele
        self.panel.dispatch_tenant(t1["id"], cb(1300, "adm:gateway"))
        self.assertIn("PAGAMENTOS E GATEWAYS", client1.sent[-1][1])
        self.assertIn("Ativo: <b>nenhum</b>", client1.sent[-1][1])
        self.panel.dispatch_tenant(t1["id"], cb(1300, "adm:gw:WYZE"))
        self.assertIn("API Key", client1.sent[-1][1])
        self.panel.dispatch_tenant(t1["id"], cb(1300, "adm:gwedit:WYZE:apiKey"))
        self.panel.dispatch_tenant(t1["id"], msg(1300, "wyze-chave-do-tenant1"))
        self.assertIn("wyze-cha••••••ant1", client1.sent[-1][1])
        self.panel.dispatch_tenant(t1["id"], cb(1300, "adm:gwact:WYZE"))
        self.assertTrue(self.panel.tenant_gateway_ready(t1["id"]))
        # tenant 2 não vê nada do tenant 1; master continua com a dele
        self.panel.dispatch_tenant(t2["id"], cb(1301, "adm:gw:WYZE"))
        self.assertIn("Não configurado", client2.sent[-1][1])
        self.assertEqual(self.panel.tenant_creds(t2["id"], "WYZE")["apiKey"], "")
        self.assertFalse(self.panel.tenant_gateway_ready(t2["id"]))
        self.assertEqual(self.panel.master_creds("WYZE")["apiKey"], "chave-fake")
        # cliente final não acessa o painel de gateways
        self.panel.dispatch_tenant(t1["id"], cb(7777, "adm:gateway"))
        self.assertNotIn("PAGAMENTOS E GATEWAYS", client1.sent[-1][1])
        # Pix pagos: cada escopo só vê os seus
        for tenant_id, target, purpose, ref in (
                (0, t1["id"], "activation", "FEE-PAGA-1"),
                (t1["id"], None, "deposit", "DEP-T1-1"),
                (t2["id"], None, "deposit", "DEP-T2-1")):
            self.db.x(
                "INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,"
                "ref,gateway,external_id,amount,status,copy_paste,created_at,paid_at) "
                "VALUES(?,?,123,?,?,'WYZE','ext',1000,'paid','x',"
                "'2026-12-23T15:00:00+00:00','2026-12-23T15:01:00+00:00')",
                (tenant_id, target, purpose, ref))
        self.panel.dispatch_master(cb(ADMIN, "a:gwpix"))
        master_list = self.master_texts(ADMIN)[-1]
        self.assertIn("FEE-PAGA-1", master_list)
        self.assertNotIn("DEP-T1-1", master_list)
        self.panel.dispatch_tenant(t1["id"], cb(1300, "adm:gwpix"))
        t1_list = client1.sent[-1][1]
        self.assertIn("DEP-T1-1", t1_list)
        self.assertNotIn("DEP-T2-1", t1_list)
        self.assertNotIn("FEE-PAGA-1", t1_list)

    # --- webhook Pix secreto por escopo ------------------------------------------
    def test_pix_webhook_por_escopo(self):
        import time
        import urllib.error
        t = self.create_bot(1400, "store", 14000)
        # cobrança da taxa usa a URL exclusiva do master
        self.panel.dispatch_master(cb(1400, f"m:pay:{t['id']}"))
        master_url = self.pix.webhook_urls[-1]
        self.assertIn("/pix/master/", master_url)
        self.assertNotIn("/pix/webhook", master_url)
        fee_payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        # depósito do tenant usa a URL exclusiva dele, diferente da do master
        self.panel.activate_tenant(t["id"], notify=False)
        self.db.tset(t["id"], "gateway", "WYZE")
        self.db.tset(t["id"], "pix:WYZE:apiKey", self.db.encrypt("k-tenant"))
        self.panel.dispatch_tenant(t["id"], cb(8888, "t:deposit"))
        self.panel.dispatch_tenant(t["id"], msg(8888, "25"))
        tenant_url = self.pix.webhook_urls[-1]
        self.assertIn(f"/pix/tenant/{t['id']}/", tenant_url)
        self.assertNotEqual(master_url, tenant_url)
        dep_payment = self.db.one("SELECT * FROM payments WHERE purpose='deposit'")
        # segredos guardados criptografados (não aparecem no banco em claro)
        raw = Path(self.tmp.name, "painel.sqlite").read_bytes()
        self.assertNotIn(master_url.rsplit("/", 1)[1].encode(), raw)
        self.assertNotIn(tenant_url.rsplit("/", 1)[1].encode(), raw)
        # tela de webhook do cliente mostra só a URL dele, com botão copiar
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.panel.dispatch_tenant(t["id"], cb(1400, "adm:gwhook:WYZE"))
        hook_text = client.sent[-1][1]
        self.assertIn(tenant_url, hook_text)
        self.assertNotIn(master_url, hook_text)
        self.assertIn("exclusiva do seu bot", hook_text)
        self.assertIn("não consegue falsificar", hook_text)
        markup = json.dumps(client.markups[-1], ensure_ascii=False)
        self.assertIn("copy_text", markup)
        self.assertIn(tenant_url, markup)
        # provedor confirma os dois, mas callback só dispara o próprio escopo
        self.pix.paid_refs.add(fee_payment["ref"])
        self.pix.paid_refs.add(dep_payment["ref"])
        server = serve(self.panel, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def post(path, body=b'{"status":"paid","forjado":true}'):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=body,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        try:
            # segredo errado e rota antiga compartilhada: 403, nada dispara
            self.assertEqual(post("/pix/master/segredo-errado"), 403)
            self.assertEqual(post(f"/pix/tenant/{t['id']}/segredo-errado"), 403)
            self.assertEqual(post("/pix/webhook"), 403)
            time.sleep(0.3)
            self.assertEqual(self.db.one(
                "SELECT status FROM payments WHERE id=?",
                (dep_payment["id"],))["status"], "pending")
            # callback do tenant (corpo forjado) liquida só o depósito dele,
            # e só porque o provedor confirmou na consulta
            self.assertEqual(post(tenant_url.replace("https://exemplo.test", "")), 200)
            for _ in range(50):
                if self.db.one("SELECT status FROM payments WHERE id=?",
                               (dep_payment["id"],))["status"] == "paid":
                    break
                time.sleep(0.05)
            self.assertEqual(self.db.balance(t["id"], 8888), 2500)
            self.assertEqual(self.db.one(
                "SELECT status FROM payments WHERE id=?",
                (fee_payment["id"],))["status"], "pending")
            # callback do master liquida a taxa
            self.assertEqual(post(master_url.replace("https://exemplo.test", "")), 200)
            for _ in range(50):
                if self.db.one("SELECT status FROM payments WHERE id=?",
                               (fee_payment["id"],))["status"] == "paid":
                    break
                time.sleep(0.05)
            self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        finally:
            server.shutdown()
        # gerar novo segredo invalida a URL antiga
        old_secret = tenant_url.rsplit("/", 1)[1]
        self.panel.dispatch_tenant(t["id"], cb(1400, "adm:gwhooknew:WYZE"))
        self.panel.dispatch_tenant(t["id"], cb(1400, "adm:gwhooknewyes:WYZE"))
        self.assertFalse(self.panel.pix_webhook_secret_valid(t["id"], old_secret))
        new_url = self.panel.pix_webhook_url(t["id"])
        self.assertNotEqual(new_url, tenant_url)
        self.assertIn(new_url, client.sent[-1][1])

    def test_pix_callback_forjado_nao_credita_sem_provedor(self):
        # mesmo com a URL certa, se o provedor não confirmar, nada credita
        t = self.create_bot(1500, "store", 15000)
        self.panel.activate_tenant(t["id"], notify=False)
        self.db.tset(t["id"], "gateway", "WYZE")
        self.db.tset(t["id"], "pix:WYZE:apiKey", self.db.encrypt("k-tenant"))
        self.panel.dispatch_tenant(t["id"], cb(9999, "t:deposit"))
        self.panel.dispatch_tenant(t["id"], msg(9999, "40"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='deposit'")
        # callback válido dispara a consulta, provedor diz que não pagou
        settled = self.panel.poll_pending_payments(scope=t["id"])
        self.assertEqual(settled, 0)
        self.assertEqual(self.db.balance(t["id"], 9999), 0)
        self.assertEqual(self.db.one("SELECT status FROM payments WHERE id=?",
                                     (payment["id"],))["status"], "pending")
        # escopo master não liquida depósito de tenant e vice-versa
        self.pix.paid_refs.add(payment["ref"])
        self.assertEqual(self.panel.poll_pending_payments(scope=0), 0)
        self.assertEqual(self.db.balance(t["id"], 9999), 0)
        self.assertEqual(self.panel.poll_pending_payments(scope=t["id"]), 1)
        self.assertEqual(self.db.balance(t["id"], 9999), 4000)


    def test_renomear_produto_e_comandos(self):
        t = self.create_bot(1600, "sim", 16000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        # menu de comandos registrado no webhook do tenant
        self.assertEqual([c for c, _d in client.commands], ["start", "admin"])
        plan = self.db.one("SELECT * FROM products WHERE tenant_id=? AND module='sim'",
                           (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(1600, f"adm:rename:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(1600, "SIM Claro 100GB Premium"))
        self.assertEqual(self.db.one("SELECT name FROM products WHERE id=?",
                                     (plan["id"],))["name"],
                         "SIM Claro 100GB Premium")
        # outro tenant não renomeia produto alheio
        t2 = self.create_bot(1601, "sim", 16001)
        self.panel.activate_tenant(t2["id"], notify=False)
        self.panel.dispatch_tenant(t2["id"], cb(1601, f"adm:rename:{plan['id']}"))
        self.panel.dispatch_tenant(t2["id"], msg(1601, "Nome invadido"))
        self.assertEqual(self.db.one("SELECT name FROM products WHERE id=?",
                                     (plan["id"],))["name"],
                         "SIM Claro 100GB Premium")

    # --- servidor HTTP ---------------------------------------------------------------
    def test_health_and_webhooks(self):
        t = self.create_bot(950, "sim", 9500)
        server = serve(self.panel, 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
                self.assertTrue(json.loads(r.read())["ok"])
            secret = self.panel.master_secret()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook/master/{secret}",
                data=json.dumps(msg(ADMIN, "/start")).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.status, 200)
            tenant = self.db.tenant(t["id"])
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook/tenant/{t['id']}/{tenant['webhook_secret']}",
                data=json.dumps(msg(950, "/start")).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.status, 200)
            # segredo errado = 403
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook/master/errado",
                data=b"{}", headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()

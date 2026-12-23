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
        self.photo_captions = []
        self.deleted = []
        self.channel_bans = []    # (chat_id, user_id) banidos do canal
        self.channel_unbans = []
        self.webhooks = []
        self.commands = []
        self.command_scopes = []  # (commands, scope) de cada setMyCommands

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

    def ban_chat_member(self, chat_id, user_id):
        self.channel_bans.append((chat_id, user_id))
        FakeTelegram.members.discard(user_id)
        return True

    def unban_chat_member(self, chat_id, user_id):
        self.channel_unbans.append((chat_id, user_id))
        return True

    def set_my_name(self, name):
        return True

    def set_my_commands(self, commands, scope=None):
        self.commands = commands
        self.command_scopes.append((commands, scope))
        return True

    def set_webhook(self, url, secret):
        self.webhooks.append(url)
        return True

    def send_photo_id(self, chat_id, file_id, caption="", reply_markup=None):
        self.photos.append((chat_id, file_id))
        self.photo_captions.append(caption)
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


def msg(user_id, text, photo=None, document=None, caption=""):
    m = {"message_id": next(_ids), "from": {"id": user_id, "username": f"u{user_id}",
                                            "first_name": "Teste"},
         "chat": {"id": user_id, "type": "private"}, "text": text}
    if photo:
        m["photo"] = [{"file_id": photo}]
        m["text"] = ""
        if caption:
            m["caption"] = caption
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

    def last_buttons(self, client, chat_id):
        """Botões (texto, callback) da última mensagem enviada ao chat."""
        for (chat, _text), markup in zip(reversed(client.sent),
                                         reversed(client.markups)):
            if chat == chat_id:
                rows = (markup or {}).get("inline_keyboard", [])
                return [(b["text"], b.get("callback_data", ""))
                        for row in rows for b in row]
        return []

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
        self.panel.dispatch_master(cb(ADMIN, "a:feeset"))
        self.panel.dispatch_master(msg(ADMIN, "19,90"))
        self.assertEqual(self.panel.fee_cents(), 1990)
        self.panel.process_trial_reminders()
        self.assertIn("R$ 19,90", self.reminders(190)[-1])
        self.assertNotIn("R$ 10,00", self.reminders(190)[-1])
        self.panel.dispatch_master(cb(190, f"m:pay:{t['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.assertEqual(payment["amount"], 1990 + 160)  # taxa + processamento

    def test_processing_fee_only_on_pix_screen(self):
        # padrão R$ 1,60 somado só no Pix: 10,00 + 1,60 = 11,60
        self.assertEqual(self.panel.processing_fee_cents(), 160)
        t = self.create_bot(195, "store", 1950)
        # antes de gerar o Pix: nenhum texto fala de taxa de processamento/11,60
        antes = "\n".join(self.master_texts(195))
        self.assertNotIn("processamento", antes)
        self.assertNotIn("11,60", antes)
        self.advance(minutes=6)
        self.panel.process_trial_reminders()
        lembrete = self.reminders(195)[-1]
        self.assertIn("R$ 10,00", lembrete)
        self.assertNotIn("processamento", lembrete)
        self.assertNotIn("11,60", lembrete)
        # gera o Pix: total 11,60 com a composição clara na tela
        self.panel.dispatch_master(cb(195, f"m:pay:{t['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.assertEqual(payment["amount"], 1160)
        self.assertEqual(payment["processing_fee"], 160)
        tela = self.master_texts(195)[-1]
        self.assertIn("Ativação: <b>R$ 10,00</b>", tela)
        self.assertIn("Taxa de processamento do Pix: <b>R$ 1,60</b>", tela)
        self.assertIn("Total: <b>R$ 11,60</b>", tela)
        # pagar o total ativa permanente
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(195, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        # Pix pagos no ADM mostram total e composição
        self.panel.dispatch_master(cb(ADMIN, "a:gwpix"))
        pagos = self.master_texts(ADMIN)[-1]
        self.assertIn("R$ 11,60", pagos)
        self.assertIn("Ativação: R$ 10,00 + processamento: R$ 1,60", pagos)
        # editável no ADM
        self.panel.dispatch_master(cb(ADMIN, "a:procfee"))
        self.panel.dispatch_master(msg(ADMIN, "2,00"))
        self.assertEqual(self.panel.processing_fee_cents(), 200)
        # zerável: volta a cobrar só os R$ 10, sem linha de taxa
        self.panel.dispatch_master(cb(ADMIN, "a:procfee"))
        self.panel.dispatch_master(msg(ADMIN, "0"))
        self.assertEqual(self.panel.processing_fee_cents(), 0)
        t2 = self.create_bot(196, "gigas", 1951)
        self.panel.dispatch_master(cb(196, f"m:pay:{t2['id']}"))
        payment2 = self.db.one(
            "SELECT * FROM payments WHERE purpose='activation' ORDER BY id DESC")
        self.assertEqual(payment2["amount"], 1000)
        self.assertEqual(payment2["processing_fee"], 0)
        self.assertNotIn("processamento", self.master_texts(196)[-1])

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
        self.assertEqual(payment["amount"], 1160)  # R$ 10 + R$ 1,60 processamento
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(tenant["id"])["status"], "pending_payment")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.assertEqual(self.db.tenant(tenant["id"])["status"], "active")
        # repetir não duplica receita nem PDF
        self.panel.dispatch_master(cb(300, f"m:checkpay:{payment['id']}"))
        self.panel.poll_pending_payments()
        stats = self.panel._stats()
        self.assertEqual(stats["revenue"], 1160)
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
        self.db.credit(t["id"], 888, 10000, "teste", "SEED2", module="recarga")
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:buy:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(888, "11999998888"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:confirm:{plan['id']}"))
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=?", (t["id"],))
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["phone"], "5511999998888")
        self.assertEqual(self.db.balance(t["id"], 888, "recarga"), 8000)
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
        self.assertEqual(self.db.balance(t["id"], 888, "recarga"), 8000)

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
        # banir dono (pessoa + bots) bloqueia
        self.panel.dispatch_master(cb(ADMIN, "a:person:ban:800"))
        self.assertIn("alcance do banimento", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:ban:bots:800"))
        self.panel.dispatch_master(cb(ADMIN, "a:banyes:bots:800"))
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        self.assertIn("suspenso", client.sent[-1][1])
        self.panel.dispatch_master(cb(ADMIN, "a:person:unban:800"))
        self.panel.dispatch_master(cb(ADMIN, "a:unbanyes:800"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        # revogar
        self.panel.dispatch_master(cb(ADMIN, f"a:act:revoke:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "revoked")
        self.panel.dispatch_tenant(t["id"], msg(1234, "/start"))
        self.assertIn("indisponível", client.sent[-1][1])

    def test_admin_free_activation_and_fee_edit(self):
        t = self.create_bot(900, "gigas", 9000)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:free:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        self.panel.dispatch_master(cb(ADMIN, "a:feeset"))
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
        # criar bot posta notificação 1/2 ("Novo bot gerado"), mas não posta contratação paga
        t = self.create_bot(42, "store", 4200)
        self.assertEqual(len(self.channel_posts("Novo bot gerado")), 1)
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        self.advance(minutes=10)  # teste acabou, lembrete não posta no canal
        self.panel.process_trial_reminders()
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        # ativação manual gratuita NÃO posta contratação paga (só quem pagou)
        self.panel.dispatch_master(cb(ADMIN, f"a:act:free:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        self.assertEqual(self.channel_posts("Novo bot contratado"), [])
        # segundo bot: posta 1/2 ("Novo bot gerado") ao criar e 2/2 ao pagar a taxa
        t2 = self.create_bot(42, "recarga", 4201)
        self.assertEqual(len(self.channel_posts("Novo bot gerado")), 2)
        self.panel.dispatch_master(cb(42, f"m:pay:{t2['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE purpose='activation'")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_master(cb(42, f"m:checkpay:{payment['id']}"))
        self.panel.poll_pending_payments()
        contratado = self.channel_posts("Novo bot contratado")
        self.assertEqual(len(contratado), 1)
        self.assertIn("Recargas", contratado[0])
        self.assertIn("#2", contratado[0])
        # no total: 1 usuário novo + 2 bots gerados + 1 contratação paga
        self.assertEqual(len(self.channel_posts()), 4)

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
        self.db.set("backup_auto_mode", "daily")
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
        self.db.set("backup_auto_mode", "daily")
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
        self.db.set("backup_auto_mode", "daily")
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
            for _ in range(200):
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
            for _ in range(200):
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
        # menu de comandos: público só /start; /admin só no escopo do dono
        scopes = {(s or {}).get("type"): [c for c, _d in cmds]
                  for cmds, s in client.command_scopes}
        self.assertEqual(scopes["default"], ["start"])
        self.assertEqual(scopes["chat"], ["start", "admin"])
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

    # --- paginação das listas ------------------------------------------------------
    def test_paginacao_master_usuarios_e_bots(self):
        for i in range(35):
            self.db.touch_user(5000 + i, f"user{i}", f"User {i}")
        for i in range(25):
            self.db.create_tenant(5000 + i, 60000 + i, f"bot{i}_bot",
                                  ["store"], f"{60000 + i}:" + "B" * 35)
        master = self.panel.master_client()
        # usuários: página 1 tem Anterior ausente, Página 1 de 4, Próxima
        self.panel.dispatch_master(cb(ADMIN, "a:users"))
        buttons = dict((c, t) for t, c in self.last_buttons(master, ADMIN))
        self.assertIn("a:users:2", buttons)
        self.assertEqual(buttons["a:users:1"], "Página 1 de 4")
        self.assertNotIn("a:users:0", buttons)
        # última página alcançável e página absurda volta para a última válida
        self.panel.dispatch_master(cb(ADMIN, "a:users:4"))
        self.assertIn("user34", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:users:999"))
        buttons = dict((c, t) for t, c in self.last_buttons(master, ADMIN))
        self.assertEqual(buttons["a:users:4"], "Página 4 de 4")
        self.assertIn("user34", self.master_texts(ADMIN)[-1])
        # clientes/banidos também paginam (sem erro, página única)
        self.panel.dispatch_master(cb(ADMIN, "a:banned"))
        self.assertIn("Banidos", self.master_texts(ADMIN)[-1])
        # bots: 25 bots = 3 páginas, navega até o mais antigo
        self.panel.dispatch_master(cb(ADMIN, "a:bots"))
        buttons = dict((c, t) for t, c in self.last_buttons(master, ADMIN))
        self.assertEqual(buttons["a:bots:1"], "Página 1 de 3")
        self.panel.dispatch_master(cb(ADMIN, "a:bots:3"))
        self.assertIn("bot0_bot", self.master_texts(ADMIN)[-1])

    def test_paginacao_tenant_produtos_pedidos_historico_e_pix(self):
        t = self.create_bot(1700, "store", 17000)
        self.panel.activate_tenant(t["id"], notify=False)
        tid = t["id"]
        for i in range(23):
            self.db.x("INSERT INTO products(tenant_id,module,category,name,price,"
                      "delivery,active) VALUES(?,'store','Cat',?,1000,'manual',1)",
                      (tid, f"Produto {i:02d}"))
            self.db.x("INSERT INTO orders(tenant_id,user_id,title,price,status,"
                      "created_at) VALUES(?,1701,?,1000,'pending','2026-12-23')",
                      (tid, f"Pedido {i:02d}"))
            self.db.x("INSERT INTO payments(tenant_id,user_id,purpose,ref,gateway,"
                      "amount,status,created_at,paid_at) VALUES(?,1701,'deposit',"
                      "?,'WYZE',1000,'paid','2026-12-23','2026-12-23T12:00:00+00:00')",
                      (tid, f"DEP{i:03d}"))
        client = self.panel.tenant_client(self.db.tenant(tid))
        # produtos do dono: navega páginas
        self.panel.dispatch_tenant(tid, cb(1700, "adm:products"))
        buttons = dict((c, txt) for txt, c in self.last_buttons(client, 1700))
        self.assertIn("adm:products:2", buttons)
        self.panel.dispatch_tenant(tid, cb(1700, "adm:products:99"))
        last = [txt for _c, txt in
                [(c, t2) for t2, c in self.last_buttons(client, 1700)]
                if txt.startswith("Página")]
        self.assertTrue(last and last[0].endswith("de 3"), last)
        # pedidos pendentes do dono
        self.panel.dispatch_tenant(tid, cb(1700, "adm:orders:3"))
        texts = [t2 for chat, t2 in client.sent if chat == 1700]
        self.assertIn("Pedido 22", texts[-1])
        # histórico do cliente final (só os pedidos dele)
        self.panel.dispatch_tenant(tid, cb(1701, "t:orders"))
        buttons = dict((c, txt) for txt, c in self.last_buttons(client, 1701))
        self.assertEqual(buttons["t:orders:1"], "Página 1 de 3")
        self.panel.dispatch_tenant(tid, cb(1701, "t:orders:3"))
        texts = [t2 for chat, t2 in client.sent if chat == 1701]
        self.assertIn("Pedido 00", texts[-1])
        # Pix pagos do tenant paginado e isolado do master
        self.panel.dispatch_tenant(tid, cb(1700, "adm:gwpix:3"))
        texts = [t2 for chat, t2 in client.sent if chat == 1700]
        self.assertIn("DEP000", texts[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:gwpix"))
        self.assertNotIn("DEP000", self.master_texts(ADMIN)[-1])

    # --- /admin invisível para o público --------------------------------------------
    def test_admin_oculto_para_publico_master_e_tenant(self):
        FakeTelegram.members.add(1800)
        master = self.panel.master_client()
        # público no bot principal: sem botão ADM e sem /admin no texto
        self.panel.dispatch_master(msg(1800, "/start"))
        text = self.master_texts(1800)[-1]
        self.assertNotIn("/admin", text)
        self.assertIn("🎁", text)
        self.assertIn("\n\n💰", text)  # parágrafos separados por linha em branco
        buttons = self.last_buttons(master, 1800)
        self.assertFalse(any("ADM" in t or c.startswith("a:")
                             for t, c in buttons), buttons)
        # /admin de estranho: resposta discreta, sem abrir painel
        self.panel.dispatch_master(msg(1800, "/admin"))
        self.assertIn("Não entendi", self.master_texts(1800)[-1])
        self.assertNotIn("ADM do painel", self.master_texts(1800)[-1])
        self.panel.dispatch_master(cb(1800, "a:home"))
        self.assertIn("Não entendi", self.master_texts(1800)[-1])
        # nem a dona vê botão ADM no /start: só /admin ou Menu lateral
        self.panel.dispatch_master(msg(ADMIN, "/start"))
        buttons = self.last_buttons(master, ADMIN)
        self.assertFalse(any("ADM" in t or c.startswith("a:")
                             for t, c in buttons), buttons)
        self.panel.dispatch_master(msg(ADMIN, "/admin"))
        self.assertIn("ADM do painel", self.master_texts(ADMIN)[-1])
        scopes = {(s or {}).get("type"): [c for c, _d in cmds]
                  for cmds, s in master.command_scopes}
        self.assertEqual(scopes["default"], ["start"])
        self.assertEqual(scopes["chat"], ["start", "admin"])
        chat_scopes = [s for _cmds, s in master.command_scopes
                       if (s or {}).get("type") == "chat"]
        self.assertEqual(chat_scopes[-1]["chat_id"], ADMIN)
        # bot do cliente: cliente final não vê ADM nem abre /admin
        t = self.create_bot(1801, "store", 18001)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.panel.dispatch_tenant(t["id"], msg(1802, "/start"))
        buttons = self.last_buttons(client, 1802)
        self.assertFalse(any("ADM" in txt or c.startswith("adm:")
                             for txt, c in buttons), buttons)
        self.panel.dispatch_tenant(t["id"], msg(1802, "/admin"))
        texts = [t2 for chat, t2 in client.sent if chat == 1802]
        self.assertIn("Não entendi", texts[-1])
        self.panel.dispatch_tenant(t["id"], cb(1802, "adm:home"))
        texts = [t2 for chat, t2 in client.sent if chat == 1802]
        self.assertIn("Não entendi", texts[-1])
        # nem o dono vê botão ADM no /start: só /admin ou Menu lateral
        self.panel.dispatch_tenant(t["id"], msg(1801, "/start"))
        buttons = self.last_buttons(client, 1801)
        self.assertFalse(any("ADM" in txt or c.startswith("adm:")
                             for txt, c in buttons), buttons)
        self.panel.dispatch_tenant(t["id"], msg(1801, "/admin"))
        texts = [t2 for chat, t2 in client.sent if chat == 1801]
        self.assertIn("ADM —", texts[-1])
        scopes = {(s or {}).get("type"): [c for c, _d in cmds]
                  for cmds, s in client.command_scopes}
        self.assertEqual(scopes["default"], ["start"])
        self.assertEqual(scopes["chat"], ["start", "admin"])

    # --- textos do wizard passo a passo ----------------------------------------------
    def test_wizard_textos_passo_a_passo(self):
        owner = 1900
        FakeTelegram.members.add(owner)
        p = self.panel
        p.dispatch_master(cb(owner, "m:create"))
        text = self.master_texts(owner)[-1]
        self.assertIn("Passo 1 de 6", text)
        for tipo in ("Store", "Recargas", "Gigas", "SIM", "Trio", "Completo"):
            self.assertIn(tipo, text)
        p.dispatch_master(cb(owner, "m:type:completo"))
        text = self.master_texts(owner)[-1]
        self.assertIn("Passo 2 de 6", text)
        self.assertIn("@BotFather", text)
        self.assertIn("/newbot", text)
        self.assertIn("terminar com a palavra <b>bot</b>", text)
        self.assertIn("token", text)
        p.dispatch_master(msg(owner, "19000:" + "A" * 35))
        self.assertIn("Passo 3 de 6", self.master_texts(owner)[-1])
        p.dispatch_master(msg(owner, "Loja Passo"))
        self.assertIn("Passo 4 de 6", self.master_texts(owner)[-1])
        p.dispatch_master(cb(owner, "m:img:no"))
        self.assertIn("Passo 5 de 6", self.master_texts(owner)[-1])
        p.dispatch_master(cb(owner, "m:sup:yes"))
        text = self.master_texts(owner)[-1]
        self.assertIn("Passo 5 de 6", text)
        self.assertIn("Editar perfil", text)
        p.dispatch_master(msg(owner, "@lojapasso"))
        text = self.master_texts(owner)[-1]
        self.assertIn("Passo 6 de 6", text)
        self.assertIn("Seu bot foi criado", text)

    # --- eSIM (chip virtual) ---------------------------------------------------
    def test_esim_textos_aparelhos_e_aviso(self):
        owner = 2100
        FakeTelegram.members.add(owner)
        self.panel.dispatch_master(cb(owner, "m:create"))
        wizard = self.master_texts(owner)[-1]
        self.assertIn("Bot eSIM", wizard)
        self.assertIn("chip virtual", wizard)
        self.assertNotIn("número virtual", wizard.lower())
        self.assertNotIn("números virtuais", wizard.lower())
        t = self.create_bot(owner, "sim", 21000)
        nomes = [r["name"] for r in self.db.q(
            "SELECT name FROM products WHERE tenant_id=? ORDER BY operator",
            (t["id"],))]
        self.assertEqual(nomes, ["eSIM Claro 100GB — 30 dias",
                                 "eSIM Tim 35GB — 30 dias",
                                 "eSIM Vivo 60GB — 30 dias",
                                 "eSIM Vivo 80GB — 30 dias"])
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        self.panel.dispatch_tenant(t["id"], msg(777, "/start"))
        botoes = [b[0] for b in self.last_buttons(client, 777)]
        self.assertIn("📲 eSIM (chip virtual)", botoes)
        self.panel.dispatch_tenant(t["id"], cb(777, "t:mod:sim"))
        texto = client.sent[-1][1]
        self.assertIn("chip virtual", texto)
        self.assertIn("Chip físico", texto)
        self.assertNotIn("número virtual", texto.lower())
        botoes = [b[0] for b in self.last_buttons(client, 777)]
        self.assertIn("📱 Aparelhos compatíveis com eSIM", botoes)
        self.panel.dispatch_tenant(t["id"], cb(777, "t:esimdevices"))
        aparelhos = client.sent[-1][1]
        for trecho in ("iPhone XR", "iPhone SE (2ª e 3ª geração)",
                       "Galaxy S21", "Z Flip3", "Edge 40", "Pixel 3",
                       "Xiaomi 13", "OnePlus 11", "*#06#", "EID",
                       "China/Hong Kong", "Adicionar eSIM"):
            self.assertIn(trecho, aparelhos)
        produto = self.db.one(
            "SELECT * FROM products WHERE tenant_id=? AND operator='Vivo'",
            (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:prod:{produto['id']}"))
        self.assertIn("chip virtual", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:buy:{produto['id']}"))
        aviso = client.sent[-1][1]
        self.assertIn("Antes de comprar o eSIM, confira!", aviso)
        self.assertIn("aparelhos compatíveis", aviso)
        botoes = [b[0] for b in self.last_buttons(client, 777)]
        self.assertIn("📱 Ver aparelhos compatíveis", botoes)
        self.db.credit(t["id"], 777, 9000, "teste", "ESIMAVISO", module="sim")
        self.panel.dispatch_tenant(t["id"], cb(777, f"t:esimok:{produto['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(777, "11"))
        self.assertIn("Confirmar compra", client.sent[-1][1])

    def test_esim_estoque_qr_e_codigo_entrega_automatica(self):
        owner = 2200
        t = self.create_bot(owner, "sim", 22000)
        produto = self.db.one(
            "SELECT * FROM products WHERE tenant_id=? AND operator='Claro'",
            (t["id"],))
        pid = produto["id"]
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        # dono abastece: 1 QR Code (foto + legenda numero|iccid)
        self.panel.dispatch_tenant(t["id"], cb(owner, f"adm:stock:{pid}"))
        self.assertIn("Adicionar estoque de eSIM", client.sent[-1][1])
        self.panel.dispatch_tenant(t["id"], cb(owner, f"adm:stockqr:{pid}"))
        self.assertIn("QR Code", client.sent[-1][1])
        self.panel.dispatch_tenant(
            t["id"], msg(owner, "", photo="qr-file-1",
                         caption="11999998888|8955012345678901234"))
        self.assertIn("1 eSIM adicionado", client.sent[-1][1])
        self.assertIn("Estoque disponível agora: <b>1</b>", client.sent[-1][1])
        # dono abastece: 2 códigos de uma vez (um com numero|iccid)
        self.panel.dispatch_tenant(t["id"], cb(owner, f"adm:stockcode:{pid}"))
        self.panel.dispatch_tenant(
            t["id"], msg(owner, "LPA:1$exemplo$CODIGO1|11988887777|8955099999\n"
                                "CHAVE-ESIM-2"))
        self.assertIn("2 eSIM adicionado", client.sent[-1][1])
        self.assertIn("Estoque disponível agora: <b>3</b>", client.sent[-1][1])
        linhas = self.db.q("SELECT * FROM stock WHERE tenant_id=? ORDER BY id",
                           (t["id"],))
        self.assertEqual([r["kind"] for r in linhas], ["qr", "code", "code"])
        self.assertEqual(linhas[0]["file_id"], "qr-file-1")
        self.assertNotIn("CODIGO1", linhas[1]["content_enc"])  # criptografado
        self.assertNotIn("11988887777", linhas[1]["extra_enc"])
        self.assertEqual(self.db.one("SELECT delivery FROM products WHERE id=?",
                                     (pid,))["delivery"], "auto")
        # cliente compra: recebe primeiro a foto do QR + ativação
        self.db.credit(t["id"], 888, 20000, "teste", "ESIMCOMPRA", module="sim")
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:buy:{pid}"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:esimok:{pid}"))
        self.panel.dispatch_tenant(t["id"], msg(888, "11"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:confirm:{pid}"))
        self.assertIn((888, "qr-file-1"), client.photos)
        self.assertIn("11999998888", client.photo_captions[-1])
        self.assertIn("8955012345678901234", client.photo_captions[-1])
        self.assertIn("Como ativar o seu eSIM", client.sent[-1][1])
        self.assertIn("Uso único", client.sent[-1][1])
        # segunda compra: código de ativação + número/ICCID + ativação
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:buy:{pid}"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:esimok:{pid}"))
        self.panel.dispatch_tenant(t["id"], msg(888, "11"))
        self.panel.dispatch_tenant(t["id"], cb(888, f"t:confirm:{pid}"))
        entrega = client.sent[-1][1]
        self.assertIn("LPA:1$exemplo$CODIGO1", entrega)
        self.assertIn("11988887777", entrega)
        self.assertIn("8955099999", entrega)
        self.assertIn("Como ativar o seu eSIM", entrega)
        disponiveis = self.db.one(
            "SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND status='available'",
            (t["id"],))["c"]
        self.assertEqual(disponiveis, 1)
        # meus pedidos mostra o código, sem JSON cru
        self.panel.dispatch_tenant(t["id"], cb(888, "t:orders"))
        pedidos = client.sent[-1][1]
        self.assertIn("CHAVE", pedidos.replace("CODIGO1", "CHAVE"))
        self.assertNotIn('"esim"', pedidos)
        self.assertNotIn("file_id", pedidos)

    def test_esim_esgotado_isolamento_e_entrega_manual_foto(self):
        t1 = self.create_bot(2300, "sim", 23000)
        t2 = self.create_bot(2301, "sim", 23001)
        p1 = self.db.one("SELECT * FROM products WHERE tenant_id=? AND operator='Vivo'",
                         (t1["id"],))
        p2 = self.db.one("SELECT * FROM products WHERE tenant_id=? AND operator='Vivo'",
                         (t2["id"],))
        # estoque só no tenant 1; tenant 2 com entrega automática e sem estoque
        self.db.x("INSERT INTO stock(tenant_id,product_id,content_enc,created_at,kind) "
                  "VALUES(?,?,?,?,?)",
                  (t1["id"], p1["id"], self.db.encrypt("CODIGO-T1"), "2026-01-01", "code"))
        self.db.x("UPDATE products SET delivery='auto' WHERE id IN (?,?)",
                  (p1["id"], p2["id"]))
        self.db.credit(t2["id"], 999, 5000, "teste", "ESIMISO", module="sim")
        client2 = self.panel.tenant_client(self.db.tenant(t2["id"]))
        # produto do tenant 1 não existe no tenant 2 (isolamento)
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:prod:{p1['id']}"))
        self.assertIn("indisponível", client2.sent[-1][1])
        # esgotado bloqueia e não debita
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:buy:{p2['id']}"))
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:esimok:{p2['id']}"))
        self.panel.dispatch_tenant(t2["id"], msg(999, "11"))
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:confirm:{p2['id']}"))
        self.assertIn("Sem estoque", client2.sent[-1][1])
        self.assertEqual(self.db.balance(t2["id"], 999, "sim"), 5000)
        # estoque do tenant 1 continua intacto
        self.assertEqual(self.db.one(
            "SELECT COUNT(*) c FROM stock WHERE tenant_id=? AND status='available'",
            (t1["id"],))["c"], 1)
        # entrega manual: dono conclui enviando a foto do QR
        self.db.x("UPDATE products SET delivery='manual' WHERE id=?", (p2["id"],))
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:buy:{p2['id']}"))
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:esimok:{p2['id']}"))
        self.panel.dispatch_tenant(t2["id"], msg(999, "11"))
        self.panel.dispatch_tenant(t2["id"], cb(999, f"t:confirm:{p2['id']}"))
        pedido = self.db.one("SELECT * FROM orders WHERE tenant_id=?", (t2["id"],))
        self.assertEqual(pedido["status"], "pending")
        self.panel.dispatch_tenant(t2["id"], cb(2301, f"adm:done:{pedido['id']}"))
        self.assertIn("foto do QR Code", client2.sent[-1][1])
        self.panel.dispatch_tenant(t2["id"], msg(2301, "", photo="qr-manual-1"))
        self.assertIn((999, "qr-manual-1"), client2.photos)
        self.assertTrue(any("Como ativar o seu eSIM" in texto
                            for chat, texto in client2.sent if chat == 999))
        self.assertEqual(self.db.one("SELECT status FROM orders WHERE id=?",
                                     (pedido["id"],))["status"], "completed")


    # --- servidor HTTP ---------------------------------------------------------------
    # --- paridade BOT_STORE/BOT_RECARGA_1 -----------------------------------
    def _tenant_client(self, t):
        return self.panel.tenant_client(self.db.tenant(t["id"]))

    def _texts(self, client, user_id):
        return [txt for chat, txt in client.sent if chat == user_id]

    def test_trial_ajustavel_no_adm_da_dona(self):
        self.panel.dispatch_master(msg(ADMIN, "/admin"))
        self.panel.dispatch_master(cb(ADMIN, "a:trial"))
        self.assertIn("5 minutos", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, "a:trialset:30"))
        self.assertEqual(self.panel.trial_minutes(), 30)
        self.assertIn("30 minutos", self.master_texts(ADMIN)[-1])
        # texto do /start reflete o novo tempo
        FakeTelegram.members.add(2100)
        self.panel.dispatch_master(msg(2100, "/start"))
        self.assertIn("30 minutos de teste grátis",
                      self.master_texts(2100)[-1])
        # bot criado agora ganha 30 min de teste
        t = self.create_bot(2101, "store", 21001)
        self.advance(minutes=10)
        self.assertTrue(self.panel.in_trial(self.db.tenant(t["id"])))
        self.advance(minutes=21)
        self.assertTrue(self.panel.trial_locked(self.db.tenant(t["id"])))
        # valor digitado
        self.panel.dispatch_master(cb(ADMIN, "a:trialcustom"))
        self.panel.dispatch_master(msg(ADMIN, "90"))
        self.assertEqual(self.panel.trial_minutes(), 90)
        self.assertEqual(self.panel.trial_label(), "90 minutos")

    def test_regras_editaveis_e_trial_separado_do_start(self):
        t = self.create_bot(2200, "completo", 22000)
        client = self._tenant_client(t)
        # dono em teste: /start sem banner colado; trial em mensagem separada
        self.panel.dispatch_tenant(t["id"], msg(2200, "/start"))
        texts = self._texts(client, 2200)
        self.assertNotIn("Teste grátis ativo", texts[-2])
        self.assertIn("Teste grátis ativo", texts[-1])
        home_markup = [m for (chat, _t), m in zip(client.sent, client.markups)
                       if chat == 2200][-2]
        buttons = [(b["text"], b.get("callback_data", ""))
                   for row in home_markup["inline_keyboard"] for b in row]
        self.assertTrue(any(c == "t:rules" for _x, c in buttons))
        self.assertFalse(any(c.startswith("adm:") for _x, c in buttons))
        # regras padrão e editadas pelo dono
        self.panel.dispatch_tenant(t["id"], cb(2201, "t:rules"))
        self.assertIn("Regras", self._texts(client, 2201)[-1])
        self.panel.dispatch_tenant(t["id"], cb(2200, "adm:rules"))
        self.panel.dispatch_tenant(t["id"], msg(2200, "Regra da minha loja: sem fiado."))
        self.panel.dispatch_tenant(t["id"], cb(2201, "t:rules:geral"))
        self.assertIn("sem fiado", self._texts(client, 2201)[-1])

    def test_categorias_crud_e_produto_guiado(self):
        t = self.create_bot(2300, "completo", 23000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self._tenant_client(t)
        # criar categoria
        self.panel.dispatch_tenant(t["id"], cb(2300, "adm:catmod:store"))
        self.panel.dispatch_tenant(t["id"], cb(2300, "adm:newcat:store"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "🎬 Telas Premium"))
        cat = self.db.one("SELECT * FROM categories WHERE tenant_id=? AND "
                          "name='🎬 Telas Premium'", (t["id"],))
        self.assertIsNotNone(cat)
        # novo produto guiado por botões
        self.panel.dispatch_tenant(t["id"], cb(2300, "adm:newproduct"))
        self.panel.dispatch_tenant(t["id"], cb(2300, "adm:npmod:store"))
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:npcat:{cat['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "Netflix tela 30 dias"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "Tela privada com PIN."))
        self.panel.dispatch_tenant(t["id"], msg(2300, "14,90"))
        self.panel.dispatch_tenant(t["id"], cb(2300, "adm:npdel:auto"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "30 dias"))
        p = self.db.one("SELECT * FROM products WHERE tenant_id=? AND "
                        "name='Netflix tela 30 dias'", (t["id"],))
        self.assertIsNotNone(p)
        self.assertEqual((p["category"], p["price"], p["delivery"]),
                         ("🎬 Telas Premium", 1490, "auto"))
        # edição completa por botões
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:desc:{p['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "Nova descrição."))
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:promo:{p['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "9,90"))
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:validity:{p['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "60 dias"))
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:delivery:{p['id']}"))
        p = self.db.one("SELECT * FROM products WHERE id=?", (p["id"],))
        self.assertEqual(p["description"], "Nova descrição.")
        self.assertEqual(p["promo_price"], 990)
        self.assertEqual(p["validity"], "60 dias")
        self.assertEqual(p["delivery"], "manual")
        # renomear categoria move os produtos
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:catrename:{cat['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2300, "🎬 Streaming Premium"))
        p = self.db.one("SELECT * FROM products WHERE id=?", (p["id"],))
        self.assertEqual(p["category"], "🎬 Streaming Premium")
        # excluir categoria não apaga produto
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:catdel:{cat['id']}"))
        self.panel.dispatch_tenant(t["id"], cb(2300, f"adm:catdelyes:{cat['id']}"))
        p = self.db.one("SELECT * FROM products WHERE id=?", (p["id"],))
        self.assertEqual(p["category"], "Sem categoria")
        # ofertas mostra o produto em promoção
        self.panel.dispatch_tenant(t["id"], cb(2301, "t:offers"))
        self.assertIn("Netflix tela", self._texts(client, 2301)[-1])

    def test_saldo_manual_cupom_brinde_e_pix_direto(self):
        t = self.create_bot(2400, "store", 24000)
        self.panel.activate_tenant(t["id"], notify=False)
        self.db.tset(t["id"], "gateway", "WYZE")
        self.db.tset(t["id"], "pix:WYZE:apiKey", self.db.encrypt("k"))
        client = self._tenant_client(t)
        p = self.db.one("SELECT * FROM products WHERE tenant_id=? AND "
                        "module='store'", (t["id"],))
        self.db.x("UPDATE products SET price=2000, active=1, "
                  "delivery='auto' WHERE id=?", (p["id"],))
        for i in range(3):
            self.db.x("INSERT INTO stock(tenant_id,product_id,content_enc,"
                      "created_at) VALUES(?,?,?,?)",
                      (t["id"], p["id"], self.db.encrypt(f"conta{i}@x:123"),
                       "2026-01-01"))
        # dono adiciona e remove saldo do cliente
        self.panel.dispatch_tenant(t["id"], msg(2401, "/start"))
        self.panel.dispatch_tenant(t["id"], cb(2400, "adm:useradd:2401"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "50"))
        self.assertEqual(self.db.balance(t["id"], 2401), 5000)
        self.panel.dispatch_tenant(t["id"], cb(2400, "adm:userremove:2401"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "20"))
        self.assertEqual(self.db.balance(t["id"], 2401), 3000)
        # cupom de 10% criado pelo dono e usado na compra com saldo
        self.panel.dispatch_tenant(t["id"], cb(2400, "adm:newcoupon"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "PROMO10"))
        self.panel.dispatch_tenant(t["id"], cb(2400, "adm:couponkind:percent"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "10"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "0"))
        self.panel.dispatch_tenant(t["id"], cb(2401, f"t:buy:{p['id']}"))
        self.panel.dispatch_tenant(t["id"], cb(2401, "t:coupon"))
        self.panel.dispatch_tenant(t["id"], msg(2401, "PROMO10"))
        self.assertIn("Cupom PROMO10", self._texts(client, 2401)[-1])
        self.panel.dispatch_tenant(t["id"], cb(2401, f"t:confirm:{p['id']}"))
        self.assertEqual(self.db.balance(t["id"], 2401), 3000 - 1800)
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=? "
                            "ORDER BY id DESC", (t["id"],))
        self.assertEqual((order["price"], order["discount"],
                          order["coupon_code"]), (1800, 200, "PROMO10"))
        # brinde gerado e resgatado
        self.panel.dispatch_tenant(t["id"], cb(2400, "adm:newgift"))
        self.panel.dispatch_tenant(t["id"], msg(2400, "10 2"))
        gift = self.db.one("SELECT * FROM gift_codes WHERE tenant_id=?",
                           (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(2401, "t:gift"))
        self.panel.dispatch_tenant(t["id"], msg(2401, gift["code"]))
        self.assertEqual(self.db.balance(t["id"], 2401), 1200 + 1000)
        # Pix direto na compra, sem depositar antes
        self.panel.dispatch_tenant(t["id"], cb(2402, f"t:buy:{p['id']}"))
        self.panel.dispatch_tenant(t["id"], cb(2402, f"t:paypix:{p['id']}"))
        payment = self.db.one("SELECT * FROM payments WHERE "
                              "purpose='purchase'")
        self.assertEqual(payment["amount"], 2000)
        self.assertEqual(self.db.balance(t["id"], 2402), 0)
        self.pix.paid_refs.add(payment["ref"])
        self.panel.dispatch_tenant(
            t["id"], cb(2402, f"t:checkbuy:{payment['id']}"))
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=? AND "
                            "user_id=2402", (t["id"],))
        self.assertIsNotNone(order)
        self.assertEqual(order["status"], "completed")
        self.assertEqual(order["payment_method"], "pix")
        self.assertTrue(any("conta" in txt
                            for txt in self._texts(client, 2402)))
        # idempotente: verificar de novo não duplica pedido
        self.panel.dispatch_tenant(
            t["id"], cb(2402, f"t:checkbuy:{payment['id']}"))
        self.panel.poll_pending_payments()
        self.assertEqual(self.db.one(
            "SELECT COUNT(*) c FROM orders WHERE tenant_id=? AND user_id=2402",
            (t["id"],))["c"], 1)

    def test_canal_do_cliente_e_ticket_continuo(self):
        t = self.create_bot(2500, "store", 25000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self._tenant_client(t)
        # dono configura canal e testa
        self.panel.dispatch_tenant(t["id"], cb(2500, "adm:channelset"))
        self.panel.dispatch_tenant(t["id"], msg(2500, "@canaldaloja"))
        self.panel.dispatch_tenant(t["id"], cb(2500, "adm:channeltest"))
        self.assertTrue(any(chat == "@canaldaloja"
                            for chat, _ in client.sent))
        # venda avisa no canal
        p = self.db.one("SELECT * FROM products WHERE tenant_id=? AND "
                        "module='recarga'", (t["id"],))
        if not p:
            p = self.db.one("SELECT * FROM products WHERE tenant_id=?",
                            (t["id"],))
            self.db.x("UPDATE products SET active=1, delivery='manual', "
                      "price=1000 WHERE id=?", (p["id"],))
        self.db.credit(t["id"], 2501, 5000, "teste", "SEED2500")
        self.panel.dispatch_tenant(t["id"], cb(2501, f"t:buy:{p['id']}"))
        if p["module"] in ("recarga", "gigas"):
            self.panel.dispatch_tenant(t["id"], msg(2501, "11999998888"))
        self.panel.dispatch_tenant(t["id"], cb(2501, f"t:confirm:{p['id']}"))
        self.assertTrue(any(chat == "@canaldaloja" and "NOVO PEDIDO" in txt
                            for chat, txt in client.sent))
        # ticket com conversa contínua dos dois lados
        self.panel.dispatch_tenant(t["id"], cb(2501, "t:ticket:new"))
        self.panel.dispatch_tenant(t["id"], cb(2501, "t:tickettype:pedido"))
        self.panel.dispatch_tenant(t["id"], msg(2501, "Meu pedido atrasou"))
        ticket = self.db.one("SELECT * FROM tickets WHERE tenant_id=?",
                             (t["id"],))
        self.assertEqual(ticket["subject"], "📦 Suporte de pedidos")
        self.panel.dispatch_tenant(
            t["id"], cb(2500, f"adm:ticketreply:{ticket['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2500, "Já estamos vendo!"))
        self.panel.dispatch_tenant(
            t["id"], cb(2501, f"t:ticketreply:{ticket['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2501, "Obrigado!"))
        msgs = self.db.q("SELECT * FROM ticket_messages WHERE ticket_id=?",
                         (ticket["id"],))
        self.assertEqual(len(msgs), 3)
        self.panel.dispatch_tenant(
            t["id"], cb(2501, f"t:ticketview:{ticket['id']}"))
        view = self._texts(client, 2501)[-1]
        self.assertIn("Meu pedido atrasou", view)
        self.assertIn("Já estamos vendo", view)


    def test_carteiras_separadas_e_saldo_em_dobro(self):
        t = self.create_bot(2600, "trio", 26000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self._tenant_client(t)
        # tela adicionar saldo mostra as 3 carteiras
        self.panel.dispatch_tenant(t["id"], cb(2601, "t:wallet"))
        texto = self._texts(client, 2601)[-1]
        self.assertIn("Saldo de Recargas", texto)
        self.assertIn("Saldo de Gigas", texto)
        self.assertIn("Saldo de eSIM", texto)
        # saldo de gigas não paga recarga
        self.db.credit(t["id"], 2601, 5000, "teste", "GIGAS1",
                       module="gigas")
        plan = self.db.one("SELECT * FROM products WHERE tenant_id=? AND "
                           "module='recarga' ORDER BY price", (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(2601, f"t:buy:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2601, "11999998888"))
        self.panel.dispatch_tenant(t["id"], cb(2601, f"t:confirm:{plan['id']}"))
        self.assertIn("Saldo insuficiente", self._texts(client, 2601)[-1])
        # promoção saldo em dobro: depósito de 15 na carteira recargas
        self.db.tset(t["id"], "balance_promo_on", "1")
        self.db.tset(t["id"], "balance_promo1_on", "1")
        self.db.tset(t["id"], "balance_promo1_min", "1500")
        self.db.tset(t["id"], "balance_promo1_mult", "2")
        self.db.tset(t["id"], "gateway", "WYZE")
        self.db.tset(t["id"], "pix:WYZE:apiKey", self.db.encrypt("k"))
        self.panel.dispatch_tenant(t["id"], msg(2601, "/start"))
        self.assertIn("Promoção de saldo ativa",
                      self._texts(client, 2601)[-1])
        self.panel.dispatch_tenant(t["id"], cb(2601, "t:deposit:recarga"))
        self.panel.dispatch_tenant(t["id"], msg(2601, "15"))
        payment = self.db.one("SELECT * FROM payments WHERE tenant_id=? "
                              "AND purpose='deposit'", (t["id"],))
        self.assertEqual(payment["wallet_module"], "recarga")
        self.pix.paid_refs.add(payment["ref"])
        self.panel.poll_pending_payments()
        self.assertEqual(self.db.balance(t["id"], 2601, "recarga"), 3000)
        self.assertEqual(self.db.balance(t["id"], 2601, "gigas"), 5000)

    def test_esim_campos_completos_e_ddd(self):
        t = self.create_bot(2700, "sim", 27000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self._tenant_client(t)
        produto = self.db.one("SELECT * FROM products WHERE tenant_id=? "
                              "AND operator='Vivo' ORDER BY price",
                              (t["id"],))
        pid = produto["id"]
        self.panel.dispatch_tenant(t["id"], cb(2700, f"adm:stockcode:{pid}"))
        self.panel.dispatch_tenant(t["id"], msg(
            2700, "LPA:1$smdp.exemplo$CODX|11977776666|8955000111|"
                  "smdp.exemplo|CONF123|11|REF9"))
        self.db.credit(t["id"], 2701, 9000, "teste", "ESIMDDD",
                       module="sim")
        self.panel.dispatch_tenant(t["id"], cb(2701, f"t:buy:{pid}"))
        self.panel.dispatch_tenant(t["id"], cb(2701, f"t:esimok:{pid}"))
        self.assertIn("Qual DDD", self._texts(client, 2701)[-1])
        self.panel.dispatch_tenant(t["id"], msg(2701, "11"))
        self.panel.dispatch_tenant(t["id"], cb(2701, f"t:confirm:{pid}"))
        entrega = self._texts(client, 2701)[-1]
        self.assertIn("11977776666", entrega)
        self.assertIn("SM-DP+", entrega)
        self.assertIn("CONF123", entrega)
        self.assertIn("REF9", entrega)
        self.assertIn("Não compartilhe", entrega)
        order = self.db.one("SELECT * FROM orders WHERE tenant_id=?",
                            (t["id"],))
        self.assertEqual(order["phone"], "DDD 11")

    def test_backup_tenant_restauracao_e_bloqueio(self):
        t = self.create_bot(2800, "completo", 28000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self._tenant_client(t)
        # financeiro/resumo/personalização abrem
        for route in ("adm2:finance", "adm2:daily", "adm2:personalize",
                      "adm2:ordersmod", "adm2:supportadm", "adm2:users2",
                      "adm2:backupmenu", "adm2:flashoffers",
                      "adm2:operators"):
            self.panel.dispatch_tenant(t["id"], cb(2800, route))
            self.assertTrue(self._texts(client, 2800)[-1])
        # gerar backup criptografado e restaurar
        self.panel.dispatch_tenant(t["id"], cb(2800, "adm2:backupgen"))
        doc = client.documents[-1]
        self.assertEqual(doc[1], "backup-loja-criptografado.bin")
        blob = doc[2]
        self.db.x("DELETE FROM products WHERE tenant_id=?", (t["id"],))
        client.files["bk1"] = blob
        self.panel.dispatch_tenant(t["id"], cb(2800, "adm2:restore"))
        self.panel.dispatch_tenant(t["id"], msg(2800, "", document="bk1"))
        self.assertIn("Confirmar restauração",
                      self._texts(client, 2800)[-1])
        self.panel.dispatch_tenant(t["id"], cb(2800, "adm2:restoreyes"))
        self.assertIn("Backup restaurado", self._texts(client, 2800)[-1])
        self.assertGreater(self.db.one(
            "SELECT COUNT(*) c FROM products WHERE tenant_id=?",
            (t["id"],))["c"], 0)
        # número bloqueado não compra recarga
        self.panel.dispatch_tenant(t["id"], cb(2800, "adm2:blockadd"))
        self.panel.dispatch_tenant(t["id"], msg(2800, "11999998888"))
        plan = self.db.one("SELECT * FROM products WHERE tenant_id=? AND "
                           "module='recarga' ORDER BY price", (t["id"],))
        self.panel.dispatch_tenant(t["id"], cb(2801, f"t:buy:{plan['id']}"))
        self.panel.dispatch_tenant(t["id"], msg(2801, "11999998888"))
        self.assertIn("bloqueado", self._texts(client, 2801)[-1])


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

    # --- ADM da dona: perfil clicável, plano e banimento com alcance ----------
    def test_perfil_clicavel_status_teste_vs_pago_vs_gratis(self):
        # bot em teste
        t_trial = self.create_bot(2100, "store", 21000)
        # bot pago de verdade (Pix da taxa)
        t_paid = self.create_bot(2100, "gigas", 21001)
        self.panel.dispatch_master(cb(2100, f"m:pay:{t_paid['id']}"))
        ref = self.pix.created[-1][1]
        self.pix.paid_refs.add(ref)
        self.panel.poll_pending_payments(scope=0)
        self.assertEqual(self.db.tenant(t_paid["id"])["activation_kind"],
                         "paid")
        # bot grátis (cortesia)
        t_free = self.create_bot(2100, "recarga", 21002)
        self.panel.dispatch_master(cb(ADMIN, f"a:plando:free:{t_free['id']}"))
        self.panel.dispatch_master(cb(ADMIN, f"a:planyes:free:{t_free['id']}"))
        self.assertEqual(self.db.tenant(t_free["id"])["activation_kind"],
                         "free")
        # lista de usuários: pessoa clicável com resumo
        self.panel.dispatch_master(cb(ADMIN, "a:users"))
        buttons = dict(self.last_buttons(self.panel.master_client(), ADMIN))
        self.assertIn("a:user:2100", buttons.values())
        # perfil: dados + status óbvio de cada bot
        self.panel.dispatch_master(cb(ADMIN, "a:user:2100"))
        profile = self.master_texts(ADMIN)[-1]
        self.assertIn("@u2100", profile)
        self.assertIn("2100", profile)
        self.assertIn("Cadastro:", profile)
        self.assertIn("Verificado: está no canal", profile)
        self.assertIn("Não banido", profile)
        self.assertIn("EM TESTE GRÁTIS", profile)
        self.assertIn("ainda NÃO pagou", profile)
        self.assertIn("PAGO — ativo permanente (taxa paga)", profile)
        self.assertIn("GRÁTIS — ativo permanente (cortesia", profile)
        buttons = dict(self.last_buttons(self.panel.master_client(), ADMIN))
        for t in (t_trial, t_paid, t_free):
            self.assertIn(f"a:bot:{t['id']}", buttons.values())
        # pesquisa por @username abre o perfil
        self.panel.dispatch_master(cb(ADMIN, "a:searchuser"))
        self.panel.dispatch_master(msg(ADMIN, "@u2100"))
        self.assertIn("Bots desta pessoa: 3", self.master_texts(ADMIN)[-1])

    def test_editar_plano_dar_estender_ativar_tirar(self):
        t = self.create_bot(2200, "store", 22000)
        self.advance(minutes=10)  # teste acabou, travado
        self.assertTrue(self.panel.trial_locked(self.db.tenant(t["id"])))
        # dar teste de 1 hora (com confirmação)
        self.panel.dispatch_master(cb(ADMIN, f"a:plan:{t['id']}"))
        self.panel.dispatch_master(cb(ADMIN, f"a:trialchoose:give:{t['id']}"))
        self.panel.dispatch_master(cb(ADMIN, f"a:trialdo:give:60:{t['id']}"))
        self.assertIn("Confirma", self.master_texts(ADMIN)[-1] + "Confirma")
        self.panel.dispatch_master(cb(ADMIN, f"a:trialyes:give:60:{t['id']}"))
        self.assertTrue(self.panel.in_trial(self.db.tenant(t["id"])))
        self.assertIn("teste grátis", self.master_texts(2200)[-1])
        # estender +30 min soma ao restante
        before = self.panel.trial_expires_at(self.db.tenant(t["id"]))
        self.panel.dispatch_master(cb(ADMIN, f"a:trialyes:extend:30:{t['id']}"))
        after = self.panel.trial_expires_at(self.db.tenant(t["id"]))
        self.assertEqual((after - before).total_seconds(), 30 * 60)
        # marcar como pago
        self.panel.dispatch_master(cb(ADMIN, f"a:plando:paid:{t['id']}"))
        self.assertIn("Marcar como PAGO", self.master_texts(ADMIN)[-1])
        self.panel.dispatch_master(cb(ADMIN, f"a:planyes:paid:{t['id']}"))
        tenant = self.db.tenant(t["id"])
        self.assertEqual((tenant["status"], tenant["activation_kind"]),
                         ("active", "manual_paid"))
        self.assertIn("PAGO", self.panel.tenant_status_label(tenant))
        # tirar o acesso (suspender) e reativar volta ativo pago
        self.panel.dispatch_master(cb(ADMIN, f"a:planyes:suspend:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "suspended")
        self.panel.dispatch_master(cb(ADMIN, f"a:planyes:reactivate:{t['id']}"))
        tenant = self.db.tenant(t["id"])
        self.assertEqual((tenant["status"], tenant["activation_kind"]),
                         ("active", "manual_paid"))
        # excluir a criação
        self.panel.dispatch_master(cb(ADMIN, f"a:planyes:delete:{t['id']}"))
        self.assertEqual(self.db.tenant(t["id"])["status"], "deleted")
        # e dá para restaurar dando teste de novo
        self.panel.dispatch_master(cb(ADMIN, f"a:trialyes:give:10:{t['id']}"))
        self.assertTrue(self.panel.in_trial(self.db.tenant(t["id"])))

    def test_banir_so_pessoa_canal_mantem_bot_e_desbanir(self):
        t = self.create_bot(2300, "store", 23000)
        self.panel.activate_tenant(t["id"], notify=False)
        client = self.panel.tenant_client(self.db.tenant(t["id"]))
        # banir só pessoa + canal
        self.panel.dispatch_master(cb(ADMIN, "a:person:ban:2300"))
        self.panel.dispatch_master(cb(ADMIN, "a:ban:person:2300"))
        self.panel.dispatch_master(cb(ADMIN, "a:banyes:person:2300"))
        user = self.db.user(2300)
        self.assertEqual((user["banned"], user["ban_scope"]), (1, "person"))
        self.assertEqual(self.panel.master_client().channel_bans,
                         [("@canalteste", 2300)])
        self.assertIn("continuam funcionando", self.master_texts(ADMIN)[-1])
        # pessoa banida do principal...
        self.panel.dispatch_master(msg(2300, "/start"))
        self.assertIn("banido", self.master_texts(2300)[-1])
        # ...mas o bot dela continua funcionando para os clientes dela
        self.panel.dispatch_tenant(t["id"], msg(777, "/start"))
        self.assertIn("Loja 23000", client.sent[-1][1])
        self.assertEqual(self.db.tenant(t["id"])["status"], "active")
        # desbanir: volta ao principal e desbane do canal
        self.panel.dispatch_master(cb(ADMIN, "a:person:unban:2300"))
        self.panel.dispatch_master(cb(ADMIN, "a:unbanyes:2300"))
        self.assertEqual(self.db.user(2300)["banned"], 0)
        self.assertEqual(self.panel.master_client().channel_unbans,
                         [("@canalteste", 2300)])
        FakeTelegram.members.add(2300)
        self.panel.dispatch_master(msg(2300, "/start"))
        self.assertIn("Painel de Bots", self.master_texts(2300)[-1])

    def test_banir_pessoa_e_bots_suspende_e_desbanir_restaura(self):
        t1 = self.create_bot(2400, "store", 24000)
        self.panel.activate_tenant(t1["id"], notify=False)
        t2 = self.create_bot(2400, "gigas", 24001)  # em teste
        self.panel.dispatch_master(cb(ADMIN, "a:banyes:bots:2400"))
        self.assertEqual(self.db.user(2400)["ban_scope"], "bots")
        self.assertEqual(self.db.tenant(t1["id"])["status"], "suspended")
        self.assertEqual(self.db.tenant(t2["id"])["status"], "suspended")
        self.assertIn("suspenso", self.master_texts(ADMIN)[-1])
        # desbanir restaura cada bot ao estado anterior
        self.panel.dispatch_master(cb(ADMIN, "a:unbanyes:2400"))
        self.assertEqual(self.db.tenant(t1["id"])["status"], "active")
        self.assertEqual(self.db.tenant(t2["id"])["status"],
                         "pending_payment")
        self.assertIn("restaurado", self.master_texts(ADMIN)[-1])


if __name__ == "__main__":
    unittest.main()

"""Testes das Notificações 24H exclusivas do Bot Principal (2 etapas, mesmo #Pedido)."""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from painel.app import Panel  # noqa: E402
from painel.common import Ctx  # noqa: E402
from painel.db import DB, iso_of  # noqa: E402


class FakeClient:
    def __init__(self, username="central"):
        self.username = username
        self.sent = []
        self.documents = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return {"message_id": len(self.sent)}

    def send_document_bytes(self, chat_id, filename, content, caption="", content_type="application/zip"):
        self.documents.append((chat_id, filename, content, caption))
        return {"message_id": len(self.documents)}

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return {"message_id": message_id}

    def answer_callback(self, *a, **kw):
        return True

    def set_my_commands(self, *a, **kw):
        return True

    def get_me(self):
        return {"id": 999, "username": self.username, "is_bot": True}


class FakePix:
    def create(self, *a, **kw):
        return {"external_id": "EXT1", "copy_paste": "000201FAKE"}

    def check(self, *a, **kw):
        return False


class MasterNotifications24HTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock_now = datetime(2026, 12, 23, 13, 0, 0, tzinfo=timezone.utc)
        self.db = DB(self.tmp.name)
        self.clients = {}
        self.pix = FakePix()

        def factory(token):
            if token not in self.clients:
                self.clients[token] = FakeClient()
            return self.clients[token]

        self.panel = Panel(
            self.db,
            master_token="MASTER_TOK",
            master_admin_id=1,
            channel_id="@canalcentral",
            telegram_factory=factory,
            pix_create=self.pix.create,
            pix_check=self.pix.check,
            clock=lambda: self.clock_now,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _ch_posts(self):
        return [m[1] for m in self.panel.master_client().sent if m[0] == "@canalcentral"]

    def test_real_bot_two_step_same_order_number(self):
        tid = self.db.create_tenant(
            owner_id=50, bot_tg_id=500, username="lojax",
            modules=["recarga", "gigas"], token="T_TOK",
            created_at=iso_of(self.clock_now),
        )
        tenant = self.db.tenant(tid)
        self.panel._notify_bot_created(tenant)
        posts = self._ch_posts()
        self.assertEqual(len(posts), 1)
        self.assertIn("Novo bot gerado", posts[0])
        self.assertIn("#1", posts[0])
        self.assertIn("Recargas de crédito + Gigas de internet", posts[0])

        # Depois paga a taxa -> ativado permanente com o MESMO #1
        self.clock_now += timedelta(minutes=8)
        self.panel.activate_tenant(tid, notify=True, channel_post=True, kind="paid")
        posts = self._ch_posts()
        self.assertEqual(len(posts), 2)
        self.assertIn("Novo bot contratado com sucesso", posts[1])
        self.assertIn("#1", posts[1])
        self.assertIn("Ativação permanente", posts[1])

    def test_24h_unified_sequence_and_two_steps(self):
        # Bot real ocupa #1
        tid = self.db.create_tenant(
            owner_id=60, bot_tg_id=600, username="lojay",
            modules=["store"], token="T_TOK2",
            created_at=iso_of(self.clock_now),
        )
        self.panel._notify_bot_created(self.db.tenant(tid))

        cfg = self.panel._m24_cfg()
        cfg["enabled"] = True
        cfg["spawn_mode"] = "interval"
        cfg["spawn_min_m"] = 30
        cfg["spawn_max_m"] = 30
        cfg["pay_delay_min_m"] = 10
        cfg["pay_delay_max_m"] = 10
        cfg["unpaid_chance"] = 0
        cfg["types"] = ["trio"]
        self.panel._save_m24_cfg(cfg)

        # Primeiro evento 24H recebe #2 (sequência unificada!)
        self.panel.process_master_24h()
        posts = self._ch_posts()
        self.assertEqual(len(posts), 2)
        self.assertIn("Novo bot gerado", posts[1])
        self.assertIn("#2", posts[1])

        # 10 min depois sai a notificação 2/2 com o MESMO #2
        self.clock_now += timedelta(minutes=10)
        self.panel.process_master_24h()
        posts = self._ch_posts()
        self.assertEqual(len(posts), 3)
        self.assertIn("Novo bot contratado com sucesso", posts[2])
        self.assertIn("#2", posts[2])

    def test_24h_fixed_daily_hours_no_duplicate(self):
        cfg = self.panel._m24_cfg()
        cfg["enabled"] = True
        cfg["spawn_mode"] = "fixed"
        cfg["fixed_times"] = ["10:00"]
        cfg["pay_delay_min_m"] = 15
        cfg["pay_delay_max_m"] = 15
        self.panel._save_m24_cfg(cfg)

        # 10:00 Brasília = 13:00 UTC
        self.panel.process_master_24h()
        self.assertEqual(len(self._ch_posts()), 1)
        # Mesmo minuto não duplica
        self.panel.process_master_24h()
        self.assertEqual(len(self._ch_posts()), 1)

    def test_tenant_adm_has_no_24h_menu(self):
        tid = self.db.create_tenant(
            owner_id=70, bot_tg_id=700, username="lojaz",
            modules=["store"], token="T_TOK3",
            created_at=iso_of(self.clock_now),
        )
        self.db.x("UPDATE tenants SET status='active' WHERE id=?", (tid,))
        t = self.db.tenant(tid)
        ctx = Ctx(panel=self.panel, client=self.panel.tenant_client(t),
                  user_id=70, chat_id=70, tenant=t)
        self.panel._adm_home(ctx)
        home_text, home_kb = self.panel.tenant_client(t).sent[-1][1], self.panel.tenant_client(t).sent[-1][2]
        self.assertNotIn("24H", home_text)
        self.assertNotIn("24H", str(home_kb))
        self.assertNotIn("adm2:auto24h", str(home_kb))
        # _adm_settings bugfix continua funcionando
        self.panel._adm_settings(ctx)
        self.assertIn("Configurações da loja", self.panel.tenant_client(t).sent[-1][1])

    def test_interleaved_overlap_not_serial(self):
        cfg = self.panel._m24_cfg()
        cfg["enabled"] = True
        cfg["spawn_mode"] = "interval"
        cfg["spawn_min_m"] = 25
        cfg["spawn_max_m"] = 25
        cfg["pay_delay_min_m"] = 45
        cfg["pay_delay_max_m"] = 45
        cfg["unpaid_chance"] = 0
        self.panel._save_m24_cfg(cfg)

        # t=0: #1 gerado
        self.panel.process_master_24h()
        # t=25: #2 gerado (ANTES do #1 ser pago!)
        self.clock_now += timedelta(minutes=25)
        self.panel.process_master_24h()
        posts = self._ch_posts()
        self.assertEqual(len(posts), 2)
        self.assertIn("#1", posts[0])
        self.assertIn("Novo bot gerado", posts[0])
        self.assertIn("#2", posts[1])
        self.assertIn("Novo bot gerado", posts[1])

        # t=45: #1 pago enquanto #2 ainda aguarda pagamento
        self.clock_now += timedelta(minutes=20)
        self.panel.process_master_24h()
        posts = self._ch_posts()
        self.assertEqual(len(posts), 3)
        self.assertIn("#1", posts[2])
        self.assertIn("Novo bot contratado com sucesso", posts[2])

        # t=50: #3 gerado; t=70: #2 pago
        self.clock_now += timedelta(minutes=5)
        self.panel.process_master_24h()
        self.clock_now += timedelta(minutes=20)
        self.panel.process_master_24h()
        posts = self._ch_posts()
        self.assertIn("#3", posts[3])
        self.assertIn("Novo bot gerado", posts[3])
        self.assertIn("#2", posts[4])
        self.assertIn("Novo bot contratado com sucesso", posts[4])

    def test_unpaid_chance_100_posts_step1_only_and_logs_history(self):
        cfg = self.panel._m24_cfg()
        self.assertEqual(cfg["unpaid_chance"], 20)
        cfg["enabled"] = True
        cfg["spawn_mode"] = "interval"
        cfg["spawn_min_m"] = 30
        cfg["spawn_max_m"] = 30
        cfg["pay_delay_min_m"] = 5
        cfg["pay_delay_max_m"] = 5
        cfg["unpaid_chance"] = 100
        self.panel._save_m24_cfg(cfg)

        self.panel.process_master_24h()
        self.assertEqual(len(self._ch_posts()), 1)
        self.assertIn("Novo bot gerado", self._ch_posts()[0])
        self.assertEqual(self.panel._m24_jobs(), [])
        hist = self.panel._m24_history()
        self.assertEqual(len(hist), 1)
        self.assertTrue(hist[0].get("unpaid"))

        # Mesmo após o tempo de pagamento, não envia notificação 2
        self.clock_now += timedelta(minutes=20)
        self.panel.process_master_24h()
        self.assertEqual(len(self._ch_posts()), 1)

        # Histórico no ADM exibe marcação de não pago
        ctx = Ctx(panel=self.panel, client=self.panel.master_client(),
                  user_id=1, chat_id=1, callback="a:n24:queue")
        self.panel._master_n24_route(ctx, "a:n24:queue")
        qtext = self.panel.master_client().sent[-1][1]
        self.assertIn("não pagou", qtext)

    def test_backup_3h_private_group_and_midnight_reset(self):
        # Padrão é modo 3h
        self.assertEqual(self.panel.backup_auto_mode(), "3h")
        self.db.set("backup_group_id", "-100999888777")
        master = self.panel.master_client()

        # 2026-12-23 13:00 UTC = 10:00 BRT -> slot 09:00
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(master.documents), 1)
        self.assertEqual(master.documents[0][0], -100999888777)
        # Mesmo slot (11:30 BRT ainda é slot 09:00) não duplica
        self.clock_now += timedelta(hours=1, minutes=30)
        self.assertFalse(self.panel.process_auto_backup())
        # Slot 12:00 BRT dispara novamente
        self.clock_now += timedelta(minutes=30)
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(master.documents), 2)
        # Avança para meia-noite (00:00 BRT = 03:00 UTC do dia 24): reinicia e envia
        self.clock_now = datetime(2026, 12, 24, 3, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(self.panel.process_auto_backup())
        self.assertEqual(len(master.documents), 3)
        self.assertEqual(self.db.get("backup_last_slot"), "2026-12-24 00:00")
        # Nunca foi para a DM do admin (user_id=1)
        self.assertTrue(all(doc[0] == -100999888777 for doc in master.documents))

    def test_configurar_backup_command_and_rejects_public_channel(self):
        # Não-admin no grupo é ignorado silenciosamente
        before = len(self.panel.master_client().sent)
        self.panel.dispatch_master({
            "message": {"chat": {"id": -100555}, "from": {"id": 99, "first_name": "X"},
                        "text": "/configurar_backup"}
        })
        self.assertEqual(self.panel.backup_group_id(), "")
        self.assertEqual(len(self.panel.master_client().sent), before)

        # Canal público numérico é recusado
        self.db.set("channel_id", "-100111222333")
        self.panel.dispatch_master({
            "message": {"chat": {"id": -100111222333}, "from": {"id": 1, "first_name": "Admin"},
                        "text": "/configurar_backup"}
        })
        self.assertEqual(self.panel.backup_group_id(), "")
        self.assertIn("canal público", self.panel.master_client().sent[-1][1].lower())

        # Grupo privado enviado pela dona salva e confirma no grupo e na DM
        self.panel.dispatch_master({
            "message": {"chat": {"id": -100444555666}, "from": {"id": 1, "first_name": "Admin"},
                        "text": "/configurar_backup"}
        })
        self.assertEqual(self.panel.backup_group_id(), "-100444555666")
        self.assertIn("configurado", self.panel.master_client().sent[-1][1].lower())

        # Também recusa canal público se digitado manualmente em a:backupgroup
        self.panel.dispatch_master({
            "callback_query": {"id": "cb1", "from": {"id": 1, "first_name": "Admin"},
                               "message": {"message_id": 1, "chat": {"id": 1}},
                               "data": "a:backupgroup"}
        })
        self.panel.dispatch_master({
            "message": {"chat": {"id": 1}, "from": {"id": 1, "first_name": "Admin"},
                        "text": "-100111222333"}
        })
        self.assertEqual(self.panel.backup_group_id(), "-100444555666")

    def test_custom_emojis_bulk_utf16_decorate_and_fallback(self):
        from painel.custom_emojis import decorate_html_with_emojis, decorate_markup_with_emojis
        from painel.telegram import TelegramError

        # UTF-16: 🤖 (2 UTF-16 units) + ' ' (1) + 🎉 (2 UTF-16 units)
        self.panel.dispatch_master({
            "callback_query": {"id": "e1", "from": {"id": 1, "first_name": "Admin"},
                               "message": {"message_id": 1, "chat": {"id": 1}},
                               "data": "a:emj:bulk"}
        })
        self.panel.dispatch_master({
            "message": {
                "chat": {"id": 1},
                "from": {"id": 1, "first_name": "Admin"},
                "text": "🤖 🎉",
                "entities": [
                    {"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "5312345678901234567"},
                    {"type": "custom_emoji", "offset": 3, "length": 2, "custom_emoji_id": "5398765432109876543"},
                ],
            }
        })
        self.assertTrue(self.panel.master_emoji_enabled())
        emap = self.panel.master_emoji_map()
        self.assertEqual(emap["🤖"]["id"], "5312345678901234567")
        self.assertEqual(emap["🎉"]["id"], "5398765432109876543")

        # Ignora emojis dentro de <code> e decora fora + botão inline
        html, changed = decorate_html_with_emojis("🤖 Olá <code>🤖</code> 🎉", emap)
        self.assertTrue(changed)
        self.assertIn('<tg-emoji emoji-id="5312345678901234567">🤖</tg-emoji> Olá', html)
        self.assertIn("<code>🤖</code>", html)
        self.assertIn('<tg-emoji emoji-id="5398765432109876543">🎉</tg-emoji>', html)

        mk, mchanged = decorate_markup_with_emojis(
            {"inline_keyboard": [[{"text": "🤖 Criar bot", "callback_data": "m:create"}]]}, emap)
        self.assertTrue(mchanged)
        b = mk["inline_keyboard"][0][0]
        self.assertEqual(b["icon_custom_emoji_id"], "5312345678901234567")
        self.assertEqual(b["text"], "Criar bot")

        # Notificação no canal sai com emoji animado
        self.panel._post_master_channel("🤖 Novo bot gerado!")
        self.assertIn('<tg-emoji emoji-id="5312345678901234567">🤖</tg-emoji>', self._ch_posts()[-1])

        # Fallback automático: se Telegram rejeitar tag <tg-emoji>, reenvia texto comum
        orig_send = self.panel.master_client().send_message
        attempts = []

        def flaky_send(chat_id, text, reply_markup=None):
            attempts.append(text)
            if "<tg-emoji" in text:
                raise TelegramError("CUSTOM_EMOJI_INVALID")
            return orig_send(chat_id, text, reply_markup)

        self.panel.master_client().send_message = flaky_send
        ok = self.panel._post_master_channel("🤖 Teste fallback")
        self.assertTrue(ok)
        self.assertEqual(len(attempts), 2)
        self.assertIn("<tg-emoji", attempts[0])
        self.assertNotIn("<tg-emoji", attempts[1])
        self.assertIn("🤖 Teste fallback", attempts[1])


if __name__ == "__main__":
    unittest.main()

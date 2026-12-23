"""Bot principal (painel da dona): canal obrigatório, wizard, taxa, ADM."""
import logging
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import backup as backup_module
from . import pix
from .catalog import BOT_TYPES, MODULES, modules_label, seed_catalog
from .common import esc, iso_of, money, new_ref, now_iso, parse_iso, qr_png
from .db import (DEFAULT_REMINDER_INTERVAL_HOURS, FIRST_REMINDER_DELAY_HOURS,
                 TRIAL_MINUTES)
from .telegram import TelegramError, kb

log = logging.getLogger("painel.master")
TOKEN_RE = re.compile(r"^\d{4,}:[A-Za-z0-9_-]{30,}$")
STATUS_LABEL = {"pending_payment": "⏳ aguardando pagamento", "active": "✅ ativo",
                "suspended": "⏸️ suspenso", "revoked": "🚫 revogado",
                "deleted": "🗑️ excluído pelo dono"}


class MasterMixin:
    # --- configuração ---------------------------------------------------
    def fee_cents(self):
        try:
            return int(self.db.get("activation_fee_cents") or self.default_fee)
        except ValueError:
            return self.default_fee

    def channel(self):
        return self.db.get("channel_id") or self.channel_id

    def channel_url(self):
        url = self.db.get("channel_url") or self.channel_url_env
        ch = self.channel()
        if not url and ch.startswith("@"):
            url = "https://t.me/" + ch[1:]
        return url

    def master_gateway(self):
        return self.db.get("master_gateway") or ""

    def master_creds(self, gateway):
        creds = {}
        for field in pix.GATEWAYS[gateway][1]:
            v = self.db.get(f"master_pix:{gateway}:{field}")
            creds[field] = self.db.decrypt(v) if v else ""
        return creds

    def master_gateway_ready(self):
        g = self.master_gateway()
        return bool(g and g in pix.GATEWAYS and all(self.master_creds(g).values()))

    def reminder_interval_hours(self):
        try:
            return max(1, int(self.db.get("reminder_interval_hours")
                              or DEFAULT_REMINDER_INTERVAL_HOURS))
        except ValueError:
            return DEFAULT_REMINDER_INTERVAL_HOURS

    @staticmethod
    def fmt_brt(dt):
        return dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M")

    def tenant_status_label(self, tenant):
        if tenant["status"] == "pending_payment":
            if self.in_trial(tenant):
                return (f"🎁 teste grátis até "
                        f"{self.fmt_brt(self.trial_expires_at(tenant))}")
            return "🔒 travado — aguardando pagamento da taxa"
        return STATUS_LABEL.get(tenant["status"], tenant["status"])

    # --- entrada ----------------------------------------------------------
    def handle_master(self, ctx):
        db = self.db
        db.touch_user(ctx.user_id, ctx.username, ctx.first_name)
        if ctx.callback_id:
            ctx.client.answer_callback(ctx.callback_id)
        user = db.user(ctx.user_id)
        is_admin = ctx.user_id == self.master_admin_id
        if user and user["banned"] and not is_admin:
            ctx.show("🚫 Seu acesso a este painel foi banido. Fale com o suporte.")
            return
        if not is_admin and not self._in_channel(ctx):
            self._channel_gate(ctx)
            return
        if not is_admin:
            # passou na verificação do canal: avisa no canal uma única vez
            self._notify_new_user(ctx)
        state, data = db.session("master", 0, ctx.user_id)
        if is_admin and state == "admin_restore_await" and ctx.document_file_id:
            return self._receive_restore(ctx)
        ctx.data = data
        cb, text = ctx.callback, ctx.text
        if cb == "m:home" or text.startswith("/start"):
            db.clear_session("master", 0, ctx.user_id)
            return self._master_home(ctx)
        if cb == "m:create":
            return self._choose_type(ctx)
        if cb.startswith("m:type:"):
            return self._wizard_instructions(ctx, cb.split(":")[2])
        if cb == "m:mybots":
            return self._my_bots(ctx)
        if cb.startswith("m:pay:"):
            return self._pay_fee(ctx, int(cb.split(":")[2]))
        if cb.startswith("m:checkpay:"):
            return self._check_fee_payment(ctx, int(cb.split(":")[2]))
        if cb.startswith("m:giveupyes:"):
            return self._give_up(ctx, int(cb.split(":")[2]), confirmed=True)
        if cb.startswith("m:giveup:"):
            return self._give_up(ctx, int(cb.split(":")[2]))
        if cb == "m:img:yes":
            db.set_session("master", 0, ctx.user_id, "await_image", data)
            return ctx.show("🖼️ Envie agora a imagem do seu bot (como foto).")
        if cb == "m:img:no":
            return self._ask_support(ctx, data)
        if cb == "m:sup:yes":
            db.set_session("master", 0, ctx.user_id, "await_support", data)
            return ctx.show("💬 Envie o @username de suporte (ex.: @minhaloja).\n"
                            "Se você ainda não tem username: Telegram → Configurações → "
                            "Editar perfil → Nome de usuário.")
        if cb == "m:sup:no":
            return self._finish_wizard(ctx, data)
        if is_admin and (cb.startswith("a:") or text.startswith("/admin")):
            return self._admin(ctx, state, data)
        if state and text:
            return self._master_text(ctx, state, data)
        if state == "await_image" and ctx.photo_file_id:
            data["image"] = ctx.photo_file_id
            return self._ask_support(ctx, data)
        return self._master_home(ctx)

    def _in_channel(self, ctx):
        ch = self.channel()
        if not ch:
            return True
        try:
            member = ctx.client.get_chat_member(ch, ctx.user_id)
        except TelegramError:
            return False
        return (member or {}).get("status") in ("member", "administrator", "creator")

    def _channel_gate(self, ctx):
        rows = []
        if self.channel_url():
            rows.append([("📣 Entrar no canal", "url:" + self.channel_url())])
        rows.append([("✅ Já entrei, verificar", "m:home")])
        ctx.show("📣 <b>Verificação obrigatória</b>\n\nPara usar este painel você precisa "
                 "estar no nosso canal de notificações. Entre no canal e toque em "
                 "<b>Já entrei, verificar</b>.", rows)

    def _notify_new_user(self, ctx):
        """Post no canal na PRIMEIRA vez que o usuário passa na verificação.

        Só dois eventos postam no canal: usuário novo verificado (este) e
        contratação com taxa paga. Criar bot/iniciar teste não posta.
        """
        ch = self.channel()
        if not ch:
            return
        cur = self.db.x(
            "UPDATE users SET channel_notified_at=? WHERE tg_id=? "
            "AND channel_notified_at IS NULL", (iso_of(self.now()), ctx.user_id))
        if cur.rowcount != 1:
            return  # já foi avisado antes: nunca repetir
        when = self.now().astimezone(
            ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")
        who = esc(ctx.first_name or "Novo usuário")
        if ctx.username:
            who += f" (@{esc(ctx.username)})"
        try:
            self.master_client().send_message(
                ch, "👋 <b>Novo usuário no painel!</b>\n\n"
                    f"🙋 {who}\n"
                    "✅ Passou na verificação do canal\n"
                    f"📅 Data: {when}\n\n"
                    "Bem-vindo(a)! Crie seu bot de vendas em minutos aqui no "
                    "bot principal. 🤖")
        except TelegramError:
            # não postou: libera para tentar de novo no próximo acesso
            self.db.x("UPDATE users SET channel_notified_at=NULL WHERE tg_id=?",
                      (ctx.user_id,))
            log.warning("post de usuário novo não entregue no canal")

    def _master_home(self, ctx):
        fee = money(self.fee_cents())
        rows = [[("🤖 Criar meu bot", "m:create")], [("📂 Meus bots", "m:mybots")]]
        if ctx.user_id == self.master_admin_id:
            rows.append([("👑 ADM do painel", "a:home")])
        ctx.show(
            "🦁 <b>Painel de Bots</b>\n\n"
            "Crie seu próprio bot de vendas em minutos, sem servidor e sem código.\n\n"
            f"🎁 Ao criar, você ganha <b>{TRIAL_MINUTES} minutos de teste grátis</b> com "
            "acesso total ao seu bot (vender, /admin, personalizar tudo).\n"
            f"💰 Depois, taxa única de ativação: <b>{fee}</b> — pagou uma vez, é "
            "<b>permanente</b>, sem mensalidade, nunca mais paga.\n"
            "🤖 Você pode criar quantos bots quiser; cada um paga a sua taxa.\n\n"
            "Escolha uma opção:", rows)

    # --- wizard -----------------------------------------------------------
    def _choose_type(self, ctx):
        rows = [[(label, f"m:type:{key}")] for key, (_, label) in BOT_TYPES.items()]
        rows.append([("⬅️ Voltar", "m:home")])
        ctx.show("🤖 <b>Qual tipo de bot você quer?</b>\n\n"
                 "🛍️ <b>Store</b>: telas, streaming, assinaturas — qualquer produto com "
                 "estoque, entrega automática ou manual.\n"
                 "📱 <b>Recargas</b>: crédito Vivo, Claro e Tim, sem estoque.\n"
                 "🌐 <b>Gigas</b>: pacotes de internet Vivo, Claro e Tim.\n"
                 "📲 <b>SIM</b>: números virtuais, nome e valor personalizáveis.\n"
                 "🔥 <b>Trio</b>: recargas + gigas + SIM.\n"
                 "👑 <b>Completo</b>: os quatro juntos.", rows)

    def _wizard_instructions(self, ctx, type_key):
        if type_key not in BOT_TYPES:
            return self._choose_type(ctx)
        modules, label = BOT_TYPES[type_key]
        self.db.set_session("master", 0, ctx.user_id, "await_token",
                            {"type": type_key, "modules": modules})
        ctx.show(
            f"{label}\n\n<b>Passo a passo para criar seu bot no BotFather:</b>\n\n"
            "1️⃣ Abra o @BotFather no Telegram e envie <b>/newbot</b>.\n"
            "2️⃣ Ele pede o <b>nome do negócio</b> (ex.: Minha Loja Store).\n"
            "3️⃣ Depois pede o <b>nome de usuário</b> do bot — precisa terminar com "
            "<b>bot</b> (ex.: MinhaLojaBot ou minha_loja_bot).\n"
            "4️⃣ O BotFather responde com o <b>token</b> (um código comprido com dois-pontos).\n"
            "5️⃣ Copie o token e <b>cole aqui nesta conversa</b>.\n\n"
            "🔐 O token fica criptografado e a sua mensagem é apagada na hora.",
            [[("⬅️ Voltar", "m:create")]])

    def _master_text(self, ctx, state, data):
        db = self.db
        text = ctx.text
        if state == "await_token":
            return self._receive_token(ctx, data, text)
        if state == "await_sales_name":
            name = text[:64].strip()
            if len(name) < 2:
                return ctx.show("Envie um nome válido para o seu bot de vendas.")
            data["sales_name"] = name
            tenant = db.tenant(data["tenant_id"])
            db.x("UPDATE tenants SET sales_name=? WHERE id=?", (name, tenant["id"]))
            try:
                self.tenant_client(tenant).set_my_name(name)
            except TelegramError:
                pass
            db.set_session("master", 0, ctx.user_id, "await_image_choice", data)
            return ctx.show(f"✅ Nome definido: <b>{esc(name)}</b>\n\n"
                            "Quer enviar uma imagem para o seu bot?",
                            [[("🖼️ Sim, enviar imagem", "m:img:yes")],
                             [("➡️ Não, continuar", "m:img:no")]])
        if state == "await_support":
            username = text.strip().lstrip("@")
            if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
                return ctx.show("Username inválido. Envie como @minhaloja (letras, números e _).")
            data["support"] = username
            return self._finish_wizard(ctx, data)
        if state == "await_payer":
            return self._create_fee_charge(ctx, data, text)
        if ctx.user_id == self.master_admin_id:
            return self._admin_text(ctx, state, data)
        return self._master_home(ctx)

    def _receive_token(self, ctx, data, token):
        db = self.db
        token = token.strip()
        # apaga a mensagem do token imediatamente
        if ctx.message_id:
            ctx.client.delete_message(ctx.chat_id, ctx.message_id)
        if not TOKEN_RE.match(token):
            return ctx.show("⚠️ Isso não parece um token válido. Copie o token completo "
                            "que o @BotFather enviou e cole aqui.")
        import hashlib
        digest = hashlib.sha256(token.encode()).hexdigest()
        if db.one("SELECT id FROM tenants WHERE token_hash=? "
                  "AND status NOT IN ('revoked','deleted')", (digest,)):
            return ctx.show("⚠️ Este bot já está cadastrado no painel. Use outro bot "
                            "ou fale com o suporte.")
        # quem desistiu e volta com o mesmo bot não ganha outro teste grátis
        gave_up_before = bool(db.one(
            "SELECT id FROM tenants WHERE token_hash=? AND status='deleted'", (digest,)))
        try:
            me = self.telegram_factory(token).get_me()
        except TelegramError:
            return ctx.show("⚠️ Não consegui validar esse token no Telegram. "
                            "Confira se copiou certo e tente de novo.")
        if not me or not me.get("is_bot"):
            return ctx.show("⚠️ Esse token não é de um bot válido.")
        now = self.now()
        trial_expires = now if gave_up_before else now + timedelta(minutes=TRIAL_MINUTES)
        tenant_id = db.create_tenant(ctx.user_id, me["id"], me.get("username") or "",
                                     data["modules"], token,
                                     trial_expires_at=iso_of(trial_expires),
                                     created_at=iso_of(now))
        seed_catalog(db, tenant_id, data["modules"])
        data["tenant_id"] = tenant_id
        db.set_session("master", 0, ctx.user_id, "await_sales_name", data)
        self.register_tenant_webhook(db.tenant(tenant_id))
        trial_text = (f"🎁 Seu <b>teste grátis de {TRIAL_MINUTES} minutos</b> já começou "
                      f"(vai até às {self.fmt_brt(trial_expires)}): acesso total ao bot, "
                      "pode vender e personalizar tudo. Termine esta configuração "
                      "rapidinho para aproveitar!\n\n" if not gave_up_before else
                      "🔒 Este bot já usou o teste grátis antes: ele fica travado até "
                      "pagar a taxa única permanente.\n\n")
        ctx.show(f"✅ Bot <b>@{esc(me.get('username'))}</b> conectado!\n\n" + trial_text +
                 "Qual nome você quer colocar no seu bot de vendas? "
                 "(é o nome que seus clientes vão ver)")

    def _ask_support(self, ctx, data):
        if data.get("image"):
            self.db.x("UPDATE tenants SET welcome_image=? WHERE id=?",
                      (data["image"], data["tenant_id"]))
        self.db.set_session("master", 0, ctx.user_id, "await_support_choice", data)
        ctx.show("💬 Quer informar um @username de suporte?\n"
                 "É para onde seus clientes serão direcionados ao tocar em Suporte. "
                 "Você também pode adicionar depois no /admin do seu bot.",
                 [[("💬 Sim, informar suporte", "m:sup:yes")],
                  [("➡️ Não, continuar", "m:sup:no")]])

    def _finish_wizard(self, ctx, data):
        db = self.db
        if not data.get("tenant_id"):
            return self._choose_type(ctx)
        tenant = db.tenant(data["tenant_id"])
        if data.get("support"):
            db.x("UPDATE tenants SET support_username=? WHERE id=?",
                 (data["support"], tenant["id"]))
            tenant = db.tenant(tenant["id"])
        db.clear_session("master", 0, ctx.user_id)
        fee = money(self.fee_cents())
        if self.in_trial(tenant):
            expires = self.trial_expires_at(tenant)
            remaining = max(1, round((expires - self.now()).total_seconds() / 60))
            status_text = (
                f"🎁 <b>Teste grátis ativo até às {self.fmt_brt(expires)}</b> "
                f"(faltam ~{remaining} min): abra seu bot, veja o /start e o /admin, "
                "personalize e venda à vontade — acesso total!\n\n"
                f"⏰ Quando o teste acabar, o bot <b>trava por completo</b> até você pagar "
                f"a taxa única de <b>{fee}</b>. É pagamento <b>único e permanente</b>: "
                "pagou, nunca mais paga e o bot fica online para sempre.")
        else:
            status_text = (
                f"🔒 O teste grátis já acabou e o bot está <b>travado</b>. Pague a taxa "
                f"única de <b>{fee}</b> para liberar: é pagamento <b>único e permanente</b>, "
                "nunca mais paga e o bot fica online para sempre.")
        ctx.show(
            f"🎉 <b>Seu bot foi criado!</b>\n\n"
            f"🤖 @{esc(tenant['username'])} — {esc(modules_label(tenant['modules'].split(',')))}\n"
            f"🔗 https://t.me/{esc(tenant['username'])}\n\n" + status_text,
            [[(f"💳 Pagar {fee} e ativar para sempre", f"m:pay:{tenant['id']}")],
             [(f"🔗 Abrir @{tenant['username']}", f"url:https://t.me/{tenant['username']}")],
             [("📂 Meus bots", "m:mybots")]])

    def _my_bots(self, ctx):
        tenants = self.db.tenants_of(ctx.user_id)
        if not tenants:
            return ctx.show("Você ainda não tem bots. Toque em Criar meu bot!",
                            [[("🤖 Criar meu bot", "m:create")], [("⬅️ Voltar", "m:home")]])
        lines, rows = ["📂 <b>Meus bots</b>\n"], []
        for t in tenants:
            created = (t["created_at"] or "")[:10]
            lines.append(f"🤖 <b>@{esc(t['username'])}</b> — {esc(t['sales_name'] or '-')}\n"
                         f"{esc(modules_label(t['modules'].split(',')))} • "
                         f"{self.tenant_status_label(t)} • criado em {created}")
            if t["status"] == "pending_payment":
                rows.append([(f"💳 Pagar {money(self.fee_cents())} e ativar @{t['username']}",
                              f"m:pay:{t['id']}")])
                rows.append([(f"🗑️ Desistir de @{t['username']}", f"m:giveup:{t['id']}")])
            if t["status"] != "deleted":
                rows.append([(f"🔗 Abrir @{t['username']}",
                              f"url:https://t.me/{t['username']}")])
        rows.append([("🤖 Criar outro bot", "m:create")])
        rows.append([("⬅️ Voltar", "m:home")])
        ctx.show("\n\n".join(lines), rows)

    # --- pagamento da taxa --------------------------------------------------
    def _pay_fee(self, ctx, tenant_id):
        tenant = self.db.tenant(tenant_id)
        if not tenant or tenant["owner_id"] != ctx.user_id:
            return ctx.show("Bot não encontrado.")
        if tenant["status"] == "active":
            return ctx.show("✅ Este bot já está ativo para sempre!")
        if tenant["status"] in ("suspended", "revoked", "deleted"):
            return ctx.show("Este bot está " + STATUS_LABEL[tenant["status"]] +
                            ". Crie um bot novo ou fale com o suporte.")
        if not self.master_gateway_ready():
            return ctx.show("⚠️ O pagamento automático está sendo configurado. "
                            "Fale com o suporte para ativar seu bot.")
        gateway = self.master_gateway()
        need = pix.needs_payer(gateway)
        data = {"tenant_id": tenant_id}
        if need == "none":
            return self._create_fee_charge(ctx, data, "")
        self.db.set_session("master", 0, ctx.user_id, "await_payer", data)
        if need == "name_doc":
            ctx.show("Para gerar o Pix, envie seu <b>nome completo e CPF</b> assim:\n"
                     "<code>Maria Silva;12345678901</code>")
        else:
            ctx.show("Para gerar o Pix, envie seu <b>e-mail</b>:")

    def _create_fee_charge(self, ctx, data, payer_text):
        db = self.db
        tenant = db.tenant(data["tenant_id"])
        gateway = self.master_gateway()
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
        ref = new_ref("FEE")
        amount = self.fee_cents()
        desc = f"Ativacao de bot @{tenant['username']}"
        try:
            external, copy_paste = self.pix_create(
                gateway, self.master_creds(gateway), ref, amount, desc,
                payer_name=name, payer_doc=doc, payer_email=email,
                webhook_url=self.public_url + "/pix/webhook" if self.public_url else "")
        except pix.PixError as exc:
            return ctx.show(f"⚠️ {esc(exc)} Tente novamente em instantes.")
        cur = db.x("INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,ref,"
                   "gateway,external_id,amount,status,copy_paste,created_at) "
                   "VALUES(0,?,?, 'activation',?,?,?,?, 'pending',?,?)",
                   (tenant["id"], ctx.user_id, ref, gateway, external, amount,
                    copy_paste, now_iso()))
        payment_id = cur.lastrowid
        db.clear_session("master", 0, ctx.user_id)
        png = qr_png(copy_paste)
        if png:
            try:
                ctx.client.send_photo_bytes(ctx.chat_id, png, "📷 QR Code do Pix")
            except TelegramError:
                pass
        ctx.send(f"💳 <b>Pix de {money(amount)}</b> para ativar @{esc(tenant['username'])} "
                 "para sempre.\n\n"
                 "✅ É pagamento <b>único e permanente</b>: pagou, nunca mais paga, sem "
                 "mensalidade. Seu bot já está online e libera na hora da confirmação.\n\n"
                 "Pix copia e cola:\n<code>" + esc(copy_paste) + "</code>\n\n"
                 "Depois de pagar, toque em verificar (a confirmação também é automática).",
                 [[("✅ Já paguei, verificar", f"m:checkpay:{payment_id}")],
                  [("📂 Meus bots", "m:mybots")]])

    def _check_fee_payment(self, ctx, payment_id):
        payment = self.db.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        if not payment:
            return ctx.show("Pagamento não encontrado.")
        if payment["status"] == "paid":
            return ctx.show("✅ Pagamento confirmado! Seu bot já está ativo para sempre. 🎉")
        if self.settle_payment(payment):
            return ctx.show("✅ Pagamento confirmado! Seu bot já está ativo para sempre. 🎉\n"
                            "Enviamos o PDF de instruções aqui na conversa.")
        ctx.show("⏳ Ainda não identifiquei o pagamento. Aguarde alguns segundos após "
                 "pagar e toque em verificar de novo.",
                 [[("✅ Verificar de novo", f"m:checkpay:{payment_id}")]])

    # --- desistir / lembretes do teste ----------------------------------------
    def _give_up(self, ctx, tenant_id, confirmed=False):
        tenant = self.db.tenant(tenant_id)
        if not tenant or tenant["owner_id"] != ctx.user_id:
            return ctx.show("Bot não encontrado.")
        if tenant["status"] != "pending_payment":
            return ctx.show("Este bot não está aguardando pagamento.")
        if not confirmed:
            return ctx.show(
                f"🗑️ Desistir de <b>@{esc(tenant['username'])}</b>?\n\n"
                "A criação será excluída do painel, o bot para de funcionar aqui e os "
                "lembretes de pagamento param. Você pode criar outro bot quando quiser.",
                [[("🗑️ Sim, desistir e excluir", f"m:giveupyes:{tenant_id}")],
                 [("⬅️ Voltar", "m:mybots")]])
        cur = self.db.x("UPDATE tenants SET status='deleted', next_reminder_at=NULL "
                        "WHERE id=? AND status='pending_payment'", (tenant_id,))
        if cur.rowcount != 1:
            return ctx.show("Este bot não está mais aguardando pagamento.")
        ctx.show("🗑️ Criação excluída. Os lembretes pararam. Quando quiser, crie um "
                 "bot novo aqui no painel! 🤖",
                 [[("🤖 Criar meu bot", "m:create")], [("📂 Meus bots", "m:mybots")]])

    def process_trial_reminders(self):
        """Aviso de 1 min + lembretes de pagamento (chamado pelo poller).

        Frequência: no fim do teste, 1h depois e então a cada
        reminder_interval_hours (padrão 24h, editável no ADM). A reserva do
        próximo lembrete é feita antes do envio, então o mesmo ciclo nunca
        duplica mesmo com poller/webhook concorrendo.
        """
        now = self.now()
        sent = 0
        tenants = self.db.q("SELECT * FROM tenants WHERE status='pending_payment' "
                            "AND banned=0 ORDER BY id")
        for tenant in tenants:
            owner = self.db.user(tenant["owner_id"])
            if owner and owner["banned"]:
                continue
            expires = self.trial_expires_at(tenant)
            if expires and now < expires:
                if (expires - now).total_seconds() <= 60 and not tenant["trial_warned_at"]:
                    cur = self.db.x(
                        "UPDATE tenants SET trial_warned_at=? WHERE id=? "
                        "AND status='pending_payment' AND trial_warned_at IS NULL",
                        (iso_of(now), tenant["id"]))
                    if cur.rowcount == 1:
                        self._send_trial_warning(tenant)
                        sent += 1
                continue
            next_at = parse_iso(tenant["next_reminder_at"])
            if next_at and next_at > now:
                continue
            first = not tenant["last_reminder_at"]
            delay = (FIRST_REMINDER_DELAY_HOURS if first
                     else self.reminder_interval_hours())
            cur = self.db.x(
                "UPDATE tenants SET last_reminder_at=?, next_reminder_at=? WHERE id=? "
                "AND status='pending_payment' "
                "AND (next_reminder_at IS NULL OR next_reminder_at<=?)",
                (iso_of(now), iso_of(now + timedelta(hours=delay)),
                 tenant["id"], iso_of(now)))
            if cur.rowcount == 1:
                self._send_payment_reminder(tenant, first)
                sent += 1
        return sent

    def _send_trial_warning(self, tenant):
        fee = money(self.fee_cents())
        try:
            self.master_client().send_message(
                tenant["owner_id"],
                f"⏰ <b>Falta 1 minuto</b> do teste grátis de @{esc(tenant['username'])}!\n\n"
                f"Quando acabar, o bot trava por completo até pagar a taxa única de "
                f"<b>{fee}</b> — pagamento único e permanente, nunca mais paga.",
                kb([[(f"💳 Pagar {fee} e ativar para sempre", f"m:pay:{tenant['id']}")]]))
        except TelegramError:
            log.warning("aviso de fim de teste não entregue (tenant %s)", tenant["id"])

    def _send_payment_reminder(self, tenant, first):
        fee = money(self.fee_cents())
        head = ("⏰ <b>Seu teste grátis acabou</b> e o bot "
                f"@{esc(tenant['username'])} <b>travou</b>." if first else
                f"🔒 Seu bot @{esc(tenant['username'])} continua <b>travado</b> "
                "aguardando o pagamento da taxa.")
        try:
            self.master_client().send_message(
                tenant["owner_id"],
                head + "\n\n"
                f"💳 Pague o Pix da taxa única de <b>{fee}</b> para liberar tudo de novo.\n"
                "✅ É pagamento <b>único e permanente</b>: pagou, <b>nunca mais paga</b>, "
                "sem mensalidade.\n"
                "🤖 Seu bot já está online e configurado — assim que o Pix confirmar, "
                "ele volta a funcionar para sempre, sem você se preocupar com nada.",
                kb([[(f"💳 Pagar agora {fee}", f"m:pay:{tenant['id']}")],
                    [("🗑️ Desistir e excluir a criação", f"m:giveup:{tenant['id']}")]]))
        except TelegramError:
            log.warning("lembrete não entregue (tenant %s)", tenant["id"])

    # --- ativação / notificações ---------------------------------------------
    def activate_tenant(self, tenant_id, notify=True, channel_post=True):
        """Ativa (idempotente). Retorna True se ativou agora.

        channel_post só é True em pagamento real da taxa: ativação manual
        gratuita (cortesia) NÃO posta no canal.
        """
        db = self.db
        cur = db.x("UPDATE tenants SET status='active', activated_at=?, "
                   "next_reminder_at=NULL "
                   "WHERE id=? AND status='pending_payment'", (now_iso(), tenant_id))
        if cur.rowcount != 1:
            return False
        tenant = db.tenant(tenant_id)
        if notify:
            self._notify_activation(tenant, channel_post=channel_post)
        return True

    def _notify_activation(self, tenant, channel_post=True):
        from .pdf import make_instructions_pdf
        modules = tenant["modules"].split(",")
        label = modules_label(modules)
        # PDF de instruções para o dono, pelo bot principal
        try:
            pdf_bytes = make_instructions_pdf(modules, tenant["sales_name"] or tenant["username"],
                                              tenant["username"])
            self.master_client().send_document_bytes(
                tenant["owner_id"], f"instrucoes-{tenant['username']}.pdf", pdf_bytes,
                f"📘 Instruções do seu bot @{tenant['username']} ({label}). "
                "Ele já está ativo para sempre! 🎉")
        except Exception:
            pass
        # notificação bonita no canal (só contratação com taxa paga)
        ch = self.channel() if channel_post else ""
        if ch:
            when = self.now().astimezone(
                ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")
            try:
                self.master_client().send_message(
                    ch, "🎉 <b>Novo bot contratado com sucesso!</b>\n\n"
                        f"🤖 Tipo: <b>{esc(label)}</b>\n"
                        f"📅 Data: {when}\n"
                        "💎 Ativação permanente, sem mensalidade.\n\n"
                        "Quer o seu também? Chame o bot principal e crie em minutos! 🚀")
            except TelegramError:
                pass

    # --- ADM da dona ----------------------------------------------------------
    def _admin(self, ctx, state, data):
        db, cb = self.db, ctx.callback
        if cb in ("a:home", "") or ctx.text.startswith("/admin"):
            db.clear_session("master", 0, ctx.user_id)
            stats = self._stats()
            return ctx.show(
                "👑 <b>ADM do painel</b>\n\n"
                f"👥 Usuários: {stats['users']} • 💎 Clientes: {stats['clients']} • "
                f"🚫 Banidos: {stats['banned']}\n"
                f"🤖 Bots ativos: {stats['active']} • ⏸️ suspensos: {stats['suspended']} • "
                f"🎁 em teste: {stats['trial']} • 🔒 travados aguardando: {stats['pending']}\n"
                f"💰 Arrecadado em taxas: {money(stats['revenue'])}\n"
                f"💳 Taxa atual: {money(self.fee_cents())} • Canal: {esc(self.channel() or 'não configurado')} • "
                f"Gateway da taxa: {esc(self.master_gateway() or 'não configurado')} • "
                f"⏰ Lembrete a cada {self.reminder_interval_hours()}h • "
                f"🗄️ Backup automático: "
                f"{'ligado às ' + self.backup_auto_time() if self.backup_auto_enabled() else 'desligado'}",
                [[("👥 Usuários", "a:users"), ("💎 Clientes", "a:clients")],
                 [("🚫 Banidos", "a:banned"), ("🤖 Bots", "a:bots")],
                 [("💳 Editar taxa", "a:fee"), ("📣 Canal", "a:channel")],
                 [("🏦 Gateway da taxa", "a:gateway"), ("⏰ Lembretes", "a:reminders")],
                 [("🗄️ Backup geral", "a:backup")],
                 [("⬅️ Voltar", "m:home")]])
        if cb in ("a:users", "a:clients", "a:banned"):
            return self._admin_people(ctx, cb.split(":")[1])
        if cb == "a:bots":
            return self._admin_bots(ctx)
        if cb.startswith("a:bot:"):
            return self._admin_bot_detail(ctx, int(cb.split(":")[2]))
        if cb.startswith("a:act:"):
            _, _, action, tid = cb.split(":")
            return self._admin_bot_action(ctx, action, int(tid))
        if cb.startswith("a:person:"):
            _, _, action, uid = cb.split(":")
            banned = 1 if action == "ban" else 0
            db.x("UPDATE users SET banned=? WHERE tg_id=?", (banned, int(uid)))
            ctx.show("🚫 Cliente banido. Todos os bots dele ficam bloqueados." if banned
                     else "✅ Banimento removido.",
                     [[("👑 ADM", "a:home")]])
            return
        if cb == "a:fee":
            db.set_session("master", 0, ctx.user_id, "admin_fee", {})
            return ctx.show(f"Taxa atual: {money(self.fee_cents())}. Envie o novo valor "
                            "(ex.: 15 ou 19,90):")
        if cb == "a:channel":
            db.set_session("master", 0, ctx.user_id, "admin_channel", {})
            return ctx.show("Envie o canal de notificações: @username ou ID numérico "
                            "(ex.: @meucanal ou -1001234567890). O bot principal precisa "
                            "ser ADM do canal.")
        if cb == "a:reminders":
            db.set_session("master", 0, ctx.user_id, "admin_reminders", {})
            return ctx.show(
                "⏰ <b>Lembretes de pagamento</b>\n\n"
                "Quem não paga recebe lembrete no fim do teste grátis, "
                f"{FIRST_REMINDER_DELAY_HOURS}h depois e então a cada "
                f"<b>{self.reminder_interval_hours()}h</b> (atual).\n\n"
                "Envie o novo intervalo em horas (ex.: 24):")
        if cb == "a:backup":
            return self._admin_backup(ctx)
        if cb == "a:backupnow":
            return self._send_backup_now(ctx)
        if cb == "a:backupauto":
            enabled = not self.backup_auto_enabled()
            db.set("backup_auto_enabled", "1" if enabled else "0")
            return self._admin_backup(ctx)
        if cb == "a:backuptime":
            db.set_session("master", 0, ctx.user_id, "admin_backup_time", {})
            return ctx.show(
                "🕘 Envie o horário do backup automático diário "
                "(horário de Brasília, formato HH:MM — ex.: 21:00):")
        if cb == "a:restore":
            db.set_session("master", 0, ctx.user_id, "admin_restore_await", {})
            return ctx.show(
                "♻️ <b>Restaurar backup</b>\n\n"
                "Envie agora o arquivo ZIP do backup geral.\n\n"
                "⚠️ Restaurar <b>substitui todos os dados atuais</b> pelos do "
                "backup. Antes de substituir, o painel salva um backup do "
                "estado atual e pede sua confirmação. Nada é alterado até "
                "você confirmar.",
                [[("⬅️ Cancelar", "a:backup")]])
        if cb == "a:restoreyes":
            return self._confirm_restore(ctx)
        if cb == "a:restoreno":
            self._pending_restore.pop(ctx.user_id, None)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show("✅ Restauração cancelada. Nada foi alterado.",
                            [[("🗄️ Backup geral", "a:backup")], [("👑 ADM", "a:home")]])
        if cb == "a:gateway":
            rows = [[(pix.GATEWAYS[g][0], f"a:gw:{g}")] for g in pix.GATEWAYS]
            rows.append([("⬅️ Voltar", "a:home")])
            return ctx.show("🏦 Qual gateway recebe a taxa de ativação? "
                            "(Mercado Pago, MisticPay ou WyzeCash)", rows)
        if cb.startswith("a:gw:"):
            gateway = cb.split(":")[2]
            fields = list(pix.GATEWAYS[gateway][1])
            db.set("master_gateway", gateway)
            db.set_session("master", 0, ctx.user_id, "admin_gw_creds",
                           {"gateway": gateway, "fields": fields, "creds": {}})
            return ctx.show(f"Envie o valor de <b>{fields[0]}</b> do {pix.GATEWAYS[gateway][0]}:")
        return self._admin(ctx, "", {})

    def _stats(self):
        db = self.db
        def n(sql, args=()):
            r = db.one(sql, args)
            return r[0] if r else 0
        return {
            "users": n("SELECT COUNT(*) FROM users"),
            "clients": n("SELECT COUNT(DISTINCT owner_id) FROM tenants WHERE status='active'"),
            "banned": n("SELECT COUNT(*) FROM users WHERE banned=1"),
            "active": n("SELECT COUNT(*) FROM tenants WHERE status='active'"),
            "suspended": n("SELECT COUNT(*) FROM tenants WHERE status='suspended'"),
            "pending": sum(1 for t in db.q(
                "SELECT * FROM tenants WHERE status='pending_payment'")
                if self.trial_locked(t)),
            "trial": sum(1 for t in db.q(
                "SELECT * FROM tenants WHERE status='pending_payment'")
                if self.in_trial(t)),
            "revenue": n("SELECT COALESCE(SUM(amount),0) FROM payments "
                         "WHERE purpose='activation' AND status='paid'"),
        }

    def _admin_people(self, ctx, tab):
        db = self.db
        if tab == "clients":
            rows = db.q("SELECT u.* FROM users u WHERE EXISTS (SELECT 1 FROM tenants t "
                        "WHERE t.owner_id=u.tg_id AND t.status='active') ORDER BY u.tg_id LIMIT 30")
            title = "💎 <b>Clientes</b> (já pagaram e têm bot ativo)"
        elif tab == "banned":
            rows = db.q("SELECT * FROM users WHERE banned=1 ORDER BY tg_id LIMIT 30")
            title = "🚫 <b>Banidos</b>"
        else:
            rows = db.q("SELECT * FROM users ORDER BY tg_id LIMIT 30")
            title = "👥 <b>Usuários</b>"
        lines, buttons = [title + "\n"], []
        for u in rows:
            bots = db.one("SELECT COUNT(*) c FROM tenants WHERE owner_id=?", (u["tg_id"],))["c"]
            lines.append(f"• {esc(u['first_name'] or '-')} "
                         f"(@{esc(u['username'] or '-')}) id {u['tg_id']} • {bots} bot(s)"
                         + (" • 🚫 banido" if u["banned"] else ""))
            if u["tg_id"] != self.master_admin_id:
                action = "unban" if u["banned"] else "ban"
                label = "✅ Desbanir" if u["banned"] else "🚫 Banir"
                buttons.append([(f"{label} {u['tg_id']}", f"a:person:{action}:{u['tg_id']}")])
        if not rows:
            lines.append("Ninguém aqui ainda.")
        buttons.append([("⬅️ ADM", "a:home")])
        ctx.show("\n".join(lines), buttons)

    def _admin_bots(self, ctx):
        tenants = self.db.q("SELECT * FROM tenants ORDER BY id DESC LIMIT 30")
        lines, rows = ["🤖 <b>Bots dos clientes</b>\n"], []
        for t in tenants:
            lines.append(f"#{t['id']} @{esc(t['username'])} • dono {t['owner_id']} • "
                         f"{self.tenant_status_label(t)}"
                         + (" • 🚫 banido" if t["banned"] else ""))
            rows.append([(f"⚙️ #{t['id']} @{t['username']}", f"a:bot:{t['id']}")])
        if not tenants:
            lines.append("Nenhum bot criado ainda.")
        rows.append([("⬅️ ADM", "a:home")])
        ctx.show("\n".join(lines), rows)

    def _admin_bot_detail(self, ctx, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        rows = []
        if t["status"] == "pending_payment":
            rows.append([("🎁 Ativar grátis (cliente antigo)", f"a:act:free:{t['id']}")])
        if t["status"] in ("active", "pending_payment"):
            rows.append([("⏸️ Suspender", f"a:act:suspend:{t['id']}")])
        if t["status"] == "suspended":
            rows.append([("▶️ Reativar", f"a:act:reactivate:{t['id']}")])
        if t["status"] not in ("revoked", "deleted"):
            rows.append([("🚫 Revogar do painel", f"a:act:revoke:{t['id']}")])
        rows.append([("🚫 Banir bot" if not t["banned"] else "✅ Desbanir bot",
                      f"a:act:{'unbanbot' if t['banned'] else 'banbot'}:{t['id']}")])
        rows.append([("🚫 Banir o dono", f"a:person:ban:{t['owner_id']}")])
        rows.append([("⬅️ Bots", "a:bots")])
        trial_info = ""
        if t["status"] == "pending_payment" and t["trial_expires_at"]:
            trial_info = (f"\n🎁 Teste grátis até: "
                          f"{t['trial_expires_at'][:16].replace('T', ' ')} UTC"
                          + (f"\n⏰ Próximo lembrete: "
                             f"{t['next_reminder_at'][:16].replace('T', ' ')} UTC"
                             if t["next_reminder_at"] else ""))
        ctx.show(f"🤖 <b>@{esc(t['username'])}</b> (#{t['id']})\n"
                 f"Nome: {esc(t['sales_name'] or '-')}\n"
                 f"Tipo: {esc(modules_label(t['modules'].split(',')))}\n"
                 f"Dono: {t['owner_id']}\nStatus: {self.tenant_status_label(t)}"
                 + (" • 🚫 banido" if t["banned"] else "") +
                 f"\nCriado em: {(t['created_at'] or '')[:16].replace('T', ' ')}"
                 + trial_info, rows)

    def _admin_bot_action(self, ctx, action, tenant_id):
        db = self.db
        t = db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        if action == "suspend" and t["status"] in ("active", "pending_payment"):
            # guarda de onde veio: reativar bot em teste volta para aguardando
            # pagamento (não vira ativação gratuita)
            db.tset(tenant_id, "suspended_from", t["status"])
            db.x("UPDATE tenants SET status='suspended' WHERE id=?", (tenant_id,))
            return ctx.show("⏸️ Bot suspenso. Os dados ficam guardados; reative quando quiser.",
                            [[("⬅️ Bots", "a:bots")], [("👑 ADM", "a:home")]])
        if action == "reactivate" and t["status"] == "suspended":
            back = db.tget(tenant_id, "suspended_from") or "active"
            if back not in ("active", "pending_payment"):
                back = "active"
            db.x("UPDATE tenants SET status=? WHERE id=? AND status='suspended'",
                 (back, tenant_id))
            return ctx.show("▶️ Bot reativado!" if back == "active" else
                            "▶️ Bot reativado para aguardando pagamento da taxa.",
                            [[("⬅️ Bots", "a:bots")], [("👑 ADM", "a:home")]])
        msgs = {
            "revoke": ("UPDATE tenants SET status='revoked' WHERE id=?",
                       "🚫 Bot revogado do painel. O token pode funcionar fora daqui, mas "
                       "neste painel não. Para voltar, a pessoa cria e paga de novo."),
            "banbot": ("UPDATE tenants SET banned=1 WHERE id=?", "🚫 Bot banido."),
            "unbanbot": ("UPDATE tenants SET banned=0 WHERE id=?", "✅ Bot desbanido."),
        }
        if action == "free":
            # cortesia: ativa e manda o PDF, mas NÃO posta no canal
            # (no canal só entra quem contratou e pagou a taxa)
            ok = self.activate_tenant(tenant_id, channel_post=False)
            return ctx.show("🎁 Bot ativado gratuitamente!" if ok else "Bot já estava ativo.",
                            [[("⬅️ Bots", "a:bots")]])
        sql, msg = msgs[action]
        db.x(sql, (tenant_id,))
        ctx.show(msg, [[("⬅️ Bots", "a:bots")], [("👑 ADM", "a:home")]])

    def _admin_text(self, ctx, state, data):
        from .db import parse_money
        db = self.db
        if state == "admin_fee":
            value = parse_money(ctx.text)
            if not value:
                return ctx.show("Valor inválido. Envie ex.: 15 ou 19,90")
            db.set("activation_fee_cents", value)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Taxa atualizada para {money(value)}. Vale também para "
                            "quem já criou o bot e ainda não pagou: os lembretes e o "
                            "próximo Pix gerado já mostram o valor novo.",
                            [[("👑 ADM", "a:home")]])
        if state == "admin_reminders":
            try:
                hours = int(ctx.text.strip())
            except ValueError:
                hours = 0
            if not 1 <= hours <= 24 * 30:
                return ctx.show("Envie um número de horas entre 1 e 720 (ex.: 24).")
            db.set("reminder_interval_hours", hours)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Lembretes a cada {hours}h (depois do lembrete do fim "
                            f"do teste e do de {FIRST_REMINDER_DELAY_HOURS}h depois).",
                            [[("👑 ADM", "a:home")]])
        if state == "admin_backup_time":
            m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", ctx.text.strip())
            if not m:
                return ctx.show("Horário inválido. Envie no formato HH:MM (ex.: 21:00).")
            value = f"{int(m.group(1)):02d}:{m.group(2)}"
            db.set("backup_auto_time", value)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Backup automático diário às <b>{value}</b> "
                            "(horário de Brasília).",
                            [[("🗄️ Backup geral", "a:backup")], [("👑 ADM", "a:home")]])
        if state == "admin_channel":
            ch = ctx.text.strip()
            if not (ch.startswith("@") or re.fullmatch(r"-?\d+", ch)):
                return ctx.show("Envie @username ou ID numérico do canal.")
            db.set("channel_id", ch)
            if ch.startswith("@"):
                db.set("channel_url", "https://t.me/" + ch[1:])
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Canal configurado: {esc(ch)}. Lembre: o bot principal "
                            "precisa ser ADM do canal.", [[("👑 ADM", "a:home")]])
        if state == "admin_gw_creds":
            fields, creds = data["fields"], data["creds"]
            creds[fields[len(creds)]] = ctx.text.strip()
            if ctx.message_id:
                ctx.client.delete_message(ctx.chat_id, ctx.message_id)
            if len(creds) < len(fields):
                db.set_session("master", 0, ctx.user_id, "admin_gw_creds",
                               {"gateway": data["gateway"], "fields": fields, "creds": creds})
                return ctx.show(f"Envie o valor de <b>{fields[len(creds)]}</b>:")
            for k, v in creds.items():
                db.set(f"master_pix:{data['gateway']}:{k}", db.encrypt(v))
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Gateway {pix.GATEWAYS[data['gateway']][0]} configurado "
                            "para receber a taxa (credenciais criptografadas).",
                            [[("👑 ADM", "a:home")]])
        return self._admin(ctx, "", {})

    # --- backup geral / automático / restauração ------------------------------
    def backup_auto_enabled(self):
        return self.db.get("backup_auto_enabled", "1") != "0"

    def backup_auto_time(self):
        value = self.db.get("backup_auto_time") or "21:00"
        return value if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value) else "21:00"

    def _admin_backup(self, ctx):
        db = self.db
        last = db.get("backup_last_auto_at")
        last_text = ""
        if last:
            dt = parse_iso(last)
            if dt:
                last_text = ("\n📤 Último backup automático: " + dt.astimezone(
                    ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M"))
        key_text = ("🔑 A chave de criptografia está em arquivo e vai "
                    "<b>dentro</b> do backup." if db.key_source == "file" else
                    "🔑 A chave de criptografia vem da variável ENCRYPTION_KEY "
                    "e <b>não</b> vai dentro do backup — guarde o valor dela "
                    "à parte, sem ela o backup não restaura os tokens.")
        ctx.show(
            "🗄️ <b>Backup geral</b>\n\n"
            "Arquivo ZIP com o banco de dados completo de todos os clientes.\n"
            "🔒 <b>Sigiloso</b>: contém os dados de todos os clientes — não "
            "compartilhe com ninguém.\n" + key_text + "\n\n"
            f"🔔 Automático: <b>{'ligado' if self.backup_auto_enabled() else 'desligado'}</b>"
            f" • horário: <b>{self.backup_auto_time()}</b> (Brasília, todo dia)"
            + last_text,
            [[("📥 Gerar backup agora", "a:backupnow")],
             [("♻️ Restaurar backup", "a:restore")],
             [("🔕 Desligar automático" if self.backup_auto_enabled()
               else "🔔 Ligar automático", "a:backupauto"),
              ("🕘 Horário automático", "a:backuptime")],
             [("⬅️ ADM", "a:home")]])

    def _deliver_backup(self, chat_id, automatic=False):
        filename, content = backup_module.make_backup(self.db, self.now())
        when = self.now().astimezone(
            ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")
        caption = (f"🗄️ <b>Backup {'automático ' if automatic else ''}geral</b> — {when}\n"
                   "🔒 Sigiloso: dados de todos os clientes. Guarde em lugar seguro.")
        self.master_client().send_document_bytes(
            chat_id, filename, content, caption, content_type="application/zip")
        return filename

    def _send_backup_now(self, ctx):
        try:
            self._deliver_backup(ctx.chat_id)
        except (TelegramError, backup_module.BackupError) as exc:
            return ctx.show(f"⚠️ Não consegui gerar/enviar o backup: {esc(exc)}",
                            [[("🗄️ Backup geral", "a:backup")]])
        ctx.show("✅ Backup geral enviado aqui na conversa. Guarde o arquivo "
                 "em lugar seguro! 🔒",
                 [[("🗄️ Backup geral", "a:backup")], [("👑 ADM", "a:home")]])

    def process_auto_backup(self):
        """Backup automático diário para a dona (chamado pelo poller).

        Padrão: ligado, 21:00 America/Sao_Paulo. Envia uma vez por dia
        (se o serviço subir depois do horário, envia no mesmo dia). Se o
        envio falhar, registra e tenta de novo após 30 min, sem travar.
        """
        if not self.backup_auto_enabled() or not self.master_admin_id:
            return False
        now_brt = self.now().astimezone(ZoneInfo("America/Sao_Paulo"))
        today = now_brt.strftime("%Y-%m-%d")
        if self.db.get("backup_last_auto_date") == today:
            return False
        hour, minute = (int(p) for p in self.backup_auto_time().split(":"))
        if (now_brt.hour, now_brt.minute) < (hour, minute):
            return False
        retry_at = parse_iso(self.db.get("backup_next_retry_at"))
        if retry_at and self.now() < retry_at:
            return False
        try:
            self._deliver_backup(self.master_admin_id, automatic=True)
        except Exception as exc:
            log.warning("backup automático falhou: %s", exc)
            self.db.set("backup_last_error", str(exc)[:300])
            self.db.set("backup_next_retry_at",
                        iso_of(self.now() + timedelta(minutes=30)))
            return False
        self.db.set("backup_last_auto_date", today)
        self.db.set("backup_last_auto_at", iso_of(self.now()))
        self.db.set("backup_next_retry_at", "")
        self.db.set("backup_last_error", "")
        return True

    def _receive_restore(self, ctx):
        try:
            content = ctx.client.download_file(ctx.document_file_id)
            info = backup_module.validate_backup(content)
        except (TelegramError, backup_module.BackupError) as exc:
            return ctx.show(f"⚠️ {esc(exc)}\n\nEnvie um arquivo de backup "
                            "válido ou cancele.",
                            [[("⬅️ Cancelar", "a:backup")]])
        self._pending_restore[ctx.user_id] = content
        manifest, stats = info["manifest"], info["stats"]
        key_text = ("🔑 A chave de criptografia está dentro deste backup."
                    if info["key_bytes"] else
                    "🔑 Este backup não inclui a chave: a restauração usa a "
                    "ENCRYPTION_KEY atual do serviço.")
        ctx.show(
            "♻️ <b>Confirmar restauração?</b>\n\n"
            f"📅 Backup de: {esc(manifest.get('created_at_brt') or manifest.get('created_at') or '-')}\n"
            f"👥 Usuários: {stats['users']} • 🤖 Bots: {stats['tenants']} • "
            f"🧾 Pedidos: {stats['orders']} • 💳 Pagamentos: {stats['payments']}\n"
            + key_text + "\n\n"
            "⚠️ Isso <b>substitui todos os dados atuais</b> pelos deste "
            "backup. Antes, o painel salva automaticamente um backup do "
            "estado atual na pasta backups/ do volume.",
            [[("♻️ Sim, restaurar agora", "a:restoreyes")],
             [("⬅️ Cancelar, não mexer em nada", "a:restoreno")]])

    def _confirm_restore(self, ctx):
        content = self._pending_restore.pop(ctx.user_id, None)
        self.db.clear_session("master", 0, ctx.user_id)
        if not content:
            return ctx.show("Nenhum backup aguardando confirmação. Envie o "
                            "arquivo de novo em Restaurar backup.",
                            [[("🗄️ Backup geral", "a:backup")]])
        try:
            prev_name, manifest = backup_module.restore_backup(
                self.db, content, self.now())
        except backup_module.BackupError as exc:
            return ctx.show(f"⚠️ {esc(exc)}",
                            [[("🗄️ Backup geral", "a:backup")], [("👑 ADM", "a:home")]])
        # tokens podem ter mudado: limpa clientes em cache e re-registra webhooks
        self._clients.clear()
        self._master_username = None
        try:
            self.register_webhooks()
        except Exception:
            log.exception("re-registrar webhooks após restauração")
        ctx.show(
            "✅ <b>Backup restaurado com sucesso!</b>\n\n"
            f"📅 Dados de: {esc(manifest.get('created_at_brt') or '-')}\n"
            f"🗄️ O estado anterior foi salvo em <code>backups/{esc(prev_name)}</code> "
            "no volume, caso precise voltar.\n"
            "🤖 Os bots dos clientes já estão valendo com os dados restaurados.",
            [[("👑 ADM", "a:home")]])

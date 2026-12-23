"""Bot principal (painel da dona): canal obrigatório, wizard, taxa, ADM."""
import logging
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import backup as backup_module
from . import pix
from .catalog import BOT_TYPES, MODULES, modules_label, seed_catalog
from .common import (PAGE_SIZE, esc, iso_of, money, new_ref, now_iso,
                     page_window, pagination_rows, parse_iso, parse_page,
                     qr_png)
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

    def processing_fee_cents(self):
        """Taxa de processamento somada só no Pix da ativação (padrão
        R$ 1,60 = R$ 0,80 receber + R$ 0,80 sacar), para a dona receber
        a taxa líquida. Editável/zerável no ADM; só aparece na tela do
        Pix gerado, nunca antes."""
        raw = self.db.get("processing_fee_cents")
        if raw is None or raw == "":
            return 160
        try:
            return max(0, int(raw))
        except ValueError:
            return 160

    def channel(self):
        return self.db.get("channel_id") or self.channel_id

    def channel_url(self):
        url = self.db.get("channel_url") or self.channel_url_env
        ch = self.channel()
        if not url and ch.startswith("@"):
            url = "https://t.me/" + ch[1:]
        return url

    def trial_minutes(self):
        """Duração do teste grátis (min), ajustável no ADM da dona."""
        try:
            return min(60 * 24 * 7, max(1, int(
                self.db.get("trial_minutes") or TRIAL_MINUTES)))
        except ValueError:
            return TRIAL_MINUTES

    def trial_label(self):
        minutes = self.trial_minutes()
        if minutes % 60 == 0:
            hours = minutes // 60
            return f"{hours} hora" + ("s" if hours > 1 else "")
        return f"{minutes} minutos"

    def reminder_interval_hours(self):
        try:
            return max(1, int(self.db.get("reminder_interval_hours")
                              or DEFAULT_REMINDER_INTERVAL_HOURS))
        except ValueError:
            return DEFAULT_REMINDER_INTERVAL_HOURS

    @staticmethod
    def fmt_brt(dt):
        return dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M")

    def fmt_date_brt(self, iso):
        dt = parse_iso(iso)
        if not dt:
            return "-"
        return dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime(
            "%d/%m/%Y às %H:%M")

    def trial_remaining_label(self, tenant):
        expires = self.trial_expires_at(tenant)
        if not expires:
            return ""
        seconds = int((expires - self.now()).total_seconds())
        if seconds <= 0:
            return "vencido"
        if seconds < 3600:
            return f"faltam {max(1, seconds // 60)} min"
        hours, minutes = seconds // 3600, (seconds % 3600) // 60
        if hours < 48:
            return f"faltam {hours}h{minutes:02d}min"
        return f"faltam {hours // 24} dia(s)"

    def tenant_status_label(self, tenant):
        """Status óbvio para a dona: teste x travado x pago x grátis."""
        status = tenant["status"]
        kind = tenant["activation_kind"] or ""
        if status == "pending_payment":
            if self.in_trial(tenant):
                return (f"🎁 EM TESTE GRÁTIS até "
                        f"{self.fmt_brt(self.trial_expires_at(tenant))} "
                        f"({self.trial_remaining_label(tenant)}) — ainda NÃO pagou")
            return "🔒 TRAVADO — teste acabou, aguardando pagamento da taxa"
        if status == "active":
            if kind == "paid":
                return "💎 PAGO — ativo permanente (taxa paga)"
            if kind == "manual_paid":
                return "💎 PAGO — ativo permanente (marcado como pago no ADM)"
            if kind == "free":
                return "🎁 GRÁTIS — ativo permanente (cortesia do ADM, não pagou)"
            return ("✅ Ativo permanente (ativação antiga, origem não "
                    "registrada — corrija em Editar plano)")
        if status == "suspended":
            origin = self.db.tget(tenant["id"], "suspended_from")
            if origin.startswith("ban:"):
                return "⏸️ Suspenso pelo banimento do dono"
            if origin == "pending_payment":
                return "⏸️ Suspenso (estava em teste/aguardando pagamento)"
            return "⏸️ Suspenso (estava ativo)"
        return STATUS_LABEL.get(status, status)

    def tenant_short_status(self, tenant):
        status = tenant["status"]
        kind = tenant["activation_kind"] or ""
        if status == "pending_payment":
            return "🎁 teste" if self.in_trial(tenant) else "🔒 travado"
        if status == "active":
            return {"paid": "💎 pago", "manual_paid": "💎 pago (ADM)",
                    "free": "🎁 grátis"}.get(kind, "✅ ativo")
        return {"suspended": "⏸️ suspenso", "revoked": "🚫 revogado",
                "deleted": "🗑️ excluído"}.get(status, status)

    # --- entrada ----------------------------------------------------------
    def handle_master(self, ctx):
        db = self.db
        db.touch_user(ctx.user_id, ctx.username, ctx.first_name)
        if ctx.callback_id:
            ctx.client.answer_callback(ctx.callback_id)
        user = db.user(ctx.user_id)
        is_admin = ctx.user_id == self.master_admin_id
        if is_admin:
            # /admin só aparece no menu da dona (escopo de chat dela)
            self.ensure_owner_commands("master", ctx.client,
                                       self.master_admin_id,
                                       "Menu principal", "ADM do painel")
        if user and user["banned"] and not is_admin:
            ctx.show("🚫 Seu acesso a este painel foi banido. Fale com o suporte.")
            return
        if not is_admin and ctx.chat_id != ctx.user_id:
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
        if text.split()[0].split("@")[0].lower() == "/configurar_backup" if text else False:
            if not is_admin:
                return ctx.show("Não entendi esse comando. 😊", [[("🏠 Menu principal", "m:home")]])
            if ctx.chat_id == ctx.user_id:
                return ctx.show(
                    "🗄️ <b>Configurar grupo privado de backup</b>\n\n"
                    "1️⃣ Crie um <b>grupo privado</b> só com você.\n"
                    "2️⃣ Adicione este bot principal como membro/ADM.\n"
                    "3️⃣ Envie <code>/configurar_backup</code> <b>dentro desse grupo</b>.\n\n"
                    "Ou configure pelo menu /admin → 🗄️ Backup geral.",
                    [[("🗄️ Backup geral", "a:backup")]])
            if self.channel() and str(ctx.chat_id) == str(self.channel()):
                return ctx.show(
                    "🚫 Por segurança, o <b>canal público</b> não pode receber backups sigilosos.\n"
                    "Use um <b>grupo privado</b> exclusivo (só você e o bot).")
            db.set("backup_group_id", str(ctx.chat_id))
            ctx.show(
                "✅ <b>Grupo privado de backup configurado!</b>\n\n"
                f"ID deste grupo: <code>{ctx.chat_id}</code>\n"
                "Os backups automáticos (<b>de 3 em 3h</b>, Brasília, reiniciando à meia-noite) "
                "serão enviados <b>somente aqui</b> — sem lotar seu privado. 🔒")
            try:
                self.master_client().send_message(
                    self.master_admin_id,
                    f"✅ Grupo privado de backup configurado: <code>{ctx.chat_id}</code>.\n"
                    "Os backups automáticos agora vão direto para esse grupo!",
                    kb([[("🗄️ Abrir Backup geral", "a:backup")]]))
            except TelegramError:
                pass
            return
        if not is_admin and (text.startswith("/admin") or cb.startswith("a:")):
            # comando/botão administrativo não existe para o público
            return ctx.show("Não entendi esse comando. 😊\n\n"
                            "Toque em uma das opções do menu para continuar.",
                            [[("🏠 Menu principal", "m:home")]])
        if cb == "m:home" or text.startswith("/start"):
            db.clear_session("master", 0, ctx.user_id)
            return self._master_home(ctx)
        if cb == "m:create":
            return self._choose_type(ctx)
        if cb.startswith("m:type:"):
            return self._wizard_instructions(ctx, cb.split(":")[2])
        if cb == "m:mybots" or cb.startswith("m:mybots:"):
            return self._my_bots(ctx, parse_page(cb.split(":"), 2))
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
            return ctx.show(
                "🖼️ <b>Passo 4 de 6 — Imagem do bot</b>\n\n"
                "Envie agora a imagem do seu bot, como foto aqui nesta conversa.\n\n"
                "Ela aparece na tela de boas-vindas que seus clientes veem ao "
                "abrir o bot.\n\n"
                "💡 Dica: use a logo da sua loja, bem nítida.")
        if cb == "m:img:no":
            return self._ask_support(ctx, data)
        if cb == "m:sup:yes":
            db.set_session("master", 0, ctx.user_id, "await_support", data)
            return ctx.show(
                "💬 <b>Passo 5 de 6 — Suporte</b>\n\n"
                "Envie o seu @username de suporte.\n\n"
                "Exemplo: <code>@minhaloja</code>\n\n"
                "Ainda não tem username? É rapidinho:\n\n"
                "1️⃣ Abra as <b>Configurações</b> do Telegram.\n\n"
                "2️⃣ Toque em <b>Editar perfil</b>.\n\n"
                "3️⃣ Em <b>Nome de usuário</b>, crie o seu e salve.\n\n"
                "4️⃣ Volte aqui e envie o @username criado.")
        if cb == "m:sup:no":
            return self._finish_wizard(ctx, data)
        if is_admin and (cb.startswith("a:") or text.startswith("/admin")):
            return self._admin(ctx, state, data)
        if is_admin and state in ("admin_emoji_bulk", "admin_emoji_one") and ctx.sticker:
            return self._master_emoji_input(ctx, state, data)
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
        ctx.show("📣 <b>Verificação obrigatória</b>\n\n"
                 "Para usar este painel, você precisa estar no nosso canal de "
                 "notificações.\n\n"
                 "É lá que avisamos novidades e confirmações importantes.\n\n"
                 "1️⃣ Toque em <b>Entrar no canal</b>.\n\n"
                 "2️⃣ Entre no canal.\n\n"
                 "3️⃣ Volte aqui e toque em <b>Já entrei, verificar</b>.", rows)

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
            self.send_master_decorated(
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
        # ADM não aparece no /start nem para a dona: só /admin ou Menu lateral
        rows = [[("🤖 Criar meu bot", "m:create")], [("📂 Meus bots", "m:mybots")]]
        ctx.show(
            "🦁 <b>Painel de Bots</b>\n\n"
            "Bem-vindo(a)! Aqui você cria o seu próprio bot de vendas no "
            "Telegram em minutos.\n\n"
            "Sem servidor, sem código e sem complicação: a gente cuida de "
            "toda a parte técnica para você.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "<b>Como funciona</b>\n\n"
            "1️⃣ Você escolhe o tipo do bot: loja, recargas, gigas, eSIM ou "
            "tudo junto.\n\n"
            "2️⃣ Cria o bot no @BotFather seguindo o passo a passo daqui.\n\n"
            "3️⃣ Cola o token aqui e o seu bot já entra no ar.\n\n"
            f"🎁 Você ganha <b>{self.trial_label()} de teste grátis</b> com "
            "acesso total: pode vender, personalizar e configurar tudo.\n\n"
            f"💰 Gostou? A ativação é uma <b>taxa única de {fee}</b>.\n\n"
            "Pagou uma vez, é <b>permanente</b>: sem mensalidade e nunca "
            "mais paga.\n\n"
            "🤖 E pode criar quantos bots quiser — cada um paga a sua taxa.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "Escolha uma opção para começar:", rows)

    # --- wizard -----------------------------------------------------------
    def _choose_type(self, ctx):
        rows = [[(label, f"m:type:{key}")] for key, (_, label) in BOT_TYPES.items()]
        rows.append([("⬅️ Voltar", "m:home")])
        ctx.show(
            "🤖 <b>Passo 1 de 6 — Qual tipo de bot você quer?</b>\n\n"
            "Escolha o tipo que combina com o que você vende:\n\n"
            "🛍️ <b>Bot Store</b>\n"
            "Para vender telas, streaming, assinaturas e qualquer produto "
            "com estoque.\n"
            "A entrega pode ser automática ou manual.\n\n"
            "📱 <b>Bot de Recargas</b>\n"
            "Para vender crédito de celular Vivo, Claro e Tim.\n"
            "Não precisa de estoque: o cliente informa o número.\n\n"
            "🌐 <b>Bot de Gigas</b>\n"
            "Para vender pacotes de internet Vivo, Claro e Tim.\n\n"
            "📲 <b>Bot eSIM</b>\n"
            "Para vender eSIM (chip virtual) Vivo, Claro e Tim.\n"
            "O cliente ativa escaneando um QR Code ou digitando o "
            "código, sem chip físico.\n"
            "Você personaliza o nome e o valor de cada opção e "
            "abastece o estoque com QR Codes ou códigos.\n\n"
            "🔥 <b>Trio</b>\n"
            "Recargas + Gigas + eSIM, os três juntos no mesmo bot.\n\n"
            "👑 <b>Completo</b>\n"
            "Todos os módulos juntos: Store + Recargas + Gigas + eSIM.\n\n"
            "Toque em uma opção para continuar:", rows)

    def _wizard_instructions(self, ctx, type_key):
        if type_key not in BOT_TYPES:
            return self._choose_type(ctx)
        modules, label = BOT_TYPES[type_key]
        self.db.set_session("master", 0, ctx.user_id, "await_token",
                            {"type": type_key, "modules": modules})
        ctx.show(
            f"{label}\n\n"
            "<b>Passo 2 de 6 — Criar o seu bot no BotFather</b>\n\n"
            "Agora você vai criar o bot no Telegram. É grátis e leva menos "
            "de 1 minuto:\n\n"
            "1️⃣ Abra o <b>@BotFather</b> no Telegram.\n"
            "Ele é o bot oficial do Telegram para criar bots.\n\n"
            "2️⃣ Envie o comando <b>/newbot</b> para ele.\n\n"
            "3️⃣ Ele vai pedir o <b>nome do negócio</b>.\n"
            "É o nome que aparece para os clientes.\n"
            "Exemplo: <code>Minha Loja Store</code>\n\n"
            "4️⃣ Depois ele pede o <b>nome de usuário</b> do bot.\n"
            "Precisa terminar com a palavra <b>bot</b>.\n"
            "Exemplos: <code>MinhaLojaBot</code> ou <code>minha_loja_bot</code>\n\n"
            "5️⃣ O BotFather responde com o <b>token</b> do bot.\n"
            "É um código comprido, com números, dois-pontos e letras.\n\n"
            "6️⃣ Copie esse token e <b>cole aqui nesta conversa</b>.\n\n"
            "━━━━━━━━━━━━━━━\n\n"
            "🔐 <b>Segurança:</b> o token é a chave do seu bot.\n\n"
            "Aqui ele fica criptografado, e a sua mensagem com o token é "
            "apagada na hora.\n\n"
            "Nunca envie o token para outras pessoas.",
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
            return ctx.show(
                f"✅ Nome definido: <b>{esc(name)}</b>\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                "🖼️ <b>Passo 4 de 6 — Imagem do bot</b>\n\n"
                "Quer enviar uma imagem para o seu bot?\n\n"
                "Ela aparece na tela de boas-vindas que seus clientes veem "
                "ao abrir o bot — ótimo para colocar a logo da sua loja.\n\n"
                "Se não quiser agora, é só continuar.",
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
        trial_expires = now if gave_up_before else now + timedelta(minutes=self.trial_minutes())
        tenant_id = db.create_tenant(ctx.user_id, me["id"], me.get("username") or "",
                                     data["modules"], token,
                                     trial_expires_at=iso_of(trial_expires),
                                     created_at=iso_of(now))
        seed_catalog(db, tenant_id, data["modules"])
        data["tenant_id"] = tenant_id
        db.set_session("master", 0, ctx.user_id, "await_sales_name", data)
        self.register_tenant_webhook(db.tenant(tenant_id))
        self._notify_bot_created(db.tenant(tenant_id))
        trial_text = (f"🎁 Seu <b>teste grátis de {self.trial_label()}</b> já "
                      f"começou e vai até às <b>{self.fmt_brt(trial_expires)}</b>.\n\n"
                      "Você já tem acesso total ao bot: pode vender e "
                      "personalizar tudo.\n\n"
                      "Termine esta configuração rapidinho para aproveitar "
                      "cada minuto!\n\n" if not gave_up_before else
                      "🔒 Este bot já usou o teste grátis antes.\n\n"
                      "Ele fica travado até pagar a taxa única permanente.\n\n")
        ctx.show(f"✅ Bot <b>@{esc(me.get('username'))}</b> conectado!\n\n"
                 + trial_text +
                 "━━━━━━━━━━━━━━━\n\n"
                 "✏️ <b>Passo 3 de 6 — Nome de vendas</b>\n\n"
                 "Qual nome você quer colocar no seu bot de vendas?\n\n"
                 "É o nome que os seus clientes vão ver ao abrir o bot.\n\n"
                 "Exemplo: <code>Minha Loja Store</code>")

    def _ask_support(self, ctx, data):
        if data.get("image"):
            self.db.x("UPDATE tenants SET welcome_image=? WHERE id=?",
                      (data["image"], data["tenant_id"]))
        self.db.set_session("master", 0, ctx.user_id, "await_support_choice", data)
        ctx.show("💬 <b>Passo 5 de 6 — Suporte</b>\n\n"
                 "Quer informar um @username de suporte?\n\n"
                 "É para onde os seus clientes são direcionados quando "
                 "tocam em <b>Suporte</b> no seu bot.\n\n"
                 "Assim eles falam direto com você quando precisam de ajuda.\n\n"
                 "Se não quiser agora, pode adicionar depois no painel do "
                 "seu bot.",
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
                f"(faltam ~{remaining} min).\n\n"
                "Abra o seu bot e aproveite: veja a loja como o cliente vê, "
                "personalize tudo e venda à vontade. Acesso total!\n\n"
                f"⏰ Quando o teste acabar, o bot <b>trava por completo</b> "
                f"até você pagar a taxa única de <b>{fee}</b>.\n\n"
                "É pagamento <b>único e permanente</b>: pagou, nunca mais "
                "paga e o bot fica online para sempre.")
        else:
            status_text = (
                "🔒 O teste grátis já acabou e o bot está <b>travado</b>.\n\n"
                f"Pague a taxa única de <b>{fee}</b> para liberar tudo.\n\n"
                "É pagamento <b>único e permanente</b>: nunca mais paga e o "
                "bot fica online para sempre.")
        ctx.show(
            "🎉 <b>Passo 6 de 6 — Seu bot foi criado!</b>\n\n"
            f"🤖 <b>@{esc(tenant['username'])}</b>\n\n"
            f"Tipo: {esc(modules_label(tenant['modules'].split(',')))}\n\n"
            f"🔗 https://t.me/{esc(tenant['username'])}\n\n"
            "━━━━━━━━━━━━━━━\n\n" + status_text,
            [[(f"💳 Pagar {fee} e ativar para sempre", f"m:pay:{tenant['id']}")],
             [(f"🔗 Abrir @{tenant['username']}", f"url:https://t.me/{tenant['username']}")],
             [("📂 Meus bots", "m:mybots")]])

    def _my_bots(self, ctx, page=1):
        total = self.db.one(
            "SELECT COUNT(*) c FROM tenants WHERE owner_id=?",
            (ctx.user_id,))["c"]
        if not total:
            return ctx.show("📂 <b>Meus bots</b>\n\n"
                            "Você ainda não tem nenhum bot.\n\n"
                            "Toque em <b>Criar meu bot</b> para começar!",
                            [[("🤖 Criar meu bot", "m:create")],
                             [("⬅️ Voltar", "m:home")]])
        page, pages, offset = page_window(total, page)
        tenants = self.db.q(
            "SELECT * FROM tenants WHERE owner_id=? ORDER BY id LIMIT ? OFFSET ?",
            (ctx.user_id, PAGE_SIZE, offset))
        lines, rows = ["📂 <b>Meus bots</b>"], []
        for t in tenants:
            created = (t["created_at"] or "")[:10]
            lines.append(
                f"🤖 <b>@{esc(t['username'])}</b> — {esc(t['sales_name'] or '-')}\n\n"
                f"Tipo: {esc(modules_label(t['modules'].split(',')))}\n\n"
                f"Status: {self.tenant_status_label(t)}\n\n"
                f"Criado em: {created}")
            if t["status"] == "pending_payment":
                rows.append([(f"💳 Pagar {money(self.fee_cents())} e ativar @{t['username']}",
                              f"m:pay:{t['id']}")])
                rows.append([(f"🗑️ Desistir de @{t['username']}", f"m:giveup:{t['id']}")])
            if t["status"] != "deleted":
                rows.append([(f"🔗 Abrir @{t['username']}",
                              f"url:https://t.me/{t['username']}")])
        rows += pagination_rows(page, pages, "m:mybots")
        rows.append([("🤖 Criar outro bot", "m:create")])
        rows.append([("⬅️ Voltar", "m:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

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
            ctx.show("💳 <b>Pagamento da taxa única</b>\n\n"
                     "Para gerar o Pix, envie o seu <b>nome completo e CPF</b> "
                     "neste formato:\n\n"
                     "<code>Maria Silva;12345678901</code>\n\n"
                     "É só copiar o exemplo e trocar pelos seus dados.")
        else:
            ctx.show("💳 <b>Pagamento da taxa única</b>\n\n"
                     "Para gerar o Pix, envie o seu <b>e-mail</b>:")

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
        fee = self.fee_cents()
        processing = self.processing_fee_cents()
        amount = fee + processing
        desc = f"Ativacao de bot @{tenant['username']}"
        try:
            external, copy_paste = self.pix_create(
                gateway, self.master_creds(gateway), ref, amount, desc,
                payer_name=name, payer_doc=doc, payer_email=email,
                webhook_url=self.pix_webhook_url(0))
        except pix.PixError as exc:
            return ctx.show(f"⚠️ {esc(exc)} Tente novamente em instantes.")
        cur = db.x("INSERT INTO payments(tenant_id,target_tenant_id,user_id,purpose,ref,"
                   "gateway,external_id,amount,processing_fee,status,copy_paste,created_at) "
                   "VALUES(0,?,?, 'activation',?,?,?,?,?, 'pending',?,?)",
                   (tenant["id"], ctx.user_id, ref, gateway, external, amount,
                    processing, copy_paste, now_iso()))
        payment_id = cur.lastrowid
        db.clear_session("master", 0, ctx.user_id)
        png = qr_png(copy_paste)
        if png:
            try:
                ctx.client.send_photo_bytes(ctx.chat_id, png, "📷 QR Code do Pix")
            except TelegramError:
                pass
        breakdown = (f"Ativação: <b>{money(fee)}</b>\n\n"
                     f"Taxa de processamento do Pix: <b>{money(processing)}</b>\n\n"
                     f"Total: <b>{money(amount)}</b>\n\n"
                     if processing else "")
        ctx.send(f"💳 <b>Pix de {money(amount)}</b>\n\n"
                 f"Ativação permanente do bot @{esc(tenant['username'])}.\n\n"
                 + breakdown +
                 "✅ É pagamento <b>único e permanente</b>.\n\n"
                 "Pagou uma vez, nunca mais paga: sem mensalidade.\n\n"
                 "Seu bot já está online e libera na hora da confirmação.\n\n"
                 "━━━━━━━━━━━━━━━\n\n"
                 "<b>Pix copia e cola:</b>\n\n<code>" + esc(copy_paste) + "</code>\n\n"
                 "Depois de pagar, toque em <b>Já paguei, verificar</b>.\n\n"
                 "A confirmação também é automática.",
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
    def activate_tenant(self, tenant_id, notify=True, channel_post=True,
                        kind="paid"):
        """Ativa (idempotente). Retorna True se ativou agora.

        channel_post só é True em pagamento real da taxa: ativação manual
        gratuita (cortesia) NÃO posta no canal. kind registra a origem:
        'paid' (Pix), 'free' (cortesia) ou 'manual_paid' (marcado no ADM).
        Bot suspenso que estava aguardando pagamento também ativa (a dona
        suspendeu durante o teste e a pessoa pagou depois).
        """
        db = self.db
        cur = db.x("UPDATE tenants SET status='active', activated_at=?, "
                   "next_reminder_at=NULL, activation_kind=? "
                   "WHERE id=? AND status='pending_payment'",
                   (now_iso(), kind, tenant_id))
        if cur.rowcount != 1:
            t = db.tenant(tenant_id)
            if t and t["status"] == "suspended" and db.tget(
                    tenant_id, "suspended_from") in ("pending_payment",
                                                     "ban:pending_payment"):
                cur = db.x("UPDATE tenants SET status='active', "
                           "activated_at=?, next_reminder_at=NULL, "
                           "activation_kind=? WHERE id=? AND status='suspended'",
                           (now_iso(), kind, tenant_id))
                if cur.rowcount == 1:
                    db.tset(tenant_id, "suspended_from", "")
                else:
                    return False
            else:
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
        # notificação 2/2 no canal principal (só contratação com taxa paga, mesmo #Pedido)
        if channel_post and self.channel():
            from .notifications24h import _fmt_sp_datetime, format_bot_paid_text
            order_num = self.master_order_number_for_tenant(tenant["id"])
            when = _fmt_sp_datetime(self.now())
            self._post_master_channel(
                format_bot_paid_text(order_num, label, self.fee_cents(), when))

    # --- ADM da dona ----------------------------------------------------------
    def _admin(self, ctx, state, data):
        db, cb = self.db, ctx.callback
        if cb in ("a:home", "") or ctx.text.startswith("/admin"):
            db.clear_session("master", 0, ctx.user_id)
            stats = self._stats()
            return ctx.show(
                "👑 <b>ADM do painel</b>\n\n"
                f"👥 Usuários: <b>{stats['users']}</b>\n\n"
                f"💎 Clientes: <b>{stats['clients']}</b>\n\n"
                f"🚫 Banidos: <b>{stats['banned']}</b>\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"🤖 Bots ativos: <b>{stats['active']}</b> "
                f"(💎 pagos: {stats['paid_bots']} • 🎁 grátis: {stats['free_bots']})\n\n"
                f"⏸️ Bots suspensos: <b>{stats['suspended']}</b>\n\n"
                f"🎁 Em teste grátis: <b>{stats['trial']}</b>\n\n"
                f"🔒 Travados aguardando pagamento: <b>{stats['pending']}</b>\n\n"
                "━━━━━━━━━━━━━━━\n\n"
                f"💰 Arrecadado em taxas: <b>{money(stats['revenue'])}</b>\n\n"
                f"💳 Taxa atual: <b>{money(self.fee_cents())}</b> "
                f"(+ {money(self.processing_fee_cents())} de processamento no Pix "
                f"= {money(self.fee_cents() + self.processing_fee_cents())})\n\n"
                f"📣 Canal: {esc(self.channel() or 'não configurado')}\n\n"
                f"🏦 Gateway da taxa: "
                f"{esc(pix.GATEWAYS[self.master_gateway()][0] if self.master_gateway() else 'não configurado')}\n\n"
                f"🎁 Tempo de teste grátis: <b>{self.trial_label()}</b>\n\n"
                f"⏰ Lembrete de pagamento a cada {self.reminder_interval_hours()}h\n\n"
                f"🗄️ Backup automático: "
                f"{self._backup_summary_short()}\n\n"
                "Escolha uma opção:",
                [[("👥 Usuários", "a:users"), ("💎 Clientes", "a:clients")],
                 [("🚫 Banidos", "a:banned"), ("🤖 Bots", "a:bots")],
                 [("🔁 Notificações 24H (Canal)", "a:notify24h")],
                 [("💳 Editar taxa", "a:fee"), ("📣 Canal", "a:channel")],
                 [("💳 Pagamentos e gateways", "a:gateway"), ("⏰ Lembretes", "a:reminders")],
                 [("🎁 Tempo de teste", "a:trial"), ("🗄️ Backup geral", "a:backup")],
                 [("✨ Emojis animados", "a:emojis")],
                 [("⬅️ Voltar", "m:home")]])
        if cb == "a:emojis" or cb.startswith("a:emj:"):
            return self._master_emoji_route(ctx, cb)
        if cb == "a:notify24h" or cb.startswith("a:n24:"):
            return self._master_n24_route(ctx, cb)
        if cb.startswith(("a:users", "a:clients", "a:banned")):
            parts = cb.split(":")
            return self._admin_people(ctx, parts[1], parse_page(parts, 2))
        if cb == "a:bots" or cb.startswith("a:bots:"):
            return self._admin_bots(ctx, parse_page(cb.split(":"), 2))
        if cb.startswith("a:bot:"):
            return self._admin_bot_detail(ctx, int(cb.split(":")[2]))
        if cb.startswith("a:act:"):
            _, _, action, tid = cb.split(":")
            return self._admin_bot_action(ctx, action, int(tid))
        if cb.startswith("a:user:"):
            return self._admin_user_profile(ctx, int(cb.split(":")[2]))
        if cb == "a:searchuser":
            db.set_session("master", 0, ctx.user_id, "admin_search_user", {})
            return ctx.show(
                "🔎 <b>Pesquisar usuário</b>\n\n"
                "Envie o <b>ID</b> (só números) ou o <b>@username</b> da pessoa:")
        if cb.startswith("a:plan:"):
            return self._admin_plan_menu(ctx, int(cb.split(":")[2]))
        if cb.startswith("a:plando:"):
            _, _, action, tid = cb.split(":")
            return self._admin_plan_confirm(ctx, action, int(tid))
        if cb.startswith("a:planyes:"):
            _, _, action, tid = cb.split(":")
            return self._admin_plan_execute(ctx, action, int(tid))
        if cb.startswith("a:trialchoose:"):
            _, _, mode, tid = cb.split(":")
            return self._admin_trial_choose(ctx, mode, int(tid))
        if cb.startswith("a:trialdo:"):
            _, _, mode, minutes, tid = cb.split(":")
            return self._admin_trial_confirm(ctx, mode, int(minutes), int(tid))
        if cb.startswith("a:trialyes:"):
            _, _, mode, minutes, tid = cb.split(":")
            return self._admin_trial_execute(ctx, mode, int(minutes), int(tid))
        if cb.startswith("a:person:"):
            _, _, action, uid = cb.split(":")
            if action == "ban":
                return self._admin_ban_choose(ctx, int(uid))
            return self._admin_unban_confirm(ctx, int(uid))
        if cb.startswith("a:ban:"):
            _, _, scope, uid = cb.split(":")
            return self._admin_ban_confirm(ctx, scope, int(uid))
        if cb.startswith("a:banyes:"):
            _, _, scope, uid = cb.split(":")
            return self._admin_ban_execute(ctx, scope, int(uid))
        if cb.startswith("a:unbanyes:"):
            return self._admin_unban_execute(ctx, int(cb.split(":")[2]))
        if cb == "a:fee":
            return ctx.show(
                "💳 <b>Taxa de ativação</b>\n\n"
                f"Taxa que você recebe líquida: <b>{money(self.fee_cents())}</b>\n\n"
                f"Taxa de processamento somada no Pix: "
                f"<b>{money(self.processing_fee_cents())}</b>\n\n"
                f"Total cobrado no Pix: "
                f"<b>{money(self.fee_cents() + self.processing_fee_cents())}</b>\n\n"
                "Para o cliente, tudo continua sendo só a taxa: a de "
                "processamento só aparece na tela do Pix gerado.",
                [[("💳 Editar taxa", "a:feeset")],
                 [("🧾 Editar taxa de processamento", "a:procfee")],
                 [("👑 ADM", "a:home")]])
        if cb == "a:feeset":
            db.set_session("master", 0, ctx.user_id, "admin_fee", {})
            return ctx.show(f"Taxa atual: {money(self.fee_cents())}. Envie o novo valor "
                            "(ex.: 15 ou 19,90):")
        if cb == "a:procfee":
            db.set_session("master", 0, ctx.user_id, "admin_proc_fee", {})
            return ctx.show(
                f"Taxa de processamento atual: "
                f"<b>{money(self.processing_fee_cents())}</b>.\n\n"
                "É o valor somado ao Pix da ativação para você receber a "
                "taxa líquida (ex.: 0,80 pra receber + 0,80 pra sacar = "
                "1,60). Só aparece na tela do Pix gerado.\n\n"
                "Envie o novo valor (ex.: 1,60) ou <b>0</b> para não cobrar:")
        if cb == "a:channel":
            return ctx.show(
                "📣 <b>Canal de notificações</b>\n\n"
                f"Canal atual: <b>{esc(self.channel() or 'não configurado')}</b>\n\n"
                f"Link de entrada: {esc(self.channel_url() or 'não configurado')}\n\n"
                "É o canal de entrada obrigatória e onde saem os avisos de "
                "usuário novo e de bot contratado e pago.\n\n"
                "⚠️ O bot principal precisa ser <b>ADM do canal</b> (com "
                "permissão de banir, para remover quem você banir).",
                [[("📣 Trocar canal", "a:channelset")],
                 [("🔗 Definir link de entrada", "a:channelurl")],
                 [("🗑️ Remover canal", "a:channeldel")],
                 [("⬅️ ADM", "a:home")]])
        if cb == "a:channelset":
            db.set_session("master", 0, ctx.user_id, "admin_channel", {})
            return ctx.show("Envie o canal de notificações: @username ou ID numérico "
                            "(ex.: @meucanal ou -1001234567890). O bot principal precisa "
                            "ser ADM do canal.")
        if cb == "a:channelurl":
            db.set_session("master", 0, ctx.user_id, "admin_channel_url", {})
            return ctx.show("Envie o link de entrada do canal "
                            "(ex.: https://t.me/+abc123 ou https://t.me/meucanal):")
        if cb == "a:channeldel":
            return ctx.show(
                "🗑️ Remover o canal de notificações?\n\n"
                "Sem canal, ninguém precisa entrar em canal para usar o "
                "painel e os avisos param de ser postados.",
                [[("🗑️ Sim, remover canal", "a:channeldelyes")],
                 [("⬅️ Voltar", "a:channel")]])
        if cb == "a:channeldelyes":
            db.set("channel_id", "")
            db.set("channel_url", "")
            return ctx.show("✅ Canal removido.", [[("📣 Canal", "a:channel")],
                                                   [("👑 ADM", "a:home")]])
        if cb == "a:reminders":
            db.set_session("master", 0, ctx.user_id, "admin_reminders", {})
            return ctx.show(
                "⏰ <b>Lembretes de pagamento</b>\n\n"
                "Quem não paga recebe lembrete no fim do teste grátis, "
                f"{FIRST_REMINDER_DELAY_HOURS}h depois e então a cada "
                f"<b>{self.reminder_interval_hours()}h</b> (atual).\n\n"
                "Envie o novo intervalo em horas (ex.: 24):")
        if cb == "a:trial":
            return ctx.show(
                "🎁 <b>Tempo de teste grátis</b>\n\n"
                f"Atual: <b>{self.trial_label()}</b>\n\n"
                "É o tempo que cada bot novo fica liberado com acesso "
                "total antes de travar aguardando o pagamento da taxa.\n\n"
                "Vale para os <b>próximos bots criados</b> (quem já está "
                "em teste mantém o prazo dele).\n\n"
                "Escolha um tempo ou toque em digitar outro valor:",
                [[("5 minutos", "a:trialset:5"), ("10 minutos", "a:trialset:10")],
                 [("20 minutos", "a:trialset:20"), ("30 minutos", "a:trialset:30")],
                 [("1 hora", "a:trialset:60"), ("2 horas", "a:trialset:120")],
                 [("✏️ Digitar outro valor", "a:trialcustom")],
                 [("⬅️ ADM", "a:home")]])
        if cb.startswith("a:trialset:"):
            minutes = int(cb.split(":")[2])
            db.set("trial_minutes", minutes)
            return ctx.show(
                f"✅ Tempo de teste atualizado para <b>{self.trial_label()}</b>.\n\n"
                "Vale para os próximos bots criados e já aparece nos textos "
                "do bot principal.",
                [[("🎁 Tempo de teste", "a:trial")], [("👑 ADM", "a:home")]])
        if cb == "a:trialcustom":
            db.set_session("master", 0, ctx.user_id, "admin_trial", {})
            return ctx.show(
                "🎁 <b>Tempo de teste grátis</b>\n\n"
                "Envie a duração em <b>minutos</b> (ex.: 15, 45, 90):")
        if cb == "a:backup":
            return self._admin_backup(ctx)
        if cb == "a:backupnow":
            return self._send_backup_now(ctx)
        if cb == "a:backupauto":
            enabled = not self.backup_auto_enabled()
            db.set("backup_auto_enabled", "1" if enabled else "0")
            return self._admin_backup(ctx)
        if cb == "a:backupmode":
            nxt = "daily" if self.backup_auto_mode() == "3h" else "3h"
            db.set("backup_auto_mode", nxt)
            db.set("backup_next_retry_at", "")
            return self._admin_backup(ctx)
        if cb == "a:backupgroup":
            db.set_session("master", 0, ctx.user_id, "admin_backup_group", {})
            cur = self.backup_group_id()
            return ctx.show(
                "👥 <b>Grupo privado de backup</b>\n\n"
                f"Atual: <b>{esc(cur) if cur else 'não configurado (vai no seu privado)'}</b>\n\n"
                "<b>Jeito mais fácil:</b>\n"
                "1️⃣ Crie um grupo privado só com você e adicione este bot.\n"
                "2️⃣ Envie <code>/configurar_backup</code> lá dentro do grupo.\n\n"
                "<b>Ou</b> envie aqui o ID numérico negativo do grupo privado "
                "(ex.: <code>-1001234567890</code>).\n"
                "🔒 Nunca use o canal público para backups sigilosos.",
                [[("⬅️ Voltar", "a:backup")]])
        if cb == "a:backupgroupdel":
            db.set("backup_group_id", "")
            return self._admin_backup(ctx)
        if cb == "a:backupgrouptest":
            gid = self.backup_group_id()
            if not gid:
                return ctx.show(
                    "⚠️ Nenhum grupo privado de backup configurado ainda.",
                    [[("👥 Configurar grupo", "a:backupgroup")], [("⬅️ Voltar", "a:backup")]])
            if self.channel() and str(gid) == str(self.channel()):
                return ctx.show(
                    "🚫 Por segurança, o backup não pode ser enviado para o canal público.",
                    [[("⬅️ Voltar", "a:backup")]])
            try:
                self._deliver_backup(int(gid), automatic=False)
            except (TelegramError, backup_module.BackupError, ValueError) as exc:
                return ctx.show(
                    f"⚠️ Não consegui enviar no grupo <code>{esc(gid)}</code>: {esc(exc)}\n"
                    "Confira se o bot está adicionado nesse grupo privado.",
                    [[("🗄️ Backup geral", "a:backup")]])
            return ctx.show(
                f"✅ Backup de teste enviado para o grupo privado <code>{esc(gid)}</code>!",
                [[("🗄️ Backup geral", "a:backup")]])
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
        if self.handle_gateway_callback(ctx, 0, cb):
            return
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
            "paid_bots": n("SELECT COUNT(*) FROM tenants WHERE status='active' "
                           "AND activation_kind IN ('paid','manual_paid')"),
            "free_bots": n("SELECT COUNT(*) FROM tenants WHERE status='active' "
                           "AND activation_kind='free'"),
            "revenue": n("SELECT COALESCE(SUM(amount),0) FROM payments "
                         "WHERE purpose='activation' AND status='paid'"),
        }

    def _admin_people(self, ctx, tab, page=1):
        db = self.db
        if tab == "clients":
            where = ("EXISTS (SELECT 1 FROM tenants t "
                     "WHERE t.owner_id=users.tg_id AND t.status='active')")
            title = ("💎 <b>Clientes</b>\n\nTêm bot ativo (pago ou grátis — "
                     "toque na pessoa para ver qual).")
        elif tab == "banned":
            where = "banned=1"
            title = "🚫 <b>Banidos</b>"
        else:
            tab, where = "users", "1=1"
            title = "👥 <b>Usuários</b>"
        total = db.one(f"SELECT COUNT(*) c FROM users WHERE {where}")["c"]
        page, pages, offset = page_window(total, page)
        rows = db.q(f"SELECT * FROM users WHERE {where} ORDER BY tg_id "
                    "LIMIT ? OFFSET ?", (PAGE_SIZE, offset))
        lines, buttons = [title + "\n\n👆 Toque em uma pessoa para abrir o "
                           "perfil e editar o plano dela."], []
        for u in rows:
            bots = db.tenants_of(u["tg_id"])
            summary = " • ".join(
                f"{label}: {sum(1 for t in bots if self.tenant_short_status(t) == label)}"
                for label in ("💎 pago", "💎 pago (ADM)", "🎁 grátis",
                              "🎁 teste", "🔒 travado", "⏸️ suspenso")
                if any(self.tenant_short_status(t) == label for t in bots))
            lines.append(
                f"👤 <b>{esc(u['first_name'] or '-')}</b> "
                f"(@{esc(u['username'] or '-')})\n\n"
                f"ID: {u['tg_id']}\n\n"
                f"Bots: {len(bots)}" + (f" ({summary})" if summary else "")
                + ("\n\n🚫 Banido" + (" (só pessoa+canal, bots funcionando)"
                                      if (u["ban_scope"] or "") == "person"
                                      else " (pessoa + bots)") if u["banned"] else ""))
            buttons.append([(f"👤 {u['first_name'] or u['tg_id']} "
                             f"(@{u['username'] or u['tg_id']})",
                             f"a:user:{u['tg_id']}")])
        if not rows:
            lines.append("Ninguém aqui ainda.")
        buttons += pagination_rows(page, pages, f"a:{tab}")
        buttons.append([("🔎 Pesquisar usuário", "a:searchuser")])
        buttons.append([("⬅️ ADM", "a:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), buttons)

    def _channel_member_status(self, user_id):
        """(texto, dentro?) do canal obrigatório, sem quebrar se falhar."""
        ch = self.channel()
        if not ch:
            return "📣 Canal: não configurado", None
        try:
            member = self.master_client().get_chat_member(ch, user_id)
        except TelegramError:
            return ("📣 Canal: não consegui verificar (o bot principal é "
                    "ADM do canal?)"), None
        status = (member or {}).get("status") or ""
        if status in ("member", "administrator", "creator"):
            return "✅ Verificado: está no canal", True
        if status in ("kicked", "banned"):
            return "🚫 Banido do canal", False
        return "❌ Não está no canal (não verificado)", False

    def _admin_user_profile(self, ctx, user_id):
        db = self.db
        u = db.user(user_id)
        if not u:
            return ctx.show("Usuário não encontrado.",
                            [[("👥 Usuários", "a:users")], [("👑 ADM", "a:home")]])
        bots = db.tenants_of(user_id)
        channel_text, _ = self._channel_member_status(user_id)
        if u["banned"]:
            scope = u["ban_scope"] or "bots"
            ban_text = ("🚫 <b>Banido — só do bot principal e do canal</b> "
                        "(os bots dele continuam funcionando)"
                        if scope == "person" else
                        "🚫 <b>Banido — do bot principal, do canal e os "
                        "bots foram suspensos</b>")
            if u["banned_at"]:
                ban_text += f"\n\nBanido em: {self.fmt_date_brt(u['banned_at'])}"
        else:
            ban_text = "✅ Não banido"
        lines = [
            f"👤 <b>{esc(u['first_name'] or '-')}</b>\n\n"
            f"@username: @{esc(u['username'] or '-')}\n\n"
            f"ID: <code>{u['tg_id']}</code>\n\n"
            f"Cadastro: {self.fmt_date_brt(u['created_at'])}\n\n"
            f"{channel_text}\n\n"
            f"{ban_text}",
            f"🤖 <b>Bots desta pessoa: {len(bots)}</b>"
            + ("\n\nToque em um bot para editar o plano dele "
               "(dar teste, ativar grátis, marcar pago, tirar acesso…)."
               if bots else "\n\nAinda não criou nenhum bot.")]
        buttons = []
        for t in bots:
            lines.append(
                f"🤖 <b>@{esc(t['username'])}</b> — {esc(t['sales_name'] or '-')}\n\n"
                f"Tipo: {esc(modules_label(t['modules'].split(',')))}\n\n"
                f"Plano: <b>{self.tenant_status_label(t)}</b>"
                + ("\n\n🚫 Bot banido" if t["banned"] else ""))
            buttons.append([(f"⚙️ @{t['username']} — "
                             f"{self.tenant_short_status(t)}",
                             f"a:bot:{t['id']}")])
        if user_id != self.master_admin_id:
            if u["banned"]:
                buttons.append([("✅ Desbanir esta pessoa",
                                 f"a:person:unban:{user_id}")])
            else:
                buttons.append([("🚫 Banir esta pessoa",
                                 f"a:person:ban:{user_id}")])
        buttons.append([("👥 Usuários", "a:users"),
                        ("💎 Clientes", "a:clients"),
                        ("🚫 Banidos", "a:banned")])
        buttons.append([("⬅️ ADM", "a:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), buttons)

    def _admin_bots(self, ctx, page=1):
        total = self.db.one("SELECT COUNT(*) c FROM tenants")["c"]
        page, pages, offset = page_window(total, page)
        tenants = self.db.q(
            "SELECT * FROM tenants ORDER BY id DESC LIMIT ? OFFSET ?",
            (PAGE_SIZE, offset))
        lines, rows = ["🤖 <b>Bots dos clientes</b>\n\n👆 Toque em um bot "
                       "para ver e editar o plano."], []
        for t in tenants:
            lines.append(
                f"🤖 <b>#{t['id']} @{esc(t['username'])}</b>\n\n"
                f"Dono: {t['owner_id']}\n\n"
                f"Plano: {self.tenant_status_label(t)}"
                + ("\n\n🚫 Banido" if t["banned"] else ""))
            rows.append([(f"⚙️ #{t['id']} @{t['username']} — "
                          f"{self.tenant_short_status(t)}", f"a:bot:{t['id']}")])
        if not tenants:
            lines.append("Nenhum bot criado ainda.")
        rows += pagination_rows(page, pages, "a:bots")
        rows.append([("⬅️ ADM", "a:home")])
        ctx.show("\n\n━━━━━━━━━━━━━━━\n\n".join(lines), rows)

    def _admin_bot_detail(self, ctx, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        owner = self.db.user(t["owner_id"])
        owner_label = (f"{esc(owner['first_name'] or '-')} "
                       f"(@{esc(owner['username'] or '-')})" if owner else "-")
        rows = [[("✏️ Editar plano deste bot", f"a:plan:{t['id']}")],
                [("👤 Perfil do dono", f"a:user:{t['owner_id']}")],
                [("🚫 Banir bot" if not t["banned"] else "✅ Desbanir bot",
                  f"a:plando:{'unbanbot' if t['banned'] else 'banbot'}:{t['id']}")],
                [("⬅️ Bots", "a:bots"), ("👑 ADM", "a:home")]]
        extra = ""
        if t["status"] == "pending_payment" and t["trial_expires_at"]:
            extra = (f"\n\n🎁 Teste grátis até: "
                     f"{self.fmt_date_brt(t['trial_expires_at'])}"
                     + (f"\n\n⏰ Próximo lembrete de pagamento: "
                        f"{self.fmt_date_brt(t['next_reminder_at'])}"
                        if t["next_reminder_at"] else ""))
        if t["activated_at"]:
            extra += f"\n\n💎 Ativado em: {self.fmt_date_brt(t['activated_at'])}"
        ctx.show(f"🤖 <b>@{esc(t['username'])}</b> (#{t['id']})\n\n"
                 f"Nome: {esc(t['sales_name'] or '-')}\n\n"
                 f"Tipo: {esc(modules_label(t['modules'].split(',')))}\n\n"
                 f"Dono: {owner_label} — ID {t['owner_id']}\n\n"
                 f"Plano: <b>{self.tenant_status_label(t)}</b>"
                 + ("\n\n🚫 Bot banido" if t["banned"] else "") +
                 f"\n\nCriado em: {self.fmt_date_brt(t['created_at'])}"
                 + extra, rows)

    # --- editar plano do cliente (por bot, com confirmação) -------------------
    def _admin_plan_menu(self, ctx, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        rows = []
        if self.in_trial(t):
            rows.append([("⏰ Estender o teste grátis",
                          f"a:trialchoose:extend:{t['id']}")])
            rows.append([("🎁 Reiniciar o teste grátis",
                          f"a:trialchoose:give:{t['id']}")])
        else:
            rows.append([("🎁 Dar teste grátis",
                          f"a:trialchoose:give:{t['id']}")])
        if not (t["status"] == "active" and t["activation_kind"] == "free"):
            rows.append([("🎁 Ativar permanente GRÁTIS (cortesia)",
                          f"a:plando:free:{t['id']}")])
        if not (t["status"] == "active"
                and t["activation_kind"] in ("paid", "manual_paid")):
            rows.append([("💎 Marcar como PAGO (permanente)",
                          f"a:plando:paid:{t['id']}")])
        if t["status"] in ("active", "pending_payment"):
            rows.append([("⏸️ Tirar o acesso (suspender)",
                          f"a:plando:suspend:{t['id']}")])
        if t["status"] == "suspended":
            rows.append([("▶️ Reativar (devolver o acesso)",
                          f"a:plando:reactivate:{t['id']}")])
        if t["status"] not in ("revoked", "deleted"):
            rows.append([("🚫 Revogar do painel", f"a:plando:revoke:{t['id']}")])
        if t["status"] != "deleted":
            rows.append([("🗑️ Excluir a criação", f"a:plando:delete:{t['id']}")])
        rows.append([("⬅️ Voltar ao bot", f"a:bot:{t['id']}"),
                     ("👤 Perfil do dono", f"a:user:{t['owner_id']}")])
        ctx.show(f"✏️ <b>Editar plano de @{esc(t['username'])}</b>\n\n"
                 f"Plano atual: <b>{self.tenant_status_label(t)}</b>\n\n"
                 "Escolha o que quer fazer. Tudo pede confirmação antes e "
                 "vale na hora:", rows)

    _PLAN_CONFIRM = {
        "free": ("🎁 Ativar permanente GRÁTIS",
                 "O bot fica ativo para sempre como cortesia, sem a pessoa "
                 "pagar a taxa. No perfil vai aparecer 🎁 GRÁTIS. Não posta "
                 "no canal."),
        "paid": ("💎 Marcar como PAGO",
                 "O bot fica ativo permanente e no perfil vai aparecer "
                 "💎 PAGO (marcado no ADM). Use quando a pessoa pagou por "
                 "fora ou você quer registrar que já pagou. Não gera Pix "
                 "nem posta no canal."),
        "suspend": ("⏸️ Tirar o acesso (suspender)",
                    "O bot para de funcionar na hora, mas todos os dados "
                    "ficam guardados. Você pode reativar quando quiser e "
                    "ele volta do ponto em que estava."),
        "reactivate": ("▶️ Reativar",
                       "O bot volta a funcionar do ponto em que estava "
                       "antes da suspensão."),
        "revoke": ("🚫 Revogar do painel",
                   "O bot sai do seu painel e para de funcionar aqui. O "
                   "token pode funcionar fora daqui. Para voltar, a pessoa "
                   "cria e paga de novo."),
        "delete": ("🗑️ Excluir a criação",
                   "A criação é excluída do painel e o bot para de "
                   "funcionar aqui. Os dados ficam no banco, mas a pessoa "
                   "precisa criar de novo para voltar."),
        "banbot": ("🚫 Banir este bot",
                   "Só este bot fica bloqueado. A pessoa e os outros bots "
                   "dela continuam normais."),
        "unbanbot": ("✅ Desbanir este bot",
                     "Este bot volta a funcionar normalmente."),
    }

    def _admin_plan_confirm(self, ctx, action, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t or action not in self._PLAN_CONFIRM:
            return ctx.show("Bot não encontrado.")
        title, desc = self._PLAN_CONFIRM[action]
        ctx.show(f"{title}\n\n"
                 f"🤖 Bot: <b>@{esc(t['username'])}</b>\n\n"
                 f"Plano atual: {self.tenant_status_label(t)}\n\n"
                 f"{desc}\n\nConfirma?",
                 [[(f"✅ Sim, {title.split(' ', 1)[-1].lower()}",
                    f"a:planyes:{action}:{tenant_id}")],
                  [("⬅️ Voltar sem mexer", f"a:plan:{tenant_id}")]])

    def _notify_owner(self, tenant, text):
        try:
            self.master_client().send_message(tenant["owner_id"], text)
        except TelegramError:
            log.warning("aviso ao dono não entregue (tenant %s)", tenant["id"])

    def _admin_plan_execute(self, ctx, action, tenant_id):
        db = self.db
        t = db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        username = esc(t["username"])
        if action in ("free", "paid"):
            kind = "free" if action == "free" else "manual_paid"
            if t["status"] == "pending_payment":
                # ativa com PDF de instruções, sem post no canal
                self.activate_tenant(tenant_id, channel_post=False, kind=kind)
            else:
                db.x("UPDATE tenants SET status='active', activation_kind=?, "
                     "activated_at=COALESCE(activated_at,?), "
                     "next_reminder_at=NULL WHERE id=?",
                     (kind, now_iso(), tenant_id))
                db.tset(tenant_id, "suspended_from", "")
                self._notify_owner(
                    t, f"🎉 Seu bot @{username} foi ativado para sempre! "
                       "Ele já está online e permanente, sem mensalidade.")
            msg = ("🎁 Bot ativado permanente GRÁTIS (cortesia)."
                   if action == "free" else
                   "💎 Bot marcado como PAGO e ativo permanente.")
        elif action == "suspend" and t["status"] in ("active",
                                                     "pending_payment"):
            db.tset(tenant_id, "suspended_from", t["status"])
            db.x("UPDATE tenants SET status='suspended' WHERE id=?",
                 (tenant_id,))
            self._notify_owner(t, f"⏸️ Seu bot @{username} foi suspenso "
                                  "temporariamente. Fale com o suporte.")
            msg = "⏸️ Acesso tirado: bot suspenso (dados guardados)."
        elif action == "reactivate" and t["status"] == "suspended":
            back = db.tget(tenant_id, "suspended_from") or "active"
            back = back.removeprefix("ban:")
            if back not in ("active", "pending_payment"):
                back = "active"
            db.x("UPDATE tenants SET status=? WHERE id=? AND "
                 "status='suspended'", (back, tenant_id))
            db.tset(tenant_id, "suspended_from", "")
            self._notify_owner(t, f"▶️ Seu bot @{username} foi reativado!")
            msg = ("▶️ Bot reativado e funcionando!" if back == "active"
                   else "▶️ Bot reativado para teste/aguardando pagamento.")
        elif action == "revoke":
            db.x("UPDATE tenants SET status='revoked', "
                 "next_reminder_at=NULL WHERE id=?", (tenant_id,))
            self._notify_owner(t, f"🚫 Seu bot @{username} foi revogado "
                                  "do painel. Fale com o suporte.")
            msg = "🚫 Bot revogado do painel."
        elif action == "delete":
            db.x("UPDATE tenants SET status='deleted', "
                 "next_reminder_at=NULL WHERE id=?", (tenant_id,))
            msg = "🗑️ Criação excluída do painel."
        elif action == "banbot":
            db.x("UPDATE tenants SET banned=1 WHERE id=?", (tenant_id,))
            msg = "🚫 Bot banido (só este bot)."
        elif action == "unbanbot":
            db.x("UPDATE tenants SET banned=0 WHERE id=?", (tenant_id,))
            msg = "✅ Bot desbanido."
        else:
            msg = "Nada mudou: essa ação não se aplica ao plano atual."
        t = db.tenant(tenant_id)
        ctx.show(f"{msg}\n\n🤖 @{username}\n\n"
                 f"Plano agora: <b>{self.tenant_status_label(t)}</b>",
                 [[("✏️ Editar plano", f"a:plan:{tenant_id}"),
                   ("👤 Perfil do dono", f"a:user:{t['owner_id']}")],
                  [("⬅️ Bots", "a:bots"), ("👑 ADM", "a:home")]])

    def _admin_bot_action(self, ctx, action, tenant_id):
        # callbacks antigos (a:act:*) continuam funcionando
        return self._admin_plan_execute(ctx, action, tenant_id)

    # --- dar / estender teste grátis -------------------------------------------
    def _admin_trial_choose(self, ctx, mode, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        title = ("⏰ <b>Estender o teste grátis</b>" if mode == "extend"
                 else "🎁 <b>Dar teste grátis</b>")
        explain = ("O tempo escolhido é somado ao que ainda resta do teste."
                   if mode == "extend" else
                   "O bot volta a funcionar com acesso total durante o "
                   "teste e trava de novo quando acabar, até pagar a taxa.")
        ctx.show(f"{title} de @{esc(t['username'])}\n\n"
                 f"Plano atual: {self.tenant_status_label(t)}\n\n"
                 f"{explain}\n\nEscolha a duração:",
                 [[("10 minutos", f"a:trialdo:{mode}:10:{tenant_id}"),
                   ("30 minutos", f"a:trialdo:{mode}:30:{tenant_id}")],
                  [("1 hora", f"a:trialdo:{mode}:60:{tenant_id}"),
                   ("6 horas", f"a:trialdo:{mode}:360:{tenant_id}")],
                  [("1 dia", f"a:trialdo:{mode}:1440:{tenant_id}"),
                   ("7 dias", f"a:trialdo:{mode}:10080:{tenant_id}")],
                  [("⬅️ Voltar", f"a:plan:{tenant_id}")]])

    def _admin_trial_confirm(self, ctx, mode, minutes, tenant_id):
        t = self.db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        label = (f"{minutes} minutos" if minutes < 60 else
                 f"{minutes // 60} hora(s)" if minutes < 1440 else
                 f"{minutes // 1440} dia(s)")
        verb = "Estender o teste em" if mode == "extend" else "Dar teste de"
        ctx.show(f"🎁 {verb} <b>{label}</b> para @{esc(t['username'])}?\n\n"
                 f"Plano atual: {self.tenant_status_label(t)}\n\n"
                 "O bot fica liberado com acesso total nesse período e "
                 "trava depois, até pagar a taxa única permanente.",
                 [[(f"✅ Sim, {verb.lower()} {label}",
                    f"a:trialyes:{mode}:{minutes}:{tenant_id}")],
                  [("⬅️ Voltar sem mexer", f"a:plan:{tenant_id}")]])

    def _admin_trial_execute(self, ctx, mode, minutes, tenant_id):
        db = self.db
        t = db.tenant(tenant_id)
        if not t:
            return ctx.show("Bot não encontrado.")
        now = self.now()
        if mode == "extend" and self.in_trial(t):
            expires = self.trial_expires_at(t) + timedelta(minutes=minutes)
        else:
            expires = now + timedelta(minutes=minutes)
        db.x("UPDATE tenants SET status='pending_payment', "
             "trial_expires_at=?, trial_warned_at=NULL, "
             "last_reminder_at=NULL, next_reminder_at=NULL, "
             "activation_kind='' WHERE id=?", (iso_of(expires), tenant_id))
        db.tset(tenant_id, "suspended_from", "")
        self._notify_owner(
            t, f"🎁 Você ganhou teste grátis no bot @{esc(t['username'])} "
               f"até {self.fmt_date_brt(iso_of(expires))} (Brasília), com "
               "acesso total. Aproveite!")
        t = db.tenant(tenant_id)
        ctx.show(f"🎁 Teste grátis aplicado!\n\n🤖 @{esc(t['username'])}\n\n"
                 f"Plano agora: <b>{self.tenant_status_label(t)}</b>",
                 [[("✏️ Editar plano", f"a:plan:{tenant_id}"),
                   ("👤 Perfil do dono", f"a:user:{t['owner_id']}")],
                  [("⬅️ Bots", "a:bots"), ("👑 ADM", "a:home")]])

    # --- banir pessoa com escolha de alcance -------------------------------------
    def _admin_ban_choose(self, ctx, user_id):
        u = self.db.user(user_id)
        if not u:
            return ctx.show("Usuário não encontrado.")
        if user_id == self.master_admin_id:
            return ctx.show("Você não pode banir a si mesma. 😊",
                            [[("👑 ADM", "a:home")]])
        bots = self.db.tenants_of(user_id)
        ctx.show(
            f"🚫 <b>Banir {esc(u['first_name'] or '-')} "
            f"(@{esc(u['username'] or '-')})?</b>\n\n"
            f"ID: {user_id} • Bots: {len(bots)}\n\n"
            "Escolha o alcance do banimento:\n\n"
            "👤 <b>Só a pessoa</b>\n"
            "Ela é banida do bot principal e removida do canal de "
            "notificações. <b>Os bots dela continuam funcionando</b> "
            "normalmente.\n\n"
            "🤖 <b>Pessoa + bots</b>\n"
            "Além disso, todos os bots dela são suspensos na hora "
            "(dados guardados; ao desbanir, voltam).",
            [[("👤 Só pessoa + canal (bots continuam)",
              f"a:ban:person:{user_id}")],
             [("🤖 Pessoa + canal + suspender os bots",
              f"a:ban:bots:{user_id}")],
             [("⬅️ Voltar sem banir", f"a:user:{user_id}")]])

    def _admin_ban_confirm(self, ctx, scope, user_id):
        u = self.db.user(user_id)
        if not u or scope not in ("person", "bots"):
            return ctx.show("Usuário não encontrado.")
        bots = self.db.tenants_of(user_id)
        detail = ("Ela sai do bot principal e é removida do canal. "
                  f"Os {len(bots)} bot(s) dela <b>continuam funcionando</b>."
                  if scope == "person" else
                  "Ela sai do bot principal e do canal, e os "
                  f"{len(bots)} bot(s) dela são <b>suspensos na hora</b>.")
        ctx.show(f"🚫 Confirmar banimento de <b>{esc(u['first_name'] or '-')} "
                 f"(@{esc(u['username'] or '-')})</b>?\n\n{detail}",
                 [[("🚫 Sim, banir", f"a:banyes:{scope}:{user_id}")],
                  [("⬅️ Voltar sem banir", f"a:user:{user_id}")]])

    def _channel_ban(self, user_id, ban=True):
        """Ban/desban no canal. Retorna texto do resultado para a dona."""
        ch = self.channel()
        if not ch:
            return "📣 Canal não configurado: nada para remover de lá."
        try:
            if ban:
                self.master_client().ban_chat_member(ch, user_id)
                self.db.x("UPDATE users SET channel_banned=1 WHERE tg_id=?",
                          (user_id,))
                return "📣 Removida e banida do canal de notificações."
            self.master_client().unban_chat_member(ch, user_id)
            self.db.x("UPDATE users SET channel_banned=0 WHERE tg_id=?",
                      (user_id,))
            return ("📣 Desbanida do canal (ela precisa entrar de novo "
                    "pelo link para voltar).")
        except TelegramError as exc:
            action = "remover do canal" if ban else "desbanir do canal"
            return (f"⚠️ Não consegui {action}: {esc(exc)}\n"
                    "Confira se o bot principal é ADM do canal com "
                    "permissão de banir. O resto do banimento valeu.")

    def _admin_ban_execute(self, ctx, scope, user_id):
        db = self.db
        u = db.user(user_id)
        if not u or scope not in ("person", "bots"):
            return ctx.show("Usuário não encontrado.")
        if user_id == self.master_admin_id:
            return ctx.show("Você não pode banir a si mesma. 😊",
                            [[("👑 ADM", "a:home")]])
        db.x("UPDATE users SET banned=1, ban_scope=?, banned_at=? "
             "WHERE tg_id=?", (scope, now_iso(), user_id))
        channel_result = self._channel_ban(user_id, ban=True)
        suspended = 0
        if scope == "bots":
            for t in db.tenants_of(user_id):
                if t["status"] in ("active", "pending_payment"):
                    db.tset(t["id"], "suspended_from", f"ban:{t['status']}")
                    db.x("UPDATE tenants SET status='suspended' WHERE id=?",
                         (t["id"],))
                    suspended += 1
        bots_text = (f"🤖 {suspended} bot(s) suspenso(s) na hora."
                     if scope == "bots" else
                     "🤖 Os bots dela continuam funcionando normalmente.")
        ctx.show(f"🚫 <b>{esc(u['first_name'] or '-')} banido(a).</b>\n\n"
                 f"{channel_result}\n\n{bots_text}",
                 [[("👤 Perfil da pessoa", f"a:user:{user_id}")],
                  [("🚫 Banidos", "a:banned"), ("👑 ADM", "a:home")]])

    def _admin_unban_confirm(self, ctx, user_id):
        u = self.db.user(user_id)
        if not u:
            return ctx.show("Usuário não encontrado.")
        scope = u["ban_scope"] or "bots"
        detail = ("Ela volta a usar o bot principal e é desbanida do canal "
                  "(precisa entrar de novo pelo link). Os bots dela já "
                  "estavam funcionando."
                  if scope == "person" else
                  "Ela volta a usar o bot principal, é desbanida do canal "
                  "(precisa entrar de novo pelo link) e os bots suspensos "
                  "pelo banimento voltam a funcionar.")
        ctx.show(f"✅ Desbanir <b>{esc(u['first_name'] or '-')} "
                 f"(@{esc(u['username'] or '-')})</b>?\n\n{detail}",
                 [[("✅ Sim, desbanir", f"a:unbanyes:{user_id}")],
                  [("⬅️ Voltar", f"a:user:{user_id}")]])

    def _admin_unban_execute(self, ctx, user_id):
        db = self.db
        u = db.user(user_id)
        if not u:
            return ctx.show("Usuário não encontrado.")
        db.x("UPDATE users SET banned=0, ban_scope='', banned_at=NULL "
             "WHERE tg_id=?", (user_id,))
        channel_result = self._channel_ban(user_id, ban=False)
        restored = 0
        for t in db.tenants_of(user_id):
            origin = db.tget(t["id"], "suspended_from")
            if t["status"] == "suspended" and origin.startswith("ban:"):
                back = origin.removeprefix("ban:")
                if back not in ("active", "pending_payment"):
                    back = "active"
                db.x("UPDATE tenants SET status=? WHERE id=?", (back, t["id"]))
                db.tset(t["id"], "suspended_from", "")
                restored += 1
        ctx.show(f"✅ <b>{esc(u['first_name'] or '-')} desbanido(a).</b>\n\n"
                 f"{channel_result}\n\n"
                 f"🤖 {restored} bot(s) restaurado(s) do banimento.",
                 [[("👤 Perfil da pessoa", f"a:user:{user_id}")],
                  [("👥 Usuários", "a:users"), ("👑 ADM", "a:home")]])


    def _admin_text(self, ctx, state, data):
        from .db import parse_money
        db = self.db
        if state.startswith("admin_n24_"):
            return self._master_n24_text(ctx, state, data)
        if state == "admin_fee":
            value = parse_money(ctx.text)
            if not value:
                return ctx.show("Valor inválido. Envie ex.: 15 ou 19,90")
            db.set("activation_fee_cents", value)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(f"✅ Taxa atualizada para {money(value)}. Vale também para "
                            "quem já criou o bot e ainda não pagou: os lembretes e o "
                            "próximo Pix gerado já mostram o valor novo.",
                            [[("💳 Taxa de ativação", "a:fee")],
                             [("👑 ADM", "a:home")]])
        if state == "admin_proc_fee":
            value = 0 if ctx.text.strip() in ("0", "0,00", "0.00") \
                else parse_money(ctx.text)
            if value is None:
                return ctx.show("Valor inválido. Envie ex.: 1,60 ou 0 para não cobrar")
            db.set("processing_fee_cents", value)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(
                f"✅ Taxa de processamento atualizada para {money(value)}.\n\n"
                + (f"O próximo Pix de ativação cobra "
                   f"{money(self.fee_cents())} + {money(value)} = "
                   f"<b>{money(self.fee_cents() + value)}</b>, com a taxa "
                   "mostrada só na tela do Pix."
                   if value else
                   "O Pix de ativação volta a cobrar só a taxa, sem linha "
                   "de processamento."),
                [[("💳 Taxa de ativação", "a:fee")], [("👑 ADM", "a:home")]])
        if state == "admin_trial":
            try:
                minutes = int(re.sub(r"\D", "", ctx.text) or 0)
            except ValueError:
                minutes = 0
            if not 1 <= minutes <= 60 * 24 * 7:
                return ctx.show("Envie um número de minutos entre 1 e 10080 "
                                "(ex.: 15, 30, 60).")
            db.set("trial_minutes", minutes)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show(
                f"✅ Tempo de teste atualizado para <b>{self.trial_label()}</b>.\n\n"
                "Vale para os próximos bots criados.",
                [[("🎁 Tempo de teste", "a:trial")], [("👑 ADM", "a:home")]])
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
        if state == "admin_search_user":
            query = ctx.text.strip()
            found = None
            if query.isdigit():
                found = db.user(int(query))
            else:
                found = db.one("SELECT * FROM users WHERE lower(username)=?",
                               (query.lstrip("@").lower(),))
            if not found:
                return ctx.show("🔎 Não achei essa pessoa. Confira o ID ou "
                                "@username e envie de novo, ou volte:",
                                [[("⬅️ Usuários", "a:users")]])
            db.clear_session("master", 0, ctx.user_id)
            return self._admin_user_profile(ctx, found["tg_id"])
        if state == "admin_channel_url":
            url = ctx.text.strip()
            if not url.startswith(("https://t.me/", "http://t.me/")):
                return ctx.show("Envie um link do Telegram "
                                "(ex.: https://t.me/+abc123):")
            db.set("channel_url", url)
            db.clear_session("master", 0, ctx.user_id)
            return ctx.show("✅ Link de entrada do canal atualizado.",
                            [[("📣 Canal", "a:channel")], [("👑 ADM", "a:home")]])
        if state == "admin_backup_group":
            gid = ctx.text.strip()
            if not re.fullmatch(r"-\d+", gid):
                return ctx.show(
                    "Envie um ID numérico negativo de grupo (ex.: <code>-1001234567890</code>)\n"
                    "ou mande <code>/configurar_backup</code> dentro do grupo privado.",
                    [[("⬅️ Voltar", "a:backup")]])
            if self.channel() and str(gid) == str(self.channel()):
                return ctx.show(
                    "🚫 Por segurança, não é permitido usar o canal público como destino de backup.\n"
                    "Envie o ID de um grupo privado só seu.",
                    [[("⬅️ Voltar", "a:backup")]])
            db.set("backup_group_id", gid)
            db.clear_session("master", 0, ctx.user_id)
            return self._admin_backup(ctx)
        if state in ("admin_emoji_bulk", "admin_emoji_one", "admin_emoji_import"):
            return self._master_emoji_input(ctx, state, data)
        if state == "admin_gw_cred":
            return self.handle_gateway_text(ctx, 0, data)
        return self._admin(ctx, "", {})

    # --- backup geral / automático / restauração ------------------------------
    def backup_auto_enabled(self):
        return self.db.get("backup_auto_enabled", "1") != "0"

    def backup_auto_mode(self):
        mode = self.db.get("backup_auto_mode") or "3h"
        return "daily" if mode == "daily" else "3h"

    def backup_group_id(self):
        return (self.db.get("backup_group_id") or "").strip()

    def backup_auto_time(self):
        value = self.db.get("backup_auto_time") or "21:00"
        return value if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value) else "21:00"

    def _backup_summary_short(self):
        if not self.backup_auto_enabled():
            return "desligado"
        dest = "grupo privado" if self.backup_group_id() else "seu privado"
        if self.backup_auto_mode() == "3h":
            return f"ligado (de 3 em 3h → {dest})"
        return f"ligado às {self.backup_auto_time()} → {dest}"

    def _backup_target_chat(self):
        gid = self.backup_group_id()
        if gid:
            if self.channel() and str(gid) == str(self.channel()):
                return None
            try:
                return int(gid)
            except ValueError:
                return None
        return self.master_admin_id

    def _admin_backup(self, ctx):
        db = self.db
        last = db.get("backup_last_auto_at")
        last_text = ""
        if last:
            dt = parse_iso(last)
            if dt:
                last_text = ("\n📤 Último backup automático: " + dt.astimezone(
                    ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M"))
        mode = self.backup_auto_mode()
        freq_text = (
            "de <b>3 em 3 horas</b> (00h, 03h, 06h, 09h, 12h, 15h, 18h, 21h — Brasília, reinicia à meia-noite)"
            if mode == "3h"
            else f"<b>diário às {self.backup_auto_time()}</b> (Brasília)"
        )
        gid = self.backup_group_id()
        dest_text = (
            f"<b>Grupo privado</b> <code>{esc(gid)}</code> (não envia no seu privado)"
            if gid else "<b>Seu privado (DM)</b>"
        )
        key_text = ("🔑 A chave de criptografia está em arquivo e vai "
                    "<b>dentro</b> do backup." if db.key_source == "file" else
                    "🔑 A chave de criptografia vem da variável ENCRYPTION_KEY "
                    "e <b>não</b> vai dentro do backup — guarde o valor dela "
                    "à parte, sem ela o backup não restaura os tokens.")
        rows = [
            [("📥 Gerar backup agora", "a:backupnow")],
            [("♻️ Restaurar backup", "a:restore")],
            [("🔕 Desligar automático" if self.backup_auto_enabled()
              else "🔔 Ligar automático", "a:backupauto"),
             ("🔁 Trocar p/ Diário" if mode == "3h" else "🔁 Trocar p/ 3 em 3h", "a:backupmode")],
            [("👥 Grupo privado de backup", "a:backupgroup")],
        ]
        if gid:
            rows.append([("🧪 Testar envio no grupo", "a:backupgrouptest"),
                         ("🗑️ Voltar p/ DM", "a:backupgroupdel")])
        if mode == "daily":
            rows.append([("🕘 Horário diário", "a:backuptime")])
        rows.append([("⬅️ ADM", "a:home")])
        ctx.show(
            "🗄️ <b>Backup geral</b>\n\n"
            "Arquivo ZIP com o banco de dados completo de todos os clientes.\n"
            "🔒 <b>Sigiloso</b>: contém os dados de todos os clientes — não "
            "compartilhe com ninguém.\n" + key_text + "\n\n"
            f"🔔 Automático: <b>{'ligado' if self.backup_auto_enabled() else 'desligado'}</b>\n"
            f"⏱️ Frequência: {freq_text}\n"
            f"📍 Destino automático: {dest_text}"
            + last_text,
            rows)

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
        """Backup automático do bot principal (chamado pelo poller).

        Modos:
          - "3h" (padrão): a cada 3 horas (00h, 03h, 06h, 09h, 12h, 15h, 18h, 21h
            America/Sao_Paulo, reiniciando à meia-noite).
          - "daily": uma vez por dia no horário configurado (padrão 21:00 BRT).

        Destino: grupo privado configurado (`backup_group_id`) ou, se não houver,
        DM da dona (`master_admin_id`). Nunca envia no canal público.
        """
        if not self.backup_auto_enabled():
            return False
        target = self._backup_target_chat()
        if not target:
            return False
        now_brt = self.now().astimezone(ZoneInfo("America/Sao_Paulo"))
        today = now_brt.strftime("%Y-%m-%d")
        mode = self.backup_auto_mode()
        slot_key = ""
        if mode == "3h":
            slot_hour = (now_brt.hour // 3) * 3
            slot_key = f"{today} {slot_hour:02d}:00"
            if self.db.get("backup_last_slot") == slot_key:
                return False
        else:
            if self.db.get("backup_last_auto_date") == today:
                return False
            hour, minute = (int(p) for p in self.backup_auto_time().split(":"))
            if (now_brt.hour, now_brt.minute) < (hour, minute):
                return False
        retry_at = parse_iso(self.db.get("backup_next_retry_at"))
        if retry_at and self.now() < retry_at:
            return False
        try:
            self._deliver_backup(target, automatic=True)
        except Exception as exc:
            log.warning("backup automático falhou: %s", exc)
            self.db.set("backup_last_error", str(exc)[:300])
            self.db.set("backup_next_retry_at",
                        iso_of(self.now() + timedelta(minutes=30)))
            return False
        if mode == "3h":
            self.db.set("backup_last_slot", slot_key)
        else:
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

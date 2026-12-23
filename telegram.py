"""Cliente mínimo da Bot API do Telegram (um por token, sem globais)."""
import logging

import httpx

log = logging.getLogger("painel.telegram")


class TelegramError(Exception):
    pass


def kb(rows):
    """rows: botões (texto, callback), (texto, 'url:...') ou (texto, 'copy:...')."""
    out = []
    for row in rows:
        line = []
        for text, data in row:
            if isinstance(data, str) and data.startswith("url:"):
                line.append({"text": text, "url": data[4:]})
            elif isinstance(data, str) and data.startswith("copy:"):
                line.append({"text": text, "copy_text": {"text": data[5:]}})
            else:
                line.append({"text": text, "callback_data": str(data)[:64]})
        out.append(line)
    return {"inline_keyboard": out}


class TelegramClient:
    def __init__(self, token, transport=None):
        self.token = token
        self._transport = transport
        self._http = None

    def _client(self):
        if self._http is None:
            self._http = httpx.Client(timeout=httpx.Timeout(15.0), transport=self._transport)
        return self._http

    def call(self, method, **params):
        params = {k: v for k, v in params.items() if v is not None}
        try:
            r = self._client().post(
                f"https://api.telegram.org/bot{self.token}/{method}", json=params)
            data = r.json()
        except Exception as exc:  # rede/JSON: nunca logar token nem URL completa
            raise TelegramError(f"Falha de conexão com o Telegram ({method}).") from exc
        if not data.get("ok"):
            raise TelegramError(data.get("description") or f"Erro do Telegram em {method}.")
        return data.get("result")

    def call_file(self, method, fields, filename, content, content_type="application/octet-stream"):
        try:
            r = self._client().post(
                f"https://api.telegram.org/bot{self.token}/{method}",
                data={k: str(v) for k, v in fields.items() if v is not None},
                files={filename[0]: (filename[1], content, content_type)})
            data = r.json()
        except Exception as exc:
            raise TelegramError(f"Falha de conexão com o Telegram ({method}).") from exc
        if not data.get("ok"):
            raise TelegramError(data.get("description") or f"Erro do Telegram em {method}.")
        return data.get("result")

    # atalhos usados pelo app (fáceis de falsificar nos testes)
    def send_message(self, chat_id, text, reply_markup=None):
        return self.call("sendMessage", chat_id=chat_id, text=text,
                         reply_markup=reply_markup, parse_mode="HTML",
                         disable_web_page_preview=True)

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        return self.call("editMessageText", chat_id=chat_id, message_id=message_id,
                         text=text, reply_markup=reply_markup, parse_mode="HTML",
                         disable_web_page_preview=True)

    def answer_callback(self, callback_id, text=""):
        try:
            return self.call("answerCallbackQuery", callback_query_id=callback_id, text=text or None)
        except TelegramError:
            return None

    def delete_message(self, chat_id, message_id):
        try:
            return self.call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except TelegramError:
            return None

    def get_me(self):
        return self.call("getMe")

    def get_chat_member(self, chat_id, user_id):
        return self.call("getChatMember", chat_id=chat_id, user_id=user_id)

    def ban_chat_member(self, chat_id, user_id):
        """Remove e bane do canal/grupo (precisa ser ADM com permissão)."""
        return self.call("banChatMember", chat_id=chat_id, user_id=user_id)

    def unban_chat_member(self, chat_id, user_id):
        """Desbane do canal/grupo (só se estiver banido)."""
        return self.call("unbanChatMember", chat_id=chat_id,
                         user_id=user_id, only_if_banned=True)

    def set_my_commands(self, commands, scope=None):
        """Menu de comandos; scope=None é o padrão (todo mundo).

        Para o /admin aparecer só para o dono, usa-se o escopo de chat
        específico: {"type": "chat", "chat_id": <id do dono>}.
        """
        return self.call("setMyCommands", commands=[
            {"command": c, "description": d} for c, d in commands],
            scope=scope)

    def set_my_name(self, name):
        return self.call("setMyName", name=name[:64])

    def set_webhook(self, url, secret):
        return self.call("setWebhook", url=url, secret_token=secret,
                         allowed_updates=["message", "callback_query"])

    def delete_webhook(self):
        return self.call("deleteWebhook")

    def send_photo_id(self, chat_id, file_id, caption="", reply_markup=None):
        return self.call("sendPhoto", chat_id=chat_id, photo=file_id, caption=caption or None,
                         reply_markup=reply_markup, parse_mode="HTML")

    def send_animation_id(self, chat_id, file_id, caption="",
                          reply_markup=None):
        return self.call("sendAnimation", chat_id=chat_id,
                         animation=file_id, caption=caption or None,
                         reply_markup=reply_markup, parse_mode="HTML")

    def send_video_id(self, chat_id, file_id, caption="",
                      reply_markup=None):
        return self.call("sendVideo", chat_id=chat_id, video=file_id,
                         caption=caption or None,
                         reply_markup=reply_markup, parse_mode="HTML")

    def send_photo_bytes(self, chat_id, content, caption=""):
        return self.call_file("sendPhoto", {"chat_id": chat_id, "caption": caption,
                                            "parse_mode": "HTML"},
                              ("photo", "pix.png"), content, "image/png")

    def send_document_bytes(self, chat_id, filename, content, caption="",
                            content_type="application/pdf"):
        return self.call_file("sendDocument", {"chat_id": chat_id, "caption": caption,
                                               "parse_mode": "HTML"},
                              ("document", filename), content, content_type)

    def get_file(self, file_id):
        return self.call("getFile", file_id=file_id)

    def download_file(self, file_id):
        """Baixa um arquivo enviado ao bot (limite do Telegram: 20 MB)."""
        info = self.get_file(file_id) or {}
        path = info.get("file_path")
        if not path:
            raise TelegramError("Não consegui localizar o arquivo no Telegram.")
        try:
            r = self._client().get(
                f"https://api.telegram.org/file/bot{self.token}/{path}")
            r.raise_for_status()
            return r.content
        except Exception as exc:  # nunca logar token nem URL completa
            raise TelegramError("Falha ao baixar o arquivo do Telegram.") from exc

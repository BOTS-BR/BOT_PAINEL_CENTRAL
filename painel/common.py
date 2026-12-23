"""Contexto de update e helpers compartilhados (master e tenants)."""
import html
import io
import re
import secrets
from dataclasses import dataclass, field

from .db import iso_of, money, now_iso, parse_iso  # noqa: F401  (reexportado)
from .telegram import TelegramError, kb  # noqa: F401


def esc(text):
    return html.escape(str(text or ""))


@dataclass
class Ctx:
    panel: object
    client: object
    user_id: int
    chat_id: int
    username: str = ""
    first_name: str = ""
    text: str = ""
    callback: str = ""
    callback_id: str = ""
    message_id: int = 0
    photo_file_id: str = ""
    document_file_id: str = ""
    document_name: str = ""
    tenant: object = None
    data: dict = field(default_factory=dict)

    @property
    def db(self):
        return self.panel.db

    def show(self, text, rows=None):
        """Edita a mensagem do botão quando possível; senão envia nova."""
        markup = kb(rows) if rows else None
        if self.callback and self.message_id:
            try:
                return self.client.edit_message(self.chat_id, self.message_id, text, markup)
            except TelegramError:
                pass
        return self.client.send_message(self.chat_id, text, markup)

    def send(self, text, rows=None):
        return self.client.send_message(self.chat_id, text, kb(rows) if rows else None)


def parse_update(panel, client, update, tenant=None):
    msg = update.get("message") or {}
    cb = update.get("callback_query") or {}
    if cb:
        msg = cb.get("message") or {}
        user = cb.get("from") or {}
    else:
        user = msg.get("from") or {}
    if not user.get("id"):
        return None
    photo = ""
    if msg.get("photo"):
        photo = msg["photo"][-1].get("file_id", "")
    document = msg.get("document") or {}
    return Ctx(
        panel=panel, client=client, user_id=int(user["id"]),
        chat_id=int((msg.get("chat") or {}).get("id") or user["id"]),
        username=user.get("username") or "", first_name=user.get("first_name") or "",
        text=(msg.get("text") or "").strip(),
        callback=cb.get("data") or "", callback_id=cb.get("id") or "",
        message_id=int(msg.get("message_id") or 0), photo_file_id=photo,
        document_file_id=document.get("file_id", ""),
        document_name=document.get("file_name", ""), tenant=tenant)


def qr_png(copy_paste):
    try:
        import qrcode
        buf = io.BytesIO()
        qrcode.make(copy_paste).save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def new_ref(prefix):
    return f"{prefix}{secrets.token_hex(6)}".upper()


PHONE_RE = re.compile(r"^(?:55)?([1-9]\d)9\d{8}$")


def clean_phone(text):
    digits = re.sub(r"\D", "", text or "")
    m = PHONE_RE.match(digits)
    if not m:
        return ""
    return digits if digits.startswith("55") and len(digits) == 13 else "55" + digits


def fmt_phone(phone):
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 13:
        return f"({d[2:4]}) {d[4:9]}-{d[9:]}"
    return phone or ""

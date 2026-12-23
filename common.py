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


# --- paginação de listas ---------------------------------------------------
PAGE_SIZE = 10


def page_window(total, page, per_page=PAGE_SIZE):
    """(página válida, total de páginas, offset) para uma lista.

    Página fora do intervalo (0, negativa ou além da última) volta para a
    última página válida — nunca mostra lista vazia por engano de navegação.
    """
    pages = max(1, -(-int(total) // per_page))
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    page = min(max(1, page), pages)
    return page, pages, (page - 1) * per_page


def pagination_rows(page, pages, prefix):
    """Botões ⬅️ Anterior / Página X de Y / Próxima ➡️ (só se houver >1)."""
    if pages <= 1:
        return []
    row = []
    if page > 1:
        row.append(("⬅️ Anterior", f"{prefix}:{page - 1}"))
    row.append((f"Página {page} de {pages}", f"{prefix}:{page}"))
    if page < pages:
        row.append(("Próxima ➡️", f"{prefix}:{page + 1}"))
    return [row]


def parse_page(parts, index):
    """Página de um callback já dividido por ':' (1 se ausente/inválida)."""
    if len(parts) > index:
        try:
            return max(1, int(parts[index]))
        except ValueError:
            return 1
    return 1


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
    animation_file_id: str = ""
    video_file_id: str = ""
    entities: list = field(default_factory=list)
    sticker: dict = field(default_factory=dict)
    tenant: object = None
    data: dict = field(default_factory=dict)

    @property
    def db(self):
        return self.panel.db

    def show(self, text, rows=None):
        """Edita a mensagem do botão quando possível; senão envia nova."""
        markup = kb(rows) if rows else None
        use_master = self.tenant is None and hasattr(self.panel, "send_master_decorated")
        if self.callback and self.message_id:
            try:
                if use_master:
                    return self.panel.edit_master_decorated(
                        self.chat_id, self.message_id, text, markup)
                return self.client.edit_message(self.chat_id, self.message_id, text, markup)
            except TelegramError:
                pass
        if use_master:
            return self.panel.send_master_decorated(self.chat_id, text, markup)
        return self.client.send_message(self.chat_id, text, markup)

    def send(self, text, rows=None):
        markup = kb(rows) if rows else None
        if self.tenant is None and hasattr(self.panel, "send_master_decorated"):
            return self.panel.send_master_decorated(self.chat_id, text, markup)
        return self.client.send_message(self.chat_id, text, markup)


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
        text=(msg.get("text") or msg.get("caption") or "").strip(),
        callback=cb.get("data") or "", callback_id=cb.get("id") or "",
        message_id=int(msg.get("message_id") or 0), photo_file_id=photo,
        document_file_id=document.get("file_id", ""),
        document_name=document.get("file_name", ""),
        animation_file_id=(msg.get("animation") or {}).get("file_id", ""),
        video_file_id=(msg.get("video") or {}).get("file_id", ""),
        entities=msg.get("entities") or msg.get("caption_entities") or [],
        sticker=msg.get("sticker") or {},
        tenant=tenant)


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

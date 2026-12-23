"""Sistema de Emojis Animados (Premium / custom_emoji) para o Bot Principal.

Portado da lógica do bot de recarga (tags `<tg-emoji emoji-id="...">alt</tg-emoji>`
e `icon_custom_emoji_id` nos botões inline), com fallback automático para emojis
comuns caso o Telegram rejeite algum ID ou a conta não tenha Premium ativo.

Suporta:
- Envio em lote ("⚡ Enviar vários de uma vez"): basta mandar uma mensagem com
  vários emojis Premium animados e o bot mapeia todos automaticamente pelo emoji base.
- Configuração individual por ícone (mensagem com emoji Premium ou figurinha).
- Exportar/importar mapa em JSON para backup ou reaproveitar em outro bot.
"""
import json
import re

from .common import esc
from .telegram import TelegramError

# Ícones usados no Bot Principal (menus, botões, ADM e notificações do canal)
MASTER_EMOJI_ICONS = [
    "🤖", "🎉", "🧾", "📦", "📅", "⏳", "💰", "💎",
    "🚀", "✅", "❌", "⚡", "🔥", "⭐", "🔔", "📣",
    "👑", "👥", "🚫", "💳", "🏦", "🎁", "⏰", "🗄️",
    "🔁", "⏱️", "🎲", "📋", "🔢", "🔄", "🗑️", "🧪",
    "⚠️", "🔒", "🔑", "📥", "♻️", "📤", "🔎", "✏️",
    "➕", "💬", "🖼️", "🏠", "⬅️", "➡️", "🟣", "🔴",
    "🔵", "🟢", "⚪", "⏸️", "▶️", "⛔", "👋", "🙋",
    "✨", "📊", "💡", "🔕", "📘",
]

ICONS_PER_PAGE = 12


def _utf16_slice(text, offset, length):
    """Recorta string usando offset/length em UTF-16 (padrão da Bot API do Telegram)."""
    raw = (text or "").encode("utf-16-le")
    start = max(0, int(offset)) * 2
    end = start + max(0, int(length)) * 2
    try:
        return raw[start:end].decode("utf-16-le")
    except UnicodeDecodeError:
        return ""


def _normalize_emoji_key(s):
    """Normaliza variação de seletor (ex.: ⚡ vs ⚡️) apenas para comparação se precisar."""
    return (s or "").strip()


def extract_custom_emojis_from_update(text, entities=None, sticker=None):
    """Retorna lista de tuplas (alt_emoji, custom_emoji_id) extraídas da mensagem/figurinha."""
    found = []
    if sticker and isinstance(sticker, dict):
        cid = str(sticker.get("custom_emoji_id") or "")
        alt = str(sticker.get("emoji") or "").strip()
        if cid.isdigit() and alt:
            found.append((alt, cid))
            return found
    for ent in (entities or []):
        if not isinstance(ent, dict) or ent.get("type") != "custom_emoji":
            continue
        cid = str(ent.get("custom_emoji_id") or "")
        if not cid.isdigit():
            continue
        alt = _utf16_slice(text, ent.get("offset", 0), ent.get("length", 0)).strip()
        if alt and len(alt) <= 24:
            found.append((alt, cid))
    return found


def strip_tg_emoji_tags(text):
    """Remove `<tg-emoji ...>alt</tg-emoji>` preservando o emoji comum de fallback."""
    return re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", str(text or ""), flags=re.DOTALL)


def decorate_html_with_emojis(text, emoji_map):
    """Substitui emojis fora de <code>, <pre> e <tg-emoji> por tags `<tg-emoji>`."""
    if not text or not emoji_map:
        return text, False
    keys = sorted(emoji_map.keys(), key=len, reverse=True)
    if not keys:
        return text, False
    pattern = re.compile("|".join(re.escape(k) for k in keys))
    parts = re.split(r"(<[^>]+>)", str(text))
    skip = 0
    changed = False
    out = []
    for part in parts:
        if part.startswith("<"):
            if re.match(r"^</(?:code|pre|tg-emoji)>", part, flags=re.I):
                skip = max(0, skip - 1)
            elif re.match(r"^<(?:code|pre|tg-emoji)(?:\s|>)", part, flags=re.I):
                skip += 1
            out.append(part)
        elif skip > 0:
            out.append(part)
        else:
            def _rep(m):
                nonlocal changed
                entry = emoji_map[m.group(0)]
                changed = True
                return f'<tg-emoji emoji-id="{entry["id"]}">{esc(entry["alt"])}</tg-emoji>'
            out.append(pattern.sub(_rep, part))
    return "".join(out), changed


def decorate_markup_with_emojis(reply_markup, emoji_map):
    """Adiciona `icon_custom_emoji_id` nos botões inline cujo texto começa com emoji mapeado."""
    if not reply_markup or not emoji_map:
        return reply_markup, False
    keyboard = reply_markup.get("inline_keyboard")
    if not isinstance(keyboard, list):
        return reply_markup, False
    keys = sorted(emoji_map.keys(), key=len, reverse=True)
    changed = False
    new_kb = []
    for row in keyboard:
        new_row = []
        for btn in row:
            if not isinstance(btn, dict) or btn.get("icon_custom_emoji_id") or not isinstance(btn.get("text"), str):
                new_row.append(btn)
                continue
            label = btn["text"]
            matched = next(
                (k for k in keys if label.startswith(k) and label[len(k):].strip()),
                None,
            )
            if not matched:
                new_row.append(btn)
                continue
            changed = True
            updated = dict(btn)
            updated["icon_custom_emoji_id"] = emoji_map[matched]["id"]
            updated["text"] = label[len(matched):].lstrip()
            new_row.append(updated)
        new_kb.append(new_row)
    if not changed:
        return reply_markup, False
    new_markup = dict(reply_markup)
    new_markup["inline_keyboard"] = new_kb
    return new_markup, True


class CustomEmojisMixin:
    # --- armazenamento em settings (somente bot principal) ------------------
    def master_emoji_enabled(self):
        return self.db.get("master_emoji_enabled", "0") == "1"

    def master_emoji_map(self):
        raw = self.db.get("master_emoji_map")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        clean = {}
        for k, v in data.items():
            if not isinstance(k, str) or not isinstance(v, dict):
                continue
            cid = str(v.get("id") or "")
            alt = str(v.get("alt") or k)
            if cid.isdigit() and len(k) <= 24 and len(alt) <= 24:
                clean[k] = {"id": cid, "alt": alt}
        return clean

    def _save_master_emoji_map(self, mapping):
        self.db.set("master_emoji_map", json.dumps(mapping, ensure_ascii=False))

    def decorate_master_payload(self, text, reply_markup=None):
        """Retorna (texto_decorado, markup_decorado, mudou)."""
        if not self.master_emoji_enabled():
            return text, reply_markup, False
        emoji_map = self.master_emoji_map()
        if not emoji_map:
            return text, reply_markup, False
        dec_text, t_changed = decorate_html_with_emojis(text, emoji_map)
        dec_markup, m_changed = decorate_markup_with_emojis(reply_markup, emoji_map)
        return dec_text, dec_markup, (t_changed or m_changed)

    def send_master_decorated(self, chat_id, text, reply_markup=None):
        """Envia mensagem no bot principal com emojis animados e fallback seguro."""
        dec_text, dec_markup, changed = self.decorate_master_payload(text, reply_markup)
        if not changed:
            return self.master_client().send_message(chat_id, text, reply_markup)
        try:
            return self.master_client().send_message(chat_id, dec_text, dec_markup)
        except TelegramError:
            return self.master_client().send_message(chat_id, text, reply_markup)

    def edit_master_decorated(self, chat_id, message_id, text, reply_markup=None):
        """Edita mensagem no bot principal com emojis animados e fallback seguro."""
        dec_text, dec_markup, changed = self.decorate_master_payload(text, reply_markup)
        if not changed:
            return self.master_client().edit_message(chat_id, message_id, text, reply_markup)
        try:
            return self.master_client().edit_message(chat_id, message_id, dec_text, dec_markup)
        except TelegramError:
            return self.master_client().edit_message(chat_id, message_id, text, reply_markup)

    # --- ADM: /admin -> Emojis animados -------------------------------------
    def _master_emoji_home(self, ctx, note=""):
        mapping = self.master_emoji_map()
        enabled = self.master_emoji_enabled()
        status = "🟢 Ativo" if enabled else "⛔ Desligado"
        text = (
            "✨ <b>EMOJIS ANIMADOS (TELEGRAM PREMIUM)</b>\n\n"
            + (f"{note}\n\n" if note else "")
            + f"Status: <b>{status}</b>\n"
            f"Emojis configurados: <b>{len(mapping)}/{len(MASTER_EMOJI_ICONS)}</b>\n\n"
            "Funciona igual ao seu bot de recarga: troca os emojis nos "
            "<b>menus, botões e notificações do canal</b> pelos seus emojis "
            "animados do Telegram Premium!\n\n"
            "💡 <i>Dica:</i> toque em <b>⚡ Enviar vários de uma vez</b> e mande "
            "uma mensagem com os emojis animados que quiser — o bot mapeia todos "
            "automaticamente!\n"
            "🔒 Se a conta estiver sem Premium ou algum ID falhar, o bot volta "
            "automaticamente para o emoji comum sem travar."
        )
        rows = [
            [("⛔ Desligar Emojis Animados" if enabled else "🟢 Ativar Emojis Animados", "a:emj:toggle")],
            [("⚡ Enviar vários de uma vez", "a:emj:bulk")],
            [("✨ Configurar um por um", "a:emj:list:0")],
            [("🧪 Testar prévia (DM)", "a:emj:preview")],
            [("📤 Exportar código", "a:emj:export"), ("📥 Importar código", "a:emj:import")],
            [("🗑️ Limpar todos", "a:emj:clear")],
            [("⬅️ Voltar ao ADM", "a:home")],
        ]
        return ctx.show(text, rows)

    def _master_emoji_route(self, ctx, cb):
        parts = cb.split(":")
        if cb == "a:emojis":
            return self._master_emoji_home(ctx)
        if cb == "a:emj:toggle":
            nxt = "0" if self.master_emoji_enabled() else "1"
            self.db.set("master_emoji_enabled", nxt)
            note = ("🟢 Emojis animados ativados!" if nxt == "1"
                    else "⛔ Emojis animados desligados (voltou aos emojis comuns).")
            return self._master_emoji_home(ctx, note=note)
        if cb == "a:emj:bulk":
            self.db.set_session("master", 0, ctx.user_id, "admin_emoji_bulk", {})
            sample = " ".join(MASTER_EMOJI_ICONS[:20])
            return ctx.show(
                "⚡ <b>Cadastro rápido em lote</b>\n\n"
                "Envie uma mensagem contendo vários <b>emojis animados do Telegram Premium</b> "
                "de uma só vez (pode separar por espaço).\n\n"
                "O bot identifica cada emoji automaticamente pelo ícone base "
                "e já salva tudo de uma vez!\n\n"
                f"Sugestão de ícones: {sample}\n\n"
                "Quando terminar, toque em ⬅️ Voltar.",
                [[("⬅️ Voltar", "a:emojis")]])
        if cb.startswith("a:emj:list:"):
            mapping = self.master_emoji_map()
            pages = max(1, -(-len(MASTER_EMOJI_ICONS) // ICONS_PER_PAGE))
            try:
                page = max(0, min(pages - 1, int(parts[3])))
            except (IndexError, ValueError):
                page = 0
            chunk = MASTER_EMOJI_ICONS[page * ICONS_PER_PAGE:(page + 1) * ICONS_PER_PAGE]
            rows = []
            for offset, icon in enumerate(chunk):
                idx = page * ICONS_PER_PAGE + offset
                status = "✅ CONFIGURADO" if icon in mapping else "CONFIGURAR"
                rows.append([(f"{icon} {status}", f"a:emj:icon:{idx}")])
            nav = []
            if page > 0:
                nav.append(("⬅️ Anterior", f"a:emj:list:{page - 1}"))
            if page + 1 < pages:
                nav.append(("Próxima ➡️", f"a:emj:list:{page + 1}"))
            if nav:
                rows.append(nav)
            rows.append([("⬅️ Voltar", "a:emojis")])
            return ctx.show(
                f"✨ <b>Escolha o ícone para animar</b> (página {page + 1}/{pages})",
                rows)
        if cb.startswith("a:emj:icon:"):
            try:
                idx = int(parts[3])
                icon = MASTER_EMOJI_ICONS[idx]
            except (IndexError, ValueError):
                return self._master_emoji_home(ctx)
            self.db.set_session("master", 0, ctx.user_id, "admin_emoji_one", {"idx": idx})
            page = idx // ICONS_PER_PAGE
            cur = self.master_emoji_map().get(icon)
            cur_line = f"Atual: <b>{esc(cur['alt'])}</b> (ID <code>{cur['id']}</code>)\n\n" if cur else ""
            return ctx.show(
                f"✨ <b>Personalizar ícone {icon}</b>\n\n"
                + cur_line +
                "Envie agora um <b>emoji animado Premium</b> ou uma <b>figurinha de emoji</b> "
                "para usar no lugar deste ícone.",
                [[("🔄 Restaurar padrão", f"a:emj:reset:{idx}")],
                 [("⬅️ Voltar", f"a:emj:list:{page}")]])
        if cb.startswith("a:emj:reset:"):
            try:
                idx = int(parts[3])
                icon = MASTER_EMOJI_ICONS[idx]
            except (IndexError, ValueError):
                return self._master_emoji_home(ctx)
            mapping = self.master_emoji_map()
            mapping.pop(icon, None)
            self._save_master_emoji_map(mapping)
            self.db.clear_session("master", 0, ctx.user_id)
            return self._master_emoji_route(ctx, f"a:emj:list:{idx // ICONS_PER_PAGE}")
        if cb == "a:emj:preview":
            sample = (
                "🤖 <b>Novo bot gerado!</b>\n\n"
                "🧾 Pedido: <b>#101</b>\n"
                "📦 Qual bot: <b>Recargas + Gigas</b>\n"
                "💰 Taxa única: <b>R$ 29,90</b>\n"
                "💎 Status: <b>Ativação permanente</b>"
            )
            from .telegram import kb
            self.send_master_decorated(
                ctx.user_id, sample,
                kb([[("🚀 Testar botão animado", "a:emojis")]]))
            return self._master_emoji_home(
                ctx, note="🧪 Prévia enviada no seu privado!")
        if cb == "a:emj:export":
            mapping = self.master_emoji_map()
            if not mapping:
                return self._master_emoji_home(
                    ctx, note="⚠️ Nenhum emoji configurado ainda para exportar.")
            payload = json.dumps(mapping, ensure_ascii=False)
            return ctx.show(
                "📤 <b>Código dos seus emojis animados</b>\n\n"
                "Guarde este texto ou cole em <b>📥 Importar código</b> em outro bot:\n\n"
                f"<code>{esc(payload)}</code>",
                [[("⬅️ Voltar", "a:emojis")]])
        if cb == "a:emj:import":
            self.db.set_session("master", 0, ctx.user_id, "admin_emoji_import", {})
            return ctx.show(
                "📥 <b>Importar código de emojis animados</b>\n\n"
                "Cole aqui o JSON exportado anteriormente (ex.: <code>{\"🤖\": {\"id\": \"53...\", \"alt\": \"🤖\"}}</code>):",
                [[("⬅️ Voltar", "a:emojis")]])
        if cb == "a:emj:clear":
            self._save_master_emoji_map({})
            self.db.set("master_emoji_enabled", "0")
            return self._master_emoji_home(
                ctx, note="🗑️ Todos os emojis animados foram removidos (voltou aos comuns).")
        return None

    def _master_emoji_input(self, ctx, state, data):
        """Processa envio de mensagem (texto com entidades custom_emoji ou figurinha)."""
        if state == "admin_emoji_bulk":
            found = extract_custom_emojis_from_update(
                ctx.text, ctx.entities, ctx.sticker)
            if not found:
                return ctx.show(
                    "⚠️ Nenhum <b>emoji Premium animado</b> detectado nessa mensagem.\n"
                    "Envie usando os emojis personalizados do Telegram Premium (não os comuns).",
                    [[("⬅️ Voltar", "a:emojis")]])
            mapping = self.master_emoji_map()
            added = []
            for alt, cid in found:
                key = _normalize_emoji_key(alt)
                mapping[key] = {"id": cid, "alt": key}
                added.append(key)
            self._save_master_emoji_map(mapping)
            self.db.set("master_emoji_enabled", "1")
            self.db.clear_session("master", 0, ctx.user_id)
            return self._master_emoji_home(
                ctx,
                note=f"✅ <b>{len(added)} emoji(s) salvo(s)</b> e sistema ativado: "
                     + " ".join(added[:20]))
        if state == "admin_emoji_one":
            try:
                idx = int(data.get("idx", 0))
                icon = MASTER_EMOJI_ICONS[idx]
            except (IndexError, ValueError, TypeError):
                self.db.clear_session("master", 0, ctx.user_id)
                return self._master_emoji_home(ctx)
            found = extract_custom_emojis_from_update(
                ctx.text, ctx.entities, ctx.sticker)
            if not found:
                return ctx.show(
                    f"⚠️ Envie um <b>emoji Premium animado</b> ou <b>figurinha de emoji</b> para substituir {icon}.",
                    [[("⬅️ Cancelar", f"a:emj:list:{idx // ICONS_PER_PAGE}")]])
            alt, cid = found[0]
            mapping = self.master_emoji_map()
            mapping[icon] = {"id": cid, "alt": alt or icon}
            self._save_master_emoji_map(mapping)
            self.db.set("master_emoji_enabled", "1")
            self.db.clear_session("master", 0, ctx.user_id)
            return self._master_emoji_home(
                ctx, note=f"✅ Ícone {icon} atualizado e emojis animados ativados!")
        if state == "admin_emoji_import":
            try:
                raw = json.loads(ctx.text or "")
            except Exception:
                return ctx.show(
                    "⚠️ Código inválido. Envie o JSON exato gerado em <b>📤 Exportar código</b>.",
                    [[("⬅️ Voltar", "a:emojis")]])
            if not isinstance(raw, dict):
                return ctx.show(
                    "⚠️ O código precisa ser um objeto JSON válido.",
                    [[("⬅️ Voltar", "a:emojis")]])
            mapping = self.master_emoji_map()
            count = 0
            for k, v in raw.items():
                if not isinstance(k, str) or not isinstance(v, dict):
                    continue
                cid = str(v.get("id") or "")
                alt = str(v.get("alt") or k)
                if cid.isdigit() and len(k) <= 24 and len(alt) <= 24:
                    mapping[k] = {"id": cid, "alt": alt}
                    count += 1
            if not count:
                return ctx.show(
                    "⚠️ Nenhum emoji válido encontrado nesse código.",
                    [[("⬅️ Voltar", "a:emojis")]])
            self._save_master_emoji_map(mapping)
            self.db.set("master_emoji_enabled", "1")
            self.db.clear_session("master", 0, ctx.user_id)
            return self._master_emoji_home(
                ctx, note=f"✅ <b>{count} emoji(s) importado(s)</b> e ativados!")
        return None

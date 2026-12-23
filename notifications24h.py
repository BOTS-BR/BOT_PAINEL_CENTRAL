"""Notificações 24H (TEXTO) exclusivas do Bot Principal (Central de Contratação).

Cada contratação — real ou simulada 24H — envia exatamente 2 notificações
em texto no canal do bot principal, com o MESMO número de pedido:
  1) Novo bot gerado (qual bot, data/hora, aguardando pagamento da taxa)
  2) Novo bot contratado com sucesso (taxa única paga, ativação permanente)

Os bots dos clientes (tenants) NÃO possuem 24H nem automações simuladas.
"""
import json
import random
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .catalog import BOT_TYPES, modules_label
from .common import esc, money
from .db import iso_of, parse_iso
from .telegram import TelegramError

SP_TZ = ZoneInfo("America/Sao_Paulo")

FIXED_CYCLE_PRESETS = {
    "h1": ("De 1 em 1 hora (24x/dia)", [f"{h:02d}:00" for h in range(24)]),
    "h2": ("De 2 em 2 horas (12x/dia)", [f"{h:02d}:00" for h in range(0, 24, 2)]),
    "h3": ("De 3 em 3 horas (8x/dia)", [f"{h:02d}:00" for h in range(0, 24, 3)]),
    "h4": ("De 4 em 4 horas (6x/dia)", [f"{h:02d}:00" for h in range(0, 24, 4)]),
    "h6": ("De 6 em 6 horas (4x/dia)", ["00:00", "06:00", "12:00", "18:00"]),
    "com": ("Comercial (08h, 14h, 19h30)", ["08:00", "14:00", "19:30"]),
}

DEFAULT_MASTER_24H = {
    "enabled": False,
    "paused": False,
    "spawn_mode": "interval",  # interval (aleatório natural) | fixed
    "spawn_min_m": 25,
    "spawn_max_m": 55,
    "fixed_times": ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "20:00", "22:00"],
    "pay_delay_min_m": 35,
    "pay_delay_max_m": 95,
    "unpaid_chance": 20,
    "queue_cap": 150,
    "types": ["store", "recarga", "gigas", "sim", "trio", "completo"],
    "next_spawn_at": "",
    "last_fixed_slot": "",
}


def _fmt_sp_datetime(dt=None):
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(SP_TZ).strftime("%d/%m/%Y às %H:%M")


def _fmt_minutes(minutes):
    m = max(0, int(minutes or 0))
    if m < 60:
        return f"{m} min"
    h, rem = divmod(m, 60)
    return f"{h}h" if rem == 0 else f"{h}h{rem:02d}m"


def _fmt_window(lo, hi):
    if int(lo) == int(hi):
        return f"{_fmt_minutes(lo)} fixo"
    return f"{_fmt_minutes(lo)}–{_fmt_minutes(hi)}"


def _parse_times_list(raw):
    found = re.findall(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", str(raw or ""))
    return sorted({f"{int(h):02d}:{int(m):02d}" for h, m in found})


def format_bot_created_text(order_num, bot_label, dt_str):
    """Notificação 1 no canal principal (real e 24H): bot gerado."""
    return (
        "🤖 <b>Novo bot gerado!</b>\n\n"
        f"🧾 Pedido: <b>#{order_num}</b>\n"
        f"📦 Qual bot: <b>{esc(bot_label)}</b>\n"
        f"📅 Data e hora: {esc(dt_str)}\n"
        "⏳ Status: Aguardando pagamento da taxa obrigatória\n\n"
        "Crie o seu bot de vendas em minutos aqui no bot principal! 🚀"
    )


def format_bot_paid_text(order_num, bot_label, fee_cents, dt_str):
    """Notificação 2 no canal principal (real e 24H): taxa paga e ativado permanente."""
    return (
        "🎉 <b>Novo bot contratado com sucesso!</b>\n\n"
        f"🧾 Pedido: <b>#{order_num}</b>\n"
        f"🤖 Qual bot: <b>{esc(bot_label)}</b>\n"
        f"💰 Taxa única paga: <b>{money(fee_cents)}</b>\n"
        f"📅 Data e hora: {esc(dt_str)}\n"
        "💎 Status: <b>Ativação permanente</b>, sem mensalidade!\n\n"
        "Quer o seu também? Chame o bot principal e crie em minutos! 🚀"
    )


class MasterNotifications24HMixin:
    # --- armazenamento em settings (somente bot principal) ------------------
    def _mjson_get(self, key, default):
        raw = self.db.get(key)
        if not raw:
            return dict(default) if isinstance(default, dict) else list(default)
        try:
            data = json.loads(raw)
        except Exception:
            return dict(default) if isinstance(default, dict) else list(default)
        if isinstance(default, dict) and isinstance(data, dict):
            merged = dict(default)
            merged.update(data)
            return merged
        if isinstance(default, list) and isinstance(data, list):
            return data
        return dict(default) if isinstance(default, dict) else list(default)

    def _mjson_set(self, key, value):
        self.db.set(key, json.dumps(value, ensure_ascii=False))

    def _m24_cfg(self):
        return self._mjson_get("master_notify_24h_cfg", DEFAULT_MASTER_24H)

    def _save_m24_cfg(self, cfg):
        self._mjson_set("master_notify_24h_cfg", cfg)

    def _m24_jobs(self):
        return self._mjson_get("master_notify_24h_jobs", [])

    def _save_m24_jobs(self, jobs):
        self._mjson_set("master_notify_24h_jobs", jobs[-300:])

    def _m24_history(self):
        return self._mjson_get("master_notify_24h_history", [])

    def _push_m24_history(self, entry):
        hist = self._m24_history()
        hist.append(entry)
        self._mjson_set("master_notify_24h_history", hist[-60:])

    # --- numeração unificada (bots reais + 24H no bot principal) ------------
    def next_master_order_number(self):
        with self.db.lock:
            offset = int(self.db.get("master_order_offset", "0") or 0)
            seq = int(self.db.get("master_order_seq", "0") or 0)
            nxt = max(seq, offset) + 1
            self.db.set("master_order_seq", str(nxt))
            return nxt

    def master_order_number_for_tenant(self, tenant_id):
        mapping = self._mjson_get("master_order_map", {})
        key = str(tenant_id)
        if key in mapping:
            return int(mapping[key])
        num = self.next_master_order_number()
        mapping[key] = num
        if len(mapping) > 1000:
            keys = sorted(mapping.keys(), key=lambda x: int(x))[-1000:]
            mapping = {k: mapping[k] for k in keys}
        self._mjson_set("master_order_map", mapping)
        return num

    def reset_master_order_sequence(self, start=0):
        start = max(0, int(start))
        self.db.set("master_order_offset", str(start))
        self.db.set("master_order_seq", str(start))
        self._mjson_set("master_order_map", {})

    # --- envio no canal principal -------------------------------------------
    def _post_master_channel(self, text):
        ch = self.channel()
        if not ch:
            return False
        try:
            self.send_master_decorated(ch, text)
            return True
        except TelegramError:
            return False

    def _notify_bot_created(self, tenant):
        """Notificação 1 real no canal principal quando um bot é criado."""
        if not tenant:
            return False
        order_num = self.master_order_number_for_tenant(tenant["id"])
        label = modules_label(tenant["modules"].split(","))
        dt_str = _fmt_sp_datetime(self.now())
        return self._post_master_channel(
            format_bot_created_text(order_num, label, dt_str))

    # --- motor 24H do bot principal (texto puro, 2 etapas, mesmo #Pedido) ---
    def _spawn_master_24h_bot(self, cfg=None, force=False):
        cfg = cfg if cfg is not None else self._m24_cfg()
        if not self.channel():
            return False
        cap = min(300, max(10, int(cfg.get("queue_cap", 150))))
        jobs = self._m24_jobs()
        if not force and len(jobs) >= cap:
            return False
        enabled_types = [k for k in (cfg.get("types") or []) if k in BOT_TYPES]
        if not enabled_types:
            enabled_types = list(BOT_TYPES.keys())
        type_key = random.choice(enabled_types)
        modules = BOT_TYPES[type_key][0]
        label = modules_label(modules)

        now = self.now()
        order_num = self.next_master_order_number()
        dt_str = _fmt_sp_datetime(now)
        fee_cents = self.fee_cents()

        ok = self._post_master_channel(
            format_bot_created_text(order_num, label, dt_str))
        if not ok:
            return False

        unpaid_chance = max(0, min(100, int(cfg.get("unpaid_chance", 20))))
        if unpaid_chance > 0 and random.randint(1, 100) <= unpaid_chance:
            self._push_m24_history({
                "order_num": order_num,
                "label": label,
                "paid_at": "",
                "unpaid": True,
            })
            return True

        d_lo = max(1, int(cfg.get("pay_delay_min_m", 35)))
        d_hi = max(d_lo, int(cfg.get("pay_delay_max_m", 95)))
        pay_at = now + timedelta(minutes=random.randint(d_lo, d_hi))
        jobs.append({
            "order_num": order_num,
            "type_key": type_key,
            "label": label,
            "fee_cents": fee_cents,
            "created_at": iso_of(now),
            "pay_at": iso_of(pay_at),
        })
        self._save_m24_jobs(jobs)
        return True

    def process_master_24h(self):
        """Avança fila 24H do bot principal (Step 1: bot gerado -> Step 2: pago/ativado)."""
        cfg = self._m24_cfg()
        if not cfg.get("enabled") or cfg.get("paused"):
            return 0
        if not self.channel():
            return 0
        now = self.now()
        sp_now = now.astimezone(SP_TZ)
        acted = 0

        # 1) SPAWN NÃO-BLOQUEANTE (Notificação 1: Bot gerado)
        mode = cfg.get("spawn_mode", "interval")
        should_spawn = False
        if mode == "fixed":
            times = _parse_times_list(",".join(cfg.get("fixed_times") or []))
            hhmm = sp_now.strftime("%H:%M")
            slot_key = f"{sp_now.date().isoformat()} {hhmm}"
            if hhmm in times and cfg.get("last_fixed_slot") != slot_key:
                cfg["last_fixed_slot"] = slot_key
                should_spawn = True
        else:
            next_spawn = parse_iso(cfg.get("next_spawn_at"))
            if not next_spawn or now >= next_spawn:
                should_spawn = True

        if should_spawn:
            spawned = self._spawn_master_24h_bot(cfg=cfg)
            if spawned and mode == "interval":
                lo = max(1, int(cfg.get("spawn_min_m", 25)))
                hi = max(lo, int(cfg.get("spawn_max_m", 55)))
                cfg["next_spawn_at"] = iso_of(now + timedelta(minutes=random.randint(lo, hi)))
            self._save_m24_cfg(cfg)
            if spawned:
                acted += 1

        # 2) CONCLUSÃO (Notificação 2: Taxa paga -> Bot ativado permanente, MESMO #Pedido)
        jobs = self._m24_jobs()
        if not jobs:
            return acted
        remaining = []
        changed = False
        dt_str = _fmt_sp_datetime(now)
        for job in jobs:
            pay_at = parse_iso(job.get("pay_at")) or now
            if now >= pay_at:
                self._post_master_channel(
                    format_bot_paid_text(
                        job["order_num"],
                        job["label"],
                        job.get("fee_cents", self.fee_cents()),
                        dt_str,
                    ))
                self._push_m24_history({
                    "order_num": job["order_num"],
                    "label": job["label"],
                    "paid_at": iso_of(now),
                })
                changed = True
                acted += 1
            else:
                remaining.append(job)
        if changed:
            self._save_m24_jobs(remaining)
        return acted

    # --- ADM do Bot Principal: Notificações 24H -----------------------------
    def _master_n24_route(self, ctx, cb):
        parts = cb.split(":")
        if cb == "a:notify24h":
            return self._master_n24_home(ctx)
        if cb == "a:n24:toggle":
            cfg = self._m24_cfg()
            cfg["enabled"] = not cfg.get("enabled", False)
            cfg["paused"] = False
            self._save_m24_cfg(cfg)
            return self._master_n24_home(ctx)
        if cb == "a:n24:pause":
            cfg = self._m24_cfg()
            cfg["paused"] = not cfg.get("paused", False)
            self._save_m24_cfg(cfg)
            return self._master_n24_home(ctx)
        if cb == "a:n24:trigger":
            ok = self._spawn_master_24h_bot(force=True)
            note = ("✅ Notificação 1 (Bot gerado) postada no canal! A Notificação 2 "
                    "(Taxa paga / Ativado permanente) sairá com o MESMO número de pedido."
                    if ok else "⚠️ Configure o canal principal (📣 Canal) antes de disparar.")
            return self._master_n24_home(ctx, note=note)
        if cb == "a:n24:preview":
            num = int(self.db.get("master_order_seq", "0") or 0) + 1
            sample_label = modules_label(["recarga", "gigas", "sim"])
            now_dt = _fmt_sp_datetime(self.now())
            later_dt = _fmt_sp_datetime(self.now() + timedelta(minutes=14))
            try:
                self.master_client().send_message(
                    ctx.user_id,
                    "🧪 <b>PRÉVIA 1/2 (somente você vê)</b>\n\n"
                    + format_bot_created_text(num, sample_label, now_dt))
                self.master_client().send_message(
                    ctx.user_id,
                    "🧪 <b>PRÉVIA 2/2 (somente você vê)</b>\n\n"
                    + format_bot_paid_text(num, sample_label, self.fee_cents(), later_dt))
            except TelegramError:
                pass
            return self._master_n24_home(
                ctx, note="🧪 Prévias 1/2 e 2/2 enviadas no seu privado (nada foi ao canal).")
        if cb == "a:n24:sched":
            return ctx.show(
                "⏱️ <b>Ritmo das Notificações 24H (Bot Principal)</b>\n\n"
                "Os horários são <b>aleatórios dentro da janela</b> (nunca cravados em hora cheia).\n"
                "Novos pedidos saem mesmo com outros ainda aguardando pagamento:",
                [[("25 a 55 min aleatório (padrão)", "a:n24:int:25:55")],
                 [("15 a 45 min aleatório", "a:n24:int:15:45")],
                 [("30 a 60 min aleatório", "a:n24:int:30:60")],
                 [("45 a 90 min aleatório", "a:n24:int:45:90")],
                 [("1h a 2h aleatório", "a:n24:int:60:120")],
                 [("🕐 Fixo: 1 em 1 hora (24x/dia)", "a:n24:fix:h1")],
                 [("🕐 Fixo: 2 em 2 horas (12x/dia)", "a:n24:fix:h2")],
                 [("🕐 Fixo: 3 em 3 horas (8x/dia)", "a:n24:fix:h3")],
                 [("🕐 Fixo: Comercial (08h, 14h, 19h30)", "a:n24:fix:com")],
                 [("✍️ Digitar intervalo (min)", "a:n24:intcust")],
                 [("✍️ Digitar horários fixos (HH:MM)", "a:n24:fixcust")],
                 [("⬅️ Voltar", "a:notify24h")]])
        if cb.startswith("a:n24:int:") and len(parts) == 5:
            cfg = self._m24_cfg()
            cfg["spawn_mode"] = "interval"
            cfg["spawn_min_m"] = max(1, int(parts[3]))
            cfg["spawn_max_m"] = max(cfg["spawn_min_m"], int(parts[4]))
            cfg["next_spawn_at"] = iso_of(
                self.now() + timedelta(minutes=random.randint(cfg["spawn_min_m"], cfg["spawn_max_m"])))
            self._save_m24_cfg(cfg)
            return self._master_n24_home(ctx)
        if cb.startswith("a:n24:fix:") and len(parts) == 4:
            preset = FIXED_CYCLE_PRESETS.get(parts[3])
            if preset:
                cfg = self._m24_cfg()
                cfg["spawn_mode"] = "fixed"
                cfg["fixed_times"] = list(preset[1])
                self._save_m24_cfg(cfg)
            return self._master_n24_home(ctx)
        if cb == "a:n24:intcust":
            self.db.set_session("master", 0, ctx.user_id, "admin_n24_int", {})
            return ctx.show("✍️ Envie intervalo mínimo e máximo em <b>minutos</b>.\n\nExemplo: <code>30 60</code>")
        if cb == "a:n24:fixcust":
            self.db.set_session("master", 0, ctx.user_id, "admin_n24_fix", {})
            return ctx.show("✍️ Envie os horários fixos (Brasília) separados por vírgula.\n\nExemplo: <code>09:00, 12:00, 15:00, 19:00</code>")
        if cb == "a:n24:delay":
            return ctx.show(
                "⏳ <b>Tempo entre Bot Gerado → Pagamento da Taxa</b>\n\n"
                "Quanto tempo depois da Notificação 1 sai a Notificação 2 "
                "(Ativação permanente com o MESMO número de pedido):",
                [[("35 a 95 min (padrão intercalado)", "a:n24:dset:35:95")],
                 [("20 a 60 min", "a:n24:dset:20:60")],
                 [("15 a 45 min", "a:n24:dset:15:45")],
                 [("45 a 120 min", "a:n24:dset:45:120")],
                 [("10 a 30 min (mais rápido)", "a:n24:dset:10:30")],
                 [("✍️ Digitar tempo personalizado (min)", "a:n24:dcust")],
                 [("⬅️ Voltar", "a:notify24h")]])
        if cb.startswith("a:n24:dset:") and len(parts) == 5:
            cfg = self._m24_cfg()
            cfg["pay_delay_min_m"] = max(1, int(parts[3]))
            cfg["pay_delay_max_m"] = max(cfg["pay_delay_min_m"], int(parts[4]))
            self._save_m24_cfg(cfg)
            return self._master_n24_home(ctx)
        if cb == "a:n24:dcust":
            self.db.set_session("master", 0, ctx.user_id, "admin_n24_delay", {})
            return ctx.show("✍️ Envie mínimo e máximo em <b>minutos</b>.\n\nExemplo: <code>10 30</code>")
        if cb == "a:n24:unpaid":
            cur = max(0, min(100, int(self._m24_cfg().get("unpaid_chance", 20))))
            return ctx.show(
                "🎲 <b>Chance de bot não pago (24H)</b>\n\n"
                f"Atual: <b>{cur}%</b>\n\n"
                "Quando cair nessa chance, o bot posta apenas a "
                "<b>Notificação 1 (Novo bot gerado)</b> e não paga a taxa — "
                "fica registrado no histórico como <i>(só gerou / não pagou)</i>, "
                "deixando a sequência ainda mais natural.",
                [[("0% (todos pagam)", "a:n24:uset:0"), ("10%", "a:n24:uset:10")],
                 [("15%", "a:n24:uset:15"), ("20% (padrão)", "a:n24:uset:20")],
                 [("30%", "a:n24:uset:30"), ("40%", "a:n24:uset:40")],
                 [("✍️ Digitar % personalizada", "a:n24:ucust")],
                 [("⬅️ Voltar", "a:notify24h")]])
        if cb.startswith("a:n24:uset:") and len(parts) == 4:
            pct = max(0, min(100, int(parts[3])))
            cfg = self._m24_cfg()
            cfg["unpaid_chance"] = pct
            self._save_m24_cfg(cfg)
            return self._master_n24_home(
                ctx, note=f"🎲 Chance de não pago ajustada para <b>{pct}%</b>.")
        if cb == "a:n24:ucust":
            self.db.set_session("master", 0, ctx.user_id, "admin_n24_unpaid", {})
            return ctx.show(
                "🎲 Envie a chance de <b>não pago</b> em porcentagem (0 a 100).\n\n"
                "Exemplo: <code>20</code> (significa 20% só geram e não pagam).")
        if cb == "a:n24:types":
            cfg = self._m24_cfg()
            active = set(cfg.get("types") or list(BOT_TYPES.keys()))
            rows = [[(f"{'🟢' if k in active else '⚪'} {label}", f"a:n24:typ:{k}")]
                    for k, (_, label) in BOT_TYPES.items()]
            rows.append([("⬅️ Voltar", "a:notify24h")])
            return ctx.show("🤖 <b>Tipos de bot nas Notificações 24H</b>", rows)
        if cb.startswith("a:n24:typ:") and len(parts) == 4:
            k = parts[3]
            if k in BOT_TYPES:
                cfg = self._m24_cfg()
                active = set(cfg.get("types") or list(BOT_TYPES.keys()))
                if k in active and len(active) > 1:
                    active.remove(k)
                else:
                    active.add(k)
                cfg["types"] = sorted(active)
                self._save_m24_cfg(cfg)
            return self._master_n24_route(ctx, "a:n24:types")
        if cb == "a:n24:queue":
            jobs = self._m24_jobs()
            hist = self._m24_history()
            unpaid_count = sum(1 for h in hist if h.get("unpaid"))
            lines = [f"📋 <b>Fila aguardando pagamento ({len(jobs)})</b>"]
            for j in jobs[-12:]:
                when = _fmt_sp_datetime(parse_iso(j.get("pay_at"))) if j.get("pay_at") else "-"
                lines.append(f"• Pedido #{j['order_num']} — {esc(j['label'])} → paga ~{when}")
            if not jobs:
                lines.append("Nenhum bot aguardando pagamento na fila.")
            paid_count = len(hist) - unpaid_count
            lines.append(f"\n📊 <b>Histórico recente ({paid_count} pagos • {unpaid_count} não pagos)</b>")
            for h in hist[-10:]:
                if h.get("unpaid"):
                    lines.append(f"• Pedido #{h['order_num']} — {esc(h['label'])} (só gerou / não pagou)")
                else:
                    lines.append(f"• Pedido #{h['order_num']} — {esc(h['label'])} ✅ pago")
            return ctx.show("\n".join(lines), [[("⬅️ Notificações 24H", "a:notify24h")]])
        if cb == "a:n24:resetseq":
            self.reset_master_order_sequence(0)
            return self._master_n24_home(ctx, note="🔢 Numeração unificada (reais + 24H) reiniciada em #1.")
        if cb == "a:n24:setseq":
            self.db.set_session("master", 0, ctx.user_id, "admin_n24_seq", {})
            return ctx.show("🔢 Envie o último número já usado (o próximo será +1).\n\nExemplo: <code>100</code> (próximo bot será #101).")
        if cb == "a:n24:clear":
            self._save_m24_jobs([])
            self._mjson_set("master_notify_24h_history", [])
            return self._master_n24_home(ctx, note="🗑️ Fila e histórico 24H limpos.")
        return None

    def _master_n24_text(self, ctx, state, data):
        db, text = self.db, ctx.text
        if state == "admin_n24_int":
            nums = [int(x) for x in re.findall(r"\d+", text)]
            if len(nums) < 2:
                return ctx.show("Envie mínimo e máximo em minutos. Ex.: <code>30 60</code>")
            cfg = self._m24_cfg()
            cfg["spawn_mode"] = "interval"
            cfg["spawn_min_m"] = max(1, min(1440, nums[0]))
            cfg["spawn_max_m"] = max(cfg["spawn_min_m"], min(1440, nums[1]))
            cfg["next_spawn_at"] = iso_of(self.now() + timedelta(minutes=cfg["spawn_min_m"]))
            self._save_m24_cfg(cfg)
            db.clear_session("master", 0, ctx.user_id)
            return self._master_n24_home(ctx)
        if state == "admin_n24_delay":
            nums = [int(x) for x in re.findall(r"\d+", text)]
            if len(nums) < 2:
                return ctx.show("Envie mínimo e máximo em minutos. Ex.: <code>10 30</code>")
            cfg = self._m24_cfg()
            cfg["pay_delay_min_m"] = max(1, min(1440, nums[0]))
            cfg["pay_delay_max_m"] = max(cfg["pay_delay_min_m"], min(1440, nums[1]))
            self._save_m24_cfg(cfg)
            db.clear_session("master", 0, ctx.user_id)
            return self._master_n24_home(ctx)
        if state == "admin_n24_fix":
            times = _parse_times_list(text)
            if not times:
                return ctx.show("Nenhum horário válido. Ex.: <code>09:00, 12:00, 18:00</code>")
            cfg = self._m24_cfg()
            cfg["spawn_mode"] = "fixed"
            cfg["fixed_times"] = times
            self._save_m24_cfg(cfg)
            db.clear_session("master", 0, ctx.user_id)
            return self._master_n24_home(ctx)
        if state == "admin_n24_unpaid":
            nums = re.findall(r"\d+", text)
            if not nums:
                return ctx.show("Envie um número de 0 a 100. Ex.: <code>20</code>")
            pct = max(0, min(100, int(nums[0])))
            cfg = self._m24_cfg()
            cfg["unpaid_chance"] = pct
            self._save_m24_cfg(cfg)
            db.clear_session("master", 0, ctx.user_id)
            return self._master_n24_home(
                ctx, note=f"🎲 Chance de não pago ajustada para <b>{pct}%</b>.")
        if state == "admin_n24_seq":
            nums = re.findall(r"\d+", text)
            if not nums:
                return ctx.show("Envie um número. Ex.: <code>100</code>")
            self.reset_master_order_sequence(int(nums[0]))
            db.clear_session("master", 0, ctx.user_id)
            return self._master_n24_home(ctx, note=f"🔢 Próximo pedido será #{int(nums[0]) + 1}.")
        return None

    def _master_n24_home(self, ctx, note=""):
        cfg = self._m24_cfg()
        jobs = self._m24_jobs()
        seq = int(self.db.get("master_order_seq", "0") or 0)
        status = ("🟢 Ativa" if (cfg["enabled"] and not cfg["paused"])
                  else ("⏸️ Pausada" if cfg["paused"] else "⛔ Desligada"))
        ritmo = (f"Horários fixos ({len(cfg.get('fixed_times') or [])}/dia)"
                 if cfg.get("spawn_mode") == "fixed"
                 else _fmt_window(cfg.get("spawn_min_m", 25), cfg.get("spawn_max_m", 55)))
        delay = _fmt_window(cfg.get("pay_delay_min_m", 35), cfg.get("pay_delay_max_m", 95))
        unpaid = max(0, min(100, int(cfg.get("unpaid_chance", 20))))
        ch = self.channel() or "não configurado"
        text = (
            "🔁 <b>NOTIFICAÇÕES 24H — BOT PRINCIPAL (TEXTO)</b>\n\n"
            + (f"{note}\n\n" if note else "")
            + f"Status: <b>{status}</b>\n"
            f"Canal: <b>{esc(ch)}</b>\n"
            f"Ritmo (Bot gerado): <b>{ritmo}</b>\n"
            f"Tempo até pagar taxa: <b>{delay}</b>\n"
            f"Chance de não pago: <b>{unpaid}%</b>\n"
            f"Último nº de pedido (reais + 24H): <b>#{seq}</b>\n"
            f"Aguardando pagamento na fila: <b>{len(jobs)}/{cfg.get('queue_cap', 150)}</b>\n\n"
            "Cada bot envia 2 notificações em texto no canal:\n"
            "1️⃣ Novo bot gerado (qual bot, data/hora, nº do pedido)\n"
            "2️⃣ Taxa paga e ativado permanente (mesmo nº do pedido)\n"
            "<i>(Na chance de não pago, envia só a etapa 1 e registra no histórico.)</i>"
        )
        rows = [
            [("⛔ Desligar Notificações 24H" if cfg["enabled"] else "🟢 Ativar Notificações 24H", "a:n24:toggle")],
            [("▶️ Retomar" if cfg["paused"] else "⏸️ Pausar", "a:n24:pause")],
            [("⏱️ Ritmo / Horários Fixos 24H", "a:n24:sched")],
            [("⏳ Tempo Bot Gerado → Taxa Paga", "a:n24:delay")],
            [(f"🎲 Chance de não pago ({unpaid}%)", "a:n24:unpaid")],
            [("🤖 Tipos de Bot (Store, Recargas, Trio...)", "a:n24:types")],
            [("🧪 Ver Prévia dos 2 Comprovantes (DM)", "a:n24:preview")],
            [("⚡ Disparar 1 Bot Agora no Canal", "a:n24:trigger")],
            [(f"📋 Fila e Histórico ({len(jobs)})", "a:n24:queue")],
            [("🔢 Definir Número Inicial do Pedido", "a:n24:setseq")],
            [("🔄 Reiniciar Numeração em #1", "a:n24:resetseq")],
            [("🗑️ Limpar Fila e Histórico", "a:n24:clear")],
            [("⬅️ Voltar ao ADM", "a:home")],
        ]
        return ctx.show(text, rows)

"""Tipos de bot, módulos combináveis e catálogo inicial de cada módulo."""

MODULES = {
    "store": "🛍️ Store (telas, streaming, assinaturas)",
    "recarga": "📱 Recargas de crédito",
    "gigas": "🌐 Gigas de internet",
    "sim": "📲 eSIM (chip virtual)",
}

BOT_TYPES = {
    "store": (["store"], "🛍️ Bot Store"),
    "recarga": (["recarga"], "📱 Bot de Recargas"),
    "gigas": (["gigas"], "🌐 Bot de Gigas"),
    "sim": (["sim"], "📲 Bot eSIM (chip virtual)"),
    "trio": (["recarga", "gigas", "sim"], "🔥 Trio: Recargas + Gigas + eSIM"),
    "completo": (["store", "recarga", "gigas", "sim"], "👑 Completo: todos os módulos"),
}

OPERATORS = ["Vivo", "Claro", "Tim"]


def modules_label(modules):
    return " + ".join(MODULES.get(m, m).split(" ", 1)[-1].split(" (")[0] for m in modules)


def seed_catalog(db, tenant_id, modules):
    """Produtos iniciais editáveis pelo dono (sem estoque)."""
    rows = []
    if "store" in modules:
        for cat in ("🎬 Streaming", "🎵 Música", "🎮 Jogos", "🎁 Gift Cards"):
            rows.append(("store", cat, f"Exemplo {cat.split(' ', 1)[-1]} — edite no painel",
                         "Produto de exemplo. Edite nome, preço e adicione "
                         "estoque no painel de controle do seu bot.",
                         1000, "auto", "", "", 0, 0))
    if "recarga" in modules:
        for op in OPERATORS:
            for value in (1000, 1500, 2000, 3000, 5000):
                rows.append(("recarga", op, f"Recarga {op} R$ {value // 100}",
                             "Crédito direto no número informado.", value, "manual",
                             op, "30 dias", value, 1))
    if "gigas" in modules:
        for op in OPERATORS:
            for name, price, validity in (("5GB", 590, "24 horas"), ("15GB", 890, "15 dias"),
                                          ("30GB", 1690, "30 dias"), ("60GB", 2290, "30 dias")):
                rows.append(("gigas", op, f"{op} {name}", "Pacote de internet móvel.",
                             price, "manual", op, validity, 0, 1))
    if "sim" in modules:
        for op, plans in (("Tim", (("35GB", 2990),)),
                          ("Vivo", (("60GB", 3990), ("80GB", 4990))),
                          ("Claro", (("100GB", 5990),))):
            for plan, price in plans:
                rows.append(("sim", op, f"eSIM {op} {plan} — 30 dias",
                             f"Chip virtual (eSIM) {op} com {plan} por "
                             "30 dias, ativado por QR Code ou código de "
                             "ativação. DDDs disponíveis: informe o DDD "
                             "desejado na compra (sujeito ao estoque). "
                             "Só funciona em aparelhos compatíveis "
                             "com eSIM. Preço editável no /admin.",
                             price, "auto", op, "30 dias", 0, 1))
    for module, cat, name, desc, price, delivery, op, validity, recharge, active in rows:
        db.x("INSERT OR IGNORE INTO categories(tenant_id,module,name,created_at) "
             "VALUES(?,?,?,datetime('now'))", (tenant_id, module, cat))
        db.x("INSERT INTO products(tenant_id,module,category,name,description,price,delivery,"
             "operator,validity,recharge_amount,active) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (tenant_id, module, cat, name, desc, price, delivery, op, validity, recharge, active))

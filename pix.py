"""Adaptadores de pagamento Pix: MisticPay, Mercado Pago e WyzeCash.

Somente estes três provedores são suportados. As credenciais são sempre
fornecidas pelo dono do bot (cada cliente usa a propria conta) e nunca
aparecem em mensagens de erro.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

import httpx

__all__ = ["GATEWAYS", "PixError", "create_charge", "check_paid", "needs_payer"]

# chave -> (nome de exibição, campos de credencial exigidos)
GATEWAYS = {
    "MISTIC": ("MisticPay", ("clientId", "clientSecret")),
    "MERCADO": ("Mercado Pago", ("accessToken",)),
    "WYZE": ("WyzeCash", ("apiKey",)),
}

_TIMEOUT = 15.0

_MISTIC_BASE = "https://api.misticpay.com/api"
_MERCADO_BASE = "https://api.mercadopago.com"
_WYZE_BASE = "https://api.wyzecash.com.br/v1"


class PixError(Exception):
    """Erro ao criar ou consultar uma cobrança Pix (mensagem em português)."""


def needs_payer(gateway) -> str:
    """O que o provedor exige do pagador: 'name_doc', 'email' ou 'none'."""
    key = _gateway_key(gateway)
    if key == "MISTIC":
        return "name_doc"
    if key == "MERCADO":
        return "email"
    return "none"


def create_charge(
    gateway,
    creds: dict,
    ref,
    amount_cents,
    description,
    payer_name="",
    payer_doc="",
    payer_email="",
    webhook_url="",
) -> tuple[str, str]:
    """Cria uma cobrança Pix e devolve (external_id, copy_paste).

    Levanta PixError (sem vazar credencial) em qualquer falha.
    """
    key = _gateway_key(gateway)
    ref = str(ref or "").strip()
    if not ref:
        raise PixError("Referência do pagamento não informada.")
    amount_cents = _valid_amount_cents(amount_cents)
    description = str(description or "").strip() or "Pagamento Pix"
    creds = _valid_creds(key, creds)

    if key == "MISTIC":
        external_id, copy_paste = _mistic_create(
            creds, ref, amount_cents, description, payer_name, payer_doc, webhook_url
        )
    elif key == "MERCADO":
        external_id, copy_paste = _mercado_create(
            creds, ref, amount_cents, payer_email
        )
    else:
        external_id, copy_paste = _wyze_create(creds, ref, amount_cents, description)

    external_id = str(external_id or "").strip()
    copy_paste = str(copy_paste or "").strip()
    if not external_id:
        raise PixError("O provedor Pix não retornou o identificador da cobrança.")
    if not copy_paste.startswith("000201"):
        raise PixError("O provedor Pix não retornou um codigo Pix copia e cola válido.")
    return external_id, copy_paste


def check_paid(gateway, creds, ref, external_id, amount_cents, description="") -> bool:
    """Confere se a cobrança foi paga exatamente como criada.

    Retorna False em qualquer divergencia (status, valor, referência,
    método, estorno etc..). PixError somente em falha de conexão/HTTP.
    """
    try:
        key = _gateway_key(gateway)
        amount_cents = _valid_amount_cents(amount_cents)
        creds = _valid_creds(key, creds)
    except PixError:
        return False

    ref = str(ref or "").strip()
    external_id = str(external_id or "").strip()
    if not ref and not external_id:
        return False

    if key == "MISTIC":
        return _mistic_check(creds, ref, external_id, amount_cents)
    if key == "MERCADO":
        return _mercado_check(creds, ref, external_id, amount_cents)
    return _wyze_check(creds, ref, external_id, amount_cents)


# ---------------------------------------------------------------------------
# Validação / utilidades
# ---------------------------------------------------------------------------

def _gateway_key(gateway) -> str:
    key = str(gateway or "").strip().upper()
    if key not in GATEWAYS:
        raise PixError("Provedor Pix não suportado. Use MisticPay, Mercado Pago ou WyzeCash.")
    return key


def _valid_amount_cents(amount_cents) -> int:
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise PixError("Valor do pagamento inválido.")
    if amount_cents <= 0:
        raise PixError("O valor do pagamento deve ser maior que zero.")
    return amount_cents


def _valid_creds(key: str, creds) -> dict:
    if not isinstance(creds, dict):
        raise PixError("Credenciais do provedor Pix não configuradas.")
    nome, campos = GATEWAYS[key]
    limpas = {}
    for campo in campos:
        valor = str(creds.get(campo) or "").strip()
        if not valor:
            raise PixError(f"Credencial {campo} do {nome} não configurada.")
        limpas[campo] = valor
    if key == "MISTIC":
        # Somente o par atual pk_/sk_; o par legado ci_/cs_ é recusado.
        if limpas["clientId"].startswith("ci_") or limpas["clientSecret"].startswith("cs_"):
            raise PixError(
                "Credenciais legadas da MisticPay (ci_/cs_) não são aceitas. "
                "Use o par atual clientId pk_ e clientSecret sk_."
            )
        if not limpas["clientId"].startswith("pk_") or not limpas["clientSecret"].startswith("sk_"):
            raise PixError(
                "Credenciais da MisticPay inválidas: o clientId deve começar com pk_ "
                "e o clientSecret com sk_."
            )
    return limpas


def _reais(amount_cents: int) -> float:
    return round(amount_cents / 100, 2)


def _reais_str(amount_cents: int) -> str:
    return f"{amount_cents / 100:.2f}"


def _decimal(value):
    """Converte número/texto da API para Decimal; None se não for número."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None


def _valor_em_reais_confere(value, amount_cents: int) -> bool:
    numero = _decimal(value)
    return numero is not None and numero * 100 == amount_cents


def _valor_em_centavos_confere(value, amount_cents: int) -> bool:
    numero = _decimal(value)
    return numero is not None and numero == amount_cents


def _request(method: str, url: str, **kwargs):
    """Executa a chamada HTTP; devolve o JSON (dict).

    Falha de conexão, HTTP de erro ou JSON inválido viram PixError com
    mensagem generica em português, sem corpo da resposta nem credencial.
    """
    try:
        if method == "POST":
            response = httpx.post(url, timeout=_TIMEOUT, **kwargs)
        else:
            response = httpx.get(url, timeout=_TIMEOUT, **kwargs)
    except httpx.HTTPError:
        raise PixError(
            "Falha de conexão com o provedor Pix. Tente novamente em instantes."
        ) from None
    if response.status_code < 200 or response.status_code >= 300:
        raise PixError(
            f"O provedor Pix respondeu com erro (HTTP {response.status_code}). "
            "Verifique as credenciais e tente novamente."
        )
    try:
        data = response.json()
    except ValueError:
        raise PixError("O provedor Pix retornou uma resposta inválida.") from None
    if not isinstance(data, dict):
        raise PixError("O provedor Pix retornou uma resposta inválida.")
    return data


# ---------------------------------------------------------------------------
# MisticPay
# ---------------------------------------------------------------------------

def _mistic_create(creds, ref, amount_cents, description, payer_name, payer_doc, webhook_url):
    nome = str(payer_name or "").strip()
    documento = re.sub(r"\D", "", str(payer_doc or ""))
    if not nome:
        raise PixError("Informe o nome do pagador para gerar o Pix na MisticPay.")
    if len(documento) != 11:
        raise PixError("Informe o CPF do pagador com 11 dígitos para gerar o Pix na MisticPay.")
    data = _request(
        "POST",
        f"{_MISTIC_BASE}/transactions/create",
        auth=(creds["clientId"], creds["clientSecret"]),
        json={
            "amount": _reais(amount_cents),
            "payerName": nome,
            "payerDocument": documento,
            "transactionId": ref,
            "description": description,
            "projectWebhook": str(webhook_url or ""),
        },
    )
    inner = data.get("data")
    if not isinstance(inner, dict):
        raise PixError("A MisticPay não retornou os dados da cobrança.")
    return inner.get("transactionId"), inner.get("copyPaste")


def _mistic_check(creds, ref, external_id, amount_cents) -> bool:
    transaction_id = external_id or ref
    data = _request(
        "POST",
        f"{_MISTIC_BASE}/transactions/check",
        auth=(creds["clientId"], creds["clientSecret"]),
        json={"transactionId": transaction_id},
    )
    tx = data.get("transaction")
    if not isinstance(tx, dict):
        return False
    retornado = str(tx.get("transactionId") or "").strip()
    if retornado and retornado not in (external_id, ref):
        return False
    if str(tx.get("transactionState") or "").strip().upper() != "COMPLETO":
        return False
    if str(tx.get("transactionType") or "").strip().upper() != "DEPOSITO":
        return False
    return _valor_em_reais_confere(tx.get("value"), amount_cents)


# ---------------------------------------------------------------------------
# Mercado Pago
# ---------------------------------------------------------------------------

def _mercado_headers(creds, ref=None):
    headers = {
        "Authorization": f"Bearer {creds['accessToken']}",
        "Accept": "application/json",
    }
    if ref:
        headers["X-Idempotency-Key"] = ref
    return headers


def _mercado_create(creds, ref, amount_cents, payer_email):
    email = str(payer_email or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise PixError("Informe um e-mail válido do pagador para gerar o Pix no Mercado Pago.")
    valor = _reais_str(amount_cents)
    data = _request(
        "POST",
        f"{_MERCADO_BASE}/v1/orders",
        headers=_mercado_headers(creds, ref),
        json={
            "type": "online",
            "processing_mode": "automatic",
            "total_amount": valor,
            "external_reference": ref,
            "transactions": {
                "payments": [
                    {
                        "amount": valor,
                        "payment_method": {"id": "pix", "type": "bank_transfer"},
                        "expiration_time": "PT30M",
                    }
                ]
            },
            "payer": {"email": email},
        },
    )
    pagamento = _mercado_primeiro_pagamento(data)
    método = pagamento.get("payment_method") if isinstance(pagamento, dict) else None
    qr_code = método.get("qr_code") if isinstance(método, dict) else None
    return data.get("id"), qr_code


def _mercado_primeiro_pagamento(order):
    if not isinstance(order, dict):
        return None
    transactions = order.get("transactions")
    if not isinstance(transactions, dict):
        return None
    payments = transactions.get("payments")
    if not isinstance(payments, list) or not payments:
        return None
    return payments[0] if isinstance(payments[0], dict) else None


def _mercado_check(creds, ref, external_id, amount_cents) -> bool:
    order_id = external_id or ref
    data = _request(
        "GET",
        f"{_MERCADO_BASE}/v1/orders/{order_id}",
        headers=_mercado_headers(creds),
    )
    retornado = str(data.get("id") or "").strip()
    if retornado and external_id and retornado != external_id:
        return False
    referência = str(data.get("external_reference") or "").strip()
    if referência and ref and referência != ref:
        return False
    if str(data.get("status") or "").strip().lower() != "processed":
        return False
    if str(data.get("status_detail") or "").strip().lower() != "accredited":
        return False

    pagamento = _mercado_primeiro_pagamento(data)
    if pagamento is None:
        return False
    if str(pagamento.get("status") or "").strip().lower() != "processed":
        return False
    if str(pagamento.get("status_detail") or "").strip().lower() != "accredited":
        return False
    método = pagamento.get("payment_method")
    if isinstance(método, dict):
        método_id = str(método.get("id") or "").strip().lower()
        if método_id and método_id != "pix":
            return False

    valores = [v for v in (data.get("total_amount"), pagamento.get("amount")) if v is not None]
    if not valores:
        return False
    return all(_valor_em_reais_confere(v, amount_cents) for v in valores)


# ---------------------------------------------------------------------------
# WyzeCash
# ---------------------------------------------------------------------------

def _wyze_headers(creds, ref=None):
    headers = {
        "Authorization": f"Bearer {creds['apiKey']}",
        "Accept": "application/json",
    }
    if ref:
        headers["Idempotency-Key"] = ref
    return headers


def _wyze_create(creds, ref, amount_cents, description):
    data = _request(
        "POST",
        f"{_WYZE_BASE}/payments",
        headers=_wyze_headers(creds, ref),
        json={
            "amount": amount_cents,
            "method": "pix",
            "description": f"{description} | ref:{ref}",
            "expiresInMinutes": 15,
        },
    )
    status = str(data.get("status") or "").strip().lower()
    if status and status != "pending":
        raise PixError("A WyzeCash retornou a cobrança com um status inesperado.")
    return data.get("id"), data.get("copyPaste")


def _wyze_check(creds, ref, external_id, amount_cents) -> bool:
    payment_id = external_id or ref
    data = _request(
        "GET",
        f"{_WYZE_BASE}/payments/{payment_id}",
        headers=_wyze_headers(creds),
    )
    retornado = str(data.get("id") or "").strip()
    if retornado and external_id and retornado != external_id:
        return False
    if str(data.get("status") or "").strip().lower() != "paid":
        return False
    if str(data.get("method") or "").strip().lower() != "pix":
        return False
    if not _valor_em_centavos_confere(data.get("amount"), amount_cents):
        return False
    descricao = str(data.get("description") or "")
    if not ref or not descricao.endswith(f" | ref:{ref}"):
        return False
    estornado = _decimal(data.get("refundedAmount"))
    if estornado is None or estornado != 0:
        return False
    if not str(data.get("paidAt") or "").strip():
        return False
    return True

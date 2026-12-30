"""Consulta administrativa de activos propios. Sin registro, OAuth ni cambios en Meta."""
import os
import re

from fastapi import APIRouter, HTTPException, Request

import client_auth
from config import META_BUSINESS_ID
from graph import GraphError, debug_token, graph, graph_list
from jobs import get_job
from meta_assets import normalize_whatsapp_number
from security import form_action, principal
from views import e, form, link, page

router = APIRouter()
TOKEN_ENV = "META_PORTFOLIO_SYSTEM_USER_TOKEN"
SCOPES = ("business_management", "whatsapp_business_management",
          "whatsapp_business_messaging")


def _id(value):
    value = str(value or "")
    return value if re.fullmatch(r"[0-9]+", value) else ""


def _phone(value):
    if not isinstance(value, str):
        return ""
    return normalize_whatsapp_number("+" + value.strip().lstrip("+"))


async def lookup_portfolio_number(token, business_id, requested_phone, expected_id=None):
    """Only disclose a unique match in the accessible owned WABAs; never persist it."""
    target = _phone(requested_phone)
    business_id = _id(business_id)
    if not target or not business_id or not token:
        return {"status": "incomplete"}

    try:
        # Verify that the configured credential belongs to the configured Meta app.
        await debug_token(token, SCOPES)
        accounts = await graph_list(
            f"{business_id}/owned_whatsapp_business_accounts", token, "id"
        )
        wabas = {_id(account.get("id")) for account in accounts}
        if "" in wabas:
            return {"status": "incomplete"}
        matches = set()
        for waba_id in sorted(wabas):
            phones = await graph_list(
                f"{waba_id}/phone_numbers", token, "id,display_phone_number"
            )
            for item in phones:
                phone_id = _id(item.get("id"))
                number = _phone(item.get("display_phone_number"))
                if not phone_id or not number:
                    return {"status": "incomplete"}
                if number == target:
                    matches.add((waba_id, phone_id))
        if not matches:
            return {"status": "not_found"}
        if len(matches) != 1:
            return {"status": "ambiguous"}
        waba_id, phone_id = next(iter(matches))
        if expected_id and str(expected_id) != phone_id:
            return {"status": "mismatch"}
        # Verify phone identity and optionally read the app / Cloud API flags.
        # A failure on this supplemental query does not assert Coexistence.
        coexistence = "not_validated"
        try:
            details = await graph("GET", phone_id, token, params={
                "fields": "id,is_on_biz_app,platform_type"
            })
            if str(details.get("id")) == phone_id:
                if details.get("is_on_biz_app") is True and details.get("platform_type") == "CLOUD_API":
                    coexistence = "reported_active"
                elif details.get("is_on_biz_app") is False:
                    coexistence = "reported_inactive"
        except GraphError:
            pass
        return {
            "status": "found", "waba_id": waba_id,
            "phone_number_id": phone_id, "coexistence": coexistence
        }
    except GraphError:
        # Do not include URLs, responses, tokens or unrelated asset identifiers.
        return {"status": "incomplete"}


async def _admin_job(owner, job_id):
    if owner != "admin":
        raise HTTPException(403, "Esta consulta es exclusiva del administrador de Oraneta.")
    job = await get_job(owner, job_id)
    if "whatsapp" not in job["fields"]:
        raise HTTPException(400, "Canal no solicitado.")
    if job["results"].get("whatsapp", {}).get("record_id"):
        raise HTTPException(409, "Ya existe una conexión local para esta solicitud.")
    if await client_auth.active_grant(owner, job_id, "whatsapp"):
        raise HTTPException(409, "Hay un enlace de autorización activo. Finalízalo o revócalo antes de consultar.")
    return job


def portfolio_control(job_id):
    return link(
        f"/onboarding/{job_id}/whatsapp/portfolio",
        "Vinculación asistida y consulta del portafolio"
    )


def _render(request, job_id, job, result=None):
    base = f"/onboarding/{job_id}/whatsapp/portfolio"
    business_id = _id(META_BUSINESS_ID)
    token_configured = bool(os.getenv(TOKEN_ENV, "").strip())
    content = (
        '<section><h2>WhatsApp Business</h2>'
        f'<p>{e(job["fields"]["whatsapp"])}</p>'
        '<p>Consulta de solo lectura de las cuentas propias de Oraneta. '
        'No registra números, no habilita la API ni sustituye la autorización del titular.</p>'
    )
    if business_id:
        url = f"https://business.facebook.com/latest/settings/whatsapp_accounts/?business_id={business_id}"
        content += (
            '<p>Si el número aún no está vinculado, utiliza la opción oficial de Meta '
            'solo para activos propios o cuando exista autorización legítima y el flujo de Meta lo permita. '
            'La verificación se realiza directamente en Meta; no solicites códigos al cliente.</p>'
            f'<a class="button" href="{e(url)}" target="_blank" rel="noopener noreferrer" '
            'referrerpolicy="no-referrer">Abrir cuentas de WhatsApp en Meta</a>'
        )
    if not business_id or not token_configured:
        content += '<p class="status">La consulta automática todavía requiere configurar la credencial administrativa de Meta en el servidor.</p>'
    else:
        content += form(request, base, "", "Consultar número en el portafolio")
    if result:
        status = result.get("status")
        messages = {
            "not_found": "No se encontró el número entre las cuentas propias visibles para esta credencial. No demuestra que el número sea inelegible.",
            "ambiguous": "Se encontró más de una coincidencia. No se puede identificar el activo de forma inequívoca.",
            "mismatch": "La coincidencia no corresponde al identificador esperado para esta solicitud.",
            "incomplete": "Meta no permitió completar la consulta. Revisa los permisos, los activos asignados y la credencial.",
        }
        if status == "found":
            modality = {
                "reported_active": "Meta informa app de WhatsApp Business y Cloud API; todavía falta confirmar el funcionamiento real.",
                "reported_inactive": "Meta informa que no está en la app de WhatsApp Business.",
                "not_validated": "Coexistence no confirmado por esta consulta."
            }.get(result.get("coexistence"), "Coexistence no confirmado por esta consulta.")
            content += (
                '<h2>Número localizado</h2>'
                f'<p>Phone Number ID: <strong>{e(result["phone_number_id"])}</strong></p>'
                f'<p>WABA ID: <strong>{e(result["waba_id"])}</strong></p>'
                f'<p class="status">{e(modality)}</p>'
                '<p>Identificadores consultados; no se ha creado una conexión local ni enviado mensajes.</p>'
            )
        else:
            content += f'<p class="status">{e(messages.get(status, messages["incomplete"]))}</p>'
    content += link(f"/onboarding/{job_id}", "Volver a verificación y autorización") + '</section>'
    return page(request, "Vinculación asistida de WhatsApp", content)


@router.get("/onboarding/{job_id}/whatsapp/portfolio")
async def portfolio_page(request: Request, job_id: str):
    job = await _admin_job(await principal(request), job_id)
    return _render(request, job_id, job)


@router.post("/onboarding/{job_id}/whatsapp/portfolio")
async def portfolio_consult(request: Request, job_id: str):
    owner, _ = await form_action(request)
    job = await _admin_job(owner, job_id)
    token = os.getenv(TOKEN_ENV, "").strip()
    if not token or not _id(META_BUSINESS_ID):
        return _render(request, job_id, job)
    result = await lookup_portfolio_number(
        token, META_BUSINESS_ID, job["fields"]["whatsapp"], job.get("expected_asset_id")
    )
    # Re-check current authorization and state before showing the result.
    current = await _admin_job(await principal(request), job_id)
    if current["fields"]["whatsapp"] != job["fields"]["whatsapp"]:
        raise HTTPException(409, "La solicitud cambió durante la consulta.")
    return _render(request, job_id, current, result)

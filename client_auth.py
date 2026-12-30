"""Invitaciones de autorización para los tres canales.

El enlace identifica una solicitud, nunca una sesión de administrador. El titular
inicia sesión directamente en Meta; solo el servidor recibe el código OAuth.
"""
import hashlib
import json
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from config import (BASE_URL, META_APP_ID, META_GRAPH_API_VERSION,
                    META_WA_CONFIG_ID, META_WA_COEX_CONFIG_ID)
from jobs import get_job, set_result
from oauth import build_login_url, generate_state
from oauth_store import redis_client, save_context, consume_state_context, STATE_TTL
from security import form_action, read_form, check_csrf, csrf
from token_crypto import encrypt_token, decrypt_token
from views import page, form, e, link

router = APIRouter()
CHANNELS = {"instagram": "Instagram Direct", "messenger": "Facebook Messenger",
            "whatsapp": "WhatsApp Business"}
WA_MODES = {"standard": "Cloud API estándar",
            "coexistence": "Coexistence: conservar WhatsApp Business App y conectar la API"}


def wa_config(mode):
    if mode not in WA_MODES:
        raise HTTPException(400, "Selecciona la modalidad de WhatsApp.")
    config = META_WA_COEX_CONFIG_ID if mode == "coexistence" else META_WA_CONFIG_ID
    if not config or not config.isdigit():
        raise HTTPException(503, "Falta la configuración de WhatsApp en Meta.")
    return config
LINK_TTL = 3600
RECORD_TTL = 86400
PREFIX = "oraneta:v2:invite:"
INVALID = "El enlace de autorización no está disponible. Solicita uno nuevo a Oraneta."


def _key(job, channel):
    return PREFIX + "grant:" + job + ":" + channel


def _pointer(digest):
    return PREFIX + "link:" + digest


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def matches(a, b):
    return (isinstance(a, str) and isinstance(b, str) and bool(a) and bool(b)
            and secrets.compare_digest(a.encode(), b.encode()))


async def _load(key):
    raw = await redis_client.get(key)
    return json.loads(raw) if raw else None


async def _store(grant):
    await redis_client.set(_key(grant["job"], grant["channel"]),
                           json.dumps(grant), ex=RECORD_TTL)


def _active(grant):
    return bool(grant and grant["status"] in ("pending", "started", "processing")
                and grant["deadline"] > time.time())


def _lock(job, channel):
    return redis_client.lock(_key(job, channel) + ":lock", timeout=60, blocking_timeout=5)


def _invalid():
    return HTTPException(400, INVALID)


async def _lookup(digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise _invalid()
    ref = await _load(_pointer(digest))
    if not ref or ref.get("channel") not in CHANNELS:
        raise _invalid()
    grant = await _load(_key(ref["job"], ref["channel"]))
    if (not grant or grant["owner"] != ref["owner"] or
            not matches(grant["digest"], digest) or
            not _active(grant) or grant["status"] != "pending"):
        raise _invalid()
    job = await get_job(grant["owner"], grant["job"])
    if (grant["channel"] not in job["fields"] or
            job["results"].get(grant["channel"], {}).get("record_id")):
        raise _invalid()
    return grant, job


async def active_grant(owner, job, channel):
    grant = await _load(_key(job, channel))
    return bool(grant and grant["owner"] == owner and _active(grant))


@router.post("/onboarding/{job_id}/invite/{channel}")
async def issue(request: Request, job_id: str, channel: str):
    owner, fields = await form_action(request)
    if channel not in CHANNELS:
        raise HTTPException(404, "Canal no disponible para autorización remota.")
    # Verifica la configuración sin iniciar sesión ni realizar llamadas a Meta.
    mode = None
    if channel == "whatsapp":
        mode = fields.get("mode")
        wa_config(mode)
    else:
        try:
            build_login_url(channel, "precheck")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    async with _lock(job_id, channel):
        job = await get_job(owner, job_id)
        if channel not in job["fields"]:
            raise HTTPException(400, "Canal no solicitado.")
        if job["results"].get(channel, {}).get("record_id"):
            raise HTTPException(400, "La cuenta ya está autorizada.")
        prior = await _load(_key(job_id, channel))
        if prior and prior["status"] == "processing" and _active(prior):
            raise HTTPException(409, "Meta está procesando la autorización. Actualiza el resultado antes de generar otro enlace.")
        token = secrets.token_urlsafe(32)
        digest = _digest(token)
        grant = {"owner": owner, "job": job_id, "channel": channel,
                 "digest": digest, "encrypted_link": encrypt_token(token),
                 "status": "pending", "deadline": time.time() + LINK_TTL}
        if mode:
            grant["mode"] = mode
        if prior:
            await redis_client.delete(_pointer(prior["digest"]))
        await _store(grant)
        await redis_client.set(_pointer(digest),
                               json.dumps({"owner": owner, "job": job_id, "channel": channel}),
                               ex=LINK_TTL)
    return RedirectResponse("/onboarding/" + job_id, 303)


async def admin_controls(request, owner, job_id, channel):
    grant = await _load(_key(job_id, channel))
    action = f"/onboarding/{job_id}/invite/{channel}"
    if grant and grant["owner"] != owner:
        raise HTTPException(404, "Solicitud no disponible.")
    html = ""
    if _active(grant):
        if grant["status"] == "pending":
            token = decrypt_token(grant["encrypted_link"])
            url = BASE_URL + "/client/connect/" + token
            element = "invite-" + channel
            minutes = max(1, int((grant["deadline"] - time.time() + 59) // 60))
            if channel == "whatsapp":
                html += f'<p>Modalidad del enlace: <strong>{e(WA_MODES[grant["mode"]])}</strong></p>'
            html += (f'<p class="status">Enlace pendiente de autorización. Vigencia restante: {minutes} min.</p>'
                     '<p>Compártelo únicamente con el titular de la cuenta. No necesitas su contraseña ni sus códigos de seguridad.</p>'
                     f'<label for="{element}">Enlace de autorización</label>'
                     f'<input id="{element}" value="{e(url)}" readonly>'
                     f'<button type="button" data-copy="{element}">Copiar enlace</button>'
                     f'<p id="{element}-feedback" role="status"></p>')
        elif grant["status"] == "started":
            html += '<p class="status">El cliente inició la autorización en Meta. Esperando el resultado.</p>'
        else:
            html += '<p class="status">Meta está procesando la autorización.</p>'
            return html + link("/onboarding/" + job_id, "Actualizar resultado")
    elif grant and grant["status"] in ("pending", "started", "processing"):
        html += '<p class="status">La autorización expiró. Genera otro enlace.</p>'
    fields = ""
    if channel == "whatsapp":
        selected = grant.get("mode") if grant else None
        fields = '<fieldset><legend>Modalidad</legend>'
        for mode, label in WA_MODES.items():
            checked = ' checked' if mode == selected else ''
            fields += (f'<label class="check"><input type="radio" name="mode" value="{e(mode)}"'
                       f'{checked} required> {e(label)}</label>')
        fields += '</fieldset><p>El titular confirmará la modalidad antes de continuar con Meta.</p>'
    html += form(request, action, fields, "Generar otro enlace" if grant else "Generar enlace de autorización")
    if grant:
        html += link("/onboarding/" + job_id, "Actualizar resultado")
    return html


@router.get("/client/connect/{token}")
async def open_link(request: Request, token: str):
    # Un GET puede ser una vista previa de correo/chat: no consume el enlace.
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise _invalid()
    digest = _digest(token)
    await _lookup(digest)
    request.session["client_invite_digest"] = digest
    return RedirectResponse("/client/authorize", 303)


@router.get("/client/authorize")
async def client_page(request: Request):
    grant, job = await _lookup(request.session.get("client_invite_digest"))
    channel = grant["channel"]
    if channel == "whatsapp":
        return page(request, "Autorizar WhatsApp Business",
                    f'<section id="wa" class="narrow" data-csrf="{e(csrf(request))}" '
                    f'data-app="{e(META_APP_ID)}" data-version="{e(META_GRAPH_API_VERSION)}">'
                    f'<p>Teléfono: <strong>{e(job["fields"][channel])}</strong></p>'
                    f'<p>Modalidad: <strong>{e(WA_MODES[grant["mode"]])}</strong></p>'
                    '<p>Oraneta solicita tu autorización para conectar este número. '
                    'Meta verificará el teléfono y solicitará los consentimientos correspondientes.</p>'
                    '<p>Introduce los códigos únicamente en Meta. No compartas contraseñas '
                    'ni códigos de seguridad con Oraneta.</p>'
                    '<label class="check"><input type="checkbox" id="wa-consent"> '
                    'Soy titular o estoy autorizado para conectar este número y acepto la modalidad indicada.</label>'
                    '<button type="button" id="wa-prepare">Preparar autorización</button>'
                    '<button type="button" id="wa-connect" disabled>Continuar con Meta</button>'
                    '<p id="wa-status" role="status" aria-live="polite">Confirma la modalidad para continuar.</p>'
                    '</section><script src="/static/whatsapp.js" defer></script>'
                    '<script src="https://connect.facebook.net/es_LA/sdk.js" defer></script>', nav=False)
    return page(request, "Autorizar cuenta",
                f'<section class="narrow"><h2>{e(CHANNELS[channel])}</h2>'
                f'<p><strong>{e(job["fields"][channel])}</strong></p>'
                '<p>Oraneta solicita tu autorización para conectar esta cuenta. '
                'Iniciarás sesión directamente en Meta y podrás revisar los permisos solicitados.</p>'
                '<p>No compartas contraseñas ni códigos de seguridad con Oraneta.</p>'
                + form(request, "/client/authorize", "", "Continuar con Meta")
                + '</section>', nav=False)


@router.post("/client/authorize")
async def start_remote(request: Request):
    f = await read_form(request)
    check_csrf(request, f.get("csrf"))
    digest = request.session.get("client_invite_digest")
    grant, _ = await _lookup(digest)
    if grant["channel"] == "whatsapp":
        raise _invalid()
    state, grant = await reserve_remote(request, digest, whatsapp=False)
    return RedirectResponse(build_login_url(grant["channel"], state), 303)


async def reserve_remote(request, digest, *, whatsapp):
    grant, _ = await _lookup(digest)
    if (grant["channel"] == "whatsapp") != whatsapp:
        raise _invalid()
    async with _lock(grant["job"], grant["channel"]):
        grant, job = await _lookup(digest)
        if (grant["channel"] == "whatsapp") != whatsapp:
            raise _invalid()
        state = generate_state()
        browser = secrets.token_urlsafe(32)
        try:
            if whatsapp:
                wa_config(grant["mode"])
            else:
                build_login_url(grant["channel"], state)
        except ValueError:
            raise _invalid() from None
        ctx = {"purpose": "remote", "owner": grant["owner"], "job": grant["job"],
               "channel": grant["channel"], "digest": digest, "browser": browser}
        if whatsapp:
            ctx.update(mode=grant["mode"], phone=job["fields"]["whatsapp"])
        if not await save_context(state, ctx):
            raise HTTPException(503, "No se pudo iniciar la autorización.")
        grant.update(status="started", deadline=time.time() + STATE_TTL)
        grant.pop("encrypted_link", None)
        await _store(grant)
        await redis_client.delete(_pointer(digest))
    request.session.pop("client_invite_digest", None)
    request.session.pop("client_outcome", None)
    key = "client_wa_state" if whatsapp else "client_oauth_state"
    old_key = "client_oauth_state" if whatsapp else "client_wa_state"
    request.session.pop(old_key, None)
    request.session.update({key: state, "client_browser": browser, "client_flow": True})
    return state, grant


def is_remote(request, state):
    # Conserva la compatibilidad con una autorización privada válida en el mismo navegador.
    if matches(state, request.session.get("client_oauth_state")):
        return True
    if matches(state, request.session.get("oauth_state")):
        return False
    return bool(request.session.get("client_flow") or not request.session.get("sid"))


async def begin_callback(request, state, *, whatsapp=False):
    key = "client_wa_state" if whatsapp else "client_oauth_state"
    if not matches(state, request.session.get(key)):
        raise _invalid()
    ctx = await consume_state_context(state)
    request.session.pop(key, None)
    if (not ctx or ctx.get("purpose") != "remote" or
            ctx.get("channel") not in CHANNELS or (ctx.get("channel") == "whatsapp") != whatsapp or
            not matches(ctx.get("browser"), request.session.get("client_browser"))):
        raise _invalid()
    async with _lock(ctx["job"], ctx["channel"]):
        grant = await _load(_key(ctx["job"], ctx["channel"]))
        if (not grant or grant["owner"] != ctx["owner"] or
                not matches(grant["digest"], ctx["digest"]) or
                grant["status"] != "started" or not _active(grant)):
            raise _invalid()
        job = await get_job(ctx["owner"], ctx["job"])
        if (ctx["channel"] not in job["fields"] or
                job["results"].get(ctx["channel"], {}).get("record_id")):
            raise _invalid()
        grant.update(status="processing", deadline=time.time() + STATE_TTL)
        await _store(grant)
    return ctx, job


async def finish_callback(ctx, result):
    async with _lock(ctx["job"], ctx["channel"]):
        grant = await _load(_key(ctx["job"], ctx["channel"]))
        if (not grant or grant["owner"] != ctx["owner"] or
                not matches(grant["digest"], ctx["digest"]) or
                grant["status"] != "processing" or not _active(grant)):
            raise _invalid()
        await set_result(ctx["owner"], ctx["job"], ctx["channel"], result)
        grant.update(status="completed" if result.get("status") == "identificado" else "ended",
                     deadline=time.time())
        await _store(grant)


def completed(request, result):
    request.session.pop("client_browser", None)
    request.session["client_outcome"] = result.get("status") == "identificado"
    return RedirectResponse("/client/complete", 303)


@router.get("/client/complete")
async def client_complete(request: Request):
    success = request.session.get("client_outcome")
    if success is None:
        raise _invalid()
    title = "Autorización completada" if success else "Autorización no completada"
    message = ("Gracias. Oraneta recibió la autorización y verificó la cuenta solicitada. "
               "Ya puedes cerrar esta ventana." if success else
               "No fue posible confirmar la conexión. Contacta a Oraneta para revisar el resultado "
               "o solicitar un nuevo enlace.")
    return page(request, title, f'<section class="narrow"><p>{e(message)}</p></section>', nav=False)


def public_error(request, status=400):
    message = INVALID if status < 500 else "Servicio temporalmente no disponible. Contacta a Oraneta."
    response = page(request, "No se pudo continuar",
                    f'<section class="narrow"><p>{e(message)}</p></section>', nav=False)
    response.status_code = status
    return response

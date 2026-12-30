import hashlib
import hmac
import secrets
from urllib.parse import parse_qs
from fastapi import HTTPException, Request
from config import BASE_URL, ADMIN_PASSWORD, REVIEW_PASSWORD
from oauth_store import redis_client

SESSION_SECONDS = 8 * 3600

async def read_form(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Formato no admitido")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16384:
            raise HTTPException(413, "Solicitud demasiado extensa")
    try:
        parsed = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=20,
                          strict_parsing=True, errors="strict")
        if any(len(v) != 1 for v in parsed.values()):
            raise ValueError()
        return {k: v[0] for k, v in parsed.items()}
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Formulario inválido") from None

def csrf(request):
    return request.session.setdefault("csrf", secrets.token_urlsafe(32))

def check_csrf(request, value):
    if request.headers.get("origin") != BASE_URL:
        raise HTTPException(403, "Origen incorrecto. Abre la URL HTTPS configurada.")
    expected = request.session.get("csrf", "")
    if not isinstance(value, str) or not expected or not hmac.compare_digest(value.encode(), expected.encode()):
        raise HTTPException(403, "Sesión expirada. Vuelve a abrir la pantalla.")

async def principal(request):
    sid = request.session.get("sid", "")
    value = await redis_client.get("oraneta:portal:session:" + sid) if sid else None
    if value not in ("admin", "review"):
        raise HTTPException(401, "Inicia sesión en Oraneta")
    return value

async def login(request, user, password):
    # Limita intentos globales por cuenta para que el proxy no permita evadir el límite.
    if user not in ("admin", "review"):
        user = "unknown"
    key = "oraneta:portal:attempts:" + hashlib.sha256(user.encode()).hexdigest()
    n = await redis_client.incr(key)
    if n == 1:
        await redis_client.expire(key, 300)
    if n > 12:
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")
    expected = ADMIN_PASSWORD if user == "admin" else REVIEW_PASSWORD if user == "review" else ""
    if not expected or not hmac.compare_digest(password.encode(), expected.encode()):
        raise HTTPException(401, "Usuario o contraseña incorrectos")
    await redis_client.delete(key)
    old_sid = request.session.get("sid")
    if old_sid:
        await redis_client.delete("oraneta:portal:session:" + old_sid)
    request.session.clear()
    sid = secrets.token_urlsafe(32)
    await redis_client.set("oraneta:portal:session:" + sid, user, ex=SESSION_SECONDS)
    request.session["sid"] = sid
    csrf(request)

async def logout(request):
    sid = request.session.get("sid")
    if sid:
        await redis_client.delete("oraneta:portal:session:" + sid)
    request.session.clear()

async def form_action(request):
    owner = await principal(request)
    form = await read_form(request)
    check_csrf(request, form.get("csrf"))
    return owner, form

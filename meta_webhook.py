"""Verificación HMAC, normalización de los tres canales y cola de eventos cifrada."""
import asyncio
import hashlib
import hmac
import json
import logging
import time
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import PlainTextResponse
from redis.exceptions import RedisError, ResponseError
from config import META_APP_SECRET, META_WEBHOOK_VERIFY_TOKEN
from oauth_store import redis_client
from token_crypto import encrypt_token, decrypt_token
from demo import process_event, marker

router=APIRouter()
log=logging.getLogger(__name__)
STREAM="oraneta:v2:webhooks"
GROUP="oraneta-v2"

def as_dict(x):return x if isinstance(x,dict) else {}
def as_list(x):return x if isinstance(x,list) else []
def valid_id(x):
    x=str(x or "")
    return x if x and x.isascii() and x.isdigit() and len(x)<=40 else ""

def normalize_event(channel,asset,mid,kind,ts,text="",recipient=None,payload=None):
    if not asset or not isinstance(mid,str) or not mid or len(mid)>1024:return None
    try: ts=float(ts)
    except (ValueError,TypeError):return None
    if ts>1e12:ts/=1000
    if not 0<ts<=time.time()+60:return None
    return {"channel":channel,"asset":asset,"mid":mid,"kind":kind,"ts":ts,
            "text":str(text or "")[:1000],"recipient":recipient,"payload":payload}

def extract_events(payload):
    """No persiste history ni contactos; conserva solo eventos necesarios para la prueba."""
    obj=payload.get("object")
    for entry in as_list(payload.get("entry")):
        entry=as_dict(entry)
        if obj=="whatsapp_business_account":
            for change in as_list(entry.get("changes")):
                change=as_dict(change);value=as_dict(change.get("value"));field=change.get("field")
                if field=="account_update":
                    log.info("WhatsApp: evento de cuenta recibido")
                    continue
                if field not in ("messages","smb_message_echoes"):continue
                asset=valid_id(as_dict(value.get("metadata")).get("phone_number_id"))
                for msg in as_list(value.get("messages"))+as_list(value.get("message_echoes")):
                    msg=as_dict(msg);echo=field=="smb_message_echoes"
                    phone=valid_id(msg.get("to" if echo else "from"))
                    bsuid=msg.get("to_user_id" if echo else "from_user_id") or msg.get("user_id")
                    recipient={"kind":"phone","id":phone} if phone else (
                        {"kind":"bsuid","id":bsuid} if isinstance(bsuid,str) and 1<=len(bsuid)<=100 else None)
                    text=as_dict(msg.get("text")).get("body") or "[Mensaje no textual]"
                    yield normalize_event("whatsapp",asset,msg.get("id"),"echo" if echo else "incoming",
                                          msg.get("timestamp"),text,recipient)
                for status in as_list(value.get("statuses")):
                    status=as_dict(status)
                    yield normalize_event("whatsapp",asset,status.get("id"),"status",
                        status.get("timestamp"),status.get("status"))
        elif obj in ("page","instagram"):
            channel="messenger" if obj=="page" else "instagram"
            asset=valid_id(entry.get("id"))
            events=as_list(entry.get("messaging"))[:]
            for change in as_list(entry.get("changes")):
                change=as_dict(change)
                if change.get("field") in ("messages","messaging_postbacks","message_echoes"):
                    events.append(as_dict(change.get("value")))
            for event in events:
                event=as_dict(event);msg=as_dict(event.get("message"));post=as_dict(event.get("postback"))
                sender=valid_id(as_dict(event.get("sender")).get("id"))
                recipient=valid_id(as_dict(event.get("recipient")).get("id"))
                echo=bool(msg.get("is_echo") or msg.get("is_self"))
                if msg.get("is_deleted"):
                    yield normalize_event(channel,asset,msg.get("mid"),"unsent",event.get("timestamp"))
                    continue
                other=recipient if echo else sender
                if not other or other==asset:continue
                if not echo and recipient and recipient!=asset:continue
                if echo and sender and sender!=asset:continue
                if not msg and not post:continue
                mid=msg.get("mid") or post.get("mid")
                if not mid and post:
                    mid=hashlib.sha256(f"{asset}:{other}:{event.get('timestamp')}:{post.get('payload')}".encode()).hexdigest()
                quick=as_dict(msg.get("quick_reply")).get("payload") or post.get("payload")
                text=msg.get("text") or post.get("title") or "[Mensaje no textual]"
                yield normalize_event(channel,asset,mid,"echo" if echo else "incoming",
                    event.get("timestamp"),text,{"kind":"scoped","id":other},quick)

@router.get("/webhooks/meta")
async def verify_webhook(request:Request):
    mode=request.query_params.get("hub.mode","")
    token=request.query_params.get("hub.verify_token","")
    challenge=request.query_params.get("hub.challenge")
    if mode=="subscribe" and challenge is not None and hmac.compare_digest(token.encode(),META_WEBHOOK_VERIFY_TOKEN.encode()):
        return PlainTextResponse(challenge)
    raise HTTPException(403,"Verificación rechazada")

@router.post("/webhooks/meta")
async def receive_webhook(request:Request):
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>8*1024*1024: raise HTTPException(413,"Evento demasiado grande")
    signature=request.headers.get("X-Hub-Signature-256","")
    expected="sha256="+hmac.new(META_APP_SECRET.encode(),body,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(),expected.encode()):
        raise HTTPException(403,"Firma inválida")
    try: payload=json.loads(body)
    except (ValueError,UnicodeError):raise HTTPException(400,"JSON inválido") from None
    if not isinstance(payload,dict):raise HTTPException(400,"Evento inválido")
    events=[e for e in extract_events(payload) if e]
    if events:
        try:
            # Solo almacenar eventos de una demostración existente; no importar otros chats.
            route_keys=[marker(e["channel"],e["asset"]) for e in events]
            values=await redis_client.mget(route_keys)
            events=[e for e,route in zip(events,values) if route]
            if not events:return {"status":"ok"}
            # Cola Redis persistente según configuración de Redis. ACK HTTP solo tras guardar.
            async with redis_client.pipeline(transaction=True) as pipe:
                for event in events:
                    pipe.xadd(STREAM,{"data":encrypt_token(json.dumps(event,ensure_ascii=False))})
                pipe.expire(STREAM,172800)
                await pipe.execute()
        except RedisError:
            raise HTTPException(503,"Servicio temporalmente no disponible") from None
    return {"status":"ok"}

async def queue_worker():
    """Procesa eventos y recupera pendientes en Redis 6.0."""
    import secrets

    consumer = secrets.token_hex(8)
    cursor = "-"
    min_idle_time = 90000

    while True:
        try:
            try:
                await redis_client.xgroup_create(
                    STREAM, GROUP, id="0", mkstream=True
                )
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise

            pending = await redis_client.xpending_range(
                STREAM,
                GROUP,
                min=cursor,
                max="+",
                count=100
            )

            candidates = [
                item for item in pending
                if item["message_id"] != cursor
            ]

            recoverable = [
                item["message_id"]
                for item in candidates
                if item["time_since_delivered"] >= min_idle_time
            ][:10]

            if len(recoverable) == 10:
                cursor = recoverable[-1]
            elif len(pending) == 100:
                cursor = pending[-1]["message_id"]
            else:
                cursor = "-"

            entries = []

            if recoverable:
                entries = await redis_client.xclaim(
                    STREAM,
                    GROUP,
                    consumer,
                    min_idle_time=min_idle_time,
                    message_ids=recoverable
                )

            if not entries:
                read = await redis_client.xreadgroup(
                    GROUP,
                    consumer,
                    {STREAM: ">"},
                    count=10,
                    block=1000
                )
                entries = read[0][1] if read else []

            for entry_id, fields in entries:
                try:
                    event = json.loads(
                        decrypt_token(fields["data"])
                    )

                    if time.time() - event["ts"] < 86400:
                        await process_event(event)

                    await redis_client.xack(
                        STREAM, GROUP, entry_id
                    )
                    await redis_client.xdel(
                        STREAM, entry_id
                    )

                except asyncio.CancelledError:
                    raise

                except Exception:
                    log.warning(
                        "Evento pendiente de recuperación "
                        "(no se registran datos sensibles)."
                    )

        except asyncio.CancelledError:
            raise

        except Exception:
            log.warning(
                "Cola de webhooks temporalmente no disponible."
            )
            await asyncio.sleep(3)
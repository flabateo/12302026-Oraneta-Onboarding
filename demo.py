"""Experiencia de prueba real, limitada a 24 h; NO es un CRM ni un agente productivo."""
import json
import hashlib
import base64
import binascii
import re
import time
import logging
from starlette.concurrency import run_in_threadpool
from oauth_store import redis_client
from token_crypto import encrypt_token, decrypt_token
from onboarding_store import get_asset, get_inbound_asset, AssetConflict
from messaging import send_reply
from graph import GraphError
from config import HUMAN_AGENT_APPROVED

log=logging.getLogger(__name__)
TTL=86400
PREFIX="oraneta:v2:demo:"
MAX_THREADS=30
MAX_MESSAGES=40


# Instagram entrega el mismo ID en dos representaciones: new_ig_dm_item e ig_dm_item.
# Solo se equiparan cuando todos los componentes decodificados coinciden.
_IG_ID = re.compile(rb"(?:new_)?(ig_dm_item:1:IGMessageID:[0-9]+:[0-9]+:[0-9]+)")
_IG_ESCAPE = re.compile(r"Z([ABCD])")
_IG_ESCAPE_MAP = {"A":"Z", "B":"+", "C":"/", "D":"="}

def message_identity(channel, mid):
    if channel != "instagram" or not isinstance(mid, str) or len(mid)>1024:
        return ("raw", mid)
    if not mid.startswith(("aWdf", "bmV3")):
        return ("raw", mid)
    decoded_escape = _IG_ESCAPE.sub(lambda m: _IG_ESCAPE_MAP[m.group(1)], mid)
    for candidate in (mid, decoded_escape):
        try:
            raw = base64.b64decode(candidate + "=" * (-len(candidate) % 4),
                                   altchars=b"-_", validate=True)
        except (ValueError, binascii.Error):
            continue
        match = _IG_ID.fullmatch(raw)
        if match:
            return ("instagram", match.group(1))
    return ("raw", mid)

def same_message_id(channel, left, right):
    return left == right or message_identity(channel,left) == message_identity(channel,right)

def message_seen(channel, ids, mid):
    if mid in ids:
        return True
    target = message_identity(channel, mid)
    if target[0] != "instagram":
        return False
    return any(message_identity(channel, previous) == target for previous in ids)


def key(record): return PREFIX+str(record)
def marker(channel,asset_id): return PREFIX+"route:"+channel+":"+asset_id

async def read_demo(record):
    raw=await redis_client.get(key(record))
    return json.loads(decrypt_token(raw)) if raw else None

async def write_demo(record,data):
    remaining=int(data["expires"]-time.time())
    if remaining<=0:
        await redis_client.delete(key(record));return
    await redis_client.set(key(record),encrypt_token(json.dumps(data,ensure_ascii=False)),ex=remaining)

def lock(record):
    return redis_client.lock(key(record)+":lock",timeout=60,blocking_timeout=20)

async def activate(record,reply,destination,channel,asset_id):
    if not 1<=len(reply.strip())<=1000:
        raise GraphError("Escribe una respuesta automática de prueba.")
    if not 1<=len(destination.strip())<=300:
        raise GraphError("Indica el medio real de contacto humano.")
    async with lock(record):
        old=await read_demo(record)
        data={"expires":int(time.time())+TTL,"enabled":True,"reply":reply.strip(),
              "contact":destination.strip(),"threads":old["threads"] if old else {},
              "seen":old.get("seen",[]) if old else [],"unsent":old.get("unsent",[]) if old else [],
              "events":old.get("events",[]) if old else []}
        await write_demo(record,data)
        await redis_client.set(marker(channel,asset_id),record,ex=TTL)

async def deactivate(record):
    async with lock(record):
        data=await read_demo(record)
        if data:
            data["enabled"]=False
            await write_demo(record,data)

async def erase_demo(record,channel=None,asset_id=None):
    async with lock(record):
        await redis_client.delete(key(record))
        if channel and asset_id: await redis_client.delete(marker(channel,asset_id))

def thread_key(recipient):
    return hashlib.sha256((recipient["kind"]+":"+recipient["id"]).encode()).hexdigest()[:32]

def add_message(thread,id_,text,kind,ts):
    thread["messages"].append({"id":id_,"text":text[:1000],"kind":kind,"ts":ts})
    thread["messages"]=thread["messages"][-MAX_MESSAGES:]

def note(data,text):
    data["events"]=[{"text":text,"ts":int(time.time())}]+data["events"][:19]

def is_human(text,payload):
    words=text.casefold().strip()
    return payload=="ORANETA_HUMAN" or words in ("humano","agente","persona","hablar con persona","hablar con una persona","asesor","human","agent")

def can_reply(last_inbound,human_tag=False,now=None):
    age=(time.time() if now is None else now)-last_inbound
    return 0<=age<(7*86400 if human_tag else 86400)

async def process_event(event):
    # Aun si un cliente está conectado, no se almacenan conversaciones sin demostración habilitada.
    asset=await run_in_threadpool(get_inbound_asset,event["channel"],event["asset"])
    if not asset: return
    record=str(asset["id"])
    if not await read_demo(record): return
    async with lock(record):
        data=await read_demo(record)
        if not data:return
        mid=event["mid"]
        kind=event["kind"]
        if kind=="unsent":
            if not message_seen(event["channel"],data["unsent"],mid):
                data["unsent"].append(mid)
                data["unsent"]=data["unsent"][-2000:]
                for thread in data["threads"].values():
                    thread["messages"]=[m for m in thread["messages"] if not same_message_id(event["channel"],m["id"],mid)]
                note(data,"Mensaje anulado por el remitente: contenido eliminado de esta bandeja.")
            await write_demo(record,data);return
        if kind=="status":
            for t in data["threads"].values():
                for m in t["messages"]:
                    if same_message_id(event["channel"],m["id"],mid):m["delivery"]=event["text"]
            await write_demo(record,data);return
        if message_seen(event["channel"],data["seen"],mid) or message_seen(event["channel"],data["unsent"],mid):return
        recipient=event.get("recipient")
        if not recipient:return
        tkey=thread_key(recipient)
        if tkey not in data["threads"]:
            if len(data["threads"])>=MAX_THREADS:return
            data["threads"][tkey]={"recipient":recipient,"messages":[],"human":False,"last_inbound":0}
        thread=data["threads"][tkey]
        ts=event["ts"]
        text=event["text"]
        data["seen"]=(data["seen"]+[mid])[-2000:]
        if kind=="echo":
            # Salidas propias ya registradas no deben pausar la conversación.
            if any(same_message_id(event["channel"],m["id"],mid) for m in thread["messages"]):
                return
            thread["human"]=True
            add_message(thread,mid,text,"human",ts)
            note(data,"Mensaje manual detectado; automatización pausada para esta conversación.")
            await write_demo(record,data);return
        thread["last_inbound"]=max(ts,thread["last_inbound"])
        add_message(thread,mid,text,"incoming",ts)
        # Persistir el evento antes de enviar. No reintentar envíos de resultado incierto.
        await write_demo(record,data)
        if not data["enabled"] or thread["human"] or not can_reply(ts) or time.time()-ts>300:
            return
        if kind!="incoming":return
        human=is_human(text,event.get("payload")) or text=="[Mensaje no textual]"
        if human:
            thread["human"]=True
            note(data,"Conversación transferida a la bandeja humana de Oraneta.")
            reply="Te atenderá una persona. "+data["contact"]
        else:
            reply=data["reply"]
            if asset["canal"]=="whatsapp":
                suffix="\nPara atención humana, escribe HUMANO. "+data["contact"]
                reply=reply[:1000-len(suffix)]+suffix
        await write_demo(record,data)
        try:
            auth=await run_in_threadpool(get_asset,asset["owner_key"],record,True)
            if not auth:return
            sent=await send_reply(auth,recipient,reply,quick=asset["canal"]!="whatsapp" and not human)
            add_message(thread,sent,reply,"automatic",int(time.time()))
            data["seen"]=(data["seen"]+[sent])[-2000:]
            note(data,"Respuesta enviada por la API de Meta.")
        except (GraphError,AssetConflict):
            note(data,"Meta no confirmó el envío automático. Revisa la autorización.")
        await write_demo(record,data)

async def manual_reply(asset,tkey,text,human_tag=False):
    record=str(asset["id"])
    async with lock(record):
        data=await read_demo(record)
        thread=data["threads"].get(tkey) if data else None
        if not thread:
            raise GraphError("Conversación no disponible.")
        if human_tag and (asset["canal"]=="whatsapp" or not HUMAN_AGENT_APPROVED):
            raise GraphError("Human Agent no se encuentra habilitado.")
        if not can_reply(thread["last_inbound"],human_tag):
            raise GraphError("La ventana de respuesta terminó. Espera un nuevo mensaje del usuario.")
        thread["human"]=True
        await write_demo(record,data)
        mid=await send_reply(asset,thread["recipient"],text,human_tag=human_tag)
        add_message(thread,mid,text,"human",int(time.time()))
        data["seen"]=(data["seen"]+[mid])[-2000:]
        note(data,"Respuesta humana enviada por la API de Meta.")
        await write_demo(record,data)

async def thread_action(record,tkey,action):
    async with lock(record):
        data=await read_demo(record)
        if not data or tkey not in data["threads"]:
            raise GraphError("Conversación no disponible.")
        if action=="delete":
            # Borrado local, no elimina la conversación en Messenger/Instagram/WhatsApp.
            del data["threads"][tkey]
        elif action=="resume":data["threads"][tkey]["human"]=False
        elif action=="pause":data["threads"][tkey]["human"]=True
        else:raise GraphError("Acción no reconocida.")
        await write_demo(record,data)

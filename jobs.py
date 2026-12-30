import json
import secrets
from fastapi import HTTPException
from oauth_store import redis_client
from onboarding_store import new_client
from starlette.concurrency import run_in_threadpool
from meta_assets import normalize_whatsapp_number, normalize_ig, page_input
PREFIX="oraneta:v2:job:"
TTL=86400

def validate_inputs(form):
    fields={"whatsapp":form.get("phone","").strip(),"messenger":form.get("page","").strip(),
            "instagram":form.get("instagram","").strip()}
    if not any(fields.values()):
        raise HTTPException(400,"Introduce al menos uno de los tres datos.")
    if fields["whatsapp"]:
        digits=normalize_whatsapp_number(fields["whatsapp"])
        if not digits:
            raise HTTPException(400,"Introduce el teléfono con prefijo internacional, por ejemplo +52.")
        fields["whatsapp"]="+"+digits
    if fields["messenger"] and not page_input(fields["messenger"]):
        raise HTTPException(400,"Introduce el nombre, usuario o enlace directo de una página de Facebook.")
    if fields["instagram"]:
        value=normalize_ig(fields["instagram"])
        if not value:
            raise HTTPException(400,"Introduce el usuario de Instagram, por ejemplo @oranetaai.")
        fields["instagram"]=value
    return {k:v for k,v in fields.items() if v}

async def create_job(owner, form, client_id=None, expected_asset_id=None):
    fields=validate_inputs(form)
    client_id=client_id or await run_in_threadpool(new_client,owner,"Onboarding "+", ".join(fields))
    job_id=secrets.token_urlsafe(24)
    data={"owner":owner,"client_id":client_id,"fields":fields,"results":{},"expected_asset_id":expected_asset_id}
    await redis_client.set(PREFIX+job_id,json.dumps(data),ex=TTL)
    index=PREFIX+"client:"+client_id
    await redis_client.sadd(index,job_id)
    await redis_client.expire(index,TTL)
    return job_id

async def get_job(owner, job_id):
    raw=await redis_client.get(PREFIX+job_id)
    job=json.loads(raw) if raw else None
    if not job or job.get("owner")!=owner:
        raise HTTPException(404,"La sesión de onboarding expiró o no está disponible.")
    return job

async def set_result(owner, job_id, channel, result):
    # Las autorizaciones se realizan de una en una desde la pantalla de resultados.
    async with redis_client.lock(PREFIX+"lock:"+job_id,timeout=10,blocking_timeout=5):
        job=await get_job(owner,job_id)
        if channel not in job["fields"]:
            raise HTTPException(400,"Canal no solicitado.")
        job["results"][channel]=result
        await redis_client.set(PREFIX+job_id,json.dumps(job),ex=TTL)


async def clear_client_jobs(client_id):
    index=PREFIX+"client:"+str(client_id)
    ids=await redis_client.smembers(index)
    if ids: await redis_client.delete(*(PREFIX+i for i in ids))
    await redis_client.delete(index)

import logging
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from security import check_csrf
from redis.exceptions import RedisError
import client_auth
from meta_assets import normalize_whatsapp_number
from whatsapp_tokens import exchange_whatsapp_code, WhatsAppTokenError
from whatsapp_assets import get_whatsapp_assets, WhatsAppAssetError
from graph import debug_token, graph, GraphError
from onboarding_store import persist_asset, AssetConflict, get_asset, update_asset
from messaging import subscribe
from channel_connect import ok_id

router=APIRouter()

async def json_body(request):
    if request.headers.get("content-type","").split(";")[0]!="application/json":
        raise HTTPException(415,"Formato no admitido.")
    b=bytearray()
    async for chunk in request.stream():
        b.extend(chunk)
        if len(b)>16384: raise HTTPException(413,"Solicitud demasiado extensa.")
    import json
    try:
        data=json.loads(b)
        if not isinstance(data,dict): raise ValueError()
        return data
    except (ValueError,UnicodeError):
        raise HTTPException(400,"Solicitud inválida.") from None

@router.post("/auth/whatsapp/session")
async def whatsapp_session(request:Request):
    body=await json_body(request)
    check_csrf(request,body.get("csrf"))
    if body.get("consent") is not True:
        raise HTTPException(400,"Confirma la modalidad para continuar.")
    state, grant=await client_auth.reserve_remote(
        request, request.session.get("client_invite_digest"), whatsapp=True)
    return {"state":state,"config_id":client_auth.wa_config(grant["mode"]),"mode":grant["mode"]}


@router.post("/auth/whatsapp/result")
async def whatsapp_result(request:Request):
    body=await json_body(request)
    check_csrf(request,body.get("csrf"))
    context, job=await client_auth.begin_callback(request,body.get("state"),whatsapp=True)
    try:
        result=await verify_result(context,job,body)
    except RedisError:
        raise
    except Exception as exc:
        logging.getLogger("oraneta").warning("Autorización WhatsApp no completada (%s)",type(exc).__name__)
        result={"status":"no_determinado","summary":"No fue posible terminar de guardar o verificar la conexión. Revisa las cuentas conectadas antes de reintentar."}
    await client_auth.finish_callback(context,result)
    client_auth.completed(request,result)
    return JSONResponse({"status": "identificado" if result.get("status")=="identificado" else "no_completado",
                         "next":"/client/complete"})


async def verify_result(context,job,body):
    owner=context["owner"]
    async def conclude(status,summary,**details):
        return {"status":status,"summary":summary,**details}

    diagnostic=body.get("diagnostic")
    if isinstance(diagnostic,dict):
        if diagnostic.get("event")=="CANCEL":
            return await conclude("cancelado","La autorización se canceló. Esto no significa que el número sea inelegible.")
        return await conclude("no_determinado","Meta informó un problema durante la autorización. Revisa los requisitos mostrados por Meta; no se confirmó la elegibilidad.")

    assets=body.get("assets")
    code=body.get("authorization_code")
    if not isinstance(assets,dict) or not isinstance(code,str) or not code or len(code)>8192:
        return await conclude("no_determinado","Meta no devolvió todos los datos necesarios. Repite el proceso.")
    event=assets.get("event")
    if event not in ("FINISH","FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING"):
        return await conclude("no_determinado","Meta no confirmó la finalización del registro.")
    if context["mode"]=="standard" and event!="FINISH":
        return await conclude("no_determinado","La modalidad elegida no coincide con la completada en Meta.")
    waba_id,phone_id=ok_id(assets.get("waba_id")),ok_id(assets.get("phone_number_id"))
    if job.get("expected_asset_id") and job["expected_asset_id"]!=phone_id:
        return await conclude("no_coincide","El activo no coincide con la conexión que se está renovando.")
    if not waba_id or not phone_id:
        return await conclude("no_determinado","Meta no devolvió el identificador de mensajería y el del teléfono.")
    try:
        data=await exchange_whatsapp_code(code)
        token=data["access_token"]
        debug=await debug_token(token,("whatsapp_business_management","whatsapp_business_messaging"))
        verified=await get_whatsapp_assets(token,waba_id,phone_id)
        if normalize_whatsapp_number("+"+str(verified["display_phone_number"]).lstrip("+"))!=normalize_whatsapp_number(context["phone"]):
            return await conclude("no_coincide","El número seleccionado en Meta no coincide con el teléfono solicitado.")
        mode_actual=verified.get("coexistence_status")
        if ((context["mode"]=="standard" and mode_actual=="active") or
            (context["mode"]=="coexistence" and
             (mode_actual=="not_active" or (event!="FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" and mode_actual!="active")))):
            return await conclude("no_determinado","La modalidad verificada no coincide con la solicitada. No se realizaron desconexiones ni registros.")
        business=None
        try:
            business=ok_id((await graph("GET","me",token,params={"fields":"client_business_id"})).get("client_business_id")) or None
        except GraphError:
            pass
        # No importar contactos ni conversaciones antiguas sin necesidad y consentimiento.
        meta={**verified,"requested_mode":context["mode"],"signup_event":event,
              "business_id_reported":ok_id(assets.get("business_id")) or None,
              "waac_id_reported":ok_id(assets.get("waac_id")) or None,
              "registration_confirmed":None}
        record_id=await run_in_threadpool(persist_asset,owner,job["client_id"],"whatsapp",phone_id,
            context["phone"],token,meta,debug,False,business)
        msg="Identificadores y teléfono verificados. "
        try:
            saved=await run_in_threadpool(get_asset,owner,record_id,True)
            await subscribe(saved)
            await run_in_threadpool(update_asset,owner,record_id,None,True)
            msg+="Suscripción confirmada. "
        except (GraphError,AssetConflict):
            msg+="No se confirmó la suscripción al webhook; reintenta en la cuenta. "

        if context["mode"]=="coexistence":
            msg+=("Coexistence confirmado por Meta." if mode_actual=="active" else "Coexistence aún no confirmado.")
        else:
            msg+="Revisa el estado del servicio antes de registrar el número."
        return await conclude("identificado",msg,record_id=record_id)
    except (WhatsAppTokenError,WhatsAppAssetError):
        return await conclude("no_determinado","No fue posible verificar la autorización y los activos con Meta.")
    except (GraphError,AssetConflict) as exc:
        return await conclude("no_determinado",str(exc))

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import RedirectResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool
from redis.exceptions import RedisError
from config import (SESSION_SECRET_KEY, BASE_URL, META_APP_SECRET, META_APP_ID,
                    META_GRAPH_API_VERSION, HUMAN_AGENT_APPROVED)
from security import principal, csrf, check_csrf, read_form, form_action, login, logout
from views import page, form, e, hidden, link, label_input, login_page
from oauth import generate_state, build_login_url
from oauth_store import redis_client, save_context, consume_state_context
from meta_tokens import exchange_code_for_token, MetaTokenError
from meta_assets import get_validation_businesses, match_whatsapp_number, MetaAssetError
from graph import GraphError
from jobs import create_job, get_job, set_result, clear_client_jobs
from channel_connect import connect_messenger, connect_instagram
from onboarding_store import list_assets, get_asset, update_asset, delete_asset, deletion_records, AssetConflict
from whatsapp_routes import router as whatsapp_router
from meta_webhook import router as webhook_router, queue_worker
import messaging
import demo
import client_auth
import portfolio_lookup

BASE_DIR=Path(__file__).resolve().parent
CHANNELS={"whatsapp":"WhatsApp Business","messenger":"Facebook Messenger","instagram":"Instagram Direct"}

@asynccontextmanager
async def lifespan(app):
    worker=asyncio.create_task(queue_worker())
    try:yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):await worker
        await redis_client.aclose()

app=FastAPI(title="Oraneta Onboarding",version="2.0.0",docs_url=None,redoc_url=None,
            openapi_url=None,lifespan=lifespan)
app.add_middleware(SessionMiddleware,secret_key=SESSION_SECRET_KEY,session_cookie="oraneta_session_v2",
                   max_age=8*3600,same_site="lax",https_only=True)
app.include_router(whatsapp_router)
app.include_router(webhook_router)
app.include_router(client_auth.router)
app.include_router(portfolio_lookup.router)
app.mount("/static",StaticFiles(directory=BASE_DIR/"static"),name="static")

@app.middleware("http")
async def security_headers(request,call_next):
    response=await call_next(request)
    response.headers["Cache-Control"]="no-store"
    response.headers["Referrer-Policy"]="same-origin"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Content-Security-Policy"]=(
        "default-src 'self'; script-src 'self' https://connect.facebook.net; style-src 'self'; "
        "connect-src 'self' https://www.facebook.com https://graph.facebook.com https://connect.facebook.net; "
        "frame-src https://www.facebook.com https://business.facebook.com https://web.facebook.com https://staticxx.facebook.com; "
        "img-src 'self' data: https://www.facebook.com; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'self' https://www.facebook.com https://business.facebook.com")
    return response

@app.exception_handler(HTTPException)
async def human_http(request,exc):
    if request.url.path.startswith("/client/"):
        return client_auth.public_error(request,exc.status_code)
    if request.url.path.startswith("/webhooks/") or (request.url.path.startswith("/auth/whatsapp/") and request.method=="POST"):
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code)
    if exc.status_code==401:
        return RedirectResponse("/login",303)
    response=page(request,"No se pudo continuar",f'<section><p>{e(exc.detail)}</p>{link("/onboarding","Volver")}</section>')
    response.status_code=exc.status_code
    return response

@app.exception_handler(RedisError)
async def redis_error(request,exc):
    if request.url.path.startswith("/client/"):
        return client_auth.public_error(request,503)
    return JSONResponse({"detail":"Servicio temporalmente no disponible. Intenta nuevamente."},503)

@app.exception_handler(GraphError)
@app.exception_handler(AssetConflict)
async def operation_error(request,exc):
    response=page(request,"Operación no completada",f'<section><p>{e(str(exc))}</p>{link("/assets","Volver a cuentas")}</section>')
    response.status_code=400
    return response

@app.get("/health")
async def health():return {"status":"ok"}

@app.get("/google520766f712f60ad9.html")
async def google_verification():
    from fastapi.responses import FileResponse

    return FileResponse(
        BASE_DIR / "google520766f712f60ad9.html",
        media_type="text/html"
    )

@app.get("/")
async def home(request: Request):
    return page(
        request,
        "Oraneta Onboarding",
        '<section class="narrow">'
        '<p>Plataforma de Oraneta para conectar canales '
        'de atención empresarial mediante autorización de Meta.</p>'
        '<p>Los titulares autorizan sus cuentas directamente '
        'en Meta. Oraneta no solicita contraseñas de Meta '
        'ni códigos de seguridad.</p>'
        '<p><a href="https://oraneta.com">Sitio oficial de Oraneta</a></p>'
        '<a class="button" href="/login">Acceso administrativo</a>'
        '</section>',
        nav=False
    )

@app.get("/login")
async def login_get(request:Request):return login_page(request)

@app.post("/login")
async def login_post(request:Request):
    f=await read_form(request);check_csrf(request,f.get("csrf"))
    try:await login(request,f.get("username",""),f.get("password",""))
    except HTTPException as exc:
        response=login_page(request,str(exc.detail));response.status_code=exc.status_code;return response
    return RedirectResponse("/onboarding",303)

@app.post("/logout")
async def logout_post(request:Request):
    await form_action(request);await logout(request);return RedirectResponse("/login",303)

@app.get("/onboarding")
async def start(request:Request):
    await principal(request)
    fields=label_input("Teléfono de WhatsApp Business","phone","tel","+52 55 1234 5678",maxlength=32)
    fields+=label_input("Página de Facebook","page",placeholder="Nombre o enlace de la página")
    fields+=label_input("Usuario de Instagram","instagram",placeholder="@usuario",maxlength=31)
    return page(request,"Conectar canales de atención",
        '<section class="narrow"><p>Introduce uno o más datos. Meta solicitará al titular de la cuenta las autorizaciones necesarias.</p>'+
        form(request,"/onboarding",fields,"Enviar")+'</section>')

@app.post("/onboarding")
async def create(request:Request):
    owner,f=await form_action(request);job=await create_job(owner,f)
    return RedirectResponse("/onboarding/"+job,303)

@app.get("/onboarding/{job_id}")
async def results(request:Request,job_id:str):
    owner=await principal(request);job=await get_job(owner,job_id)
    body=[]
    for channel,value in job["fields"].items():
        result=job["results"].get(channel,{})
        active_invite=channel in client_auth.CHANNELS and await client_auth.active_grant(owner,job_id,channel)
        summary=("La elegibilidad y los permisos deben confirmarse mediante Meta." if active_invite else
                 result.get("summary") or "Datos recibidos. La elegibilidad y los permisos deben confirmarse mediante Meta.")
        content=f'<section><h2>{e(CHANNELS[channel])}</h2><p>{e(value)}</p><p class="status">{e(summary)}</p>'
        record=result.get("record_id")
        if record:
            asset=await run_in_threadpool(get_asset,owner,record,False)
            if asset:content+=asset_details(asset)+link("/assets/"+record,"Continuar con prueba")
            else:content+='<p>La conexión local ya no está disponible.</p>'
        else:
            if channel=="whatsapp":
                content+=form(request,f"/auth/validation/login",hidden("job",job_id),"Consultar activos ya autorizados")
                if active_invite:
                    content+=await client_auth.admin_controls(request,owner,job_id,channel)
                else:
                    content+=link(f"/onboarding/{job_id}/whatsapp","Elegir modalidad y generar enlace")
                    if owner=="admin":
                        content+=portfolio_lookup.portfolio_control(job_id)
            else:
                content+=await client_auth.admin_controls(request,owner,job_id,channel)
        body.append(content+"</section>")
    return page(request,"Verificación y autorización","".join(body)+
                '<script src="/static/authorization.js" defer></script>')

@app.post("/auth/{channel}/login")
async def authorize(request:Request,channel:str):
    owner,f=await form_action(request)
    if channel not in ("messenger","instagram","validation"):raise HTTPException(404,"Canal no disponible.")
    job_id=f.get("job","");job=await get_job(owner,job_id);target="whatsapp" if channel=="validation" else channel
    if target not in job["fields"]:raise HTTPException(400,"Canal no solicitado.")
    if target in client_auth.CHANNELS and await client_auth.active_grant(owner,job_id,target):
        raise HTTPException(409,"Hay un enlace de autorización activo para esta cuenta.")
    state=generate_state()
    try:url=build_login_url(channel,state)
    except ValueError as exc:raise HTTPException(400,str(exc)) from None
    context={"sid":request.session["sid"],"owner":owner,"channel":channel,"job":job_id}
    if not await save_context(state,context):raise HTTPException(503,"No se pudo iniciar el proceso.")
    request.session["oauth_state"]=state
    return RedirectResponse(url,303)

@app.get("/auth/meta/callback")
async def callback(request:Request,code:str="",state:str="",error:str=""):
    if client_auth.is_remote(request,state):
        try:
            ctx,job=await client_auth.begin_callback(request,state)
            try:
                result=await complete_oauth(ctx["owner"],job,ctx["channel"],code,error)
            except RedisError:
                raise
            except Exception as exc:
                logging.getLogger("oraneta").warning("Autorización remota no completada (%s)",type(exc).__name__)
                result={"status":"no_determinado","summary":"No fue posible terminar de guardar o verificar la conexión. Revisa las cuentas conectadas antes de reintentar."}
            await client_auth.finish_callback(ctx,result)
            return client_auth.completed(request,result)
        except HTTPException as exc:
            return client_auth.public_error(request,exc.status_code)
        except RedisError:
            return client_auth.public_error(request,503)
        except Exception as exc:
            # No registrar códigos OAuth, credenciales ni el texto de excepciones.
            logging.getLogger("oraneta").warning("No se pudo finalizar la autorización remota (%s)",type(exc).__name__)
            return client_auth.public_error(request,503)
    owner=await principal(request)
    expected=request.session.get("oauth_state","")
    if not expected or not state or not secrets.compare_digest(state.encode(),expected.encode()):
        raise HTTPException(400,"Autorización inválida o expirada.")
    ctx=await consume_state_context(state);request.session.pop("oauth_state",None)
    if not ctx or ctx.get("owner")!=owner or ctx.get("sid")!=request.session.get("sid"):
        raise HTTPException(400,"La sesión de autorización expiró.")
    job_id=ctx["job"];job=await get_job(owner,job_id)
    channel=ctx["channel"];target="whatsapp" if channel=="validation" else channel
    if target in client_auth.CHANNELS and await client_auth.active_grant(owner,job_id,target):
        raise HTTPException(409,"Hay un enlace de autorización activo para esta cuenta.")
    result=await complete_oauth(owner,job,channel,code,error)
    await set_result(owner,job_id,target,result)
    return RedirectResponse("/onboarding/"+job_id,303)


async def complete_oauth(owner,job,channel,code,error):
    if error or not code:
        result={"status":"cancelado","summary":"La autorización no se completó. No se confirmó la elegibilidad."}
    else:
        try:
            token=(await exchange_code_for_token(code))["access_token"]
            if channel=="instagram":result=await connect_instagram(owner,job,token)
            elif channel=="messenger":result=await connect_messenger(owner,job,token)
            else:
                assets=await get_validation_businesses(token)
                match=match_whatsapp_number(job["fields"]["whatsapp"],assets)
                if match.get("phone_matched"):
                    details=match["assets"]
                    result={"status":"consulta","summary":f'Número encontrado en activos autorizados. Cuenta de mensajería: {details["waba_id"]}; teléfono ID: {details["phone_number_id"]}. Aún no confirma elegibilidad ni modalidad.'}
                else:
                    result={"status":"no_determinado","summary":"El número no pudo localizarse de forma inequívoca en los activos autorizados. Meta deberá verificarlo durante el registro."}
        except (MetaTokenError,MetaAssetError):
            result={"status":"no_determinado","summary":"No fue posible completar la consulta de Meta. Revisa tus autorizaciones."}
        except (GraphError,AssetConflict) as exc:
            result={"status":"no_determinado","summary":str(exc)}
    return result

@app.get("/onboarding/{job_id}/whatsapp")
async def whatsapp_page(request:Request,job_id:str):
    owner=await principal(request);job=await get_job(owner,job_id)
    if "whatsapp" not in job["fields"]:raise HTTPException(400,"Canal no solicitado.")
    if job["results"].get("whatsapp",{}).get("record_id"):
        return RedirectResponse("/onboarding/"+job_id,303)
    html=(BASE_DIR/"templates"/"whatsapp.html").read_text()
    html=html.replace("{{PHONE}}",e(job["fields"]["whatsapp"]))
    html=html.replace("{{CONTROLS}}",await client_auth.admin_controls(request,owner,job_id,"whatsapp"))
    return page(request,"Conectar WhatsApp Business",html)


def asset_details(asset):
    meta=asset["metadata"]
    rows=[("ID del activo",asset["meta_asset_id"]),("ID del negocio verificado",asset["meta_business_id"] or "No confirmado"),
          ("Credencial", "Cifrada y guardada" if asset["estado"]=="activa" else asset["estado"]),
          ("Webhook","Suscrito" if asset["webhook_suscrito"] else "Pendiente")]
    if asset["canal"]=="whatsapp":
        rows.extend([("WABA / ID de cuenta de mensajería",meta.get("waba_id")),
                     ("Phone Number ID",asset["meta_asset_id"]),
                     ("Modalidad solicitada",meta.get("requested_mode")),
                     ("Coexistence",{"active":"Confirmado","not_active":"No activo"}.get(meta.get("coexistence_status"),"Por confirmar")),
                     ("Registro", "Confirmado por Meta" if meta.get("registration_confirmed") else "No confirmado por este flujo")])
        if meta.get("business_id_reported") and not asset["meta_business_id"]:
            rows.append(("Negocio informado por Meta (sin verificar)",meta["business_id_reported"]))
        if meta.get("waac_id_reported"):rows.append(("WAAC informado (sin verificar)",meta["waac_id_reported"]))
    if asset.get("expira_en"):rows.append(("Expiración",asset["expira_en"].isoformat()))
    return '<dl>'+''.join(f'<dt>{e(k)}</dt><dd>{e(v)}</dd>' for k,v in rows)+'</dl>'

@app.get("/assets")
async def assets(request:Request):
    owner=await principal(request);records=await run_in_threadpool(list_assets,owner)
    return page(request,"Cuentas conectadas","".join(
        f'<section><h2>{e(a["nombre"])}</h2><p>{e(CHANNELS[a["canal"]])}</p>{asset_details(a)}{link("/assets/"+str(a["id"]),"Abrir cuenta")}</section>'
        for a in records) or "<section>Todavía no hay cuentas conectadas.</section>")

async def owned(request,record,with_token=False):
    owner=await principal(request)
    result=await run_in_threadpool(get_asset,owner,record,with_token)
    if not result:raise HTTPException(404,"Cuenta no disponible.")
    return owner,result

@app.get("/assets/{record_id}")
async def asset_page(request:Request,record_id:str):
    owner,a=await owned(request,record_id)
    action="/assets/"+record_id+"/action"
    config=await demo.read_demo(record_id)
    msg=request.session.pop("message","")
    body=f'<section><h2>{e(a["nombre"])}</h2><p class="status">{e(msg)}</p>{asset_details(a)}'
    body+=form(request,action,hidden("action","subscribe"),"Suscribir al webhook")
    body+=form(request,action,hidden("action","reauthorize"),"Renovar autorización")
    if a["canal"]=="whatsapp" and a["metadata"].get("requested_mode")=="standard":
        if not a["metadata"].get("registration_confirmed"):
            body+='<details><summary>Registrar número nuevo en Cloud API</summary><p>Únicamente para números nuevos cuya autorización y ausencia de Coexistence ya se verificaron. No uses esta acción para migrar ni cambiar un PIN existente.</p>'
            body+=form(request,action,hidden("action","register")+label_input("PIN nuevo de seis dígitos","pin","password",required=True,maxlength=6)+
                       '<label class="check"><input type="checkbox" name="confirm" value="yes" required> Confirmo que es un registro nuevo y el titular autorizó el PIN.</label>',"Registrar número")+"</details>"
    body+="</section>"
    body+='<section><h2>Prueba de mensajería</h2><p>Utiliza una cuenta de prueba autorizada. La respuesta se activa durante 24 horas; puedes desactivarla y atender conversaciones manualmente.</p>'
    body+=f'<p>Estado: <strong>{"Activa" if config and config["enabled"] else "Desactivada"}</strong></p>'
    body+=form(request,action,hidden("action","activate")+
        f'<label for="reply">Respuesta automática</label><textarea id="reply" name="reply" maxlength="1000" required>{e(config["reply"] if config else "")}</textarea>'+
        f'<label for="contact">Vía de atención humana real (teléfono, correo o indicaciones)</label><textarea id="contact" name="contact" maxlength="300" required>{e(config["contact"] if config else "")}</textarea>',"Activar respuesta por 24 horas")
    body+=form(request,action,hidden("action","deactivate"),"Desactivar respuesta")+link("/assets/"+record_id+"/inbox","Bandeja de prueba")
    if a["canal"]=="whatsapp":
        body+='<details><summary>Crear plantilla de utilidad</summary><p>Solo para una notificación transaccional real. Meta revisa la categoría y el contenido; no se garantiza su aprobación.</p>'
        body+=form(request,action,hidden("action","template")+label_input("Nombre de plantilla","name",placeholder="estado_solicitud",required=True,maxlength=100)+
                   '<label for="language">Idioma</label><select id="language" name="language"><option value="es_MX">Español (México)</option><option value="es">Español</option><option value="en_US">Inglés</option></select>'+
                   '<label for="text">Texto de la plantilla</label><textarea id="text" name="text" required maxlength="1024"></textarea>',"Enviar plantilla a Meta")+"</details>"
    else:
        body+='<details><summary>Opciones interactivas de revisión</summary><p>Las respuestas rápidas se incluyen en la prueba automática. Configurar las preguntas y el menú puede sustituir los valores previos de esta cuenta: usa únicamente un activo de pruebas.</p>'
        body+=form(request,action,hidden("action","profile")+ '<label class="check"><input type="checkbox" name="confirm" value="yes" required> Acepto modificar el menú y las preguntas de esta cuenta de prueba.</label>',"Configurar preguntas y menú")
        body+="</details>"
    body+='</section><section><h2>Desconectar</h2><p>Detiene la prueba y elimina la credencial y los datos de esta cuenta en Oraneta. No elimina la cuenta ni el número en Meta.</p>'
    body+=form(request,action,hidden("action","delete")+'<label class="check"><input type="checkbox" name="confirm" value="yes" required> Confirmo la eliminación local.</label>',"Eliminar conexión y datos locales")+"</section>"
    return page(request,"Cuenta autorizada",body)

@app.post("/assets/{record_id}/action")
async def asset_action(request:Request,record_id:str):
    owner,f=await form_action(request)
    _,a=await owned(request,record_id,False);action=f.get("action")
    if action=="delete" and f.get("confirm")=="yes":
        # No revocar ni desuscribir toda una cuenta de WhatsApp que puede tener otros números.
        await demo.erase_demo(record_id,a["canal"],a["meta_asset_id"])
        await run_in_threadpool(delete_asset,owner,record_id)
        await clear_client_jobs(a["cliente_id"])
        return RedirectResponse("/assets",303)
    if action=="reauthorize":
        await demo.deactivate(record_id)
        fields={"phone":a["nombre"]} if a["canal"]=="whatsapp" else (
            {"page":a["meta_asset_id"]} if a["canal"]=="messenger" else {"instagram":a["metadata"]["username"]})
        job=await create_job(owner,fields,str(a["cliente_id"]),a["meta_asset_id"])
        return RedirectResponse("/onboarding/"+job,303)
    if action=="deactivate":
        await demo.deactivate(record_id);request.session["message"]="Respuesta desactivada."
        return RedirectResponse("/assets/"+record_id,303)
    _,a=await owned(request,record_id,True)
    if action in ("subscribe","activate"):
        await messaging.subscribe(a)
        await run_in_threadpool(update_asset,owner,record_id,None,True)
        if action=="activate":
            await demo.activate(record_id,f.get("reply",""),f.get("contact",""),a["canal"],a["meta_asset_id"])
        request.session["message"]="Meta confirmó la suscripción." if action=="subscribe" else "Respuesta de prueba activada."
    elif action=="register" and f.get("confirm")=="yes":
        await messaging.register_standard(a,f.get("pin",""))
        await run_in_threadpool(update_asset,owner,record_id,{**a["metadata"],"registration_confirmed":True},None)
        request.session["message"]="Meta confirmó el registro."
    elif action=="template" and a["canal"]=="whatsapp":
        result=await messaging.create_template(a,f.get("name",""),f.get("language",""),f.get("text",""))
        request.session["message"]="Plantilla enviada: "+result["id"]+". Estado informado: "+result["status"]
    elif action=="profile" and f.get("confirm")=="yes":
        result=await messaging.profile_options(a,True)
        if not (result.get("success") or result.get("result")=="success"):
            raise GraphError("Meta no confirmó la configuración de interacción.")
        request.session["message"]="Meta confirmó la configuración de interacción."
    else:raise HTTPException(400,"Acción no admitida.")
    return RedirectResponse("/assets/"+record_id,303)

@app.get("/assets/{record_id}/inbox")
async def inbox(request:Request,record_id:str):
    _,a=await owned(request,record_id);data=await demo.read_demo(record_id)
    body=link("/assets/"+record_id,"Volver a cuenta")+link("/assets/"+record_id+"/inbox","Actualizar")
    if not data:return page(request,"Bandeja de prueba",body+"<section>Activa primero la demostración.</section>")
    for tkey,t in reversed(list(data["threads"].items())):
        body+=f'<section><h2>Conversación {e(tkey[:8])}</h2><p>{"Atención humana" if t["human"] else "Automatización"}</p>'
        for m in t["messages"]:
            tag={"incoming":"Usuario","human":"Persona","automatic":"Automatización"}[m["kind"]]
            body+=f'<div class="bubble {e(m["kind"])}"><small>{tag}</small><p>{e(m["text"])}</p><small>{e(m.get("delivery",""))}</small></div>'
        common=hidden("thread",tkey)
        body+=form(request,f"/assets/{record_id}/inbox",common+hidden("action","reply")+
                   '<label>Respuesta humana</label><textarea name="text" maxlength="1000" required></textarea>'+
                   ('<label class="check"><input type="checkbox" name="human_tag" value="yes"> Usar Human Agent para respuesta manual fuera de 24 horas</label>' if HUMAN_AGENT_APPROVED and a["canal"]!="whatsapp" else ""), "Enviar respuesta humana")
        for act,label in [("pause","Pausar automatización"),("resume","Reanudar automatización"),("delete","Eliminar conversación de esta bandeja")]:
            body+=form(request,f"/assets/{record_id}/inbox",common+hidden("action",act),label,"compact")
        body+="</section>"
    body+='<section><h2>Actividad de la prueba</h2>'+''.join(f'<p>{e(x["text"])}</p>' for x in data["events"])+("</section>")
    return page(request,"Bandeja de prueba",body)

@app.post("/assets/{record_id}/inbox")
async def inbox_post(request:Request,record_id:str):
    owner,f=await form_action(request);action=f.get("action");thread=f.get("thread","")
    _,a=await owned(request,record_id,action=="reply")
    if action=="reply":await demo.manual_reply(a,thread,f.get("text",""),f.get("human_tag")=="yes")
    else:await demo.thread_action(record_id,thread,action)
    return RedirectResponse("/assets/"+record_id+"/inbox",303)

def decode_signed_request(value):
    try:
        sig,body=value.split(".",1)
        padded=lambda x:x+"="*((4-len(x)%4)%4)
        signature=base64.urlsafe_b64decode(padded(sig))
        expected=hmac.new(META_APP_SECRET.encode(),body.encode(),hashlib.sha256).digest()
        if not hmac.compare_digest(signature,expected):raise ValueError()
        data=json.loads(base64.urlsafe_b64decode(padded(body)))
        if data.get("algorithm","").upper()!="HMAC-SHA256" or not str(data.get("user_id","")).isdigit():raise ValueError()
        return data
    except Exception:raise HTTPException(403,"Solicitud de Meta no válida.") from None

async def meta_delete(request):
    # Callback público firmado por Meta, no usa CSRF de la sesión del operador.
    f=await read_form(request);data=decode_signed_request(f.get("signed_request",""))
    rows=await run_in_threadpool(deletion_records,str(data["user_id"]))
    for a in rows:
        await demo.erase_demo(str(a["id"]),a["canal"],a["meta_asset_id"])
        await run_in_threadpool(delete_asset,a["owner_key"],str(a["id"]))
        await clear_client_jobs(a["cliente_id"])
    confirmation=secrets.token_urlsafe(24)
    await redis_client.set("oraneta:v2:deletion:"+confirmation,
        "completed" if rows else "no_matching_records",ex=30*86400)
    return confirmation

@app.post("/meta/data-deletion")
async def data_deletion(request:Request):
    confirmation=await meta_delete(request)
    return {"url":BASE_URL+"/meta/data-deletion/"+confirmation,"confirmation_code":confirmation}

@app.post("/meta/deauthorization")
async def deauthorize(request:Request):
    await meta_delete(request);return {"status":"ok"}

@app.get("/meta/data-deletion/{confirmation}")
async def deletion_status(request:Request,confirmation:str):
    status=await redis_client.get("oraneta:v2:deletion:"+confirmation)
    if not status:raise HTTPException(404,"Solicitud no encontrada o expirada.")
    msg="Los registros asociados encontrados fueron eliminados." if status=="completed" else "No se encontraron registros asociados. Si necesitas asistencia, contacta a Oraneta."
    return page(request,"Solicitud de eliminación","<section>"+e(msg)+"</section>",False)

"""Flujos verificados a nivel de activo; los resultados fallidos no equivalen a inelegibilidad."""
from starlette.concurrency import run_in_threadpool
from graph import graph, debug_token, GraphError
from meta_assets import get_instagram_assets, get_pages_with_credentials, page_matches, MetaAssetError
from instagram_messaging import check_instagram_conversations, InstagramMessagingError
from onboarding_store import persist_asset
from config import META_APP_ID

def ok_id(value):
    value=str(value or "")
    return value if value.isascii() and value.isdigit() and len(value)<=40 else ""

async def connect_instagram(owner, job, token):
    debug=await debug_token(token,("instagram_basic","instagram_manage_messages"))
    assigned=await get_instagram_assets(token)
    matches=[a for a in assigned["instagram_accounts"] if ok_id(a.get("id")) and
             str(a.get("username","")).casefold()==job["fields"]["instagram"].casefold()]
    if len(matches)!=1:
        raise GraphError("No se encontró una cuenta profesional autorizada que coincida. Comprueba el usuario seleccionado.")
    account=matches[0]
    account_id=ok_id(account["id"])
    if job.get("expected_asset_id") and job["expected_asset_id"]!=account_id:
        raise GraphError("La cuenta no coincide con el registro que se está renovando.")
    try:
        access=await check_instagram_conversations(account_id,token)
    except InstagramMessagingError:
        access=False
    if not access:
        raise GraphError("La cuenta coincide, pero Meta no confirma el acceso a conversaciones.")
    # Guardar antes de suscribir: permite detectar eventos sin perder la credencial.
    record_id=await run_in_threadpool(persist_asset,owner,job["client_id"],"instagram",account_id,
        "@"+str(account["username"]),token,{"username":account["username"],"conversations_checked":True},
        debug,False,ok_id(assigned["client_business_id"]) or None)
    return {"record_id":record_id,"status":"identificado","summary":"Cuenta autorizada y acceso a conversaciones confirmado. Falta activar el webhook de prueba."}

async def connect_messenger(owner, job, token):
    auth=await debug_token(token,("pages_show_list","pages_messaging","pages_manage_metadata"))
    pages=await get_pages_with_credentials(token)
    matches=[p for p in pages if ok_id(p.get("id")) and page_matches(job["fields"]["messenger"],p)]
    if len(matches)!=1:
        raise GraphError("No hay una coincidencia única entre las páginas autorizadas. Prueba con el nombre exacto o ID de la página.")
    page=matches[0]
    page_id=ok_id(page["id"])
    if job.get("expected_asset_id") and job["expected_asset_id"]!=page_id:
        raise GraphError("La página no coincide con el registro que se está renovando.")
    page_token=page.get("access_token")
    if not isinstance(page_token,str) or not page_token:
        raise GraphError("Meta no devolvió una credencial de la página. Revisa el acceso de administrador.")
    debug=await debug_token(page_token,("pages_messaging","pages_manage_metadata"))
    if debug.get("type")!="PAGE" or str(debug.get("profile_id") or "")!=page_id:
        raise GraphError("La credencial no corresponde a la página seleccionada.")
    tasks=page.get("tasks")
    if isinstance(tasks,list) and not ("MESSAGING" in tasks or "MANAGE" in tasks):
        raise GraphError("La página no tiene una tarea de mensajería autorizada.")
    # Meta puede no devolver client_business_id para tokens de página.
    business=None
    try:
        business=ok_id((await graph("GET","me",token,params={"fields":"client_business_id"})).get("client_business_id")) or None
    except GraphError:
        pass
    if auth.get("user_id") and not debug.get("user_id"):
        debug["user_id"]=auth["user_id"]
    record_id=await run_in_threadpool(persist_asset,owner,job["client_id"],"messenger",page_id,
        str(page.get("name") or page_id),page_token,{"username":page.get("username"),"page_id":page_id},
        debug,False,business)
    return {"record_id":record_id,"status":"identificado","summary":"Página y credencial verificadas. Falta activar el webhook de prueba."}

"""APIs de prueba con credenciales recuperadas de la cuenta autorizada."""
from graph import graph, GraphError
from config import HUMAN_AGENT_APPROVED

async def subscribe(asset):
    channel=asset["canal"]; token=asset["token"]; ident=asset["meta_asset_id"]
    if channel=="whatsapp":
        edge=asset["metadata"]["waba_id"]+"/subscribed_apps"
        data=await graph("POST",edge,token)
    else:
        data=await graph("POST",ident+"/subscribed_apps",token,
                         data={"subscribed_fields": "messages,messaging_postbacks,message_echoes" if channel=="messenger" else "messages,messaging_postbacks"})
    if data.get("success") is not True:
        raise GraphError("Meta no confirmó la suscripción al webhook.")
    return True

async def unsubscribe(asset):
    channel=asset["canal"]
    ident=asset["metadata"]["waba_id"] if channel=="whatsapp" else asset["meta_asset_id"]
    data=await graph("DELETE",ident+"/subscribed_apps",asset["token"])
    if not data.get("success"):
        raise GraphError("Meta no confirmó la desconexión.")

async def register_standard(asset, pin):
    if asset["canal"]!="whatsapp" or asset["metadata"]["requested_mode"]!="standard":
        raise GraphError("El registro de número solo corresponde a WhatsApp estándar.")
    if asset["metadata"].get("coexistence_status")!="not_active":
        raise GraphError("No se ha confirmado que el número esté fuera de Coexistence. No se intentó registrar.")
    if not pin.isascii() or not pin.isdigit() or len(pin)!=6:
        raise GraphError("El PIN de verificación en dos pasos debe tener seis dígitos.")
    data=await graph("POST",asset["meta_asset_id"]+"/register",asset["token"],
                     json={"messaging_product":"whatsapp","pin":pin})
    if not data.get("success"):
        raise GraphError("Meta no confirmó el registro.")
    return True

async def send_reply(asset, recipient, text, quick=False, human_tag=False):
    channel=asset["canal"]
    if not 1<=len(text.strip())<=1000:
        raise GraphError("Introduce una respuesta de hasta 1,000 caracteres.")
    if human_tag and (not HUMAN_AGENT_APPROVED or channel=="whatsapp" or quick):
        raise GraphError("Human Agent no está habilitado.")
    if channel=="whatsapp":
        # BSUID y teléfono son distintos. No inventar teléfono a partir de un BSUID.
        field="to_user_id" if recipient.get("kind")=="bsuid" else "to"
        body={"messaging_product":"whatsapp",field:recipient["id"],
              "type":"text","text":{"body":text}}
    else:
        body={"recipient":{"id":recipient["id"]},"message":{"text":text}}
        if channel=="messenger":
            body["messaging_type"]="MESSAGE_TAG" if human_tag else "RESPONSE"
        if human_tag:
            body["tag"]="HUMAN_AGENT"
        elif quick:
            body["message"]["quick_replies"]=[
                {"content_type":"text","title":"Hablar con persona","payload":"ORANETA_HUMAN"},
                {"content_type":"text","title":"Información","payload":"ORANETA_INFO"}]
    data=await graph("POST",asset["meta_asset_id"]+"/messages",asset["token"],json=body)
    message_id=data.get("message_id") or ((data.get("messages") or [{}])[0].get("id"))
    if not message_id:
        raise GraphError("Meta no confirmó el envío.")
    return str(message_id)

async def create_template(asset,name,language,text):
    import re
    if not re.fullmatch(r"[a-z0-9_]{3,100}",name) or not text.strip() or len(text)>1024:
        raise GraphError("Nombre de plantilla inválido o texto vacío/demasiado largo.")
    if language not in ("es","es_MX","en_US"):
        raise GraphError("Idioma no admitido.")
    data=await graph("POST",asset["metadata"]["waba_id"]+"/message_templates",asset["token"],
                     json={"name":name,"language":language,"category":"UTILITY",
                           "components":[{"type":"BODY","text":text}]})
    if not data.get("id"):
        raise GraphError("Meta no confirmó la creación de la plantilla.")
    return {"id":str(data["id"]),"status":str(data.get("status") or "sin confirmar")}

async def profile_options(asset, enable):
    """Solo se modifica a solicitud explícita; se verifica la API en pruebas reales."""
    if asset["canal"]=="whatsapp":
        raise GraphError("No aplica a WhatsApp.")
    ident=asset["meta_asset_id"]; token=asset["token"]
    platform={"platform":"instagram"} if asset["canal"]=="instagram" else {}
    if enable:
        body={**platform,"ice_breakers":[{"call_to_actions":[
            {"question":"Hablar con una persona","payload":"ORANETA_HUMAN"},
            {"question":"Información","payload":"ORANETA_INFO"}],"locale":"default"}],
            "persistent_menu":[{"locale":"default","composer_input_disabled":False,
            "call_to_actions":[{"type":"postback","title":"Hablar con una persona","payload":"ORANETA_HUMAN"}]}]}
        return await graph("POST",ident+"/messenger_profile",token,json=body)
    return await graph("DELETE",ident+"/messenger_profile",token,
                       json={**platform,"fields":["ice_breakers","persistent_menu"]})

"""Graph API: usa únicamente HTTPS fijo, nunca URLs de paginación suministradas por Meta."""
import logging
import httpx
from config import META_GRAPH_API_URL, META_APP_ID, META_APP_SECRET
log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

class GraphError(Exception):
    def __init__(self, reason, code=None, subcode=None):
        super().__init__(reason)
        self.code, self.subcode = code, subcode

async def graph(method, endpoint, token, **kwargs):
    if not token or endpoint.startswith(("/", "http")) or ".." in endpoint:
        raise GraphError("Autorización o recurso no válido.")
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            response = await client.request(method, META_GRAPH_API_URL + "/" + endpoint,
                                            headers={"Authorization": "Bearer " + token}, **kwargs)
        data = response.json()
    except (httpx.RequestError, ValueError):
        raise GraphError("No fue posible comunicarse con Meta. Intenta nuevamente.") from None
    if not isinstance(data, dict):
        raise GraphError("Meta devolvió información incompleta.")
    if not response.is_success or "error" in data:
        error = data.get("error") or {}
        code, sub = error.get("code"), error.get("error_subcode")
        log.warning("Meta rechazó operación: HTTP %s code=%s subcode=%s trace=%s",
                    response.status_code, code, sub, error.get("fbtrace_id"))
        reason = {
            190: "La autorización dejó de ser válida. Vuelve a conectar la cuenta.",
            10: "Meta no concede el acceso requerido para esta operación.",
            200: "El negocio aún no ha concedido el permiso necesario o falta la aprobación de Meta.",
            100: "Meta no permite esta consulta con la cuenta o los permisos actuales.",
            4: "Meta está limitando temporalmente las solicitudes.",
        }.get(code, "Meta no pudo completar la operación. Revisa la cuenta y sus permisos.")
        raise GraphError(reason, code, sub)
    return data

async def graph_list(edge, token, fields, **extra):
    params = {"fields": fields, "limit": 100, **extra}
    items, seen = [], set()
    for _ in range(100):
        data = await graph("GET", edge, token, params=params)
        if not isinstance(data.get("data"), list):
            raise GraphError("Meta no devolvió la lista solicitada.")
        items.extend(x for x in data["data"] if isinstance(x, dict))
        paging = data.get("paging") or {}
        if not paging.get("next"):
            return items
        cursor = (paging.get("cursors") or {}).get("after")
        if not cursor or cursor in seen:
            break
        seen.add(cursor)
        params["after"] = cursor
    raise GraphError("La consulta de activos quedó incompleta.")

async def debug_token(token, required=()):
    data = (await graph("GET", "debug_token", META_APP_ID + "|" + META_APP_SECRET,
                        params={"input_token": token})).get("data", {})
    if data.get("is_valid") is not True or str(data.get("app_id")) != META_APP_ID:
        raise GraphError("La autorización no corresponde a esta aplicación.")
    if not set(required).issubset(set(data.get("scopes") or [])):
        raise GraphError("Faltan permisos necesarios. Autoriza nuevamente el canal.")
    return data

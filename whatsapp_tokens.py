
import logging
import httpx

from config import (
    META_APP_ID,
    META_APP_SECRET,
    META_GRAPH_API_URL
)

logger = logging.getLogger(__name__)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class WhatsAppTokenError(Exception):
    pass


async def exchange_whatsapp_code(code: str) -> dict:

    if not code or not code.strip():
        raise WhatsAppTokenError(
            "Código de autorización inválido"
        )

    params = {
        "client_id": META_APP_ID,
        "client_secret": META_APP_SECRET,
        "code": code
    }

    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False
        ) as client:

            response = await client.get(
                f"{META_GRAPH_API_URL}/oauth/access_token",
                params=params
            )

    except httpx.RequestError:
        raise WhatsAppTokenError(
            "Error de comunicación con Meta"
        ) from None

    if response.status_code != 200:

        diagnostic = {
            "http_status": response.status_code
        }

        try:
            error = response.json().get("error", {})

            diagnostic.update({
                "code": error.get("code"),
                "error_subcode": error.get("error_subcode"),
                "fbtrace_id": error.get("fbtrace_id")
            })

        except (ValueError, AttributeError):
            pass

        logger.warning(
            "Diagnóstico WhatsApp: %s",
            diagnostic
        )

        raise WhatsAppTokenError(
            f"Meta rechazó el intercambio: {diagnostic}"
        )

    try:
        data = response.json()

    except ValueError:
        raise WhatsAppTokenError(
            "Respuesta inválida de Meta"
        ) from None

    if not isinstance(data, dict) or not data.get("access_token"):
        raise WhatsAppTokenError(
            "Meta no devolvió un token de acceso"
        )

    return data

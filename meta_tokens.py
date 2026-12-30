import logging
import httpx

from config import (
    META_APP_ID,
    META_APP_SECRET,
    META_GRAPH_API_URL,
    META_REDIRECT_URI
)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

META_TOKEN_URL = f"{META_GRAPH_API_URL}/oauth/access_token"


class MetaTokenError(Exception):
    pass


async def exchange_code_for_token(code: str) -> dict:
    if not code or not code.strip():
        raise MetaTokenError(
            "Código de autorización inválido"
        )

    params = {
        "client_id": META_APP_ID,
        "client_secret": META_APP_SECRET,
        "redirect_uri": META_REDIRECT_URI,
        "code": code
    }

    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False
        ) as client:
            response = await client.get(
                META_TOKEN_URL,
                params=params
            )

    except httpx.RequestError:
        raise MetaTokenError(
            "Error de comunicación con Meta"
        ) from None

    if response.status_code != 200:
        try:
            error = response.json().get("error", {})

            diagnostic = {
                "http_status": response.status_code,
                "code": error.get("code"),
                "error_subcode": error.get("error_subcode"),
                "fbtrace_id": error.get("fbtrace_id")
            }

            logging.getLogger(__name__).warning(
                "Diagnóstico Meta: %s",
                diagnostic
            )

        except (ValueError, AttributeError):
            pass

        raise MetaTokenError(
            f"Meta rechazó el intercambio: HTTP "
            f"{response.status_code}"
        )

    try:
        data = response.json()
    except ValueError:
        raise MetaTokenError(
            "Respuesta inválida de Meta"
        ) from None

    if not isinstance(data, dict) or not data.get("access_token"):
        raise MetaTokenError(
            "Meta no devolvió un token de acceso"
        )

    return data
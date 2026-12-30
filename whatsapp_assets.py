import logging
import re

import httpx

from config import META_GRAPH_API_URL


logger = logging.getLogger(__name__)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class WhatsAppAssetError(Exception):
    pass


async def get_coexistence_status(
    client: httpx.AsyncClient,
    headers: dict,
    phone_number_id: str
) -> dict:

    status = {
        "is_on_biz_app": None,
        "platform_type": None,
        "coexistence_status": "not_validated"
    }

    try:

        response = await client.get(
            f"{META_GRAPH_API_URL}/{phone_number_id}",
            headers=headers,
            params={
                "fields": "id,is_on_biz_app,platform_type"
            }
        )

        if response.status_code != 200:

            logger.warning(
                "Consulta de Coexistence rechazada: HTTP %s",
                response.status_code
            )

            return status

        payload = response.json()

        if (
            not isinstance(payload, dict)
            or str(payload.get("id")) != phone_number_id
        ):
            return status

        is_on_biz_app = payload.get("is_on_biz_app")
        platform_type = payload.get("platform_type")

        if isinstance(is_on_biz_app, bool):
            status["is_on_biz_app"] = is_on_biz_app

        if isinstance(platform_type, str) and platform_type:
            status["platform_type"] = platform_type

        if (
            status["is_on_biz_app"] is True
            and status["platform_type"] == "CLOUD_API"
        ):
            status["coexistence_status"] = "active"

        elif status["is_on_biz_app"] is False:

            status["coexistence_status"] = "not_active"

        return status

    except (httpx.RequestError, ValueError):

        logger.warning(
            "No fue posible consultar el estado de Coexistence"
        )

        return status


async def get_whatsapp_assets(
    access_token: str,
    waba_id: str,
    phone_number_id: str
) -> dict:

    if not isinstance(access_token, str) or not access_token.strip():

        raise WhatsAppAssetError(
            "Token de acceso inválido"
        )

    if not isinstance(waba_id, str) or not re.fullmatch(r"[0-9]+", waba_id):

        raise WhatsAppAssetError(
            "WABA ID inválido"
        )

    if (
        not isinstance(phone_number_id, str)
        or not re.fullmatch(r"[0-9]+", phone_number_id)
    ):

        raise WhatsAppAssetError(
            "Phone Number ID inválido"
        )

    url = f"{META_GRAPH_API_URL}/{waba_id}/phone_numbers"

    headers = {
        "Authorization": f"Bearer {access_token}"
    }

    params = {
        "fields": "id,display_phone_number,verified_name",
        "limit": 100
    }

    visited_cursors = set()

    try:

        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False
        ) as client:

            while True:

                response = await client.get(
                    url,
                    headers=headers,
                    params=params
                )

                if response.status_code != 200:

                    logger.warning(
                        "Consulta WhatsApp rechazada: HTTP %s",
                        response.status_code
                    )

                    raise WhatsAppAssetError(
                        "Meta rechazó la consulta de WhatsApp"
                    )

                payload = response.json()

                if (
                    not isinstance(payload, dict)
                    or not isinstance(payload.get("data"), list)
                ):

                    raise WhatsAppAssetError(
                        "Respuesta inválida de Meta"
                    )

                for phone in payload["data"]:

                    if not isinstance(phone, dict):
                        continue

                    if str(phone.get("id")) != phone_number_id:
                        continue

                    if not phone.get("display_phone_number"):

                        raise WhatsAppAssetError(
                            "Meta no devolvió el teléfono"
                        )

                    coexistence = await get_coexistence_status(
                        client,
                        headers,
                        phone_number_id
                    )

                    return {
                        "validated": True,
                        "channel": "whatsapp",
                        "waba_id": waba_id,
                        "phone_number_id": phone_number_id,
                        "display_phone_number": phone[
                            "display_phone_number"
                        ],
                        "verified_name": phone.get(
                            "verified_name"
                        ),
                        **coexistence
                    }

                paging = payload.get("paging", {})

                if not isinstance(paging, dict):

                    raise WhatsAppAssetError(
                        "Paginación inválida de Meta"
                    )

                if not paging.get("next"):
                    break

                cursors = paging.get("cursors", {})

                if not isinstance(cursors, dict):

                    raise WhatsAppAssetError(
                        "Paginación inválida de Meta"
                    )

                cursor = cursors.get("after")

                if (
                    not isinstance(cursor, str)
                    or not cursor
                    or cursor in visited_cursors
                ):

                    raise WhatsAppAssetError(
                        "Paginación inválida de Meta"
                    )

                visited_cursors.add(cursor)
                params["after"] = cursor

    except httpx.RequestError:

        raise WhatsAppAssetError(
            "Error de comunicación con Meta"
        ) from None

    except ValueError:

        raise WhatsAppAssetError(
            "Respuesta inválida de Meta"
        ) from None

    raise WhatsAppAssetError(
        "El teléfono no pertenece al WABA indicado"
    )
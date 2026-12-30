import httpx

from config import META_GRAPH_API_URL


class InstagramMessagingError(Exception):
    pass


async def graph_request(
    method: str,
    account_id: str,
    edge: str,
    access_token: str,
    **kwargs
) -> dict:
    if not account_id.isascii() or not account_id.isdigit():
        raise InstagramMessagingError("ID de Instagram inválido")

    if not access_token:
        raise InstagramMessagingError("Token no disponible")

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=False
        ) as client:
            response = await client.request(
                method,
                f"{META_GRAPH_API_URL}/{account_id}/{edge}",
                headers={"Authorization": f"Bearer {access_token}"},
                **kwargs
            )

        data = response.json()

    except (httpx.RequestError, ValueError):
        raise InstagramMessagingError(
            "Error de comunicación con Meta"
        ) from None

    if not isinstance(data, dict):
        raise InstagramMessagingError("Respuesta inválida de Meta")

    if not response.is_success or "error" in data:
        error = data.get("error") or {}
        if not isinstance(error, dict):
            error = {}

        raise InstagramMessagingError(
            f"HTTP {response.status_code}; "
            f"código {error.get('code')}; "
            f"subcódigo {error.get('error_subcode')}"
        )

    return data


async def subscribe_instagram_account(
    account_id: str,
    access_token: str
) -> bool:
    data = await graph_request(
        "POST", account_id, "subscribed_apps", access_token,
        data={"subscribed_fields": "messages"}
    )
    return data.get("success") is True


async def check_instagram_conversations(
    account_id: str,
    access_token: str
) -> bool:
    data = await graph_request(
        "GET", account_id, "conversations", access_token,
        params={"platform": "instagram", "fields": "id", "limit": 1}
    )
    return isinstance(data.get("data"), list)


async def send_instagram_reply(
    account_id: str,
    sender_id: str,
    access_token: str,
    text: str
) -> bool:
    if not sender_id.isascii() or not sender_id.isdigit():
        raise InstagramMessagingError("Remitente inválido")

    if not text.strip() or len(text.encode("utf-8")) > 1000:
        raise InstagramMessagingError("Texto inválido")

    data = await graph_request(
        "POST", account_id, "messages", access_token,
        json={
            "recipient": {"id": sender_id},
            "message": {"text": text}
        }
    )
    return bool(data.get("message_id"))
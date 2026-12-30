
import logging
import httpx

from config import (
    META_GRAPH_API_URL,
    META_APP_ID,
    META_APP_SECRET
)


# Evitar que se registren tokens de acceso en los logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class MetaAssetError(Exception):
    pass


async def get_instagram_assets(access_token: str) -> dict:

    headers = {
        "Authorization": f"Bearer {access_token}"
    }

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=False
    ) as client:

        async def consultar(endpoint, params):

            try:
                response = await client.get(
                    f"{META_GRAPH_API_URL}/{endpoint}",
                    headers=headers,
                    params=params
                )

                response.raise_for_status()
                return response.json()

            except (httpx.HTTPError, ValueError):
                raise MetaAssetError(
                    f"Error consultando Meta: {endpoint}"
                ) from None

        business = await consultar(
            "me",
            {"fields": "client_business_id"}
        )

        business_id = business.get("client_business_id")

        if not business_id:
            raise MetaAssetError(
                "Meta no devolvió el Business ID"
            )

        accounts = []
        params = {"fields": "id,username"}
        seen_cursors = set()

        while True:

            result = await consultar(
                "me/assigned_instagram_accounts",
                params
            )

            accounts.extend(result.get("data", []))

            paging = result.get("paging", {})

            if not paging.get("next"):
                break

            cursor = paging.get("cursors", {}).get("after")

            if not cursor or cursor in seen_cursors:
                raise MetaAssetError(
                    "Paginación de Meta inválida"
                )

            seen_cursors.add(cursor)
            params["after"] = cursor

        return {
            "client_business_id": business_id,
            "instagram_accounts": accounts,
            "total_accounts": len(accounts)
        }




async def get_validation_businesses(access_token: str) -> dict:

    if not access_token or not access_token.strip():
        raise MetaAssetError("Token de acceso inválido")

    app_access_token = f"{META_APP_ID}|{META_APP_SECRET}"

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=False
    ) as client:

        async def consultar(endpoint, headers, params):

            try:
                response = await client.get(
                    f"{META_GRAPH_API_URL}/{endpoint}",
                    headers=headers,
                    params=params
                )

                response.raise_for_status()
                result = response.json()

                if not isinstance(result, dict):
                    raise ValueError("Respuesta inválida")

                return result

            except (httpx.HTTPError, ValueError):
                raise MetaAssetError(
                    f"Error consultando Meta: {endpoint}"
                ) from None

        async def consultar_lista(endpoint, headers, fields):

            items = []
            params = {
                "fields": fields,
                "limit": 100
            }
            seen_cursors = set()

            while True:

                result = await consultar(
                    endpoint,
                    headers,
                    params
                )

                if not isinstance(result.get("data"), list):
                    raise MetaAssetError(
                        "Respuesta inválida de Meta"
                    )

                items.extend(result["data"])

                paging = result.get("paging", {})

                if not paging.get("next"):
                    break

                cursor = paging.get("cursors", {}).get("after")

                if not cursor or cursor in seen_cursors:
                    raise MetaAssetError(
                        "Paginación inválida de Meta"
                    )

                seen_cursors.add(cursor)
                params["after"] = cursor

            return items

        # 1. Validar el token.

        result = await consultar(
            "debug_token",
            {
                "Authorization": f"Bearer {app_access_token}"
            },
            {
                "input_token": access_token
            }
        )

        data = result.get("data", {})

        if data.get("is_valid") is not True:
            raise MetaAssetError("Token de Meta inválido")

        if str(data.get("app_id")) != str(META_APP_ID):
            raise MetaAssetError(
                "El token pertenece a otra aplicación"
            )

        scopes = data.get("scopes", [])

        if "business_management" not in scopes:
            raise MetaAssetError(
                "Falta el permiso business_management"
            )

        # 2. Identificar los activos autorizados.

        def get_target_ids(scope):

            authorized_ids = []

            if scope not in scopes:
                return authorized_ids

            for permission in data.get("granular_scopes", []):

                if permission.get("scope") != scope:
                    continue

                for target in permission.get("target_ids") or []:

                    target_id = str(target)

                    if (
                        target_id.isascii()
                        and target_id.isdigit()
                        and target_id not in authorized_ids
                    ):
                        authorized_ids.append(target_id)

            return authorized_ids

        authorized_business_ids = get_target_ids(
            "business_management"
        )

        authorized_waba_ids = set(
            get_target_ids("whatsapp_business_management")
        )

        if not authorized_business_ids:
            raise MetaAssetError(
                "Meta no devolvió Business IDs autorizados"
            )

        headers = {
            "Authorization": f"Bearer {access_token}"
        }

        businesses = []

        # 3. Recuperar los negocios autorizados.

        for business_id in authorized_business_ids:

            business = await consultar(
                business_id,
                headers,
                {"fields": "id,name"}
            )

            if str(business.get("id")) != business_id:
                raise MetaAssetError("Business ID incorrecto")

            whatsapp_accounts = []
            whatsapp_status = "authorization_not_confirmed"

            # 4. Recuperar las cuentas de WhatsApp autorizadas.

            if authorized_waba_ids:

                try:

                    accounts = await consultar_lista(
                        f"{business_id}/owned_whatsapp_business_accounts",
                        headers,
                        "id,name"
                    )

                    seen_wabas = set()

                    for account in accounts:

                        waba_id = str(account.get("id"))

                        if (
                            waba_id not in authorized_waba_ids
                            or waba_id in seen_wabas
                        ):
                            continue

                        seen_wabas.add(waba_id)

                        phone_numbers = {}
                        phone_status = "pending"

                        # 5. Recuperar los números de cada WABA.

                        try:

                            phones = await consultar_lista(
                                f"{waba_id}/phone_numbers",
                                headers,
                                "id,display_phone_number,verified_name"
                            )

                            for phone in phones:

                                phone_id = str(
                                    phone.get("id", "")
                                )

                                if (
                                    phone_id.isascii()
                                    and phone_id.isdigit()
                                ):

                                    phone_numbers[phone_id] = {
                                        "phone_number_id": phone_id,
                                        "display_phone_number": phone.get(
                                            "display_phone_number"
                                        ),
                                        "verified_name": phone.get(
                                            "verified_name"
                                        )
                                    }

                            phone_status = (
                                "phone_numbers_retrieved"
                                if phone_numbers
                                else "no_phone_numbers"
                            )

                        except MetaAssetError:

                            phone_numbers.clear()
                            phone_status = "lookup_failed"

                        whatsapp_accounts.append({
                            "waba_id": waba_id,
                            "name": account.get("name"),
                            "phone_numbers": list(
                                phone_numbers.values()
                            ),
                            "total_phone_numbers": (
                                None
                                if phone_status == "lookup_failed"
                                else len(phone_numbers)
                            ),
                            "phone_status": phone_status
                        })

                    whatsapp_status = (
                        "accounts_retrieved"
                        if whatsapp_accounts
                        else "no_authorized_owned_accounts"
                    )

                except MetaAssetError:

                    whatsapp_accounts.clear()
                    whatsapp_status = "lookup_failed"

            # 6. Consolidar los activos recuperados.

            businesses.append({
                "id": business_id,
                "name": business.get("name"),
                "whatsapp_business_accounts": whatsapp_accounts,
                "total_whatsapp_accounts": len(whatsapp_accounts),
                "whatsapp_status": whatsapp_status
            })

    return {
        "businesses": businesses,
        "total_businesses": len(businesses)
    }


def normalize_whatsapp_number(value: str) -> str:

    import re

    if not isinstance(value, str):
        return ""

    value = value.strip()

    if not re.fullmatch(r"\+[0-9 ()-]+", value):
        return ""

    digits = re.sub(r"[^0-9]", "", value)

    # Normalización de números mexicanos para comparación.

    if digits.startswith("521") and len(digits) == 13:
        digits = "52" + digits[3:]

    if digits.startswith("52") and len(digits) != 12:
        return ""

    if not 7 <= len(digits) <= 15:
        return ""

    if digits.startswith("0"):
        return ""

    return digits


def match_whatsapp_number(
    requested_phone: str,
    assets: dict
) -> dict:

    normalized = normalize_whatsapp_number(
        requested_phone
    )

    if not normalized:
        return {
            "status": "invalid_phone_format",
            "phone_matched": False
        }

    matches = {}
    lookup_complete = True

    for business in assets.get("businesses", []):

        if business.get("whatsapp_status") not in (
            "accounts_retrieved",
            "no_authorized_owned_accounts"
        ):
            lookup_complete = False

        for account in business.get(
            "whatsapp_business_accounts", []
        ):

            if account.get("phone_status") not in (
                "phone_numbers_retrieved",
                "no_phone_numbers"
            ):
                lookup_complete = False

            for phone in account.get("phone_numbers", []):

                registered = normalize_whatsapp_number(
                    "+" + str(phone.get("display_phone_number") or "").lstrip("+")
                )

                if registered != normalized:
                    continue

                key = (
                    business["id"],
                    account["waba_id"],
                    phone["phone_number_id"]
                )

                matches[key] = {
                    "business_id": business["id"],
                    "business_name": business.get("name"),
                    "waba_id": account["waba_id"],
                    "phone_number_id": phone["phone_number_id"],
                    "display_phone_number": phone.get(
                        "display_phone_number"
                    ),
                    "verified_name": phone.get("verified_name")
                }

    if not matches:
        return {
            "status": (
                "phone_not_found"
                if lookup_complete
                else "lookup_incomplete"
            ),
            "phone_matched": False
        }

    if len(matches) > 1:
        return {
            "status": "multiple_matches",
            "phone_matched": False
        }

    return {
        "status": "phone_matched",
        "phone_matched": True,
        "lookup_complete": lookup_complete,
        "assets": next(iter(matches.values()))
    }

async def get_facebook_pages(access_token: str) -> dict:

    if not isinstance(access_token, str) or not access_token.strip():
        raise MetaAssetError("Token de acceso inválido")

    headers = {
        "Authorization": f"Bearer {access_token}"
    }

    params = {
        "fields": "id,name",
        "limit": 100
    }

    pages = {}
    seen_cursors = set()

    try:

        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False
        ) as client:

            while True:

                response = await client.get(
                    f"{META_GRAPH_API_URL}/me/accounts",
                    headers=headers,
                    params=params
                )

                response.raise_for_status()
                result = response.json()

                if (
                    not isinstance(result, dict)
                    or not isinstance(result.get("data"), list)
                ):
                    raise MetaAssetError(
                        "Respuesta inválida de Meta"
                    )

                for page in result["data"]:

                    if not isinstance(page, dict):
                        continue

                    page_id = str(page.get("id", ""))

                    if not page_id.isascii() or not page_id.isdigit():
                        continue

                    pages[page_id] = {
                        "page_id": page_id,
                        "name": page.get("name")
                    }

                paging = result.get("paging") or {}

                if not paging.get("next"):
                    break

                cursor = paging.get("cursors", {}).get("after")

                if not cursor or cursor in seen_cursors:
                    raise MetaAssetError(
                        "Paginación inválida de Meta"
                    )

                seen_cursors.add(cursor)
                params["after"] = cursor

    except (httpx.HTTPError, ValueError):
        raise MetaAssetError(
            "Error consultando las páginas de Facebook"
        ) from None

    return {
        "facebook_pages": list(pages.values()),
        "total_pages": len(pages)
    }


def normalize_ig(value):
    import re
    value = value.strip().removeprefix("@")
    return value.lower() if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", value) else ""


def page_input(value):
    from urllib.parse import urlsplit, parse_qs
    value = value.strip()
    if not value or len(value)>200:
        return ""
    if value.startswith(("https://","http://")):
        u=urlsplit(value)
        if u.hostname not in ("facebook.com","www.facebook.com","m.facebook.com","fb.com","www.fb.com"):
            return ""
        if u.path == "/profile.php":
            value=parse_qs(u.query).get("id",[""])[0]
        else:
            value=u.path.strip("/")
            if "/" in value:
                return ""
    if "://" in value or any(ord(c)<32 for c in value):
        return ""
    return value.removeprefix("@").strip()


async def get_pages_with_credentials(token):
    from graph import graph_list, GraphError
    # username puede no estar disponible; no confundir una falta de permiso con rechazo.
    try:
        return await graph_list("me/accounts",token,"id,name,username,access_token,tasks")
    except GraphError as exc:
        if exc.code != 100:
            raise
        return await graph_list("me/accounts",token,"id,name,access_token,tasks")


def page_matches(query, page):
    value=page_input(query).casefold()
    return bool(value and value in {str(page.get(k) or "").casefold() for k in ("id","name","username")})

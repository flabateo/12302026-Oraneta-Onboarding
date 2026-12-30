import secrets
from urllib.parse import urlencode
from config import (META_APP_ID, META_IG_CONFIG_ID, META_MESSENGER_CONFIG_ID,
                    META_VALIDATION_CONFIG_ID, META_REDIRECT_URI)

def generate_state():
    return secrets.token_urlsafe(32)

def build_login_url(channel, state):
    config_id = {
        "instagram": META_IG_CONFIG_ID,
        "messenger": META_MESSENGER_CONFIG_ID,
        "validation": META_VALIDATION_CONFIG_ID,
    }.get(channel)
    if not config_id or not config_id.isdigit():
        raise ValueError("Configura el inicio de sesión del canal en Meta.")
    return "https://www.facebook.com/dialog/oauth?" + urlencode({
        "client_id": META_APP_ID, "config_id": config_id, "display": "popup",
        "override_default_response_type": "true", "redirect_uri": META_REDIRECT_URI,
        "response_type": "code", "state": state, "prompt": "login",
    })

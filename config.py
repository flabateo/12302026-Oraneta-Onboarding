
import os
from dotenv import load_dotenv

load_dotenv()

META_APP_ID = os.environ["META_APP_ID"]
META_APP_SECRET = os.environ["META_APP_SECRET"]
META_BUSINESS_ID = os.environ["META_BUSINESS_ID"]

META_WA_CONFIG_ID = os.environ["META_WA_CONFIG_ID"]
META_IG_CONFIG_ID = os.environ["META_IG_CONFIG_ID"]
META_VALIDATION_CONFIG_ID = os.environ["META_VALIDATION_CONFIG_ID"]

META_GRAPH_API_VERSION = os.environ["META_GRAPH_API_VERSION"]
META_GRAPH_API_URL = (
    f"https://graph.facebook.com/{META_GRAPH_API_VERSION}"
)

BASE_URL = os.environ["BASE_URL"].rstrip("/")
META_REDIRECT_URI = f"{BASE_URL}/auth/meta/callback"

SESSION_SECRET_KEY = os.environ["SESSION_SECRET_KEY"]
REDIS_URL = os.environ["REDIS_URL"]

if not META_APP_SECRET.strip():
    raise RuntimeError("META_APP_SECRET no está configurado")

if len(SESSION_SECRET_KEY) < 64:
    raise RuntimeError("SESSION_SECRET_KEY no es válida")

if not REDIS_URL.strip():
    raise RuntimeError("REDIS_URL no está configurada")

if not META_GRAPH_API_VERSION.strip():
    raise RuntimeError("META_GRAPH_API_VERSION no está configurada")

if not META_VALIDATION_CONFIG_ID.isdigit():
    raise RuntimeError("META_VALIDATION_CONFIG_ID no es válido")


# Portal interno / cuenta de revisión independiente.
ADMIN_PASSWORD = os.getenv("ONBOARDING_ADMIN_PASSWORD", "")
REVIEW_PASSWORD = os.getenv("ONBOARDING_REVIEW_PASSWORD", "")
META_MESSENGER_CONFIG_ID = os.getenv("META_MESSENGER_CONFIG_ID", "")
# Si Meta ofrece configuraciones distintas, usar la específica de Coexistence.
META_WA_COEX_CONFIG_ID = os.getenv("META_WA_COEX_CONFIG_ID") or META_WA_CONFIG_ID
# Validar estas configuraciones v4 en el panel de Meta antes de activar.
META_WEBHOOK_VERIFY_TOKEN = os.environ["META_WEBHOOK_VERIFY_TOKEN"]
PRIVACY_URL = os.getenv("PRIVACY_URL", "")
TERMS_URL = os.getenv("TERMS_URL", "")
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "")
APP_MODE = os.getenv("APP_MODE", "local")
# Human Agent no se usa hasta contar con aprobación explícita y una necesidad real.
HUMAN_AGENT_APPROVED = os.getenv("HUMAN_AGENT_APPROVED", "false").lower() == "true"

if not BASE_URL.startswith("https://"):
    raise RuntimeError("BASE_URL debe usar HTTPS (ngrok o Azure)")
if not ADMIN_PASSWORD or len(ADMIN_PASSWORD) < 16:
    raise RuntimeError("Configura ONBOARDING_ADMIN_PASSWORD (mínimo 16 caracteres)")
if REVIEW_PASSWORD and (len(REVIEW_PASSWORD) < 16 or REVIEW_PASSWORD == ADMIN_PASSWORD):
    raise RuntimeError("Usa una contraseña independiente para revisión (mínimo 16 caracteres)")
if not META_WEBHOOK_VERIFY_TOKEN:
    raise RuntimeError("Configura META_WEBHOOK_VERIFY_TOKEN")
if APP_MODE == "production" and not (PRIVACY_URL.startswith("https://") and TERMS_URL.startswith("https://") and SUPPORT_EMAIL):
    raise RuntimeError("Configura las URLs de privacidad, términos y correo de soporte")

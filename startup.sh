#!/bin/sh
set -eu
# Azure Linux Web App: ejecutar desde la raíz de la aplicación.
# Sin --reload y sin registros de URL con códigos OAuth.
exec python -m uvicorn app:app --host 0.0.0.0 --port "${PORT:-8000}" --no-access-log

"""Credenciales de Google Cloud del backend cuando NO corre dentro de Google Cloud (Railway).

En Cloud Run la identidad la da la plataforma (ADC, sin llaves). En Railway no existe esa identidad, asi que el backend recibe la llave de una cuenta de servicio como
variable secreta de Railway: `GOOGLE_SERVICE_ACCOUNT_JSON` (unico nombre, sin alias duplicados).

DECISION APROBADA: Catalog Manager reutiliza la llave de una cuenta de servicio que YA usa otro proyecto de Railway. Es una identidad COMPARTIDA: no hay aislamiento de
credencial, de radio de impacto, de revocacion ni de atribucion por aplicacion (ver docs/despliegue-railway-completo.md). Por eso la lista de identidades aceptadas es
EXPLICITA y CERRADA (`ALLOWED_SERVICE_ACCOUNTS`): un JSON valido de cualquier otra cuenta se rechaza (la exclusiva `catalog-manager-railway`, la de build, la de Cloud Run, las
de Compute/App Engine por defecto y cualquier otra). Cambiar de cuenta exige cambiar este codigo y revisarlo.

TRANSICION (S03): se admite ademas `catalog-manager-api@`, la cuenta propia y acotada de la aplicacion. Su llave llega en `GOOGLE_SERVICE_ACCOUNT_JSON_CM`, que tiene
prioridad sobre `GOOGLE_SERVICE_ACCOUNT_JSON`; borrar esa variable y volver a publicar regresa a la llave anterior sin tocarla. Si la nueva existe pero es invalida, el arranque
se rechaza (no se cae a la anterior). `autoinsights@` se retira cuando la cuenta propia quede estable.

Reglas:
- La llave solo vive en la variable de Railway del servicio backend: no se escribe a disco, no entra en la imagen, ni en `.env`, ni en logs, auditoria o respuestas HTTP, ni en el
  frontend. Se parsea en memoria con `google.oauth2.service_account.Credentials.from_service_account_info`.
- Falla cerrada: en produccion, sin llave, con una llave mal formada, de otro tipo, sin llave privada, de una cuenta fuera de la lista o con un `project_id` distinto del esperado
  para esa cuenta, el arranque se RECHAZA. No hay respaldo a ADC ni a otra identidad.
- El proyecto PROPIETARIO de la cuenta (`project_id` de la llave) es independiente del proyecto donde corren los jobs de BigQuery, que sigue siendo `GOOGLE_CLOUD_PROJECT`
  (`base-maestra-gn`).
- Fuera de produccion, sin llave se usa ADC del desarrollador (como hasta ahora); la suite de pruebas nunca toca Google (A-21).
- Los mensajes de error no incluyen ningun fragmento de la llave ni del JSON.
"""

import json

from google.oauth2 import service_account
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import UNDER_TEST, settings

# Lista CERRADA: correo de la cuenta aprobada -> proyecto propietario esperado en la llave.
ALLOWED_SERVICE_ACCOUNTS = {
    "autoinsights@base-maestra-gn.iam.gserviceaccount.com": "base-maestra-gn",
    "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com": "base-maestra-gn",
}
BIGQUERY_SCOPES = ("https://www.googleapis.com/auth/bigquery",)
CLOUD_PLATFORM_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
TOKEN_URI = "https://oauth2.googleapis.com/token"


class CredentialsError(Exception):
    """La credencial de GCP no es valida (el mensaje nunca contiene la llave ni el JSON)."""


class GcpCredentialSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None if UNDER_TEST else ".env", env_file_encoding="utf-8", extra="ignore")

    # SecretStr: no se imprime en repr/str de la configuracion.
    google_service_account_json: SecretStr | None = None
    google_service_account_json_cm: SecretStr | None = None


def parse_service_account_info(raw: str) -> dict:
    """JSON de la llave -> diccionario validado. Lanza CredentialsError generico ante cualquier problema."""

    try:
        info = json.loads(raw)
    except (TypeError, ValueError):
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no es un JSON valido.") from None

    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no es una llave de cuenta de servicio.")

    if not isinstance(info.get("private_key"), str) or not info["private_key"].strip():
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no contiene la llave privada.")

    email = info.get("client_email")

    if not isinstance(email, str) or email not in ALLOWED_SERVICE_ACCOUNTS:
        raise CredentialsError("La cuenta de servicio de la llave no esta en la lista de identidades aprobadas.")

    if info.get("project_id") != ALLOWED_SERVICE_ACCOUNTS[email]:
        raise CredentialsError("El proyecto de la llave no es el esperado para esa cuenta.")

    if info.get("token_uri", TOKEN_URI) != TOKEN_URI:
        raise CredentialsError("La llave apunta a un servidor de tokens no esperado.")

    return info


def load_credentials(scopes=BIGQUERY_SCOPES, credential_settings: GcpCredentialSettings | None = None, app_settings=None):
    """Credenciales con `scopes`, o None si no se configuro la llave y NO es produccion (entonces el cliente usa ADC del desarrollador)."""

    config = credential_settings or GcpCredentialSettings()
    app_config = app_settings or settings
    raw = ""
    for secret in (config.google_service_account_json_cm, config.google_service_account_json):
        raw = secret.get_secret_value().strip() if secret is not None else ""
        if raw:
            break

    if not raw:
        if app_config.is_production:
            raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON es obligatoria en produccion: no hay respaldo a otras credenciales.")

        return None

    info = parse_service_account_info(raw)

    try:
        return service_account.Credentials.from_service_account_info(info, scopes=list(scopes))
    except Exception:
        # Sin el mensaje de la libreria: puede citar partes de la llave.
        raise CredentialsError("La llave privada de GOOGLE_SERVICE_ACCOUNT_JSON no es valida.") from None

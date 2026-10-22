"""Credenciales de Google Cloud del backend cuando NO corre dentro de Google Cloud (Railway).

En Cloud Run la identidad la da la plataforma (ADC, sin llaves). En Railway no existe esa identidad, asi que el backend recibe la llave de UNA cuenta de
servicio exclusiva (`catalog-manager-railway@base-maestra-gn…`) como variable secreta `GOOGLE_SERVICE_ACCOUNT_JSON`. Reglas:

- La llave solo vive en la variable de Railway: no se escribe a disco, no entra en la imagen, ni en `.env`, ni en logs, auditoria o respuestas HTTP, ni en el frontend.
  Se parsea en memoria con `google.oauth2.service_account.Credentials.from_service_account_info`.
- Falla cerrada: en produccion, sin llave, con una llave mal formada, con otra cuenta de servicio o de otro proyecto, el arranque se RECHAZA. No hay respaldo a ADC,
  a credenciales de otra cuenta ni a ninguna identidad por defecto. Solo la cuenta exacta `catalog-manager-railway` se acepta (nunca la de Cloud Run, la de build ni la
  de Compute por defecto).
- Fuera de produccion, sin llave se usa ADC del desarrollador (como hasta ahora); la suite de pruebas nunca toca Google (A-21).
- Los mensajes de error no incluyen ningun fragmento de la llave ni del JSON.
"""

import json

from google.oauth2 import service_account
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import UNDER_TEST, settings

EXPECTED_CLIENT_EMAIL = "catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com"
BIGQUERY_SCOPES = ("https://www.googleapis.com/auth/bigquery",)
CLOUD_PLATFORM_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
TOKEN_URI = "https://oauth2.googleapis.com/token"


class CredentialsError(Exception):
    """La credencial de GCP no es valida (el mensaje nunca contiene la llave ni el JSON)."""


class GcpCredentialSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None if UNDER_TEST else ".env", env_file_encoding="utf-8", extra="ignore")

    # SecretStr: no se imprime en repr/str de la configuracion.
    google_service_account_json: SecretStr | None = None


def parse_service_account_info(raw: str, project: str) -> dict:
    """JSON de la llave -> diccionario validado. Lanza CredentialsError generico ante cualquier problema."""

    try:
        info = json.loads(raw)
    except (TypeError, ValueError):
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no es un JSON valido.") from None

    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no es una llave de cuenta de servicio.")

    if not isinstance(info.get("private_key"), str) or not info["private_key"].strip():
        raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON no contiene la llave privada.")

    if info.get("client_email") != EXPECTED_CLIENT_EMAIL:
        raise CredentialsError("La cuenta de servicio no es la exclusiva de Railway.")

    if info.get("project_id") != project:
        raise CredentialsError("La llave no pertenece al proyecto de Catalog Manager.")

    if info.get("token_uri", TOKEN_URI) != TOKEN_URI:
        raise CredentialsError("La llave apunta a un servidor de tokens no esperado.")

    return info


def load_credentials(scopes=BIGQUERY_SCOPES, credential_settings: GcpCredentialSettings | None = None, app_settings=None):
    """Credenciales con `scopes`, o None si no se configuro la llave y NO es produccion (entonces el cliente usa ADC del desarrollador)."""

    config = credential_settings or GcpCredentialSettings()
    app_config = app_settings or settings
    secret = config.google_service_account_json
    raw = secret.get_secret_value().strip() if secret is not None else ""

    if not raw:
        if app_config.is_production:
            raise CredentialsError("GOOGLE_SERVICE_ACCOUNT_JSON es obligatoria en produccion: no hay respaldo a otras credenciales.")

        return None

    info = parse_service_account_info(raw, app_config.google_cloud_project)

    try:
        return service_account.Credentials.from_service_account_info(info, scopes=list(scopes))
    except Exception:
        # Sin el mensaje de la libreria: puede citar partes de la llave.
        raise CredentialsError("La llave privada de GOOGLE_SERVICE_ACCOUNT_JSON no es valida.") from None

"""A-31: revocacion de sesiones de Firebase (equivalente a `verify_id_token(check_revoked=True)` del Admin SDK).

Un ID token de Firebase es un JWT sin estado: su firma, `exp`, `aud` e `iss` se validan SIN red (auth_service.verify_token) y por eso un
token robado o de una cuenta dada de baja sigue siendo valido criptograficamente hasta `exp` (1 hora). Saber si la sesion fue revocada
o si la cuenta fue deshabilitada o eliminada exige estado del lado del proveedor. Este modulo lo consulta con la misma llamada que usa
el Admin SDK: Identity Toolkit `projects/{proyecto}/accounts:lookup` por `localId` (el `sub` del token), y aplica sus reglas:

  - usuario inexistente (cuenta eliminada)             -> rechazo
  - `disabled` verdadero                               -> rechazo
  - `iat` del token < `validSince` (tokensValidAfter)  -> rechazo; un token emitido DESPUES de revocar (nueva autenticacion) pasa

Credenciales: ADC (cuenta de servicio de runtime en Cloud Run, credenciales del usuario en desarrollo). Nunca llaves JSON. La cuenta
necesita el permiso `firebaseauth.users.get` (rol `roles/firebaseauth.viewer`); NO se concede aqui (ver docs/revocacion-tokens.md).

Falla cerrada: si no se puede consultar al proveedor (credenciales, permiso, timeout, error 5xx, respuesta ilegible) el acceso protegido se
rechaza con 503; jamas se interpreta como "permitido". `/health` y `/` no pasan por aqui. El resultado se aprovecha del cache de identidad
(user_cache, 60 s por token): la consulta ocurre como maximo una vez por token cada 60 s por instancia, no por dependencia ni por peticion.
"""

import logging
import threading
from typing import Literal

import google.auth
from google.auth import exceptions as google_exceptions
from google.auth.transport.requests import AuthorizedSession
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import requests

from app.config import settings as app_settings
from app.environments import firebase_project
from app.services.gcp_credentials import CLOUD_PLATFORM_SCOPES, load_credentials

logger = logging.getLogger(__name__)

LOOKUP_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}/accounts:lookup"
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)


class TokenRevoked(Exception):
    """La sesion fue revocada, la cuenta esta deshabilitada o fue eliminada (el mensaje nunca llega al cliente)."""


class RevocationUnavailable(Exception):
    """No se pudo comprobar la revocacion (falla cerrada)."""


class RevocationSettings(BaseSettings):
    """TOKEN_REVOCATION_CHECK=enforce activa la consulta; `off` (por defecto) conserva el comportamiento anterior (solo validacion offline).
    Un valor distinto impide arrancar: nunca queda "desactivado" por un error de escritura."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    token_revocation_check: Literal["off", "enforce"] = "off"
    token_revocation_timeout_seconds: float = Field(3.0, gt=0, le=10)

    @property
    def enforced(self) -> bool:
        return self.token_revocation_check == "enforce"


class RevocationChecker:
    def __init__(self, settings: RevocationSettings | None = None, session_factory=None):
        self.settings = settings or RevocationSettings()
        self._session_factory = session_factory or self._default_session
        self._session = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.enforced

    @staticmethod
    def _default_session():
        # Misma identidad que BigQuery: la cuenta exclusiva de Railway en produccion (sin respaldo); ADC solo fuera de produccion.
        credentials = load_credentials(CLOUD_PLATFORM_SCOPES)

        if credentials is None:
            credentials, _ = google.auth.default(scopes=list(SCOPES))

        return AuthorizedSession(credentials)

    def _get_session(self):
        with self._lock:
            if self._session is None:
                self._session = self._session_factory()

            return self._session

    def check(self, claims: dict) -> None:
        """Lanza TokenRevoked o RevocationUnavailable; no devuelve nada si la sesion sigue vigente."""

        if not self.enabled:
            return

        uid = claims.get("sub")
        issued_at = claims.get("iat")

        if not isinstance(uid, str) or not uid or isinstance(issued_at, bool) or not isinstance(issued_at, (int, float)):
            raise TokenRevoked()

        record = self._lookup(uid)

        if record is None or record.get("disabled") is True:
            raise TokenRevoked()

        valid_since = record.get("validSince")

        if valid_since is None:
            return

        try:
            valid_since_seconds = int(valid_since)
        except (TypeError, ValueError):
            logger.error("Revocacion: validSince ilegible")
            raise RevocationUnavailable()

        if issued_at < valid_since_seconds:
            raise TokenRevoked()

    def _lookup(self, uid: str) -> dict | None:
        url = LOOKUP_URL.format(project=firebase_project(app_settings))

        try:
            response = self._get_session().post(
                url, json={"localId": [uid]}, timeout=self.settings.token_revocation_timeout_seconds
            )
        except (google_exceptions.GoogleAuthError, requests.RequestException, OSError) as error:
            # Solo el tipo: el mensaje puede incluir URLs o detalles internos.
            logger.error("Revocacion: fallo al consultar al proveedor (%s)", type(error).__name__)
            raise RevocationUnavailable()

        if response.status_code != 200:
            logger.error("Revocacion: el proveedor respondio %s", response.status_code)
            raise RevocationUnavailable()

        try:
            data = response.json()
        except ValueError:
            logger.error("Revocacion: respuesta del proveedor ilegible")
            raise RevocationUnavailable()

        if not isinstance(data, dict):
            raise RevocationUnavailable()

        users = data.get("users")

        if not users:
            return None

        if not isinstance(users, list) or not isinstance(users[0], dict):
            raise RevocationUnavailable()

        return users[0]


revocation_checker = RevocationChecker()

if app_settings.is_production and not revocation_checker.enabled:
    logger.warning("TOKEN_REVOCATION_CHECK=off en produccion: un token revocado sigue valido hasta su expiracion (A-31)")

"""A-31: revocacion de sesiones de Firebase (equivalente a `verify_id_token(check_revoked=True)` del Admin SDK).

Un ID token de Firebase es un JWT sin estado: su firma, `exp`, `aud` e `iss` se validan SIN red (auth_service.verify_token) y por eso un
token robado o de una cuenta dada de baja sigue siendo valido criptograficamente hasta `exp` (1 hora). Saber si la sesion fue revocada
o si la cuenta fue deshabilitada o eliminada exige estado del lado del proveedor. Este modulo lo consulta con la misma llamada que usa
el Admin SDK: Identity Toolkit `projects/{proyecto}/accounts:lookup` por `localId` (el `sub` del token), y aplica sus reglas:

  - usuario inexistente (cuenta eliminada)             -> rechazo
  - `disabled` verdadero                               -> rechazo
  - `iat` del token < `validSince` (tokensValidAfter)  -> rechazo; un token emitido DESPUES de revocar (nueva autenticacion) pasa

Credenciales: la misma llave de cuenta de servicio que BigQuery en produccion (Coolify; cuenta de la lista cerrada de gcp_credentials) y
ADC en desarrollo. La cuenta necesita el permiso `firebaseauth.users.get`; NO se concede aqui (ver docs/revocacion-tokens.md).

Modos (`TOKEN_REVOCATION_CHECK`):

  - `off` (por defecto): sin consulta al proveedor; solo validacion offline.
  - `observe`: MISMA consulta y MISMAS reglas que `enforce`, pero el resultado nunca bloquea: se registra una linea JSON segura
    (`mode`, `result`, `latency_ms`) y la autenticacion sigue. Sirve para demostrar el permiso y medir la latencia reales antes de activar
    `enforce`. Los controles locales (firma, `exp`, `aud`, `iss`, dominio, usuario registrado y activo) NO cambian.
  - `enforce`: la consulta es bloqueante.

Falla cerrada (`enforce`): si no se puede consultar al proveedor (credenciales, permiso, timeout, error 5xx, respuesta ilegible) el acceso
protegido se rechaza con 503; jamas se interpreta como "permitido". `/health` y `/` no pasan por aqui. El resultado se aprovecha del cache de
identidad (user_cache, 60 s por token): la consulta ocurre como maximo una vez por token cada 60 s por instancia, no por dependencia ni por peticion.
"""

import json
import logging
import threading
import time
from typing import Literal

import google.auth
from google.auth import exceptions as google_exceptions
from google.auth.transport.requests import AuthorizedSession
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import requests

from app.config import settings as app_settings
from app.environments import auth_emulator_active, firebase_project, identity_admin_headers, identity_toolkit_url
from app.services.gcp_credentials import CLOUD_PLATFORM_SCOPES, CredentialsError, load_credentials

logger = logging.getLogger(__name__)

LOOKUP_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}/accounts:lookup"
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)


class TokenRevoked(Exception):
    """La sesion fue revocada, la cuenta esta deshabilitada o fue eliminada (el mensaje nunca llega al cliente).

    `reason` es una categoria estable para la telemetria de `observe`: revoked | disabled | not_found | invalid_claims."""

    def __init__(self, reason: str = "revoked"):
        super().__init__(reason)
        self.reason = reason


class RevocationUnavailable(Exception):
    """No se pudo comprobar la revocacion (falla cerrada).

    `reason` es una categoria estable: timeout | credentials_error | network_error | permission_error | remote_error | invalid_response.
    `http_status` solo existe cuando el proveedor respondio con un codigo distinto de 200."""

    def __init__(self, reason: str = "remote_error", http_status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status


class RevocationSettings(BaseSettings):
    """TOKEN_REVOCATION_CHECK: `off` (por defecto) = solo validacion offline; `observe` = consulta no bloqueante con telemetria;
    `enforce` = consulta bloqueante. Un valor distinto impide arrancar: nunca queda "desactivado" por un error de escritura."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    token_revocation_check: Literal["off", "observe", "enforce"] = "off"
    token_revocation_timeout_seconds: float = Field(3.0, gt=0, le=10)

    @property
    def enforced(self) -> bool:
        return self.token_revocation_check == "enforce"

    @property
    def observing(self) -> bool:
        return self.token_revocation_check == "observe"


class RevocationChecker:
    def __init__(self, settings: RevocationSettings | None = None, session_factory=None):
        self.settings = settings or RevocationSettings()
        self._session_factory = session_factory or self._default_session
        self._session = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        """True si se consulta al proveedor (`observe` y `enforce`); con `off` no hay ninguna llamada."""

        return self.settings.enforced or self.settings.observing

    @staticmethod
    def _default_session():
        if auth_emulator_active(app_settings):
            session = requests.Session()                                  # emulador local: sin credenciales reales
            session.headers["Authorization"] = "Bearer owner"
            return session

        # Misma identidad que BigQuery: la llave de cuenta de servicio de produccion (sin respaldo); ADC solo fuera de produccion.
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
        """`off`: no hace nada. `enforce`: lanza TokenRevoked o RevocationUnavailable; no devuelve nada si la sesion sigue vigente.
        `observe`: evalua LO MISMO pero nunca lanza (registra el resultado y la latencia)."""

        if not self.enabled:
            return

        if self.settings.observing:
            self._observe(claims)
            return

        self._evaluate(claims)

    def _observe(self, claims: dict) -> None:
        """Consulta no bloqueante: cualquier resultado o error se traduce a una categoria y a una linea de log; la autenticacion continua.

        Sincrono (sin hilos ni tareas en segundo plano): ante un fallo del proveedor, la peticion cuyo token no estaba en cache espera como
        maximo `token_revocation_timeout_seconds`. Nunca registra el token, el correo ni el uid."""

        started = time.monotonic()
        http_status = None

        try:
            self._evaluate(claims)
            result = "ok"
        except TokenRevoked as error:
            result = f"would_reject_{error.reason}"
        except RevocationUnavailable as error:
            result = error.reason
            http_status = error.http_status
        except CredentialsError:
            result = "credentials_error"
        except Exception as error:
            # Cualquier otra cosa: observe jamas convierte un fallo propio en un rechazo. Solo el tipo (el mensaje puede traer detalles internos).
            result = "unexpected_error"
            logger.error("Revocacion (observe): error inesperado (%s)", type(error).__name__)

        latency_ms = round((time.monotonic() - started) * 1000, 1)
        payload = {"event": "token_revocation_observe", "mode": "observe", "result": result, "latency_ms": latency_ms}

        if http_status is not None:
            payload["http_status"] = http_status

        logger.log(logging.INFO if result == "ok" else logging.WARNING, json.dumps(payload, separators=(",", ":"), sort_keys=True))

    def _evaluate(self, claims: dict) -> None:
        """Nucleo comun de `observe` y `enforce` (misma consulta y mismas reglas)."""

        uid = claims.get("sub")
        issued_at = claims.get("iat")

        if not isinstance(uid, str) or not uid or isinstance(issued_at, bool) or not isinstance(issued_at, (int, float)):
            raise TokenRevoked("invalid_claims")

        record = self._lookup(uid)

        if record is None:
            raise TokenRevoked("not_found")

        if record.get("disabled") is True:
            raise TokenRevoked("disabled")

        valid_since = record.get("validSince")

        if valid_since is None:
            return

        try:
            valid_since_seconds = int(valid_since)
        except (TypeError, ValueError):
            logger.error("Revocacion: validSince ilegible")
            raise RevocationUnavailable("invalid_response")

        if issued_at < valid_since_seconds:
            raise TokenRevoked("revoked")

    def _lookup(self, uid: str) -> dict | None:
        url = LOOKUP_URL.format(project=firebase_project(app_settings))

        if auth_emulator_active(app_settings):
            url = f"{identity_toolkit_url(app_settings)}/projects/{firebase_project(app_settings)}/accounts:lookup"

        headers = identity_admin_headers(app_settings)

        try:
            response = self._get_session().post(
                url, json={"localId": [uid]}, timeout=self.settings.token_revocation_timeout_seconds, **({"headers": headers} if headers else {})
            )
        except (google_exceptions.GoogleAuthError, requests.RequestException, OSError) as error:
            # Solo el tipo: el mensaje puede incluir URLs o detalles internos.
            logger.error("Revocacion: fallo al consultar al proveedor (%s)", type(error).__name__)
            if isinstance(error, requests.Timeout):
                raise RevocationUnavailable("timeout")

            # Credenciales ausentes o que no se pudieron refrescar (incluye el fallo de transporte al pedir el token): categoria propia.
            raise RevocationUnavailable("credentials_error" if isinstance(error, google_exceptions.GoogleAuthError) else "network_error")

        if response.status_code != 200:
            logger.error("Revocacion: el proveedor respondio %s", response.status_code)
            raise RevocationUnavailable("permission_error" if response.status_code in (401, 403) else "remote_error", response.status_code)

        try:
            data = response.json()
        except ValueError:
            logger.error("Revocacion: respuesta del proveedor ilegible")
            raise RevocationUnavailable("invalid_response")

        if not isinstance(data, dict):
            raise RevocationUnavailable("invalid_response")

        users = data.get("users")

        if not users:
            return None

        if not isinstance(users, list) or not isinstance(users[0], dict):
            raise RevocationUnavailable("invalid_response")

        return users[0]


revocation_checker = RevocationChecker()

if app_settings.is_production and not revocation_checker.enabled:
    logger.warning("TOKEN_REVOCATION_CHECK=off en produccion: un token revocado sigue valido hasta su expiracion (A-31)")
elif app_settings.is_production and revocation_checker.settings.observing:
    logger.warning("TOKEN_REVOCATION_CHECK=observe en produccion: se consulta la revocacion pero NO se bloquea; un token revocado sigue valido hasta su expiracion (A-31)")

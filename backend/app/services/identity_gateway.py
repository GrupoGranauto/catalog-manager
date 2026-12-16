"""Llamadas del backend a Firebase Authentication (API REST de Identity Toolkit). Solo con el metodo «password» habilitado.

* `verify_password`: comprueba una contrasena con la API publica (clave web). Sirve para el inicio por nombre de usuario sin revelar correos.
* `create_account`: alta de la contrasena inicial por administracion, con la identidad de servicio (requiere permiso sobre Firebase Auth). SOLO crea cuentas
  nuevas y sin correo verificado: nunca cambia la contrasena de una cuenta existente, y nadie entra con ella hasta que el dueno del correo lo verifique.

Nunca se registran contrasenas, tokens ni respuestas del proveedor.
"""

import logging

import requests
from fastapi import HTTPException

from app.config import settings
from app.environments import auth_emulator_active, firebase_project, identity_admin_headers, identity_toolkit_url

logger = logging.getLogger(__name__)

TIMEOUT = 10
MIN_PASSWORD, MAX_PASSWORD = 8, 128
MSG_PASSWORD = "La contraseña debe tener de 8 a 128 caracteres, con letras y números."
MSG_UNAVAILABLE = "El inicio de sesión con contraseña no está disponible."


def validate_password(password: str) -> str:
    text = str(password or "")

    if not MIN_PASSWORD <= len(text) <= MAX_PASSWORD or not any(c.isalpha() for c in text) or not any(c.isdigit() for c in text):
        raise HTTPException(status_code=400, detail=MSG_PASSWORD)

    return text


class IdentityGateway:
    def __init__(self, session=None, token_provider=None):
        self.session = session or requests.Session()
        self._token_provider = token_provider

    @staticmethod
    def require_password_enabled() -> None:
        if "password" not in settings.sign_in_providers or not settings.firebase_web_api_key:
            raise HTTPException(status_code=404, detail=MSG_UNAVAILABLE)

    def _post(self, url: str, **kwargs):
        try:
            return self.session.post(url, timeout=TIMEOUT, **kwargs)
        except requests.RequestException:
            raise HTTPException(status_code=503, detail="Servicio de autenticacion no disponible")

    def verify_password(self, email: str, password: str) -> bool:
        self.require_password_enabled()
        response = self._post(
            f"{identity_toolkit_url(settings)}/accounts:signInWithPassword",
            params={"key": settings.firebase_web_api_key},
            json={"email": email, "password": password, "returnSecureToken": False},
        )

        if response.status_code == 200:
            return True

        if response.status_code == 400:
            return False

        logger.warning("Identity Toolkit respondio %s al verificar una contrasena", response.status_code)

        raise HTTPException(status_code=503, detail="Servicio de autenticacion no disponible")

    def _service_token(self) -> str:
        if auth_emulator_active(settings):
            return "owner"                      # credencial fija del emulador; nunca se cargan credenciales reales

        if self._token_provider:
            return self._token_provider()

        import google.auth
        from google.auth.transport.requests import Request

        from app.services.gcp_credentials import CLOUD_PLATFORM_SCOPES, load_credentials

        # La misma identidad del servicio; fuera de produccion y sin llave, ADC del desarrollador.
        credentials = load_credentials(CLOUD_PLATFORM_SCOPES) or google.auth.default(scopes=list(CLOUD_PLATFORM_SCOPES))[0]
        credentials.refresh(Request())

        return credentials.token

    def create_account(self, email: str, password: str) -> None:
        self.require_password_enabled()
        validate_password(password)

        try:
            token = self._service_token()
        except Exception:
            logger.warning("No hay credencial de servicio para administrar cuentas de Firebase", exc_info=True)
            raise HTTPException(status_code=503, detail="El servicio no puede asignar contraseñas todavía.")

        response = self._post(
            f"{identity_toolkit_url(settings)}/projects/{firebase_project(settings)}/accounts",
            headers={"Authorization": f"Bearer {token}", **identity_admin_headers(settings)},
            json={"email": email, "password": password, "emailVerified": False},
        )

        if response.status_code == 200:
            return

        message = ""

        try:
            message = str(response.json().get("error", {}).get("message", ""))
        except ValueError:
            pass

        if "EMAIL_EXISTS" in message or "DUPLICATE_EMAIL" in message:
            raise HTTPException(status_code=409, detail="Ya tiene cuenta de acceso: debe usar el enlace para restablecer su contraseña.")

        logger.warning("Identity Toolkit respondio %s al crear una cuenta", response.status_code)

        raise HTTPException(status_code=503, detail="El servicio no puede asignar contraseñas todavía.")


    def delete_account(self, email: str) -> None:
        """Elimina la cuenta de Firebase del correo (eliminacion definitiva aprobada). Sin cuenta no hay nada que hacer; sin permiso, 503 y no se sigue."""

        unavailable = HTTPException(status_code=503, detail="No se pudo eliminar la identidad de acceso. No se eliminó nada más; reintenta.")

        try:
            token = self._service_token()
        except Exception:
            logger.warning("No hay credencial de servicio para administrar cuentas de Firebase", exc_info=True)
            raise unavailable

        base = f"{identity_toolkit_url(settings)}/projects/{firebase_project(settings)}/accounts"
        headers = {"Authorization": f"Bearer {token}", **identity_admin_headers(settings)}
        found = self._post(f"{base}:lookup", headers=headers, json={"email": [email]})

        if found.status_code != 200:
            logger.warning("Identity Toolkit respondio %s al buscar una cuenta", found.status_code)
            raise unavailable

        for account in found.json().get("users") or []:
            response = self._post(f"{base}:delete", headers=headers, json={"localId": account["localId"]})

            if response.status_code != 200:
                logger.warning("Identity Toolkit respondio %s al eliminar una cuenta", response.status_code)
                raise unavailable


identity_gateway = IdentityGateway()

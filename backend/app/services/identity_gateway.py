"""Llamadas del backend a Firebase Authentication (API REST de Identity Toolkit). Solo con el metodo «password» habilitado.

* `verify_password`: comprueba una contrasena con la API publica (clave web). Sirve para el inicio por nombre de usuario sin revelar correos.
* `create_account`: alta de la contrasena inicial por administracion, con la identidad de servicio (requiere permiso sobre Firebase Auth). SOLO crea cuentas
  nuevas y sin correo verificado: nadie entra con ella hasta que el dueno del correo lo verifique. No usa la clave web.
* `set_password`: el SUPER_ADMIN pone una contrasena inicial a una persona ya registrada: borra las cuentas de ese correo y la crea de nuevo (sin permiso de
  modificar cuentas). Queda temporal, igual que en el alta.
* `password_is_initial`: la contrasena inicial es temporal. La cuenta creada aqui lleva un prefijo en su identificador y, mientras Firebase no registre un cambio de
  contrasena posterior al alta, el backend no la deja pasar. No requiere tablas nuevas ni permisos distintos de leer cuentas.

Nunca se registran contrasenas, tokens ni respuestas del proveedor.
"""

import logging
import uuid

import requests
from fastapi import HTTPException

from app.config import settings
from app.environments import auth_emulator_active, firebase_project, identity_admin_headers, identity_toolkit_url

logger = logging.getLogger(__name__)

TIMEOUT = 10
MIN_PASSWORD, MAX_PASSWORD = 8, 128
MSG_PASSWORD = "La contraseña debe tener de 8 a 128 caracteres, con letras y números."
MSG_UNAVAILABLE = "El inicio de sesión con contraseña no está disponible."
# Identificador de las cuentas creadas con contrasena inicial. Firebase fija createdAt y passwordUpdatedAt en la misma operacion; el margen cubre su redondeo.
INITIAL_UID_PREFIX = "cm-inicial-"
INITIAL_MARGIN_MS = 5_000


def validate_password(password: str) -> str:
    text = str(password or "")

    if not MIN_PASSWORD <= len(text) <= MAX_PASSWORD or not any(c.isalpha() for c in text) or not any(c.isdigit() for c in text):
        raise HTTPException(status_code=400, detail=MSG_PASSWORD)

    return text


class IdentityGateway:
    def __init__(self, session=None, token_provider=None):
        self.session = session or requests.Session()
        self._token_provider = token_provider
        self._changed: set[str] = set()          # cuentas que ya cambiaron la inicial: no se vuelve a preguntar (en memoria, por proceso)

    @staticmethod
    def require_password_enabled() -> None:
        if "password" not in settings.sign_in_providers or not settings.firebase_web_api_key:
            raise HTTPException(status_code=404, detail=MSG_UNAVAILABLE)

    @staticmethod
    def require_password_method() -> None:
        """Asignar contrasenas solo necesita el metodo habilitado; la clave web solo hace falta para comprobarlas."""

        if "password" not in settings.sign_in_providers:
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

    def set_password(self, email: str, password: str) -> None:
        """Contrasena inicial para una persona ya registrada. Se valida antes de borrar; si el alta falla, sigue pudiendo entrar con Google."""

        self.require_password_method()
        validate_password(password)

        try:
            self.delete_account(email)
            self.create_account(email, password)
        except HTTPException as error:
            raise HTTPException(status_code=error.status_code, detail="No se pudo asignar la contraseña. La persona puede seguir entrando con Google.") from error

    def create_account(self, email: str, password: str) -> None:
        self.require_password_method()
        validate_password(password)

        try:
            token = self._service_token()
        except Exception:
            logger.warning("No hay credencial de servicio para administrar cuentas de Firebase", exc_info=True)
            raise HTTPException(status_code=503, detail="El servicio no puede asignar contraseñas todavía.")

        response = self._post(
            f"{identity_toolkit_url(settings)}/projects/{firebase_project(settings)}/accounts",
            headers={"Authorization": f"Bearer {token}", **identity_admin_headers(settings)},
            json={"localId": f"{INITIAL_UID_PREFIX}{uuid.uuid4().hex}", "email": email, "password": password, "emailVerified": False},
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

    def password_is_initial(self, uid: str) -> bool:
        """True mientras la cuenta siga con la contrasena que le asigno la administracion. 503 si no se puede consultar (falla cerrada)."""

        if not str(uid or "").startswith(INITIAL_UID_PREFIX) or uid in self._changed:
            return False

        unavailable = HTTPException(status_code=503, detail="Servicio de autenticacion no disponible")

        try:
            token = self._service_token()
        except Exception:
            logger.warning("No hay credencial de servicio para consultar cuentas de Firebase", exc_info=True)
            raise unavailable

        response = self._post(
            f"{identity_toolkit_url(settings)}/projects/{firebase_project(settings)}/accounts:lookup",
            headers={"Authorization": f"Bearer {token}", **identity_admin_headers(settings)},
            json={"localId": [uid]},
        )

        if response.status_code != 200:
            logger.warning("Identity Toolkit respondio %s al consultar una cuenta", response.status_code)
            raise unavailable

        account = (response.json().get("users") or [None])[0]

        try:
            changed = float(account["passwordUpdatedAt"]) - float(account["createdAt"]) > INITIAL_MARGIN_MS
        except (KeyError, TypeError, ValueError):
            return True

        if changed:
            self._changed.add(uid)

        return not changed

    def account_ids(self, email: str) -> list[str]:
        """Identificadores de las cuentas que HOY tienen ese correo. 503 si no se puede consultar."""

        return [account["localId"] for account in self._accounts(email)[2]]

    def _accounts(self, email: str, uids=()) -> tuple[str, dict, list[dict]]:
        """Cuentas del correo mas las de los identificadores dados (una sola vez cada una), con la base y las cabeceras para borrarlas."""

        unavailable = HTTPException(status_code=503, detail="No se pudo eliminar la identidad de acceso. No se eliminó nada más; reintenta.")

        try:
            token = self._service_token()
        except Exception:
            logger.warning("No hay credencial de servicio para administrar cuentas de Firebase", exc_info=True)
            raise unavailable

        base = f"{identity_toolkit_url(settings)}/projects/{firebase_project(settings)}/accounts"
        headers = {"Authorization": f"Bearer {token}", **identity_admin_headers(settings)}
        accounts: dict[str, dict] = {}

        for query in [{"email": [email]}, *([{"localId": list(uids)}] if uids else [])]:
            found = self._post(f"{base}:lookup", headers=headers, json=query)

            if found.status_code != 200:
                logger.warning("Identity Toolkit respondio %s al buscar una cuenta", found.status_code)
                raise unavailable

            accounts.update({account["localId"]: account for account in found.json().get("users") or []})

        return base, headers, list(accounts.values())

    def delete_account(self, email: str, before_delete=None, uids=()) -> None:
        """Elimina las cuentas de Firebase de la persona (eliminacion definitiva aprobada). Sin cuenta no hay nada que hacer; sin permiso, 503 y no se sigue.

        `uids` son las identidades anotadas de la persona: su cuenta puede tener ya otro correo (cambio pendiente o posterior a la solicitud).
        `before_delete` recibe los correos de las cuentas halladas, antes de borrar nada: a partir de ahi no hay vuelta atras; puede impedirlo lanzando."""

        base, headers, accounts = self._accounts(email, uids)

        if before_delete:
            before_delete([str(account.get("email") or "").strip().lower() for account in accounts])

        for account in accounts:
            response = self._post(f"{base}:delete", headers=headers, json={"localId": account["localId"]})

            if response.status_code != 200:
                logger.warning("Identity Toolkit respondio %s al eliminar una cuenta", response.status_code)
                raise HTTPException(status_code=503, detail="No se pudo eliminar la identidad de acceso. No se eliminó nada más; reintenta.")


identity_gateway = IdentityGateway()

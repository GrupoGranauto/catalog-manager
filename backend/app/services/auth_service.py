import copy
import hashlib
import logging
import re
import sys
import time
import uuid

import cachecontrol
import requests
from fastapi import HTTPException
from google.auth import exceptions as google_exceptions
from google.auth import jwt as google_jwt
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from app.config import settings
from app.environments import auth_emulator_active, firebase_project
from app.services.bigquery_service import bigquery_service
from app.services.email_domains import is_email_domain_allowed
from app.services.platform_access import has_platform_access
from app.services.token_revocation import (
    RevocationUnavailable,
    TokenRevoked,
    revocation_checker,
)
from app.utils import perf
from app.utils.cache import user_cache
from google.cloud import bigquery


logger = logging.getLogger(__name__)

# Mensaje de BigQuery cuando una transaccion pierde frente a otra que escribe la misma tabla.
TRANSACTION_CONFLICT_MESSAGE = "concurrent update against table"

# Esperas (segundos) entre relecturas del perdedor de una carrera: acotado a ~3.5 s en total, sin bucles abiertos.
CONFLICT_REREAD_DELAYS = (0.25, 0.5, 1.0, 1.75)


def is_transaction_conflict(error: BaseException) -> bool:
    """True solo para el conflicto de transaccion concurrente de BigQuery; el resto de errores no es recuperable."""

    return TRANSACTION_CONFLICT_MESSAGE in str(error).lower()


ASSIGNABLE_ROLES = {"ADMIN", "EDITOR", "VIEWER"}

EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

FIREBASE_ISSUER_PREFIX = "https://securetoken.google.com/"

# Mensajes unicos y genericos: no revelan que control fallo ni datos del usuario.
MSG_UNAUTHENTICATED = "Token de autenticacion no valido"
MSG_FORBIDDEN = "Tu cuenta no tiene acceso autorizado a Catalog Manager."
# Codigo estable del 403 de acceso a la plataforma: el frontend lo distingue de un 403 de recurso (otra organizacion, catalogo, rol).
ACCESS_NOT_AUTHORIZED = "ACCESS_NOT_AUTHORIZED"
FORBIDDEN_DETAIL = {"code": ACCESS_NOT_AUTHORIZED, "message": MSG_FORBIDDEN}
MSG_AUTH_UNAVAILABLE = "Servicio de autenticacion no disponible"
# Cuenta con la contrasena inicial: identidad valida, pero no entra hasta que la persona la cambie.
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"
MSG_PASSWORD_CHANGE = "Cambia tu contraseña inicial para continuar."

# Certificados publicos de Firebase: google-auth los descarga en cada
# verificacion salvo que la peticion use una sesion con cache HTTP. CacheControl
# (recomendado por la propia libreria) respeta el max-age que envia Google.
_certs_request = google_requests.Request(
    session=cachecontrol.CacheControl(requests.Session())
)


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=MSG_UNAUTHENTICATED,
        headers={"WWW-Authenticate": "Bearer"},
    )


def forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail=dict(FORBIDDEN_DETAIL))


def normalize_email(value) -> str | None:
    """Correo en minusculas y sin espacios, o None si no tiene forma de correo."""

    if not isinstance(value, str):
        return None

    email = value.strip().lower()

    return email if EMAIL_PATTERN.fullmatch(email) else None


def emulator_claims(token: str, project: str) -> dict:
    """Claims de un ID token del emulador local (sin firma). Solo se llama con `auth_emulator_active` (development). Se exige exactamente la forma del emulador
    (alg `none`, sin firma): un token firmado por Google no entra por aqui. Audiencia y vigencia se comprueban igual que con uno real; el emisor, despues."""

    parts = str(token).split(".")

    if len(parts) != 3 or parts[2] or google_jwt.decode_header(token).get("alg") != "none":
        raise ValueError("no es un token del emulador")

    claims = google_jwt.decode(token, verify=False)
    now = time.time()
    issued_at, expires_at = claims.get("iat"), claims.get("exp")

    if (claims.get("aud") != project or not isinstance(issued_at, (int, float)) or not isinstance(expires_at, (int, float))
            or issued_at > now + 60 or expires_at <= now):
        raise ValueError("token del emulador no valido")

    return claims


class AuthService:

    def verify_token(self, token: str) -> dict:
        """Verifica el token de Firebase.

        id_token.verify_firebase_token (google-auth) comprueba la firma contra
        los certificados de Google, la expiracion (exp, e iat) y la audiencia
        (aud == proyecto de Firebase). NO comprueba el emisor: eso lo hacemos
        aqui (iss == https://securetoken.google.com/<proyecto>), junto con que
        exista un sub.
        """

        try:
            if auth_emulator_active(settings):
                claims = emulator_claims(token, firebase_project(settings))
            else:
                claims = id_token.verify_firebase_token(
                    token,
                    _certs_request,
                    audience=firebase_project(settings),
                )
        except google_exceptions.TransportError:
            raise HTTPException(status_code=503, detail=MSG_AUTH_UNAVAILABLE)
        except (ValueError, google_exceptions.GoogleAuthError):
            raise unauthorized()

        subject = claims.get("sub")

        if (
            claims.get("iss")
            != f"{FIREBASE_ISSUER_PREFIX}{firebase_project(settings)}"
            or not isinstance(subject, str)
            or not subject
        ):
            raise unauthorized()

        return dict(claims)

    def validate_identity(self, claims: dict) -> str:
        """Controles de identidad sobre un token ya verificado. Devuelve el
        correo normalizado. 401 = el token no es una identidad valida;
        403 = identidad valida pero de un dominio no autorizado."""

        firebase = claims.get("firebase")
        provider = (
            firebase.get("sign_in_provider")
            if isinstance(firebase, dict)
            else None
        )

        # Proveedores aceptados (defensa en profundidad: no se depende de lo que Firebase Console tenga habilitado). Por omision, solo Google.
        if provider not in settings.sign_in_providers:
            raise unauthorized()

        if claims.get("email_verified") is not True:
            raise unauthorized()

        email = normalize_email(claims.get("email"))

        if email is None:
            raise unauthorized()

        # Dominio ELEGIBLE (lista global o dominio activo de una organizacion; comparacion exacta, nada de sufijos). Elegible no es autorizado: la autorizacion
        # sigue siendo usuario registrado y activo + organizacion + rol + catalogos (resolve_current_user).
        if not is_email_domain_allowed(email):
            raise forbidden()

        return email

    def check_revocation(self, claims: dict) -> None:
        """A-31: sesion revocada, cuenta deshabilitada o eliminada en el proveedor = 401 generico (sin decir cual); si el proveedor no
        responde, 503 (falla cerrada, nunca "permitido"). Va despues de la validacion offline y antes de cualquier consulta a BigQuery."""

        try:
            revocation_checker.check(claims)
        except TokenRevoked:
            raise unauthorized()
        except RevocationUnavailable:
            raise HTTPException(status_code=503, detail=MSG_AUTH_UNAVAILABLE)

    def require_own_password(self, claims: dict) -> None:
        """403 mientras una sesion por contrasena siga usando la inicial que asigno la administracion. Google u otros metodos no se ven afectados."""

        if (claims.get("firebase") or {}).get("sign_in_provider") != "password":
            return

        from app.services.identity_gateway import identity_gateway

        if identity_gateway.password_is_initial(claims.get("sub")):
            raise HTTPException(status_code=403, detail={"code": PASSWORD_CHANGE_REQUIRED, "message": MSG_PASSWORD_CHANGE})

    def get_registered_user(self, email: str) -> dict | None:
        """Usuario ya registrado (por un administrador) o None. Nunca crea."""

        return self.find_user_by_email(email)

    def apply_email_change(self, uid: str, email: str) -> bool:
        from app.services.user_profile import user_profile_service

        return user_profile_service.apply_email_change(uid, email)

    def require_platform_access(self, user: dict) -> None:
        """Identidad valida pero sin autorizacion efectiva en Catalog Manager = 403 ACCESS_NOT_AUTHORIZED (mensaje unico, sin motivo)."""

        if not has_platform_access(user):
            raise forbidden()

    def complete_pending_name(self, user: dict, email: str, nombre: str) -> dict:
        # Usuario pre-registrado por un administrador (su nombre es su
        # correo): al iniciar sesion por primera vez se completa el nombre.
        # El nombre que un administrador registro en el alta prevalece sobre el de la cuenta de Google.
        if str(user.get("nombre", "")).strip().lower() == email:
            from app.services.user_profile import user_profile_service

            elegido = user_profile_service.registered_name(user["usuario_id"]) or nombre

            if elegido and elegido.lower() != email:
                self._update_user_name(user["usuario_id"], elegido)
                user = {**user, "nombre": elegido}

        return user

    def create_super_admin_user(self, email: str, nombre: str) -> dict:
        """Unica creacion automatica que queda: la fila de un SUPER_ADMIN de la
        allowlist que aun no existe en `usuarios` (arranque del sistema; el
        resto de usuarios los registra un administrador)."""

        user, _created = self._get_or_create_user(email, nombre)

        return user

    def _get_or_create_user(self, email: str, nombre: str) -> tuple[dict, bool]:
        """Alta atomica por correo, compartida por el SUPER_ADMIN y por el usuario pendiente que registra un administrador. Devuelve (fila canonica, creada):
        `creada` es True solo si ESTA llamada inserto la fila; si ya existia (o la creo una peticion concurrente) es False y no se escribe nada."""

        email = normalize_email(email) or email.strip().lower()
        usuario_id = str(uuid.uuid4())

        try:
            bigquery_service.client.query(self._create_user_script(), job_config=self._create_user_config(usuario_id, email, nombre)).result()
        except Exception:
            # Solo el conflicto de transaccion es recuperable (otra peticion tiene el lock o ya creo al usuario). Cualquier otro error de BigQuery se propaga tal cual:
            # permisos, esquema, sintaxis o cuota nunca se interpretan como "otro proceso creo al usuario".
            if not is_transaction_conflict(sys.exc_info()[1]):
                raise

            return self._await_canonical_user(email), False

        # Siempre se devuelve la fila canonica releida (la nuestra o la de otra peticion), nunca el id recien generado: todas las peticiones convergen en el mismo usuario.
        user = self.find_user_by_email(email)

        if user is None:
            raise RuntimeError("El usuario no quedo registrado.")

        return user, user["usuario_id"] == usuario_id

    def _create_user_script(self) -> str:
        # BigQuery no tiene UNIQUE, y ni un INSERT ni un MERGE que solo inserta filas conflictuan con otro igual en paralelo: dos creadores que ven "no existe" insertarian
        # los dos. Por eso `DELETE ... WHERE FALSE` NO es accidental: no borra nada ni cambia datos, pero dentro de una transaccion convierte lo que seria solo
        # una insercion en una escritura que toma el bloqueo de la tabla. El segundo creador concurrente aborta ("concurrent update against table") en vez de insertar,
        # y el MERGE (idempotente por correo) solo corre con el bloqueo tomado. No sustituir por SELECT, INSERT o MERGE solo-insercion: no dan exclusion.
        table = f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`"

        return f"""
        BEGIN
          BEGIN TRANSACTION;

          DELETE FROM {table} WHERE FALSE;

          MERGE {table} AS target
          USING (SELECT @usuario_id AS usuario_id, @email AS email, @nombre AS nombre) AS source
          ON LOWER(TRIM(target.email)) = source.email
          WHEN NOT MATCHED THEN
            INSERT (usuario_id, email, nombre, activo, fecha_creacion, fecha_actualizacion)
            VALUES (source.usuario_id, source.email, source.nombre, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP());

          COMMIT TRANSACTION;
        EXCEPTION WHEN ERROR THEN
          ROLLBACK TRANSACTION;
          RAISE;
        END
        """

    def _create_user_config(self, usuario_id: str, email: str, nombre: str):
        return bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("usuario_id", "STRING", usuario_id),
                bigquery.ScalarQueryParameter("email", "STRING", email),
                bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
            ]
        )

    def _await_canonical_user(self, email: str) -> dict:
        """Perdedor de la carrera: la transaccion ganadora puede no haber terminado aun. Se relee con espera acotada y NUNCA se vuelve a insertar. Si el ganador fallo y no
        hay fila tras el limite, 503 controlado (transitorio, reintentable): ni 403, ni 500, ni un usuario duplicado."""

        for delay in CONFLICT_REREAD_DELAYS:
            time.sleep(delay)
            user = self.find_user_by_email(email)

            if user is not None:
                return user

        logger.warning("usuarios: conflicto al crear un usuario y la fila no aparecio tras %d relecturas.", len(CONFLICT_REREAD_DELAYS))

        raise HTTPException(status_code=503, detail=MSG_AUTH_UNAVAILABLE)

    def _update_user_name(self, usuario_id: str, nombre: str) -> None:
        bigquery_service.client.query(
            f"""
            UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`
            SET nombre = @nombre, fecha_actualizacion = CURRENT_TIMESTAMP()
            WHERE usuario_id = @usuario_id
            """,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
                    bigquery.ScalarQueryParameter(
                        "usuario_id", "STRING", usuario_id
                    ),
                ]
            ),
        ).result()

    def create_pending_user(self, email: str) -> dict:
        """Registra a una persona que aun no ha iniciado sesion, para poder
        asignarle rol antes. Cuando entre con Google se reconoce por su correo
        (get_registered_user) y se completa su nombre.

        Misma alta atomica que el SUPER_ADMIN: dos administradores que agregan el mismo correo a la vez no crean dos filas. `created` indica si esta llamada
        creo la fila; si el correo ya existia (activo o no) se devuelve esa fila sin escribir ni reactivar nada."""

        email = normalize_email(email) or email.strip().lower()
        user, created = self._get_or_create_user(email, email)

        return {**user, "created": created}

    def get_user_roles(self, usuario_id: str) -> list[dict]:
        # Solo vinculos activos hacia organizaciones ACTIVAS: una organizacion dada de baja no cuenta como acceso efectivo.
        query = f"""
        SELECT uo.organizacion_id, uo.rol
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion` uo
        JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones` o
          ON o.organizacion_id = uo.organizacion_id
        WHERE uo.usuario_id = @usuario_id
          AND uo.activo = TRUE
          AND o.activo = TRUE
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("usuario_id", "STRING", usuario_id),
            ]
        )

        rows = bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        return [dict(row.items()) for row in rows]

    def get_user_catalog_grants(self, usuario_id: str) -> list[dict]:
        """Catalogos EFECTIVAMENTE autorizados a un VIEWER/EDITOR: {organizacion_id, catalogo_id}.

        Una fila de usuario_catalogo solo cuenta si TODO esto se cumple a la vez: la asignacion esta activa; el usuario tiene un vinculo activo
        VIEWER/EDITOR en ESA organizacion (la tabla nunca concede rol); la organizacion esta activa; y el catalogo esta activo y pertenece
        realmente a esa organizacion (una fila con una combinacion manipulada no autoriza nada). DISTINCT: los duplicados logicos no amplian
        permisos. ADMIN y SUPER_ADMIN no pasan por aqui.
        """

        dataset = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        query = f"""
        SELECT DISTINCT uc.organizacion_id, uc.catalogo_id
        FROM `{dataset}.usuario_catalogo` uc
        JOIN `{dataset}.usuario_organizacion` uo
          ON uo.usuario_id = uc.usuario_id
         AND uo.organizacion_id = uc.organizacion_id
         AND uo.activo = TRUE
         AND UPPER(uo.rol) IN ('VIEWER', 'EDITOR')
        JOIN `{dataset}.organizaciones` o
          ON o.organizacion_id = uc.organizacion_id
         AND o.activo = TRUE
        JOIN `{dataset}.catalogos` c
          ON c.catalogo_id = uc.catalogo_id
         AND c.organizacion_id = uc.organizacion_id
         AND c.activo = TRUE
        WHERE uc.usuario_id = @usuario_id
          AND uc.activo = TRUE
        """

        rows = bigquery_service.client.query(
            query,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[bigquery.ScalarQueryParameter("usuario_id", "STRING", usuario_id)]
            ),
        ).result()

        return [dict(row.items()) for row in rows]

    def resolve_fresh_user(self, usuario_id: str) -> dict | None:
        """Identidad ACTUAL de una persona SIN token ni cache, para terminar en segundo plano una operacion que ella misma inicio (E3.2): lee usuario, roles y catalogos asignados otra vez.
        None si ya no existe, esta desactivada o no tiene acceso efectivo. No crea nada ni toca la cache de sesiones."""

        rows = list(bigquery_service.client.query(
            f"SELECT usuario_id, email, nombre, activo FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios` WHERE usuario_id = @usuario_id LIMIT 1",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("usuario_id", "STRING", usuario_id)]),
        ).result())

        if not rows or rows[0]["activo"] is not True:
            return None

        user = dict(rows[0].items())
        roles = self.get_user_roles(usuario_id)
        grants = self.get_user_catalog_grants(usuario_id) if any(str(role.get("rol") or "").upper() in ("VIEWER", "EDITOR") for role in roles) else []
        resolved = {"usuario_id": usuario_id, "email": user["email"], "nombre": user["nombre"], "is_super_admin": normalize_email(user["email"]) in settings.super_admin_emails_list, "roles": roles,
                    "catalog_grants": grants}

        try:
            self.require_platform_access(resolved)
        except HTTPException:
            return None

        return resolved

    def is_token_cached(self, token: str) -> bool:
        """True si este token ya fue validado hace poco (cache de 60 s): validarlo otra vez es barato."""

        hit, _ = user_cache.get(hashlib.sha256(token.encode("utf-8")).hexdigest())

        return hit

    def resolve_current_user(self, token: str) -> dict:
        # Un token ya verificado y resuelto se reutiliza unos segundos: evita
        # repetir en cada peticion la verificacion y 2 consultas a BigQuery.
        cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()

        hit, cached = user_cache.get(cache_key)
        perf.cache_event("user", hit)

        if hit:
            return copy.deepcopy(cached)

        # Cadena de control (cualquier fallo corta el acceso):
        # token valido (firma, exp, aud, iss) -> proveedor google.com ->
        # email_verified -> dominio permitido -> usuario registrado -> activo
        # -> SUPER_ADMIN (allowlist, solo con la identidad ya validada) -> roles
        # de organizaciones activas -> acceso efectivo a la plataforma. El dominio
        # solo da elegibilidad: sin autorizacion en Catalog Manager es 403.
        generation = user_cache.generation          # si alguien desactiva o cambia permisos mientras se lee, no se cachea

        with perf.span(perf.CAT_AUTH, "token_verify"):
            claims = self.verify_token(token)

        email = self.validate_identity(claims)
        self.check_revocation(claims)
        self.require_own_password(claims)

        name = claims.get("name")
        nombre = name.strip() if isinstance(name, str) and name.strip() else email

        is_super_admin = email in settings.super_admin_emails_list

        with perf.span(perf.CAT_AUTH, "user_lookup"):
            user = self.get_registered_user(email)

            # Cambio de correo pedido por la propia persona y ya verificado por Firebase para el mismo uid.
            if user is None and claims.get("sub") and self.apply_email_change(claims["sub"], email):
                user = self.get_registered_user(email)

        if user is None:
            if not is_super_admin:
                raise forbidden()

            user = self.create_super_admin_user(email=email, nombre=nombre)

            # La fila canonica pudo crearla otra peticion (o ya estar desactivada): se aplica la misma regla que a un usuario existente.
            if user.get("activo") is not True:
                raise forbidden()
        elif user.get("activo") is not True:
            raise forbidden()
        else:
            user = self.complete_pending_name(user, email, nombre)

        with perf.span(perf.CAT_AUTH, "roles"):
            roles = self.get_user_roles(user["usuario_id"])

        # Solo VIEWER/EDITOR dependen de catalogos asignados; un ADMIN/SUPER_ADMIN no paga esta consulta.
        needs_grants = any(str(role.get("rol") or "").upper() in ("VIEWER", "EDITOR") for role in roles)

        catalog_grants = []

        if needs_grants:
            with perf.span(perf.CAT_AUTH, "catalog_grants"):
                catalog_grants = self.get_user_catalog_grants(user["usuario_id"])

        resolved = {
            "usuario_id": user["usuario_id"],
            "email": user["email"],
            "nombre": user["nombre"],
            "is_super_admin": is_super_admin,
            "roles": roles,
            "catalog_grants": catalog_grants,
        }

        # Antes de cachear: un usuario sin acceso efectivo nunca queda en la cache de identidad.
        self.require_platform_access(resolved)

        # Nunca se conserva mas alla de la vigencia del propio token.
        ttl = user_cache.default_ttl
        expires_at = claims.get("exp")

        if isinstance(expires_at, (int, float)):
            ttl = min(ttl, expires_at - time.time())

        user_cache.set_if_current(cache_key, copy.deepcopy(resolved), generation, ttl=ttl)

        return resolved

    def find_user_by_email(self, email: str) -> dict | None:
        """Fila del correo (misma normalizacion que normalize_email: TRIM + LOWER). Si por datos historicos hay varias, prevalece SIEMPRE la mas antigua
        (fecha_creacion, luego usuario_id): es la identidad original, la que acumula roles y auditoria, y no depende de `activo` para que una cuenta desactivada
        no pueda sustituirse por una fila hermana activa. Se registra la anomalia (sin el correo) y NO se borra nada: la limpieza es administrativa."""

        email = email.strip().lower()

        query = f"""
        SELECT usuario_id, email, nombre, activo
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`
        WHERE LOWER(TRIM(email)) = @email
        ORDER BY fecha_creacion ASC NULLS LAST, usuario_id ASC
        LIMIT 2
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("email", "STRING", email),
            ]
        )

        rows = list(
            bigquery_service.client.query(
                query, job_config=job_config
            ).result()
        )

        if len(rows) > 1:
            logger.warning("usuarios: hay mas de una fila para el mismo correo; se usa la mas antigua (usuario_id=%s).", rows[0]["usuario_id"])

        return dict(rows[0].items()) if rows else None

    def list_organization_roles(self, organization_id: str) -> list[dict]:
        query = f"""
        SELECT
            uo.usuario_organizacion_id,
            uo.usuario_id,
            uo.organizacion_id,
            uo.rol,
            u.email,
            u.nombre
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion` uo
        JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios` u
          ON u.usuario_id = uo.usuario_id
        WHERE uo.organizacion_id = @organizacion_id
          AND uo.activo = TRUE
        ORDER BY u.email
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organization_id
                ),
            ]
        )

        rows = bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        return [dict(row.items()) for row in rows]


auth_service = AuthService()

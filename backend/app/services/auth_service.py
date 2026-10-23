import copy
import hashlib
import re
import time
import uuid

import cachecontrol
import requests
from fastapi import HTTPException
from google.auth import exceptions as google_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from app.config import settings
from app.environments import firebase_project
from app.services.bigquery_service import bigquery_service
from app.services.platform_access import has_platform_access
from app.services.token_revocation import (
    RevocationUnavailable,
    TokenRevoked,
    revocation_checker,
)
from app.utils.cache import invalidates_users, user_cache
from google.cloud import bigquery


ASSIGNABLE_ROLES = {"ADMIN", "EDITOR", "VIEWER"}

EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

# Unico proveedor de inicio de sesion aceptado (defensa en profundidad: no se
# depende de que Firebase Console tenga habilitado solo Google).
REQUIRED_SIGN_IN_PROVIDER = "google.com"

FIREBASE_ISSUER_PREFIX = "https://securetoken.google.com/"

# Mensajes unicos y genericos: no revelan que control fallo ni datos del usuario.
MSG_UNAUTHENTICATED = "Token de autenticacion no valido"
MSG_FORBIDDEN = "Tu cuenta no tiene acceso autorizado a Catalog Manager."
# Codigo estable del 403 de acceso a la plataforma: el frontend lo distingue de un 403 de recurso (otra organizacion, catalogo, rol).
ACCESS_NOT_AUTHORIZED = "ACCESS_NOT_AUTHORIZED"
FORBIDDEN_DETAIL = {"code": ACCESS_NOT_AUTHORIZED, "message": MSG_FORBIDDEN}
MSG_AUTH_UNAVAILABLE = "Servicio de autenticacion no disponible"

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

        if provider != REQUIRED_SIGN_IN_PROVIDER:
            raise unauthorized()

        if claims.get("email_verified") is not True:
            raise unauthorized()

        email = normalize_email(claims.get("email"))

        if email is None:
            raise unauthorized()

        # Comparacion exacta del dominio completo (nada de sufijos).
        if email.rpartition("@")[2] not in settings.allowed_email_domains_list:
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

    def get_registered_user(self, email: str) -> dict | None:
        """Usuario ya registrado (por un administrador) o None. Nunca crea."""

        return self.find_user_by_email(email)

    def require_platform_access(self, user: dict) -> None:
        """Identidad valida pero sin autorizacion efectiva en Catalog Manager = 403 ACCESS_NOT_AUTHORIZED (mensaje unico, sin motivo)."""

        if not has_platform_access(user):
            raise forbidden()

    def complete_pending_name(self, user: dict, email: str, nombre: str) -> dict:
        # Usuario pre-registrado por un administrador (su nombre es su
        # correo): al iniciar sesion por primera vez se completa el nombre.
        if (
            nombre
            and nombre.lower() != email
            and str(user.get("nombre", "")).strip().lower() == email
        ):
            self._update_user_name(user["usuario_id"], nombre)
            user = {**user, "nombre": nombre}

        return user

    def create_super_admin_user(self, email: str, nombre: str) -> dict:
        """Unica creacion automatica que queda: la fila de un SUPER_ADMIN de la
        allowlist que aun no existe en `usuarios` (arranque del sistema; el
        resto de usuarios los registra un administrador)."""

        usuario_id = str(uuid.uuid4())

        insert_query = f"""
        INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`
        (usuario_id, email, nombre, activo, fecha_creacion, fecha_actualizacion)
        VALUES
        (@usuario_id, @email, @nombre, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
        """

        insert_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("usuario_id", "STRING", usuario_id),
                bigquery.ScalarQueryParameter("email", "STRING", email),
                bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
            ]
        )

        bigquery_service.client.query(
            insert_query, job_config=insert_config
        ).result()

        return {
            "usuario_id": usuario_id,
            "email": email,
            "nombre": nombre,
            "activo": True,
        }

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
        (get_registered_user) y se completa su nombre."""

        email = email.strip().lower()
        usuario_id = str(uuid.uuid4())

        bigquery_service.client.query(
            f"""
            INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`
            (usuario_id, email, nombre, activo, fecha_creacion, fecha_actualizacion)
            VALUES
            (@usuario_id, @email, @nombre, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
            """,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter(
                        "usuario_id", "STRING", usuario_id
                    ),
                    bigquery.ScalarQueryParameter("email", "STRING", email),
                    bigquery.ScalarQueryParameter("nombre", "STRING", email),
                ]
            ),
        ).result()

        return {
            "usuario_id": usuario_id,
            "email": email,
            "nombre": email,
            "activo": True,
        }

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

    def is_token_cached(self, token: str) -> bool:
        """True si este token ya fue validado hace poco (cache de 60 s): validarlo otra vez es barato."""

        hit, _ = user_cache.get(hashlib.sha256(token.encode("utf-8")).hexdigest())

        return hit

    def resolve_current_user(self, token: str) -> dict:
        # Un token ya verificado y resuelto se reutiliza unos segundos: evita
        # repetir en cada peticion la verificacion y 2 consultas a BigQuery.
        cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()

        hit, cached = user_cache.get(cache_key)

        if hit:
            return copy.deepcopy(cached)

        # Cadena de control (cualquier fallo corta el acceso):
        # token valido (firma, exp, aud, iss) -> proveedor google.com ->
        # email_verified -> dominio permitido -> usuario registrado -> activo
        # -> SUPER_ADMIN (allowlist, solo con la identidad ya validada) -> roles
        # de organizaciones activas -> acceso efectivo a la plataforma. El dominio
        # solo da elegibilidad: sin autorizacion en Catalog Manager es 403.
        claims = self.verify_token(token)
        email = self.validate_identity(claims)
        self.check_revocation(claims)

        name = claims.get("name")
        nombre = name.strip() if isinstance(name, str) and name.strip() else email

        is_super_admin = email in settings.super_admin_emails_list

        user = self.get_registered_user(email)

        if user is None:
            if not is_super_admin:
                raise forbidden()

            user = self.create_super_admin_user(email=email, nombre=nombre)
        elif user.get("activo") is not True:
            raise forbidden()
        else:
            user = self.complete_pending_name(user, email, nombre)

        roles = self.get_user_roles(user["usuario_id"])

        # Solo VIEWER/EDITOR dependen de catalogos asignados; un ADMIN/SUPER_ADMIN no paga esta consulta.
        needs_grants = any(str(role.get("rol") or "").upper() in ("VIEWER", "EDITOR") for role in roles)
        catalog_grants = self.get_user_catalog_grants(user["usuario_id"]) if needs_grants else []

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

        user_cache.set(cache_key, copy.deepcopy(resolved), ttl=ttl)

        return resolved

    def find_user_by_email(self, email: str) -> dict | None:
        email = email.lower()

        query = f"""
        SELECT usuario_id, email, nombre, activo
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios`
        WHERE LOWER(email) = @email
        LIMIT 1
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

    @invalidates_users
    def assign_role(
        self,
        organization_id: str,
        email: str,
        rol: str,
    ) -> dict:
        rol = rol.upper()

        if rol not in ASSIGNABLE_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"Rol no soportado: {rol}. Debe ser uno de {sorted(ASSIGNABLE_ROLES)}",
            )

        email = email.strip().lower()

        if not EMAIL_PATTERN.fullmatch(email):
            raise HTTPException(
                status_code=400,
                detail="El correo no es valido",
            )

        user = self.find_user_by_email(email)
        pending_user_created = False

        if not user:
            # La persona aun no ha entrado a la app: se pre-registra para que
            # el rol ya este asignado cuando inicie sesion con Google.
            user = self.create_pending_user(email)
            pending_user_created = True

        query = f"""
        SELECT usuario_organizacion_id
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
        WHERE usuario_id = @usuario_id
          AND organizacion_id = @organizacion_id
          AND activo = TRUE
        LIMIT 1
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "usuario_id", "STRING", user["usuario_id"]
                ),
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organization_id
                ),
            ]
        )

        existing = list(
            bigquery_service.client.query(
                query, job_config=job_config
            ).result()
        )

        if existing:
            usuario_organizacion_id = existing[0]["usuario_organizacion_id"]

            update_query = f"""
            UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
            SET rol = @rol, fecha_actualizacion = CURRENT_TIMESTAMP()
            WHERE usuario_organizacion_id = @usuario_organizacion_id
            """

            update_config = bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("rol", "STRING", rol),
                    bigquery.ScalarQueryParameter(
                        "usuario_organizacion_id",
                        "STRING",
                        usuario_organizacion_id,
                    ),
                ]
            )

            bigquery_service.client.query(
                update_query, job_config=update_config
            ).result()

            return {
                "status": "ok",
                "message": "Rol actualizado correctamente",
                "usuario_organizacion_id": usuario_organizacion_id,
                "usuario_pendiente": pending_user_created,
                "rol_existente": True,
            }

        usuario_organizacion_id = str(uuid.uuid4())

        insert_query = f"""
        INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
        (usuario_organizacion_id, usuario_id, organizacion_id, rol, activo, fecha_creacion, fecha_actualizacion)
        VALUES
        (@usuario_organizacion_id, @usuario_id, @organizacion_id, @rol, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
        """

        insert_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "usuario_organizacion_id", "STRING", usuario_organizacion_id
                ),
                bigquery.ScalarQueryParameter(
                    "usuario_id", "STRING", user["usuario_id"]
                ),
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organization_id
                ),
                bigquery.ScalarQueryParameter("rol", "STRING", rol),
            ]
        )

        bigquery_service.client.query(
            insert_query, job_config=insert_config
        ).result()

        return {
            "status": "ok",
            "message": (
                "Rol asignado. La persona aun no ha iniciado sesion: "
                "tendra acceso en cuanto entre con su cuenta de Google"
                if pending_user_created
                else "Rol asignado correctamente"
            ),
            "usuario_organizacion_id": usuario_organizacion_id,
            "usuario_pendiente": pending_user_created,
        }

    def get_role_assignment(self, usuario_organizacion_id: str) -> dict | None:
        """organizacion y rol de un vinculo activo (para auditar su revocacion); None si no existe."""

        rows = list(
            bigquery_service.client.query(
                f"""
                SELECT organizacion_id, rol
                FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
                WHERE usuario_organizacion_id = @usuario_organizacion_id AND activo = TRUE
                LIMIT 1
                """,
                job_config=bigquery.QueryJobConfig(
                    query_parameters=[
                        bigquery.ScalarQueryParameter("usuario_organizacion_id", "STRING", usuario_organizacion_id),
                    ]
                ),
            ).result()
        )

        return dict(rows[0].items()) if rows else None

    @invalidates_users
    def revoke_role(self, usuario_organizacion_id: str) -> dict:
        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
        SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE usuario_organizacion_id = @usuario_organizacion_id
          AND activo = TRUE
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "usuario_organizacion_id", "STRING", usuario_organizacion_id
                ),
            ]
        )

        job = bigquery_service.client.query(
            query, job_config=job_config
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Asignacion de rol no encontrada",
            )

        return {
            "status": "ok",
            "message": "Rol revocado correctamente",
        }


auth_service = AuthService()

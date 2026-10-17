import copy
import hashlib
import re
import time
import uuid

from fastapi import HTTPException
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.utils.cache import invalidates_users, user_cache
from google.cloud import bigquery


ASSIGNABLE_ROLES = {"ADMIN", "EDITOR", "VIEWER"}

EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class AuthService:

    def verify_token(self, token: str) -> dict:
        return id_token.verify_firebase_token(
            token,
            google_requests.Request(),
            audience=settings.google_cloud_project,
        )

    def get_or_create_user(self, email: str, nombre: str) -> dict:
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

        if rows:
            user = dict(rows[0].items())

            # Usuario pre-registrado por un administrador (su nombre es su
            # correo): al iniciar sesion por primera vez se completa el nombre.
            if (
                nombre
                and nombre.lower() != email
                and str(user.get("nombre", "")).strip().lower() == email
            ):
                self._update_user_name(user["usuario_id"], nombre)
                user["nombre"] = nombre

            return user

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
        (get_or_create_user) y se completa su nombre."""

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
        query = f"""
        SELECT organizacion_id, rol
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuario_organizacion`
        WHERE usuario_id = @usuario_id
          AND activo = TRUE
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

    def resolve_current_user(self, token: str) -> dict:
        # Un token ya verificado y resuelto se reutiliza unos segundos: evita
        # repetir en cada peticion la verificacion y 2 consultas a BigQuery.
        cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()

        hit, cached = user_cache.get(cache_key)

        if hit:
            return copy.deepcopy(cached)

        claims = self.verify_token(token)

        email = claims.get("email")
        nombre = claims.get("name", email)

        if not email:
            raise ValueError("El token no incluye un email")

        is_super_admin = (
            email.lower() in settings.super_admin_emails_list
        )

        user = self.get_or_create_user(email=email, nombre=nombre)
        roles = self.get_user_roles(user["usuario_id"])

        resolved = {
            "usuario_id": user["usuario_id"],
            "email": user["email"],
            "nombre": user["nombre"],
            "is_super_admin": is_super_admin,
            "roles": roles,
        }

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

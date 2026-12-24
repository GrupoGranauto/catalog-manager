"""Desactivacion y reactivacion globales, y eliminacion definitiva de usuarios (aprobacion en dos pasos, como la de catalogos).

* Desactivar (`usuarios.activo = FALSE`) es global: corta de inmediato todos los accesos, tambien las sesiones ya iniciadas, porque cada peticion
  vuelve a resolver la identidad (la cache se vacia al terminar; es local a la instancia, la API corre con una replica).
* Reactivar solo vuelve a poner `activo = TRUE`: organizaciones, catalogos y permisos se conservan como estaban. Con una eliminacion pendiente no se
  puede: antes la resuelve un SUPER_ADMIN.
* Solicitar la eliminacion desactiva al instante y deja la solicitud pendiente en `usuario_perfil`. Solo un SUPER_ADMIN aprueba o rechaza, y
  nunca aprueba quien solicito: no depende de `four_eyes_delete_approval_enabled` (que es de catalogos) ni hay excepcion con un solo SUPER_ADMIN.
  Los permisos de quien aprueba se releen al aprobar y otra vez justo antes de borrar la identidad.
* Aprobar limpia en este orden: identidad de Firebase, fotografias, asignaciones, preferencias y por ultimo el perfil y el usuario. Un fallo en
  cualquier etapa deja la solicitud pendiente, se audita (`USER_DELETION_FAILED`) y se reintenta aprobando de nuevo: cada etapa tolera lo ya borrado.
  La identidad se busca por el correo registrado y por los identificadores anotados (`cambio_correo_uid`, y `borrado_uid` al solicitar), porque la
  cuenta puede tener ya otro correo; si alguna cuenta hallada usa el correo de otra persona registrada, no se borra nada.
  En cuanto se va a borrar la identidad se anota `borrado_etapa`: desde ahi la solicitud ya no se puede rechazar. La auditoria nunca se borra.
* Rechazar cancela la solicitud y la persona sigue desactivada.

Quien puede actuar sobre quien lo decide `AccessService.permissions`.
"""

import logging
import threading

from google.api_core.exceptions import NotFound
from fastapi import HTTPException
from google.cloud import bigquery

from app.config import settings
from app.services.access_service import access_service, fail
from app.services.audit_service import AuditAction, Outcome, audit_service, mask_email
from app.services.bigquery_service import bigquery_service
from app.services.user_profile import MSG_UNAVAILABLE, TABLE, utc_now
from app.utils.cache import invalidates_users

logger = logging.getLogger(__name__)

STAGE_IDENTITY = "identidad"


class UserLifecycleRepository:
    """Consultas parametrizadas. Los nombres de tabla son fijos."""

    @staticmethod
    def _t(name: str) -> str:
        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{name}`"

    def _query(self, sql: str, **params) -> list[dict]:
        config = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter(name, "STRING", value) for name, value in params.items()])

        return [dict(row.items()) for row in bigquery_service.client.query(sql, job_config=config).result()]

    def set_inactive(self, usuario_id: str) -> None:
        self._query(f"UPDATE {self._t('usuarios')} SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE usuario_id = @id", id=usuario_id)

    def set_active(self, usuario_id: str) -> None:
        self._query(f"UPDATE {self._t('usuarios')} SET activo = TRUE, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE usuario_id = @id", id=usuario_id)

    def pending(self) -> list[dict]:
        return self._query(
            f"""
            WITH solicitudes AS (
              SELECT usuario_id,
                     ARRAY_AGG(STRUCT(borrado_solicitado_por AS por, borrado_solicitado_en AS en) ORDER BY fecha_actualizacion DESC LIMIT 1)[SAFE_OFFSET(0)] AS s
              FROM {self._t(TABLE)}
              GROUP BY usuario_id
            )
            SELECT u.usuario_id, u.email, u.nombre, s.s.en AS solicitado_en, s.s.por AS solicitado_por_id, r.email AS solicitado_por
            FROM solicitudes s
            JOIN {self._t('usuarios')} u ON u.usuario_id = s.usuario_id
            LEFT JOIN {self._t('usuarios')} r ON r.usuario_id = s.s.por
            WHERE s.s.por IS NOT NULL
            ORDER BY s.s.en DESC
            """
        )

    def purge_preferences(self, usuario_id: str) -> None:
        """Preferencias propias. Las tablas son opcionales y pueden no existir."""

        for sql in (
            f"DELETE FROM {self._t('filtros_guardados')} WHERE usuario_id = @id AND alcance = 'PERSONAL'",
            f"DELETE FROM {self._t('usuario_vista')} WHERE usuario_id = @id",
            f"DELETE FROM {self._t('preferencias_catalogo')} WHERE usuario_id = @id",
        ):
            try:
                self._query(sql, id=usuario_id)
            except NotFound:
                logger.info("Eliminacion de usuario: una tabla opcional no existe todavia")

    def delete_identity_rows(self, usuario_id: str) -> None:
        self._query(
            f"""
            BEGIN
              BEGIN TRANSACTION;
              DELETE FROM {self._t(TABLE)} WHERE usuario_id = @id;
              DELETE FROM {self._t('usuarios')} WHERE usuario_id = @id;
              COMMIT TRANSACTION;
            EXCEPTION WHEN ERROR THEN
              ROLLBACK TRANSACTION;
              RAISE;
            END
            """,
            id=usuario_id,
        )


class UserLifecycleService:
    def __init__(self, repository: UserLifecycleRepository | None = None, access=None):
        self.repo = repository or UserLifecycleRepository()
        self.access = access or access_service
        # Aprobar y rechazar la misma solicitud no se cruzan (la API corre con una replica).
        self._locks: dict[str, threading.Lock] = {}

    # --- reglas ----------------------------------------------------------------------------------------------------
    def _authorized_target(self, actor: dict, usuario_id: str, flag: str) -> tuple[dict, list[dict]]:
        user, assignments, allowed = self.access.target(actor, usuario_id)

        if user["usuario_id"] == actor.get("usuario_id"):
            raise fail(403, "SELF_ACTION", "No puedes desactivar, reactivar ni eliminar tu propia cuenta.")

        if not allowed[flag]:
            if allowed["puede_eliminar"]:
                if flag == "puede_reactivar":
                    raise fail(409, "ALREADY_ACTIVE", "El usuario ya está activo.")

                raise fail(409, "ALREADY_INACTIVE", "El usuario ya está desactivado.")

            raise fail(403, "USER_ACTION_DENIED", "No puedes desactivar, reactivar ni eliminar a esta persona.")

        return user, assignments

    def _keep_super_admin(self, user: dict) -> None:
        """Debe quedar al menos otro SUPER_ADMIN utilizable (uno de la lista sin fila todavia tambien puede entrar)."""

        if not self.access.is_super_admin_email(user.get("email")):
            return

        email = str(user["email"]).strip().lower()

        for other in settings.super_admin_emails_list:
            if other == email:
                continue

            row = self.access.repo.find_user_by_email(other)

            if row is None or row["activo"] is True:
                return

        raise fail(409, "LAST_SUPER_ADMIN", "Debe quedar al menos un SUPER_ADMIN activo.")

    def _check_admins(self, actor: dict, assignments: list[dict], confirm: bool) -> None:
        for assignment in assignments:
            self.access._check_last_admin(actor, assignment, confirm)

    def _request_row(self, usuario_id: str) -> dict:
        try:
            return self.access.profiles.repo.get(usuario_id, ("borrado_solicitado_por", "borrado_etapa"))
        except NotFound:
            raise fail(503, "PROFILE_UNAVAILABLE", MSG_UNAVAILABLE)

    def _audit(self, actor: dict, action: AuditAction, user: dict, outcome: Outcome = Outcome.SUCCESS, **metadata) -> None:
        audit_service.event(
            actor, action, outcome=outcome,
            field=mask_email(user.get("email")), resource_type="usuario", resource_id=user["usuario_id"], metadata=metadata,
        )

    def _lock(self, usuario_id: str) -> threading.Lock:
        return self._locks.setdefault(usuario_id, threading.Lock())

    def _check_approver(self, actor: dict, requester: str) -> None:
        """Permisos VIGENTES, no los de la identidad en cache: cuenta activa, correo todavia en SUPER_ADMIN y distinta de quien solicito."""

        row = self.access.repo.get_user(actor.get("usuario_id"))

        if row is None or row.get("activo") is not True or not self.access.is_super_admin_email(row.get("email")):
            raise fail(403, "SUPER_ADMIN_REQUIRED", "Requiere rol SUPER_ADMIN.")

        if requester == actor.get("usuario_id"):
            raise fail(403, "SELF_APPROVAL", "Debe aprobar un SUPER_ADMIN distinto de quien solicitó la eliminación.")

    @staticmethod
    def _error_type(error: Exception) -> str:
        """Solo el tipo: nunca el mensaje de un proveedor, que puede llevar datos."""

        if isinstance(error, HTTPException):
            detail = error.detail

            return str(detail["code"]) if isinstance(detail, dict) and detail.get("code") else f"HTTP_{error.status_code}"

        return type(error).__name__

    def _identity_id(self, user: dict) -> str | None:
        """La identidad que la persona tiene al pedir su eliminacion. Si no se puede consultar, la solicitud sigue: se buscara al aprobar."""

        try:
            found = self.access.identities.account_ids(user["email"])
        except HTTPException:
            logger.warning("No se pudo anotar la identidad al solicitar la eliminacion")

            return None

        return found[0] if found else None

    def _start_identity_deletion(self, usuario_id: str, emails: list[str]) -> None:
        for email in emails:
            owner = self.access.repo.find_user_by_email(email) if email else None

            if owner is not None and owner["usuario_id"] != usuario_id:
                raise fail(409, "IDENTITY_CONFLICT", "La identidad de esta persona usa el correo de otro usuario: requiere revisión antes de eliminar.")

        self.access.profiles.repo.upsert(usuario_id, {"borrado_etapa": STAGE_IDENTITY})

    # --- acciones --------------------------------------------------------------------------------------------------
    @invalidates_users
    def deactivate(self, actor: dict, usuario_id: str, confirm_last_admin: bool = False) -> dict:
        user, assignments = self._authorized_target(actor, usuario_id, "puede_desactivar")
        self._keep_super_admin(user)
        self._check_admins(actor, assignments, confirm_last_admin)
        self.repo.set_inactive(usuario_id)
        self._audit(actor, AuditAction.USER_DEACTIVATED, user, alcance="global", organizaciones_afectadas=len(assignments))

        return {"status": "ok", "organizaciones": len(assignments)}

    @invalidates_users
    def reactivate(self, actor: dict, usuario_id: str) -> dict:
        user, assignments = self._authorized_target(actor, usuario_id, "puede_reactivar")

        # Sin la tabla del perfil no puede existir ninguna solicitud de eliminacion, asi que reactivar no depende de ella. El resto de
        # acciones que la leen o la escriben siguen respondiendo 503.
        try:
            requested = self.access.profiles.repo.get(usuario_id, ("borrado_solicitado_por",)).get("borrado_solicitado_por")
        except NotFound:
            requested = None

        if requested:
            raise fail(409, "DELETION_PENDING", "Hay una eliminación pendiente: un SUPER_ADMIN debe resolverla antes de reactivar.")

        self.repo.set_active(usuario_id)
        self._audit(actor, AuditAction.USER_REACTIVATED, user, alcance="global", organizaciones_afectadas=len(assignments))

        return {"status": "ok", "organizaciones": len(assignments)}

    @invalidates_users
    def request_deletion(self, actor: dict, usuario_id: str, confirm_last_admin: bool = False) -> dict:
        user, assignments = self._authorized_target(actor, usuario_id, "puede_eliminar")
        self._keep_super_admin(user)

        if self._request_row(usuario_id).get("borrado_solicitado_por"):
            raise fail(409, "DELETION_ALREADY_PENDING", "Ya hay una solicitud de eliminación pendiente para este usuario.")

        if user["activo"] is True:
            self._check_admins(actor, assignments, confirm_last_admin)

        # Primero se bloquea el acceso; si despues fallara la solicitud, la persona queda desactivada y se puede volver a pedir.
        self.repo.set_inactive(usuario_id)
        self.access.profiles.repo.upsert(usuario_id, {
            "borrado_solicitado_por": actor["usuario_id"], "borrado_solicitado_en": utc_now().isoformat(), "borrado_uid": self._identity_id(user),
        })
        self._audit(actor, AuditAction.USER_DELETION_REQUESTED, user, alcance="global", organizaciones_afectadas=len(assignments))

        return {"status": "ok"}

    def list_requests(self) -> dict:
        try:
            rows = self.repo.pending()
        except NotFound:
            rows = []

        data = [{key: row.get(key) for key in ("usuario_id", "email", "nombre", "solicitado_en", "solicitado_por")} for row in rows]

        return {"total": len(data), "data": data}

    def _pending_target(self, usuario_id: str) -> tuple[dict, str]:
        user = self.access.repo.get_user(usuario_id)
        requester = self._request_row(usuario_id).get("borrado_solicitado_por") if user else None

        if not requester:
            raise fail(404, "DELETION_NOT_PENDING", "No hay una solicitud de eliminación pendiente para este usuario.")

        return user, requester

    @invalidates_users
    def reject_deletion(self, actor: dict, usuario_id: str) -> dict:
        self._require_super_admin(actor)

        with self._lock(usuario_id):
            user, _requester = self._pending_target(usuario_id)

            if self._request_row(usuario_id).get("borrado_etapa"):
                raise fail(409, "DELETION_IN_PROGRESS", "La eliminación ya empezó y no se puede rechazar: apruébala de nuevo para completarla.")

            self.access.profiles.repo.upsert(usuario_id, {"borrado_solicitado_por": None, "borrado_solicitado_en": None, "borrado_uid": None})
            self._audit(actor, AuditAction.USER_DELETION_REJECTED, user)

        return {"status": "ok", "message": "Solicitud rechazada: el usuario sigue desactivado."}

    @invalidates_users
    def approve_deletion(self, actor: dict, usuario_id: str) -> dict:
        self._require_super_admin(actor)

        if usuario_id == actor.get("usuario_id"):
            raise fail(403, "SELF_ACTION", "No puedes eliminar tu propia cuenta.")

        with self._lock(usuario_id):
            user, requester = self._pending_target(usuario_id)
            stage = "autorizacion"

            try:
                self._check_approver(actor, requester)
                self._keep_super_admin(user)

                # Mientras el correo siga en SUPER_ADMIN_EMAILS volveria a crearse al entrar: la eliminacion no seria efectiva.
                if self.access.is_super_admin_email(user.get("email")):
                    raise fail(409, "SUPER_ADMIN_CONFIGURED", "Primero retira su correo de la lista de SUPER_ADMIN del servicio.")

                stage = "desactivar"
                self.repo.set_inactive(usuario_id)

                stage = STAGE_IDENTITY
                self._check_approver(actor, requester)
                noted = self.access.profiles.repo.get(usuario_id, ("cambio_correo_uid", "borrado_uid"))
                self.access.identities.delete_account(
                    user["email"], before_delete=lambda emails: self._start_identity_deletion(usuario_id, emails),
                    uids=sorted({noted[key] for key in ("cambio_correo_uid", "borrado_uid") if noted.get(key)}),
                )

                for stage, purge in (
                    ("fotografias", self.access.profiles.erase_photos),
                    ("accesos", self.access.repo.purge_assignments),
                    ("preferencias", self.repo.purge_preferences),
                    ("datos", self.repo.delete_identity_rows),
                ):
                    purge(usuario_id)
            except Exception as error:
                rejected = isinstance(error, HTTPException) and error.status_code in (403, 409)
                self._audit(
                    actor, AuditAction.USER_DELETION_FAILED, user, Outcome.REJECTED if rejected else Outcome.FAILURE,
                    solicitado_por=requester, etapa=stage, tipo_error=self._error_type(error),
                )
                raise

            self._audit(actor, AuditAction.USER_DELETED, user, solicitado_por=requester)

        return {"status": "ok", "message": "Usuario eliminado definitivamente."}

    @staticmethod
    def _require_super_admin(actor: dict) -> None:
        if not actor.get("is_super_admin"):
            raise fail(403, "SUPER_ADMIN_REQUIRED", "Requiere rol SUPER_ADMIN.")


user_lifecycle_service = UserLifecycleService()

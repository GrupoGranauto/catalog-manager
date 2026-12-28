"""Perfil de usuario: datos personales, nombre de usuario, puesto, fotografia privada, cambio de correo y ultima organizacion.

El `usuario_id` de una operacion propia sale siempre del usuario autenticado, nunca del cuerpo. Nombre de usuario y puesto solo los asigna administracion
(access_service). Correo y telefono propios solo cambian ya VERIFICADOS por Firebase.

La fotografia vive en el FTPS, fuera de `public_html` (private_photo_storage); aqui solo quedan sus referencias. Se conservan la actual y la inmediatamente
anterior; la anterior se puede restaurar durante 72 horas y despues se elimina (al tocar el perfil y con scripts/purge_expired_photos.py).
Mientras la tabla `usuario_perfil` no exista (scripts/migrate_user_profile.py) la funcion se anuncia como no disponible.
"""

import base64
import binascii
import io
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from google.cloud import bigquery
from PIL import Image, ImageOps

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.services.email_domains import is_email_domain_allowed
from app.services.private_photo_storage import MAX_PHOTO_BYTES, new_reference, organization_segment, parts_of, private_photo_storage
from app.utils.cache import invalidate_user_access, invalidates_users

logger = logging.getLogger(__name__)

TABLE = "usuario_perfil"
FIELDS = (
    "nombre", "nombre_usuario", "telefono", "puesto_id", "foto", "foto_anterior", "foto_anterior_expira", "ultima_organizacion_id",
    "cambio_correo_uid", "cambio_correo_nuevo", "cambio_correo_expira",
    "borrado_solicitado_por", "borrado_solicitado_en", "borrado_etapa", "borrado_uid",
)

MAX_NAME_LENGTH = 120
MAX_PHONE_LENGTH = 20
MAX_PHOTO_PIXELS = 30_000_000
PHOTO_SIDE = 512
RESTORE_WINDOW = timedelta(hours=72)
EMAIL_CHANGE_WINDOW = timedelta(hours=24)

MSG_UNAVAILABLE = "El perfil todavía no está disponible."
MSG_INVALID_PHOTO = "La fotografía debe ser PNG de máximo 1024 KB."
MSG_PHOTO_STORAGE = "No se pudo guardar o leer la fotografía. Inténtalo más tarde."
# Un SUPER_ADMIN no necesita organizaciones para entrar: sin ninguna, su fotografia va a esta carpeta.
SUPER_ADMIN_PHOTO_FOLDER = "Granauto"
MSG_NO_ORGANIZATION = "Se necesita una organización asignada para guardar la fotografía."
MSG_NO_PHOTO_FOLDER = "La organización asignada no tiene una ruta de imágenes válida para guardar la fotografía."
MSG_PHONE_UNVERIFIED = "Verifica el teléfono por SMS antes de guardarlo."
MSG_USERNAME = "El nombre de usuario usa de 3 a 32 caracteres: letras, números, punto, guion o guion bajo."
MSG_USERNAME_TAKEN = "Ese nombre de usuario ya está en uso."
PHOTO_PREFIX = "data:image/png;base64,"
PHONE = re.compile(r"^\+?[0-9 ()\-]+$")
USERNAME = re.compile(r"[a-z0-9](?:[a-z0-9._-]{1,30})[a-z0-9]")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None

    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _clean(value, label: str, limit: int) -> str | None:
    """Texto de una linea: espacios colapsados, sin caracteres de control. Vacio = None."""

    text = " ".join(str(value or "").split())

    if any(unicodedata.category(char).startswith("C") for char in text):
        raise HTTPException(status_code=400, detail=f"{label} contiene caracteres no permitidos.")

    if len(text) > limit:
        raise HTTPException(status_code=400, detail=f"{label} admite como máximo {limit} caracteres.")

    return text or None


def validate_name(value) -> str | None:
    return _clean(value, "El nombre", MAX_NAME_LENGTH)


def validate_phone(value) -> str | None:
    text = _clean(value, "El teléfono", MAX_PHONE_LENGTH)

    if text is not None and (not PHONE.fullmatch(text) or not 7 <= sum(char.isdigit() for char in text) <= 15):
        raise HTTPException(status_code=400, detail="El teléfono no es válido: usa de 7 a 15 dígitos.")

    return text


def validate_username(value) -> str | None:
    """Minusculas, sin espacios ni «@» (no puede confundirse con un correo). Vacio = None."""

    text = str(value or "").strip().lower()

    if not text:
        return None

    if not USERNAME.fullmatch(text):
        raise HTTPException(status_code=400, detail=MSG_USERNAME)

    return text


def process_photo(value: str) -> bytes:
    """Solo PNG de hasta 1024 KB (contenido real). Devuelve un PNG cuadrado, orientado, sin metadatos y de hasta 512 px, que siempre cabe en 1024 KB."""

    invalid = HTTPException(status_code=400, detail=MSG_INVALID_PHOTO)
    text = str(value or "")

    if not text.startswith(PHOTO_PREFIX):
        raise invalid

    try:
        content = base64.b64decode(text[len(PHOTO_PREFIX):], validate=True)
    except (binascii.Error, ValueError):
        raise invalid

    if not content or len(content) > MAX_PHOTO_BYTES:
        raise invalid

    try:
        with Image.open(io.BytesIO(content), formats=["PNG"]) as image:
            if image.width * image.height > MAX_PHOTO_PIXELS:
                raise invalid

            side = min(PHOTO_SIDE, image.width, image.height)
            square = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGBA"), (side, side))
    except HTTPException:
        raise
    except Exception:
        raise invalid

    canvas = Image.new("RGB", square.size, "white")
    canvas.paste(square, mask=square.getchannel("A"))
    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    result = output.getvalue()

    if len(result) > MAX_PHOTO_BYTES:
        raise invalid

    return result


def photo_version(reference: str | None) -> str | None:
    """Identificador publico de la fotografia (nombre aleatorio del archivo): no revela la carpeta ni la organizacion."""

    return parts_of(reference)[2].removesuffix(".png") if reference else None


class UserProfileRepository:
    """Consultas parametrizadas. Los nombres de columna salen de `FIELDS`, nunca del cliente. `NotFound` = la tabla no se ha migrado."""

    @staticmethod
    def _t(name: str) -> str:
        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{name}`"

    def _query(self, sql: str, params: list) -> list[dict]:
        rows = bigquery_service.client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()

        return [dict(row.items()) for row in rows]

    @staticmethod
    def _s(name: str, value):
        return bigquery.ScalarQueryParameter(name, "STRING", value)

    @staticmethod
    def _latest(columns) -> str:
        # Si dos primeras escrituras simultaneas dejaran dos filas, cada columna toma el valor de la fila mas reciente (las siguientes actualizan ambas).
        return ", ".join(f"ARRAY_AGG(STRUCT({name} AS v) ORDER BY fecha_actualizacion DESC LIMIT 1)[SAFE_OFFSET(0)].v AS {name}" for name in columns)

    def get(self, usuario_id: str, columns=FIELDS) -> dict:
        rows = self._query(
            f"SELECT {self._latest(columns)} FROM {self._t(TABLE)} WHERE usuario_id = @usuario_id",
            [self._s("usuario_id", usuario_id)],
        )

        return rows[0] if rows else {}

    def summaries(self, usuario_ids: list[str]) -> dict[str, dict]:
        columns = ("nombre", "nombre_usuario", "telefono", "puesto_id", "borrado_solicitado_por")
        rows = self._query(
            f"SELECT usuario_id, {self._latest(columns)} FROM {self._t(TABLE)} WHERE usuario_id IN UNNEST(@ids) GROUP BY usuario_id",
            [bigquery.ArrayQueryParameter("ids", "STRING", list(usuario_ids))],
        )

        return {row["usuario_id"]: row for row in rows}

    def upsert(self, usuario_id: str, values: dict) -> None:
        columns = [name for name in FIELDS if name in values]
        assignments = ", ".join(f"{name} = @{name}" for name in columns)
        self._query(
            f"""
            MERGE {self._t(TABLE)} AS destino
            USING (SELECT @usuario_id AS usuario_id) AS origen
            ON destino.usuario_id = origen.usuario_id
            WHEN MATCHED THEN
              UPDATE SET {assignments}, fecha_actualizacion = CURRENT_TIMESTAMP()
            WHEN NOT MATCHED THEN
              INSERT (usuario_id, {", ".join(columns)}, fecha_actualizacion)
              VALUES (@usuario_id, {", ".join(f"@{name}" for name in columns)}, CURRENT_TIMESTAMP())
            """,
            [self._s("usuario_id", usuario_id), *[self._s(name, values[name]) for name in columns]],
        )

    def username_owner(self, username: str) -> str | None:
        rows = self._query(
            f"SELECT usuario_id FROM {self._t(TABLE)} WHERE nombre_usuario = @nombre_usuario ORDER BY fecha_actualizacion LIMIT 1",
            [self._s("nombre_usuario", username)],
        )

        return rows[0]["usuario_id"] if rows else None

    def claim_username(self, usuario_id: str, username: str) -> bool:
        """Unicidad global sin UNIQUE: `DELETE ... WHERE FALSE` no borra nada pero hace que dos transacciones concurrentes choquen (ver auth_service)."""

        table = self._t(TABLE)
        self._query(
            f"""
            BEGIN
              BEGIN TRANSACTION;
              DELETE FROM {table} WHERE FALSE;
              IF NOT EXISTS (SELECT 1 FROM {table} WHERE nombre_usuario = @nombre_usuario AND usuario_id != @usuario_id) THEN
                MERGE {table} AS destino
                USING (SELECT @usuario_id AS usuario_id) AS origen
                ON destino.usuario_id = origen.usuario_id
                WHEN MATCHED THEN UPDATE SET nombre_usuario = @nombre_usuario, fecha_actualizacion = CURRENT_TIMESTAMP()
                WHEN NOT MATCHED THEN INSERT (usuario_id, nombre_usuario, fecha_actualizacion) VALUES (@usuario_id, @nombre_usuario, CURRENT_TIMESTAMP());
              END IF;
              COMMIT TRANSACTION;
            EXCEPTION WHEN ERROR THEN
              ROLLBACK TRANSACTION;
              RAISE;
            END
            """,
            [self._s("usuario_id", usuario_id), self._s("nombre_usuario", username)],
        )

        return self.username_owner(username) == usuario_id

    def pending_email_change(self, uid: str, email: str) -> dict | None:
        rows = self._query(
            f"SELECT usuario_id, cambio_correo_expira FROM {self._t(TABLE)} WHERE cambio_correo_uid = @uid AND cambio_correo_nuevo = @email LIMIT 2",
            [self._s("uid", uid), self._s("email", email)],
        )

        return rows[0] if len(rows) == 1 else None

    def expired_previous(self, now: str) -> list[dict]:
        return self._query(
            f"SELECT usuario_id, foto_anterior FROM {self._t(TABLE)} WHERE foto_anterior IS NOT NULL AND foto_anterior_expira < @ahora",
            [self._s("ahora", now)],
        )

    def user_organizations(self, usuario_id: str) -> list[dict]:
        """Organizaciones activas del usuario, de la primera asignada a la ultima."""

        return self._query(
            f"""
            SELECT o.organizacion_id, o.nombre, o.ruta_ftp_base
            FROM {self._t('usuario_organizacion')} uo
            JOIN {self._t('organizaciones')} o ON o.organizacion_id = uo.organizacion_id AND o.activo = TRUE
            WHERE uo.usuario_id = @usuario_id AND uo.activo = TRUE
            ORDER BY uo.fecha_creacion ASC, o.nombre
            """,
            [self._s("usuario_id", usuario_id)],
        )

    def update_user_name(self, usuario_id: str, nombre: str) -> None:
        self._query(
            f"UPDATE {self._t('usuarios')} SET nombre = @nombre, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE usuario_id = @usuario_id",
            [self._s("nombre", nombre), self._s("usuario_id", usuario_id)],
        )

    def update_user_email(self, usuario_id: str, email: str) -> None:
        """Solo si ningun otro usuario tiene ese correo; atomico frente al alta concurrente (mismo bloqueo de `usuarios`)."""

        table = self._t("usuarios")
        self._query(
            f"""
            BEGIN
              BEGIN TRANSACTION;
              DELETE FROM {table} WHERE FALSE;
              IF NOT EXISTS (SELECT 1 FROM {table} WHERE LOWER(TRIM(email)) = @email AND usuario_id != @usuario_id) THEN
                UPDATE {table} SET email = @email, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE usuario_id = @usuario_id;
              END IF;
              COMMIT TRANSACTION;
            EXCEPTION WHEN ERROR THEN
              ROLLBACK TRANSACTION;
              RAISE;
            END
            """,
            [self._s("email", email), self._s("usuario_id", usuario_id)],
        )


class UserProfileService:
    def __init__(self, repository: UserProfileRepository | None = None, storage=None, titles=None):
        self.repo = repository or UserProfileRepository()
        self.storage = storage or private_photo_storage
        self._titles = titles
        # Disponibilidad de la tabla de perfiles: se consulta a lo mas una vez por minuto (no en cada interaccion).
        self._available: tuple[bool, float] | None = None
        # Un cambio de fotografia a la vez por usuario (la API corre con una replica).
        self._locks: dict[str, threading.Lock] = {}

    @property
    def titles(self):
        if self._titles is None:
            from app.services.job_titles import job_title_service

            self._titles = job_title_service

        return self._titles

    def _lock(self, usuario_id: str) -> threading.Lock:
        return self._locks.setdefault(usuario_id, threading.Lock())

    def _row(self, usuario_id: str) -> dict:
        try:
            return self.repo.get(usuario_id)
        except NotFound:
            raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

    # --- lectura -------------------------------------------------------------------------------------------------------
    def get(self, user: dict) -> dict:
        providers = settings.sign_in_providers
        base = {
            "available": True, "email": user["email"], "nombre": user["nombre"], "nombre_usuario": None, "telefono": None, "puesto": None,
            "organizaciones": [], "foto_version": None, "foto_restaurable_hasta": None, "ultima_organizacion_id": None,
            "opciones": {
                "cambio_correo": settings.profile_email_change_enabled and not user.get("is_super_admin"),
                "cambio_telefono": "phone" in providers,
                "cambio_contrasena": "password" in providers,
            },
        }

        try:
            row = self.repo.get(user["usuario_id"])
        except NotFound:
            return {**base, "available": False}

        last = row.get("ultima_organizacion_id")

        if last and not self._can_see(user, last):
            last = None                                   # acceso revocado: la preferencia se ignora

        restorable = _parse_time(row.get("foto_anterior_expira")) if row.get("foto_anterior") else None

        if restorable is not None and restorable <= utc_now():
            self._purge_previous(user["usuario_id"], row["foto_anterior"])
            restorable = None

        return {
            **base,
            "nombre_usuario": row.get("nombre_usuario"),
            "telefono": row.get("telefono"),
            "puesto": self.titles.name_of(row.get("puesto_id")),
            "organizaciones": [organization["nombre"] for organization in self.repo.user_organizations(user["usuario_id"])],
            "foto_version": photo_version(row.get("foto")),
            "foto_restaurable_hasta": restorable.isoformat() if restorable else None,
            "ultima_organizacion_id": last,
        }

    @staticmethod
    def _can_see(user: dict, organization_id: str) -> bool:
        from app.utils.authorization import visible_organization_ids

        visible = visible_organization_ids(user)

        return visible is None or organization_id in visible

    AVAILABILITY_TTL_SECONDS = 60

    def available(self) -> bool:
        """False mientras la tabla del perfil no se haya migrado. El resultado se conserva un minuto: la tabla no aparece ni desaparece entre interacciones."""

        cached = self._available

        if cached is not None and time.monotonic() < cached[1]:
            return cached[0]

        try:
            self.repo.get("", ("usuario_id",))
            value = True
        except NotFound:
            value = False

        self._available = (value, time.monotonic() + self.AVAILABILITY_TTL_SECONDS)

        return value

    def rename(self, usuario_id: str, nombre: str) -> None:
        self.repo.update_user_name(usuario_id, nombre)

    # --- datos propios -------------------------------------------------------------------------------------------------
    @invalidates_users
    def update(self, user: dict, *, nombre=None, telefono=None, verified_phone: str | None = None) -> dict:
        """`None` = sin cambios. Un telefono nuevo debe ser el que Firebase verifico en la sesion; borrarlo (cadena vacia) no lo exige."""

        name = None

        if nombre is not None:
            name = validate_name(nombre)

            if name is None:
                raise HTTPException(status_code=400, detail="Escribe tu nombre.")

        values: dict = {}

        if telefono is not None:
            phone = validate_phone(telefono)
            current = self._row(user["usuario_id"]).get("telefono")

            if phone != current:
                if phone is not None and _digits(phone) != _digits(verified_phone):
                    raise HTTPException(status_code=403, detail=MSG_PHONE_UNVERIFIED)

                values["telefono"] = phone

        # Perfil primero: si la tabla no existe no cambia nada, tampoco el nombre.
        if values:
            try:
                self.repo.upsert(user["usuario_id"], values)
            except NotFound:
                raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

        changed = sorted(values)

        if name is not None and name != user["nombre"]:
            self.repo.update_user_name(user["usuario_id"], name)
            changed.append("nombre")

        if changed:
            self._audit(user, user["usuario_id"], changed)

        return self.get({**user, "nombre": name or user["nombre"]})

    @staticmethod
    def _audit(actor: dict, usuario_id: str, fields: list[str]) -> None:
        from app.services.audit_service import AuditAction, audit_service

        # Sin valores: son datos personales.
        audit_service.event(actor, AuditAction.USER_PROFILE_UPDATED, resource_type="usuario", resource_id=usuario_id, metadata={"campos": fields})

    # --- fotografia ----------------------------------------------------------------------------------------------------
    def set_photo(self, actor: dict, usuario_id: str, data_url: str, email: str | None = None) -> None:
        """`email` es el de la persona de la foto; si es la propia, se toma de la sesion."""
        content = process_photo(data_url)

        with self._lock(usuario_id):
            row = self._row(usuario_id)
            organizations = self.repo.user_organizations(usuario_id)

            if organizations:
                segment = organization_segment(organizations[0]["ruta_ftp_base"])
            else:
                owner = email or (actor.get("email") if actor.get("usuario_id") == usuario_id else None)

                if str(owner or "").strip().lower() not in settings.super_admin_emails_list:
                    raise HTTPException(status_code=409, detail=MSG_NO_ORGANIZATION)

                segment = SUPER_ADMIN_PHOTO_FOLDER

            if segment is None:
                raise HTTPException(status_code=409, detail=MSG_NO_PHOTO_FOLDER)

            reference = new_reference(segment, usuario_id)
            self._ftp(self.storage.upload, reference, content)

            try:
                self.repo.upsert(usuario_id, self._rotated(row, reference))
            except Exception:
                self._discard(reference)
                raise

            self._discard(row.get("foto_anterior") if row.get("foto") else None)

        self._audit(actor, usuario_id, ["foto"])

    def remove_photo(self, actor: dict, usuario_id: str) -> None:
        with self._lock(usuario_id):
            row = self._row(usuario_id)

            if not row.get("foto"):
                return

            self.repo.upsert(usuario_id, self._rotated(row, None))
            self._discard(row.get("foto_anterior"))

        self._audit(actor, usuario_id, ["foto"])

    def restore_photo(self, actor: dict, usuario_id: str) -> None:
        with self._lock(usuario_id):
            row = self._row(usuario_id)
            expires = _parse_time(row.get("foto_anterior_expira"))

            if not row.get("foto_anterior") or expires is None or expires <= utc_now():
                raise HTTPException(status_code=404, detail="No hay una fotografía anterior por restaurar.")

            self.repo.upsert(usuario_id, self._rotated(row, row["foto_anterior"]))

        self._audit(actor, usuario_id, ["foto"])

    @staticmethod
    def _rotated(row: dict, new_current: str | None) -> dict:
        """La actual pasa a ser la anterior (restaurable 72 h). Sin actual, la anterior vigente se conserva."""

        current = row.get("foto")

        if current:
            return {"foto": new_current, "foto_anterior": current, "foto_anterior_expira": (utc_now() + RESTORE_WINDOW).isoformat()}

        if new_current is not None and new_current == row.get("foto_anterior"):
            return {"foto": new_current, "foto_anterior": None, "foto_anterior_expira": None}

        return {"foto": new_current}

    def photo(self, usuario_id: str) -> tuple[str, str] | None:
        """(version, referencia) de la fotografia actual."""

        reference = self._row(usuario_id).get("foto")

        return (photo_version(reference), reference) if reference else None

    def photo_bytes(self, reference: str) -> bytes:
        content = self._ftp(self.storage.read, reference)

        if content is None:
            logger.warning("La fotografia referida no esta en el FTPS")
            raise HTTPException(status_code=404, detail="La fotografía no está disponible.")

        return content

    @staticmethod
    def _ftp(operation, *args):
        try:
            return operation(*args)
        except HTTPException:
            raise
        except Exception:
            logger.exception("Fotografia privada: fallo del FTPS")
            raise HTTPException(status_code=503, detail=MSG_PHOTO_STORAGE)

    def _discard(self, reference: str | None) -> bool:
        if not reference:
            return True

        try:
            return self.storage.delete(reference)
        except Exception:
            logger.warning("No se pudo eliminar una fotografia anterior", exc_info=True)

            return False

    def _purge_previous(self, usuario_id: str, reference: str) -> bool:
        # Primero el archivo: si no se pudo borrar, la referencia se conserva para reintentar.
        if not self._discard(reference):
            return False

        self.repo.upsert(usuario_id, {"foto_anterior": None, "foto_anterior_expira": None})

        return True

    def erase_photos(self, usuario_id: str) -> None:
        """Eliminacion definitiva: borra la actual y la anterior. Si alguna no se puede borrar, 503 y se reintenta."""

        with self._lock(usuario_id):
            row = self._row(usuario_id)

            for reference in (row.get("foto"), row.get("foto_anterior")):
                if reference and not self._discard(reference):
                    raise HTTPException(status_code=503, detail=MSG_PHOTO_STORAGE)

    def purge_expired(self, apply: bool) -> dict:
        rows = self.repo.expired_previous(utc_now().isoformat())
        purged = sum(1 for row in rows if apply and self._purge_previous(row["usuario_id"], row["foto_anterior"]))

        return {"vencidas": len(rows), "eliminadas": purged}

    # --- correo --------------------------------------------------------------------------------------------------------
    def request_email_change(self, user: dict, uid: str, new_email: str, taken) -> dict:
        """Deja constancia del cambio pedido. Solo se aplica cuando Firebase entrega, para el MISMO uid, un token con ese correo ya verificado."""

        from app.services.auth_service import normalize_email

        if not settings.profile_email_change_enabled:
            raise HTTPException(status_code=404, detail="El cambio de correo no está habilitado.")

        if user.get("is_super_admin"):
            raise HTTPException(status_code=403, detail="El correo de un SUPER_ADMIN se cambia en la configuración del servicio.")

        email = normalize_email(new_email)

        if email is None or len(email) > 254 or email == user["email"]:
            raise HTTPException(status_code=400, detail="Escribe un correo nuevo válido.")

        if not is_email_domain_allowed(email) or email in settings.super_admin_emails_list or taken(email):
            raise HTTPException(status_code=400, detail="Ese correo no puede usarse.")

        try:
            self.repo.upsert(user["usuario_id"], {
                "cambio_correo_uid": uid(), "cambio_correo_nuevo": email, "cambio_correo_expira": (utc_now() + EMAIL_CHANGE_WINDOW).isoformat(),
            })
        except NotFound:
            raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

        return {"email": email}

    def apply_email_change(self, uid: str, email: str) -> bool:
        """Se llama cuando un token verificado trae un correo no registrado. True si habia un cambio vigente y se aplico."""

        if not settings.profile_email_change_enabled:
            return False

        try:
            pending = self.repo.pending_email_change(uid, email)
        except NotFound:
            return False

        expires = _parse_time(pending.get("cambio_correo_expira")) if pending else None

        if expires is None or expires <= utc_now():
            return False

        # Con una eliminacion pendiente el correo no cambia: la solicitud se resuelve sobre la persona tal como se pidio.
        if self.repo.get(pending["usuario_id"], ("borrado_solicitado_por",)).get("borrado_solicitado_por"):
            return False

        self.repo.update_user_email(pending["usuario_id"], email)
        invalidate_user_access()                    # la sesion con el correo anterior deja de servir ya, no al vencer la cache
        self.repo.upsert(pending["usuario_id"], {"cambio_correo_uid": None, "cambio_correo_nuevo": None, "cambio_correo_expira": None})
        self._audit({"usuario_id": pending["usuario_id"], "email": email}, pending["usuario_id"], ["email"])

        return True

    # --- preferencias y datos de administracion ------------------------------------------------------------------------
    def set_last_organization(self, user: dict, organization_id: str | None) -> dict:
        """El acceso a la organizacion lo comprueba la ruta antes de llamar aqui."""

        try:
            self.repo.upsert(user["usuario_id"], {"ultima_organizacion_id": organization_id or None})
        except NotFound:
            return {"available": False}                   # es una preferencia: nunca interrumpe la navegacion

        return {"available": True}

    def username_taken(self, username: str, usuario_id: str | None = None) -> bool:
        try:
            owner = self.repo.username_owner(username)
        except NotFound:
            return False

        return owner is not None and owner != usuario_id

    def assign_username(self, usuario_id: str, username: str | None) -> None:
        try:
            if username is None:
                self.repo.upsert(usuario_id, {"nombre_usuario": None})
            elif not self.repo.claim_username(usuario_id, username):
                raise HTTPException(status_code=409, detail=MSG_USERNAME_TAKEN)
        except NotFound:
            raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

    def email_owner_of_username(self, username: str, email_of) -> str | None:
        try:
            owner = self.repo.username_owner(username)
        except NotFound:
            return None

        return email_of(owner) if owner else None

    def register(self, usuario_id: str, values: dict) -> bool:
        """Datos que un administrador registra al dar de alta. False si no se pudieron guardar (el alta sigue siendo valida)."""

        try:
            self.repo.upsert(usuario_id, values)
        except Exception:
            logger.warning("usuario_perfil: no se pudieron guardar los datos del alta", exc_info=True)

            return False

        return True

    def deletion_pending(self, usuario_id: str) -> bool:
        try:
            return bool(self.repo.get(usuario_id, ("borrado_solicitado_por",)).get("borrado_solicitado_por"))
        except NotFound:
            return False                                  # sin tabla de perfiles no puede haber solicitudes

    def change_email(self, usuario_id: str, email: str) -> None:
        """Cambio hecho por un SUPER_ADMIN: sustituye tambien cualquier cambio que la persona tuviera pendiente."""

        self.repo.update_user_email(usuario_id, email)
        invalidate_user_access()                          # la sesion con el correo anterior deja de servir ya

        try:
            self.repo.upsert(usuario_id, {"cambio_correo_uid": None, "cambio_correo_nuevo": None, "cambio_correo_expira": None})
        except NotFound:
            pass

    def registered_name(self, usuario_id: str) -> str | None:
        try:
            return self.repo.get(usuario_id, ("nombre",)).get("nombre")
        except Exception:
            return None                                   # nunca bloquea el inicio de sesion

    def registered_summaries(self, usuario_ids: list[str]) -> dict[str, dict]:
        """{usuario_id: {nombre, nombre_usuario, puesto_id, puesto}} para la lista de administracion; vacio si no hay perfil."""

        try:
            rows = self.repo.summaries(usuario_ids)
        except Exception:
            return {}

        names = self.titles.names()

        return {usuario_id: {**row, "puesto": names.get(row.get("puesto_id"))} for usuario_id, row in rows.items()}


def _digits(value: str | None) -> str:
    return "".join(char for char in str(value or "") if char.isdigit())


user_profile_service = UserProfileService()

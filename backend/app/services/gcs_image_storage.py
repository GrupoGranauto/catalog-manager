"""A-34 (preparado, NO conectado a las rutas): almacenamiento privado de fotografias en Google Cloud Storage.

Hoy las fotos viven en `/public_html/Fotos` por FTPS (A-05, A-30). Este modulo es la implementacion de GCS de las tres operaciones que la aplicacion
usa de verdad: subir (`put`), consultar existencia (`stat`) y mandar a la papelera de A-28 (`move_to_trash`). No hay URL publica ni endpoint de
descarga: la app no muestra fotos (CSP `img-src 'self' blob:`); si algun dia hace falta, sera un GET autenticado por el backend (ver
docs/fotografias-privadas-gcs.md).

Usa la API JSON de GCS con google-auth (ADC / identidad de runtime, nunca llaves JSON) y sin la libreria google-cloud-storage: no se agrega
ninguna dependencia nueva. Principios:

- Nombres de objeto OPACOS y derivados en el servidor: `active/<organizacion>/<catalogo>/<registro>/<campo><ext>` y
  `trash/<organizacion>/<catalogo>/<cleanup_id><ext>`; ninguna parte sale del cliente y ninguna lleva datos personales (el nombre legacy del archivo
  sigue siendo solo el valor logico guardado en el registro). Como el nombre no depende del dato de negocio, ya no hace falta renombrar.
- Precondiciones de generacion en TODA escritura: crear = `ifGenerationMatch=0` (nunca pisa); reemplazar = la generacion actual; copiar a la
  papelera = `ifSourceGenerationMatch` + destino `ifGenerationMatch=0`; borrar el origen = `ifGenerationMatch=<generacion copiada>`. Un reintento
  jamas borra un objeto nuevo que reaparecio con el mismo nombre.
- Mover = copiar (rewrite) + borrar origen, idempotente ante fallos parciales: si el destino ya existe con el mismo contenido (tamano + crc32c) se
  continua con el borrado; si el origen ya no existe y el destino si, es COMPLETED; si no existe ninguno, MISSING.
- El tipo de contenido sale de la extension validada (A-07), no del cliente; `Cache-Control: private, no-store`.
- Falla cerrada: sin bucket/entorno validos no se construye; no hay respaldo a FTPS ni a URL publica.
- Nunca se registran URLs, nombres de objeto, cuerpos ni respuestas del servicio.
"""

import json
import logging
import re
import threading
import uuid
from typing import Literal
from urllib.parse import quote

import requests
from google.auth import exceptions as google_exceptions
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import settings as app_settings
from app.environments import Environment
from app.utils import perf

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"
OBJECTS_URL = "https://storage.googleapis.com/storage/v1/b/{bucket}/o"
UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"

CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MAX_OBJECT_BYTES = 5 * 1024 * 1024                    # igual que image_service.MAX_FILE_SIZE (A-07)
CACHE_CONTROL = "private, no-store"
MAX_REWRITE_CALLS = 5

_COMPONENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BUCKET = re.compile(r"catalog-manager-[a-z0-9][a-z0-9_-]{0,40}[a-z0-9]")

COMPLETED = "COMPLETED"
MISSING = "MISSING"


class StorageError(Exception):
    """Fallo del almacenamiento (el mensaje nunca incluye nombres de objeto, URLs ni respuestas)."""


class ObjectConflict(StorageError):
    """Una precondicion de generacion fallo: el objeto cambio o ya existe. No se sobrescribe ni se borra."""


class ImageStorageSettings(BaseSettings):
    """IMAGE_STORAGE_BACKEND=ftps (por defecto, comportamiento actual) | gcs. Un valor distinto impide arrancar."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    image_storage_backend: Literal["ftps", "gcs"] = "ftps"
    image_storage_bucket: str | None = None
    image_storage_timeout_seconds: float = Field(10.0, gt=0, le=60)

    def validate_for(self, environment) -> None:
        """Falla cerrada: con `gcs` hace falta un bucket de Catalog Manager y DEV/TEST nunca usan el de produccion."""

        if self.image_storage_backend != "gcs":
            return

        bucket = self.image_storage_bucket or ""

        if not _BUCKET.fullmatch(bucket):
            raise StorageError("IMAGE_STORAGE_BUCKET no es un bucket valido de Catalog Manager.")

        non_production = bucket.endswith(("-dev", "-test"))
        production = Environment.parse(environment) is Environment.PRODUCTION

        if production and non_production:
            raise StorageError("Produccion no puede usar un bucket de dev/test.")

        if not production and not non_production:
            raise StorageError("Fuera de produccion solo se admiten buckets terminados en -dev o -test.")


def _component(value: str, label: str) -> str:
    if not isinstance(value, str) or not _COMPONENT.fullmatch(value):
        raise StorageError(f"{label} no valido.")

    return value


def _extension(extension: str) -> str:
    extension = (extension or "").lower()

    if extension not in CONTENT_TYPES:
        raise StorageError("Extension de imagen no permitida.")

    return extension


def active_key(organization_id: str, catalog_id: str, record_id: str, field: str, extension: str) -> str:
    """Objeto activo de la imagen de un registro. Todos los componentes salen del servidor (catalogo y registro reales)."""

    return "/".join((
        "active", _component(organization_id, "organizacion"), _component(catalog_id, "catalogo"),
        _component(record_id, "registro"), _component(field, "campo") + _extension(extension),
    ))


def trash_key(organization_id: str, catalog_id: str, cleanup_id: str, extension: str) -> str:
    """Papelera PRIVADA de la misma organizacion/catalogo (A-28), con el identificador de la limpieza durable."""

    return "/".join((
        "trash", _component(organization_id, "organizacion"), _component(catalog_id, "catalogo"),
        _component(cleanup_id, "limpieza") + _extension(extension),
    ))


class GcsImageStorage:
    def __init__(self, bucket: str, session_factory=None, timeout: float = 10.0):
        if not _BUCKET.fullmatch(bucket or ""):
            raise StorageError("Bucket no valido.")

        self.bucket = bucket
        self.timeout = timeout
        self._session_factory = session_factory or self._default_session
        self._session = None
        self._lock = threading.Lock()

    @staticmethod
    def _default_session():
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        credentials, _ = google.auth.default(scopes=[SCOPE])

        return AuthorizedSession(credentials)

    def _http(self):
        with self._lock:
            if self._session is None:
                self._session = self._session_factory()

            return self._session

    def _request(self, method: str, url: str, **kwargs):
        try:
            with perf.span(perf.CAT_STORAGE, f"gcs_{method.lower()}", backend="gcs"):
                return self._http().request(method, url, timeout=self.timeout, **kwargs)
        except (google_exceptions.GoogleAuthError, requests.RequestException, OSError) as error:
            logger.error("Almacenamiento de imagenes: fallo de red o credenciales (%s)", type(error).__name__)
            raise StorageError("No se pudo acceder al almacenamiento.")

    def _object_url(self, key: str) -> str:
        return OBJECTS_URL.format(bucket=self.bucket) + "/" + quote(key, safe="")

    @staticmethod
    def _failed(response) -> StorageError:
        logger.error("Almacenamiento de imagenes: respuesta %s", response.status_code)

        return StorageError("No se pudo completar la operacion de almacenamiento.")

    # --- operaciones ---------------------------------------------------------------------------------------

    def stat(self, key: str) -> dict | None:
        """Metadatos minimos (generation, size, crc32c) o None si no existe."""

        response = self._request("GET", self._object_url(key), params={"fields": "generation,size,crc32c"})

        if response.status_code == 404:
            return None

        if response.status_code != 200:
            raise self._failed(response)

        data = response.json()

        return {"generation": int(data["generation"]), "size": int(data["size"]), "crc32c": data.get("crc32c")}

    def put(self, key: str, data: bytes, extension: str, replace_generation: int | None = None) -> int:
        """Sube la imagen YA validada y recodificada por A-07. Crear no pisa (generation 0); reemplazar exige la generacion actual."""

        content_type = CONTENT_TYPES[_extension(extension)]

        if not isinstance(data, (bytes, bytearray)) or not data or len(data) > MAX_OBJECT_BYTES:
            raise StorageError("Imagen vacia o demasiado grande.")

        boundary = uuid.uuid4().hex
        metadata = json.dumps({"name": key, "contentType": content_type, "cacheControl": CACHE_CONTROL})
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n"
            f"--{boundary}\r\nContent-Type: {content_type}\r\n\r\n"
        ).encode() + bytes(data) + f"\r\n--{boundary}--".encode()

        response = self._request(
            "POST", UPLOAD_URL.format(bucket=self.bucket),
            params={"uploadType": "multipart", "ifGenerationMatch": str(replace_generation or 0), "fields": "generation"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"}, data=body,
        )

        if response.status_code == 412:
            raise ObjectConflict("El objeto ya existe o cambio.")

        if response.status_code != 200:
            raise self._failed(response)

        return int(response.json()["generation"])

    def move_to_trash(self, source_key: str, destination_key: str) -> str:
        """active -> trash sin perder el objeto ante fallos parciales. Devuelve COMPLETED o MISSING; ObjectConflict si el destino contiene OTRA cosa."""

        source = self.stat(source_key)
        destination = self.stat(destination_key)

        if source is None:
            return COMPLETED if destination is not None else MISSING

        if destination is None:
            self._rewrite(source_key, destination_key, source["generation"])
            destination = self.stat(destination_key)

            if destination is None:
                raise StorageError("La copia a la papelera no se pudo verificar.")

        if (destination["size"], destination["crc32c"]) != (source["size"], source["crc32c"]):
            # El destino existe pero no es una copia de este origen: no se borra nada.
            raise ObjectConflict("La papelera contiene un objeto distinto.")

        # Solo se borra la generacion exacta que se copio y verifico.
        response = self._request("DELETE", self._object_url(source_key), params={"ifGenerationMatch": str(source["generation"])})

        if response.status_code in (200, 204, 404):
            return COMPLETED

        if response.status_code == 412:
            raise ObjectConflict("El origen cambio despues de copiarse.")

        raise self._failed(response)

    def _rewrite(self, source_key: str, destination_key: str, source_generation: int) -> None:
        url = (
            self._object_url(source_key) + "/rewriteTo/b/" + self.bucket + "/o/" + quote(destination_key, safe="")
        )
        params = {"ifSourceGenerationMatch": str(source_generation), "ifGenerationMatch": "0"}

        for _ in range(MAX_REWRITE_CALLS):
            response = self._request("POST", url, params=params, json={})

            if response.status_code == 412:
                raise ObjectConflict("El origen cambio o el destino ya existe.")

            if response.status_code != 200:
                raise self._failed(response)

            body = response.json()

            if body.get("done"):
                return

            params = {**params, "rewriteToken": body.get("rewriteToken", "")}

        raise StorageError("La copia a la papelera no termino.")


def build_from_settings(settings: ImageStorageSettings | None = None) -> GcsImageStorage:
    """Unico constructor para produccion: valida la configuracion del entorno y NO tiene respaldo (si falla, se rechaza)."""

    config = settings or ImageStorageSettings()
    if config.image_storage_backend != "gcs":
        raise StorageError("El almacenamiento GCS no esta activado.")

    config.validate_for(app_settings.environment)

    return GcsImageStorage(config.image_storage_bucket, timeout=config.image_storage_timeout_seconds)

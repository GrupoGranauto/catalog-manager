"""A-15: limite de frecuencia (rate limiting) de la API.

Complementa a A-09 (que acota el COSTO de cada consulta) limitando la FRECUENCIA con que un
usuario puede ejecutar operaciones caras. Es un limitador EN MEMORIA, POR INSTANCIA: cada proceso
de Cloud Run lleva sus propios contadores (ver docs/rate-limiting.md). No hay Redis ni otra
infraestructura.

Piezas:

* `SlidingWindowLimiter`: ventana deslizante exacta ("N peticiones en T segundos"), con reloj
  monotonico inyectable, un lock con seccion critica minima y memoria acotada (purga de expirados y
  tope de claves con descarte de las menos usadas).
* `Category` + `POLICY_TABLE`: cada ruta (por su PLANTILLA, p. ej. `/catalogs/{catalog_id}/export`,
  nunca por la URL con ids ni por la query) pertenece a una categoria con su propio limite. Una ruta
  no listada cae en READ (GET/HEAD) o WRITE (el resto).
* `check_user_rate_limit` (dependencia `enforce_rate_limit` en rate_limited.py): cuenta por
  `usuario_id` (identidad ya verificada por A-02) + categoria. Un 429 sale ANTES de ejecutar el trabajo de la ruta (BigQuery, FTP, Pillow,
  parseo de archivos).
* Mitigacion previa a la autenticacion (ver `guard_auth_failures`): los fallos de autenticacion se
  cuentan por IP y, agotado su cubo, los tokens que no estan en cache dejan de validarse
  (criptografia/BigQuery) y reciben 429.
"""

import hashlib
import ipaddress
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from enum import Enum

from fastapi import HTTPException, Request
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import settings
from app.utils.ops_events import OpsEvent, Severity, emit

logger = logging.getLogger(__name__)

MSG_TOO_MANY_REQUESTS = "Demasiadas solicitudes. Intenta nuevamente en unos segundos."

MAX_REQUESTS = 10_000
MAX_WINDOW_SECONDS = 86_400


class Category(str, Enum):
    READ = "READ"                      # lecturas ligeras y metadatos
    EXPENSIVE_READ = "EXPENSIVE_READ"  # listado/busqueda/filtros de registros (BigQuery)
    WRITE = "WRITE"                    # altas, cambios y bajas
    DDL = "DDL"                        # crear tablas
    EXPORT = "EXPORT"                  # exportar registros
    IMPORT = "IMPORT"                  # preview e importacion de archivos
    UPLOAD = "UPLOAD"                  # subir imagenes (Pillow + FTP)
    IMAGE_CHECK = "IMAGE_CHECK"        # comprobar una imagen en el FTP (una por fila de la tabla)
    ADMIN = "ADMIN"                    # rutas solo SUPER_ADMIN (roles, auditoria, organizaciones)
    AUTH_FAILURES = "AUTH_FAILURES"    # fallos de autenticacion, por IP (previo al usuario)


class RateLimitSettings(BaseSettings):
    """Limites configurables por variable de entorno (o .env). Se validan al arrancar: un valor no
    numerico, <= 0 o absurdamente alto IMPIDE arrancar; nunca queda "sin limite" por un error."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Solo desarrollo/pruebas: en produccion `false` impide arrancar.
    rate_limit_enabled: bool = True

    # Saltos de proxy de confianza para leer la IP del cliente en X-Forwarded-For (0 = ignorarlo).
    rate_limit_trusted_proxy_hops: int = Field(0, ge=0, le=5)

    # Tope de cubos en memoria (cada uno guarda como maximo N marcas de tiempo).
    rate_limit_max_keys: int = Field(10_000, ge=100, le=1_000_000)

    # (peticiones, ventana en segundos) por categoria.
    rate_limit_read_requests: int = Field(120, ge=1, le=MAX_REQUESTS)
    rate_limit_read_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_expensive_read_requests: int = Field(90, ge=1, le=MAX_REQUESTS)
    rate_limit_expensive_read_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_write_requests: int = Field(60, ge=1, le=MAX_REQUESTS)
    rate_limit_write_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_ddl_requests: int = Field(10, ge=1, le=MAX_REQUESTS)
    rate_limit_ddl_window_seconds: int = Field(600, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_export_requests: int = Field(6, ge=1, le=MAX_REQUESTS)
    rate_limit_export_window_seconds: int = Field(300, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_import_requests: int = Field(10, ge=1, le=MAX_REQUESTS)
    rate_limit_import_window_seconds: int = Field(600, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_upload_requests: int = Field(30, ge=1, le=MAX_REQUESTS)
    rate_limit_upload_window_seconds: int = Field(300, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_image_check_requests: int = Field(300, ge=1, le=MAX_REQUESTS)
    rate_limit_image_check_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_admin_requests: int = Field(30, ge=1, le=MAX_REQUESTS)
    rate_limit_admin_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)
    rate_limit_auth_failures_requests: int = Field(60, ge=1, le=MAX_REQUESTS)
    rate_limit_auth_failures_window_seconds: int = Field(60, ge=1, le=MAX_WINDOW_SECONDS)

    @model_validator(mode="after")
    def enabled_in_production(self):
        if not self.rate_limit_enabled and settings.is_production:
            raise ValueError("RATE_LIMIT_ENABLED=false no esta permitido en produccion")

        return self

    def policy(self, category: Category) -> "Policy":
        name = category.value.lower()

        return Policy(
            requests=getattr(self, f"rate_limit_{name}_requests"),
            window=float(getattr(self, f"rate_limit_{name}_window_seconds")),
        )


@dataclass(frozen=True)
class Policy:
    requests: int
    window: float


limits = RateLimitSettings()

if settings.is_production and limits.rate_limit_trusted_proxy_hops == 0:
    # Detras de Cloud Run el socket es del proxy de Google: sin este valor todos los clientes compartirian
    # la IP del proxy en el cubo previo a la autenticacion. Verificar al desplegar (docs/rate-limiting.md).
    logger.warning(
        "RATE_LIMIT_TRUSTED_PROXY_HOPS=0 en produccion: el cubo de fallos de autenticacion usara la IP del "
        "socket (la del proxy). Configurar los saltos de proxy reales."
    )


# --- Tabla de politicas: (metodo, plantilla de ruta) -> categoria ----------------------------------
# La plantilla es la de FastAPI (con prefijo de router), asi que `{catalog_id}` o `{registro_id}`
# distintos caen en el MISMO cubo. Lo no listado cae en READ (GET/HEAD) o WRITE (resto).
POLICY_TABLE: dict[tuple[str, str], Category] = {
    # Listado, busqueda y filtros: 1-2 consultas a BigQuery por peticion.
    ("GET", "/catalogs/{catalog_id}/records"): Category.EXPENSIVE_READ,
    ("GET", "/catalogs/{catalog_id}/records/distinct"): Category.EXPENSIVE_READ,
    # CAT-LOOKUP etapa 3: cada pagina del selector es una consulta sobre el catalogo origen.
    ("GET", "/catalogs/{catalog_id}/fields/{campo_id}/reference-options"): Category.EXPENSIVE_READ,
    # Analisis y estadisticas: agregaciones sobre la auditoria (1-4 consultas por peticion).
    ("GET", "/organizations/{organization_id}/analytics"): Category.EXPENSIVE_READ,
    ("GET", "/dashboard/overview"): Category.EXPENSIVE_READ,
    # Exportar.
    ("GET", "/catalogs/{catalog_id}/export"): Category.EXPORT,
    # Importaciones (parseo de CSV/XLSX + escrituras): preview e importacion comparten cubo.
    ("POST", "/catalogs/preview-file"): Category.IMPORT,
    ("POST", "/catalogs/import-file"): Category.IMPORT,
    ("POST", "/catalogs/{catalog_id}/import-records"): Category.IMPORT,
    ("POST", "/catalogs/{catalog_id}/import-preview"): Category.IMPORT,
    # Plantilla de importacion: genera un XLSX.
    ("GET", "/catalogs/{catalog_id}/import-template"): Category.EXPORT,
    # DDL.
    ("POST", "/catalogs/{catalog_id}/create-table"): Category.DDL,
    # Imagenes.
    ("POST", "/images/catalogs/{catalog_id}/records/{registro_id}"): Category.UPLOAD,
    ("GET", "/images/catalogs/{catalog_id}/records/{registro_id}/exists"): Category.IMAGE_CHECK,
    ("GET", "/images/catalogs/{catalog_id}/records/{registro_id}"): Category.IMAGE_CHECK,
    ("POST", "/catalogs/{catalog_id}/records/with-image"): Category.UPLOAD,
    ("PUT", "/organizations/{organization_id}/logo"): Category.UPLOAD,
    ("PUT", "/me/photo"): Category.UPLOAD,
    # Solo SUPER_ADMIN.
    ("GET", "/admin/deletion-requests"): Category.ADMIN,
    ("POST", "/admin/image-cleanup/retry"): Category.ADMIN,
    ("GET", "/admin/user-deletion-requests"): Category.ADMIN,
    ("POST", "/admin/user-deletion-requests/{usuario_id}/approve"): Category.ADMIN,
    ("POST", "/admin/user-deletion-requests/{usuario_id}/reject"): Category.ADMIN,
    ("POST", "/organizations"): Category.ADMIN,
    ("PUT", "/organizations/{organization_id}"): Category.ADMIN,
    ("GET", "/users/organizations/{organization_id}/roles"): Category.ADMIN,
    ("POST", "/users/organizations/{organization_id}/roles"): Category.ADMIN,
    ("GET", "/users/organizations/{organization_id}/audit"): Category.ADMIN,
    ("DELETE", "/users/roles/{usuario_organizacion_id}"): Category.ADMIN,
    ("POST", "/catalogs/{catalog_id}/approve-deletion"): Category.ADMIN,
    ("DELETE", "/catalogs/{catalog_id}/deletion-request"): Category.ADMIN,
}


def categorize(method: str, template: str | None) -> Category:
    method = method.upper()
    found = POLICY_TABLE.get((method, template or ""))

    if found is not None:
        return found

    return Category.READ if method in ("GET", "HEAD") else Category.WRITE


# --- Limitador ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: float = 0.0
    first_rejection: bool = False   # primer rechazo desde la ultima vez que se permitio (para loguear una vez)


class _Bucket:
    __slots__ = ("hits", "window", "rejected")

    def __init__(self, window: float):
        self.hits: deque[float] = deque()
        self.window = window
        self.rejected = False


class SlidingWindowLimiter:
    """Ventana deslizante exacta: como mucho `limit` peticiones en cualquier intervalo de `window`
    segundos. Seguro bajo hilos y asincronia (el lock no envuelve ningun `await` ni E/S)."""

    PURGE_EVERY_N_NEW_KEYS = 256

    def __init__(self, clock=time.monotonic, max_keys: int = 10_000):
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._warned: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()
        self._new_keys = 0

    def hit(self, key: str, limit: int, window: float) -> Decision:
        now = self._clock()

        with self._lock:
            bucket = self._buckets.get(key)

            if bucket is None:
                self._new_keys += 1

                if self._new_keys % self.PURGE_EVERY_N_NEW_KEYS == 0 or len(self._buckets) >= self._max_keys:
                    self._purge(now)

                while len(self._buckets) >= self._max_keys:
                    self._buckets.popitem(last=False)     # el menos usado

                bucket = self._buckets[key] = _Bucket(window)
            else:
                self._buckets.move_to_end(key)
                bucket.window = window

            cutoff = now - window

            while bucket.hits and bucket.hits[0] <= cutoff:
                bucket.hits.popleft()

            if len(bucket.hits) < limit:
                bucket.hits.append(now)
                bucket.rejected = False

                return Decision(True)

            first = not bucket.rejected
            bucket.rejected = True

            return Decision(False, retry_after=bucket.hits[0] + window - now, first_rejection=first)

    def record(self, key: str, window: float) -> None:
        """Registra un evento sin comprobar limite (cubo de fallos de autenticacion)."""

        now = self._clock()

        with self._lock:
            bucket = self._buckets.get(key)

            if bucket is None:
                self._new_keys += 1

                if len(self._buckets) >= self._max_keys:
                    self._purge(now)

                while len(self._buckets) >= self._max_keys:
                    self._buckets.popitem(last=False)

                bucket = self._buckets[key] = _Bucket(window)
            else:
                self._buckets.move_to_end(key)

            bucket.hits.append(now)

            # Un cubo de eventos no crece sin limite: se recorta a lo que cabe en la ventana.
            cutoff = now - window

            while bucket.hits and bucket.hits[0] <= cutoff:
                bucket.hits.popleft()

            while len(bucket.hits) > MAX_REQUESTS:
                bucket.hits.popleft()

    def count(self, key: str, window: float) -> tuple[int, float]:
        """(eventos dentro de la ventana, segundos hasta que el mas antiguo salga de ella)."""

        now = self._clock()

        with self._lock:
            bucket = self._buckets.get(key)

            if bucket is None:
                return 0, 0.0

            cutoff = now - window

            while bucket.hits and bucket.hits[0] <= cutoff:
                bucket.hits.popleft()

            if not bucket.hits:
                return 0, 0.0

            return len(bucket.hits), bucket.hits[0] + window - now

    def warn_once(self, key: str, window: float) -> bool:
        """True como maximo una vez por `window` segundos para `key` (para loguear un abuso sin que el
        propio abuso inunde el log). Memoria acotada por el mismo tope de claves."""

        now = self._clock()

        with self._lock:
            last = self._warned.get(key)

            if last is not None and now - last < window:
                return False

            self._warned[key] = now
            self._warned.move_to_end(key)

            while len(self._warned) > self._max_keys:
                self._warned.popitem(last=False)

            return True

    def _purge(self, now: float) -> None:
        """Quita los cubos cuya ultima marca ya salio de su ventana. Con el lock tomado."""

        expired = [k for k, b in self._buckets.items() if not b.hits or b.hits[-1] + b.window <= now]

        for key in expired:
            del self._buckets[key]

    def purge(self) -> None:
        with self._lock:
            self._purge(self._clock())

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._warned.clear()

    def __len__(self) -> int:
        return len(self._buckets)


rate_limiter = SlidingWindowLimiter(max_keys=limits.rate_limit_max_keys)


# --- Excepcion 429 ------------------------------------------------------------------------------


class TooManyRequests(HTTPException):
    """429 generico: sin identidad, IP, cubo, contador ni algoritmo. Retry-After en segundos."""

    def __init__(self, retry_after: float):
        seconds = max(1, int(retry_after) + (0 if retry_after == int(retry_after) else 1))

        super().__init__(
            status_code=429,
            detail=MSG_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(seconds)},
        )


def _pseudonym(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]


# --- IP del cliente -----------------------------------------------------------------------------


def client_ip(request: Request, hops: int | None = None) -> str:
    """IP del cliente para los cubos previos a la autenticacion.

    Por defecto (0 saltos de confianza) se usa solo la IP del socket y X-Forwarded-For se IGNORA: un
    cliente no puede cambiar su IP enviando esa cabecera. Detras de un proxy de confianza (Cloud Run)
    se configura RATE_LIMIT_TRUSTED_PROXY_HOPS=N y se toma el N-esimo valor CONTANDO DESDE LA
    DERECHA: cada proxy de confianza agrega la IP de quien se le conecto al final de la lista, asi que
    lo que el cliente haya escrito queda a la izquierda y no se usa. Si la cabecera trae menos
    valores de los esperados, o uno invalido, se vuelve a la IP del socket."""

    peer = request.client.host if request.client else "unknown"
    hops = limits.rate_limit_trusted_proxy_hops if hops is None else hops

    if hops <= 0:
        return peer

    values = [v.strip() for v in request.headers.get("x-forwarded-for", "").split(",") if v.strip()]

    if len(values) < hops:
        return peer

    candidate = values[-hops]

    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


# --- Mitigacion previa a la autenticacion -------------------------------------------------------


def guard_auth_failures(ip: str, token_is_cached: bool) -> None:
    """Se llama ANTES de validar un token. Si esta IP ya acumulo demasiados fallos de autenticacion
    y este token no esta en cache (validarlo costaria criptografia y, si es valido pero no
    registrado, una consulta a BigQuery), responde 429 sin validarlo. Los tokens ya validados (cache de
    60 s) siguen pasando: una IP compartida (NAT) solo pierde la revalidacion mientras dura el abuso."""

    if not limits.rate_limit_enabled or token_is_cached:
        return

    policy = limits.policy(Category.AUTH_FAILURES)
    count, retry_after = rate_limiter.count(f"{Category.AUTH_FAILURES.value}:{ip}", policy.window)

    if count >= policy.requests:
        if rate_limiter.warn_once(f"{Category.AUTH_FAILURES.value}:{ip}", policy.window):
            _log_rejection(Category.AUTH_FAILURES, f"ip:{ip}", "auth")

        raise TooManyRequests(retry_after)


def record_auth_failure(ip: str) -> None:
    if limits.rate_limit_enabled:
        rate_limiter.record(
            f"{Category.AUTH_FAILURES.value}:{ip}", limits.policy(Category.AUTH_FAILURES).window
        )


# --- Dependencia de FastAPI ---------------------------------------------------------------------


def _log_rejection(category: Category, identity: str, route: str) -> None:
    # Una vez por rechazo "nuevo" (no por cada 429 del mismo cubo) y a nivel WARNING: un ataque no
    # puede inundar el log. Identidad pseudonimizada (nunca token, correo ni IP en claro).
    logger.warning(
        "Limite de frecuencia alcanzado: categoria=%s ruta=%s id=%s",
        category.value,
        route,
        _pseudonym(identity),
    )

    # A-24: evento agregable (una vez por rechazo nuevo); sin identidad, ni siquiera pseudonimizada.
    emit(OpsEvent.RATE_LIMITED, Severity.WARNING, category=category.value, route=route, status_code=429)


def check_user_rate_limit(request: Request, current_user: dict) -> None:
    """Cuenta la peticion contra el cubo `categoria:usuario_id` y responde 429 si se agoto.
    `current_user` ya viene verificado por get_current_user (A-02): la identidad es `usuario_id`,
    un UUID interno; nada del cuerpo, la query ni las cabeceras entra en la clave. La dependencia
    que la invoca vive en app/utils/rate_limited.py (evita un import circular con auth)."""

    if not limits.rate_limit_enabled:
        return

    route = request.scope.get("route")
    template = getattr(route, "path", None)
    category = categorize(request.method, template)
    policy = limits.policy(category)
    identity = str(current_user.get("usuario_id") or "unknown")

    decision = rate_limiter.hit(f"{category.value}:{identity}", policy.requests, policy.window)

    if not decision.allowed:
        if decision.first_rejection:
            _log_rejection(category, identity, template or "?")

        raise TooManyRequests(decision.retry_after)

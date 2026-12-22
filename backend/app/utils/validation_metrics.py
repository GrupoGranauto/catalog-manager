"""DASH-02: conteo AGREGADO de los errores 400 ordinarios (decision del Owner, 16-12-2026).

Solo cuenta por ventana de tiempo y por (plantilla de ruta, metodo, codigo estable, catalogo, organizacion).
Nunca guarda valores capturados, cuerpos, query strings, mensajes ni datos de la persona; no hay auditoria por
error. 401 y 403 no entran: siguen con sus controles de seguridad (A-16 / A-17). El destino es el logger
estructurado `app.ops` que ya existe (sin tabla nueva ni consumo de BigQuery).

El volcado es perezoso: al terminar una peticion cuando la ventana ya vencio, y al apagar el servicio. No hay hilo.
El conteo vive en el proceso: con varias instancias, cada una emite el suyo (se suman al consultar).
"""

import threading
import time

from app.utils.ops_events import OpsEvent, Severity, emit, resource_id

WINDOW_SECONDS = 60
# Tope de combinaciones por ventana; lo que sobra se cuenta junto, sin ruta ni ids.
MAX_KEYS = 500
NO_CODE = "SIN_CODIGO"
OVERFLOW_CODE = "OTROS"

_lock = threading.Lock()
_counts: dict[tuple, int] = {}
_window_start: float | None = None


def _key(scope: dict, detail) -> tuple:
    """Solo identificadores: la PLANTILLA de la ruta (nunca la URL), el codigo estable (nunca el mensaje) y los ids."""

    params = scope.get("path_params") or {}
    code = detail.get("code") if isinstance(detail, dict) else None

    return (
        getattr(scope.get("route"), "path", None),
        scope.get("method"),
        code if isinstance(code, str) else NO_CODE,
        resource_id(params.get("catalog_id")),
        resource_id(params.get("organization_id")),
    )


def record(scope: dict, detail=None) -> None:
    """Suma un 400. Nunca lanza: la metrica no puede cambiar la respuesta."""

    global _window_start

    try:
        key = _key(scope, detail)

        with _lock:
            if _window_start is None:
                _window_start = time.monotonic()

            if key not in _counts and len(_counts) >= MAX_KEYS:
                key = (None, None, OVERFLOW_CODE, None, None)

            _counts[key] = _counts.get(key, 0) + 1
    except Exception:
        pass


def flush(*, force: bool = False) -> None:
    """Emite una linea por combinacion si la ventana vencio (o si `force`). Nunca lanza."""

    global _window_start

    try:
        with _lock:
            if _window_start is None:
                return

            elapsed = time.monotonic() - _window_start

            if not force and elapsed < WINDOW_SECONDS:
                return

            pending = list(_counts.items())
            _counts.clear()
            _window_start = None

        for (route, method, code, catalog_id, organization_id), count in pending:
            emit(
                OpsEvent.VALIDATION_REJECTED, Severity.INFO,
                request_id="",  # el agregado no pertenece a la peticion que dispara el volcado
                route=route, method=method, status_code=400, error_code=code,
                catalog_id=catalog_id, organization_id=organization_id,
                count=count, window_seconds=int(elapsed),
            )
    except Exception:
        pass

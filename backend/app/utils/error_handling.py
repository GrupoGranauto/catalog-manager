"""A-10: errores inesperados sin detalles internos + identificador por peticion.

Dos middlewares ASGI y la configuracion de logs:

* RequestIdMiddleware (el MAS EXTERNO): genera un UUID v4 por peticion, lo deja en un
  contextvar (los logs lo incluyen, tambien los de rutas sincronas que corren en el pool de
  hilos) y lo devuelve en la cabecera X-Request-ID de TODAS las respuestas, incluidas las de
  error, los 401/413 y las de preflight CORS. Nunca se reutiliza un identificador que mande el
  cliente: asi no se puede falsificar ni inyectar texto en los logs.
* UnhandledErrorMiddleware: convierte cualquier Exception no controlada en un 500 generico
  (JSON), con el traceback SOLO en el log. Va por DENTRO de CORSMiddleware a proposito: un
  `@app.exception_handler(Exception)` lo ejecuta ServerErrorMiddleware, que esta por fuera de
  CORS, y esa respuesta saldria sin cabeceras CORS (el navegador la bloquearia). Las
  HTTPException, los errores de validacion y los handlers por dominio los resuelve Starlette
  mas abajo y NO llegan aqui: conservan su codigo, mensaje y cabeceras.

Se atrapa `Exception`, nunca BaseException (CancelledError, KeyboardInterrupt y SystemExit
siguen su curso).
"""

import contextvars
import json
import logging
import uuid

from google.api_core import exceptions as google_exceptions
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from app.utils.access_log import install_access_log_filter
from app.utils.ops_events import emit_error

MSG_INTERNAL_ERROR = "Ocurrió un error interno"
MSG_SERVICE_UNAVAILABLE = "Servicio temporalmente no disponible"

REQUEST_ID_HEADER = "X-Request-ID"
LOG_FORMAT = "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"

logger = logging.getLogger(__name__)

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def current_request_id() -> str:
    return _request_id.get()


def _install_record_factory() -> None:
    """Todo LogRecord lleva `request_id` (el de la peticion en curso, o '-')."""

    previous = logging.getLogRecordFactory()

    if getattr(previous, "_adds_request_id", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.request_id = _request_id.get()
        return record

    factory._adds_request_id = True
    logging.setLogRecordFactory(factory)


def configure_logging() -> None:
    """Formato con request_id para los logs de la aplicacion (namespace `app`). Idempotente.
    Los logs salen por stderr (Cloud Run los recoge). No registra cuerpos ni cabeceras."""

    _install_record_factory()
    install_access_log_filter()

    app_logger = logging.getLogger("app")

    if any(getattr(h, "_a10", False) for h in app_logger.handlers):
        return

    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler._a10 = True
    app_logger.addHandler(handler)

    if app_logger.level == logging.NOTSET:
        app_logger.setLevel(logging.INFO)


def _error_response(status: int, detail: str, request_id: str, extra_headers=()) -> tuple[list, bytes]:
    body = json.dumps({"detail": detail, "request_id": request_id}, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (REQUEST_ID_HEADER.lower().encode(), request_id.encode()),
        *extra_headers,
    ]

    return headers, body


def log_unhandled(scope, error: BaseException) -> None:
    """Un solo registro por error: nivel ERROR, metodo, ruta (sin query string: puede llevar
    datos de clientes), tipo de excepcion y traceback. Sin cabeceras ni cuerpo."""

    scope["unhandled_error_logged"] = True    # el handler de respaldo no lo registra otra vez

    logger.error(
        "Error no controlado en %s %s (%s)",
        scope.get("method", "-"),
        scope.get("path", "-"),
        type(error).__name__,
        exc_info=error,
    )

    # A-24: evento alertable (solo el nombre de la clase, nunca el mensaje ni la URL con ids).
    emit_error(
        error,
        route=getattr(scope.get("route"), "path", None),
        method=scope.get("method"),
        request_id=scope.get("request_id"),
    )


class RequestIdMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        scope["request_id"] = request_id
        token = _request_id.set(request_id)

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                header = REQUEST_ID_HEADER.lower().encode()
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != header]
                headers.append((header, request_id.encode()))
                message = {**message, "headers": headers}

            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            _request_id.reset(token)


class UnhandledErrorMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def tracking_send(message):
            nonlocal started

            if message["type"] == "http.response.start":
                started = True

            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except ClientDisconnect:
            # El cliente corto la conexion a mitad de peticion: no es un error del servidor.
            logger.info("Cliente desconectado en %s %s", scope.get("method", "-"), scope.get("path", "-"))
            return
        except Exception as error:
            log_unhandled(scope, error)

            if started:
                raise  # ya se envio parte de la respuesta: no se puede reemplazar

            request_id = scope.get("request_id", "-")

            if isinstance(error, google_exceptions.ServiceUnavailable):
                # Google respondio 503: indisponibilidad externa clara (no se clasifica nada mas).
                status, detail = 503, MSG_SERVICE_UNAVAILABLE
            else:
                status, detail = 500, MSG_INTERNAL_ERROR

            headers, body = _error_response(status, detail, request_id)

            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})


async def unhandled_exception_handler(request, error: Exception):
    """Red de seguridad para lo que escape de los middlewares (p. ej. un fallo en CORS):
    mismo formato generico. Lo ejecuta ServerErrorMiddleware, que vuelve a lanzar el error."""

    scope = request.scope
    request_id = scope.get("request_id", "-")

    if not scope.get("unhandled_error_logged"):
        log_unhandled(scope, error)

    return JSONResponse(
        status_code=500,
        content={"detail": MSG_INTERNAL_ERROR, "request_id": request_id},
        headers={REQUEST_ID_HEADER: request_id},
    )

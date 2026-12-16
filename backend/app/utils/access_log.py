"""SEC-HARDENING-LOGS: el access log de Uvicorn registra la RUTA, no el query string.

Uvicorn escribe una linea por peticion en el logger `uvicorn.access` con la URL completa tal como llego
(`GET /catalogs/{id}/records?search=<texto del usuario> HTTP/1.1 200`). Los parametros de consulta son texto libre
(busquedas, filtros, correos) y no deben quedar persistidos en los logs. Regla: **ruta si, query string no**. No se usa
una lista de parametros "sensibles" (aparecen parametros nuevos): se corta TODO lo que sigue al primer `?`.

* Es un filtro del logger, no un reemplazo del sistema de logging: el access log sigue activo, con el mismo formato
  (`INFO: <cliente> - "METODO /ruta HTTP/x.y" <estado> <frase>`), el mismo logger y el mismo handler de Uvicorn.
* El registro de Uvicorn llega con `args = (cliente, metodo, ruta_con_query, version_http, estado)`. La ruta que
  Uvicorn pone ahi ya viene con el `?` de la query y con la RUTA escapada (un `?` literal de la ruta seria `%3F`), asi
  que cortar en el primer `?` nunca recorta la ruta.
* Si una version futura de Uvicorn cambiara la forma de los argumentos, el filtro NO deja pasar la query: formatea
  el mensaje y recorta cualquier `?...` (falla del lado seguro).
* El fragmento (`#...`) no llega al servidor. Cabeceras y cuerpos no forman parte de esta linea.
* Costo por peticion: una busqueda de un caracter y, solo si hay query, un recorte de cadena.

`request_timing` (app.perf) usa la plantilla de la ruta (`/catalogs/{catalog_id}/records`) y `log_unhandled` solo la
ruta: no registran query strings y no se tocan.
"""

import logging
import re

ACCESS_LOGGER_NAME = "uvicorn.access"

# Posicion de la ruta en los argumentos del registro de Uvicorn: (cliente, metodo, RUTA, version_http, estado).
_PATH_INDEX = 2
_ARGS_LENGTH = 5

_QUERY_TAIL = re.compile(r"\?\S*")
# E2: la clave de idempotencia viaja como ultimo segmento de la consulta de estado y tampoco se registra.
_OPERATION_KEY = re.compile(r"(/(?:record|image)-operations/)[^/\s?\"]+")


def _redact_key(text: str) -> str:
    return _OPERATION_KEY.sub(r"\1<clave>", text)


class QueryStringRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args

        if isinstance(args, tuple) and len(args) == _ARGS_LENGTH and isinstance(args[_PATH_INDEX], str):
            path = args[_PATH_INDEX]
            cut = path.find("?")

            safe = _redact_key(path if cut == -1 else path[:cut])

            if safe != path:
                record.args = (*args[:_PATH_INDEX], safe, *args[_PATH_INDEX + 1 :])

            return True

        # Forma inesperada: no se puede garantizar que la query no este en otro argumento. Se formatea y se recorta.
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)

        if "?" in message or "-operations/" in message:
            record.msg = _redact_key(_QUERY_TAIL.sub("", message))
            record.args = None

        return True


def install_access_log_filter() -> None:
    """Idempotente. El filtro va en el logger `uvicorn.access`, que Uvicorn configura ANTES de importar la aplicacion."""

    access_logger = logging.getLogger(ACCESS_LOGGER_NAME)

    if any(isinstance(existing, QueryStringRedactionFilter) for existing in access_logger.filters):
        return

    access_logger.addFilter(QueryStringRedactionFilter())

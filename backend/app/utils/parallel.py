"""PERF-3: ejecucion en paralelo ACOTADA de lecturas independientes de BigQuery dentro de UNA peticion.

Las lecturas de un endpoint se hacian en serie aunque no dependieran entre si; cada una cuesta un viaje de red (~0.3-0.5 s). Este modulo solo permite lanzar a la vez lecturas que ya eran
independientes. No cambia que se lee ni en que orden se EVALUAN los errores:

- `gather(fns)`: ejecuta todas y devuelve sus resultados EN ORDEN; si alguna falla, relanza la excepcion de la PRIMERA (en orden) que fallo, igual que la ejecucion en serie.
- `submit(fn)` -> `Deferred`: lectura ESPECULATIVA. `get()` devuelve el valor o relanza la excepcion original; si nunca se llama a `get()`, resultado y excepcion se DESCARTAN (la
  ejecucion en serie nunca habria hecho esa lectura, asi que un error suyo no puede cambiar la respuesta).

Reglas de seguridad del diseno:
- Con `PERF_PARALLEL_READS=false` todo se ejecuta en el hilo de la peticion, en orden y de forma perezosa: el comportamiento es exactamente el de antes (una especulativa solo corre si se pide su `get()`).
- Reservado para lecturas (el cliente de BigQuery ya se comparte entre los hilos de las peticiones). Nunca para escrituras, scripts ni transacciones.
- El contexto de la peticion (`contextvars`: medicion PERF-1) viaja al hilo, y los acumuladores de medicion ya son seguros entre hilos; `bigquery_ms` es la UNION de los intervalos (no la suma).
- Pool acotado (MAX_WORKERS) y compartido: ninguna tarea del pool lanza a su vez otras tareas del pool (sin bloqueos por agotamiento). Cada lectura conserva los reintentos y tiempos limite de su cliente; no se anade espera adicional.
"""

import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from app.config import settings

MAX_WORKERS = 16

_executor = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="perf3-read")


def parallel_enabled() -> bool:
    return bool(settings.perf_parallel_reads)


class Deferred:
    """Resultado diferido de una lectura. `get()` es idempotente y relanza la excepcion original en cada llamada."""

    def __init__(self, fn: Callable[..., Any], args: tuple, kwargs: dict, future=None):
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._future = future
        self._lock = threading.Lock()
        self._done = False
        self._value = None
        self._error: BaseException | None = None

    def wait(self) -> None:
        """Espera a que una lectura YA lanzada termine, sin propagar su resultado ni su error. Una lectura especulativa que escribe en la cache de metadatos no debe sobrevivir a su
        peticion (podria guardar un valor viejo despues de una invalidacion): quien la lanza llama a `wait()` en un `finally`. Si no se lanzo en el pool (diferida), no hace nada."""

        if self._future is not None and not self._done:
            try:
                self._future.result()
            except BaseException:  # noqa: BLE001 - el error de una lectura descartada no cambia la respuesta
                pass

    def ready(self) -> bool:
        """`get()` no tendria que esperar a otro hilo: ya termino, o es diferida y se ejecutara en el actual."""

        return self._done or self._future is None or self._future.done()

    def get(self):
        if not self._done:
            with self._lock:
                if not self._done:
                    try:
                        if self._future is not None:
                            self._value = self._future.result()
                        else:
                            self._value = self._fn(*self._args, **self._kwargs)
                    except BaseException as error:  # noqa: BLE001 - se relanza tal cual en get()
                        self._error = error

                    self._done = True

        if self._error is not None:
            raise self._error

        return self._value


def submit(fn: Callable[..., Any], *args, executor: ThreadPoolExecutor | None = None, **kwargs) -> Deferred:
    """Lanza `fn` en paralelo (si esta habilitado) o la deja diferida hasta `get()`. `executor`: pool propio de quien llama, para esperas que no son de BigQuery."""

    if not parallel_enabled():
        return Deferred(fn, args, kwargs)

    context = contextvars.copy_context()

    try:
        future = (executor or _executor).submit(context.run, fn, *args, **kwargs)
    except RuntimeError:          # pool cerrado (apagado del proceso): se degrada a diferido
        return Deferred(fn, args, kwargs)

    return Deferred(fn, args, kwargs, future)


def gather(*fns: Callable[[], Any]) -> list:
    """Ejecuta lecturas INDEPENDIENTES a la vez y devuelve sus resultados en orden. La primera se ejecuta en el hilo actual; las demas en el pool.

    Con el paralelismo apagado (o una sola lectura) se ejecutan en orden y la primera excepcion detiene el resto, igual que antes."""

    if not fns:
        return []

    if len(fns) == 1 or not parallel_enabled():
        return [fn() for fn in fns]

    deferred = [submit(fn) for fn in fns[1:]]
    results: list = []
    first_error: BaseException | None = None

    try:
        results.append(fns[0]())
    except BaseException as error:  # noqa: BLE001
        first_error = error

    for item in deferred:
        try:
            value = item.get()
        except BaseException as error:  # noqa: BLE001
            if first_error is None:
                first_error = error

            continue

        results.append(value)

    if first_error is not None:
        raise first_error

    return results

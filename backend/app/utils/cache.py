"""Cache en memoria con vencimiento corto.

Cada consulta a BigQuery tarda ~0.7-1 s, y cada peticion repetia la
identificacion del usuario (2 consultas) y la lectura de metadatos. Este cache
evita repetir esas lecturas durante unos segundos.

- Es por proceso: con varias instancias, cada una tiene el suyo (la
  informacion puede estar desactualizada como maximo el TTL).
- Cualquier escritura de metadatos lo vacia (ver `invalidates_metadata`).
- Los datos de los registros NO se cachean.
"""

import copy
import functools
import threading
import time
from typing import Any, Callable

from app.utils import perf


class TTLCache:

    def __init__(self, default_ttl: float, max_entries: int = 2000):
        self.default_ttl = default_ttl
        self.max_entries = max_entries
        self._data: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self.generation = 0          # sube con cada `clear()` (invalidacion)

    def get(self, key: Any) -> tuple[bool, Any]:
        now = time.monotonic()

        with self._lock:
            entry = self._data.get(key)

            if entry is None:
                return False, None

            expires_at, value = entry

            if expires_at <= now:
                del self._data[key]
                return False, None

            return True, value

    def set(self, key: Any, value: Any, ttl: float | None = None) -> None:
        with self._lock:
            self._put(key, value, ttl)

    def _put(self, key: Any, value: Any, ttl: float | None) -> None:
        lifetime = self.default_ttl if ttl is None else ttl

        if lifetime <= 0:
            return

        if len(self._data) >= self.max_entries:
            now = time.monotonic()
            self._data = {
                k: v for k, v in self._data.items() if v[0] > now
            }

            # Si sigue lleno, se descarta lo mas antiguo.
            while len(self._data) >= self.max_entries:
                self._data.pop(next(iter(self._data)))

        self._data[key] = (time.monotonic() + lifetime, value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.generation += 1

    def set_if_current(self, key: Any, value: Any, generation: int, ttl: float | None = None) -> bool:
        """Guarda solo si no hubo `clear()` desde que se leyo `generation` (comprobacion y escritura atomicas): un calculo que empezo antes de una invalidacion no vuelve a poner datos viejos."""

        with self._lock:
            if self.generation != generation:
                return False

            self._put(key, value, ttl)

        return True


# Identificacion del usuario (usuario + roles) por token verificado.
user_cache = TTLCache(default_ttl=60)

# Metadatos de organizaciones, catalogos y campos.
metadata_cache = TTLCache(default_ttl=30)


def invalidate_user_access(*_identity: str) -> None:
    """Descarta la identidad resuelta (usuario, roles y catalogos autorizados) para que el siguiente request la recalcule.

    La cache esta indexada por el hash del token, no por usuario, asi que no se puede apuntar a una sola persona: se vacia entera
    (es barata: una consulta por usuario cada vez). `_identity` (usuario_id o correo) queda para cuando exista una cache selectiva.
    Es local a la instancia: con varias replicas, las demas conservarian la identidad hasta el TTL (60 s). Railway corre con 1 replica.
    """

    user_cache.clear()


def invalidates_users(func: Callable) -> Callable:
    """Marca un metodo que cambia usuarios, roles o catalogos autorizados (o el estado de un catalogo): vacia el cache de
    identificacion para que el cambio de permisos se aplique de inmediato."""

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        invalidate_user_access()

        try:
            return func(self, *args, **kwargs)
        finally:
            invalidate_user_access()

    return wrapper


def cached_metadata(func: Callable) -> Callable:
    """Cachea una lectura de metadatos. Devuelve copias para que quien la
    reciba pueda modificar el resultado sin afectar al cache. Las excepciones
    no se cachean."""

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        key = (func.__qualname__, args, tuple(sorted(kwargs.items())))

        hit, value = metadata_cache.get(key)
        perf.cache_event("metadata", hit)

        if hit:
            return copy.deepcopy(value)

        result = func(self, *args, **kwargs)
        metadata_cache.set(key, copy.deepcopy(result))

        return result

    return wrapper


def invalidates_metadata(func: Callable) -> Callable:
    """Marca un metodo que escribe metadatos: vacia el cache antes y despues,
    de modo que lecturas posteriores (incluso dentro de la misma peticion,
    como en la importacion desde archivo) vean el cambio."""

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        metadata_cache.clear()

        try:
            return func(self, *args, **kwargs)
        finally:
            metadata_cache.clear()

    return wrapper

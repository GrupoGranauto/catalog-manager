"""PERF-1: instrumentacion de latencia por peticion (solo medicion; no cambia comportamiento).

Un `RequestTiming` vive en un contextvar durante la peticion. Las rutas sincronas corren en el threadpool de anyio, que copia el
contexto, asi que todas comparten el mismo objeto. Los puntos instrumentados (BigQuery, auth, almacenamiento, caches) solo
anotan intervalos con `time.perf_counter()`; no hacen I/O ni consultas extra.

Categorias de tiempo: "auth" (incluye las consultas de BigQuery que haga), "bigquery", "storage". El tiempo de cada categoria es
la UNION de sus intervalos (no la suma), y `app_ms` = total - union(auth, bigquery, storage).

Nunca se registran tokens, cookies, secretos, SQL completo, valores de parametros ni ids de registros.
"""

from __future__ import annotations

import contextvars
import hashlib
import re
import threading
import time
from contextlib import contextmanager

CAT_AUTH = "auth"
CAT_BIGQUERY = "bigquery"
CAT_STORAGE = "storage"

MAX_OPERATIONS = 200

_current: contextvars.ContextVar["RequestTiming | None"] = contextvars.ContextVar("perf_request_timing", default=None)

_STRING_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_SPACE_RE = re.compile(r"\s+")


def _union_ms(intervals: list[tuple[float, float]]) -> float:
    total = 0.0
    current_start = current_end = None

    for start, end in sorted(intervals):
        if current_end is None or start > current_end:
            if current_end is not None:
                total += current_end - current_start

            current_start, current_end = start, end
        elif end > current_end:
            current_end = end

    if current_end is not None:
        total += current_end - current_start

    return total * 1000.0


def sql_digest(sql: str, parameters=None) -> tuple[str, str]:
    """(forma, exacta): hashes cortos. `forma` ignora literales; `exacta` incluye el valor de los parametros. El SQL no se guarda."""

    shape_text = _SPACE_RE.sub(" ", _NUMBER_RE.sub("?", _STRING_RE.sub("?", sql))).strip().lower()
    shape = hashlib.sha1(shape_text.encode("utf-8")).hexdigest()[:10]

    try:
        values = "|".join(f"{getattr(p, 'name', '')}={getattr(p, 'value', '')!r}" for p in (parameters or []))
    except Exception:
        values = ""

    exact = hashlib.sha1((_SPACE_RE.sub(" ", sql).strip() + "#" + values).encode("utf-8")).hexdigest()[:10]

    return shape, exact


class RequestTiming:

    def __init__(self):
        self.started = time.perf_counter()
        self._lock = threading.Lock()
        self.intervals: dict[str, list[tuple[float, float]]] = {CAT_AUTH: [], CAT_BIGQUERY: [], CAT_STORAGE: []}
        self.operations: list[dict] = []
        self.exact_counts: dict[str, int] = {}
        self.cache = {"user_hit": 0, "user_miss": 0, "metadata_hit": 0, "metadata_miss": 0}
        self.bq_queries = 0
        self.bq_bytes_processed = 0
        self.bq_cache_hits = 0
        self.bq_errors = 0
        self.storage_calls = 0
        self.dropped_operations = 0

    # --- registro ---------------------------------------------------------------------------------------

    def add_interval(self, category: str, start: float, end: float) -> None:
        with self._lock:
            self.intervals[category].append((start, end))

    def add_operation(self, entry: dict) -> None:
        with self._lock:
            if len(self.operations) >= MAX_OPERATIONS:
                self.dropped_operations += 1
                return

            self.operations.append(entry)

    def count_exact(self, exact: str) -> None:
        with self._lock:
            self.exact_counts[exact] = self.exact_counts.get(exact, 0) + 1

    def bump(self, key: str, amount: int = 1) -> None:
        with self._lock:
            if key in self.cache:
                self.cache[key] += amount
            else:
                setattr(self, key, getattr(self, key) + amount)

    # --- resumen ----------------------------------------------------------------------------------------

    def summary(self, total_ms: float) -> dict:
        with self._lock:
            auth_ms = _union_ms(self.intervals[CAT_AUTH])
            bq_ms = _union_ms(self.intervals[CAT_BIGQUERY])
            storage_ms = _union_ms(self.intervals[CAT_STORAGE])
            everything = [i for items in self.intervals.values() for i in items]
            instrumented_ms = _union_ms(everything)
            repeated = sum(count - 1 for count in self.exact_counts.values() if count > 1)

            return {
                "duration_ms": round(total_ms, 1),
                "auth_ms": round(auth_ms, 1),
                "bigquery_ms": round(bq_ms, 1),
                "storage_ms": round(storage_ms, 1),
                "app_ms": round(max(total_ms - instrumented_ms, 0.0), 1),
                "bigquery_queries": self.bq_queries,
                "bigquery_repeated_queries": repeated,
                "bigquery_cache_hits": self.bq_cache_hits,
                "bigquery_bytes_processed": self.bq_bytes_processed,
                "bigquery_errors": self.bq_errors,
                "storage_calls": self.storage_calls,
                "cache": dict(self.cache),
                "operations": [dict(op) for op in self.operations],
                "operations_dropped": self.dropped_operations,
            }


def current() -> RequestTiming | None:
    return _current.get()


def begin() -> tuple[RequestTiming, contextvars.Token]:
    timing = RequestTiming()

    return timing, _current.set(timing)


def end(token: contextvars.Token) -> None:
    _current.reset(token)


# --- puntos de anotacion (no-op fuera de una peticion) ----------------------------------------------------


@contextmanager
def span(category: str, name: str, **extra):
    """Mide un tramo de la peticion actual. Fuera de una peticion (scripts, pruebas) no hace nada."""

    timing = _current.get()

    if timing is None:
        yield
        return

    start = time.perf_counter()
    ok = True

    try:
        yield
    except BaseException:
        ok = False
        raise
    finally:
        end_time = time.perf_counter()
        timing.add_interval(category, start, end_time)

        if category == CAT_STORAGE:
            timing.bump("storage_calls")

        timing.add_operation({
            "category": category,
            "name": name,
            "duration_ms": round((end_time - start) * 1000.0, 1),
            "ok": ok,
            **extra,
        })


def cache_event(cache_name: str, hit: bool) -> None:
    timing = _current.get()

    if timing is not None:
        timing.bump(f"{cache_name}_{'hit' if hit else 'miss'}")


def server_timing_header(summary: dict) -> str:
    """Server-Timing seguro: solo nombres fijos y milisegundos. Sin SQL, datasets, ids ni secretos."""

    parts = [
        f"total;dur={summary['duration_ms']}",
        f"auth;dur={summary['auth_ms']}",
        f"bq;dur={summary['bigquery_ms']}",
        f"storage;dur={summary['storage_ms']}",
        f"app;dur={summary['app_ms']}",
        f'bqn;desc="{summary["bigquery_queries"]}"',
    ]

    return ", ".join(parts)

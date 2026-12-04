"""PHASE-4A / E2: auditoria RECUPERABLE de las altas con clave. Sin tablas ni columnas nuevas: la FILA del registro es la fuente de verdad.

Solo se registra un CREATE_RECORD si hay evidencia: la fila existe, su `registro_id` lleva el comprobante de las altas con clave de ESE catalogo (`is_keyed_registro_id`: la version 5 del UUID sola
no basta) y tiene autor (`creado_por`). El alta en linea, el cierre, la conciliacion y el borrado usan la MISMA identidad de evento (`audit_service.keyed_dedupe`), es decir el mismo `job_id`
determinista, asi que no pueden escribirlo dos veces a la vez; y antes de escribir se mira si ya consta, lo que cubre el caso en que el historial de jobs haya caducado.

Tres usos:
  * `assure_before_delete` / `assure_before_drop`: no se borra FISICAMENTE un registro creado con clave sin evidencia positiva de su CREATE_RECORD;
  * `reconcile_once`: conciliacion acotada (ventana, eventos por corrida, tiempo y bytes por consulta), sin valores de los registros;
  * `ReconcileScheduler`: corre `reconcile_once` cada hora SOLO con AUDIT_RECONCILE=hourly (por defecto off).

No cubre: filas borradas o tablas eliminadas FUERA de la app antes de conciliar, ni catalogos cuya metadata ya se elimino conservando la tabla.
"""

import hashlib
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from google.api_core.exceptions import Conflict
from google.cloud import bigquery

from app.config import settings
from app.services import catalog_vigencia
from app.services.audit_service import AuditAction, audit_service
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_AUDIT_RECONCILE, build_job_config, limits
from app.services.record_idempotency import HORIZON_MS, is_keyed_registro_id

logger = logging.getLogger("app.audit_reconcile")

INTERVAL_SECONDS = 60 * 60
FIRST_RUN_DELAY_SECONDS = 5 * 60           # un proceso que se reinicia a menudo tambien llega a conciliar
GRACE_SECONDS = 5 * 60                     # el alta en linea tiene tiempo de registrar su propio evento
WINDOW_SECONDS = HORIZON_MS // 1000        # el mismo horizonte de recuperacion de las claves (150 dias)
MAX_EVENTS_PER_RUN = 100
MAX_EVENTS_PER_DROP = 500
MAX_RUN_SECONDS = 300.0
ID_CHUNK = 5_000
CLAIM_PREFIX = "cm_rec_v1"
CLAIM_SQL = "SELECT 'cm_reconcile' AS cm_reconcile"
CLAIM_MAX_BYTES = 10 * 1024 * 1024

# Posicion de la version en el texto de un UUID: prefiltro barato; quien decide es el comprobante.
KEYED_PREFILTER = "SUBSTR(registro_id, 15, 1) = '5'"

MSG_AUDIT_NOT_ASSURED = "No se elimino nada: todavia no podemos asegurar la auditoria de un registro. Intentalo mas tarde."

_monotonic = time.monotonic
_utcnow = lambda: datetime.now(timezone.utc)  # noqa: E731


class AuditNotAssured(HTTPException):
    def __init__(self):
        super().__init__(status_code=503, detail={"code": "RECORD_AUDIT_NOT_ASSURED", "message": MSG_AUDIT_NOT_ASSURED, "retryable": True})


def _created_set(items: list[dict]) -> set[tuple[str, str]]:
    ids = [item["registro_id"] for item in items]
    found: set[tuple[str, str]] = set()

    for start in range(0, len(ids), ID_CHUNK):
        found |= audit_service.created_records(ids[start:start + ID_CHUNK])

    return found


def _key_of(item: dict) -> tuple[str, str]:
    return item["catalog_id"], item["registro_id"]


def _write_event(item: dict, via: str) -> bool:
    created_at = item.get("created_at")

    return audit_service.event_once(
        audit_service.keyed_dedupe(item["catalog_id"], item["registro_id"]),
        {"usuario_id": item["created_by"]},                 # el autor sale de la FILA, que lo recibio del usuario autenticado del alta
        AuditAction.CREATE_RECORD,
        organization_id=item["organization_id"],
        catalog_id=item["catalog_id"],
        record_id=item["registro_id"],
        metadata={"idempotent_via": via, "record_created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else None},
    )


def _ensure(missing: list[dict], via: str, deadline: float | None = None) -> set[tuple[str, str]]:
    """Escribe los eventos que faltan y devuelve SOLO los que despues constan (un job en curso todavia no cuenta)."""

    attempted = []

    for item in missing:
        if deadline is not None and _monotonic() >= deadline:
            break

        if item.get("created_by") and _write_event(item, via):
            attempted.append(item)

    return _created_set(attempted) if attempted else set()


def _item(catalog: dict, row) -> dict:
    values = dict(row.items())

    return {
        "catalog_id": str(catalog["catalogo_id"]),
        "organization_id": catalog.get("organizacion_id"),
        "registro_id": str(values["registro_id"]),
        "created_by": values.get("creado_por"),
        "created_at": values.get("fecha_creacion"),
    }


def _spent(*sources) -> int | None:
    """Bytes de una lectura SI la biblioteca los informa (facturados del job; si no, procesados). None = no medible: nunca se inventa una cifra."""

    for name in ("total_bytes_billed", "total_bytes_processed"):
        for source in sources:
            value = getattr(source, name, None)             # un job de un solo viaje no expone atributos: AttributeError -> None

            if isinstance(value, int) and not isinstance(value, bool):
                return value

    return None


def _scan(catalog: dict, query: str, parameters: list, max_bytes: int | None = None) -> tuple[list, int | None]:
    """(filas, bytes medidos o None). `max_bytes` fija el tope de ESA consulta (por omision, el de la operacion)."""

    config = build_job_config(OP_AUDIT_RECONCILE, query_parameters=parameters, catalog_id=catalog["catalogo_id"], max_bytes=max_bytes)
    job = bigquery_service.client.query(query, job_config=config)
    result = job.result()
    rows = list(result)

    return rows, _spent(job, result)


def _keyed_rows(catalog: dict, query: str, parameters: list) -> list[dict]:
    rows, _ = _scan(catalog, query, parameters)
    items = [_item(catalog, row) for row in rows]

    return [item for item in items if is_keyed_registro_id(item["catalog_id"], item["registro_id"])]


# --- Borrado fisico -------------------------------------------------------------------------------


def assure_before_delete(catalog: dict, table_ref: str, registro_id: str) -> None:
    """Justo antes del DELETE de un registro. Un registro sin comprobante no cuesta ninguna consulta. Si no hay evidencia positiva del evento, no se borra."""

    catalog_id = str(catalog["catalogo_id"])

    if not is_keyed_registro_id(catalog_id, registro_id):
        return

    try:
        if (catalog_id, registro_id) in audit_service.created_records([registro_id]):
            return

        rows = _keyed_rows(
            catalog, f"SELECT registro_id, creado_por, fecha_creacion FROM `{table_ref}` WHERE registro_id = @registro_id LIMIT 1",
            [bigquery.ScalarQueryParameter("registro_id", "STRING", registro_id)],
        )

        if rows and (catalog_id, registro_id) in _ensure(rows[:1], "delete"):
            return
    except Exception as error:  # noqa: BLE001 - ante cualquier duda no se borra
        logger.error("audit_assurance_failed phase=record error=%s", type(error).__name__)
        raise AuditNotAssured() from None

    if not rows:                                            # no se ve la fila: no se emite el DELETE (podria estar escribiendose)
        raise HTTPException(status_code=404, detail="Registro no encontrado")

    logger.error("audit_assurance_failed phase=record")
    raise AuditNotAssured()


def assure_before_drop(catalog: dict, table_ref: str, bq_table, on_keyed=None) -> None:
    """Justo antes de eliminar la tabla fisica: TODOS sus registros creados con clave (sin limite de antiguedad) deben tener su evento. Como mucho MAX_EVENTS_PER_DROP por intento; lo escrito
    se conserva y el siguiente intento continua.

    Costo (F1): una SONDA que lee solo `registro_id` (el marcador solo vive ahi), con el presupuesto de lecturas de columna completa (`bq_count_max_bytes`, 1 GiB por omision). Solo si la sonda
    encuentra registros con marcador verificable se lee autor y fecha (UNA segunda lectura, con el presupuesto que quede de ese mismo tope). No depende del modo ni de la identidad: que off o la
    ausencia de identidad no prueban que no existan registros con clave. No se omite ninguna tabla por sus metadatos (`num_rows` puede ir atrasado). Cualquier error, tope excedido o duda: 503 y
    la solicitud queda como estaba; jamas se purga sin comprobar.

    LIMITACION PREEXISTENTE (no resuelta): un job de alta lanzado antes de desactivar el catalogo y aun en curso puede escribir entre la sonda y el DROP, como cualquier alta clasica."""

    columns = {getattr(field, "name", None) for field in (getattr(bq_table, "schema", None) or [])}

    if catalog_vigencia.is_historic(catalog) or "registro_id" not in columns:
        return

    selected = ", ".join(name for name in ("registro_id", "creado_por", "fecha_creacion") if name in columns)
    catalog_id = str(catalog["catalogo_id"])
    budget = limits.bq_count_max_bytes

    try:
        probe, probe_bytes = _scan(catalog, f"SELECT registro_id FROM `{table_ref}` WHERE {KEYED_PREFILTER}", [], budget)

        if not any(is_keyed_registro_id(catalog_id, str(row["registro_id"])) for row in probe):
            logger.info("audit_assurance_cost phase=table probe_bytes=%s detail_bytes=0 keyed=0", "unmeasured" if probe_bytes is None else probe_bytes)
            return

        if on_keyed is not None:
            on_keyed()

        remaining = budget - (probe_bytes or 0)

        if remaining <= 0:                                  # la sonda ya consumio el tope: no se lee mas y no se purga
            raise RuntimeError("presupuesto de la comprobacion agotado")

        rows, detail_bytes = _scan(catalog, f"SELECT {selected} FROM `{table_ref}` WHERE {KEYED_PREFILTER}", [], remaining)
        items = [item for item in (_item(catalog, row) for row in rows) if is_keyed_registro_id(item["catalog_id"], item["registro_id"])]
        logger.info(
            "audit_assurance_cost phase=table probe_bytes=%s detail_bytes=%s keyed=%s",
            "unmeasured" if probe_bytes is None else probe_bytes, "unmeasured" if detail_bytes is None else detail_bytes, len(items),
        )

        if not items:
            return

        known = _created_set(items)
        missing = [item for item in items if _key_of(item) not in known]
        ensured = _ensure(missing[:MAX_EVENTS_PER_DROP], "delete") if missing else set()
    except Exception as error:  # noqa: BLE001 - ante cualquier duda no se borra
        logger.error("audit_assurance_failed phase=table error=%s", type(error).__name__)
        raise AuditNotAssured() from None

    if len(ensured) < len(missing):
        logger.error("audit_assurance_failed phase=table pending=%s", len(missing) - len(ensured))
        raise AuditNotAssured()


# --- Conciliacion ---------------------------------------------------------------------------------


def reconcile_enabled() -> bool:
    return str(getattr(settings, "audit_reconcile", "off") or "").strip().lower() == "hourly"


def _claim_turn(now: datetime) -> bool:
    """UNA corrida por hora entre todas las instancias: gana quien crea el job de turno (id determinista). Si no se puede saber, no se corre."""

    scope = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}|{now.strftime('%Y-%m-%dT%H')}"
    job_id = f"{CLAIM_PREFIX}_{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:40]}_a1"

    try:
        config = build_job_config(OP_AUDIT_RECONCILE, max_bytes=CLAIM_MAX_BYTES)
        config.use_query_cache = False
        bigquery_service.client.query(
            CLAIM_SQL, job_config=config, job_id=job_id, location=audit_service._control_location(), project=settings.google_cloud_project, job_retry=None,
        ).result(job_retry=None)

        return True
    except Conflict:
        return False
    except Exception as error:  # noqa: BLE001
        logger.warning("audit_reconcile_claim_failed error=%s", type(error).__name__)

        return False


def _catalogs() -> list[dict]:
    """Todos los catalogos que conservan metadata (tambien los inactivos: sus filas siguen ahi)."""

    config = build_job_config(OP_AUDIT_RECONCILE)
    rows = bigquery_service.client.query(f"SELECT * FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`", job_config=config).result()

    return [dict(row.items()) for row in rows]


def reconcile_once(*, dry_run: bool = False, claim: bool = True) -> dict:
    """Una corrida. Devuelve SOLO conteos. Idempotente y segura en paralelo (el evento de cada registro tiene un unico job_id). `dry_run` cuenta y no escribe."""

    from app.services.catalog_service import catalog_service          # catalog_service usa este modulo al borrar

    report = {"status": "done", "catalogs": 0, "skipped_catalogs": 0, "errors": 0, "keyed": 0, "missing": 0, "ensured": 0, "without_author": 0, "pending": 0}
    now = _utcnow()
    deadline = _monotonic() + MAX_RUN_SECONDS

    if claim and not _claim_turn(now):
        report["status"] = "not_my_turn"
        return report

    window = [
        bigquery.ScalarQueryParameter("desde", "TIMESTAMP", now - timedelta(seconds=WINDOW_SECONDS)),
        bigquery.ScalarQueryParameter("hasta", "TIMESTAMP", now - timedelta(seconds=GRACE_SECONDS)),
    ]
    items: list[dict] = []

    for catalog in _catalogs():
        if catalog_vigencia.is_historic(catalog):
            continue

        try:
            table_ref = catalog_service._table_ref(catalog)
            bq_table = catalog_service._fetch_table(table_ref)

            if bq_table is None or not catalog_service._is_managed(bq_table, catalog):
                report["skipped_catalogs"] += 1
                continue

            items += _keyed_rows(
                catalog,
                f"SELECT registro_id, creado_por, fecha_creacion FROM `{table_ref}` WHERE {KEYED_PREFILTER} AND fecha_creacion >= @desde AND fecha_creacion <= @hasta",
                window,
            )
            report["catalogs"] += 1
        except Exception as error:  # noqa: BLE001 - una tabla que falla no bloquea las demas
            report["errors"] += 1
            logger.error("audit_reconcile_catalog_failed error=%s", type(error).__name__)

    report["keyed"] = len(items)

    if items:
        known = _created_set(items)                         # DESPUES de leer las filas: menos falsos faltantes
        missing = [item for item in items if _key_of(item) not in known]
        report["missing"] = len(missing)
        report["without_author"] = sum(1 for item in missing if not item["created_by"])
        writable = sorted((item for item in missing if item["created_by"]), key=lambda item: str(item["created_at"]))        # lo mas antiguo, antes de salir de la ventana

        if writable and not dry_run:
            report["ensured"] = len(_ensure(writable[:MAX_EVENTS_PER_RUN], "reconcile", deadline))

        report["pending"] = len(missing) - report["ensured"]

    logger.info("audit_reconcile %s", " ".join(f"{name}={value}" for name, value in report.items()))

    return report


class ReconcileScheduler:
    """Hilo propio: la primera corrida a los pocos minutos y despues cada hora. Un fallo no detiene el ciclo."""

    def __init__(self, run=reconcile_once, stop: threading.Event | None = None):
        self._run = run
        self._stop = stop or threading.Event()
        self.thread: threading.Thread | None = None

    def loop(self) -> None:
        delay = FIRST_RUN_DELAY_SECONDS

        while not self._stop.wait(delay):
            delay = INTERVAL_SECONDS

            try:
                self._run()
            except Exception as error:  # noqa: BLE001
                logger.error("audit_reconcile_run_failed error=%s", type(error).__name__)

    def start(self) -> bool:
        """Solo con AUDIT_RECONCILE=hourly."""

        if not reconcile_enabled() or self.thread is not None:
            return False

        self.thread = threading.Thread(target=self.loop, name="audit-reconcile", daemon=True)
        self.thread.start()

        return True

    def stop(self) -> None:
        self._stop.set()

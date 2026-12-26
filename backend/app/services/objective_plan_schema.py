"""CAT-OBJETIVOS (RF-14): sentencias de las tablas y vistas de los planes. SOLO TEXTO: este modulo no ejecuta nada ni importa el cliente de BigQuery.

Dos lugares, a proposito:
  * METADATA de la aplicacion: cabecera y estado (borradores incluidos), configuraciones, permisos, aprobadores, destinos y eventos. BI no la lee (RF-07).
  * DESTINO de la organizacion: solo la bitacora publicada y sus vistas.

Las columnas logicas de `__vigente` deben cotejarse con las vistas puente de panel-gran antes del corte (CA-12, pendiente). Nunca se escribe en tablas de panel-gran (CA-14).
"""

from app.services.catalog_dataset_policy import DATASET_ID
from app.services.objective_plan import DESTINATION_PROJECT, PROPOSED_DATASET

METADATA_PREFIX = "objective_plan"
LEDGER = "objetivos_plan_bitacora"

METADATA_TABLES = {
    # Una fila por organizacion. TODA escritura de planes, permisos y aprobadores la actualiza: asi BigQuery serializa las transacciones concurrentes (dos INSERT solos no chocan).
    "control": "organizacion_id STRING NOT NULL, revision INT64 NOT NULL, fecha_actualizacion TIMESTAMP NOT NULL",
    "headers": "plan_id STRING NOT NULL, organizacion_id STRING NOT NULL, nombre STRING NOT NULL, nombre_normalizado STRING NOT NULL, proyecto STRING NOT NULL, dataset STRING NOT NULL, activo BOOL NOT NULL, "
               "revision INT64 NOT NULL, estado JSON NOT NULL, fecha_creacion TIMESTAMP NOT NULL, usuario_creacion STRING NOT NULL, fecha_actualizacion TIMESTAMP NOT NULL",
    "configurations": "plan_id STRING NOT NULL, version INT64 NOT NULL, definicion JSON NOT NULL, fecha_creacion TIMESTAMP NOT NULL, usuario_creacion STRING NOT NULL",
    "events": "evento_id STRING NOT NULL, plan_id STRING NOT NULL, organizacion_id STRING NOT NULL, revision INT64 NOT NULL, accion STRING NOT NULL, usuario_id STRING NOT NULL, "
              "detalle JSON, fecha TIMESTAMP NOT NULL",
    "permissions": "organizacion_id STRING NOT NULL, plan_id STRING, usuario_id STRING NOT NULL, capacidad STRING NOT NULL, activo BOOL NOT NULL, "
                   "fecha_actualizacion TIMESTAMP NOT NULL, usuario_actualizacion STRING NOT NULL",
    "approvers": "organizacion_id STRING NOT NULL, usuario_id STRING NOT NULL, activo BOOL NOT NULL, fecha_actualizacion TIMESTAMP NOT NULL, usuario_actualizacion STRING NOT NULL",
    "destinations": "organizacion_id STRING NOT NULL, proyecto STRING NOT NULL, dataset STRING NOT NULL, activo BOOL NOT NULL, fecha_creacion TIMESTAMP NOT NULL",
}

LEDGER_COLUMNS = ("plan_id STRING NOT NULL, organizacion_id STRING NOT NULL, lote_id STRING NOT NULL, periodo STRING NOT NULL, periodo_desde DATE NOT NULL, periodo_hasta DATE NOT NULL, "
                  "version_calendario STRING NOT NULL, zona_calendario STRING NOT NULL, bloque STRING NOT NULL, miembro_1 STRING NOT NULL, miembro_2 STRING, indicador STRING NOT NULL, "
                  "version INT64 NOT NULL, estado STRING NOT NULL, valor NUMERIC, motivo STRING, publicado_por STRING NOT NULL, aprobado_por STRING, fecha_publicacion TIMESTAMP NOT NULL, "
                  "instantanea_1 STRING, instantanea_2 STRING")

_CELL = "plan_id, periodo, bloque, miembro_1, miembro_2, indicador"


def _checked(*values: str) -> None:
    if not all(DATASET_ID.fullmatch(value) for value in values):
        raise ValueError("Identificador no válido.")


def metadata_statements(dataset: str) -> list[str]:
    _checked(dataset)
    return [f"CREATE TABLE IF NOT EXISTS `{DESTINATION_PROJECT}.{dataset}.{METADATA_PREFIX}_{table}` ({columns})" for table, columns in METADATA_TABLES.items()]


def statements(dataset: str = PROPOSED_DATASET) -> list[str]:
    """Destino: bitacora y vistas."""

    _checked(dataset)
    ledger = f"`{DESTINATION_PROJECT}.{dataset}.{LEDGER}`"

    def view(suffix: str, select: str) -> str:
        return f"CREATE VIEW IF NOT EXISTS `{DESTINATION_PROJECT}.{dataset}.{LEDGER}__{suffix}` AS {select}"

    return [
        f"CREATE TABLE IF NOT EXISTS {ledger} ({LEDGER_COLUMNS})",
        view("historial", f"SELECT * FROM {ledger}"),
        # La version mas alta manda, sea cual sea su estado; despues se descarta la anulada (nunca reaparece una anterior).
        view("vigente", f"SELECT * FROM (SELECT * FROM {ledger} QUALIFY ROW_NUMBER() OVER (PARTITION BY {_CELL} ORDER BY version DESC) = 1) WHERE estado = 'PUBLICADA'"),
        view("periodos", f"SELECT DISTINCT organizacion_id, plan_id, periodo, periodo_desde, periodo_hasta, version_calendario FROM {ledger}"),
    ]


def upgrade_statements(dataset: str) -> list[str]:
    """CL-15: aditivo, solo para una bitacora creada antes de las instantaneas. Una nueva ya las trae."""

    _checked(dataset)
    return [f"ALTER TABLE `{DESTINATION_PROJECT}.{dataset}.{LEDGER}` ADD COLUMN IF NOT EXISTS instantanea_1 STRING, ADD COLUMN IF NOT EXISTS instantanea_2 STRING"]

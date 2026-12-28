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
# Dataset de la aplicacion en produccion: de ahi salen los nombres de organizacion y plan que muestran las vistas.
CONTROL_DATASET = "catalog_manager"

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
                  "instantanea_1 STRING, instantanea_2 STRING, bloque_nombre STRING, indicador_nombre STRING")

_CELL = "plan_id, periodo, bloque, miembro_1, miembro_2, indicador"


def _checked(*values: str) -> None:
    if not all(DATASET_ID.fullmatch(value) for value in values):
        raise ValueError("Identificador no válido.")


def metadata_statements(dataset: str) -> list[str]:
    _checked(dataset)
    return [f"CREATE TABLE IF NOT EXISTS `{DESTINATION_PROJECT}.{dataset}.{METADATA_PREFIX}_{table}` ({columns})" for table, columns in METADATA_TABLES.items()]


def _views(dataset: str, control: str, create: str) -> list[str]:
    """Contrato de BI (docs/contrato-objetivos-bi.md). El orden importa: `vigente_nissan` lee de `vigente`."""

    ledger = f"`{DESTINATION_PROJECT}.{dataset}.{LEDGER}`"
    # El nombre visible de cada llave, congelado al publicar, sale como columna.
    names = ", ".join(f"JSON_VALUE(instantanea_{level}, '$.presentacion') AS nombre_{level}" for level in (1, 2))

    # Nombres actuales (no congelados). Una fila por llave para que el cruce nunca duplique ni quite filas de la bitacora.
    app = f"{DESTINATION_PROJECT}.{control}"
    named = (f"SELECT b.*, {names}, o.nombre AS organizacion_nombre, p.nombre AS plan_nombre FROM {{source}} AS b "
             f"LEFT JOIN (SELECT organizacion_id, ANY_VALUE(nombre) AS nombre FROM `{app}.organizaciones` GROUP BY organizacion_id) AS o ON o.organizacion_id = b.organizacion_id "
             f"LEFT JOIN (SELECT plan_id, ANY_VALUE(nombre) AS nombre FROM `{app}.{METADATA_PREFIX}_headers` GROUP BY plan_id) AS p ON p.plan_id = b.plan_id")
    latest = f"(SELECT * FROM {ledger} QUALIFY ROW_NUMBER() OVER (PARTITION BY {_CELL} ORDER BY version DESC) = 1)"

    def view(suffix: str, select: str) -> str:
        return f"{create} `{DESTINATION_PROJECT}.{dataset}.{LEDGER}__{suffix}` AS {select}"

    return [
        view("historial", named.format(source=ledger)),
        # La version mas alta manda, sea cual sea su estado; despues se descarta la anulada (nunca reaparece una anterior).
        view("vigente", named.format(source=latest) + " WHERE b.estado = 'PUBLICADA'"),
        view("periodos", f"SELECT DISTINCT organizacion_id, plan_id, periodo, periodo_desde, periodo_hasta, version_calendario FROM {ledger}"),
        view("vigente_nissan", _NISSAN.format(source=f"`{DESTINATION_PROJECT}.{dataset}.{LEDGER}__vigente`")),
    ]


# Formato de la guia Nissan. Solo entran las filas que siguen la convencion: periodo "AAAA-MM[ MES| SEMANA n| CIERRE]" y bloque cuyo nombre empieza con Oficial o Interno.
_NISSAN = (
    r"SELECT organizacion_id, plan_id, SAFE.PARSE_DATE('%Y-%m', SUBSTR(periodo, 1, 7)) AS mes_nissan, "
    r"IF(STARTS_WITH(LOWER(bloque_nombre), 'oficial'), 'OFICIAL', 'INTERNO') AS tipo, "
    r"IF(STARTS_WITH(LOWER(bloque_nombre), 'oficial'), SAFE_CAST(miembro_1 AS INT64), NULL) AS cve, "
    r"IF(STARTS_WITH(LOWER(bloque_nombre), 'oficial'), NULL, IFNULL(miembro_2, miembro_1)) AS agencia_id, "
    r"IF(STARTS_WITH(LOWER(bloque_nombre), 'oficial'), nombre_1, IFNULL(nombre_2, nombre_1)) AS nombre, "
    r"IFNULL(REGEXP_EXTRACT(UPPER(periodo), r' (SEMANA [1-6]|CIERRE|MES)$'), 'MES') AS periodo, periodo_desde AS desde, periodo_hasta AS hasta, "
    r"CASE UPPER(TRIM(indicador_nombre)) WHEN 'PMA' THEN 'CSA' WHEN 'H60' THEN 'EPOWER' WHEN 'E-POWER' THEN 'EPOWER' ELSE UPPER(TRIM(indicador_nombre)) END AS indicador, "
    r"valor, version, motivo, publicado_por, aprobado_por, fecha_publicacion "
    r"FROM {source} "
    r"WHERE REGEXP_CONTAINS(UPPER(periodo), r'^20[0-9]{{2}}-(0[1-9]|1[0-2])( (MES|SEMANA [1-6]|CIERRE))?$') "
    r"AND REGEXP_CONTAINS(LOWER(bloque_nombre), r'^(oficial|interno)')"
)


def statements(dataset: str = PROPOSED_DATASET, control: str = CONTROL_DATASET) -> list[str]:
    """Destino: bitacora y vistas."""

    _checked(dataset, control)
    ledger = f"`{DESTINATION_PROJECT}.{dataset}.{LEDGER}`"

    return [f"CREATE TABLE IF NOT EXISTS {ledger} ({LEDGER_COLUMNS})", *_views(dataset, control, "CREATE VIEW IF NOT EXISTS")]


def upgrade_statements(dataset: str, control: str = CONTROL_DATASET) -> list[str]:
    """Aditivo, para una bitacora ya creada: columnas que le falten (CL-15 y F34) y las vistas rehechas. Una nueva ya las trae."""

    _checked(dataset, control)
    columns = ", ".join(f"ADD COLUMN IF NOT EXISTS {name} STRING" for name in ("instantanea_1", "instantanea_2", "bloque_nombre", "indicador_nombre"))

    return [f"ALTER TABLE `{DESTINATION_PROJECT}.{dataset}.{LEDGER}` {columns}", *_views(dataset, control, "CREATE OR REPLACE VIEW")]

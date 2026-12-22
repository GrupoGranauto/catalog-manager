"""CAT-OBJETIVOS (RF-14): sentencias de las tablas y vistas de un plan. SOLO TEXTO: este modulo no ejecuta nada ni importa el cliente de BigQuery, y no hay migracion que lo llame.

Las columnas logicas de `__vigente` deben cotejarse con las vistas puente de panel-gran antes del corte (CA-12, pendiente). Nunca se escribe en tablas de panel-gran (CA-14).
"""

from app.services.objective_plan import DESTINATION_PROJECT, PROPOSED_DATASET
from app.services.catalog_dataset_policy import DATASET_ID

TABLES = {
    "planes": "plan_id STRING NOT NULL, organizacion_id STRING NOT NULL, nombre STRING NOT NULL, activo BOOL NOT NULL, periodos_cerrados ARRAY<STRING>, periodos_retirados JSON, fecha_creacion TIMESTAMP NOT NULL, usuario_creacion STRING NOT NULL",
    "configuracion": "plan_id STRING NOT NULL, version INT64 NOT NULL, definicion JSON NOT NULL, version_calendario STRING NOT NULL, fecha_creacion TIMESTAMP NOT NULL, usuario_creacion STRING NOT NULL",
    "borradores": "plan_id STRING NOT NULL, periodo STRING NOT NULL, bloque STRING NOT NULL, version INT64 NOT NULL, valores JSON NOT NULL, capturistas ARRAY<STRING>, aprobado_por STRING, huella_aprobada STRING, aprobado_tras_cierre BOOL, motivo_correccion STRING, motivos_cuadre JSON, fecha_actualizacion TIMESTAMP NOT NULL",
    "bitacora": "plan_id STRING NOT NULL, lote_id STRING NOT NULL, periodo STRING NOT NULL, periodo_desde DATE NOT NULL, periodo_hasta DATE NOT NULL, version_calendario STRING NOT NULL, zona_calendario STRING NOT NULL, bloque STRING NOT NULL, miembro_1 STRING NOT NULL, miembro_2 STRING, indicador STRING NOT NULL, version INT64 NOT NULL, estado STRING NOT NULL, valor NUMERIC, motivo STRING, publicado_por STRING NOT NULL, aprobado_por STRING, fecha_publicacion TIMESTAMP NOT NULL",
    "aprobadores": "organizacion_id STRING NOT NULL, plan_id STRING, usuario_id STRING NOT NULL, activo BOOL NOT NULL, fecha_actualizacion TIMESTAMP NOT NULL",
    "aprobaciones_anulacion": "plan_id STRING NOT NULL, periodo STRING NOT NULL, bloque STRING NOT NULL, miembro_1 STRING NOT NULL, miembro_2 STRING, indicador STRING NOT NULL, version INT64 NOT NULL, motivo STRING NOT NULL, version_configuracion INT64 NOT NULL, aprobado_por STRING NOT NULL, aprobado_tras_cierre BOOL NOT NULL, fecha TIMESTAMP NOT NULL",
    "control": "plan_id STRING NOT NULL, periodo STRING NOT NULL, bloque STRING NOT NULL, version_bloque INT64 NOT NULL, clave_idempotencia STRING NOT NULL, huella_operacion STRING NOT NULL, lote_id STRING NOT NULL, capturistas ARRAY<STRING>, motivos_cuadre JSON, fecha TIMESTAMP NOT NULL",
    "eventos": "plan_id STRING NOT NULL, accion STRING NOT NULL, usuario_id STRING NOT NULL, detalle JSON, fecha TIMESTAMP NOT NULL",
}

_CELL = "plan_id, periodo, bloque, miembro_1, miembro_2, indicador"


def statements(dataset: str = PROPOSED_DATASET, prefix: str = "objetivos_plan") -> list[str]:
    if not DATASET_ID.fullmatch(dataset) or not DATASET_ID.fullmatch(prefix):
        raise ValueError("Identificador no válido.")

    def name(suffix: str) -> str:
        return f"`{DESTINATION_PROJECT}.{dataset}.{prefix}_{suffix}`"

    ledger = name("bitacora")
    sql = [f"CREATE TABLE IF NOT EXISTS {name(table)} ({columns})" for table, columns in TABLES.items()]
    sql.append(f"CREATE VIEW IF NOT EXISTS {name('bitacora__historial')} AS SELECT * FROM {ledger}")
    # La version mas alta manda, sea cual sea su estado; despues se descarta la anulada (nunca reaparece una anterior).
    sql.append(f"CREATE VIEW IF NOT EXISTS {name('bitacora__vigente')} AS SELECT * FROM (SELECT * FROM {ledger} "
               f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {_CELL} ORDER BY version DESC) = 1) WHERE estado = 'PUBLICADA'")
    sql.append(f"CREATE VIEW IF NOT EXISTS {name('bitacora__periodos')} AS SELECT DISTINCT plan_id, periodo, periodo_desde, periodo_hasta, version_calendario FROM {ledger}")
    return sql

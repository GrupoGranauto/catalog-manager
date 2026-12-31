"""SQL de las operaciones de versiones por vigencia (H-B). Modulo PURO: arma sentencias con parametros con nombre; no ejecuta nada ni conoce BigQuery/FastAPI.

Patron validado por el spike de DEV (H10, ver docs/catalog-vigencia.md): transaccion + UPDATE CONDICIONAL (`_version = expected AND _vigencia_hasta IS NULL AND _vigencia_desde < fecha efectiva`)
+ `ASSERT` de una fila afectada + INSERT + `ASSERT` de invariantes; cualquier `ASSERT` revierte todo. NUNCA UPDATE + INSERT sueltos ni `MERGE` (el spike mostro que deja dos versiones abiertas).

HALLAZGO DE LA VALIDACION EN DEV (H-B): un `ASSERT` que cuenta filas solo ve la instantanea de SU transaccion, y dos `INSERT` concurrentes NO entran en conflicto entre si; por eso `ASSERT` solo no basta para
unicidad. La garantia viene de una FILA REAL que todas las transacciones concurrentes actualizan (BigQuery aborta a las que chocan -> serializacion -> reintento -> el `ASSERT` ya ve la fila confirmada):
  * cambio efectivo: el UPDATE de la version abierta;  * baja: su UPDATE;
  * reingreso: un UPDATE "tocar" de la ultima version (cerrada) de ESA entidad (bloqueo por entidad, no del catalogo);
  * alta: no existe fila previa de la entidad, asi que se actualiza la fila del CATALOGO en `catalogos` (`fecha_actualizacion`): las altas de un mismo catalogo se serializan (el costo se acepta:
    la unicidad por clave de negocio vale mas que el paralelismo; la carga masiva es el bloque H-C).

Parametros con nombre fijos: `@entidad_id`, `@expected_version`, `@new_version`, `@effective_date`, `@hasta_date`, `@new_registro_id`, `@usuario`, `@field_<n>` (valores de negocio, parametrizados por posicion: el nombre del
campo nunca forma parte del nombre del parametro). Los nombres de columna llegan ya validados y citados (`quote_column`); la tabla llega como `` `proyecto.dataset.tabla` ``.
"""

from app.services.temporal_versions import (
    ASSERT_CONFLICT,
    ASSERT_EMPTY_RANGE,
    ASSERT_ENTITY_EXISTS,
    ASSERT_OPEN_COUNT,
    ASSERT_OVERLAP,
    ASSERT_VERSION_DUPLICATE,
    COL_ENTITY,
    COL_FROM,
    COL_TO,
    COL_VERSION,
)

ENTITY, VERSION, FROM, TO = (f"`{name}`" for name in (COL_ENTITY, COL_VERSION, COL_FROM, COL_TO))
FAR_FUTURE = "DATE '9999-12-31'"

# DDL de las columnas tecnicas (create_physical_table): (nombre, tipo SQL con modo).
TECHNICAL_DDL = (
    (COL_ENTITY, "STRING NOT NULL"),
    (COL_VERSION, "INT64 NOT NULL"),
    (COL_FROM, "DATE NOT NULL"),
    (COL_TO, "DATE"),
)


def _insert(table: str, version_sql: str, biz_columns: list[str], biz_params: list[str]) -> str:
    columns = ["`registro_id`", ENTITY, VERSION, FROM, TO, *biz_columns, "`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
    values = ["@new_registro_id", "@entidad_id", version_sql, "@effective_date", "NULL", *biz_params, "CURRENT_TIMESTAMP()", "CURRENT_TIMESTAMP()", "@usuario", "@usuario"]

    return f"INSERT INTO {table} ({', '.join(columns)})\nVALUES ({', '.join(values)});"


def _assert(condition: str, name: str) -> str:
    return f"ASSERT {condition} AS '{name}';"


def _invariants(table: str) -> list[str]:
    """Invariantes de la entidad tras la escritura: una sola version abierta, sin rangos vacios y sin solapes (rangos semiabiertos)."""

    return [
        _assert(f"(SELECT COUNT(*) FROM {table} WHERE {ENTITY} = @entidad_id AND {TO} IS NULL) = 1", ASSERT_OPEN_COUNT),
        _assert(f"(SELECT COUNT(*) FROM {table} WHERE {ENTITY} = @entidad_id AND {TO} IS NOT NULL AND {FROM} >= {TO}) = 0", ASSERT_EMPTY_RANGE),
        _assert(
            f"(SELECT COUNT(*) FROM {table} a JOIN {table} b ON a.{ENTITY} = b.{ENTITY} AND a.{VERSION} < b.{VERSION} "
            f"AND a.{FROM} < COALESCE(b.{TO}, {FAR_FUTURE}) AND b.{FROM} < COALESCE(a.{TO}, {FAR_FUTURE}) WHERE a.{ENTITY} = @entidad_id) = 0",
            ASSERT_OVERLAP,
        ),
    ]


def _script(statements: list[str]) -> str:
    return "\n".join(["DECLARE n INT64;", "BEGIN TRANSACTION;", *statements, "COMMIT TRANSACTION;"])


def create_script(table: str, biz_columns: list[str], biz_params: list[str], key_matches: list[str], lock_table: str) -> str:
    """Alta de una entidad: version 1 abierta. `key_matches`: condiciones `col IS NOT DISTINCT FROM @key_n` de la clave de negocio; `ASSERT` de que solo hay UNA entidad con esa clave.
    `lock_table`: `` `proyecto.dataset.catalogos` `` (fila del catalogo, `@catalogo_id`): su UPDATE hace que dos altas concurrentes choquen y la segunda vea a la primera."""

    where = " AND ".join(key_matches)

    return _script([
        f"UPDATE {lock_table} SET `fecha_actualizacion` = CURRENT_TIMESTAMP() WHERE `catalogo_id` = @catalogo_id;",
        "SET n = @@row_count;",
        _assert("n = 1", ASSERT_CONFLICT),
        _insert(table, "1", biz_columns, biz_params),
        _assert(f"(SELECT COUNT(DISTINCT {ENTITY}) FROM {table} WHERE {where}) = 1", ASSERT_ENTITY_EXISTS),
        *_invariants(table),
    ])


def import_script(table: str, biz_columns: list[str], row_values: list[str], key_pairs: list[tuple[str, str]], lock_table: str, from_expr: str = "@effective_date") -> str:
    """Importacion inicial (H-C): TODAS las entidades nuevas en UNA transaccion (todo o nada). `@rows` es un `ARRAY<STRUCT>` con `entidad_id`, `registro_id` y `f0..fn` (un campo por columna de negocio);
    `row_values`: expresiones `r.fN` en el orden de `biz_columns`; `key_pairs`: (columna citada, `r.fN`) de la clave de negocio. Misma garantia de unicidad que el alta (UPDATE de la fila del catalogo
    = las cargas y altas del catalogo se serializan) y un solo INSERT ... SELECT; despues ASSERT de que cada clave del archivo quedo en UNA sola entidad y de que cada entidad tiene su unica version."""

    join = " AND ".join(f"t.{column} IS NOT DISTINCT FROM {value}" for column, value in key_pairs)
    columns = ["`registro_id`", ENTITY, VERSION, FROM, TO, *biz_columns, "`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
    values = ["r.registro_id", "r.entidad_id", "1", from_expr, "NULL", *row_values, "CURRENT_TIMESTAMP()", "CURRENT_TIMESTAMP()", "@usuario", "@usuario"]

    return _script([
        f"UPDATE {lock_table} SET `fecha_actualizacion` = CURRENT_TIMESTAMP() WHERE `catalogo_id` = @catalogo_id;",
        "SET n = @@row_count;",
        _assert("n = 1", ASSERT_CONFLICT),
        f"INSERT INTO {table} ({', '.join(columns)})\nSELECT {', '.join(values)} FROM UNNEST(@rows) r;",
        _assert(f"(SELECT COUNT(DISTINCT t.{ENTITY}) FROM {table} t JOIN UNNEST(@rows) r ON {join}) = ARRAY_LENGTH(@rows)", ASSERT_ENTITY_EXISTS),
        _assert(f"(SELECT COUNT(*) FROM {table} t JOIN UNNEST(@rows) r ON t.{ENTITY} = r.entidad_id) = ARRAY_LENGTH(@rows)", ASSERT_VERSION_DUPLICATE),
        _assert(f"(SELECT COUNT(*) FROM {table} t JOIN UNNEST(@rows) r ON t.{ENTITY} = r.entidad_id WHERE t.{TO} IS NULL) = ARRAY_LENGTH(@rows)", ASSERT_OPEN_COUNT),
    ])


def sync_script(table: str, biz_columns: list[str], key_columns: list[str], lock_table: str, *, has_rows: bool, has_closes: bool, has_fixes: bool) -> str:
    """Actualizacion contra un archivo (historic_sync) en UNA transaccion. `@closes`: (entidad_id, version, hasta); `@rows`: (entidad_id, registro_id, version, desde, hasta, f0..fn);
    `@fixes`: (registro_id, f0..fn). Solo se incluyen las partes que tienen datos. `ASSERT`: las versiones a cerrar seguian abiertas, ninguna clave en dos entidades y sin solapes."""

    statements = [
        f"UPDATE {lock_table} SET `fecha_actualizacion` = CURRENT_TIMESTAMP() WHERE `catalogo_id` = @catalogo_id;",
        "SET n = @@row_count;",
        _assert("n = 1", ASSERT_CONFLICT),
    ]

    if has_closes:
        statements += [
            f"UPDATE {table} t SET {TO} = c.hasta, `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @usuario FROM UNNEST(@closes) c\n"
            f"WHERE t.{ENTITY} = c.entidad_id AND t.{VERSION} = c.version AND t.{TO} IS NULL;",
            "SET n = @@row_count;",
            _assert("n = ARRAY_LENGTH(@closes)", ASSERT_CONFLICT),
        ]

    if has_fixes:
        sets = ", ".join(f"t.{column} = r.f{index}" for index, column in enumerate(biz_columns))
        statements += [
            f"UPDATE {table} t SET {sets}, `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @usuario FROM UNNEST(@fixes) r WHERE t.`registro_id` = r.registro_id;",
            "SET n = @@row_count;",
            _assert("n = ARRAY_LENGTH(@fixes)", ASSERT_CONFLICT),
        ]

    if has_rows:
        columns = ["`registro_id`", ENTITY, VERSION, FROM, TO, *biz_columns, "`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
        values = ["r.registro_id", "r.entidad_id", "r.version", "r.desde", "r.hasta", *[f"r.f{index}" for index in range(len(biz_columns))], "CURRENT_TIMESTAMP()", "CURRENT_TIMESTAMP()", "@usuario", "@usuario"]
        statements.append(f"INSERT INTO {table} ({', '.join(columns)})\nSELECT {', '.join(values)} FROM UNNEST(@rows) r;")

    keys = ", ".join(key_columns)
    statements += [
        _assert(f"(SELECT COUNT(*) FROM (SELECT 1 FROM {table} GROUP BY {keys} HAVING COUNT(DISTINCT {ENTITY}) > 1)) = 0", ASSERT_ENTITY_EXISTS),
        _assert(f"(SELECT COUNT(*) FROM (SELECT {ENTITY} FROM {table} WHERE {TO} IS NULL GROUP BY {ENTITY} HAVING COUNT(*) > 1)) = 0", ASSERT_OPEN_COUNT),
        _assert(f"(SELECT COUNT(*) FROM {table} WHERE {TO} IS NOT NULL AND {FROM} >= {TO}) = 0", ASSERT_EMPTY_RANGE),
        _assert(
            f"(SELECT COUNT(*) FROM {table} a JOIN {table} b ON a.{ENTITY} = b.{ENTITY} AND a.{VERSION} < b.{VERSION} "
            f"AND a.{FROM} < COALESCE(b.{TO}, {FAR_FUTURE}) AND b.{FROM} < COALESCE(a.{TO}, {FAR_FUTURE})) = 0",
            ASSERT_OVERLAP,
        ),
    ]

    return _script(statements)


def change_script(table: str, biz_columns: list[str], biz_params: list[str]) -> str:
    """Cambio efectivo: cierra la version abierta en `@effective_date` SOLO si sigue siendo `@expected_version` y empieza antes de la fecha, e inserta la version siguiente."""

    update = (
        f"UPDATE {table} SET {TO} = @effective_date, `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @usuario\n"
        f"WHERE {ENTITY} = @entidad_id AND {VERSION} = @expected_version AND {TO} IS NULL AND {FROM} < @effective_date;"
    )

    return _script([
        update,
        "SET n = @@row_count;",
        _assert("n = 1", ASSERT_CONFLICT),
        _insert(table, "@expected_version + 1", biz_columns, biz_params),
        *_invariants(table),
    ])


def reactivate_script(table: str, biz_columns: list[str], biz_params: list[str]) -> str:
    """Reingreso: nueva version (`@new_version` = ultima + 1) con el mismo `_entidad_id`. Primero "toca" la ultima version (cerrada, `@expected_version`) de la entidad para que dos reingresos concurrentes choquen;
    despues `ASSERT` de que nadie creo esa version y de los invariantes (una sola abierta, sin solapes)."""

    touch = (
        f"UPDATE {table} SET `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @usuario\n"
        f"WHERE {ENTITY} = @entidad_id AND {VERSION} = @expected_version AND {TO} IS NOT NULL AND {TO} <= @effective_date;"
    )

    return _script([
        touch,
        "SET n = @@row_count;",
        _assert("n = 1", ASSERT_CONFLICT),
        _insert(table, "@new_version", biz_columns, biz_params),
        _assert(f"(SELECT COUNT(*) FROM {table} WHERE {ENTITY} = @entidad_id AND {VERSION} = @new_version) = 1", ASSERT_VERSION_DUPLICATE),
        *_invariants(table),
    ])


def close_statement(table: str) -> str:
    """Baja: UNA sentencia atomica (no necesita transaccion). Cierra la version abierta si sigue siendo `@expected_version` y la nueva fecha de cierre es posterior a su inicio; `0 filas afectadas` = conflicto."""

    return (
        f"UPDATE {table} SET {TO} = @hasta_date, `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @usuario\n"
        f"WHERE {ENTITY} = @entidad_id AND {VERSION} = @expected_version AND {TO} IS NULL AND {FROM} < @hasta_date"
    )


def current_baja_predicate(table: str) -> str:
    """Filas que son la BAJA VIGENTE de su entidad: la ultima version, ya cerrada. Una entidad con una version en vigor o programada no entra. Texto fijo del servidor."""

    return (
        "`_vigencia_hasta` IS NOT NULL AND `_vigencia_hasta` <= CURRENT_DATE('America/Hermosillo') "
        "AND CONCAT(`_entidad_id`, '#', CAST(`_version` AS STRING)) IN "
        f"(SELECT CONCAT(`_entidad_id`, '#', CAST(MAX(`_version`) AS STRING)) FROM {table} GROUP BY `_entidad_id`)"
    )


def select_versions(table: str) -> str:
    return f"SELECT * FROM {table} WHERE {ENTITY} = @entidad_id ORDER BY {VERSION}"


def select_entities_by_key(table: str, key_matches: list[str]) -> str:
    return f"SELECT DISTINCT {ENTITY} AS entidad_id FROM {table} WHERE {' AND '.join(key_matches)} LIMIT 2"


def select_version_by_record(table: str) -> str:
    return f"SELECT * FROM {table} WHERE `registro_id` = @registro_id LIMIT 1"

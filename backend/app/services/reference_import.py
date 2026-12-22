"""CAT-LOOKUP (ADR-LK-002): importacion NORMAL protegida mediante una tabla de STAGING temporal y UNA transaccion.

  * Las filas se cargan con un job de carga (sin parametros por celda) en `<metadata>.ref_stg_<uuid>`, tabla propia de esta importacion, con expiracion de 24 h y etiquetas.
  * Una comprobacion previa de solo lectura informa CADA fila con problema; si hay alguna, no se escribe nada.
  * UNA transaccion: controles -> configuracion -> staging completo -> comprobaciones por conjunto -> UPDATE ... FROM -> INSERT ... SELECT -> filas exactas -> reservas.
  * Limpieza segura: el staging se borra solo cuando el resultado es DEFINITIVO (exito, rechazo con rollback confirmado, o fallo antes de enviar la transaccion). Ante un resultado
    ambiguo se conserva (la transaccion podria seguir leyendolo) y expira sola.

No fija un limite propio de filas: aplican los limites del archivo. La capacidad real se mide en DEV antes de aprobar cualquier cifra.
"""

import datetime
import decimal
import io
import json
import logging
import uuid

from google.cloud import bigquery

from app.services import reference_control as rc
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_REFERENCE_KEY, build_job_config
from app.utils.sql_identifiers import quote_column, validate_resource_part

logger = logging.getLogger(__name__)

STAGING_PREFIX = "ref_stg_"
STAGING_HOURS = 24
PRECHECK_MARK = "-- cm_ref_precheck "
INSERT_OP, UPDATE_OP = "I", "U"


def _json_value(value):
    if isinstance(value, decimal.Decimal):
        return str(value)

    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()

    return value


def _staging_ref() -> str:
    return f"{rc.metadata_base()}.{validate_resource_part(STAGING_PREFIX + uuid.uuid4().hex)}"


def _schema(plan: rg.Plan, types: list[str]) -> list[bigquery.SchemaField]:
    columns = [("_fila", "INT64"), ("_op", "STRING"), ("registro_id", "STRING"), ("_llave", "STRING")]
    columns += [(f"_ref{index}", "STRING") for index in range(len(plan.refs))]
    columns += [(f"f{index}", kind) for index, kind in enumerate(types)]

    return [bigquery.SchemaField(name, kind) for name, kind in columns]


def _lines(plan: rg.Plan, rows: list[dict]) -> bytes:
    out = []

    for row in rows:
        item = {"_fila": row["row"], "_op": row["op"], "registro_id": row["registro_id"], "_llave": row["key"]}
        item.update({f"_ref{index}": row["refs"].get(ref.campo_id) for index, ref in enumerate(plan.refs)})
        item.update({f"f{index}": _json_value(value) for index, value in enumerate(row["values"])})
        out.append(json.dumps(item, ensure_ascii=False))

    return ("\n".join(out) + "\n").encode("utf-8")


def _load(plan: rg.Plan, rows: list[dict], types: list[str], staging: str) -> None:
    schema = _schema(plan, types)
    table = bigquery.Table(staging, schema=schema)
    table.expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=STAGING_HOURS)
    table.labels = {"purpose": "cat-lookup-staging", "cm_ref_id": plan.catalog_id.replace("-", "")}
    bigquery_service.client.create_table(table)
    bigquery_service.client.load_table_from_file(
        io.BytesIO(_lines(plan, rows)), staging,
        job_config=bigquery.LoadJobConfig(schema=schema, source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON, write_disposition=bigquery.WriteDisposition.WRITE_EMPTY),
    ).result()


def _drop(staging: str) -> None:
    try:
        bigquery_service.client.delete_table(staging, not_found_ok=True)
    except Exception as error:  # noqa: BLE001 - la tabla expira sola; el resultado de la importacion no cambia
        logger.warning("No se pudo borrar una tabla de staging de importacion (expira sola): %s", type(error).__name__)


def _origin_values(origin: rg.Origin) -> str:
    """Una fila por llave del origen: cuantas entidades la usan y si alguna esta activa."""

    return (
        f"SELECT {origin.key('o')} AS k, COUNT(DISTINCT {origin.entity('o')}) AS n, LOGICAL_OR({origin.active('o')}) AS vigente "
        f"FROM `{origin.table}` o WHERE {origin.key('o')} IS NOT NULL GROUP BY k"
    )


def _conditions(plan: rg.Plan, staging: str) -> list[tuple[str, str, str, dict]]:
    """[(nombre, codigo, SELECT de las filas de staging con ese problema, datos)]. La MISMA consulta sirve para informar por fila y para decidir dentro de la transaccion."""

    base = rc.metadata_base()
    stg = f"`{staging}`"
    found = []

    def add(name, code, sql, **data):
        found.append((name, code, sql, data))

    add("repeated_target", rk.REFERENCE_TARGET_INVALID,
        f"SELECT s._fila FROM {stg} s JOIN (SELECT registro_id FROM {stg} WHERE _op = '{UPDATE_OP}' GROUP BY registro_id HAVING COUNT(*) > 1) d USING (registro_id)")
    add("missing_target", rk.REFERENCE_RECORD_NOT_FOUND,
        f"SELECT s._fila FROM {stg} s LEFT JOIN `{plan.table}` t ON t.registro_id = s.registro_id WHERE s._op = '{UPDATE_OP}' AND t.registro_id IS NULL")

    if plan.guards_inactive:
        add("inactive_target", rk.REFERENCE_RECORD_INACTIVE,
            f"SELECT s._fila FROM {stg} s JOIN `{plan.table}` t ON t.registro_id = s.registro_id WHERE s._op = '{UPDATE_OP}' AND t.`_activo` = FALSE")

    # H-ORDEN: la llave y las referencias se comprueban en el orden configurado de sus campos (la llave primero si empatan).
    first = len(found)

    if plan.key is not None:
        origin = plan.as_origin()
        add("repeated_key", rk.REFERENCE_KEY_NOT_UNIQUE,
            f"SELECT s._fila FROM {stg} s JOIN (SELECT _llave, MIN(_fila) AS primera FROM {stg} WHERE _llave IS NOT NULL GROUP BY _llave HAVING COUNT(*) > 1) d USING (_llave) "
            "WHERE s._fila > d.primera")
        add("key_change", rk.REFERENCE_KEY_CHANGE_FORBIDDEN,
            f"SELECT s._fila FROM {stg} s JOIN `{plan.table}` t ON t.registro_id = s.registro_id "
            f"WHERE s._llave IS NOT NULL AND {origin.key('t')} IS NOT NULL AND {origin.key('t')} != s._llave")
        add("key_taken", rk.REFERENCE_KEY_NOT_UNIQUE,
            f"SELECT s._fila FROM {stg} s JOIN `{origin.table}` t ON {origin.key('t')} = s._llave WHERE {origin.entity('t')} != s.registro_id")
        add("key_reserved", rk.REFERENCE_KEY_RESERVED,
            f"SELECT s._fila FROM {stg} s JOIN `{base}.{rg.RESERVATIONS_TABLE}` r ON r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = s._llave "
            "WHERE r.entidad != s.registro_id")

    key_checks = found[first:]
    del found[first:]
    key_pending = bool(key_checks)

    for index, ref in enumerate(plan.refs):
        if ref.origin.key_campo_id is None:
            continue

        if key_pending and plan.key.orden <= ref.orden:
            found.extend(key_checks)
            key_pending = False

        column = f"_ref{index}"
        join = f"FROM {stg} s LEFT JOIN ({_origin_values(ref.origin)}) x ON x.k = s.{column} WHERE s.{column} IS NOT NULL"
        data = {"origin": ref.origin.catalogo_id, "column": column, "field": ref.nombre_campo}
        add("ref_found", rk.REFERENCE_KEY_NOT_FOUND, f"SELECT s._fila {join} AND x.k IS NULL", **data)
        add("ref_unique", rk.REFERENCE_KEY_CONFLICT, f"SELECT s._fila {join} AND x.n > 1", **data)
        add("ref_active", rk.REFERENCE_KEY_INACTIVE, f"SELECT s._fila {join} AND NOT x.vigente", **data)

    if key_pending:
        found.extend(key_checks)

    return found


MESSAGES = {
    "repeated_target": "dos filas actualizan el mismo registro",
    "missing_target": "el registro a actualizar ya no existe",
    "inactive_target": "el registro está inactivo; la importación no lo modifica ni lo reactiva",
    "repeated_key": "la llave se repite en el archivo",
    "key_change": "la importación no puede cambiar la llave de un registro existente",
    "key_taken": "la llave ya pertenece a otro registro",
    "key_reserved": "la llave está reservada por otro registro",
    "ref_found": "{field} no existe en el catálogo de origen",
    "ref_unique": "{field} está repetida en el catálogo de origen",
    "ref_active": "{field} corresponde a un registro inactivo",
}


def problems_for(plan: rg.Plan, staging: str) -> list[str]:
    """Informe por fila (solo lectura). La garantia real son las mismas condiciones dentro de la transaccion."""

    conditions = _conditions(plan, staging)
    spec = {"catalog": plan.catalog_id, "target": plan.table, "staging": staging, "checks": [{"kind": name, **data} for name, _, _, data in conditions]}
    union = "\nUNION ALL\n".join(f"SELECT {index} AS c, p._fila AS fila FROM ({sql}) p" for index, (_, _, sql, _) in enumerate(conditions))
    rows = bigquery_service.client.query(
        f"{PRECHECK_MARK}{json.dumps(spec, ensure_ascii=True, separators=(',', ':'))}\nSELECT c, fila FROM (\n{union}\n) ORDER BY fila, c",
        job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[rg._p("ref_catalogo_id", plan.catalog_id)], catalog_id=plan.catalog_id),
    ).result()
    problems, seen = [], set()

    for row in rows:
        if row["fila"] in seen:
            continue

        seen.add(row["fila"])
        name, _, _, data = conditions[int(row["c"])]
        problems.append(f"Fila {row['fila']}: {MESSAGES[name].format(**data)}")

    return problems


def script_for(plan: rg.Plan, staging: str, *, field_names: list[str], present: list[int], inserts: int, updates: int) -> rg.Script:
    script = rg._new_script("import", plan, target=plan.table)
    total = inserts + updates
    script.add(f"IF (SELECT COUNT(*) FROM `{staging}`) != {total} THEN {rg._raise(rk.REFERENCE_TARGET_INVALID)} END IF;", kind="staging_count", staging=staging, expected=total)

    # Las condiciones se leen en UNA sentencia (misma forma que el informe previo) y se evaluan en el mismo orden: gana el numero menor, como cuando cada una era su propia consulta.
    conditions = _conditions(plan, staging)
    union = "\nUNION ALL\n".join(f"SELECT {number} AS c FROM ({sql}) p" for number, (_, _, sql, _) in enumerate(conditions))
    script.add(f"SET ref_n = (SELECT MIN(c) FROM (\n{union}\n));", kind="staging_read", staging=staging,
               checks=[{"check": name, **data} for name, _, _, data in conditions])

    for number, (name, code, _, data) in enumerate(conditions):
        script.add(f"IF ref_n = {number} THEN {rg._raise(code)} END IF;", kind="staging_check", check=name, number=number, code=code, staging=staging, **data)

    if plan.key is not None and plan.key.declared and inserts:
        origin = plan.as_origin()
        script.add(
            f"IF (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) + {inserts} > {rk.MAX_ORIGIN_ROWS} "
            f"THEN {rg._raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;",
            kind="origin_size", adding=inserts,
        )

    if updates:
        sets = [f"{quote_column(field_names[i])} = COALESCE(s.f{i}, t.{quote_column(field_names[i])})" for i in present]          # una celda vacia nunca borra
        sets += ["`fecha_actualizacion` = CURRENT_TIMESTAMP()", "`actualizado_por` = @user"]
        script.add(
            f"UPDATE `{plan.table}` t SET {', '.join(sets)} FROM `{staging}` s WHERE t.registro_id = s.registro_id AND s._op = '{UPDATE_OP}';",
            kind="staging_update", staging=staging, columns={field_names[i]: f"f{i}" for i in present},
        )
        rg._row_count(script, updates, rk.REFERENCE_TARGET_INVALID)

    if inserts:
        columns = ["`registro_id`", *[quote_column(name) for name in field_names], "`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
        values = ["s.registro_id", *[f"s.f{i}" for i in range(len(field_names))], "CURRENT_TIMESTAMP()", "CURRENT_TIMESTAMP()", "@user", "@user"]

        if plan.guards_inactive:
            columns.append("`_activo`")
            values.append("TRUE")

        script.add(
            f"INSERT INTO `{plan.table}` ({', '.join(columns)}) SELECT {', '.join(values)} FROM `{staging}` s WHERE s._op = '{INSERT_OP}';",
            kind="staging_insert", staging=staging, columns={name: f"f{i}" for i, name in enumerate(field_names)}, active=plan.guards_inactive,
        )
        rg._row_count(script, inserts, rk.REFERENCE_TARGET_INVALID)

    if plan.key is not None and plan.key.declared:
        base = rc.metadata_base()
        script.add(
            f"INSERT INTO `{base}.{rg.RESERVATIONS_TABLE}` (catalogo_id, campo_id, llave_normalizada, entidad, reservada_en) "
            f"SELECT @ref_catalogo_id, @ref_key_campo, s._llave, s.registro_id, CURRENT_TIMESTAMP() FROM `{staging}` s "
            f"LEFT JOIN (SELECT llave_normalizada, entidad FROM `{base}.{rg.RESERVATIONS_TABLE}` WHERE catalogo_id = @ref_catalogo_id) r "
            "ON r.llave_normalizada = s._llave AND r.entidad = s.registro_id WHERE s._llave IS NOT NULL AND r.llave_normalizada IS NULL;",
            kind="staging_reserve", staging=staging,
        )

    return script


def protected_import(plan: rg.Plan, rows: list[dict], *, field_names: list[str], types: list[str], present: list[int], user: str, config_factory) -> None:
    """`rows`: [{row, op, registro_id, key, refs: {campo_id: valor}, values: [valor por campo]}] ya normalizadas. Todo o nada."""

    staging = _staging_ref()
    definitive = True            # hasta enviar la transaccion, cualquier fallo deja el destino intacto

    try:
        _load(plan, rows, types, staging)
        problems = problems_for(plan, staging)

        if problems:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_IMPORT_REJECTED, errors=problems[:100], filas_rechazadas=len(problems))

        updates = sum(1 for row in rows if row["op"] == UPDATE_OP)
        script = script_for(plan, staging, field_names=field_names, present=present, inserts=len(rows) - updates, updates=updates)

        def config():
            built = config_factory()
            built.query_parameters = [rg._p("user", user)]

            return built

        definitive = False
        rg.execute(script, config)
        definitive = True
    except rk.ReferenceKeyRejection:
        definitive = True        # nuestro RAISE o un aborto confirmado: rollback completo
        raise
    finally:
        if definitive:
            _drop(staging)

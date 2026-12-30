"""CAT-OBJETIVOS: persistencia de los planes.

El estado completo se lee, el modelo puro decide y el resultado se escribe en UNA transaccion condicionada a la `revision` leida. Si otra escritura entro antes, no se escribe nada
(PLAN_CONCURRENT_UPDATE) y el servicio vuelve a leer y a decidir: asi todas las comprobaciones del modelo valen en el momento de confirmar (CA-08/09/10, idempotencia incluida).
"""

import hashlib
import json

from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import objective_plan as op
from app.services import objective_plan_codec as codec
from app.services import objective_plan_schema as schema
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_DML, OP_METADATA, build_job_config
from app.services import reference_control as rc
from app.services import reference_keys as rk
from app.utils.authorization import Role
from app.utils.parallel import gather
from app.utils.sql_identifiers import table_ref

CONCURRENT = "PLAN_CONCURRENT_UPDATE"
DUPLICATE = "PLAN_NAME_DUPLICATE"
REVOKED = "PLAN_APPROVER_REVOKED"
PUBLISHER_REVOKED = "PLAN_PUBLISHER_REVOKED"
SOURCE_CHANGED = "PLAN_SOURCE_CHANGED"


class ConcurrentUpdate(Exception):
    pass


def _meta(table: str) -> str:
    return table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, f"{schema.METADATA_PREFIX}_{table}")


def _calendars() -> str:
    return table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, schema.CALENDAR_TABLE)


def _ledger(project: str, dataset: str) -> str:
    return table_ref(project, dataset, schema.LEDGER)


def _p(name: str, value, kind: str = "STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


def _read(sql: str, parameters: list, organization_id: str) -> list[dict]:
    job = bigquery_service.client.query(sql, job_config=build_job_config(OP_METADATA, query_parameters=parameters, organization_id=organization_id))
    return [dict(row.items()) for row in job.result()]


def _write(script: str, parameters: list, organization_id: str) -> None:
    try:
        bigquery_service.client.query(
            script, job_config=build_job_config(OP_DML, query_parameters=parameters, kind="dml", organization_id=organization_id),
            job_retry=None,          # un reenvio ante un error ambiguo duplicaria filas
        ).result()
    except GoogleAPICallError as error:
        if DUPLICATE in str(error):
            raise op.PlanError(DUPLICATE, "Ya existe un plan con ese nombre en la organización.") from error

        if PUBLISHER_REVOKED in str(error):
            raise op.PlanError(PUBLISHER_REVOKED, "Ya no tienes permiso para publicar en este plan.", 403) from error

        if REVOKED in str(error):
            raise op.PlanError("PLAN_APPROVAL_STALE", "Quien aprobó ya no tiene acceso; se necesita una nueva revisión.") from error

        if SOURCE_CHANGED in str(error) or rk.REFERENCE_CONTROL_MISSING in str(error):
            raise op.PlanError("PLAN_DIMENSIONS_UNAVAILABLE", "No se pudieron leer las llaves vigentes de las dimensiones.") from error

        if CONCURRENT in str(error) or rc.is_serialization_abort(error):
            raise ConcurrentUpdate from error

        raise


def _lock() -> str:
    """Primer paso de toda transaccion: avanza el control de la organizacion SOLO si sigue como cuando se leyeron permisos y aprobadores."""

    return f"""
    UPDATE `{_meta('control')}` SET revision = revision + 1, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE organizacion_id = @organizacion AND revision = @control;
    IF @@row_count != 1 THEN
      RAISE USING MESSAGE = '{CONCURRENT}';
    END IF;
    """


def _approver_guard(index: int, user_id: str, super_admin: bool, designated: bool) -> tuple[str, list]:
    """El aprobador sigue activo al CONFIRMAR. Es un UPDATE sin cambio de valor a proposito: al mutar las tablas de acceso, una revocacion concurrente y esta transaccion no pueden
    confirmar las dos. Una simulacion no acredita ese comportamiento en BigQuery: por eso publicar sigue bloqueado."""

    name = f"aprobador_{index}"
    link = " AND organizacion_id = @organizacion" + ("" if designated else f" AND UPPER(rol) = '{Role.ADMIN.value}'")   # sin designacion aprueba por ser ADMIN: debe seguir siendolo
    tables = [("usuarios", "")] + ([] if super_admin else [("usuario_organizacion", link)])
    script = "".join(f"""
    UPDATE `{table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, table)}` SET activo = activo WHERE usuario_id = @{name} AND activo = TRUE{scope};
    IF @@row_count < 1 THEN
      RAISE USING MESSAGE = '{REVOKED}';
    END IF;
    """ for table, scope in tables)

    return script, [_p(name, user_id)]


def _publisher_guard(publisher: dict, plan_id: str) -> tuple[str, list]:
    """S12: quien publica o anula conserva identidad activa, acceso a la organizacion y su rol (o el seguir agregado al plan), al CONFIRMAR. Mismo UPDATE sin cambio de valor que el aprobador.
    Las concesiones solo se leen: quien las cambia desde la app avanza el control de la organizacion (`_lock`)."""

    raised = f"""
    IF @@row_count < 1 THEN
      RAISE USING MESSAGE = '{PUBLISHER_REVOKED}';
    END IF;
    """
    users = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuarios")
    script = f"""
    UPDATE `{users}` SET activo = activo WHERE usuario_id = @publicador AND activo = TRUE;{raised}"""

    if not publisher["super_admin"]:
        links = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuario_organizacion")
        # El rol que se uso: quien administra debe seguir siendolo; quien captura por estar agregado, conservar un rol que escribe.
        allowed = (Role.ADMIN,) if publisher["admin"] else (Role.EDITOR, Role.ADMIN)
        roles = ", ".join(f"'{role.value}'" for role in allowed)
        script += f"""
    UPDATE `{links}` SET activo = activo WHERE usuario_id = @publicador AND activo = TRUE AND organizacion_id = @organizacion AND UPPER(rol) IN ({roles});{raised}"""

    parameters = [_p("publicador", publisher["usuario_id"])]

    if not publisher["admin"]:          # quien no administra debe seguir agregado al plan
        script += f"""
    IF NOT EXISTS (SELECT 1 FROM `{_meta('permissions')}` WHERE organizacion_id = @organizacion AND usuario_id = @publicador
      AND activo = TRUE AND (plan_id IS NULL OR plan_id = @plan)) THEN
      RAISE USING MESSAGE = '{PUBLISHER_REVOKED}';
    END IF;
    """

    return script, parameters


def _source_guard(organization_id: str, sources: list[tuple[str, str]]) -> tuple[str, list]:
    """Publicar frente a retirar la llave del origen: se toman los mismos controles de referencias que el retiro (solo una de las dos transacciones confirma) y se exige, ya bajo
    ellos, que la llave con la que se congelo cada dimension siga declarada."""

    script = rc.lock_steps(rc.control_for(rc.SCOPE_ORGANIZATION, organization_id), [rc.control_for(rc.SCOPE_CATALOG, catalog) for catalog, _ in sources])
    parameters = []

    for index, (catalog, field) in enumerate(sources):
        script += f"""
    IF NOT EXISTS (SELECT 1 FROM `{rc.metadata_base()}.catalogos_campos` WHERE catalogo_id = @origen_{index} AND campo_id = @llave_{index}
      AND clave_referencia = TRUE AND activo = TRUE) THEN
      RAISE USING MESSAGE = '{SOURCE_CHANGED}';
    END IF;
    """
        parameters += [_p(f"origen_{index}", catalog), _p(f"llave_{index}", field)]

    return script, parameters


def _published_sources(cells: tuple) -> list[tuple[str, str]]:
    """(catalogo, campo llave) de las instantaneas que se publican ahora. Anular copia la instantanea anterior y no necesita la llave."""

    found = set()

    for cell in cells:
        if cell.status == op.PUBLISHED:
            for text in cell.snapshots:
                snapshot = json.loads(text)
                found.add((snapshot["catalogo_id"], snapshot["campo_llave_id"]))

    return sorted(found)


def control_revision(organization_id: str) -> int:
    rows = _read(f"SELECT revision FROM `{_meta('control')}` WHERE organizacion_id = @organizacion", [_p("organizacion", organization_id)], organization_id)

    if len(rows) != 1:
        raise op.PlanError("PLAN_CONTROL_MISSING", "La organización no tiene preparados los planes de objetivos.")

    return rows[0]["revision"]


def people(organization_id: str) -> list[dict]:
    """Usuarios activos con vinculo activo a la organizacion, con cualquier rol (tambien quien solo tiene acceso a algun catalogo). Identificador, nombre y si es editor."""

    users = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuarios")
    links = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuario_organizacion")
    return _read(
        f"SELECT u.usuario_id, u.nombre, EXISTS (SELECT 1 FROM `{links}` e WHERE e.usuario_id = u.usuario_id AND e.organizacion_id = @organizacion AND e.activo = TRUE "
        f"AND UPPER(e.rol) = '{Role.EDITOR.value}') AS es_editor FROM `{users}` u WHERE u.activo = TRUE AND EXISTS "
        f"(SELECT 1 FROM `{links}` o WHERE o.usuario_id = u.usuario_id AND o.organizacion_id = @organizacion AND o.activo = TRUE) ORDER BY u.nombre, u.usuario_id",
        [_p("organizacion", organization_id)], organization_id)


def member(organization_id: str, user_id: str) -> dict | None:
    """{"super_admin": bool, "admin": bool, "captures": bool} si el usuario esta activo y tiene acceso a la organizacion; si no, None."""

    users = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuarios")
    links = table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "usuario_organizacion")
    rows = _read(
        f"SELECT u.email, EXISTS (SELECT 1 FROM `{links}` o WHERE o.usuario_id = u.usuario_id AND o.organizacion_id = @organizacion AND o.activo = TRUE) AS vinculado, "
        f"EXISTS (SELECT 1 FROM `{links}` o WHERE o.usuario_id = u.usuario_id AND o.organizacion_id = @organizacion AND o.activo = TRUE AND UPPER(o.rol) = '{Role.ADMIN.value}') AS es_admin, "
        f"EXISTS (SELECT 1 FROM `{links}` o WHERE o.usuario_id = u.usuario_id AND o.organizacion_id = @organizacion AND o.activo = TRUE AND UPPER(o.rol) = '{Role.EDITOR.value}') AS es_editor "
        f"FROM `{users}` u WHERE u.usuario_id = @usuario AND u.activo = TRUE",
        [_p("organizacion", organization_id), _p("usuario", user_id)], organization_id)

    if not rows:
        return None

    super_admin = str(rows[0]["email"] or "").strip().lower() in settings.super_admin_emails_list

    admin = super_admin or bool(rows[0].get("es_admin"))

    return {"super_admin": super_admin, "admin": admin, "captures": admin or bool(rows[0].get("es_editor"))} if super_admin or rows[0]["vinculado"] else None


def grants_at(organization_id: str, plan_id: str | None, user_id: str) -> frozenset:
    """Concesiones de ESE alcance exacto (organizacion o plan), sin heredar."""

    rows = _read(
        f"SELECT capacidad FROM `{_meta('permissions')}` WHERE organizacion_id = @organizacion AND usuario_id = @usuario AND activo = TRUE AND IFNULL(plan_id, '') = IFNULL(@plan, '')",
        [_p("organizacion", organization_id), _p("usuario", user_id), _p("plan", plan_id)], organization_id)
    return frozenset(row["capacidad"] for row in rows)


def destinations(organization_id: str) -> list[tuple[str, str]]:
    rows = _read(f"SELECT proyecto, dataset FROM `{_meta('destinations')}` WHERE organizacion_id = @organizacion AND activo = TRUE",
                 [_p("organizacion", organization_id)], organization_id)
    return [(row["proyecto"], row["dataset"]) for row in rows]


def calendar_table(organization_id: str) -> tuple[bool, str]:
    """(disponible, ruta). Sin la tabla de metadata (migracion pendiente) la funcion se anuncia como no disponible."""

    try:
        rows = _read(f"SELECT tabla FROM `{_calendars()}` WHERE organizacion_id = @organizacion", [_p("organizacion", organization_id)], organization_id)
    except NotFound:
        return False, ""

    return True, rows[0]["tabla"] if rows else ""


def save_calendar_table(organization_id: str, table: str, user_id: str) -> None:
    target = _calendars()
    _write(
        f"MERGE `{target}` t USING (SELECT @organizacion AS organizacion_id) s ON t.organizacion_id = s.organizacion_id "
        "WHEN MATCHED THEN UPDATE SET tabla = @tabla, fecha_actualizacion = CURRENT_TIMESTAMP(), usuario_actualizacion = @usuario "
        "WHEN NOT MATCHED THEN INSERT (organizacion_id, tabla, fecha_actualizacion, usuario_actualizacion) VALUES (@organizacion, @tabla, CURRENT_TIMESTAMP(), @usuario)",
        [_p("organizacion", organization_id), _p("tabla", table), _p("usuario", user_id)], organization_id)


def calendar_rows(table: str, sql: str, start, end, organization_id: str) -> list[dict]:
    job = bigquery_service.client.query(
        sql, job_config=build_job_config(OP_METADATA, query_parameters=[_p("desde", start, "DATE"), _p("hasta", end, "DATE")], organization_id=organization_id),
        external_source=table)
    return [dict(row.items()) for row in job.result()]


def approvers(organization_id: str) -> frozenset:
    rows = _read(f"SELECT usuario_id FROM `{_meta('approvers')}` WHERE organizacion_id = @organizacion AND activo = TRUE", [_p("organizacion", organization_id)], organization_id)
    return frozenset(row["usuario_id"] for row in rows)


def grants(organization_id: str, plan_id: str | None, user_id: str) -> frozenset:
    """Concesiones del usuario: las de toda la organizacion mas las de este plan."""

    rows = _read(
        f"SELECT capacidad FROM `{_meta('permissions')}` WHERE organizacion_id = @organizacion AND usuario_id = @usuario AND activo = TRUE AND (plan_id IS NULL OR plan_id = @plan)",
        [_p("organizacion", organization_id), _p("usuario", user_id), _p("plan", plan_id)], organization_id)
    return frozenset(row["capacidad"] for row in rows)


def granted_plans(organization_id: str, user_id: str) -> frozenset:
    """Planes en los que el usuario tiene alguna concesion (una sola consulta para todo el listado); None = concesion de toda la organizacion."""

    rows = _read(f"SELECT DISTINCT plan_id FROM `{_meta('permissions')}` WHERE organizacion_id = @organizacion AND usuario_id = @usuario AND activo = TRUE",
                 [_p("organizacion", organization_id), _p("usuario", user_id)], organization_id)
    return frozenset(row["plan_id"] for row in rows)


def plan_users(organization_id: str, plan_id: str) -> list[dict]:
    """Quienes estan agregados al plan; `todos` = la concesion es de toda la organizacion."""

    rows = _read(
        f"SELECT usuario_id, LOGICAL_OR(plan_id IS NULL) AS todos FROM `{_meta('permissions')}` WHERE organizacion_id = @organizacion AND activo = TRUE "
        "AND (plan_id IS NULL OR plan_id = @plan) GROUP BY usuario_id",
        [_p("organizacion", organization_id), _p("plan", plan_id)], organization_id)
    return [{"usuario_id": row["usuario_id"], "todos": bool(row["todos"])} for row in rows]


def list_headers(organization_id: str) -> list[dict]:
    return _read(f"SELECT plan_id, nombre, dataset, revision FROM `{_meta('headers')}` WHERE organizacion_id = @organizacion AND activo = TRUE ORDER BY nombre",
                 [_p("organizacion", organization_id)], organization_id)


def header(plan_id: str) -> dict | None:
    rows = bigquery_service.client.query(
        f"SELECT plan_id, organizacion_id, nombre, proyecto, dataset, revision, TO_JSON_STRING(estado) AS estado FROM `{_meta('headers')}` WHERE plan_id = @plan AND activo = TRUE",
        job_config=build_job_config(OP_METADATA, query_parameters=[_p("plan", plan_id)])).result()
    return next((dict(row.items()) for row in rows), None)


def load(found: dict) -> op.Plan:
    organization_id = found["organizacion_id"]
    rows, designated = gather(
        lambda: _read(f"SELECT * FROM `{_ledger(found['proyecto'], found['dataset'])}` WHERE plan_id = @plan", [_p("plan", found["plan_id"])], organization_id),
        lambda: approvers(organization_id))
    return codec.plan_from(found, json.loads(found["estado"]), tuple(codec.cell_from_row(row) for row in rows), designated)


def _events(plan: op.Plan, events: tuple, revision: int, extra: dict | None = None) -> str:
    rows = []

    for index, event in enumerate(events):
        detail = {key: value for key, value in event.items() if key not in ("action", "actor", "plan_id")} | (extra or {})
        identifier = hashlib.sha256(f"{plan.plan_id}|{revision}|{index}".encode()).hexdigest()[:32]
        rows.append({"evento_id": identifier, "accion": event["action"], "usuario_id": event["actor"], "detalle": detail})

    return json.dumps(rows, ensure_ascii=False)


_INSERT_EVENTS = """
    INSERT INTO `{events}` (evento_id, plan_id, organizacion_id, revision, accion, usuario_id, detalle, fecha)
    SELECT JSON_VALUE(e, '$.evento_id'), @plan, @organizacion, @revision, JSON_VALUE(e, '$.accion'), JSON_VALUE(e, '$.usuario_id'), JSON_QUERY(e, '$.detalle'), CURRENT_TIMESTAMP()
    FROM UNNEST(JSON_QUERY_ARRAY(PARSE_JSON(@eventos))) AS e;
"""

_INSERT_CONFIGURATION = """
    INSERT INTO `{configurations}` (plan_id, version, definicion, fecha_creacion, usuario_creacion)
    VALUES (@plan, @version, PARSE_JSON(@definicion), CURRENT_TIMESTAMP(), @usuario);
"""


def create(plan: op.Plan, name: str, normalized: str, user_id: str, control: int) -> None:
    state = codec.state_to(plan)
    script = f"""
    BEGIN TRANSACTION;
    {_lock()}
    IF EXISTS (SELECT 1 FROM `{_meta('headers')}` WHERE organizacion_id = @organizacion AND nombre_normalizado = @normalizado AND activo = TRUE) THEN
      RAISE USING MESSAGE = '{DUPLICATE}';
    END IF;
    INSERT INTO `{_meta('headers')}` (plan_id, organizacion_id, nombre, nombre_normalizado, proyecto, dataset, activo, revision, estado, fecha_creacion, usuario_creacion, fecha_actualizacion)
    VALUES (@plan, @organizacion, @nombre, @normalizado, @proyecto, @destino, TRUE, @revision, PARSE_JSON(@estado), CURRENT_TIMESTAMP(), @usuario, CURRENT_TIMESTAMP());
    {_INSERT_CONFIGURATION.format(configurations=_meta('configurations'))}
    {_INSERT_EVENTS.format(events=_meta('events'))}
    COMMIT TRANSACTION;
    """
    _write(script, [
        _p("plan", plan.plan_id), _p("organizacion", plan.organization_id), _p("nombre", name), _p("normalizado", normalized), _p("control", control, "INT64"), _p("proyecto", plan.project), _p("destino", plan.dataset),
        _p("estado", json.dumps(state, ensure_ascii=False)), _p("usuario", user_id), _p("revision", 1, "INT64"), _p("version", plan.configuration.version, "INT64"),
        _p("definicion", json.dumps(state["configuration"], ensure_ascii=False)), _p("eventos", _events(plan, plan.events, 1)),
    ], plan.organization_id)


def save(before: op.Plan, after: op.Plan, revision: int, user_id: str, control: int, approvers: dict | None = None,
         publisher: dict | None = None) -> None:
    """Escribe la diferencia entre `before` y `after` si la cabecera sigue en `revision`. Sin cambios no escribe nada (repeticion idempotente)."""

    if after == before:
        return

    state = codec.state_to(after)
    batches = {batch.batch_id: batch for batch in after.batches}
    cells = [codec.cell_to_row(cell, batches[cell.batch_id]) for cell in after.cells[len(before.cells):]]
    parameters = [
        _p("plan", after.plan_id), _p("organizacion", after.organization_id), _p("revision", revision + 1, "INT64"), _p("leida", revision, "INT64"), _p("control", control, "INT64"),
        _p("estado", json.dumps(state, ensure_ascii=False)), _p("eventos", _events(after, after.events, revision + 1,
                              {"catalogos": sorted({catalog for catalog, _ in published})} if (published := _published_sources(after.cells[len(before.cells):])) else None)),
    ]
    script = f"""
    BEGIN TRANSACTION;
    {_lock()}
    UPDATE `{_meta('headers')}` SET revision = @revision, estado = PARSE_JSON(@estado), fecha_actualizacion = CURRENT_TIMESTAMP()
    WHERE plan_id = @plan AND organizacion_id = @organizacion AND revision = @leida AND activo = TRUE;
    IF @@row_count != 1 THEN
      RAISE USING MESSAGE = '{CONCURRENT}';
    END IF;
    {_INSERT_EVENTS.format(events=_meta('events'))}
    """

    for index, (approver, super_admin) in enumerate(sorted((approvers or {}).items())):
        guard, extra = _approver_guard(index, approver, super_admin, approver in op.designated_approvers(after))
        script += guard
        parameters += extra

    if publisher is not None:
        guard, extra = _publisher_guard(publisher, after.plan_id)
        script += guard
        parameters += extra

    sources = _published_sources(after.cells[len(before.cells):])

    if sources:
        guard, extra = _source_guard(after.organization_id, sources)
        script += guard
        parameters += extra

    if after.configuration.version != before.configuration.version:
        script += _INSERT_CONFIGURATION.format(configurations=_meta("configurations"))
        parameters += [_p("version", after.configuration.version, "INT64"), _p("definicion", json.dumps(state["configuration"], ensure_ascii=False)), _p("usuario", user_id)]

    if cells:
        script += f"""
    INSERT INTO `{_ledger(after.project, after.dataset)}` (plan_id, organizacion_id, lote_id, periodo, periodo_desde, periodo_hasta, version_calendario, zona_calendario,
      bloque, miembro_1, miembro_2, indicador, version, estado, valor, motivo, publicado_por, aprobado_por, fecha_publicacion,
      instantanea_1, instantanea_2, bloque_nombre, indicador_nombre, organizacion_nombre, plan_nombre)
    SELECT @plan, @organizacion, JSON_VALUE(c, '$.lote_id'), JSON_VALUE(c, '$.periodo'), CAST(JSON_VALUE(c, '$.periodo_desde') AS DATE), CAST(JSON_VALUE(c, '$.periodo_hasta') AS DATE),
      JSON_VALUE(c, '$.version_calendario'), JSON_VALUE(c, '$.zona_calendario'), JSON_VALUE(c, '$.bloque'), JSON_VALUE(c, '$.miembro_1'), JSON_VALUE(c, '$.miembro_2'),
      JSON_VALUE(c, '$.indicador'), CAST(JSON_VALUE(c, '$.version') AS INT64), JSON_VALUE(c, '$.estado'), CAST(JSON_VALUE(c, '$.valor') AS NUMERIC), JSON_VALUE(c, '$.motivo'),
      JSON_VALUE(c, '$.publicado_por'), JSON_VALUE(c, '$.aprobado_por'), CAST(JSON_VALUE(c, '$.fecha_publicacion') AS TIMESTAMP),
      JSON_VALUE(c, '$.instantanea_1'), JSON_VALUE(c, '$.instantanea_2'),
      JSON_VALUE(c, '$.bloque_nombre'), JSON_VALUE(c, '$.indicador_nombre'),
      (SELECT ANY_VALUE(nombre) FROM `{table_ref(settings.google_cloud_project, settings.catalog_manager_dataset, "organizaciones")}` WHERE organizacion_id = @organizacion),
      (SELECT ANY_VALUE(nombre) FROM `{_meta('headers')}` WHERE plan_id = @plan)
    FROM UNNEST(JSON_QUERY_ARRAY(PARSE_JSON(@celdas))) AS c;
    """
        parameters.append(_p("celdas", json.dumps(cells, ensure_ascii=False)))

    _write(script + "\n    COMMIT TRANSACTION;\n", parameters, after.organization_id)


def replace_approvers(organization_id: str, users: frozenset, actor_id: str, control: int) -> None:
    script = f"""
    BEGIN TRANSACTION;
    {_lock()}
    UPDATE `{_meta('approvers')}` SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP(), usuario_actualizacion = @actor WHERE organizacion_id = @organizacion AND activo = TRUE;
    INSERT INTO `{_meta('approvers')}` (organizacion_id, usuario_id, activo, fecha_actualizacion, usuario_actualizacion)
    SELECT @organizacion, u, TRUE, CURRENT_TIMESTAMP(), @actor FROM UNNEST(@usuarios) AS u;
    COMMIT TRANSACTION;
    """
    _write(script, [_p("organizacion", organization_id), _p("actor", actor_id), _p("control", control, "INT64"), bigquery.ArrayQueryParameter("usuarios", "STRING", sorted(users))], organization_id)


def replace_grants(organization_id: str, plan_id: str | None, user_id: str, capabilities: frozenset, actor_id: str, control: int) -> None:
    script = f"""
    BEGIN TRANSACTION;
    {_lock()}
    UPDATE `{_meta('permissions')}` SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP(), usuario_actualizacion = @actor
    WHERE organizacion_id = @organizacion AND usuario_id = @usuario AND activo = TRUE AND IFNULL(plan_id, '') = IFNULL(@plan, '');
    INSERT INTO `{_meta('permissions')}` (organizacion_id, plan_id, usuario_id, capacidad, activo, fecha_actualizacion, usuario_actualizacion)
    SELECT @organizacion, @plan, @usuario, c, TRUE, CURRENT_TIMESTAMP(), @actor FROM UNNEST(@capacidades) AS c;
    COMMIT TRANSACTION;
    """
    _write(script, [_p("organizacion", organization_id), _p("plan", plan_id), _p("usuario", user_id), _p("actor", actor_id), _p("control", control, "INT64"),
                    bigquery.ArrayQueryParameter("capacidades", "STRING", sorted(capabilities))], organization_id)

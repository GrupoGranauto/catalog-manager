"""Operaciones de catalogos con historial por vigencia (H-B; ver docs/catalog-vigencia.md). Orquesta: lecturas, plan PURO (`temporal_versions`), SQL PURO (`temporal_sql`) y ejecucion ATOMICA en BigQuery.

Reglas (H1-H15):
  * una fila por version en la misma tabla; `registro_id` identifica la fila/version y `_entidad_id` (UUID de sistema) la entidad; la clave de negocio (campos `clave_negocio`) es independiente;
  * alta, cambio efectivo y reingreso = transaccion con `ASSERT`; baja y correccion = UNA sentencia atomica condicionada; nunca UPDATE + INSERT sueltos ni MERGE;
  * concurrencia optimista con `expected_version` (un cambio obsoleto es un 409 funcional que NO se reintenta); solo los errores de SERIALIZACION del motor se reintentan, hasta 3 intentos totales con
    espera corta y jitter, sin mutex en memoria; agotados -> `TEMPORAL_SERIALIZATION_CONFLICT` (reintentable a mano);
  * idempotencia: un reintento HTTP de una operacion que ya se aplico no duplica nada (`expected_version` obsoleto / clave existente / ya vigente -> 409); no se usa clave de idempotencia en v1.

Fecha de negocio: DATE en America/Hermosillo (UTC-7 fijo: sin horario de verano).
"""

import random
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery

from app.services import catalog_vigencia as vig
from app.services import temporal_sql
from app.services import temporal_versions as tv
from app.services.bigquery_service import bigquery_service
from app.services import required_enforcement, required_observation
from app.services import reference_guard
from app.services.bq_policy import OP_DETAIL, OP_IMPORT_INSERT, OP_RECORD_INSERT
from app.services.catalog_service import INTERNAL_COLUMNS, catalog_service, is_calculated, sql_type
from app.services.field_limits import prepare_field_value
from app.services.ftp_service import UnsafeFtpFilename, safe_filename
from app.utils.sql_identifiers import quote_column

HERMOSILLO = timezone(timedelta(hours=-7), "America/Hermosillo")
MAX_ATTEMPTS = 3                 # 1 ejecucion + 2 reintentos (H15)
BACKOFF_BASE_SECONDS = 0.4       # espera corta con jitter: base * intento * U(0.5, 1.5)


def today(now: datetime | None = None) -> date:
    """Hoy en America/Hermosillo."""

    return (now or datetime.now(timezone.utc)).astimezone(HERMOSILLO).date()


def parse_date(value, name: str) -> date:
    """Fecha ISO `YYYY-MM-DD` (o `date`). Cualquier otra cosa: TEMPORAL_INPUT_INVALID. Un `datetime` o un texto con hora NO se acepta (la vigencia es un DATE)."""

    if isinstance(value, date) and not isinstance(value, datetime):
        return value

    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass

    raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, f"{name} debe ser una fecha con formato AAAA-MM-DD.")


def parse_expected_version(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, "expected_version es obligatorio y debe ser un entero positivo.")

    return value


# --- reintento (H15) -------------------------------------------------------------------------------------------------------------------------------------------------------------------

def run_with_retry(operation, *, attempts: int = MAX_ATTEMPTS, sleep=time.sleep, jitter=random.uniform):
    """Ejecuta `operation()` y reintenta UNICAMENTE si el error del motor esta clasificado como SERIALIZACION (`classify_engine_error`). Un conflicto funcional (ASSERT), cualquier otro error y los
    errores de policy se propagan al instante. Agotados los intentos -> `TEMPORAL_SERIALIZATION_CONFLICT`."""

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except google_exceptions.GoogleAPICallError as error:
            kind = tv.classify_engine_error(str(error))

            if kind != tv.ENGINE_SERIALIZATION:
                raise

            if attempt >= attempts:
                raise vig.TemporalRejection(vig.TEMPORAL_SERIALIZATION_CONFLICT) from error

            sleep(BACKOFF_BASE_SECONDS * attempt * jitter(0.5, 1.5))


def translate_engine_error(error: Exception) -> Exception:
    """Un `ASSERT` fallido del motor = conflicto funcional/invariante, con codigo estable; cualquier otro error se devuelve igual."""

    message = str(error)

    if not isinstance(error, google_exceptions.GoogleAPICallError) or tv.classify_engine_error(message) != tv.ENGINE_CONFLICT:
        return error

    name = tv.assert_name(message)

    if name == tv.ASSERT_ENTITY_EXISTS:
        return vig.TemporalRejection(vig.TEMPORAL_ENTITY_EXISTS)

    if name in (tv.ASSERT_CONFLICT, tv.ASSERT_VERSION_DUPLICATE):
        return vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)

    return vig.TemporalRejection(vig.TEMPORAL_INVARIANT_VIOLATION, reason=name)


REJECTION_CODES = {
    tv.REJECT_STALE_VERSION: vig.TEMPORAL_VERSION_CONFLICT,
    tv.REJECT_NO_OPEN_VERSION: vig.TEMPORAL_ALREADY_CLOSED,
    tv.REJECT_ALREADY_OPEN: vig.TEMPORAL_ALREADY_OPEN,
    tv.REJECT_EFFECTIVE_NOT_AFTER_START: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
    tv.REJECT_HISTORY_INSERT_NOT_SUPPORTED: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
    tv.REJECT_BAJA_BEFORE_START: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
    tv.REJECT_REACTIVATION_OVERLAPS: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
    tv.REJECT_FUTURE_TOO_FAR: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
    tv.REJECT_NO_CHANGES: vig.TEMPORAL_INPUT_INVALID,
    tv.REJECT_BUSINESS_KEY_EMPTY: vig.TEMPORAL_INPUT_INVALID,
    tv.REJECT_ENTITY_EXISTS: vig.TEMPORAL_ENTITY_EXISTS,
    tv.REJECT_EMPTY_ENTITY: vig.TEMPORAL_ENTITY_NOT_FOUND,
}


def rejection_for(rejection: tv.Rejection) -> vig.TemporalRejection:
    """Rechazo estructurado del modulo puro -> codigo estable HTTP."""

    return vig.TemporalRejection(REJECTION_CODES.get(rejection.reason, vig.TEMPORAL_INVARIANT_VIOLATION), reason=rejection.reason)


def with_photo(catalog: dict, fields: list[dict], values: dict) -> dict:
    """Fotos en un historico: FOTO nunca se captura ni se sube; es el nombre de archivo que trae el campo que nombra la imagen (el archivo se coloca directo en la carpeta del catalogo)."""

    naming = str(catalog.get("campo_nombre_imagen") or "").upper()
    image = next((f["nombre_campo"] for f in fields if str(f["tipo"]).upper() == "IMAGEN"), None)
    source = next((name for name in values if str(name).upper() == naming), None)

    if not catalog.get("permite_imagenes") or image is None or source is None:
        return values

    text = str(values[source] or "").strip()

    try:
        photo = safe_filename(text) if text else None
    except UnsafeFtpFilename:
        photo = None

    return {**values, image: photo}


class TemporalService:
    # --- contexto -----------------------------------------------------------------------------------------------------------------------------------------------------------------

    def context(self, catalog_id: str) -> dict:
        """Catalogo, campos y referencias de un catalogo HISTORICO con tabla fisica administrada y sincronizada (409 `table_out_of_sync` si faltan columnas)."""

        catalog = catalog_service.get_catalog(catalog_id)

        if not vig.is_historic(catalog):
            raise vig.TemporalRejection(vig.TEMPORAL_NOT_HISTORIC)

        fields = catalog_service.get_catalog_fields(catalog_id)
        normal = [f for f in fields if not is_calculated(f)]
        table_ref = catalog_service._table_ref(catalog)
        catalog_service.assert_physical_columns(
            catalog, ["registro_id", *tv.TECHNICAL_COLUMNS, *[f["nombre_campo"] for f in normal], *INTERNAL_COLUMNS],
        )

        return {
            "catalog": catalog,
            "fields": fields,
            "normal": normal,
            "table": f"`{table_ref}`",
            "keys": [f for f in normal if f.get("clave_negocio") is True],
            "versioned": [f for f in normal if f.get("versionado") is True],
        }

    @staticmethod
    def _lock_table() -> str:
        """Fila del catalogo en la metadata: bloqueo de las altas del catalogo (ver temporal_sql)."""

        from app.config import settings

        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`"

    @staticmethod
    def _param(name: str, kind: str, value):
        return bigquery.ScalarQueryParameter(name, kind, value)

    def _query(self, ctx: dict, sql: str, params: list, *, write: bool = False, operation: str | None = None):
        config = catalog_service._data_job_config(operation or (OP_RECORD_INSERT if write else OP_DETAIL), ctx["catalog"], params, kind="dml" if write else "read")

        return bigquery_service.client.query(sql, job_config=config)

    # --- lectura de versiones ---------------------------------------------------------------------------------------------------------------------------------------------

    def read_versions(self, ctx: dict, entidad_id: str) -> list[dict]:
        rows = self._query(ctx, temporal_sql.select_versions(ctx["table"]), [self._param("entidad_id", "STRING", entidad_id)]).result()

        return [dict(row.items()) for row in rows]

    @staticmethod
    def to_versions(rows: list[dict]) -> list[tv.Version]:
        return [tv.Version(r[tv.COL_ENTITY], int(r[tv.COL_VERSION]), r[tv.COL_FROM], r[tv.COL_TO], r.get("registro_id")) for r in rows]

    def _require_entity(self, ctx: dict, entidad_id: str) -> list[dict]:
        rows = self.read_versions(ctx, entidad_id)

        if not rows:
            raise vig.TemporalRejection(vig.TEMPORAL_ENTITY_NOT_FOUND)

        return rows

    # --- valores de negocio ------------------------------------------------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _validate_values(ctx: dict, values: dict, *, require_all: bool) -> dict:
        """Valores de campos NORMALES conocidos: sin calculados, sin imagenes, sin columnas tecnicas, con los limites de entrada. `require_all`: tambien los obligatorios."""

        by_name = {f["nombre_campo"]: f for f in ctx["normal"]}

        if not isinstance(values, dict):
            raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID)

        for key in values:
            if tv.is_technical_column(key):
                raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, "Las columnas de vigencia las administra el sistema.")

            if key not in by_name:
                if any(is_calculated(f) and f["nombre_campo"] == key for f in ctx["fields"]):
                    raise HTTPException(status_code=400, detail=f"El campo {key} es calculado y no admite captura manual")

                raise HTTPException(status_code=400, detail=f"Campo no permitido: {key}")

            if str(by_name[key]["tipo"]).upper() == "IMAGEN":
                raise vig.TemporalRejection(vig.TEMPORAL_IMAGES_NOT_SUPPORTED)

        if require_all:
            for name, field in by_name.items():
                if field["obligatorio"] and values.get(name) is None:
                    raise HTTPException(status_code=400, detail=f"Campo obligatorio faltante: {name}")

        return {key: prepare_field_value(by_name[key], value) for key, value in values.items()}

    def _biz_sql(self, ctx: dict, values: dict):
        """(columnas citadas, parametros `@field_n`, QueryParameters) de los valores de negocio, en el orden logico de los campos."""

        columns, names, params = [], [], []

        for field in ctx["normal"]:
            name = field["nombre_campo"]

            if name not in values:
                continue

            param = f"field_{len(columns)}"
            columns.append(quote_column(name))
            names.append(f"@{param}")
            params.append(self._param(param, sql_type(str(field["tipo"]).upper()), values[name]))

        return columns, names, params

    def _key_matches(self, ctx: dict, values: dict):
        """Condiciones `col IS NOT DISTINCT FROM @key_n` de la clave de negocio + sus QueryParameters; `Rejection` si falta una parte."""

        names = [f["nombre_campo"] for f in ctx["keys"]]
        key = tv.business_key(values, names)

        if isinstance(key, tv.Rejection):
            return [], [], key

        matches, params = [], []

        for index, field in enumerate(ctx["keys"]):
            param = f"key_{index}"
            matches.append(f"{quote_column(field['nombre_campo'])} IS NOT DISTINCT FROM @{param}")
            params.append(self._param(param, sql_type(str(field["tipo"]).upper()), key[index]))

        return matches, params, key

    @staticmethod
    def _guard_values(plan, values: dict, *, creating: bool) -> tuple[dict, tuple | None, dict]:
        """CAT-LOOKUP etapa 2: (valores normalizados, (llave, entidad) de un alta, {campo_id: referencia})."""

        values, normalized = reference_guard.clean_input(plan, values, creating=creating)
        key = None

        if plan.key is not None:
            norm = normalized.pop(plan.key.campo_id, None)
            key = (norm, reference_guard.historic_entity(values.get(plan.key.nombre_campo))) if norm is not None and creating else None

        return values, key, normalized

    # --- operaciones -----------------------------------------------------------------------------------------------------------------------------------------------------------------

    def create_entity(self, catalog_id: str, values: dict, user: str, effective_date=None) -> dict:
        """Alta de una entidad nueva: `_entidad_id` UUID, `_version = 1`, `_vigencia_desde = fecha efectiva` (por omision hoy), `_vigencia_hasta = NULL`."""

        ctx = self.context(catalog_id)
        values = dict(values or {})
        desde = parse_date(effective_date, "fecha_efectiva") if effective_date is not None else None
        start = ctx["catalog"].get("campo_fecha_inicio")

        # Historico automatico: la fecha inicial del registro ES el inicio de su primera version.
        if start:
            if values.get(start) not in (None, ""):
                own = parse_date(values[start], start)

                if desde is not None and desde != own:
                    raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, f"fecha_efectiva y {start} no coinciden.")

                desde = own

            desde = desde or today()

            if not vig.EFFECTIVE_DATE_MIN <= desde <= vig.EFFECTIVE_DATE_MAX:
                raise vig.TemporalRejection(vig.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha inicial está fuera del rango permitido.")

            values[start] = desde.isoformat()

        desde = desde or today()
        required_observation.observe_create("historic_create", catalog_id, ctx["normal"], values or {})        # E1: solo registra
        required_enforcement.check_create(ctx["normal"], values or {})        # D2: solo con REQUIRED_FIELD_ENFORCEMENT=on
        values = dict(self._validate_values(ctx, values or {}, require_all=True))
        guard_plan = reference_guard.involved_plan(ctx["catalog"])
        new_key, refs = None, {}

        if guard_plan is not None:
            values, new_key, refs = self._guard_values(guard_plan, values, creating=True)

        matches, key_params, key = self._key_matches(ctx, values)

        if isinstance(key, tv.Rejection):
            raise rejection_for(key)

        # Comprobacion previa (mensaje claro); la garantia real es el ASSERT dentro de la transaccion.
        found = list(self._query(ctx, temporal_sql.select_entities_by_key(ctx["table"], matches), key_params).result())

        if found:
            raise vig.TemporalRejection(vig.TEMPORAL_ENTITY_EXISTS)

        plan = tv.plan_create(str(uuid.uuid4()), desde)
        values = with_photo(ctx["catalog"], ctx["normal"], values)
        columns, names, params = self._biz_sql(ctx, values)
        sql = temporal_sql.create_script(ctx["table"], columns, names, matches, self._lock_table())
        base = [
            self._param("entidad_id", "STRING", plan.entidad_id), self._param("effective_date", "DATE", desde),
            self._param("new_registro_id", "STRING", str(uuid.uuid4())), self._param("usuario", "STRING", user),
            self._param("catalogo_id", "STRING", catalog_id),
        ]

        guard = reference_guard.guard_historic(guard_plan, sql, new_key=new_key, refs=refs) if guard_plan is not None else None
        self._execute_script(ctx, guard.text() if guard else sql, base + params + key_params, guard=guard)

        return {"status": "ok", "message": "Registro creado correctamente", "entidad_id": plan.entidad_id, "version": 1, "vigencia_desde": desde.isoformat()}

    def change(self, catalog_id: str, entidad_id: str, values: dict, effective_date, expected_version, user: str) -> dict:
        """Cambio efectivo (nueva vigencia): cierra la version abierta y crea la siguiente con los valores vigentes + los cambios. Solo con campos versionados (un cambio sin ninguno es una
        correccion) y sin tocar la clave de negocio."""

        ctx = self.context(catalog_id)
        effective = parse_date(effective_date, "fecha_efectiva")
        expected = parse_expected_version(expected_version)
        values = self._validate_values(ctx, dict(values or {}), require_all=False)
        guard_plan = reference_guard.involved_plan(ctx["catalog"])
        refs = {}

        if guard_plan is not None:
            values, _, refs = self._guard_values(guard_plan, values, creating=False)

        rows = self._require_entity(ctx, entidad_id)
        plan = tv.plan_change(self.to_versions(rows), effective, expected, today())

        if isinstance(plan, tv.Rejection):
            raise rejection_for(plan)

        current = next(r for r in rows if r[tv.COL_TO] is None)
        required_observation.observe_update("historic_new_version", catalog_id, ctx["normal"], values, current)        # E1: solo registra
        required_enforcement.check_update(ctx["normal"], values, current)        # D2
        key_names = {f["nombre_campo"] for f in ctx["keys"]}

        if any(name in key_names and values[name] != current.get(name) for name in values):
            raise vig.TemporalRejection(vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)

        versioned = [f["nombre_campo"] for f in ctx["versioned"]]
        changed = tv.changed_fields(current, values)

        if not changed or tv.classify_edit(changed, versioned) == tv.EDIT_CORRECTION:
            raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, "Un cambio de vigencia debe modificar al menos un campo versionado.", reason=tv.REJECT_NO_CHANGES)

        merged = {f["nombre_campo"]: values.get(f["nombre_campo"], current.get(f["nombre_campo"])) for f in ctx["normal"]}
        merged = with_photo(ctx["catalog"], ctx["normal"], merged)
        columns, names, params = self._biz_sql(ctx, merged)
        sql = temporal_sql.change_script(ctx["table"], columns, names)
        base = [
            self._param("entidad_id", "STRING", entidad_id), self._param("expected_version", "INT64", expected),
            self._param("effective_date", "DATE", effective), self._param("new_registro_id", "STRING", str(uuid.uuid4())),
            self._param("usuario", "STRING", user),
        ]

        guard = reference_guard.guard_historic(guard_plan, sql, refs=refs) if guard_plan is not None else None
        self._execute_script(ctx, guard.text() if guard else sql, base + params, guard=guard)

        return {
            "status": "ok", "message": "Nueva vigencia creada correctamente", "entidad_id": entidad_id, "version": plan.insert.version,
            "vigencia_desde": effective.isoformat(), "changed_fields": changed,
        }

    def close(self, catalog_id: str, entidad_id: str, fecha_baja, expected_version, user: str) -> dict:
        """Baja: cierra la version abierta. `fecha_baja` es el ULTIMO dia en vigor (inclusive); se guarda `_vigencia_hasta = fecha_baja + 1 dia`. No hay DELETE ni version nueva."""

        ctx = self.context(catalog_id)
        baja = parse_date(fecha_baja, "fecha_baja")
        expected = parse_expected_version(expected_version)
        rows = self._require_entity(ctx, entidad_id)
        plan = tv.plan_close(self.to_versions(rows), baja, expected)

        if isinstance(plan, tv.Rejection):
            raise rejection_for(plan)

        params = [
            self._param("entidad_id", "STRING", entidad_id), self._param("expected_version", "INT64", expected),
            self._param("hasta_date", "DATE", plan.close_hasta), self._param("usuario", "STRING", user),
        ]

        guard_plan = reference_guard.involved_plan(ctx["catalog"])

        if guard_plan is not None and guard_plan.key is not None:
            # CAT-LOOKUP etapa 2 (CL-06): el cierre de una entidad ORIGEN se hace bajo los controles y se rechaza (409 REFERENCE_IN_USE) si su llave esta referenciada.
            guard = reference_guard.guard_historic(guard_plan, reference_guard.historic_close_sql(temporal_sql.close_statement(ctx["table"])), closing_param="@entidad_id")

            try:
                self._execute_script(ctx, guard.text(), params, guard=guard)
            except google_exceptions.GoogleAPICallError as error:
                if reference_guard.CLOSE_CONFLICT_MARK in str(error):
                    raise vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT) from error

                raise

            return {"status": "ok", "message": "Baja registrada correctamente", "entidad_id": entidad_id, "version": expected,
                    "fecha_baja": baja.isoformat(), "vigencia_hasta": plan.close_hasta.isoformat()}

        def run():
            job = self._query(ctx, temporal_sql.close_statement(ctx["table"]), params, write=True)
            job.result()

            return job.num_dml_affected_rows

        try:
            affected = run_with_retry(run)
        except HTTPException:
            raise
        except Exception as error:                                # noqa: BLE001
            raise translate_engine_error(error) from error

        if affected != 1:
            raise vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)

        return {"status": "ok", "message": "Baja registrada correctamente", "entidad_id": entidad_id, "version": expected,
                "fecha_baja": baja.isoformat(), "vigencia_hasta": plan.close_hasta.isoformat()}

    def reactivate(self, catalog_id: str, entidad_id: str, fecha_inicio, expected_version, user: str, values: dict | None = None) -> dict:
        """Reingreso: nueva version de la MISMA entidad (`_version = ultima + 1`) desde `fecha_inicio`, con los valores de la ultima version y los cambios indicados."""

        ctx = self.context(catalog_id)
        desde = parse_date(fecha_inicio, "fecha_inicio")
        expected = parse_expected_version(expected_version)
        values = self._validate_values(ctx, dict(values or {}), require_all=False)
        rows = self._require_entity(ctx, entidad_id)
        last = rows[-1]

        if expected != int(last[tv.COL_VERSION]):
            raise vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)

        required_observation.observe_update("historic_reactivate", catalog_id, ctx["normal"], values, last)        # E1: solo registra
        required_enforcement.check_update(ctx["normal"], values, last)        # D2
        key_names = {f["nombre_campo"] for f in ctx["keys"]}

        if any(name in key_names and values[name] != last.get(name) for name in values):
            raise vig.TemporalRejection(vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)

        plan = tv.plan_reactivate(self.to_versions(rows), desde)

        if isinstance(plan, tv.Rejection):
            raise rejection_for(plan)

        merged = {f["nombre_campo"]: values.get(f["nombre_campo"], last.get(f["nombre_campo"])) for f in ctx["normal"]}
        guard_plan = reference_guard.involved_plan(ctx["catalog"])
        refs = {}

        if guard_plan is not None:
            # El reingreso vuelve a activar la entidad: TODAS sus referencias (las heredadas tambien) deben existir y estar activas.
            merged, _, refs = self._guard_values(guard_plan, merged, creating=False)

        merged = with_photo(ctx["catalog"], ctx["normal"], merged)
        columns, names, params = self._biz_sql(ctx, merged)
        sql = temporal_sql.reactivate_script(ctx["table"], columns, names)
        base = [
            self._param("entidad_id", "STRING", entidad_id), self._param("new_version", "INT64", plan.insert.version), self._param("expected_version", "INT64", expected),
            self._param("effective_date", "DATE", desde), self._param("new_registro_id", "STRING", str(uuid.uuid4())),
            self._param("usuario", "STRING", user),
        ]

        guard = reference_guard.guard_historic(guard_plan, sql, refs=refs) if guard_plan is not None else None
        self._execute_script(ctx, guard.text() if guard else sql, base + params, guard=guard)

        return {"status": "ok", "message": "Reingreso registrado correctamente", "entidad_id": entidad_id, "version": plan.insert.version, "vigencia_desde": desde.isoformat()}

    def import_entities(self, ctx: dict, rows: list[dict], effective_date: date, user: str, row_numbers: list[int] | None = None, dates: list[date] | None = None, dry_run: bool = False) -> dict:
        """Importacion inicial atomica (H-C): `rows` = valores de negocio por fila (`{nombre_campo: valor}`, ya validados y SIN duplicados de clave en el archivo). Crea una entidad nueva por fila, todas con
        `_version = 1`, `_vigencia_desde = effective_date`, `_vigencia_hasta = NULL`, en UNA transaccion; si una clave ya existe en la tabla -> TEMPORAL_ENTITY_EXISTS y no se escribe nada."""

        names = [f["nombre_campo"] for f in ctx["normal"]]
        key_indexes = [names.index(f["nombre_campo"]) for f in ctx["keys"]]
        kinds = [sql_type(str(f["tipo"]).upper()) for f in ctx["normal"]]
        biz_columns = [quote_column(name) for name in names]
        structs = []
        guard_plan = reference_guard.involved_plan(ctx["catalog"])
        import_pairs, import_rows = [], []

        if guard_plan is not None:
            problems, cleaned = [], []

            for index, values in enumerate(rows):
                row_label = row_numbers[index] if row_numbers else index + 2          # numero de fila del archivo (la 1 es el encabezado)

                try:
                    values, new_key, refs = self._guard_values(guard_plan, dict(values), creating=True)
                except HTTPException as error:
                    problems.append(f"Fila {row_label}: {getattr(error, 'detail', {}).get('message', 'valor de llave no válido') if isinstance(error.detail, dict) else error.detail}")
                    continue

                if new_key is not None:
                    import_pairs.append(new_key)

                import_rows.append({"row": row_label, "refs": refs})
                cleaned.append(values)

            if problems:
                raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_IMPORT_REJECTED, errors=problems[:100], filas_rechazadas=len(problems))

            seen = {}

            for item, (key, _) in zip(import_rows, import_pairs) if len(import_pairs) == len(import_rows) else []:
                first = seen.setdefault(key, item["row"])

                if first != item["row"]:
                    problems.append(f"Fila {item['row']}: la llave se repite en el archivo (fila {first})")

            if problems:
                raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_IMPORT_REJECTED, errors=problems[:100], filas_rechazadas=len(problems))

            problems = reference_guard.import_problems(guard_plan, [{"row": item["row"], "registro_id": entity, "key": key, "refs": item["refs"]}
                                                                    for item, (key, entity) in zip(import_rows, import_pairs)] if import_pairs else
                                                       [{"row": item["row"], "registro_id": None, "key": None, "refs": item["refs"]} for item in import_rows])

            if problems:
                raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_IMPORT_REJECTED, errors=problems[:100], filas_rechazadas=len(problems))

            rows = cleaned

        if dry_run:          # vista previa: las comprobaciones de arriba son de solo lectura; no se escribe nada
            return {"entities": len(rows), "effective_date": effective_date.isoformat()}

        for index, values in enumerate(rows):
            values = with_photo(ctx["catalog"], ctx["normal"], values)
            fields = [self._param("entidad_id", "STRING", str(uuid.uuid4())), self._param("registro_id", "STRING", str(uuid.uuid4()))]
            fields += [self._param(f"f{i}", kinds[i], values.get(name)) for i, name in enumerate(names)]

            if dates is not None:          # historico automatico: cada fila empieza en SU fecha
                fields.append(self._param("fd", "DATE", dates[index]))

            structs.append(bigquery.StructQueryParameter(None, *fields))

        sql = temporal_sql.import_script(
            ctx["table"], biz_columns, [f"r.f{i}" for i in range(len(names))], [(biz_columns[i], f"r.f{i}") for i in key_indexes], self._lock_table(),
            **({"from_expr": "r.fd"} if dates is not None else {}),
        )
        params = [
            bigquery.ArrayQueryParameter("rows", "STRUCT", structs), self._param("effective_date", "DATE", effective_date),
            self._param("usuario", "STRING", user), self._param("catalogo_id", "STRING", ctx["catalog"]["catalogo_id"]),
        ]

        guard = reference_guard.guard_historic(guard_plan, sql, import_pairs=import_pairs, import_rows=import_rows) if guard_plan is not None else None
        self._execute_script(ctx, guard.text() if guard else sql, params, operation=OP_IMPORT_INSERT, guard=guard)

        return {"entities": len(rows), "effective_date": effective_date.isoformat()}

    def all_versions(self, ctx: dict) -> list[dict]:
        return [dict(row.items()) for row in self._query(ctx, f"SELECT * FROM {ctx['table']}", []).result()]

    def sync_guard_plan(self, ctx: dict):
        """Plan de guardas para actualizar con un archivo. Un catalogo en modo protegido escribe bajo su control; con llave o con referencias la actualizacion por archivo aun no
        comprueba esa integridad, asi que se rechaza (tambien en la revision previa)."""

        guard_plan = reference_guard.involved_plan(ctx["catalog"])

        if guard_plan is not None and (guard_plan.key is not None or guard_plan.refs or guard_plan.incoming):
            raise vig.TemporalRejection(vig.TEMPORAL_IMPORT_NOT_SUPPORTED)

        return guard_plan

    def sync_entities(self, ctx: dict, plan: dict, user: str) -> None:
        """Escribe el plan de `historic_sync.plan_sync` en UNA transaccion (todo o nada)."""

        guard_plan = self.sync_guard_plan(ctx)

        if not (plan["rows"] or plan["closes"] or plan["fixes"]):
            return

        names = [f["nombre_campo"] for f in ctx["normal"]]
        kinds = [sql_type(str(f["tipo"]).upper()) for f in ctx["normal"]]
        columns = [quote_column(name) for name in names]

        def values_of(item):
            values = with_photo(ctx["catalog"], ctx["normal"], item["values"])

            return [self._param(f"f{i}", kinds[i], values.get(name)) for i, name in enumerate(names)]

        params = [self._param("usuario", "STRING", user), self._param("catalogo_id", "STRING", ctx["catalog"]["catalogo_id"])]

        if plan["rows"]:
            params.append(bigquery.ArrayQueryParameter("rows", "STRUCT", [bigquery.StructQueryParameter(
                None, self._param("entidad_id", "STRING", item["entidad_id"]), self._param("registro_id", "STRING", str(uuid.uuid4())),
                self._param("version", "INT64", item["version"]), self._param("desde", "DATE", item["desde"]), self._param("hasta", "DATE", item["hasta"]), *values_of(item),
            ) for item in plan["rows"]]))

        if plan["closes"]:
            params.append(bigquery.ArrayQueryParameter("closes", "STRUCT", [bigquery.StructQueryParameter(
                None, self._param("entidad_id", "STRING", item["entidad_id"]), self._param("version", "INT64", item["version"]), self._param("hasta", "DATE", item["hasta"]),
            ) for item in plan["closes"]]))

        if plan["fixes"]:
            params.append(bigquery.ArrayQueryParameter("fixes", "STRUCT", [bigquery.StructQueryParameter(
                None, self._param("registro_id", "STRING", item["registro_id"]), *values_of(item),
            ) for item in plan["fixes"]]))

        sql = temporal_sql.sync_script(
            ctx["table"], columns, [quote_column(f["nombre_campo"]) for f in ctx["keys"]], self._lock_table(),
            has_rows=bool(plan["rows"]), has_closes=bool(plan["closes"]), has_fixes=bool(plan["fixes"]),
        )
        guard = reference_guard.guard_historic(guard_plan, sql) if guard_plan is not None else None
        self._execute_script(ctx, guard.text() if guard else sql, params, operation=OP_IMPORT_INSERT, guard=guard)

    def _execute_script(self, ctx: dict, sql: str, params: list, operation: str | None = None, guard=None) -> None:
        def run():
            self._query(ctx, sql, params, write=True, **({"operation": operation} if operation else {})).result()

        try:
            if guard is not None:
                # CAT-LOOKUP etapa 2: transaccion con controles; la misma politica de reintento acotado (3, espera aleatoria) y los rechazos de referencias.
                reference_guard.execute(guard, lambda: catalog_service._data_job_config(operation or OP_RECORD_INSERT, ctx["catalog"], params, kind="dml"))
            else:
                run_with_retry(run)
        except HTTPException:
            raise
        except Exception as error:                                # noqa: BLE001
            raise translate_engine_error(error) from error

    # --- correccion --------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def classify_correction(self, catalog_id: str, registro_id: str, data: dict) -> dict:
        """Antes de corregir: contexto + fila objetivo + ¿version cerrada? (exige MANAGE_CATALOG) + validacion de campos. Devuelve `{ctx, row, closed, changed}`; lanza `TEMPORAL_VERSION_REQUIRED` si
        cambia un campo versionado y `TEMPORAL_KEY_CHANGE_NOT_ALLOWED` si cambia la clave."""

        ctx = self.context(catalog_id)
        rows = list(self._query(ctx, temporal_sql.select_version_by_record(ctx["table"]), [self._param("registro_id", "STRING", registro_id)]).result())

        if not rows:
            raise vig.TemporalRejection(vig.TEMPORAL_ENTITY_NOT_FOUND)

        row = dict(rows[0].items())
        data = self._validate_values(ctx, dict(data or {}), require_all=False)
        start = ctx["catalog"].get("campo_fecha_inicio")
        current = row if not start else {name: value.isoformat() if isinstance(value, date) else value for name, value in row.items()}
        changed = tv.changed_fields(current, data)
        key_names = {f["nombre_campo"] for f in ctx["keys"]}

        if start and start in changed:
            raise vig.TemporalRejection(vig.TEMPORAL_INPUT_INVALID, f"{start} es la fecha inicial del registro y no se modifica.")

        if any(name in key_names for name in changed):
            raise vig.TemporalRejection(vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)

        new_version = False

        if tv.classify_edit(changed, [f["nombre_campo"] for f in ctx["versioned"]]) == tv.EDIT_VERSIONED_CHANGE:
            # Historico automatico: sobre la version ABIERTA, cambiar el disparador crea la version de hoy; si la abierta ya empieza hoy (o despues) se corrige en sitio.
            if not start or row[tv.COL_TO] is not None:
                raise vig.TemporalRejection(vig.TEMPORAL_VERSION_REQUIRED)

            new_version = row[tv.COL_FROM] < today()

        closed = row[tv.COL_TO] is not None and row[tv.COL_TO] <= today()

        return {"ctx": ctx, "row": row, "closed": closed, "changed": changed, "data": data, "new_version": new_version}

    def correct(self, catalog_id: str, registro_id: str, data: dict, user: str, classified: dict | None = None, before_overwrite=None) -> dict:
        """Correccion en sitio de campos NO versionados de UNA version (no crea version). Reutiliza `update_record` (mismas validaciones y limites)."""

        classified = classified or self.classify_correction(catalog_id, registro_id, data)

        if not classified["changed"]:
            return {"status": "ok", "message": "Sin cambios", "registro_id": registro_id, "changed_fields": []}

        row = classified["row"]
        ctx_catalog = classified["ctx"]["catalog"]
        naming = str(ctx_catalog.get("campo_nombre_imagen") or "").upper()

        if any(name.upper() == naming for name in classified["changed"]) and not classified.get("new_version"):          # al corregir el nombre, la foto lo sigue
            photo = with_photo(ctx_catalog, classified["ctx"]["normal"], dict(classified["data"]))
            added = [name for name in photo if name not in classified["data"]]
            classified = {**classified, "data": photo, "changed": [*classified["changed"], *added]}

        if classified.get("new_version"):
            changes = {name: classified["data"][name] for name in classified["changed"]}
            result = self.change(catalog_id, row[tv.COL_ENTITY], changes, today().isoformat(), int(row[tv.COL_VERSION]), user)

            return {**result, "new_version": True}

        # D2: antes de registrar los valores anteriores (una correccion rechazada no deja constancia de un cambio que no ocurrio). `update_record` lo comprueba igual.
        required_enforcement.check_update(classified["ctx"]["normal"], classified["data"], row)

        # Historico automatico: la correccion en sitio sobrescribe la version, asi que los valores anteriores se registran ANTES (si no se pueden registrar, `before_overwrite` aborta la escritura).
        if classified["ctx"]["catalog"].get("campo_fecha_inicio") and before_overwrite:
            before_overwrite([(name, row.get(name), classified["data"][name]) for name in classified["changed"]], {"entity_id": row[tv.COL_ENTITY], "version": int(row[tv.COL_VERSION])})

        result = catalog_service.update_record(catalog_id=catalog_id, registro_id=registro_id, data=classified["data"], user=user, current_record=row, _temporal=True)

        result["changed_fields"] = classified["changed"]
        result["version"] = int(classified["row"][tv.COL_VERSION])
        result["entidad_id"] = classified["row"][tv.COL_ENTITY]

        return result

    # --- historial ---------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def is_superseded(self, catalog_id: str, record) -> bool:
        """True si `record` es una version ANTERIOR (cerrada y con otra posterior de la misma entidad). La vigente, las programadas y la baja vigente no lo son."""

        until = record.get(tv.COL_TO) if isinstance(record, dict) else None

        if until is None or until > today():
            return False

        rows = self._require_entity(self.context(catalog_id), record[tv.COL_ENTITY])

        return int(record[tv.COL_VERSION]) < max(int(row[tv.COL_VERSION]) for row in rows)

    def history(self, catalog_id: str, entidad_id: str, full: bool = True) -> dict:
        """Versiones de la entidad en orden, con fechas (la baja visible es el ULTIMO dia en vigor) y los campos de negocio. `vigente` = en vigor hoy; `futura` = empieza despues de hoy.

        Sin `full` (quien no puede ver el historial) solo va la situacion actual: la version en vigor y las programadas o, si no hay ninguna, la baja vigente."""

        ctx = self.context(catalog_id)
        rows = self._require_entity(ctx, entidad_id)
        now = today()
        names = [f["nombre_campo"] for f in ctx["normal"]]
        versions = []

        for row in rows:
            version = tv.Version(row[tv.COL_ENTITY], int(row[tv.COL_VERSION]), row[tv.COL_FROM], row[tv.COL_TO])
            versions.append({
                "registro_id": row.get("registro_id"),
                "version": version.version,
                "vigencia_desde": version.desde.isoformat(),
                "vigencia_hasta": version.hasta.isoformat() if version.hasta else None,
                "fecha_baja": tv.baja_from_hasta(version.hasta).isoformat() if version.hasta else None,
                "vigente": tv.in_force(version, now),
                "futura": version.desde > now,
                "valores": {name: row.get(name) for name in names},
            })

        problems = tv.validate_versions(self.to_versions(rows))

        if not full:
            versions = [item for item in versions if item["vigente"] or item["futura"]] or [max(versions, key=lambda item: item["version"])]

        return {"entidad_id": entidad_id, "versiones": versions, "consistente": not problems, "completo": full}


temporal_service = TemporalService()

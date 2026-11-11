"""Ayuda de pruebas: BigQuery simulado, CON ESTADO, para la estructura de campos (alta individual, alta por lote y reordenamiento). Sin red.

ES UNA SIMULACION: no ejecuta SQL ni demuestra el comportamiento real de BigQuery. Modela, de forma explicita, lo que se MIDIO en DEV (docs/catalog-field-batch-concurrency-dev-test.md):

  * Alta (individual o por lote) = TRANSACCION con instantanea (BEGIN) cuyo primer paso es un UPDATE de la FILA DE CONTROL del catalogo (`catalog_field_structure_control`), luego la
    comprobacion de nombre/orden, el INSERT y el COMMIT. El doble VERIFICA que el script tenga ese orden y que NO use el bloqueo viejo (`DELETE ... WHERE FALSE`).
  * El UPDATE de control aborta la transaccion («concurrent update») si la tabla de control fue modificada por una transaccion CONFIRMADA despues de la instantanea (el caso critico:
    B empieza, A confirma, B intenta tomar el control) o si otra transaccion abierta ya la esta modificando. Tambien aborta el COMMIT si la tabla de control cambio desde la instantanea
    (gana el primero que confirma). Una fila de control ausente (@@row_count != 1) lanza FIELD_CONTROL_MISSING sin insertar nada.
  * Las lecturas de la transaccion ven su instantanea (BEGIN). Un INSERT sin transaccion NO toca la tabla de control: solo lo hacen los altas internos de un catalogo recien creado.
  * Rollback: las filas y la version de control se preparan aparte y solo se aplican en el COMMIT; cualquier excepcion las descarta.
  * Reordenamiento: una sola sentencia UPDATE con guardas (misma semantica que su SQL). NO toca la tabla de control (su concurrencia contra altas es un tema aparte).

  * Paso C (catalogos de OBJETIVOS): el control puede ser CONDICIONADO a la version leida antes de evaluar `objective_integrity` (`... AND version = @expected_version`): si la version de la fila de
    control cambio, la transaccion lanza FIELD_STRUCTURE_CONFLICT; sin fila, FIELD_CONTROL_MISSING. Aplica al PUT con cambio de tipo, a la baja de un campo y al descarte de pendientes.

Los cambios concurrentes se simulan con ganchos de un solo uso (`hooks`) que se ejecutan en puntos concretos de la transaccion.
"""

import os
import re
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import BadRequest

    from app.routes import catalogs as routes
    from app.services import catalog_service as mod
    from app.services.catalog_service import catalog_service
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER_CAT = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
CATALOG = {
    "catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
    "permite_imagenes": False, "campo_nombre_imagen": None,
}

CONTROL_RE = re.compile(r"UPDATE `[^`]+\.catalog_field_structure_control` SET version = version \+ 1, updated_at = CURRENT_TIMESTAMP\(\) WHERE catalogo_id = @catalogo_id( AND version = @expected_version)?;")

CONCURRENT_UPDATE = "Transaction is aborted due to concurrent update against table base-maestra-gn.catalog_manager.catalogos_campos"


def field_row(campo_id, nombre, tipo, orden, catalogo_id=CAT, activo=True, calculo=None):
    return {
        "campo_id": campo_id, "catalogo_id": catalogo_id, "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": tipo, "obligatorio": False,
        "orden": orden, "activo": activo, "calculo": calculo,
    }


def base_rows():
    return [
        field_row("f-nac", "FECHA_NACIMIENTO", "DATE", 1),
        field_row("f-nom", "NOMBRE", "STRING", 2),
        field_row("f-cant", "CANTIDAD", "INT64", 3),
        field_row("f-viejo", "VIEJO", "STRING", 4, activo=False),                    # inactivo de ESTE catalogo
        field_row("x-ajeno", "AJENO", "STRING", 1, catalogo_id=OTHER_CAT),         # campo de OTRO catalogo
    ]


class FakeJob:
    def __init__(self, rows=None, affected=0):
        self.rows = rows or []
        self.num_dml_affected_rows = affected

    def result(self):
        return self.rows


class Row:
    def __init__(self, data):
        self.data = dict(data)

    def items(self):
        return self.data.items()

    def __getitem__(self, key):                        # como `bigquery.Row`: acceso por nombre
        return self.data[key]


def struct_values(parameter) -> list[dict]:
    """Elementos de un parametro ARRAY<STRUCT<...>> como dicts."""

    return [dict(item.struct_values) for item in parameter.values]


# Orden que el script de alta DEBE tener: BEGIN -> UPDATE de control -> exigir 1 fila -> comprobacion -> insercion -> verificacion de filas -> COMMIT.
SCRIPT_ORDER = ("BEGIN TRANSACTION", "catalog_field_structure_control", "@@row_count != 1", "FIELD_CONTROL_MISSING", "SELECT COUNT(*)", "FIELD_STRUCTURE_CONFLICT", "INSERT INTO", "@@row_count != ", "COMMIT TRANSACTION")


class FieldsClient:
    """Tablas `catalogos_campos` y `catalog_field_structure_control` con estado, transacciones y las sentencias de estructura de campos. Registra cada llamada en `calls` como (clase, sql, parametros)."""

    def __init__(self, rows=None, calculo_column=True, controls=None):
        self.rows = [dict(row) for row in (rows if rows is not None else base_rows())]
        self.calls: list[tuple] = []
        self.calculo_column = calculo_column
        self.version = 0                  # sube con cada operacion MUTANTE confirmada sobre catalogos_campos (transaccion o UPDATE)
        # Tabla de control: una fila por catalogo con su version; `control_version` sube con cada transaccion CONFIRMADA que la modifica; `control_holder` = transaccion abierta que la modifico.
        self.controls: dict = dict(controls) if controls is not None else {CAT: 0, OTHER_CAT: 0}
        self.control_version = 0
        self.control_holder = None
        self.log: list[str] = []          # eventos de la transaccion (begin, control, check, insert, commit, rollback)
        self.scripts: list[str] = []      # SQL ORIGINAL (con saltos de linea y comentarios) de cada script de alta: lo usa el procedimiento de la prueba DEV
        # Alta (transaccion): ganchos de un solo uso, por nombre, y fallos inyectados.
        #   before_begin | before_control | after_control | before_insert | before_commit   -> callable(client)
        self.hooks: dict = {}
        #   control | after_control | insert                                                   -> excepcion que se lanza en ese punto
        self.fail_at: dict = {}
        # Reordenamiento (UPDATE): gancho previo, fallo y numero de filas informado.
        self.before_dml = None
        self.fail_with = None
        self.affected_override = None
        self.rows_override = None         # filas que informa @@row_count del INSERT del alta (prueba de cifra inesperada)

    # --- cliente ---
    def get_table(self, ref):
        names = ["campo_id", "catalogo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "activo"] + (["calculo"] if self.calculo_column else [])

        return SimpleNamespace(schema=[SimpleNamespace(name=name, field_type="STRING") for name in names])

    def query(self, sql, job_config=None):
        text = " ".join(sql.split())
        params = {p.name: p for p in (job_config.query_parameters if job_config else [])}

        if text.startswith("SELECT version FROM") and "catalog_field_structure_control" in text:
            self.calls.append(("control_version", text, params))
            catalogo = params["catalogo_id"].value

            return FakeJob(rows=[Row({"version": self.controls[catalogo]})] if catalogo in self.controls else [])

        if text.startswith("BEGIN TRANSACTION;") and "SET activo = FALSE" in text:
            self.calls.append(("delete", text, params))
            self.scripts.append(sql)

            return self._delete_script(text, params)

        if text.startswith("BEGIN TRANSACTION;") and "campo_id IN UNNEST(@campo_ids)" in text and "DELETE FROM" in text:
            self.calls.append(("discard", text, params))
            self.scripts.append(sql)

            return self._discard_script(text, params)

        if text.startswith("UPDATE") and "SET activo = FALSE" in text:
            # Baja de un campo SIN transaccion (catalogo normal): una sentencia simple, sin fila de control.
            self.calls.append(("plain_delete", text, params))
            row = next((r for r in self.rows if r["campo_id"] == params["campo_id"].value and r["catalogo_id"] == params["catalogo_id"].value), None)

            if row is None:
                return FakeJob(affected=0)

            row["activo"] = False
            self.version += 1

            return FakeJob(affected=1)

        if text.startswith("BEGIN TRANSACTION;") and "SET etiqueta" in text:
            self.calls.append(("put", text, params))
            self.scripts.append(sql)

            return self._put_script(text, params)

        if text.startswith("UPDATE") and "SET etiqueta" in text:
            # PUT de un campo SIN cambio de orden: una sentencia simple, sin transaccion ni fila de control.
            self.calls.append(("update", text, params))

            return self._plain_put(params)

        if text.startswith("BEGIN TRANSACTION;") and "@pairs" in text:
            self.calls.append(("reorder", text, params))
            self.scripts.append(sql)

            return self._reorder_script(text, params)

        if text.startswith("BEGIN TRANSACTION;") and "catalogos_campos" in text:
            self.calls.append(("script", text, params))
            self.scripts.append(sql)

            return self._field_script(text, params)

        if text.startswith("INSERT INTO") and "catalogos_campos" in text:
            # INSERT sin transaccion: SOLO el alta interna de un catalogo recien creado (`fresh_catalog=True`). No toca la tabla de control.
            self.calls.append(("insert", text, params))
            self.rows.append({
                "campo_id": params["campo_id"].value, "catalogo_id": params["catalogo_id"].value, "nombre_campo": params["nombre_campo"].value, "etiqueta": params["etiqueta"].value,
                "tipo": params["tipo"].value, "obligatorio": params["obligatorio"].value, "orden": params["orden"].value, "activo": True,
                "calculo": params["calculo"].value if "calculo" in params else None,
            })

            return FakeJob(affected=1)

        if text.startswith("SELECT campo_id, catalogo_id") and "catalogos_campos" in text:
            self.calls.append(("classify", text, params))
            ids = set(params["ids"].values)

            return FakeJob(rows=[Row(r) for r in self.rows if r["campo_id"] in ids])

        raise AssertionError(f"sentencia inesperada: {text[:100]}")

    # --- alta: transaccion ---
    def _hook(self, name):
        hook = self.hooks.pop(name, None)

        if hook is not None:
            hook(self)

    def _fail(self, name):
        error = self.fail_at.pop(name, None)

        if error is not None:
            raise error

    @staticmethod
    def _assert_script_shape(text):
        positions = []

        for marker in SCRIPT_ORDER:
            assert marker in text, f"el script no contiene {marker!r}"
            positions.append(text.index(marker, positions[-1] if positions else 0))

        assert positions == sorted(positions), "el orden del script debe ser: control -> comprobacion -> insercion -> COMMIT"
        assert re.search(r"UPDATE `[^`]+\.catalog_field_structure_control` SET version = version \+ 1, updated_at = CURRENT_TIMESTAMP\(\) WHERE catalogo_id = @catalogo_id;", text), "el control es un UPDATE de la fila del catalogo"
        assert "DELETE FROM" not in text and "WHERE FALSE" not in text, "el bloqueo viejo (DELETE ... WHERE FALSE) no protege: no debe volver"
        assert "EXCEPTION" not in text, "sin manejador: el rollback automatico no enmascara el error original"

    @staticmethod
    def _script_rows(params):
        """Filas que inserta el script: un lote (ARRAY<STRUCT> `rows`) o el alta individual (parametros escalares)."""

        if "rows" in params:
            return struct_values(params["rows"]), params["total"].value

        keys = ("campo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "calculo")

        return [{key: params[key].value for key in keys if key in params}], 1

    def _field_script(self, text, params):
        self._assert_script_shape(text)

        rows, total = self._script_rows(params)
        catalogo = params["catalogo_id"].value

        self._hook("before_begin")

        # BEGIN TRANSACTION: la transaccion lee SIEMPRE su instantanea (campos y control).
        snapshot = [dict(r) for r in self.rows]
        started_control = self.control_version
        staged: list[dict] = []
        token = object()
        self.log.append("begin")

        try:
            self._hook("before_control")

            # 1) CONTROL: UPDATE de la fila del catalogo. Aborta si la tabla de control cambio por una transaccion CONFIRMADA despues de la instantanea, o si otra transaccion abierta ya la modifica.
            if self.control_holder is not None or self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            self._fail("control")
            self.control_holder = token
            self.log.append("control")

            # @@row_count != 1: sin fila de control NO se inserta nada.
            if catalogo not in self.controls:
                raise BadRequest("User-defined exception: FIELD_CONTROL_MISSING")

            self._hook("after_control")
            self._fail("after_control")

            # 2) COMPROBACION (sobre la instantanea, ya con el control).
            self.log.append("check")

            conflict = any(
                r["catalogo_id"] == catalogo and r["activo"] and any(r["nombre_campo"].upper() == x["nombre_campo"].upper() or r["orden"] == x["orden"] for x in rows)
                for r in snapshot
            )

            if conflict:
                raise BadRequest("User-defined exception: FIELD_STRUCTURE_CONFLICT")

            # 3) INSERCION (preparada aparte: solo se aplica en el COMMIT).
            self._hook("before_insert")
            self.log.append("insert")

            for x in rows:
                staged.append({
                    "campo_id": x["campo_id"], "catalogo_id": catalogo, "nombre_campo": x["nombre_campo"], "etiqueta": x["etiqueta"], "tipo": x["tipo"],
                    "obligatorio": x["obligatorio"], "orden": x["orden"], "activo": True, "calculo": x.get("calculo"),
                })

                if len(staged) == 1:
                    self._fail("insert")                  # fallo a mitad del INSERT, con filas ya preparadas

            inserted = len(staged) if self.rows_override is None else self.rows_override

            if inserted != total:
                raise BadRequest("User-defined exception: FIELD_BATCH_ROWS")

            self._hook("before_commit")

            # COMMIT: gana el primero que confirma; si otra transaccion confirmo un cambio de control despues de la instantanea, esta se aborta.
            if self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            self.rows.extend(staged)
            self.version += 1
            self.controls[catalogo] += 1
            self.control_version += 1
            self.log.append("commit")

            return FakeJob(affected=len(staged))
        except BaseException:
            staged.clear()                                 # ROLLBACK automatico: nada de lo preparado se aplica (ni la version de control)
            self.log.append("rollback")

            raise
        finally:
            if self.control_holder is token:
                self.control_holder = None

    # --- reordenamiento: TRANSACCION con la misma fila de control + una sentencia UPDATE con guardas ---
    @staticmethod
    def _assert_reorder_shape(text):
        positions = []

        for marker in ("BEGIN TRANSACTION", "catalog_field_structure_control", "@@row_count != 1", "FIELD_CONTROL_MISSING", "UPDATE `", "FROM UNNEST(@pairs) AS m", "@@row_count != @moved", "FIELD_ORDER_CONFLICT", "COMMIT TRANSACTION"):
            assert marker in text, f"el script de reorden no contiene {marker!r}"
            positions.append(text.index(marker, positions[-1] if positions else 0))

        assert positions == sorted(positions), "el orden del reorden debe ser: control -> UPDATE con guardas -> filas -> COMMIT"
        assert re.search(r"UPDATE `[^`]+\.catalog_field_structure_control` SET version = version \+ 1, updated_at = CURRENT_TIMESTAMP\(\) WHERE catalogo_id = @catalogo_id;", text), "el control es un UPDATE de la fila del catalogo"
        assert "DELETE FROM" not in text and "WHERE FALSE" not in text

    def _reorder_script(self, text, params):
        self._assert_reorder_shape(text)

        pairs = struct_values(params["pairs"])
        catalogo = params["catalogo_id"].value
        total = params["total"].value
        moved = params["moved"].value

        self._hook("before_begin")

        if self.before_dml is not None:                      # compatibilidad: un cambio concurrente confirmado ANTES de que empiece la transaccion
            hook, self.before_dml = self.before_dml, None
            hook(self)

        snapshot = [dict(r) for r in self.rows]
        started_control = self.control_version
        token = object()
        self.log.append("begin")

        try:
            self._hook("before_control")

            if self.control_holder is not None or self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            self._fail("control")
            self.control_holder = token
            self.log.append("control")

            if catalogo not in self.controls:
                raise BadRequest("User-defined exception: FIELD_CONTROL_MISSING")

            self._hook("after_control")
            self._fail("after_control")

            if self.fail_with is not None:
                raise self.fail_with

            # UPDATE con guardas sobre la instantanea: subconsultas no correlacionadas (se evaluan UNA vez); si cualquiera falla no se actualiza ninguna fila.
            active = {r["campo_id"]: r for r in snapshot if r["catalogo_id"] == catalogo and r["activo"]}
            changes: dict = {}

            if len(active) == total and sum(1 for p in pairs if p["campo_id"] in active and active[p["campo_id"]]["orden"] == p["orden_esperado"]) == total:
                for p in pairs:
                    row = active.get(p["campo_id"])

                    if row is not None and row["orden"] != p["orden_nuevo"]:            # t.orden <> m.orden_nuevo
                        changes[p["campo_id"]] = p["orden_nuevo"]

            affected = self.affected_override if self.affected_override is not None else len(changes)
            self.log.append("reorder")

            if affected != moved:
                raise BadRequest("User-defined exception: FIELD_ORDER_CONFLICT")

            self._hook("before_commit")

            if self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            for row in self.rows:
                if row["catalogo_id"] == catalogo and row["activo"] and row["campo_id"] in changes:
                    row["orden"] = changes[row["campo_id"]]

            self.version += 1
            self.controls[catalogo] += 1
            self.control_version += 1
            self.log.append("commit")

            return FakeJob(affected=len(changes))
        except BaseException:
            self.log.append("rollback")

            raise
        finally:
            if self.control_holder is token:
                self.control_holder = None

    # --- PUT de un campo ---
    @staticmethod
    def _apply_put(row, params):
        row["etiqueta"] = params["etiqueta"].value
        row["tipo"] = params["tipo"].value if "tipo" in params else row["tipo"]
        row["obligatorio"] = params["obligatorio"].value if "obligatorio" in params else row["obligatorio"]
        row["orden"] = params["orden"].value

    def _plain_put(self, params):
        row = next((r for r in self.rows if r["campo_id"] == params["campo_id"].value and r["catalogo_id"] == params["catalogo_id"].value), None)

        if row is None:
            return FakeJob(affected=0)

        self._apply_put(row, params)
        self.version += 1

        return FakeJob(affected=1)

    @staticmethod
    def _assert_put_shape(text):
        positions = []

        for marker in ("BEGIN TRANSACTION", "catalog_field_structure_control", "@@row_count != 1", "FIELD_CONTROL_MISSING", "SELECT COUNT(*)", "FIELD_ORDER_TAKEN", "UPDATE `", "SET etiqueta", "@@row_count != 1", "FIELD_PUT_MISSING", "COMMIT TRANSACTION"):
            assert marker in text, f"el script del PUT no contiene {marker!r}"
            positions.append(text.index(marker, positions[-1] if positions else 0))

        assert positions == sorted(positions), "el orden del PUT debe ser: control -> comprobar orden -> UPDATE -> exigir 1 fila -> COMMIT"
        assert CONTROL_RE.search(text)
        assert "DELETE FROM" not in text and "WHERE FALSE" not in text

    def _put_script(self, text, params):
        self._assert_put_shape(text)

        catalogo = params["catalogo_id"].value
        campo_id = params["campo_id"].value
        orden = params["orden"].value

        self._hook("before_begin")

        snapshot = [dict(r) for r in self.rows]
        started_control = self.control_version
        started_versions = dict(self.controls)
        token = object()
        self.log.append("begin")

        try:
            self._hook("before_control")

            if self.control_holder is not None or self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            self._fail("control")
            self.control_holder = token
            self.log.append("control")
            self._guard_version(text, params, catalogo, started_versions)

            self._hook("after_control")
            self._fail("after_control")
            self.log.append("check")

            if any(r["catalogo_id"] == catalogo and r["activo"] and r["orden"] == orden and r["campo_id"] != campo_id for r in snapshot):
                raise BadRequest("User-defined exception: FIELD_ORDER_TAKEN")

            self.log.append("update")
            target = next((r for r in snapshot if r["campo_id"] == campo_id and r["catalogo_id"] == catalogo), None)

            if target is not None and self.fail_with is not None:
                raise self.fail_with

            if target is None:
                raise BadRequest("User-defined exception: FIELD_PUT_MISSING")

            self._hook("before_commit")

            if self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            live = next(r for r in self.rows if r["campo_id"] == campo_id and r["catalogo_id"] == catalogo)

            self._apply_put(live, params)
            self.version += 1
            self.controls[catalogo] += 1
            self.control_version += 1
            self.log.append("commit")

            return FakeJob(affected=1)
        except BaseException:
            self.log.append("rollback")

            raise
        finally:
            if self.control_holder is token:
                self.control_holder = None

    # --- Paso C: control condicionado a la version, baja de un campo y descarte de pendientes ---
    @staticmethod
    def _guard_version(text, params, catalogo, started_versions):
        """Equivalente del primer paso del script: el UPDATE de control, con o sin `AND version = @expected_version`. Sin fila -> FIELD_CONTROL_MISSING; con otra version -> FIELD_STRUCTURE_CONFLICT."""

        guarded = "AND version = @expected_version" in text

        if catalogo not in started_versions:
            raise BadRequest("User-defined exception: FIELD_CONTROL_MISSING")

        if guarded and started_versions[catalogo] != params["expected_version"].value:
            raise BadRequest("User-defined exception: FIELD_STRUCTURE_CONFLICT")

    def _protected_transaction(self, text, params, work, shape):
        """Plantilla de una transaccion protegida (control condicionado -> trabajo -> COMMIT): misma semantica de instantanea, ganchos y rollback que las demas."""

        assert shape in text
        assert CONTROL_RE.search(text) and "AND version = @expected_version" in text, "la mutacion protegida exige la version leida antes de evaluar la integridad"
        assert "WHERE FALSE" not in text and "EXCEPTION" not in text

        catalogo = params["catalogo_id"].value

        self._hook("before_begin")

        snapshot = [dict(r) for r in self.rows]
        started_control = self.control_version
        started_versions = dict(self.controls)
        token = object()
        self.log.append("begin")

        try:
            self._hook("before_control")

            if self.control_holder is not None or self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            self._fail("control")
            self.control_holder = token
            self.log.append("control")
            self._guard_version(text, params, catalogo, started_versions)

            self._hook("after_control")
            self._fail("after_control")

            staged = work(snapshot, catalogo)
            self.log.append("write")

            self._hook("before_commit")

            if self.control_version != started_control:
                raise BadRequest(CONCURRENT_UPDATE)

            for row in self.rows:
                if row["catalogo_id"] == catalogo and row["campo_id"] in staged:
                    row["activo"] = False

            self.version += 1
            self.controls[catalogo] += 1
            self.control_version += 1
            self.log.append("commit")

            return FakeJob(affected=len(staged))
        except BaseException:
            self.log.append("rollback")

            raise
        finally:
            if self.control_holder is token:
                self.control_holder = None

    def _delete_script(self, text, params):
        """Baja de UN campo (objetivos): control condicionado -> UPDATE ... SET activo = FALSE -> exigir 1 fila -> COMMIT."""

        campo_id = params["campo_id"].value

        def work(snapshot, catalogo):
            target = next((r for r in snapshot if r["campo_id"] == campo_id and r["catalogo_id"] == catalogo), None)

            if target is None:
                raise BadRequest("User-defined exception: FIELD_PUT_MISSING")

            return {campo_id}

        return self._protected_transaction(text, params, work, "SET activo = FALSE")

    def _discard_script(self, text, params):
        """Descarte de pendientes (objetivos): control condicionado -> DELETE de los campos pendientes -> COMMIT. El doble los marca inactivos en vez de borrarlos."""

        ids = set(params["campo_ids"].values)

        def work(snapshot, catalogo):
            return {r["campo_id"] for r in snapshot if r["catalogo_id"] == catalogo and r["activo"] and r["campo_id"] in ids}

        return self._protected_transaction(text, params, work, "campo_id IN UNNEST(@campo_ids)")

    # --- competidores concurrentes ---
    def plain_insert(self, row):
        """INSERT sin transaccion (solo los altas internos de un catalogo recien creado): no toca la tabla de control, no cambia la version y una transaccion ya iniciada no lo ve."""

        self.rows.append(dict(row))

    def committed_mutation(self, change):
        """Otra operacion MUTANTE confirmada sobre `catalogos_campos` (UPDATE, DELETE...) que NO pasa por la tabla de control: cambia las filas y sube la version de la tabla de campos."""

        change(self.rows)
        self.version += 1

    # --- ayudas de prueba ---
    def active(self, catalogo=CAT):
        return sorted((r for r in self.rows if r["catalogo_id"] == catalogo and r["activo"]), key=lambda r: r["orden"])

    def orders(self, catalogo=CAT):
        return {r["campo_id"]: r["orden"] for r in self.active(catalogo)}

    def writes(self):
        return [call for call in self.calls if call[0] in ("script", "reorder", "insert", "put", "update", "delete", "discard", "plain_delete")]

    def snapshot(self):
        return [dict(r) for r in self.rows]


def install(case, rows=None, calculated=True, calculo_column=True):
    """Parchea servicio y cliente para una prueba (`case` = unittest.TestCase). Devuelve el cliente simulado."""

    client = FieldsClient(rows, calculo_column=calculo_column)
    metadata_cache.clear()

    def fields(catalog_id):
        return [
            dict(r, calculado=isinstance(r.get("calculo"), dict), calculo=r.get("calculo"))
            for r in client.active(catalog_id)
        ]

    patchers = [
        mock.patch.object(mod.settings, "calculated_fields_enabled", calculated),
        mock.patch.object(mod.bigquery_service, "client", client),
        mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)),
        mock.patch.object(catalog_service, "get_catalog_fields", fields),
        mock.patch.object(catalog_service, "_fetch_table", lambda ref: None),
    ]

    for patcher in patchers:
        patcher.start()
        case.addCleanup(patcher.stop)

    return client

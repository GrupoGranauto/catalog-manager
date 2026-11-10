"""Ayuda de pruebas: BigQuery simulado, CON ESTADO, para la estructura de campos en bloque (creacion por lote y reordenamiento). Sin red.

ES UNA SIMULACION: no ejecuta SQL ni demuestra el comportamiento real de BigQuery (eso esta pendiente de la prueba DEV de docs/catalog-field-batch-concurrency-dev-test.md). Lo que si hace
es modelar, de forma explicita y verificable, las propiedades que el servicio necesita:

  * Creacion por lote = TRANSACCION con instantanea (BEGIN), bloqueo de la tabla (`DELETE ... WHERE FALSE`), comprobacion, insercion y COMMIT. El doble VERIFICA que el script tenga ese
    orden (bloqueo antes de comprobar, comprobar antes de insertar): si alguien reordena el SQL, las pruebas fallan.
  * Bloqueo: mientras una transaccion lo tiene, otra transaccion mutante que intente tomarlo falla de inmediato (sin cola) con «Transaction is aborted due to concurrent update».
    Tambien falla si la tabla fue modificada por una operacion mutante CONFIRMADA despues de su instantanea (aborto por actualizacion concurrente).
  * Las lecturas de la transaccion ven su instantanea (BEGIN). Un INSERT sin transaccion (el alta individual) NO toma el bloqueo, NO cambia la version y NO es visible para una transaccion
    ya iniciada: es el limite conocido que el doble reproduce a proposito.
  * Rollback: las filas se preparan aparte y solo se aplican en el COMMIT; cualquier excepcion las descarta y libera el bloqueo.
  * Reordenamiento: una sola sentencia UPDATE con guardas (misma semantica que su SQL).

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


def struct_values(parameter) -> list[dict]:
    """Elementos de un parametro ARRAY<STRUCT<...>> como dicts."""

    return [dict(item.struct_values) for item in parameter.values]


# Orden que el script de la creacion por lote DEBE tener: BEGIN -> bloqueo -> comprobacion -> insercion -> verificacion de filas -> COMMIT.
SCRIPT_ORDER = ("BEGIN TRANSACTION", "DELETE FROM", "WHERE FALSE", "SELECT COUNT(*)", "RAISE USING MESSAGE", "INSERT INTO", "@@row_count", "COMMIT TRANSACTION")


class FieldsClient:
    """Tabla `catalogos_campos` con estado, transacciones y las sentencias de estructura de campos. Registra cada llamada en `calls` como (clase, sql, parametros)."""

    def __init__(self, rows=None, calculo_column=True):
        self.rows = [dict(row) for row in (rows if rows is not None else base_rows())]
        self.calls: list[tuple] = []
        self.calculo_column = calculo_column
        self.version = 0                  # sube con cada operacion MUTANTE confirmada (transaccion o UPDATE)
        self.lock_holder = None           # transaccion que tiene el bloqueo de la tabla
        self.log: list[str] = []          # eventos de la transaccion (begin, lock, check, insert, commit, rollback)
        self.scripts: list[str] = []      # SQL ORIGINAL (con saltos de linea y comentarios) de cada script de lote: lo usa el procedimiento de la prueba DEV
        # Creacion por lote (transaccion): ganchos de un solo uso, por nombre, y fallos inyectados.
        #   before_begin | before_lock | after_lock | before_insert   -> callable(client)
        self.hooks: dict = {}
        #   lock | after_lock | insert                                  -> excepcion que se lanza en ese punto
        self.fail_at: dict = {}
        # Reordenamiento (UPDATE): gancho previo, fallo y numero de filas informado.
        self.before_dml = None
        self.fail_with = None
        self.affected_override = None
        self.rows_override = None         # filas que informa @@row_count del INSERT del lote (prueba de cifra inesperada)

    # --- cliente ---
    def get_table(self, ref):
        names = ["campo_id", "catalogo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "activo"] + (["calculo"] if self.calculo_column else [])

        return SimpleNamespace(schema=[SimpleNamespace(name=name, field_type="STRING") for name in names])

    def query(self, sql, job_config=None):
        text = " ".join(sql.split())
        params = {p.name: p for p in (job_config.query_parameters if job_config else [])}

        if text.startswith("BEGIN TRANSACTION;") and "catalogos_campos" in text:
            self.calls.append(("script", text, params))
            self.scripts.append(sql)

            return self._batch_script(text, params)

        if text.startswith("UPDATE") and "catalogos_campos" in text:
            self.calls.append(("update", text, params))

            return self._update(params)

        if text.startswith("SELECT campo_id, catalogo_id") and "catalogos_campos" in text:
            self.calls.append(("classify", text, params))
            ids = set(params["ids"].values)

            return FakeJob(rows=[Row(r) for r in self.rows if r["campo_id"] in ids])

        raise AssertionError(f"sentencia inesperada: {text[:100]}")

    # --- creacion por lote: transaccion ---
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
            positions.append(text.index(marker))

        assert positions == sorted(positions), "el orden del script debe ser: bloqueo -> comprobacion -> insercion -> COMMIT"
        assert re.search(r"DELETE FROM `[^`]+\.catalogos_campos` WHERE FALSE;", text), "el bloqueo es un DELETE sin filas sobre catalogos_campos"
        assert "EXCEPTION" not in text, "sin manejador: el rollback automatico no enmascara el error original"

    def _batch_script(self, text, params):
        self._assert_script_shape(text)

        rows = struct_values(params["rows"])
        catalogo = params["catalogo_id"].value
        total = params["total"].value

        self._hook("before_begin")

        # BEGIN TRANSACTION: la transaccion lee SIEMPRE su instantanea.
        snapshot = [dict(r) for r in self.rows]
        started_at = self.version
        staged: list[dict] = []
        self.log.append("begin")

        try:
            self._hook("before_lock")

            # 1) BLOQUEO (DELETE ... WHERE FALSE): falla de inmediato si otra transaccion lo tiene, o si la tabla cambio (operacion mutante confirmada) despues de la instantanea.
            if self.lock_holder is not None or self.version != started_at:
                raise BadRequest(CONCURRENT_UPDATE)

            self._fail("lock")
            self.lock_holder = staged
            self.log.append("lock")

            self._hook("after_lock")
            self._fail("after_lock")

            # 2) COMPROBACION (sobre la instantanea, ya con el bloqueo).
            self.log.append("check")

            conflict = any(
                r["catalogo_id"] == catalogo and r["activo"] and any(r["nombre_campo"].upper() == x["nombre_campo"].upper() or r["orden"] == x["orden"] for x in rows)
                for r in snapshot
            )

            if conflict:
                raise BadRequest("User-defined exception: FIELD_BATCH_CONFLICT")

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

            # COMMIT
            self.rows.extend(staged)
            self.version += 1
            self.log.append("commit")

            return FakeJob(affected=len(staged))
        except BaseException:
            staged.clear()                                 # ROLLBACK automatico: nada de lo preparado se aplica
            self.log.append("rollback")

            raise
        finally:
            if self.lock_holder is staged:
                self.lock_holder = None

    # --- reordenamiento: una sentencia UPDATE con guardas ---
    def _update(self, params):
        pairs = struct_values(params["pairs"])
        catalogo = params["catalogo_id"].value
        total = params["total"].value

        if self.before_dml is not None:
            hook, self.before_dml = self.before_dml, None
            hook(self)

        if self.fail_with is not None:
            raise self.fail_with

        active = {r["campo_id"]: r for r in self.rows if r["catalogo_id"] == catalogo and r["activo"]}

        # Guardas (subconsultas no correlacionadas: se evaluan UNA vez para toda la sentencia): el conjunto activo tiene exactamente `total` campos y cada uno conserva
        # el orden esperado. Si cualquiera falla, no se actualiza ninguna fila.
        if len(active) != total or sum(1 for p in pairs if p["campo_id"] in active and active[p["campo_id"]]["orden"] == p["orden_esperado"]) != total:
            return FakeJob(affected=0)

        updated = 0

        for p in pairs:
            row = active.get(p["campo_id"])

            if row is not None and row["orden"] != p["orden_nuevo"]:      # t.orden <> m.orden_nuevo
                row["orden"] = p["orden_nuevo"]
                updated += 1

        if updated:
            self.version += 1                                              # UPDATE confirmado = operacion mutante

        return FakeJob(affected=self.affected_override if self.affected_override is not None else updated)

    # --- competidores concurrentes ---
    def plain_insert(self, row):
        """INSERT sin transaccion (p. ej. el alta individual): no toma el bloqueo, no cambia la version y una transaccion ya iniciada no lo ve."""

        self.rows.append(dict(row))

    def committed_mutation(self, change):
        """Otra operacion MUTANTE confirmada (transaccion, UPDATE, DELETE): cambia las filas y sube la version."""

        change(self.rows)
        self.version += 1

    # --- ayudas de prueba ---
    def active(self, catalogo=CAT):
        return sorted((r for r in self.rows if r["catalogo_id"] == catalogo and r["activo"]), key=lambda r: r["orden"])

    def orders(self, catalogo=CAT):
        return {r["campo_id"]: r["orden"] for r in self.active(catalogo)}

    def writes(self):
        return [call for call in self.calls if call[0] in ("script", "update")]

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

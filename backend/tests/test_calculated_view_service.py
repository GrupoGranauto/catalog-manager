"""Campos calculados, fase 3: la vista `<tabla>__calc` en el servicio (sincronizacion, estado, lecturas, bandera, borrado y costo). BigQuery simulado, sin red.

El simulador implementa lo minimo que el servicio usa: tablas/vistas con etiquetas, DDL de la vista, altas/bajas/ediciones de `catalogos_campos` y lecturas con filas fijas.

    python -m unittest discover -s tests -p "test_calculated_view_service.py" -v
"""

import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import NotFound

    from app.routes import catalogs as routes
    from app.services import calculated_view as cv
    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as mod
    from app.services.bq_policy import GovernedClient, limits
    from app.services.catalog_service import (
        CalculatedFieldRejection,
        CalculatedFieldsDisabledError,
        CalculatedViewStaleError,
        UnmanagedTableError,
        catalog_service,
    )
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
PHYS = "p.d.t"
VIEW = "p.d.t__calc"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
CATALOG = {
    "catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
    "permite_imagenes": False, "campo_nombre_imagen": None, "activo": True,
}
PHYS_COLUMNS = [
    ("registro_id", "STRING"), ("NOMBRE", "STRING"), ("FECHA_NACIMIENTO", "DATE"), ("PRECIO", "NUMERIC"), ("CANTIDAD", "INTEGER"),
    ("fecha_creacion", "TIMESTAMP"), ("fecha_actualizacion", "TIMESTAMP"), ("creado_por", "STRING"), ("actualizado_por", "STRING"),
]
AGE = {"v": 1, "op": "AGE", "args": [{"field": "f-nac"}], "timezone": "America/Hermosillo"}
TOTAL = {"v": 1, "op": "MULTIPLY", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}
TOTAL_ADD = {"v": 1, "op": "ADD", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}


def field(campo_id, nombre, tipo, orden, calculo=None, activo=True):
    return {
        "campo_id": campo_id, "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": tipo, "obligatorio": False,
        "orden": orden, "activo": activo, "calculo": calculo, "calculado": isinstance(calculo, dict),
    }


def base_fields(with_calculated=True):
    fields = [field("f-nom", "NOMBRE", "STRING", 1), field("f-nac", "FECHA_NACIMIENTO", "DATE", 2)]

    if with_calculated:
        fields.append(field("f-edad", "EDAD", "INT64", 3, AGE))

    fields += [field("f-prec", "PRECIO", "NUMERIC", 4), field("f-cant", "CANTIDAD", "INT64", 5)]

    if with_calculated:
        fields.append(field("f-total", "TOTAL", "NUMERIC", 6, TOTAL))

    return fields


def bq_table(columns, labels=None, kind="TABLE"):
    return SimpleNamespace(schema=[SimpleNamespace(name=n, field_type=t) for n, t in columns], labels=dict(labels or {}), table_type=kind)


class Row:
    def __init__(self, data):
        self.data = data

    def items(self):
        return self.data.items()


class FakeJob:
    def __init__(self, rows=None, affected=1):
        self.rows = rows or []
        self.num_dml_affected_rows = affected

    def result(self):
        return self.rows


class FakeBQ:
    """Cliente simulado: tablas/vistas por referencia, DDL aplicado y `catalogos_campos` en memoria."""

    def __init__(self, world):
        self.w = world
        self.calls = []
        self.rows = []

    def get_table(self, ref, *a, **k):
        self.w.fetches.append(ref)

        if ref in self.w.tables:
            return self.w.tables[ref]

        raise NotFound(ref)

    def delete_table(self, ref, *a, **k):
        self.w.deleted.append(ref)
        self.w.tables.pop(ref, None)

    def query(self, sql, job_config=None, **kwargs):
        params = {p.name: getattr(p, "value", getattr(p, "values", None)) for p in (job_config.query_parameters if job_config else [])}
        self.calls.append((sql, params))
        self.w.apply(sql, params)

        return FakeJob(self.rows)

    def sql(self, kind):
        return [sql for sql, _ in self.calls if sql.lstrip().upper().startswith(kind)]


class World(unittest.TestCase):
    enabled = True

    def setUp(self):
        self.fields = base_fields()
        self.tables = {PHYS: bq_table(PHYS_COLUMNS, OWNER)}
        self.deleted = []
        self.fetches = []
        self.client = FakeBQ(self)
        metadata_cache.clear()

        patchers = [
            mock.patch.object(mod.settings, "calculated_fields_enabled", self.enabled),
            mock.patch.object(mod.bigquery_service, "client", self.client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(CATALOG)),
            mock.patch.object(catalog_service, "get_catalog_row_any_status", lambda cid: dict(CATALOG)),      # PERF-3: el estado de la tabla lee la fila cacheada
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.fields if f["activo"]]),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # --- simulador de DDL / metadata ---
    def apply(self, sql, params):
        text = sql.strip()

        if text.startswith("CREATE OR REPLACE VIEW"):
            ref = re.search(r"VIEW `([^`]+)`", text).group(1)
            labels = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', text))
            self.tables[ref] = bq_table([], labels, "VIEW")
        elif text.startswith("CREATE TABLE"):
            ref = re.search(r"CREATE TABLE `([^`]+)`", text).group(1)
            columns = [(n, t.rstrip(",")) for n, t in re.findall(r"^\s*`(\w+)` (\w+)", text, re.MULTILINE)]
            labels = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', text))
            self.tables[ref] = bq_table(columns, labels)
        elif text.startswith("ALTER TABLE"):
            ref = re.search(r"ALTER TABLE `([^`]+)`", text).group(1)
            self.tables[ref].schema.extend(SimpleNamespace(name=n, field_type=t) for n, t in re.findall(r"ADD COLUMN `(\w+)` (\w+)", text))
        elif "INSERT INTO" in text and "catalogos_campos" in text:
            formula = None

            if "calculo" in params:
                import json
                formula = json.loads(params["calculo"])

            self.fields.append(field(params["campo_id"], params["nombre_campo"], params["tipo"], params["orden"], formula))
        elif "UPDATE" in text and "catalogos_campos" in text and "activo = FALSE" in text:
            for item in self.fields:
                if item["campo_id"] == params["campo_id"]:
                    item["activo"] = False
        elif "UPDATE" in text and "catalogos_campos" in text:
            for item in self.fields:
                if item["campo_id"] == params["campo_id"]:
                    item.update(etiqueta=params["etiqueta"], tipo=params["tipo"], orden=params["orden"])

                    if "calculo" in params:
                        import json
                        item["calculo"] = json.loads(params["calculo"])
                        item["calculado"] = True

    def sync(self):
        return catalog_service.sync_calculated_view(CAT)

    def view(self):
        return self.tables.get(VIEW)


class SyncView(World):
    def test_crea_la_vista_si_no_existe(self):
        result = self.sync()

        self.assertEqual(result["action"], "created")
        self.assertEqual(result["view"], VIEW)
        self.assertEqual(len(self.client.sql("CREATE OR REPLACE VIEW")), 1)
        self.assertIn("EDAD", result["columns"])
        self.assertEqual(self.view().table_type, "VIEW")
        self.assertEqual(self.view().labels["resource_type"], "calculated-view")
        self.assertEqual(self.view().labels["catalogo_id"], CAT)

    def test_es_idempotente(self):
        self.sync()
        calls = len(self.client.calls)

        self.assertEqual(self.sync()["action"], "unchanged")
        self.assertEqual(len([c for c in self.client.calls[calls:] if "CREATE" in c[0]]), 0)

    def test_se_regenera_si_cambia_la_formula(self):
        self.sync()
        self.fields[5]["calculo"] = TOTAL_ADD

        self.assertEqual(self.sync()["action"], "updated")
        self.assertEqual(len(self.client.sql("CREATE OR REPLACE VIEW")), 2)
        self.assertIn("SAFE_ADD", self.client.sql("CREATE OR REPLACE VIEW")[-1])

    def test_se_regenera_si_aparece_una_columna_fisica_nueva(self):
        self.sync()
        self.fields.append(field("f-x", "EXTRA", "STRING", 9))
        self.tables[PHYS].schema.append(SimpleNamespace(name="EXTRA", field_type="STRING"))

        self.assertEqual(self.sync()["action"], "updated")
        self.assertIn("`EXTRA`", self.client.sql("CREATE OR REPLACE VIEW")[-1])

    def test_un_campo_normal_nuevo_sin_columna_fisica_no_regenera(self):
        self.sync()
        self.fields.append(field("f-x", "EXTRA", "STRING", 9))                      # todavia sin columna fisica

        self.assertEqual(self.sync()["action"], "unchanged")

    def test_se_regenera_al_quitar_un_calculado_y_se_elimina_al_quitar_el_ultimo(self):
        self.sync()
        self.fields = [f for f in self.fields if f["campo_id"] != "f-total"]

        self.assertEqual(self.sync()["action"], "updated")
        self.assertNotIn("TOTAL", self.client.sql("CREATE OR REPLACE VIEW")[-1])
        self.assertIn("EDAD", self.client.sql("CREATE OR REPLACE VIEW")[-1])

        self.fields = [f for f in self.fields if f["campo_id"] != "f-edad"]

        self.assertEqual(self.sync()["action"], "dropped")
        self.assertEqual(self.deleted, [VIEW])
        self.assertIsNone(self.view())

    def test_sin_calculados_y_sin_vista_no_hace_nada(self):
        self.fields = base_fields(with_calculated=False)

        self.assertEqual(self.sync()["action"], "none")
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.client.sql("CREATE"), [])

    def test_un_objeto_ajeno_con_el_nombre_de_la_vista_no_se_reemplaza(self):
        for foreign in (bq_table([], {}, "TABLE"), bq_table([], {}, "VIEW"), bq_table([], dict(OWNER), "TABLE"),
                        bq_table([], {"managed_by": "catalog-manager", "catalogo_id": OTHER, "resource_type": "calculated-view"}, "VIEW")):
            self.tables[VIEW] = foreign
            self.client.calls.clear()

            with self.assertRaises(CalculatedFieldRejection) as caught:
                self.sync()

            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(caught.exception.code, "view_name_taken")
            self.assertEqual(self.client.sql("CREATE"), [])
            self.assertEqual(self.deleted, [])

    def test_un_objeto_ajeno_tampoco_se_elimina_cuando_no_hay_calculados(self):
        self.fields = base_fields(with_calculated=False)
        self.tables[VIEW] = bq_table([], {}, "VIEW")

        self.assertEqual(self.sync()["action"], "none")
        self.assertEqual(self.deleted, [])
        self.assertIn(VIEW, self.tables)

    def test_exige_la_tabla_fisica(self):
        del self.tables[PHYS]

        with self.assertRaises(CalculatedFieldRejection) as caught:
            self.sync()

        self.assertEqual(caught.exception.code, "table_missing")
        self.assertEqual(self.client.sql("CREATE"), [])

    def test_exige_una_tabla_administrada(self):
        self.tables[PHYS] = bq_table(PHYS_COLUMNS, {})

        with self.assertRaises(UnmanagedTableError):
            self.sync()

    def test_una_dependencia_sin_columna_fisica_es_409(self):
        self.tables[PHYS] = bq_table([c for c in PHYS_COLUMNS if c[0] != "FECHA_NACIMIENTO"], OWNER)

        with self.assertRaises(CalculatedFieldRejection) as caught:
            self.sync()

        self.assertEqual(caught.exception.code, "table_out_of_sync")

    def test_solo_emite_ddl_de_la_vista(self):
        self.sync()

        for sql, _ in self.client.calls:
            self.assertTrue(sql.strip().startswith("CREATE OR REPLACE VIEW"), sql)
            self.assertNotRegex(sql, r"(?i)\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE)\b")

    def test_la_vista_nunca_toca_la_tabla_fisica(self):
        self.sync()

        self.assertEqual(self.client.sql("INSERT") + self.client.sql("UPDATE") + self.client.sql("DELETE"), [])


class FlagOffSync(World):
    enabled = False

    def test_no_crea_ni_elimina_nada(self):
        self.tables[VIEW] = bq_table([], dict(OWNER, resource_type="calculated-view", calc_signature="x"), "VIEW")
        self.client.calls.clear()
        self.fetches.clear()

        self.assertEqual(self.sync(), {"action": "disabled"})
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.fetches, [])

    def test_crear_la_tabla_no_sincroniza_la_vista(self):
        del self.tables[PHYS]
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.create_physical_table(CAT)

        self.assertNotIn("view", result)
        self.assertIn(PHYS, self.tables)
        self.assertNotIn(VIEW, self.tables)

    def test_eliminar_el_catalogo_no_toca_vistas(self):
        self.tables[VIEW] = bq_table([], dict(OWNER, resource_type="calculated-view"), "VIEW")

        self.assertFalse(catalog_service._drop_calculated_view(dict(CATALOG)))
        self.assertIn(VIEW, self.tables)


class CreateTableFlow(World):
    def test_crear_tabla_y_despues_la_vista(self):
        del self.tables[PHYS]
        result = catalog_service.create_physical_table(CAT)
        order = [("TABLE" if sql.strip().startswith("CREATE TABLE") else "VIEW") for sql, _ in self.client.calls if sql.strip().startswith("CREATE")]

        self.assertEqual(order, ["TABLE", "VIEW"])
        self.assertEqual(result["view"]["action"], "created")
        self.assertIn("added_columns", result)
        self.assertNotIn("`EDAD` ", self.client.sql("CREATE TABLE")[0])                 # el calculado no es columna fisica
        self.assertIn("AS `EDAD`", self.client.sql("CREATE OR REPLACE VIEW")[0])

    def test_tabla_ya_actualizada_solo_sincroniza_la_vista(self):
        result = catalog_service.create_physical_table(CAT)

        self.assertEqual(result["added_columns"], [])
        self.assertEqual(result["view"]["action"], "created")
        self.assertEqual(self.client.sql("ALTER") + self.client.sql("CREATE TABLE"), [])

    def test_una_columna_nueva_regenera_la_vista(self):
        self.sync()
        self.fields.append(field("f-x", "EXTRA", "STRING", 9))
        result = catalog_service.create_physical_table(CAT)

        self.assertEqual(result["added_columns"], ["EXTRA"])
        self.assertEqual(result["view"]["action"], "updated")
        self.assertIn("`EXTRA`", self.client.sql("CREATE OR REPLACE VIEW")[-1])

    def test_catalogo_sin_calculados_no_crea_vista(self):
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.create_physical_table(CAT)

        self.assertEqual(result["view"]["action"], "none")
        self.assertNotIn(VIEW, self.tables)

    def test_quitar_el_ultimo_calculado_y_actualizar_la_tabla_elimina_la_vista(self):
        self.sync()
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.create_physical_table(CAT)

        self.assertEqual(result["view"]["action"], "dropped")
        self.assertNotIn(VIEW, self.tables)


class TableStatus(World):
    def status(self):
        return catalog_service.table_sync_status(CAT)

    def test_vista_requerida_y_sin_crear(self):
        result = self.status()

        self.assertIs(result["view_required"], True)
        self.assertIs(result["view_exists"], False)
        self.assertIs(result["view_synced"], False)
        self.assertIs(result["view_pending"], True)
        self.assertIs(result["synchronized"], False)
        self.assertIs(result["pending"], True)

    def test_vista_al_dia(self):
        self.sync()
        result = self.status()

        self.assertIs(result["view_synced"], True)
        self.assertIs(result["view_pending"], False)
        self.assertIs(result["synchronized"], True)
        self.assertIs(result["pending"], False)

    def test_formula_modificada_deja_la_vista_pendiente(self):
        self.sync()
        self.fields[5]["calculo"] = TOTAL_ADD
        result = self.status()

        self.assertIs(result["view_exists"], True)
        self.assertIs(result["view_synced"], False)
        self.assertIs(result["view_pending"], True)
        self.assertIs(result["pending"], True)

    def test_campo_calculado_agregado_o_eliminado(self):
        self.sync()
        self.fields.append(field("f-nc", "NOMBRE_CAMPO2", "STRING", 9, {"v": 1, "op": "CONCAT", "args": [{"field": "f-nom"}, {"sep": " "}, {"field": "f-cant"}]}))
        self.assertIs(self.status()["view_pending"], True)

        self.fields.pop()
        self.fields = [f for f in self.fields if f["campo_id"] != "f-total"]
        self.assertIs(self.status()["view_pending"], True)

    def test_columna_fisica_nueva_deja_la_vista_pendiente(self):
        self.sync()
        self.fields.append(field("f-x", "EXTRA", "STRING", 9))
        self.tables[PHYS].schema.append(SimpleNamespace(name="EXTRA", field_type="STRING"))

        self.assertIs(self.status()["view_pending"], True)

    def test_vista_huerfana_sin_calculados_esta_pendiente(self):
        self.sync()
        self.fields = base_fields(with_calculated=False)
        result = self.status()

        self.assertIs(result["view_required"], False)
        self.assertIs(result["view_exists"], True)
        self.assertIs(result["view_pending"], True)

    def test_sin_calculados_y_sin_vista(self):
        self.fields = base_fields(with_calculated=False)
        result = self.status()

        self.assertIs(result["view_required"], False)
        self.assertIs(result["view_pending"], False)
        self.assertIs(result["synchronized"], True)

    def test_objeto_ajeno_bloquea(self):
        self.tables[VIEW] = bq_table([], {}, "TABLE")
        result = self.status()

        self.assertIs(result["view_blocked"], True)
        self.assertIs(result["view_pending"], True)

    def test_tabla_inexistente(self):
        del self.tables[PHYS]
        result = self.status()

        self.assertIs(result["exists"], False)
        self.assertIs(result["view_required"], True)
        self.assertIs(result["view_pending"], True)


class TableStatusFlagOff(World):
    enabled = False

    def test_el_contrato_es_el_de_siempre(self):
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.table_sync_status(CAT)

        self.assertEqual(set(result), {"exists", "synchronized", "pending", "missing_columns", "type_mismatches", "physical_fields"})


class ReadSource(World):
    """Con campos calculados activos las lecturas salen de la vista; las escrituras siguen en la tabla fisica."""

    def setUp(self):
        super().setUp()
        self.client.rows = [Row({"total": 2, "matching": 2, "registro_id": "r1", "NOMBRE": "Ana", "EDAD": 30})]

    def last(self):
        return self.client.calls[-1][0]

    def reads(self):
        return [sql for sql, _ in self.client.calls if sql.lstrip().upper().startswith("SELECT")]

    def test_listado_y_conteo_usan_la_vista(self):
        self.sync()
        self.client.calls.clear()
        page = catalog_service.list_records_page(CAT, 10, 0)

        self.assertEqual(page["total"], 2)
        self.assertEqual(page["data"][0]["EDAD"], 30)
        self.assertGreaterEqual(len(self.reads()), 2)

        for sql in self.reads():
            self.assertIn(f"FROM `{VIEW}`", sql)
            self.assertNotIn(f"FROM `{PHYS}`", sql)

    def test_detalle_usa_la_vista(self):
        self.sync()
        record = catalog_service.get_record(CAT, "r1")

        self.assertEqual(record["EDAD"], 30)
        self.assertIn(f"FROM `{VIEW}`", self.last())

    def test_filtros_sobre_un_calculado_usan_la_vista(self):
        self.sync()
        self.client.calls.clear()
        catalog_service.list_records_page(CAT, 10, 0, filters=[{"field": "EDAD", "min": 30}, {"field": "NOMBRE", "value": "an"}])

        for sql in self.reads():
            self.assertIn(f"FROM `{VIEW}`", sql)
            self.assertIn("`EDAD` >=", sql)

    def test_filtro_de_lista_de_valores_sobre_un_calculado(self):
        self.sync()
        self.client.calls.clear()
        catalog_service.list_records_page(CAT, 10, 0, filters=[{"field": "TOTAL", "values": ["10", "20"]}])

        self.assertTrue(all(f"FROM `{VIEW}`" in sql for sql in self.reads()))
        self.assertIn("CAST(`TOTAL` AS STRING)", self.reads()[0])

    def test_busqueda_global_incluye_los_calculados_con_las_reglas_actuales(self):
        self.sync()
        self.client.calls.clear()
        catalog_service.list_records_page(CAT, 10, 0, search="ana")

        sql = self.reads()[0]

        self.assertIn(f"FROM `{VIEW}`", sql)
        self.assertIn("STRPOS(LOWER(CAST(`EDAD` AS STRING))", sql)
        self.assertIn("STRPOS(LOWER(CAST(`TOTAL` AS STRING))", sql)
        self.assertIn("STRPOS(LOWER(CAST(`NOMBRE` AS STRING))", sql)

    def test_valores_distintos_de_un_calculado(self):
        self.sync()
        self.client.rows = [Row({"k": "30", "n": 2}), Row({"k": "31", "n": 1})]
        result = catalog_service.get_distinct_values(CAT, "EDAD")

        self.assertEqual(result["values"], [{"key": "30", "count": 2}, {"key": "31", "count": 1}])
        self.assertIn(f"FROM `{VIEW}`", self.last())
        self.assertIn("CAST(`EDAD` AS STRING)", self.last())

    def test_exportacion_incluye_los_valores_calculados_y_no_la_formula(self):
        self.sync()
        self.client.rows = [Row({"NOMBRE": "Ana", "EDAD": 30, "TOTAL": 15})]
        rows = catalog_service.export_records(CAT, column_count=3, field_names=["NOMBRE", "EDAD", "TOTAL"])

        self.assertEqual(rows, [{"NOMBRE": "Ana", "EDAD": 30, "TOTAL": 15}])
        self.assertIn(f"FROM `{VIEW}`", self.last())
        self.assertIn("SELECT `NOMBRE`, `EDAD`, `TOTAL`", self.last())
        self.assertNotIn("DATE_DIFF", self.last())                                  # la consulta lee la columna de la vista, no recalcula la formula

    def test_exportacion_de_todos_los_campos(self):
        self.sync()
        catalog_service.export_records(CAT, column_count=6, field_names=[f["nombre_campo"] for f in self.fields])

        self.assertIn(f"FROM `{VIEW}`", self.last())

    def test_catalogo_normal_sigue_leyendo_la_tabla_fisica(self):
        self.fields = base_fields(with_calculated=False)
        catalog_service.list_records_page(CAT, 10, 0, search="x")
        catalog_service.get_record(CAT, "r1")
        catalog_service.export_records(CAT, column_count=2, field_names=["NOMBRE"])

        for sql in self.reads():
            self.assertIn(f"FROM `{PHYS}`", sql)
            self.assertNotIn("__calc", sql)

        self.assertNotIn(VIEW, self.fetches)

    def test_las_escrituras_siguen_en_la_tabla_fisica(self):
        self.sync()
        self.client.calls.clear()
        catalog_service.create_record(CAT, {"NOMBRE": "Ana"}, user="u")
        catalog_service.update_record(CAT, "r1", {"NOMBRE": "Bea"}, user="u")

        writes = self.client.sql("INSERT") + self.client.sql("UPDATE")

        self.assertEqual(len(writes), 2)

        for sql in writes:
            self.assertIn(f"`{PHYS}`", sql)
            self.assertNotIn("__calc", sql)

    def test_vista_inexistente_es_409(self):
        for call in (
            lambda: catalog_service.list_records_page(CAT, 10, 0),
            lambda: catalog_service.get_record(CAT, "r1"),
            lambda: catalog_service.get_distinct_values(CAT, "EDAD"),
            lambda: catalog_service.export_records(CAT, column_count=1, field_names=["EDAD"]),
        ):
            with self.assertRaises(CalculatedViewStaleError) as caught:
                call()

            self.assertEqual(caught.exception.status_code, 409)

    def test_vista_desactualizada_es_409_y_no_sirve_valores_viejos(self):
        self.sync()
        self.fields[5]["calculo"] = TOTAL_ADD                                         # formula nueva, vista vieja
        metadata_cache.clear()
        self.client.calls.clear()

        with self.assertRaises(CalculatedViewStaleError):
            catalog_service.list_records_page(CAT, 10, 0)

        self.assertEqual(self.reads(), [])                                           # no se consulto ningun dato

    def test_vista_ajena_es_409(self):
        self.tables[VIEW] = bq_table([], {}, "VIEW")

        with self.assertRaises(CalculatedViewStaleError):
            catalog_service.get_record(CAT, "r1")

    def test_la_frescura_se_cachea_en_lecturas_seguidas(self):
        self.sync()
        self.fetches.clear()
        catalog_service.get_record(CAT, "r1")
        first = len(self.fetches)
        catalog_service.get_record(CAT, "r1")

        self.assertGreater(first, 0)
        self.assertEqual(len(self.fetches), first)


class ReadSourceFlagOff(World):
    enabled = False

    def test_no_consulta_campos_ni_la_vista(self):
        self.client.rows = [Row({"total": 1, "matching": 1})]

        with mock.patch.object(catalog_service, "get_catalog_fields", side_effect=AssertionError("no debe leer campos")):
            catalog_service.list_records_page(CAT, 10, 0)
            catalog_service.get_record(CAT, "r1")

        self.assertNotIn(VIEW, self.fetches)

        for sql, _ in self.client.calls:
            self.assertIn(f"`{PHYS}`", sql)
            self.assertNotIn("__calc", sql)


class AutoSync(World):
    def test_crear_un_calculado_con_tabla_crea_la_vista(self):
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.create_catalog_field(CAT, "EDAD", "Edad", None, False, 20, "u", calculo={"v": 1, "op": "AGE", "args": [{"field": "f-nac"}]})

        self.assertEqual(result["vista"]["action"], "created")
        self.assertEqual(self.view().labels["resource_type"], "calculated-view")

    def test_sin_tabla_fisica_queda_pendiente_sin_error(self):
        del self.tables[PHYS]
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.create_catalog_field(CAT, "EDAD", "Edad", None, False, 20, "u", calculo={"v": 1, "op": "AGE", "args": [{"field": "f-nac"}]}, check_physical=False)

        self.assertEqual(result["vista"], {"action": "pending", "reason": "table_missing"})

    def test_cambiar_la_formula_regenera_la_vista(self):
        self.sync()
        result = catalog_service.update_catalog_field(CAT, "f-total", "Total", None, False, 6, calculo=TOTAL_ADD)

        self.assertEqual(result["vista"]["action"], "updated")
        self.assertIn("SAFE_ADD", self.client.sql("CREATE OR REPLACE VIEW")[-1])

    def test_eliminar_un_calculado_regenera_y_el_ultimo_elimina_la_vista(self):
        self.sync()
        first = catalog_service.deactivate_catalog_field(CAT, "f-total")
        self.assertEqual(first["vista"]["action"], "updated")
        self.assertNotIn("TOTAL", self.client.sql("CREATE OR REPLACE VIEW")[-1])

        last = catalog_service.deactivate_catalog_field(CAT, "f-edad")
        self.assertEqual(last["vista"]["action"], "dropped")
        self.assertIsNone(self.view())

    def test_un_fallo_de_la_vista_no_deshace_la_metadata_y_las_lecturas_avisan(self):
        self.fields = base_fields(with_calculated=False)
        original = self.client.query

        def failing(sql, job_config=None, **kw):
            if sql.strip().startswith("CREATE OR REPLACE VIEW"):
                raise RuntimeError("fallo de BigQuery")

            return original(sql, job_config, **kw)

        with mock.patch.object(self.client, "query", failing):
            result = catalog_service.create_catalog_field(CAT, "EDAD", "Edad", None, False, 20, "u", calculo={"v": 1, "op": "AGE", "args": [{"field": "f-nac"}]})

        self.assertEqual(result["vista"], {"action": "failed"})
        self.assertTrue(any(f["nombre_campo"] == "EDAD" for f in self.fields))         # la metadata si se guardo

        with self.assertRaises(CalculatedViewStaleError):
            catalog_service.get_record(CAT, "r1")

    def test_los_campos_normales_no_sincronizan_la_vista(self):
        result = catalog_service.create_catalog_field(CAT, "EXTRA", "Extra", "STRING", False, 20, "u")

        self.assertNotIn("vista", result)
        self.assertEqual(self.client.sql("CREATE"), [])


class NormalFieldAutoSync(World):
    """M1: cambiar el orden o desactivar un campo NORMAL de un catalogo con calculados cambia el SELECT de la vista; se regenera sola (por firma) en vez de dejar las lecturas en 409."""

    def creates(self):
        return self.client.sql("CREATE OR REPLACE VIEW")

    def test_cambiar_el_orden_de_un_campo_normal_regenera_la_vista(self):
        self.sync()
        result = catalog_service.update_catalog_field(CAT, "f-nom", "Nombre", "STRING", False, 10)

        self.assertEqual(result["vista"]["action"], "updated")
        self.assertEqual(len(self.creates()), 2)
        self.assertTrue(catalog_service.view_status(dict(CATALOG), self.fields, self.tables[PHYS])["view_synced"])
        self.assertIsNotNone(catalog_service._read_ref(dict(CATALOG), CAT))                 # las lecturas no responden 409

    def test_desactivar_un_campo_normal_sin_dependientes_quita_su_columna_de_la_vista_y_no_toca_la_fisica(self):
        self.fields.append(field("f-x", "EXTRA", "STRING", 9))
        self.tables[PHYS].schema.append(SimpleNamespace(name="EXTRA", field_type="STRING"))
        self.sync()
        self.assertIn("`EXTRA`", self.creates()[-1])

        result = catalog_service.deactivate_catalog_field(CAT, "f-x")

        self.assertEqual(result["vista"]["action"], "updated")
        self.assertNotIn("`EXTRA`", self.creates()[-1])
        self.assertIn("EXTRA", [column.name for column in self.tables[PHYS].schema])        # la columna fisica permanece
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.client.sql("ALTER"), [])

    def test_una_dependencia_se_sigue_rechazando_sin_tocar_metadata_ni_vista(self):
        self.sync()
        calls = len(self.client.calls)

        with self.assertRaises(CalculatedFieldRejection) as caught:
            catalog_service.deactivate_catalog_field(CAT, "f-cant")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "field_has_dependents"))
        self.assertEqual(self.client.calls[calls:], [])                                     # ni UPDATE de metadata ni DDL
        self.assertTrue(next(f for f in self.fields if f["campo_id"] == "f-cant")["activo"])

    def test_un_cambio_que_no_afecta_a_la_vista_no_ejecuta_ddl(self):
        self.sync()
        result = catalog_service.update_catalog_field(CAT, "f-nom", "Otra etiqueta", "STRING", False, 1)

        self.assertEqual(result["vista"]["action"], "unchanged")
        self.assertEqual(len(self.creates()), 1)

    def test_un_fallo_del_sync_no_deshace_la_metadata_y_las_lecturas_responden_409(self):
        self.sync()
        original = self.client.query

        def failing(sql, job_config=None, **kw):
            if sql.strip().startswith("CREATE OR REPLACE VIEW"):
                raise RuntimeError("fallo de BigQuery")

            return original(sql, job_config, **kw)

        with mock.patch.object(self.client, "query", failing):
            result = catalog_service.update_catalog_field(CAT, "f-nom", "Nombre", "STRING", False, 10)

        self.assertEqual(result["vista"], {"action": "failed"})
        self.assertEqual(next(f for f in self.fields if f["campo_id"] == "f-nom")["orden"], 10)      # la metadata si se guardo

        with self.assertRaises(CalculatedViewStaleError):
            catalog_service.get_record(CAT, "r1")

    def test_un_catalogo_sin_calculados_no_toca_la_vista(self):
        self.fields = base_fields(with_calculated=False)
        result = catalog_service.update_catalog_field(CAT, "f-nom", "Nombre", "STRING", False, 10)
        deactivated = catalog_service.deactivate_catalog_field(CAT, "f-prec")

        self.assertNotIn("vista", result)
        self.assertNotIn("vista", deactivated)
        self.assertEqual(self.creates(), [])
        self.assertNotIn(VIEW, self.fetches)


class NormalFieldAutoSyncFlagOff(World):
    enabled = False

    def test_con_la_bandera_apagada_no_hay_ddl_de_vista_ni_consultas_a_ella(self):
        result = catalog_service.update_catalog_field(CAT, "f-nom", "Nombre", "STRING", False, 10)
        deactivated = catalog_service.deactivate_catalog_field(CAT, "f-prec")

        self.assertNotIn("vista", result)
        self.assertNotIn("vista", deactivated)
        self.assertEqual(self.client.sql("CREATE"), [])
        self.assertEqual(self.deleted, [])
        self.assertNotIn(VIEW, self.fetches)


class Deletion(World):
    def test_borra_solo_una_vista_propia(self):
        self.sync()

        self.assertTrue(catalog_service._drop_calculated_view(dict(CATALOG)))
        self.assertEqual(self.deleted, [VIEW])

    def test_no_borra_objetos_ajenos_aunque_coincida_el_nombre(self):
        for foreign in (bq_table([], {}, "VIEW"), bq_table([], dict(OWNER), "TABLE"), bq_table([], {"managed_by": "catalog-manager", "catalogo_id": OTHER, "resource_type": "calculated-view"}, "VIEW")):
            self.tables[VIEW] = foreign

            self.assertFalse(catalog_service._drop_calculated_view(dict(CATALOG)))

        self.assertEqual(self.deleted, [])

    def test_sin_vista_no_hace_nada(self):
        self.assertFalse(catalog_service._drop_calculated_view(dict(CATALOG)))
        self.assertEqual(self.deleted, [])

    def test_la_eliminacion_definitiva_borra_la_vista_antes_que_la_tabla(self):
        self.sync()
        removed = []

        with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(CATALOG, activo=False, borrado_solicitado=True, borrado_estado=None)), \
                mock.patch.object(catalog_service, "_set_delete_state", lambda cid, state: None):
            self.client.delete_table = lambda ref, *a, **k: removed.append(ref) or self.tables.pop(ref, None)
            result = catalog_service.approve_permanent_deletion(CAT, delete_physical_table=True)

        self.assertEqual(removed, [VIEW, PHYS])
        self.assertTrue(result["table_dropped"])


class FlagOffSafety(unittest.TestCase):
    """get_catalog_fields REAL con la bandera apagada: un campo calculado nunca se trata como normal."""

    def setUp(self):
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def client(self, rows, calculo_column):
        world = SimpleNamespace(tables={}, fetches=[], deleted=[], apply=lambda sql, params: None)
        client = FakeBQ(world)
        names = ["campo_id", "catalogo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "activo"] + (["calculo"] if calculo_column else [])
        world.tables["p.cm.catalogos_campos"] = bq_table([(n, "STRING") for n in names])
        client.rows = [Row(r) for r in rows]

        return client

    def read(self, rows, calculo_column, enabled=False):
        client = self.client(rows, calculo_column)

        with mock.patch.object(mod.settings, "calculated_fields_enabled", enabled), \
                mock.patch.object(mod.settings, "google_cloud_project", "p"), \
                mock.patch.object(mod.settings, "catalog_manager_dataset", "cm"), \
                mock.patch.object(mod.bigquery_service, "client", client):
            try:
                return client, catalog_service.get_catalog_fields(CAT)
            except HTTPException as error:
                return client, error

    NORMAL = {"campo_id": "1", "nombre_campo": "NOMBRE", "tipo": "STRING", "orden": 1, "activo": True}
    CALC = {"campo_id": "2", "nombre_campo": "EDAD", "tipo": "INT64", "orden": 2, "activo": True, "calculo": '{"v":1,"op":"AGE","args":[{"field":"1"}]}'}

    def test_esquema_sin_migrar_mantiene_la_consulta_y_las_filas_de_siempre(self):
        client, fields = self.read([self.NORMAL], calculo_column=False)

        self.assertNotIn("calculo", client.calls[0][0])
        self.assertEqual(fields, [self.NORMAL])

    def test_esquema_migrado_sin_calculados_devuelve_las_filas_de_siempre(self):
        client, fields = self.read([dict(self.NORMAL, calculo="null")], calculo_column=True)

        self.assertIn("TO_JSON_STRING(calculo)", client.calls[0][0])
        self.assertEqual(fields, [self.NORMAL])                                      # sin las claves calculo/calculado

    def test_esquema_migrado_con_un_calculado_bloquea_el_catalogo(self):
        _, result = self.read([dict(self.NORMAL, calculo=None), self.CALC], calculo_column=True)

        self.assertIsInstance(result, CalculatedFieldsDisabledError)
        self.assertEqual(result.status_code, 409)
        self.assertIn("CALCULATED_FIELDS_ENABLED", result.detail)

    def test_con_la_bandera_encendida_el_mismo_catalogo_funciona(self):
        _, fields = self.read([dict(self.NORMAL, calculo=None), self.CALC], calculo_column=True, enabled=True)

        self.assertEqual([f["calculado"] for f in fields], [False, True])

    def test_la_comprobacion_de_la_columna_se_cachea(self):
        client = self.client([self.NORMAL], False)

        with mock.patch.object(mod.settings, "calculated_fields_enabled", False), mock.patch.object(mod.settings, "google_cloud_project", "p"), \
                mock.patch.object(mod.settings, "catalog_manager_dataset", "cm"), mock.patch.object(mod.bigquery_service, "client", client):
            catalog_service.get_catalog_fields(CAT)
            catalog_service.get_catalog_fields("otro")
            self.assertEqual(client.w.fetches.count("p.cm.catalogos_campos"), 1)

    def test_bandera_encendida_no_comprueba_el_esquema(self):
        client, _ = self.read([dict(self.NORMAL, calculo=None)], calculo_column=True, enabled=True)

        self.assertEqual(client.w.fetches, [])

    def test_bloquea_escrituras_de_registros_campos_y_esquema(self):
        client = self.client([dict(self.NORMAL, calculo=None), self.CALC], True)

        with mock.patch.object(mod.settings, "calculated_fields_enabled", False), mock.patch.object(mod.settings, "google_cloud_project", "p"), \
                mock.patch.object(mod.settings, "catalog_manager_dataset", "cm"), mock.patch.object(mod.bigquery_service, "client", client), \
                mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)):
            for call in (
                lambda: catalog_service.create_record(CAT, {"NOMBRE": "Ana", "EDAD": 5}, user="u"),
                lambda: catalog_service.update_record(CAT, "r1", {"EDAD": 6}, user="u"),
                lambda: catalog_service.create_catalog_field(CAT, "EXTRA", "Extra", "STRING", False, 9, "u"),
                lambda: catalog_service.update_catalog_field(CAT, "1", "Nombre", "STRING", False, 1),
                lambda: catalog_service.deactivate_catalog_field(CAT, "2"),
                lambda: catalog_service.table_sync_status(CAT),
            ):
                metadata_cache.clear()

                with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(CATALOG)), \
                        mock.patch.object(catalog_service, "get_catalog_row_any_status", lambda cid: dict(CATALOG)):
                    with self.assertRaises(CalculatedFieldsDisabledError):
                        call()

        # ninguna metadata se modifico ni se convirtio
        self.assertEqual(client.sql("INSERT") + client.sql("UPDATE") + client.sql("DELETE") + client.sql("ALTER"), [])

    def test_el_esquema_expone_409_en_lugar_de_campos_normales(self):
        client = self.client([dict(self.NORMAL, calculo=None), self.CALC], True)

        with mock.patch.object(mod.settings, "calculated_fields_enabled", False), mock.patch.object(mod.settings, "google_cloud_project", "p"), \
                mock.patch.object(mod.settings, "catalog_manager_dataset", "cm"), mock.patch.object(mod.bigquery_service, "client", client), \
                mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="orgA", catalog=dict(CATALOG))), \
                mock.patch.object(routes, "serialize_catalog", lambda user, catalog: {}):
            with self.assertRaises(CalculatedFieldsDisabledError):
                routes.get_catalog_schema(CAT, {"usuario_id": "u", "roles": []})


class QueryCost(World):
    """La vista pasa por GovernedClient: maximum_bytes_billed y etiquetas como cualquier consulta de datos."""

    def setUp(self):
        super().setUp()
        self.inner_calls = []
        outer = self

        class Inner(FakeBQ):
            def query(self, sql, job_config=None, **kw):
                outer.inner_calls.append((sql, job_config))

                return FakeBQ.query(self, sql, job_config, **kw)

        inner = Inner(self)
        inner.rows = [Row({"total": 1, "matching": 1, "registro_id": "r1", "k": "30", "n": 1, "EDAD": 30})]
        self.client = inner
        governed = GovernedClient(inner, metadata_dataset="catalog_manager", base_labels={"environment": "test"})

        patcher = mock.patch.object(mod.bigquery_service, "client", governed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_las_lecturas_desde_la_vista_llevan_presupuesto_y_etiquetas(self):
        self.sync()
        self.inner_calls.clear()
        catalog_service.list_records_page(CAT, 10, 0)
        catalog_service.get_record(CAT, "r1")
        catalog_service.get_distinct_values(CAT, "EDAD")
        catalog_service.export_records(CAT, column_count=1, field_names=["EDAD"])

        reads = [(sql, config) for sql, config in self.inner_calls if sql.lstrip().upper().startswith("SELECT")]

        self.assertGreaterEqual(len(reads), 5)

        for sql, config in reads:
            self.assertIn("__calc", sql)
            self.assertIsNotNone(config.maximum_bytes_billed, sql)
            self.assertGreater(config.maximum_bytes_billed, 0)
            self.assertIn("operation", config.labels)

        budgets = {sql: config.maximum_bytes_billed for sql, config in reads}
        self.assertTrue(any(value == limits.bq_list_max_bytes for value in budgets.values()))

    def test_el_ddl_de_la_vista_tambien_pasa_por_el_cliente_gobernado(self):
        self.inner_calls.clear()
        self.sync()
        ddl = [(sql, config) for sql, config in self.inner_calls if sql.strip().startswith("CREATE OR REPLACE VIEW")]

        self.assertEqual(len(ddl), 1)
        self.assertEqual(ddl[0][1].labels["operation"], "ddl")

    def test_el_servicio_no_crea_otro_camino_a_bigquery(self):
        with open(mod.__file__, encoding="utf-8") as handle:
            source = handle.read()

        self.assertNotIn("bigquery.Client(", source)


if __name__ == "__main__":
    unittest.main()

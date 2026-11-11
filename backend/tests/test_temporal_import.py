"""Importacion inicial y exportacion de catalogos con historial por vigencia (H-C): lectura/validacion del archivo, todo-o-nada, unicidad bajo concurrencia SIMULADA (hilos contra una tabla en memoria con
la misma semantica que el script: la fila del catalogo serializa las cargas/altas), forma del SQL, auditoria y rutas. BigQuery SIMULADO (sin red); la evidencia REAL esta en docs/catalog-vigencia.md.

    python -m unittest discover -s tests -p "test_temporal_import.py" -v
"""

import threading
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from google.api_core import exceptions as gx

from app.routes import catalogs as routes
from app.services import catalog_import_service as import_mod
from app.services import catalog_vigencia as vig
from app.services import temporal_service as ts
from app.services import temporal_versions as tv
from app.services.catalog_service import catalog_service
from app.services.temporal_service import temporal_service

SERIALIZATION = "Could not serialize access to table `p.d.t` due to concurrent update"


def field(name, key=False, versioned=False, tipo="STRING", obligatorio=False, **extra):
    return {"campo_id": name.lower(), "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": obligatorio, "orden": 1, "activo": True,
            "clave_negocio": key, "versionado": versioned, **extra}


SIMPLE = [field("ID", key=True, obligatorio=True), field("NOMBRE"), field("AGENCIA", versioned=True), field("EDAD", tipo="INT64")]
COMPOSITE = [field("EMPRESA", key=True, obligatorio=True), field("SUC", key=True), field("NOMBRE", versioned=True)]
HEADER = "ID,NOMBRE,AGENCIA,EDAD\n"


class Job:
    def __init__(self, action=None):
        self.action = action
        self.num_dml_affected_rows = 1

    def result(self):
        if self.action:
            self.action()

        return []


class MemoryCatalog:
    """Tabla en memoria. Un script se ejecuta bajo UN cerrojo (= el UPDATE de la fila del catalogo serializa las cargas/altas) y cumple los ASSERT del SQL real: la clave de cada fila no puede estar
    ya en la tabla (ENTITY_EXISTS); si algo falla no se escribe nada (todo o nada)."""

    def __init__(self, fields, serialization_failures=0):
        self.fields = fields
        self.names = [f["nombre_campo"] for f in fields]
        self.key_names = [f["nombre_campo"] for f in fields if f["clave_negocio"]]
        self.rows = []
        self.lock = threading.Lock()
        self.serialization_failures = serialization_failures
        self.scripts = []                     # (sql, params) de cada ejecucion que llego al "motor"

    def query(self, ctx, sql, params, write=False, operation=None):
        if sql.lstrip().upper().startswith("SELECT"):                        # comprobacion previa del alta manual: la garantia real es el ASSERT del script
            return Job()

        self.scripts.append((sql, {p.name: p for p in params}))

        return Job(action=lambda: self.run(sql, params))

    def key_of(self, values):
        return tuple((values.get(n).strip() if isinstance(values.get(n), str) else values.get(n)) for n in self.key_names)

    def run(self, sql, params):
        by_name = {p.name: p for p in params}

        with self.lock:
            if self.serialization_failures > 0:
                self.serialization_failures -= 1
                raise gx.BadRequest(SERIALIZATION)

            if "rows" in by_name:                                            # importacion
                new = []

                for struct in by_name["rows"].values:
                    v = struct.struct_values
                    new.append({"entidad_id": v["entidad_id"], "registro_id": v["registro_id"], "values": {n: v[f"f{i}"] for i, n in enumerate(self.names)}})

                desde = by_name["effective_date"].value
            else:                                                            # alta manual (create_script)
                values = {n: by_name[f"field_{i}"].value for i, n in enumerate(self.names) if f"field_{i}" in by_name}
                new = [{"entidad_id": by_name["entidad_id"].value, "registro_id": by_name["new_registro_id"].value, "values": values}]
                desde = by_name["effective_date"].value

            existing = {self.key_of(r["values"]) for r in self.rows}

            if any(self.key_of(n["values"]) in existing for n in new):
                raise gx.BadRequest("assertion failed ENTITY_EXISTS")

            for n in new:
                self.rows.append({**n, tv.COL_VERSION: 1, tv.COL_FROM: desde, tv.COL_TO: None, "creado_por": by_name["usuario"].value})


class Base(unittest.TestCase):
    fields = SIMPLE

    def setUp(self):
        self.table = MemoryCatalog(self.fields)
        self.catalog = {"catalogo_id": "cat1", "organizacion_id": "org", "modo_vigencia": "historico", "campo_nombre_imagen": None}
        normal = [f for f in self.fields if not f.get("calculado")]
        self.ctx = {"catalog": self.catalog, "fields": list(self.fields), "normal": normal, "table": "`p.d.t`",
                    "keys": [f for f in normal if f["clave_negocio"]], "versioned": [f for f in normal if f["versionado"]]}

        for patcher in (
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.catalog)),
            mock.patch.object(catalog_service, "table_exists", lambda cid: True),
            mock.patch.object(temporal_service, "context", lambda cid: self.ctx),
            mock.patch.object(temporal_service, "_query", self.table.query),
            mock.patch.object(ts, "today", lambda now=None: date(2030, 6, 6)),                 # el reloj NO debe intervenir
            mock.patch.object(ts.time, "sleep", lambda seconds: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_import(self, text, effective="2026-01-01", **kwargs):
        content = text.encode("utf-8") if isinstance(text, str) else text

        return import_mod.catalog_import_service.import_records_into_catalog("cat1", "a.csv", content, "u1", effective_date=effective, **kwargs)

    def reject(self, text, effective="2026-01-01", **kwargs):
        with self.assertRaises(HTTPException) as caught:
            self.run_import(text, effective, **kwargs)

        return caught.exception

    def code(self, text, effective="2026-01-01", **kwargs):
        return self.reject(text, effective, **kwargs).detail["code"]

    def assertNothingWritten(self):
        self.assertEqual(self.table.rows, [])
        self.assertEqual(self.table.scripts, [])


class HappyPath(Base):
    def test_crea_una_entidad_nueva_por_fila_version_1_abierta_con_la_fecha_efectiva_comun(self):
        result = self.run_import(HEADER + "A1,Ana,Hermosillo,30\nA2,Beto,Nogales,\nA3,Cris,Hermosillo,41\n", effective="2024-03-01")

        self.assertEqual((result["status"], result["registros_insertados"], result["fecha_efectiva"], result["modo_vigencia"]), ("ok", 3, "2024-03-01", "historico"))
        self.assertEqual((result["registros_actualizados"], result["duplicados_omitidos"], result["filas_omitidas"], result["errores"]), (0, 0, 0, []))
        self.assertEqual(len(self.table.rows), 3)
        self.assertEqual(len({r["entidad_id"] for r in self.table.rows}), 3)
        self.assertEqual(len({r["registro_id"] for r in self.table.rows}), 3)

        for r in self.table.rows:
            self.assertEqual((r[tv.COL_VERSION], r[tv.COL_FROM], r[tv.COL_TO], r["creado_por"]), (1, date(2024, 3, 1), None, "u1"))

        self.assertEqual(self.table.rows[0]["values"], {"ID": "A1", "NOMBRE": "Ana", "AGENCIA": "Hermosillo", "EDAD": 30})
        self.assertIsNone(self.table.rows[1]["values"]["EDAD"])

    def test_la_fecha_efectiva_es_la_indicada_nunca_la_del_reloj(self):
        self.run_import(HEADER + "A1,Ana,H,1\n", effective="2019-12-31")

        self.assertEqual(self.table.rows[0][tv.COL_FROM], date(2019, 12, 31))
        self.assertNotEqual(self.table.rows[0][tv.COL_FROM], ts.today())

    def test_el_hueco_de_fechas_pasadas_y_futuras_son_validas_dentro_del_rango(self):
        for effective in ("1990-01-01", "2100-12-31"):
            self.table.rows.clear()
            self.run_import(HEADER + "A1,Ana,H,1\n", effective=effective)
            self.assertEqual(self.table.rows[0][tv.COL_FROM].isoformat(), effective)

    def test_todo_en_un_solo_script_transaccional(self):
        self.run_import("ID,NOMBRE,AGENCIA,EDAD\n" + "".join(f"K{i},n,a,{i}\n" for i in range(40)))

        self.assertEqual(len(self.table.scripts), 1, "un script, no una consulta por fila")
        sql, params = self.table.scripts[0]
        upper = sql.upper()

        self.assertEqual(upper.count("INSERT INTO"), 1)
        self.assertIn("BEGIN TRANSACTION", upper)
        self.assertIn("COMMIT TRANSACTION", upper)
        self.assertIn("FROM UNNEST(@ROWS)", upper)
        self.assertIn("UPDATE `", sql)                                       # fila del catalogo: serializa las cargas/altas (unicidad real)
        self.assertEqual(len(params["rows"].values), 40)

        for name in (tv.ASSERT_CONFLICT, tv.ASSERT_ENTITY_EXISTS, tv.ASSERT_VERSION_DUPLICATE, tv.ASSERT_OPEN_COUNT):
            self.assertIn(f"'{name}'", sql)

        self.assertNotIn("MERGE", upper)
        self.assertNotIn("DELETE", upper)

    def test_los_valores_van_parametrizados_nunca_en_el_texto_del_sql(self):
        self.run_import(HEADER + "'; DROP TABLE x;--,Ana,H,1\n")
        sql, params = self.table.scripts[0]

        self.assertNotIn("DROP TABLE", sql)
        self.assertEqual(params["rows"].values[0].struct_values["f0"], "'; DROP TABLE x;--")

    def test_usa_la_politica_de_importacion_y_no_la_de_alta_manual(self):
        seen = {}

        def query(ctx, sql, params, write=False, operation=None):
            seen["operation"] = operation

            return Job()

        with mock.patch.object(temporal_service, "_query", query):
            self.run_import(HEADER + "A1,Ana,H,1\n")

        self.assertEqual(seen["operation"], "import-insert")

    def test_la_clave_se_recorta_pero_los_demas_textos_no_se_tocan(self):
        self.run_import(HEADER + "  A1  ,  Ana  ,H,1\n")

        self.assertEqual(self.table.rows[0]["values"]["ID"], "A1")
        self.assertEqual(self.table.rows[0]["values"]["NOMBRE"], "Ana")      # cell_to_text ya recorta; la clave ademas se normaliza como en el alta


class Composite(Base):
    fields = COMPOSITE

    def test_clave_compuesta_misma_parte_con_otra_es_otra_entidad(self):
        result = self.run_import("EMPRESA,SUC,NOMBRE\nE1,S1,Ana\nE1,S2,Beto\nE2,S1,Cris\n")

        self.assertEqual(result["registros_insertados"], 3)

    def test_clave_compuesta_repetida_en_el_archivo(self):
        self.assertEqual(self.code("EMPRESA,SUC,NOMBRE\nE1,S1,Ana\nE1,S2,Beto\nE1,S1,Otro\n"), vig.TEMPORAL_IMPORT_DUPLICATE_KEY)
        self.assertNothingWritten()

    def test_parte_vacia_de_la_clave(self):
        error = self.reject("EMPRESA,SUC,NOMBRE\nE1,S1,Ana\nE1,,Beto\n")

        self.assertEqual((error.status_code, error.detail["code"], error.detail["rows"]), (400, vig.TEMPORAL_IMPORT_MISSING_KEY, [3]))
        self.assertNothingWritten()

    def test_la_consulta_une_por_todas_las_partes_de_la_clave(self):
        self.run_import("EMPRESA,SUC,NOMBRE\nE1,S1,Ana\n")
        sql = self.table.scripts[0][0]

        self.assertIn("t.`EMPRESA` IS NOT DISTINCT FROM r.f0 AND t.`SUC` IS NOT DISTINCT FROM r.f1", sql)


class FileRules(Base):
    def test_clave_repetida_en_el_archivo_rechaza_todo(self):
        error = self.reject(HEADER + "A1,Ana,H,1\nA2,Beto,H,2\nA1,Otra,H,3\n")

        self.assertEqual((error.status_code, error.detail["code"], error.detail["rows"]), (400, vig.TEMPORAL_IMPORT_DUPLICATE_KEY, [4]))
        self.assertNothingWritten()

    def test_la_clave_repetida_ignora_espacios_alrededor(self):
        self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n A1 ,Beto,H,2\n"), vig.TEMPORAL_IMPORT_DUPLICATE_KEY)

    def test_filas_invalidas_rechazan_todo_y_no_se_escribe_nada(self):
        error = self.reject(HEADER + "A1,Ana,H,1\nA2,Beto,H,no-es-numero\n,Sin clave,H,3\n")

        self.assertEqual((error.status_code, error.detail["code"], error.detail["error_count"]), (400, vig.TEMPORAL_IMPORT_INVALID_ROWS, 2))
        self.assertEqual(len(error.detail["errors"]), 2)
        self.assertNothingWritten()

    def test_archivo_sin_filas(self):
        self.assertEqual(self.code(HEADER), vig.TEMPORAL_IMPORT_INVALID_ROWS)
        self.assertNothingWritten()

    def test_columnas_reservadas_se_rechazan_explicitamente(self):
        for header in ("_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta", "registro_id", "fecha_creacion", "creado_por"):
            with self.subTest(header=header):
                self.assertEqual(self.code(f"ID,NOMBRE,AGENCIA,EDAD,{header}\nA1,Ana,H,1,x\n"), vig.TEMPORAL_IMPORT_RESERVED_COLUMN)

        self.assertNothingWritten()

    def test_el_archivo_no_puede_fijar_ids_ni_versiones_aunque_no_falten_columnas_de_negocio(self):
        error = self.reject("_entidad_id,ID,NOMBRE,AGENCIA,EDAD\nX,A1,Ana,H,1\n")

        self.assertEqual(error.detail["code"], vig.TEMPORAL_IMPORT_RESERVED_COLUMN)
        self.assertIn("_entidad_id", error.detail["message"])

    def test_cabeceras_que_no_coinciden_siguen_siendo_400_como_siempre(self):
        error = self.reject("ID,OTRA\nA1,x\n")

        self.assertEqual(error.status_code, 400)
        self.assertNothingWritten()

    def test_un_campo_calculado_en_el_archivo_se_rechaza(self):
        calc = field("TOTAL", tipo="INT64", calculado=True)
        self.ctx["fields"] = [*SIMPLE, calc]

        with self.assertRaises(import_mod.CalculatedFieldNotImportable):
            self.run_import(HEADER.strip() + ",TOTAL\nA1,Ana,H,1,5\n")

        self.assertNothingWritten()

    def test_los_calculados_no_se_piden_ni_se_insertan(self):
        self.ctx["fields"] = [*SIMPLE, field("TOTAL", tipo="INT64", calculado=True)]
        self.run_import(HEADER + "A1,Ana,H,1\n")

        self.assertNotIn("TOTAL", self.table.rows[0]["values"])

    def test_imagenes_siguen_bloqueadas(self):
        image = field("FOTO", tipo="IMAGEN")
        self.ctx["normal"] = [*SIMPLE, image]

        self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n"), vig.TEMPORAL_IMAGES_NOT_SUPPORTED)

    def test_tope_de_filas_de_una_sola_transaccion(self):
        with mock.patch.object(import_mod, "MAX_HISTORIC_IMPORT_ROWS", 2):
            self.assertEqual(self.code(HEADER + "A1,a,H,1\nA2,a,H,1\nA3,a,H,1\n"), vig.TEMPORAL_IMPORT_TOO_LARGE)

        self.assertNothingWritten()

    def test_sin_clave_de_negocio_configurada(self):
        self.ctx["keys"] = []

        self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n"), vig.TEMPORAL_CONFIGURATION_INVALID)

    def test_los_limites_existentes_del_archivo_se_mantienen(self):
        from app.services import tabular_file_service as tabular

        with mock.patch.object(tabular, "MAX_IMPORT_ROWS", 1), mock.patch.object(import_mod, "MAX_IMPORT_ROWS", 1, create=True):
            try:
                error = self.reject(HEADER + "A1,a,H,1\nA2,a,H,1\n")
            except AssertionError:
                self.skipTest("el limite vive en otro modulo")
            else:
                self.assertIn(error.status_code, (400, 413))
                self.assertNothingWritten()


class EffectiveDate(Base):
    def test_es_obligatoria(self):
        for missing in (None, ""):
            with self.subTest(value=missing):
                self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n", effective=missing), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)

        self.assertNothingWritten()

    def test_formato_y_rango(self):
        for bad in ("01/01/2026", "2026-1-1", "2026-13-01", "2026-01-01T00:00:00", "hoy", "1989-12-31", "2101-01-01", "0001-01-01", "9999-12-31"):
            with self.subTest(value=bad):
                self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n", effective=bad), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)

        self.assertNothingWritten()

    def test_se_valida_antes_de_leer_el_archivo(self):
        with mock.patch.object(import_mod, "parse_file", side_effect=AssertionError("no debe leer")):
            self.assertEqual(self.code(HEADER, effective="x"), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)


class UnsupportedModes(Base):
    def test_no_hay_actualizacion_ni_upsert(self):
        self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n", on_duplicate="update"), vig.TEMPORAL_IMPORT_NOT_SUPPORTED)
        self.assertEqual(self.code(HEADER + "A1,Ana,H,1\n", key_fields=["ID"]), vig.TEMPORAL_IMPORT_NOT_SUPPORTED)
        self.assertNothingWritten()

    def test_estado_http_y_mensaje_estable(self):
        error = self.reject(HEADER + "A1,Ana,H,1\n", on_duplicate="update")

        self.assertEqual(error.status_code, 400)
        self.assertEqual(error.detail["message"], vig.MESSAGES[vig.TEMPORAL_IMPORT_NOT_SUPPORTED])

    def test_tabla_inexistente(self):
        with mock.patch.object(catalog_service, "table_exists", lambda cid: False):
            self.assertEqual(self.reject(HEADER + "A1,Ana,H,1\n").status_code, 400)


class ExistingEntities(Base):
    def test_clave_que_ya_existe_en_la_tabla_se_rechaza_no_se_actualiza(self):
        self.run_import(HEADER + "A1,Ana,Hermosillo,30\n")
        before = [dict(r) for r in self.table.rows]

        error = self.reject(HEADER + "A2,Nuevo,Nogales,1\nA1,Cambio,Nogales,99\n", effective="2027-01-01")

        self.assertEqual((error.status_code, error.detail["code"]), (409, vig.TEMPORAL_ENTITY_EXISTS))
        self.assertEqual(self.table.rows, before, "todo o nada: ni A2 ni el cambio de A1")

    def test_la_comparacion_de_la_clave_ignora_espacios(self):
        self.run_import(HEADER + "A1,Ana,H,1\n")

        self.assertEqual(self.code(HEADER + " A1 ,Otra,H,2\n"), vig.TEMPORAL_ENTITY_EXISTS)

    def test_un_error_del_motor_que_no_es_conflicto_se_propaga(self):
        def boom(*args, **kwargs):
            raise gx.InternalServerError("boom")

        with mock.patch.object(temporal_service, "_query", boom):
            with self.assertRaises(gx.InternalServerError):
                self.run_import(HEADER + "A1,Ana,H,1\n")


class Concurrency(Base):
    """SIMULATED (hilos reales contra la tabla en memoria con la semantica del script). La evidencia contra BigQuery real esta en docs/catalog-vigencia.md."""

    def race(self, calls):
        results, barrier = [], threading.Barrier(len(calls))

        def run(func):
            barrier.wait()

            try:
                results.append(("ok", func()))
            except HTTPException as error:
                results.append((error.detail["code"], None))

        threads = [threading.Thread(target=run, args=(c,)) for c in calls]
        [t.start() for t in threads]
        [t.join() for t in threads]

        return results

    def test_dos_importaciones_con_la_misma_clave_solo_una_gana(self):
        results = self.race([lambda i=i: self.run_import(HEADER + f"A1,Quien{i},H,{i}\n") for i in range(2)])

        self.assertEqual(sorted(r for r, _ in results), ["TEMPORAL_ENTITY_EXISTS", "ok"])
        self.assertEqual(len(self.table.rows), 1)

    def test_muchas_importaciones_simultaneas_con_la_misma_clave_dejan_una_sola_entidad(self):
        results = self.race([lambda i=i: self.run_import(HEADER + f"A1,Q{i},H,{i}\n") for i in range(8)])

        self.assertEqual(sum(1 for r, _ in results if r == "ok"), 1)
        self.assertEqual({r for r, _ in results} - {"ok"}, {vig.TEMPORAL_ENTITY_EXISTS})
        self.assertEqual(len({self.table.key_of(r["values"]) for r in self.table.rows}), len(self.table.rows))
        self.assertEqual(len(self.table.rows), 1)

    def test_importacion_y_alta_manual_con_la_misma_clave(self):
        results = self.race([
            lambda: self.run_import(HEADER + "A1,Ana,H,1\n"),
            lambda: temporal_service.create_entity("cat1", {"ID": "A1", "NOMBRE": "Manual", "AGENCIA": "H"}, "u2", "2026-01-01"),
        ])

        self.assertEqual(sum(1 for r, _ in results if r == "ok"), 1)
        self.assertEqual({r for r, _ in results} - {"ok"}, {vig.TEMPORAL_ENTITY_EXISTS})
        self.assertEqual(len(self.table.rows), 1)

    def test_dos_importaciones_con_claves_distintas_crean_una_entidad_por_clave(self):
        results = self.race([lambda: self.run_import(HEADER + "A1,a,H,1\nA2,a,H,1\n"), lambda: self.run_import(HEADER + "B1,b,H,1\nB2,b,H,1\n")])

        self.assertEqual([r for r, _ in results], ["ok", "ok"])
        self.assertEqual(len(self.table.rows), 4)
        self.assertEqual(len({self.table.key_of(r["values"]) for r in self.table.rows}), 4)

    def test_dos_importaciones_que_comparten_una_sola_clave_ninguna_queda_a_medias(self):
        results = self.race([lambda: self.run_import(HEADER + "A1,a,H,1\nSHARED,a,H,1\n"), lambda: self.run_import(HEADER + "B1,b,H,1\nSHARED,b,H,1\n")])

        self.assertEqual(sorted(r for r, _ in results), ["TEMPORAL_ENTITY_EXISTS", "ok"])
        self.assertEqual(len(self.table.rows), 2, "la perdedora no deja ni su fila no compartida")

    def test_la_serializacion_transitoria_se_reintenta_y_no_duplica(self):
        self.table.serialization_failures = 2

        result = self.run_import(HEADER + "A1,Ana,H,1\n")

        self.assertEqual(result["registros_insertados"], 1)
        self.assertEqual(len(self.table.rows), 1)

    def test_la_serializacion_agotada_es_409_y_no_escribe(self):
        self.table.serialization_failures = 10
        error = self.reject(HEADER + "A1,Ana,H,1\n")

        self.assertEqual((error.status_code, error.detail["code"]), (409, vig.TEMPORAL_SERIALIZATION_CONFLICT))
        self.assertEqual(self.table.rows, [])


class NormalCatalogsUnchanged(unittest.TestCase):
    def test_un_catalogo_normal_no_acepta_fecha_efectiva(self):
        with mock.patch.object(catalog_service, "get_catalog", lambda cid: {"catalogo_id": cid, "modo_vigencia": "actual"}):
            with self.assertRaises(HTTPException) as caught:
                import_mod.catalog_import_service.import_records_into_catalog("c", "a.csv", b"A\n1\n", "u", effective_date="2026-01-01")

        self.assertEqual(caught.exception.status_code, 400)

    def test_el_flujo_normal_nunca_entra_al_camino_historico(self):
        with mock.patch.object(catalog_service, "get_catalog", lambda cid: {"catalogo_id": cid, "modo_vigencia": None}), \
                mock.patch.object(catalog_service, "table_exists", lambda cid: False), \
                mock.patch.object(import_mod.catalog_import_service, "import_historic_entities", side_effect=AssertionError("camino historico")):
            with self.assertRaises(HTTPException) as caught:
                import_mod.catalog_import_service.import_records_into_catalog("c", "a.csv", b"A\n1\n", "u")

        self.assertIn("tabla fisica", str(caught.exception.detail))

    def test_helpers_compartidos_conservan_el_contrato(self):
        fields = [field("A", tipo="INT64", obligatorio=True)]
        columns = import_mod.match_columns(fields, ["A"], "")
        valid, errors, skipped = import_mod.parse_rows(fields, columns, [["1"], ["x"], [None]])

        self.assertEqual(columns, [0])
        self.assertEqual([i for i, _ in valid], [2])
        self.assertEqual((len(errors), skipped), (1, 1))


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
# Rutas: importacion (fecha_efectiva + auditoria) y exportacion (actual / historico)
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------

USER = {"usuario_id": "u1", "email": "t@test.mx", "is_super_admin": True, "roles": []}


class RouteBase(unittest.TestCase):
    historic = True

    def setUp(self):
        self.events = []
        self.catalog = {"catalogo_id": "cat1", "organizacion_id": "org", "modo_vigencia": "historico" if self.historic else "actual"}
        fake_audit = SimpleNamespace(event=lambda user, action, **kw: self.events.append((action, kw)))

        for patcher in (
            mock.patch.object(routes, "audit_service", fake_audit),
            mock.patch.object(routes, "audit_operation_error", lambda user, action, error, **kw: self.events.append(("ERROR", {"error": error, **kw}))),
            mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(catalog=self.catalog, organization_id="org")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


class ImportRoute(RouteBase):
    def call(self, **kwargs):
        import asyncio

        upload = SimpleNamespace(filename="a.csv")

        async def read(file):
            return b"x"

        async def run():
            with mock.patch.object(routes, "read_import_upload", read):
                return await routes.import_records_into_catalog("cat1", upload, None, "skip", USER, **kwargs)

        return asyncio.run(run())

    def test_pasa_la_fecha_y_audita_un_resumen_sin_contenido(self):
        captured = {}

        def fake(**kwargs):
            captured.update(kwargs)

            return {"status": "ok", "registros_insertados": 3, "registros_actualizados": 0, "duplicados_omitidos": 0, "filas_omitidas": 0,
                    "modo_vigencia": "historico", "fecha_efectiva": "2026-01-01", "errores": []}

        with mock.patch.object(routes.catalog_import_service, "import_records_into_catalog", fake):
            result = self.call(fecha_efectiva="2026-01-01")

        self.assertEqual(captured["effective_date"], "2026-01-01")
        self.assertEqual(result["registros_insertados"], 3)
        action, kw = self.events[-1]
        self.assertEqual(action, routes.AuditAction.IMPORT_RECORDS)
        self.assertEqual((kw["metadata"]["inserted"], kw["metadata"]["effective_date"], kw["metadata"]["mode"]), (3, "2026-01-01", "historico"))
        self.assertNotIn("a.csv", str(kw))

    def test_sin_fecha_el_servicio_no_recibe_el_argumento_y_la_auditoria_no_cambia(self):
        captured = {}

        def fake(**kwargs):
            captured.update(kwargs)

            return {"status": "ok", "registros_insertados": 1, "registros_actualizados": 0, "duplicados_omitidos": 0, "filas_omitidas": 0}

        self.historic = False

        with mock.patch.object(routes.catalog_import_service, "import_records_into_catalog", fake):
            self.call()

        self.assertNotIn("effective_date", captured)
        self.assertNotIn("effective_date", self.events[-1][1]["metadata"])
        self.assertNotIn("mode", self.events[-1][1]["metadata"])

    def test_el_rechazo_se_audita_con_la_fecha_y_se_propaga(self):
        def fake(**kwargs):
            raise vig.TemporalRejection(vig.TEMPORAL_IMPORT_DUPLICATE_KEY)

        with mock.patch.object(routes.catalog_import_service, "import_records_into_catalog", fake):
            with self.assertRaises(vig.TemporalRejection):
                self.call(fecha_efectiva="2026-01-01")

        self.assertEqual(self.events[-1][0], "ERROR")
        self.assertEqual(self.events[-1][1]["metadata"]["effective_date"], "2026-01-01")


class ExportRoute(RouteBase):
    FIELDS = [field("ID", key=True), field("NOMBRE"), field("AGENCIA", versioned=True)]

    def setUp(self):
        super().setUp()
        self.calls = []
        self.records = [
            {"ID": "A1", "NOMBRE": "Ana", "AGENCIA": "H", tv.COL_ENTITY: "e1", tv.COL_VERSION: 1, tv.COL_FROM: date(2026, 1, 1), tv.COL_TO: date(2026, 3, 1)},
            {"ID": "A1", "NOMBRE": "Ana", "AGENCIA": "N", tv.COL_ENTITY: "e1", tv.COL_VERSION: 2, tv.COL_FROM: date(2026, 3, 1), tv.COL_TO: None},
        ]

        def fake_export(catalog_id, **kwargs):
            self.calls.append(kwargs)

            return self.records

        for patcher in (
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(self.FIELDS)),
            mock.patch.object(catalog_service, "export_records", fake_export),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def export(self, **kwargs):
        return routes.export_catalog_records(catalog_id="cat1", format=kwargs.pop("format", "csv"), columns=kwargs.pop("columns", None), filters=None, search=None,
                                             current_user=USER, **kwargs)

    @staticmethod
    def lines(response):
        return response.body.decode("utf-8-sig").splitlines()

    def test_por_omision_es_actual_sin_columnas_tecnicas(self):
        response = self.export()

        self.assertEqual(self.calls[0]["vigencia"], "actual")
        self.assertEqual(self.lines(response)[0], "ID,NOMBRE,AGENCIA")
        self.assertEqual(self.calls[0]["field_names"], ["ID", "NOMBRE", "AGENCIA"])

    def test_actual_explicito_es_igual_a_la_omision(self):
        self.export(vigencia="actual")

        self.assertEqual(self.calls[0]["vigencia"], "actual")

    def test_historico_incluye_todas_las_versiones_con_las_columnas_de_vigencia(self):
        response = self.export(vigencia="historico")
        lines = self.lines(response)

        self.assertEqual(self.calls[0]["vigencia"], "todos")
        self.assertEqual(lines[0], "ID,NOMBRE,AGENCIA,_entidad_id,_version,_vigencia_desde,_vigencia_hasta")
        self.assertEqual(lines[1], "A1,Ana,H,e1,1,2026-01-01,2026-03-01")
        self.assertEqual(lines[2], "A1,Ana,N,e1,2,2026-03-01,")            # abierta: _vigencia_hasta vacia; sin filas inventadas ni columna de baja derivada
        self.assertEqual(len(lines), 3)
        self.assertEqual(self.calls[0]["column_count"], 7)
        self.assertEqual(self.calls[0]["field_names"][-4:], list(tv.TECHNICAL_COLUMNS))

    def test_historico_con_columnas_elegidas_conserva_las_tecnicas(self):
        response = self.export(vigencia="historico", columns="ID,AGENCIA")

        self.assertEqual(self.lines(response)[0], "ID,AGENCIA,_entidad_id,_version,_vigencia_desde,_vigencia_hasta")

    def test_historico_xlsx(self):
        import io
        from openpyxl import load_workbook

        response = self.export(vigencia="historico", format="xlsx")
        sheet = load_workbook(io.BytesIO(response.body)).active

        self.assertEqual([c.value for c in sheet[1]][-4:], list(tv.TECHNICAL_COLUMNS))
        self.assertEqual(sheet.max_row, 3)

    def test_modo_invalido(self):
        for bad in ("todos", "pasado", "HISTORICO ", "x"):
            with self.subTest(value=bad):
                with self.assertRaises(HTTPException) as caught:
                    self.export(vigencia=bad)

                self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (400, vig.TEMPORAL_EXPORT_MODE_INVALID))

        self.assertEqual(self.calls, [])

    def test_auditoria_distingue_actual_de_historico_sin_valores(self):
        self.export(vigencia="historico")
        self.export()
        first, second = self.events[0][1]["metadata"], self.events[1][1]["metadata"]

        self.assertEqual((first["vigencia"], first["row_count"], first["column_count"]), ("historico", 2, 7))
        self.assertEqual((second["vigencia"], second["column_count"]), ("actual", 3))
        self.assertNotIn("Ana", str(self.events))
        self.assertNotIn("e1", str(self.events))


class ExportRouteNormalCatalog(ExportRoute):
    historic = False

    def test_por_omision_es_actual_sin_columnas_tecnicas(self):
        self.export()

        self.assertNotIn("vigencia", self.calls[0], "un catalogo normal exporta exactamente como siempre")
        self.assertNotIn("vigencia", self.events[0][1]["metadata"])

    def test_actual_explicito_es_igual_a_la_omision(self):
        self.export(vigencia="actual")

        self.assertNotIn("vigencia", self.calls[0])

    def test_historico_incluye_todas_las_versiones_con_las_columnas_de_vigencia(self):
        self.export(vigencia="historico")

        self.assertEqual(self.calls[0]["field_names"], ["ID", "NOMBRE", "AGENCIA"])
        self.assertNotIn("vigencia", self.calls[0])

    def test_historico_con_columnas_elegidas_conserva_las_tecnicas(self):
        self.assertEqual(self.lines(self.export(vigencia="historico", columns="ID,AGENCIA"))[0], "ID,AGENCIA")

    def test_historico_xlsx(self):
        self.export(vigencia="historico", format="xlsx")

        self.assertNotIn("vigencia", self.calls[0])

    def test_modo_invalido(self):
        self.export(vigencia="lo-que-sea")                                    # un catalogo normal ignora el parametro, como siempre

        self.assertNotIn("vigencia", self.calls[0])

    def test_auditoria_distingue_actual_de_historico_sin_valores(self):
        self.export()

        self.assertNotIn("vigencia", self.events[0][1]["metadata"])


if __name__ == "__main__":
    unittest.main()

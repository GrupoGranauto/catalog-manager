"""Historico por vigencia (H-B) en `catalog_service`: creacion con `modo_vigencia`, configuracion inmutable, tabla fisica con columnas tecnicas, vistas `__calc`/`__actual`, alcance de lectura, guardias de
escritura y NO regresion de los catalogos `actual`. BigQuery SIMULADO en memoria (sin red).

    python -m unittest discover -s tests -p "test_catalog_vigencia_service.py" -v
"""

import identity_script
import re
import unittest
from unittest import mock

from fastapi import HTTPException

from test_catalog_dataset_selection import BARRIER, ORG, World, code_of
from test_catalog_image_folders import A, ftp_with
from test_managed_tables import CAT_A, FakeBQ, FakeField, FakeJob, FakeTable, ManagedBase, REF, mod

from app.services import catalog_folders as cf
from app.services import catalog_import_service as import_mod
from app.services import catalog_vigencia as vig
from app.services import temporal_versions as tv
from app.services import visibility as vis
from app.services.catalog_dataset_service import catalog_dataset_service
from app.services.catalog_service import catalog_service


def fld(name, orden, key=False, versioned=False, tipo="STRING", **extra):
    return {"campo_id": name.lower(), "catalogo_id": CAT_A, "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": False, "orden": orden, "activo": True,
            "clave_negocio": key, "versionado": versioned, **extra}


HIST_FIELDS = [fld("ID", 1, key=True), fld("NOMBRE", 2), fld("AGENCIA", 3, versioned=True)]


class ColumnBQ(FakeBQ):
    """FakeBQ que guarda las columnas de un CREATE TABLE y las etiquetas de un CREATE VIEW (para comprobar sincronizacion y propiedad)."""

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        text = " ".join(sql.split())

        if text.upper().startswith("CREATE TABLE"):
            ref = re.search(r"`([^`]+)`", text).group(1)
            columns = re.findall(r"`([^`]+)` (?:STRING|INT64|DATE|TIMESTAMP|NUMERIC|BOOL|DATETIME)", text.split("OPTIONS")[0])
            labels = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', text))
            self.statements.append(text)
            self.tables[ref] = FakeTable(labels, columns)

            return FakeJob()

        if text.upper().startswith("CREATE OR REPLACE VIEW"):
            ref = re.search(r"`([^`]+)`", text).group(1)
            labels = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', text))
            self.statements.append(text)
            view = FakeTable(labels, ["registro_id"])
            view.table_type = "VIEW"
            self.tables[ref] = view

            return FakeJob()

        return super().query(sql, job_config)


class HistoricBase(ManagedBase):
    """Catalogo HISTORICO con campos configurados y la funcion de campos calculados APAGADA (como produccion hoy)."""

    modo = "historico"
    fields = HIST_FIELDS

    def setUp(self):
        super().setUp()
        self.bq = ColumnBQ()
        self.catalog["modo_vigencia"] = self.modo
        self.current_fields = list(self.fields)

        for patcher in (
            mock.patch.object(mod.bigquery_service, "client", self.bq),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.current_fields]),
            mock.patch.object(catalog_service, "_fields_fresh", lambda cid: [dict(f) for f in self.current_fields]),
            mock.patch.object(mod, "calculated_fields_enabled", lambda: False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def creates(self):
        return [s for s in self.bq.statements if s.upper().startswith("CREATE")]


class TableCreation(HistoricBase):
    def test_tabla_historica_con_columnas_tecnicas_tipos_y_modo(self):
        result = catalog_service.create_physical_table(CAT_A)
        ddl = self.creates()[0]

        self.assertEqual(result["message"], "Tabla creada correctamente")

        for column, bq_type in (("_entidad_id", "STRING NOT NULL"), ("_version", "INT64 NOT NULL"), ("_vigencia_desde", "DATE NOT NULL"), ("_vigencia_hasta", "DATE")):
            self.assertIn(f"`{column}` {bq_type}", ddl)

        self.assertNotIn("`_vigencia_hasta` DATE NOT NULL", ddl, "_vigencia_hasta admite NULL: version abierta")
        self.assertEqual(self.bq.tables[REF].labels["managed_by"], "catalog-manager")
        self.assertEqual(result["added_columns"][:5], ["registro_id", *tv.TECHNICAL_COLUMNS])

    def test_conserva_las_columnas_existentes_registro_e_internas(self):
        ddl = catalog_service.create_physical_table(CAT_A) and self.creates()[0]

        for column in ("registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"):
            self.assertIn(f"`{column}`", ddl)

        self.assertIn("`registro_id` STRING NOT NULL", ddl)
        self.assertLess(ddl.index("`registro_id`"), ddl.index("`_entidad_id`"))
        self.assertLess(ddl.index("`_vigencia_hasta`"), ddl.index("`ID`"), "tecnicas antes de los campos de negocio")

    def test_crea_la_vista_actual_con_el_predicado_de_hermosillo(self):
        result = catalog_service.create_physical_table(CAT_A)

        self.assertEqual(result["actual_view"]["action"], "created")
        view = next(s for s in self.creates() if "VIEW" in s.upper())
        self.assertIn("`p.d.t__actual`", view)
        self.assertIn("FROM `p.d.t`", view)
        self.assertIn("CURRENT_DATE('America/Hermosillo')", view)
        self.assertEqual(self.bq.tables["p.d.t__actual"].labels["resource_type"], "current-view")
        self.assertNotIn("p.d.t__calc", " ".join(self.bq.statements), "sin campos calculados no hay __calc")

    def test_sincronizar_de_nuevo_es_idempotente(self):
        catalog_service.create_physical_table(CAT_A)
        count = len(self.creates())
        result = catalog_service.create_physical_table(CAT_A)

        self.assertEqual(result["actual_view"]["action"], "unchanged")
        self.assertEqual(len(self.creates()), count)

    def test_una_vista_ajena_con_el_nombre_de_actual_no_se_pisa(self):
        self.bq.tables["p.d.t__actual"] = FakeTable({"managed_by": "otro"}, ["x"])

        with self.assertRaises(mod.CalculatedFieldRejection) as caught:
            catalog_service.create_physical_table(CAT_A)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse([s for s in self.bq.statements if s.upper().startswith("CREATE OR REPLACE VIEW")])

    def test_configuracion_invalida_no_ejecuta_ddl(self):
        self.current_fields = [fld("ID", 1), fld("AGENCIA", 2, versioned=True)]

        self.assertEqual(code_of(catalog_service.create_physical_table, CAT_A)[1], vig.TEMPORAL_CONFIGURATION_INVALID)
        self.assertEqual(self.bq.statements, [])

    def test_clave_y_versionado_a_la_vez_no_ejecuta_ddl(self):
        self.current_fields = [fld("ID", 1, key=True, versioned=True)]

        self.assertEqual(code_of(catalog_service.create_physical_table, CAT_A)[1], vig.TEMPORAL_CONFIGURATION_INVALID)
        self.assertEqual(self.bq.statements, [])

    def test_estado_de_la_tabla_incluye_las_tecnicas_y_la_vista(self):
        catalog_service.create_physical_table(CAT_A)

        with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.catalog)), \
                mock.patch.object(catalog_service, "get_catalog_row_any_status", lambda cid: dict(self.catalog)):
            status = catalog_service.table_sync_status(CAT_A)

        self.assertTrue(status["synchronized"])
        self.assertEqual(status["missing_columns"], [])
        self.assertTrue(status["actual_view_exists"] and status["actual_view_synced"] and not status["actual_view_pending"])

    def test_una_tabla_historica_sin_columnas_tecnicas_queda_pendiente(self):
        self.bq.tables[REF] = FakeTable({"managed_by": "catalog-manager", "catalogo_id": CAT_A}, ["registro_id", "ID", "NOMBRE", "AGENCIA", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"])

        with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.catalog)), \
                mock.patch.object(catalog_service, "get_catalog_row_any_status", lambda cid: dict(self.catalog)):
            status = catalog_service.table_sync_status(CAT_A)

        self.assertFalse(status["synchronized"])
        self.assertEqual(sorted(status["missing_columns"]), sorted(tv.TECHNICAL_COLUMNS))


class ActualViewFreshness(HistoricBase):
    def test_vista_desactualizada_es_409_estable(self):
        catalog_service.create_physical_table(CAT_A)
        self.bq.tables["p.d.t__actual"].labels["calc_signature"] = "viejo"

        from app.utils.cache import metadata_cache

        metadata_cache.clear()

        with self.assertRaises(vig.TemporalRejection) as caught:
            catalog_service.get_records(CAT_A)

        self.assertEqual((caught.exception.code, caught.exception.status_code), (vig.TEMPORAL_VIEW_STALE, 409))

    def test_vista_inexistente(self):
        self.bq.tables[REF] = FakeTable({"managed_by": "catalog-manager", "catalogo_id": CAT_A}, ["registro_id", *tv.TECHNICAL_COLUMNS, "ID"])

        with self.assertRaises(vig.TemporalRejection) as caught:
            catalog_service.get_records(CAT_A)

        self.assertEqual(caught.exception.code, vig.TEMPORAL_VIEW_STALE)


class ReadScope(HistoricBase):
    def setUp(self):
        super().setUp()
        catalog_service.create_physical_table(CAT_A)
        self.bq.statements.clear()

    def read_sources(self):
        return [s for s in self.bq.statements if s.upper().startswith("SELECT")]

    def test_por_omision_un_catalogo_historico_lee_el_estado_vigente(self):
        catalog_service.get_records(CAT_A)

        self.assertTrue(any("`p.d.t__actual`" in s for s in self.read_sources()))

    def test_conteo_y_listado_usan_la_misma_fuente(self):
        catalog_service.list_records_page(CAT_A, limit=10)

        self.assertTrue(self.read_sources())
        self.assertTrue(all("`p.d.t__actual`" in s for s in self.read_sources()))

    def test_todos_lee_todas_las_versiones(self):
        catalog_service.get_records(CAT_A, vigencia="todos")

        self.assertTrue(any("FROM `p.d.t`" in s and "__actual" not in s for s in self.read_sources()))
        self.assertFalse(any("__actual" in s for s in self.read_sources()))

    def test_valor_invalido_es_400(self):
        for value in ("xx", "historicos", ""):
            self.assertEqual(code_of(catalog_service.get_records, CAT_A, vigencia=value)[:2], (400, vig.TEMPORAL_INPUT_INVALID), value)

    def test_un_registro_por_id_lee_todas_las_versiones(self):
        try:
            catalog_service.get_record(CAT_A, "r1")
        except HTTPException:
            pass

        self.assertTrue(self.read_sources())
        self.assertFalse(any("__actual" in s for s in self.read_sources()))

    def test_exportacion_historica_agrupa_las_versiones_por_entidad(self):
        catalog_service.export_records(CAT_A, column_count=2, vigencia="todos", field_names=["ID", "_entidad_id", "_version"])
        catalog_service.export_records(CAT_A, column_count=2, field_names=["ID"])
        historic, current = self.read_sources()[-2:]

        self.assertIn("ORDER BY `_entidad_id` ASC, `_version` ASC, registro_id ASC", historic)
        self.assertNotIn("__actual", historic)
        self.assertIn("ORDER BY fecha_creacion ASC, registro_id ASC", current)
        self.assertIn("`p.d.t__actual`", current)

    def test_exportacion_y_valores_distintos_aceptan_el_alcance(self):
        catalog_service.export_records(CAT_A, column_count=2)
        catalog_service.get_distinct_values(CAT_A, "AGENCIA")
        catalog_service.export_records(CAT_A, column_count=2, vigencia="todos")

        sources = self.read_sources()
        self.assertEqual(sum("__actual" in s for s in sources), 2)


class NormalCatalogs(ManagedBase):
    """NO regresion: un catalogo `actual` (sin modo, NULL o `actual`) no cambia ni en DDL, ni en lecturas, ni en escrituras."""

    def setUp(self):
        super().setUp()
        self.bq = ColumnBQ()
        mock.patch.object(mod.bigquery_service, "client", self.bq).start()
        self.addCleanup(mock.patch.stopall)

    def test_sin_columnas_tecnicas_ni_vista_actual(self):
        catalog_service.create_physical_table(CAT_A)
        ddl = [s for s in self.bq.statements if s.upper().startswith("CREATE")][0]

        for column in tv.TECHNICAL_COLUMNS:
            self.assertNotIn(column, ddl)

        self.assertNotIn("__actual", " ".join(self.bq.statements))

    def test_resultado_sin_clave_de_vista_actual(self):
        self.assertNotIn("actual_view", catalog_service.create_physical_table(CAT_A))

    def test_lecturas_ignoran_vigencia(self):
        catalog_service.create_physical_table(CAT_A)
        self.bq.statements.clear()
        rows = catalog_service.get_records(CAT_A, vigencia="lo-que-sea")

        self.assertEqual(rows[0]["registro_id"], "r1")
        self.assertFalse(any("__actual" in s for s in self.bq.statements))

    def test_modo_actual_explicito_o_metadata_anterior(self):
        for value in (None, "actual", "", "raro"):
            self.catalog["modo_vigencia"] = value
            self.assertIsNone(catalog_service._vigencia_scope(self.catalog, "todos"))
            self.assertIsNone(catalog_service._vigencia_scope(self.catalog, None))

    def test_insert_update_delete_como_hoy(self):
        catalog_service.create_physical_table(CAT_A)
        self.bq.statements.clear()

        created = catalog_service.create_record(CAT_A, {"NOMBRE": "Ana"}, user="u")
        catalog_service.update_record(CAT_A, created["registro_id"], {"NOMBRE": "Beto"}, user="u")
        catalog_service.delete_record(CAT_A, created["registro_id"])

        heads = [s.split()[0].upper() for s in self.bq.statements if "p.d.t" in s and s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(heads, ["INSERT", "UPDATE", "DELETE"])
        self.assertFalse(any("BEGIN TRANSACTION" in s for s in self.bq.statements), "ningun catalogo normal usa transacciones temporales")


class WriteGuards(HistoricBase):
    def setUp(self):
        super().setUp()
        catalog_service.create_physical_table(CAT_A)
        self.bq.statements.clear()

    def test_crear_actualizar_y_eliminar_por_el_camino_normal_se_rechaza_sin_escribir(self):
        cases = (
            (catalog_service.create_record, (CAT_A, {"ID": "x"}), {"user": "u"}, vig.TEMPORAL_RECORD_OPERATION_REQUIRED),
            (catalog_service.update_record, (CAT_A, "r1", {"NOMBRE": "x"}), {"user": "u"}, vig.TEMPORAL_RECORD_OPERATION_REQUIRED),
            (catalog_service.delete_record, (CAT_A, "r1"), {}, vig.TEMPORAL_DELETE_NOT_ALLOWED),
        )

        for func, args, kwargs, code in cases:
            with self.subTest(func=func.__name__):
                self.assertEqual(code_of(func, *args, **kwargs)[:2], (409, code))

        self.assertEqual([s for s in self.bq.statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")], [])

    def test_importar_registros_se_rechaza_con_codigo_estable(self):
        with mock.patch.object(import_mod.catalog_service, "get_catalog", lambda cid: dict(self.catalog)):
            run = import_mod.catalog_import_service.import_records_into_catalog

            self.assertEqual(code_of(run, CAT_A, "a.csv", b"A\n1\n", "u", on_duplicate="update")[:2], (400, vig.TEMPORAL_IMPORT_NOT_SUPPORTED))
            self.assertEqual(code_of(run, CAT_A, "a.csv", b"A\n1\n", "u")[:2], (400, vig.TEMPORAL_INVALID_EFFECTIVE_DATE))

    def test_la_correccion_en_sitio_solo_por_la_via_temporal(self):
        self.bq.tables[REF].schema = [FakeField(c) for c in ("registro_id", *tv.TECHNICAL_COLUMNS, "ID", "NOMBRE", "AGENCIA", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")]
        catalog_service.update_record(CAT_A, "r1", {"NOMBRE": "x"}, user="u", _temporal=True)

        self.assertTrue([s for s in self.bq.statements if s.startswith("UPDATE")])


class ConfigurationEndpointService(HistoricBase):
    def setUp(self):
        super().setUp()
        self.current_fields = [fld("ID", 1), fld("NOMBRE", 2), fld("AGENCIA", 3)]
        self.updates = []

        class Client:
            def __init__(inner, bq):
                inner.bq = bq

            def query(inner, sql, job_config=None):
                self.updates.append((" ".join(sql.split()), {p.name: getattr(p, "value", getattr(p, "values", None)) for p in job_config.query_parameters}))

                return FakeJob()

            def get_table(inner, ref):
                return self.bq.get_table(ref)

        mock.patch.object(mod.bigquery_service, "client", Client(self.bq)).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(mod, "calculated_fields_enabled", lambda: False).start()

    def test_guarda_las_banderas_por_campo_id(self):
        result = catalog_service.set_vigencia_config(CAT_A, ["id"], ["Agencia"])

        self.assertEqual((result["clave_negocio"], result["versionado"]), (["ID"], ["AGENCIA"]))
        sql, params = self.updates[-1]
        self.assertIn("clave_negocio = campo_id IN UNNEST(@key_ids)", sql)
        self.assertIn("versionado = campo_id IN UNNEST(@versioned_ids)", sql)
        self.assertEqual((params["key_ids"], params["versioned_ids"], params["catalogo_id"]), (["id"], ["agencia"], CAT_A))

    def test_historico_automatico_admite_varios_campos_que_generan_versiones(self):
        self.catalog["campo_fecha_inicio"] = "FECHA_ALTA"
        self.current_fields = [fld("ID", 1), fld("PUESTO", 2), fld("AGENCIA", 3), fld("FECHA_ALTA", 4)]

        result = catalog_service.set_vigencia_config(CAT_A, ["ID"], ["PUESTO", "AGENCIA"])

        self.assertEqual(result["versionado"], ["PUESTO", "AGENCIA"])

        for key, versioned in ((["ID"], []), (["ID"], ["FECHA_ALTA"]), (["FECHA_ALTA"], ["PUESTO"])):
            with self.subTest(key=key, versioned=versioned):
                self.assertEqual(code_of(catalog_service.set_vigencia_config, CAT_A, key, versioned)[1], vig.TEMPORAL_CONFIGURATION_INVALID)

        self.assertEqual(len(self.updates), 1)

    def test_clave_compuesta(self):
        result = catalog_service.set_vigencia_config(CAT_A, ["ID", "NOMBRE"], [])
        self.assertEqual(result["clave_negocio"], ["ID", "NOMBRE"])

    def test_configuraciones_invalidas_no_escriben(self):
        for key, versioned in (([], ["AGENCIA"]), (["ID"], ["ID"]), (["ZZ"], []), (["ID"], ["ZZ"])):
            with self.subTest(key=key, versioned=versioned):
                self.assertEqual(code_of(catalog_service.set_vigencia_config, CAT_A, key, versioned)[1], vig.TEMPORAL_CONFIGURATION_INVALID)

        for bad in ("ID", None, [1], {"a": 1}):
            self.assertEqual(code_of(catalog_service.set_vigencia_config, CAT_A, bad, [])[1], vig.TEMPORAL_INPUT_INVALID)

        self.assertEqual(self.updates, [])

    def test_inmutable_cuando_la_tabla_ya_existe(self):
        self.bq.tables[REF] = FakeTable({"managed_by": "catalog-manager", "catalogo_id": CAT_A})

        self.assertEqual(code_of(catalog_service.set_vigencia_config, CAT_A, ["ID"], [])[:2], (409, vig.TEMPORAL_CONFIGURATION_IMMUTABLE))
        self.assertEqual(self.updates, [])

    def test_catalogo_normal(self):
        self.catalog["modo_vigencia"] = "actual"
        self.assertEqual(code_of(catalog_service.set_vigencia_config, CAT_A, ["ID"], [])[:2], (409, vig.TEMPORAL_NOT_HISTORIC))

    def test_campos_de_configuracion_protegidos_solo_con_tabla(self):
        key = fld("ID", 1, key=True)
        catalog_service._assert_not_temporal_configuration(self.catalog, key)                  # sin tabla: se puede (la configuracion se revalida al crear la tabla)
        self.bq.tables[REF] = FakeTable({"managed_by": "catalog-manager", "catalogo_id": CAT_A})

        with self.assertRaises(vig.TemporalRejection) as caught:
            catalog_service._assert_not_temporal_configuration(self.catalog, key)

        self.assertEqual(caught.exception.code, vig.TEMPORAL_CONFIGURATION_IMMUTABLE)
        catalog_service._assert_not_temporal_configuration(self.catalog, fld("NOMBRE", 2))     # un campo comun si se puede tocar
        catalog_service._assert_not_temporal_configuration(dict(self.catalog, modo_vigencia="actual"), key)


class Creation(unittest.TestCase):
    """`create_catalog` con `modo_vigencia`: se valida ANTES de cualquier efecto y se persiste."""

    def setUp(self):
        self.world = World(allowlist=[{"organizacion_id": A, "proyecto_bigquery": "base-maestra-gn", "dataset_bigquery": "raw_a", "es_default": True, "activo": True}])
        self.ftp = ftp_with()

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda org: dict(ORG)),
            mock.patch.object(mod.bigquery_service, "client", self.world),
            mock.patch.object(catalog_dataset_service, "_client_provider", lambda: self.world),
            mock.patch.object(catalog_dataset_service, "_barrier_provider", lambda: BARRIER),
            mock.patch.object(catalog_service, "create_catalog_field", lambda **kw: {"status": "ok"}),
            mock.patch.object(mod, "catalog_folder_service", cf.CatalogFolderService(self.ftp)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, **kwargs):
        defaults = dict(organization_id=A, nombre="APV", descripcion="", tabla_bigquery="apv", user="u")
        defaults.update(kwargs)

        return catalog_service.create_catalog(**defaults)

    def test_historico_se_persiste_y_se_informa(self):
        result = self.create(modo_vigencia="historico")

        self.assertEqual(result["modo_vigencia"], "historico")
        self.assertEqual(self.world.inserts[0]["modo_vigencia"], "historico")
        self.assertEqual(self.world.inserts[0]["tipo_catalogo"], "normal")

    def test_por_omision_es_actual(self):
        self.create()
        self.assertEqual(self.world.inserts[0]["modo_vigencia"], "actual")

    def test_ortogonal_objetivos_actual_y_normal_historico(self):
        self.create(tipo_catalogo="objetivos", modo_vigencia="actual", nombre="O", tabla_bigquery="o")
        self.create(tipo_catalogo="normal", modo_vigencia="historico", nombre="H", tabla_bigquery="h")

        self.assertEqual([(i["tipo_catalogo"], i["modo_vigencia"]) for i in self.world.inserts], [("objetivos", "actual"), ("normal", "historico")])

    def test_rechazos_sin_estado_parcial(self):
        cases = (
            (dict(modo_vigencia="otro"), vig.TEMPORAL_MODE_INVALID),
            (dict(modo_vigencia="historico", tipo_catalogo="objetivos"), vig.TEMPORAL_OBJECTIVES_NOT_SUPPORTED),
        )

        for kwargs, code in cases:
            with self.subTest(code=code):
                self.assertEqual(code_of(self.create, **kwargs)[1], code)

        # Con imagenes, un historico necesita el campo que nombra cada foto (no se suben una por una).
        with self.assertRaises(HTTPException) as sin_nombre:
            self.create(modo_vigencia="historico", permite_imagenes=True, carpeta_imagenes="x")

        self.assertEqual(400, sin_nombre.exception.status_code)

        self.assertEqual((self.world.inserts, self.world.writes, self.ftp.connections), ([], [], 0))


class Visibility(unittest.TestCase):
    def test_modo_vigencia_es_funcional_para_todos_los_roles(self):
        self.assertIn("modo_vigencia", vis.CATALOG_FUNCTIONAL)

    def test_banderas_de_campo_para_editor_y_admin_pero_no_para_viewer(self):
        for name in ("clave_negocio", "versionado"):
            self.assertNotIn(name, vis.FIELD_VIEWER)
            self.assertIn(name, vis.FIELD_EDITOR)
            self.assertIn(name, vis.FIELD_FULL)

    def test_las_columnas_tecnicas_no_son_infraestructura_oculta_pero_no_hay_proyecto_en_la_vista(self):
        self.assertNotIn("proyecto_bigquery", vis.CATALOG_FUNCTIONAL)


if __name__ == "__main__":
    unittest.main()

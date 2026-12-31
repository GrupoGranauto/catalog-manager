"""Gestion de registros: «conservar bajas» en catalogos Normales (baja, reactivacion y filtro de estado) e historico automatico (fecha inicial + campo que genera versiones).
Servicios y BigQuery SIMULADOS (sin red).

    python -m unittest discover -s tests -p "test_retention_history_auto.py" -v
"""

import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException

from test_temporal_import import Base as ImportBase, field
from test_temporal_routes import CAT, ENT, ORG, Base as RouteBase
from test_temporal_service import E, TODAY, Base as TemporalBase, f, row

from app.routes import catalogs as routes
from app.services import catalog_vigencia as vig
from app.services import catalog_service as catalog_service_module
from app.services import temporal_sql
from app.services import temporal_versions as tv
from app.services.audit_service import AuditAction
from app.services.catalog_service import CatalogService, catalog_service
from app.services.temporal_service import temporal_service

NORMAL = {"catalogo_id": CAT, "organizacion_id": ORG, "modo_vigencia": "actual", "conserva_bajas": True}


class StatusFilter(unittest.TestCase):
    def test_por_omision_solo_activos_y_null_cuenta_como_activo(self):
        self.assertEqual(CatalogService._status_predicate(NORMAL, None), "COALESCE(`_activo`, TRUE)")
        self.assertEqual(CatalogService._status_predicate(NORMAL, "activos"), "COALESCE(`_activo`, TRUE)")
        self.assertEqual(CatalogService._status_predicate(NORMAL, "inactivos"), "`_activo` = FALSE")
        self.assertIsNone(CatalogService._status_predicate(NORMAL, "todos"))

    def test_sin_conservacion_o_en_historico_no_filtra(self):
        for catalog in ({"modo_vigencia": "actual"}, {"modo_vigencia": "historico", "conserva_bajas": True}):
            self.assertIsNone(CatalogService._status_predicate(catalog, "inactivos"))

    def test_valor_invalido(self):
        with self.assertRaises(HTTPException) as caught:
            CatalogService._status_predicate(NORMAL, "activo' OR 1=1")

        self.assertEqual(caught.exception.status_code, 400)

    def test_filtro_y_busqueda_se_combinan(self):
        condition = mock.Mock(sql="`a` = @p")

        self.assertEqual(catalog_service._scoped_where(condition, "`_activo` = FALSE"), "WHERE (`_activo` = FALSE) AND (`a` = @p)")
        self.assertEqual(catalog_service._scoped_where(None, "`_activo` = FALSE"), "WHERE `_activo` = FALSE")


class Creation(unittest.TestCase):
    def create(self, **kwargs):
        with mock.patch.object(catalog_service, "get_organization", side_effect=AssertionError("no debe llegar a escribir")):
            catalog_service.create_catalog("org", "n", "d", False, "t", user="u1", **kwargs)

    def test_conservar_bajas_solo_en_normales_sin_historico(self):
        for kwargs in ({"conserva_bajas": True, "modo_vigencia": "historico"}, {"conserva_bajas": True, "tipo_catalogo": "objetivos"}, {"conserva_bajas": "true"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(HTTPException) as caught:
                self.create(**kwargs)

            self.assertEqual(caught.exception.status_code, 400)

    def test_historico_automatico_valida_antes_de_escribir(self):
        good = {"campo_fecha_inicio": "fecha_alta", "campo_disparador": "puesto"}

        for kwargs in (
            {"historico_auto": good},                                                                                      # modo actual
            {"modo_vigencia": "historico", "historico_auto": {"campo_fecha_inicio": "x"}},
            {"modo_vigencia": "historico", "historico_auto": {"campo_fecha_inicio": "x", "campo_disparador": "X"}},
            {"modo_vigencia": "historico", "historico_auto": {"campo_fecha_inicio": "_vigencia_desde", "campo_disparador": "p"}},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(HTTPException) as caught:
                self.create(**kwargs)

            self.assertEqual(caught.exception.status_code, 400)


def _column(name):
    column = mock.Mock()
    column.name = name

    return column


class CreationFieldOrder(unittest.TestCase):
    def test_historico_automatico_con_imagenes_no_repite_el_orden(self):
        orders = []

        with mock.patch.object(catalog_service, "get_organization", return_value={}), \
             mock.patch.object(catalog_service_module.catalog_dataset_service, "resolve", return_value=("p", "d")), \
             mock.patch.object(catalog_service_module.catalog_folder_service, "prepare", return_value=mock.MagicMock()), \
             mock.patch.object(catalog_service_module.bigquery_service, "client", **{"get_table.return_value.schema": [_column("campo_fecha_inicio")]}), \
             mock.patch.object(catalog_service_module.catalog_identity, "classify_precheck_rows", return_value=None), \
             mock.patch.object(catalog_service, "assert_table_name_free"), \
             mock.patch.object(catalog_service, "_image_catalogs", return_value=[]), \
             mock.patch.object(catalog_service, "_run_identity_transaction"), \
             mock.patch.object(catalog_service, "create_catalog_field", side_effect=lambda **kw: orders.append((kw["nombre_campo"], kw["orden"]))):
            catalog_service.create_catalog("org", "n", "d", "t", True, "nombre_imagen", user="u1", carpeta_imagenes="c", modo_vigencia="historico",
                                           historico_auto={"campo_fecha_inicio": "fecha_alta", "campo_disparador": "puesto"})

        self.assertEqual([order for _, order in orders], [1, 2, 3, 4], orders)


class RetentionRoutes(RouteBase):
    historic = False

    def setUp(self):
        super().setUp()
        self.row = {"catalogo_id": CAT, "organizacion_id": ORG, "modo_vigencia": "actual", "conserva_bajas": True}
        self.catalog_service.deactivate_record.return_value = {"status": "ok", "activo": False}
        self.catalog_service.reactivate_record.return_value = {"status": "ok", "activo": True}
        authorize = routes.authorize_catalog

        def with_retention(*args, **kwargs):
            result = authorize(*args, **kwargs)
            result.catalog = self.row

            return result

        patcher = mock.patch.object(routes, "authorize_catalog", with_retention)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_eliminar_es_baja_logica_sin_tocar_imagenes(self):
        with mock.patch.object(routes, "image_cleanup_service") as images:
            result = routes.delete_catalog_record(CAT, "r1", current_user=self.admin())

        self.assertFalse(result["activo"])
        self.catalog_service.delete_record.assert_not_called()
        self.assertEqual(images.mock_calls, [])
        self.assertEqual(self.last()[0], AuditAction.DEACTIVATE_RECORD)

    def test_reactivar_exige_administrar_el_catalogo(self):
        with mock.patch.object(routes.reference_guard, "assert_reactivation_allowed", lambda *a: None):
            routes.reactivate_catalog_record(CAT, "r1", current_user=self.admin())

        self.assertEqual(self.authorized, ["MANAGE_CATALOG"])
        self.assertEqual(self.last()[0], AuditAction.REACTIVATE_RECORD)

        self.denied = {"MANAGE_CATALOG"}
        self.catalog_service.reactivate_record.reset_mock()

        with self.assertRaises(HTTPException):
            routes.reactivate_catalog_record(CAT, "r1", current_user=self.admin())

        self.catalog_service.reactivate_record.assert_not_called()


    def test_reactivar_registra_antes_la_fecha_de_baja_que_borra(self):
        self.catalog_service.get_record.return_value = {"_activo": False, "_fecha_baja": date(2026, 3, 4)}

        with mock.patch.object(routes.reference_guard, "assert_reactivation_allowed", lambda *a: None), mock.patch.object(routes.audit_service, "event", return_value=False) as event:
            with self.assertRaises(HTTPException) as caught:
                routes.reactivate_catalog_record(CAT, "r1", current_user=self.admin())

        self.assertEqual((caught.exception.status_code, event.call_args.kwargs["field"], event.call_args.kwargs["before"]), (503, "_fecha_baja", "2026-03-04"))
        self.catalog_service.reactivate_record.assert_not_called()


class DistinctByStatus(unittest.TestCase):
    def query_for(self, estado, catalog=NORMAL):
        fields = [{"nombre_campo": "NOMBRE", "tipo": "STRING"}]

        with mock.patch.object(catalog_service, "get_catalog", return_value=dict(catalog)), mock.patch.object(catalog_service, "get_catalog_fields", return_value=fields), \
                mock.patch.object(catalog_service, "_read_ref", return_value="p.d.t"), mock.patch.object(catalog_service, "_assert_readable"), \
                mock.patch.object(catalog_service, "_data_job_config"), mock.patch.object(catalog_service, "_run_data_query", return_value=[]) as run:
            catalog_service.get_distinct_values(CAT, "NOMBRE", estado=estado)

        return run.call_args.args[0]

    def test_los_valores_del_filtro_respetan_el_estado(self):
        self.assertIn("WHERE COALESCE(`_activo`, TRUE)", self.query_for(None))
        self.assertIn("WHERE `_activo` = FALSE", self.query_for("inactivos"))
        self.assertNotIn("WHERE", self.query_for("todos"))
        self.assertNotIn("WHERE", self.query_for("inactivos", {"modo_vigencia": "actual"}))


class AutoHistory(TemporalBase):
    """Disparador = AGENCIA; fecha inicial = ALTA."""

    def setUp(self):
        super().setUp()
        fields = [f("ID", key=True, obligatorio=True), f("NOMBRE", orden=2), f("AGENCIA", versioned=True, orden=3), f("ALTA", tipo="DATE", orden=4)]
        self.ctx.update(fields=fields, normal=fields, keys=fields[:1], versioned=[fields[2]])
        self.ctx["catalog"]["campo_fecha_inicio"] = "ALTA"
        self.alta = date(2026, 1, 1)
        self.rows = [self.version(1, self.alta, TODAY.replace(day=1)), self.version(2, TODAY.replace(day=1))]
        patcher = mock.patch.object(catalog_service, "update_record", mock.Mock(side_effect=lambda **kw: {"status": "ok", "registro_id": kw["registro_id"]}))
        self.update = patcher.start()
        self.addCleanup(patcher.stop)

    def version(self, number, desde, hasta=None):
        item = row(number, desde, hasta, ALTA=self.alta)
        del item["GRUPO"]

        return item

    def test_dato_ordinario_corrige_sin_version_y_deja_el_valor_anterior_para_auditoria(self):
        seen = []
        result = temporal_service.correct("cat1", "r2", {"NOMBRE": "Eva", "ALTA": "2026-01-01", "AGENCIA": "Hermosillo", "ID": "A1"}, "u1",
                                          before_overwrite=lambda changes, metadata: seen.append((changes, metadata, self.update.call_count)))

        self.assertEqual(result["changed_fields"], ["NOMBRE"])
        self.assertEqual((seen[0][0], seen[0][1]["version"], seen[0][2]), ([("NOMBRE", "Ana", "Eva")], 2, 0))          # antes de escribir
        self.assertNotIn("new_version", result)
        self.assertEqual(self.update.call_count, 1)

    def test_cambiar_el_disparador_crea_la_version_de_hoy(self):
        with mock.patch.object(temporal_service, "change", return_value={"status": "ok", "version": 3, "changed_fields": ["AGENCIA"]}) as change:
            result = temporal_service.correct("cat1", "r2", {"AGENCIA": "Nogales", "NOMBRE": "Ana"}, "u1")

        change.assert_called_once_with("cat1", E, {"AGENCIA": "Nogales"}, TODAY.isoformat(), 2, "u1")
        self.assertTrue(result["new_version"])
        self.update.assert_not_called()

    def test_segundo_cambio_del_mismo_dia_corrige_la_version_abierta(self):
        self.rows = [self.version(1, self.alta, TODAY), self.version(2, TODAY)]

        with mock.patch.object(temporal_service, "change") as change:
            seen = []
            temporal_service.correct("cat1", "r2", {"AGENCIA": "Obregon"}, "u1", before_overwrite=lambda changes, metadata: seen.extend(changes))

        change.assert_not_called()
        self.assertEqual(seen, [("AGENCIA", "Hermosillo", "Obregon")])

    def test_sin_cambios_no_escribe(self):
        result = temporal_service.correct("cat1", "r2", {"AGENCIA": "Hermosillo", "ALTA": "2026-01-01"}, "u1")

        self.assertEqual(result["changed_fields"], [])
        self.update.assert_not_called()

    def test_la_fecha_inicial_no_se_modifica(self):
        self.assertEqual(self.code(temporal_service.correct, "cat1", "r2", {"ALTA": "2026-02-01"}, "u1"), vig.TEMPORAL_INPUT_INVALID)
        self.update.assert_not_called()

    def test_disparador_en_version_cerrada_no_versiona(self):
        self.assertEqual(self.code(temporal_service.correct, "cat1", "r1", {"AGENCIA": "X"}, "u1"), vig.TEMPORAL_VERSION_REQUIRED)
        self.update.assert_not_called()

    def test_alta_usa_la_fecha_del_registro_como_inicio(self):
        for values, effective, expected in (({"ALTA": "2020-05-04"}, None, date(2020, 5, 4)), ({}, None, TODAY), ({}, "2025-01-02", date(2025, 1, 2))):
            self.executed.clear()
            temporal_service.create_entity("cat1", {"ID": "B9", **values}, "u1", effective)
            params = next(p for sql, p, _ in self.executed if "BEGIN TRANSACTION" in sql)

            self.assertEqual(params["effective_date"], expected)
            self.assertIn(expected.isoformat(), params.values())

    def test_alta_con_fechas_contradictorias_o_fuera_de_rango(self):
        self.assertEqual(self.code(temporal_service.create_entity, "cat1", {"ID": "B9", "ALTA": "2020-05-04"}, "u1", "2020-05-05"), vig.TEMPORAL_INPUT_INVALID)
        self.assertEqual(self.code(temporal_service.create_entity, "cat1", {"ID": "B9", "ALTA": "0001-01-01"}, "u1"), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)


class AutoImport(ImportBase):
    """Fecha inicial por fila, en la columna del campo configurado; la fecha comun es opcional."""

    fields = [field("ID", key=True, obligatorio=True), field("PUESTO", versioned=True), field("ALTA", tipo="DATE")]

    def setUp(self):
        super().setUp()
        self.catalog["campo_fecha_inicio"] = "ALTA"
        self.starts = []

        def run(sql, params):
            by_name = {p.name: p for p in params}
            self.starts = [(s.struct_values["f0"], s.struct_values["fd"], s.struct_values["f2"]) for s in by_name["rows"].values]
            self.assertIn("1, r.fd, NULL", sql)

        self.table.run = run

    def test_cada_fila_empieza_en_su_fecha_y_las_vacias_en_la_comun(self):
        self.run_import("ID,PUESTO,ALTA\nA1,Asesor,2020-02-03\nA2,Jefe,\n", effective="2025-01-01")

        self.assertEqual([(key, day, str(value)) for key, day, value in self.starts],
                         [("A1", date(2020, 2, 3), "2020-02-03"), ("A2", date(2025, 1, 1), "2025-01-01")])

    def test_sin_fecha_comun_las_vacias_empiezan_hoy(self):
        self.run_import("ID,PUESTO\nA1,Asesor\n", effective="")

        self.assertEqual(self.starts[0][1], date(2030, 6, 6))

    def test_una_fecha_fuera_de_rango_rechaza_todo_el_archivo(self):
        self.assertEqual(self.code("ID,PUESTO,ALTA\nA1,Asesor,2020-02-03\nA2,Jefe,1800-01-01\n"), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)
        self.assertEqual(self.starts, [])


class AutoFields(unittest.TestCase):
    def test_crea_la_fecha_y_el_disparador_y_marca_solo_este_como_versionado(self):
        with mock.patch.object(catalog_service, "create_catalog_field") as create, mock.patch.object(catalog_service_module.bigquery_service, "client") as client:
            catalog_service._create_history_auto_fields(CAT, ("fecha_alta", "puesto"), 1, "u1")

        self.assertEqual([(c.kwargs["nombre_campo"], c.kwargs["tipo"], c.kwargs["obligatorio"], c.kwargs["orden"]) for c in create.call_args_list],
                         [("fecha_alta", "DATE", False, 1), ("puesto", "STRING", True, 2)])
        sql = client.query.call_args.args[0]
        self.assertIn("SET versionado = TRUE", sql)
        self.assertEqual(client.query.call_args.kwargs["job_config"].query_parameters[1].value, "puesto")


class PreviousValues(unittest.TestCase):
    """Constancia previa de lo que se sobrescribe: completa y obligatoria."""

    actor = {"usuario_id": "u1"}

    def record(self, changes, written=True):
        with mock.patch.object(routes.audit_service, "event", return_value=written) as event:
            routes.record_overwritten_values(self.actor, routes.AuditAction.VERSION_CORRECTED, "org", CAT, "r1", changes, {"version": 2})

        return event

    def test_un_evento_por_campo_con_valor_anterior_y_nuevo(self):
        calls = self.record([("NOMBRE", "Ana", "Eva"), ("NOTA", None, "x")]).call_args_list

        self.assertEqual([(c.kwargs["field"], c.kwargs["before"], c.kwargs["after"]) for c in calls], [("NOMBRE", "Ana", "Eva"), ("NOTA", None, "x")])
        self.assertEqual(calls[0].kwargs["metadata"], {"version": 2, "momento": "previo", "parte": 1, "partes": 1})

    def test_un_valor_largo_se_parte_sin_perder_nada(self):
        before = "a" * 450
        calls = self.record([("NOTA", before, "b")]).call_args_list

        self.assertEqual("".join(c.kwargs["before"] or "" for c in calls), before)
        self.assertEqual([c.kwargs["after"] for c in calls], ["b", None, None])
        self.assertEqual(calls[-1].kwargs["metadata"]["partes"], 3)

    def test_sin_auditoria_no_se_escribe(self):
        with self.assertRaises(HTTPException) as caught:
            self.record([("NOMBRE", "Ana", "Eva")], written=False)

        self.assertEqual(caught.exception.status_code, 503)


class ImportScript(unittest.TestCase):
    def test_fecha_por_fila_solo_cuando_se_pide(self):
        args = ("`t`", ["`ID`"], ["r.f0"], [("`ID`", "r.f0")], "`l`")

        self.assertIn("@effective_date", temporal_sql.import_script(*args))
        per_row = temporal_sql.import_script(*args, from_expr="r.fd")
        self.assertIn("1, r.fd, NULL", per_row)
        self.assertNotIn("@effective_date", per_row)


if __name__ == "__main__":
    unittest.main()

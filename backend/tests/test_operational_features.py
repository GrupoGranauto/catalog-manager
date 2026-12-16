"""Funciones operativas: filtros guardados (predeterminado del catalogo y personales) e historial limitado a ADMIN y SUPER_ADMIN."""

import datetime
import json
import os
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
    from app.services import saved_filters as sf
    from app.services import temporal_sql
    from app.services.temporal_service import temporal_service
    from app.services.catalog_service import catalog_service
    from app.utils.authorization import Permission, can

CAT, ORG, ENT = "cat-1", "org-1", "ent-1"


def row(name, scope=sf.SCOPE_PERSONAL, default=False, definition=None, ident=None):
    return {"filtro_id": ident or name, "alcance": scope, "nombre": name, "predeterminado": default,
            "definicion": json.dumps(definition if definition is not None else {"search": name, "filters": []})}


class ListSets(unittest.TestCase):
    def list(self, rows=None, error=None):
        client = mock.Mock()

        if error:
            client.query.side_effect = error
        else:
            client.query.return_value.result.return_value = rows

        with mock.patch.object(sf.bigquery_service, "client", client):
            return sf.list_sets(CAT, "u1"), client

    def test_solo_lee_los_propios_y_el_predeterminado_del_catalogo(self):
        _, client = self.list([])
        query, config = client.query.call_args.args[0], client.query.call_args.kwargs["job_config"]

        self.assertIn("alcance = 'CATALOGO' OR (alcance = 'PERSONAL' AND usuario_id = @usuario_id)", query)
        self.assertEqual({p.name: p.value for p in config.query_parameters}, {"catalogo_id": CAT, "usuario_id": "u1"})

    def test_lectura_determinista_con_filas_repetidas(self):
        result, _ = self.list([
            row("Ventas", default=True, definition={"search": "nueva", "filters": []}, ident="2"),
            row("ventas", default=True, ident="1"),
            row("Altas", default=True, ident="3"),
            row("Predeterminado del catálogo", scope=sf.SCOPE_CATALOG, ident="c"),
        ])

        self.assertEqual([item["name"] for item in result["sets"]], ["Altas", "Ventas"], "gana la fila mas reciente de cada nombre")
        self.assertEqual([item["default"] for item in result["sets"]], [False, True], "a lo mas un predeterminado personal")
        self.assertEqual(result["sets"][1]["definition"]["search"], "nueva")
        self.assertEqual(result["catalog_default"]["id"], "c")

    def test_sin_tabla_no_esta_disponible(self):
        result, _ = self.list(error=NotFound("filtros_guardados"))

        self.assertEqual(result, {"available": False, "catalog_default": None, "sets": []})


class SaveSets(unittest.TestCase):
    def save(self, name="Mios", default=False, existing=(), definition=None, scope="personal"):
        writes = []

        def run(sql, params):
            if "MERGE" in sql:
                writes.append((sql, params))
                return []

            return list(existing)

        with mock.patch.object(sf, "_run", run), mock.patch.object(sf.catalog_service, "_record_filter", mock.Mock()) as validate:
            if scope == "personal":
                sf.save_personal(ORG, CAT, "u1", name, definition or {"search": " x ", "filters": []}, default)
            else:
                sf.save_catalog_default(ORG, CAT, "u1", definition or {"search": "", "filters": []})

        return writes, validate

    def test_guarda_la_vista_validada_y_por_usuario(self):
        writes, validate = self.save(name="  Mis   ventas ", default=True)
        sql, params = writes[0]

        self.assertIn("T.usuario_id = @usuario_id AND LOWER(T.nombre) = LOWER(@nombre)", sql)
        self.assertEqual((params["nombre"], params["alcance"], params["usuario_id"], params["predeterminado"]), ("Mis ventas", "PERSONAL", "u1", True))
        self.assertEqual(json.loads(params["definicion"]), {"search": "x", "filters": []})
        validate.assert_called_once_with(CAT, "x", [])

    def test_el_predeterminado_del_catalogo_es_uno_solo(self):
        writes, _ = self.save(scope="catalog")
        sql, params = writes[0]

        self.assertNotIn("LOWER(T.nombre)", sql)
        self.assertEqual(params["alcance"], "CATALOGO")

    def test_limite_por_usuario_solo_para_nombres_nuevos(self):
        existing = [row(f"n{i}") for i in range(sf.MAX_SETS_PER_USER)]

        with self.assertRaises(HTTPException) as raised:
            self.save(name="otro", existing=existing)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(len(self.save(name="N3", existing=existing)[0]), 1, "sustituir uno existente si se permite")

    def test_rechazos_sin_escribir(self):
        for kwargs in ({"name": "  "}, {"name": "x" * 61}, {"default": "si"}, {"definition": {"sql": "1"}},
                       {"definition": {"search": "", "filters": {}}}, {"definition": {"estado": "otro"}}):
            with self.subTest(kwargs), self.assertRaises(HTTPException) as raised:
                self.save(**kwargs)

            self.assertEqual(raised.exception.status_code, 400)


class DeleteSets(unittest.TestCase):
    def delete(self, affected, function, *args, error=None):
        client = mock.Mock()
        client.query.return_value.num_dml_affected_rows = affected
        client.query.return_value.result.return_value = []

        if error:
            client.query.side_effect = error

        with mock.patch.object(sf.bigquery_service, "client", client), \
                mock.patch.object(sf, "list_sets", return_value={"available": True, "catalog_default": None, "sets": []}):
            try:
                function(*args)
                status = 200
            except HTTPException as raised:
                status = raised.status_code

        return status, client

    def statement(self, client):
        config = client.query.call_args.kwargs["job_config"]

        return client.query.call_args.args[0], {p.name: p.value for p in config.query_parameters}

    def test_un_conjunto_propio_se_da_de_baja_con_todas_sus_repetidas(self):
        status, client = self.delete(1, sf.delete_personal, CAT, "u1", "f-1")
        sql, params = self.statement(client)

        self.assertEqual(status, 200)
        self.assertNotIn("DELETE", sql)
        self.assertIn("SET activo = FALSE", sql)
        self.assertEqual(sql.count("alcance = 'PERSONAL' AND usuario_id = @usuario_id AND activo"), 2, "el filtro de dueno va fuera y dentro de la subconsulta")
        self.assertIn("LOWER(nombre) IN", sql)
        self.assertEqual(params, {"catalogo_id": CAT, "usuario_id": "u1", "filtro_id": "f-1"})

    def test_uno_ajeno_o_inexistente_responde_404(self):
        self.assertEqual(self.delete(0, sf.delete_personal, CAT, "u2", "f-1")[0], 404)
        self.assertEqual(self.delete(0, sf.delete_catalog_default, CAT, "u1")[0], 404)

    def test_el_predeterminado_del_catalogo_no_depende_de_quien_lo_fijo(self):
        status, client = self.delete(1, sf.delete_catalog_default, CAT, "u9")
        sql, params = self.statement(client)

        self.assertEqual(status, 200)
        self.assertIn("alcance = 'CATALOGO'", sql)
        self.assertNotIn("usuario_id", sql)
        self.assertEqual(params, {"catalogo_id": CAT})

    def test_sin_tabla_responde_503(self):
        self.assertEqual(self.delete(0, sf.delete_catalog_default, CAT, "u1", error=NotFound("filtros_guardados"))[0], 503)

    def test_solo_administracion_quita_el_predeterminado_del_catalogo(self):
        for role, expected, calls in (("EDITOR", 403, 0), ("ADMIN", 200, 1)):
            def authorize(user, catalog_id, permission, **extra):
                if not can(role, permission):
                    raise HTTPException(status_code=403, detail="No autorizado")

                return SimpleNamespace(organization_id=ORG)

            with mock.patch.object(routes, "authorize_catalog", authorize), mock.patch.object(routes, "saved_filters") as service, \
                    mock.patch.object(routes.audit_service, "event") as event:
                try:
                    routes.delete_catalog_filter_default(CAT, current_user={"usuario_id": "u1"})
                    status = 200
                except HTTPException as error:
                    status = error.status_code

            self.assertEqual((status, service.delete_catalog_default.call_count, event.call_count), (expected, calls, calls), role)


class HistoryPermission(unittest.TestCase):
    def test_solo_admin_y_super_admin(self):
        self.assertEqual([can(role, Permission.VIEW_HISTORY) for role in ("VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN")], [False, False, True, True])

    def call(self, role, function, *args, **kwargs):
        denied = []

        def authorize(user, catalog_id, permission, **extra):
            if not can(role, permission):
                denied.append(permission)
                raise HTTPException(status_code=403, detail="No autorizado")

            return SimpleNamespace(organization_id=ORG, role=role, catalog={"catalogo_id": CAT, "organizacion_id": ORG, "modo_vigencia": "historico"})

        service, temporal = mock.Mock(), mock.Mock()
        service.get_catalog_fields.return_value = [{"nombre_campo": "ID", "tipo": "STRING"}]
        service.export_records.return_value = [{"ID": "a"}]
        temporal.is_superseded.return_value = True

        with mock.patch.object(routes, "authorize_catalog", authorize), mock.patch.object(routes, "catalog_service", service), \
                mock.patch.object(routes, "temporal_service", temporal), mock.patch.object(routes.audit_service, "event"):
            try:
                status = 200
                function(*args, current_user={"usuario_id": "u1"}, **kwargs)
            except HTTPException as error:
                status = error.status_code

        return status, service, temporal

    def test_todas_las_versiones_y_su_exportacion_exigen_historial(self):
        for function, kwargs in ((routes.get_catalog_records, {"vigencia": "todos"}), (routes.get_catalog_distinct_values, {"field": "ID", "vigencia": "todos"}),
                                 (routes.export_catalog_records, {"vigencia": "historico", "format": "csv"})):
            for role in ("VIEWER", "EDITOR"):
                status, service, _ = self.call(role, function, CAT, **kwargs)

                self.assertEqual(status, 403, (function.__name__, role))
                service.list_records_page.assert_not_called()
                service.export_records.assert_not_called()

            self.assertEqual(self.call("ADMIN", function, CAT, **kwargs)[0], 200)

    def test_las_bajas_vigentes_son_visibles_para_todos(self):
        status, service, _ = self.call("VIEWER", routes.get_catalog_records, CAT, vigencia="bajas")
        self.assertEqual((status, service.list_records_page.call_args.kwargs["vigencia"]), (200, "bajas"))

        status, service, _ = self.call("VIEWER", routes.export_catalog_records, CAT, vigencia="bajas", format="csv")
        self.assertEqual((status, service.export_records.call_args.kwargs["vigencia"]), (200, "bajas"))
        self.assertEqual(service.export_records.call_args.kwargs["field_names"], ["ID", "_vigencia_desde", "_vigencia_hasta"])

    def test_el_historial_de_una_entidad_se_recorta(self):
        for role, full in (("VIEWER", False), ("EDITOR", False), ("ADMIN", True), ("SUPER_ADMIN", True)):
            _, _, temporal = self.call(role, routes.get_entity_history, CAT, ENT)
            temporal.history.assert_called_once_with(CAT, ENT, full=full)

    def test_una_version_sustituida_no_se_lee_por_su_id(self):
        self.assertEqual(self.call("EDITOR", routes.get_catalog_record, CAT, "r1")[0], 404)
        self.assertEqual(self.call("ADMIN", routes.get_catalog_record, CAT, "r1")[0], 200)


def version(number, start, end):
    return {"_entidad_id": ENT, "_version": number, "_vigencia_desde": start, "_vigencia_hasta": end, "registro_id": f"r{number}", "ID": "a"}


class CurrentSituation(unittest.TestCase):
    TODAY = datetime.date(2026, 6, 15)
    D = datetime.date

    def history(self, rows, full):
        with mock.patch.object(temporal_service, "context", return_value={"normal": [{"nombre_campo": "ID"}]}), \
                mock.patch.object(temporal_service, "_require_entity", return_value=rows), \
                mock.patch("app.services.temporal_service.today", return_value=self.TODAY):
            return temporal_service.history(CAT, ENT, full=full)

    def test_sin_historial_solo_va_lo_vigente_y_lo_programado(self):
        rows = [version(1, self.D(2026, 1, 1), self.D(2026, 3, 1)), version(2, self.D(2026, 3, 1), self.D(2026, 9, 1)), version(3, self.D(2026, 9, 1), None)]

        self.assertEqual([v["version"] for v in self.history(rows, False)["versiones"]], [2, 3])
        self.assertEqual([v["version"] for v in self.history(rows, True)["versiones"]], [1, 2, 3])
        self.assertEqual((self.history(rows, False)["completo"], self.history(rows, True)["completo"]), (False, True))

    def test_una_baja_vigente_se_conserva(self):
        rows = [version(1, self.D(2026, 1, 1), self.D(2026, 3, 1)), version(2, self.D(2026, 3, 1), self.D(2026, 5, 1))]

        self.assertEqual([v["version"] for v in self.history(rows, False)["versiones"]], [2])

    def test_version_sustituida(self):
        rows = [version(1, self.D(2026, 1, 1), self.D(2026, 3, 1)), version(2, self.D(2026, 3, 1), self.D(2026, 5, 1))]

        with mock.patch.object(temporal_service, "context", return_value={}), mock.patch.object(temporal_service, "_require_entity", return_value=rows), \
                mock.patch("app.services.temporal_service.today", return_value=self.TODAY):
            self.assertEqual([temporal_service.is_superseded(CAT, item) for item in rows], [True, False], "la baja vigente no esta sustituida")
            self.assertFalse(temporal_service.is_superseded(CAT, {"ID": "a"}), "catalogo normal")

    def test_predicado_de_bajas(self):
        predicate = temporal_sql.current_baja_predicate("`p.d.t`")

        self.assertIn("`_vigencia_hasta` <= CURRENT_DATE('America/Hermosillo')", predicate)
        self.assertIn("MAX(`_version`)", predicate)
        catalog = {"modo_vigencia": "historico", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t"}

        with mock.patch.object(catalog_service, "_table_ref", return_value="p.d.t"):
            self.assertEqual(catalog_service._state_scope(catalog, "bajas", None), predicate)
            self.assertIsNone(catalog_service._state_scope(catalog, "actual", None))


if __name__ == "__main__":
    unittest.main()

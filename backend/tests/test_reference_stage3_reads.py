"""CAT-LOOKUP etapa 3: listado, detalle, esquema, busqueda, filtros, distinct, selector y referencias entrantes (SQLite; NO es BigQuery). CL-14 y CL-16."""

import unittest
from unittest import mock

from fastapi import HTTPException

from reference_stage3_world import ORG, OTHER_ORG, StageThreeBase, cid

from app.services import reference_keys as rk
from app.services import reference_read
from app.services.audit_service import audit_service
from app.services.catalog_service import catalog_service
from app.services.visibility import serialize_fields
from app.routes import catalogs as routes
from app.utils import authorization
from app.utils.cache import metadata_cache


def user(role: str) -> dict:
    return {"usuario_id": "u", "email": "u@example.test", "activo": True, "is_super_admin": role == "SUPER_ADMIN", "roles": [{"organizacion_id": ORG, "rol": role}]}


class Reads(StageThreeBase):
    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.sync(self.target)

    def page(self, **kwargs):
        metadata_cache.clear()

        return catalog_service.list_records_page(self.target, limit=50, **kwargs)

    def ids(self, **kwargs):
        return sorted(row["registro_id"] for row in self.page(**kwargs)["data"])

    def test_listado_con_referencias_y_conteo_sin_filas_extra(self):
        page = self.page()
        rows = {row["registro_id"]: row for row in page["data"]}

        self.assertEqual((page["total"], page["total_unfiltered"], len(page["data"])), (6, 6, 6))
        self.assertEqual(rows["r1"]["_referencias"], {"cliente": {"presentacion": "Acme", "estado": "OK"}, "plaza": {"presentacion": "Centro", "estado": "OK"}})
        self.assertEqual(rows["r4"]["_referencias"]["cliente"], {"presentacion": None, "estado": "CONFLICTO"})
        self.assertEqual(rows["r2"]["cliente"], "B2")                                      # la llave guardada no cambia
        self.assertFalse([key for row in page["data"] for key in row if key.startswith("_ref_")])
        self.assertNotIn("oculto", str(page))                                              # CL-16

    def test_detalle(self):
        record = catalog_service.get_record(self.target, "r2")

        self.assertEqual(record["_referencias"]["plaza"], {"presentacion": None, "estado": "INACTIVA"})
        self.assertFalse([key for key in record if key.startswith("_ref_")])

    def test_busqueda_incluye_llave_y_presentacion(self):
        self.assertEqual(self.ids(search="acme"), ["r1"])
        self.assertEqual(self.ids(search="centro"), ["r1", "r6"])
        self.assertEqual(self.ids(search="z9"), ["r3"])
        self.assertEqual(self.ids(search="duplicada"), [])                                 # en conflicto no hay presentacion que encontrar
        self.assertEqual(self.ids(search="oculto"), [])

    def test_filtros_por_llave_y_por_presentacion(self):
        self.assertEqual(self.ids(filters=[{"field": "cliente", "value": "a1"}]), ["r1"])
        self.assertEqual(self.ids(filters=[{"field": "cliente", "by": "llave", "values": ["B2"]}]), ["r2"])
        self.assertEqual(self.ids(filters=[{"field": "cliente", "by": "presentacion", "value": "bet"}]), ["r2"])
        self.assertEqual(self.ids(filters=[{"field": "cliente", "by": "presentacion", "values": ["Acme", "Beta"]}]), ["r1", "r2"])
        self.assertEqual(self.ids(filters=[{"field": "plaza", "by": "presentacion", "values": [""]}]), ["r2", "r3", "r4", "r5"])

    def test_by_invalido_es_400(self):
        for flt in ({"field": "folio", "by": "presentacion", "value": "x"}, {"field": "cliente", "by": "otro", "value": "x"}, {"field": "folio", "by": "llave"}):
            with self.subTest(flt), self.assertRaises(HTTPException) as context:
                self.page(filters=[flt])

            self.assertEqual(context.exception.status_code, 400)

    def test_valores_distintos(self):
        by_label = catalog_service.get_distinct_values(self.target, "cliente", by="presentacion")
        by_key = catalog_service.get_distinct_values(self.target, "cliente")

        self.assertEqual(by_label["values"], [{"key": "", "count": 4}, {"key": "Acme", "count": 1}, {"key": "Beta", "count": 1}])
        self.assertEqual([item["key"] for item in by_key["values"]], ["", "A1", "B2", "D1", "NO", "Z9"])

        for kwargs in ({"field_name": "folio", "by": "presentacion"}, {"field_name": "cliente", "by": "x"}):
            with self.assertRaises(HTTPException) as context:
                catalog_service.get_distinct_values(self.target, **kwargs)

            self.assertEqual(context.exception.status_code, 400)

    def test_vista_obsoleta_es_409(self):
        self.w.field(self.target, "folio")["orden"] = 99

        self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.page)
        self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, lambda: catalog_service.get_record(self.target, "r1"))

    def test_esquema_por_rol(self):
        fields = reference_read.mark_schema_fields(self.target, self.w.active_fields(self.target))

        for role, contract_visible in (("VIEWER", False), ("EDITOR", False), ("ADMIN", True), ("SUPER_ADMIN", True)):
            served = {field["nombre_campo"]: field for field in serialize_fields(user(role), ORG, fields)}

            with self.subTest(role):
                self.assertTrue(served["cliente"]["es_referencia"])
                self.assertNotIn("es_referencia", served["folio"])
                self.assertEqual("referencia" in served["cliente"], contract_visible)
                self.assertNotIn(self.clients, str(served) if not contract_visible else "")


    def test_esquema_marca_la_llave_solo_para_administradores(self):
        fields = reference_read.mark_schema_fields(self.clients, self.w.active_fields(self.clients))

        for role, visible in (("VIEWER", False), ("EDITOR", False), ("ADMIN", True), ("SUPER_ADMIN", True)):
            served = serialize_fields(user(role), ORG, fields)

            with self.subTest(role):
                self.assertEqual(any("clave_referencia" in field for field in served), visible)

        admin = {field["nombre_campo"]: field.get("clave_referencia") for field in serialize_fields(user("ADMIN"), ORG, fields)}
        self.assertEqual(sum(1 for mark in admin.values() if mark is True), 1)

    def test_esquema_sin_marcas_cuando_la_funcion_esta_apagada(self):
        with mock.patch.object(reference_read, "switch_enabled", lambda: False):
            fields = self.w.active_fields(self.clients)

            self.assertEqual(reference_read.mark_schema_fields(self.clients, fields), fields)


class Options(StageThreeBase):
    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()

    def field(self, name):
        return self.w.field(self.target, name)["campo_id"]

    def options(self, name="cliente", **kwargs):
        return reference_read.options(self.w.get_catalog(self.target), self.field(name), **kwargs)

    def test_solo_llaves_unicas_y_vigentes(self):
        self.assertEqual(self.options()["data"], [{"llave": "A1", "presentacion": "Acme"}, {"llave": "b2 ", "presentacion": "Beta"}])
        self.assertEqual(self.options("plaza")["data"], [{"llave": 10, "presentacion": "Centro"}])
        self.assertNotIn("oculto", str(self.options()))

    def test_busqueda_parametrizada(self):
        self.assertEqual([item["presentacion"] for item in self.options(q="bet")["data"]], ["Beta"])
        self.assertEqual([item["llave"] for item in self.options(q="a1")["data"]], ["A1"])
        self.assertEqual(self.options(q="' OR 1=1 --")["data"], [])
        self.assertNotIn("1=1", self.w.queries[-1][0])

    def test_paginacion_estable_sin_repetir_ni_omitir(self):
        for number in range(23):
            self.w.add(self.clients, f"x{number}", codigo=f"K{number:02d}", nombre=("Igual" if number % 3 else f"N{number:02d}"))

        seen, cursor, pages = [], None, 0

        while True:
            page = self.options(limit=4, cursor=cursor)
            seen += [item["llave"] for item in page["data"]]
            cursor, pages = page["siguiente"], pages + 1

            if cursor is None:
                break

        self.assertEqual((len(seen), len(set(seen)), pages), (25, 25, 7))
        self.assertEqual(seen, [item["llave"] for item in self.options(limit=50)["data"]])

    def test_limites_y_cursor_invalidos(self):
        for kwargs in ({"limit": 0}, {"limit": 51}, {"cursor": "no-es-cursor"}, {"cursor": "WzFd"}, {"q": "a" * 201}):
            with self.subTest(kwargs=str(kwargs)[:40]), self.assertRaises(HTTPException) as context:
                self.options(**kwargs)

            self.assertEqual(context.exception.status_code, 400)

    def test_campo_que_no_es_referencia_es_404(self):
        with self.assertRaises(HTTPException) as context:
            self.options("folio")

        self.assertEqual(context.exception.status_code, 404)

    def test_origen_invalido_no_se_sirve(self):
        self.w.catalogs[self.clients]["organizacion_id"] = OTHER_ORG

        self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.options)

    def test_referencias_entrantes_solo_de_la_organizacion(self):
        other = self.w.catalog(9, [("folio", "STRING")], org=OTHER_ORG)
        self.w.reference(other, "ajena", self.clients, shown="nombre")
        result = reference_read.incoming_references(self.w.get_catalog(self.clients))

        self.assertEqual(result["total"], 1)
        self.assertEqual((result["data"][0]["catalogo_id"], result["data"][0]["nombre_campo"]), (self.target, "cliente"))
        self.assertEqual(sorted(result["data"][0]), ["activo", "campo_id", "catalogo_id", "nombre", "nombre_campo"])
        self.assertEqual(reference_read.incoming_references(self.w.get_catalog(self.target)), {"total": 0, "data": []})


class OptionsSwitchedOff(StageThreeBase):
    switch = False

    def test_el_selector_responde_deshabilitado(self):
        _, _, target = self.scenario()

        self.assertRejected(rk.REFERENCE_KEYS_DISABLED, lambda: reference_read.options(self.w.get_catalog(target), "x"))
        self.assertEqual(self.w.queries, [])

    def test_listado_solo_con_la_llave(self):
        _, _, target = self.scenario()
        page = catalog_service.list_records_page(target, limit=50)

        self.assertNotIn("_referencias", page["data"][0])
        self.assertFalse(any("__ref" in sql for sql, _ in self.w.queries))


class Routes(StageThreeBase):
    """Permisos de las dos rutas nuevas y de `by` en distinct (autorizacion real; datos en SQLite)."""

    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.sync(self.target)
        metadata = mock.patch.object(catalog_service, "get_catalog_organization_id", lambda catalog_id: self.w.catalogs[catalog_id]["organizacion_id"])
        audit = mock.patch.object(audit_service, "event", lambda *a, **k: None)

        for patcher in (metadata, audit):
            patcher.start()
            self.addCleanup(patcher.stop)

    def person(self, role, catalogs=()):
        return {**user(role), "catalogos": list(catalogs), "roles": [{"organizacion_id": ORG, "rol": role, "catalogos": list(catalogs)}]}

    def allowed(self, call) -> bool:
        try:
            call()
        except HTTPException as error:
            self.assertEqual(error.status_code, 403)

            return False

        return True

    def test_permisos(self):
        campo = self.w.field(self.target, "cliente")["campo_id"]

        with mock.patch.object(authorization, "catalog_scope", lambda person, org: {self.target}):
            for role, options, incoming in (("VIEWER", False, False), ("EDITOR", True, False), ("ADMIN", True, True), ("SUPER_ADMIN", True, True)):
                with self.subTest(role):
                    self.assertEqual(self.allowed(lambda: routes.get_reference_options(self.target, campo, current_user=self.person(role))), options)
                    self.assertEqual(self.allowed(lambda: routes.get_incoming_references(self.clients, current_user=self.person(role))), incoming)

        with mock.patch.object(authorization, "catalog_scope", lambda person, org: set()):
            self.assertFalse(self.allowed(lambda: routes.get_reference_options(self.target, campo, current_user=self.person("EDITOR"))))

    def test_distinct_por_presentacion(self):
        result = routes.get_catalog_distinct_values(self.target, "cliente", by="presentacion", current_user=self.person("ADMIN"))

        self.assertIn({"key": "Acme", "count": 1}, result["values"])


if __name__ == "__main__":
    unittest.main()

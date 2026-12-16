"""CAT-LOOKUP etapa 3: vista `<tabla>__ref` y su ciclo de vida (CL-05, CL-14, CL-16 en SQLite; NO es BigQuery)."""

import random
import unittest
from types import SimpleNamespace
from unittest import mock

from reference_stage3_world import TODAY, StageThreeBase, cid

from app.services import actual_view, reference_view as rv
from app.services import reference_keys as rk
from app.services.catalog_service import CalculatedFieldRejection, catalog_service
from app.utils.cache import metadata_cache


def states(rows, field):
    return {row["registro_id"]: (row[rv.state_column(field)], row[rv.label_column(field)]) for row in rows}


class ViewResolution(StageThreeBase):
    def test_estados_presentacion_y_sin_filas_extra(self):
        _, _, target = self.scenario()
        self.sync(target)
        rows = self.w.rows(target, "__ref")

        self.assertEqual(len(rows), len(self.w.rows(target)))                       # CL-05: ni una fila mas, aun con duplicados en el origen
        self.assertEqual(states(rows, "cliente"), {
            "r1": ("OK", "Acme"), "r2": ("OK", "Beta"), "r3": ("INACTIVA", None), "r4": ("CONFLICTO", None), "r5": ("VACIA", None), "r6": ("NO_ENCONTRADA", None),
        })
        self.assertEqual(states(rows, "plaza"), {
            "r1": ("OK", "Centro"), "r2": ("INACTIVA", None), "r3": ("INACTIVA", None), "r4": ("NO_ENCONTRADA", None), "r5": ("VACIA", None), "r6": ("OK", "Centro"),
        })

    def test_la_vista_solo_expone_llave_estado_y_presentacion(self):
        _, _, target = self.scenario()
        self.sync(target)

        self.assertEqual(list(self.w.rows(target, "__ref")[0]), [
            "registro_id", "folio", "cliente", "plaza", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por",
            "_ref_cliente_estado", "_ref_cliente_presentacion", "_ref_plaza_estado", "_ref_plaza_presentacion",
        ])
        self.assertNotIn("oculto", str(self.w.rows(target, "__ref")))                # CL-16: ninguna otra columna del origen

    def test_nunca_multiplica_con_datos_aleatorios(self):
        """Propiedad: con cualquier mezcla de duplicados, bajas y nulos en el origen, la vista tiene exactamente las filas del destino."""

        rng = random.Random(23)

        for case in range(40):
            self.setUp()
            origin = self.w.catalog(1, [("codigo", "STRING", {"key": True}), ("nombre", "STRING")], retention=True, historic=False)
            target = self.w.catalog(3, [("folio", "STRING")])
            self.w.reference(target, "cliente", origin, shown="nombre")

            for number in range(rng.randint(0, 12)):
                self.w.add(origin, f"o{number}", codigo=rng.choice(("A", "a ", "B", None, "")), nombre=f"n{number}", _activo=rng.choice((True, False, None)))

            for number in range(rng.randint(1, 8)):
                self.w.add(target, f"r{number}", folio=str(number), cliente=rng.choice(("A", "B", "C", None)))

            self.sync(target)
            rows = self.w.rows(target, "__ref")

            with self.subTest(case=case):
                self.assertEqual(sorted(row["registro_id"] for row in rows), sorted(row["registro_id"] for row in self.w.rows(target)))
                self.assertTrue(all((row["_ref_cliente_presentacion"] is None) or row["_ref_cliente_estado"] == "OK" for row in rows))
                self.assertTrue({row["_ref_cliente_estado"] for row in rows} <= set(rv.STATES))
            self.doCleanups()

    def test_historico_en_vigor_por_fecha_de_negocio(self):
        _, branches, target = self.scenario()
        self.w.add(branches, "s4", numero=99, sucursal="Hoy", _vigencia_desde=TODAY)
        self.sync(target)

        self.assertEqual(states(self.w.rows(target, "__ref"), "plaza")["r4"], ("OK", "Hoy"))

    def test_un_origen_historico_con_varias_versiones_sigue_siendo_una_entidad(self):
        _, branches, target = self.scenario()
        self.w.add(branches, "s1-v0", numero=10, sucursal="Nombre anterior", _entidad_id="s1", _version=0, _vigencia_desde="2025-01-01", _vigencia_hasta="2026-01-01")
        self.w.add(branches, "s1-v2", numero=10, sucursal="Nombre futuro", _entidad_id="s1", _version=2, _vigencia_desde="2027-01-01")
        self.sync(target)
        rows = self.w.rows(target, "__ref")

        self.assertEqual(len(rows), 6)
        self.assertEqual(states(rows, "plaza")["r1"], ("OK", "Centro"))

    def test_lectura_de_un_destino_historico(self):
        _, _, target = self.scenario(historic_destination=True)
        self.sync(target)

        for vigencia in (None, "todos"):
            metadata_cache.clear()
            page = catalog_service.list_records_page(target, limit=50, vigencia=vigencia, filters=[{"field": "cliente", "by": "presentacion", "value": "acme"}])

            with self.subTest(vigencia=vigencia):
                self.assertEqual([(row["registro_id"], row["_referencias"]["cliente"]["presentacion"]) for row in page["data"]], [("r1", "Acme")])

    def test_con_calculados_la_vista_se_apoya_en_calc(self):
        _, _, target = self.scenario()
        catalog = self.w.get_catalog(target)
        fields = [*self.w.active_fields(target), {"nombre_campo": "total", "tipo": "NUMERIC", "calculado": True, "activo": True, "orden": 9}]
        columns = ("registro_id", "folio", "cliente", "plaza", "total")
        from app.config import settings

        with mock.patch.object(settings, "calculated_fields_enabled", True), mock.patch.object(catalog_service, "_view_plan", lambda *a: SimpleNamespace(columns=columns)):
            plan = catalog_service._reference_plan(catalog, fields, self.w.fetch_table(self.w.ref(target)), self.specs(target))

        self.assertEqual(plan.table_ref, self.w.ref(target, "__calc"))
        self.assertIn("t.`total`", plan.select_sql)

    def test_actual_se_apoya_en_ref(self):
        _, _, target = self.scenario(historic_destination=True)
        self.sync(target)
        view = self.w.ddl[-1]

        self.assertIn(f"FROM `{self.w.ref(target, '__ref')}`", view)
        self.assertEqual(len(self.w.rows(target, "__actual")), 6)
        self.assertIn("_ref_cliente_estado", self.w.rows(target, "__actual")[0])

    def test_prefijo_reservado_se_rechaza(self):
        _, _, target = self.scenario()
        spec = self.specs(target)[0]

        with self.assertRaises(Exception) as context:
            rv.build_reference_plan("p", "d", "t", ["registro_id", "cliente", "_ref_x_estado"], "p.d.t", [spec], {})

        self.assertEqual(context.exception.code, "duplicate_column")

    def specs(self, target):
        from app.services import reference_read

        return reference_read.specs(self.w.get_catalog(target))


class Lifecycle(StageThreeBase):
    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.view = self.w.ref(self.target, "__ref")

    def read_ref(self):
        metadata_cache.clear()

        return catalog_service._read_ref(self.w.get_catalog(self.target), self.target)

    def test_sin_sincronizar_la_lectura_es_409(self):
        self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.read_ref)

    def test_crear_es_idempotente_y_la_lectura_usa_la_vista(self):
        self.assertEqual(catalog_service.sync_reference_view(self.target)["action"], "created")
        self.assertEqual(catalog_service.sync_reference_view(self.target)["action"], "unchanged")
        self.assertEqual(self.read_ref(), self.view)
        self.assertEqual(self.w.labels[self.view]["resource_type"], "reference-view")

    def test_cambiar_la_presentacion_fisica_o_el_orden_deja_la_vista_obsoleta(self):
        self.sync(self.target)
        self.w.field(self.target, "folio")["orden"] = 99

        self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.read_ref)
        self.assertEqual(catalog_service.sync_reference_view(self.target)["action"], "updated")
        self.assertEqual(self.read_ref(), self.view)

    def test_un_origen_que_ya_no_cumple_no_se_sirve(self):
        self.sync(self.target)

        for change, restore in (
            ({"organizacion_id": "otra"}, "organizacion_id"), ({"proyecto_bigquery": "otro"}, "proyecto_bigquery"), ({"activo": False}, "activo"), ({"borrado_estado": "DELETING"}, "borrado_estado"),
        ):
            before = self.w.catalogs[self.clients][restore]
            self.w.catalogs[self.clients].update(change)

            with self.subTest(restore):
                error = self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.read_ref)
                self.assertEqual(sorted(error.detail), ["code", "message"])          # CL-16: nada sobre el origen

            self.w.catalogs[self.clients][restore] = before

        for name, change in (("codigo", {"clave_referencia": False}), ("nombre", {"activo": False}), ("nombre", {"tipo": "IMAGEN"})):
            field = self.w.field(self.clients, name)
            before = dict(field)
            field.update(change)

            with self.subTest(name=name, change=change):
                self.assertRejected(rk.REFERENCE_VIEW_OUTDATED, self.read_ref)

            field.update(before)

        self.assertEqual(self.read_ref(), self.view)

    def test_un_campo_pendiente_de_actualizar_tabla_no_bloquea(self):
        self.sync(self.target)
        self.w.fields.append(self.w._field(self.target, "11111111-0000-4000-8000-000000000399", "otra", "STRING", 9, reference=self.w.field(self.target, "cliente")["referencia"]))

        self.assertEqual(self.read_ref(), self.view)          # sin columna fisica todavia: no entra a la vista y la lectura sigue

    def test_sin_referencias_activas_se_retira_la_vista(self):
        self.sync(self.target)

        for name in ("cliente", "plaza"):
            self.w.field(self.target, name)["activo"] = False

        self.assertEqual(self.read_ref(), self.w.ref(self.target))
        self.assertEqual(catalog_service.sync_reference_view(self.target)["action"], "dropped")
        self.assertIsNone(self.w.fetch_table(self.view))

    def test_un_objeto_ajeno_no_se_reemplaza_ni_se_borra(self):
        self.w.create_table(self.view, [("x", "STRING")])

        with self.assertRaises(CalculatedFieldRejection) as context:
            catalog_service.sync_reference_view(self.target)

        self.assertEqual(context.exception.code, "view_name_taken")
        self.assertFalse(catalog_service._drop_reference_view(self.w.get_catalog(self.target)))
        self.assertIsNotNone(self.w.fetch_table(self.view))

    def test_estado_de_la_tabla_y_eliminacion(self):
        status = catalog_service.table_sync_status(self.target)
        self.assertEqual((status["reference_view_required"], status["reference_view_pending"], status["pending"]), (True, True, True))

        self.sync(self.target)
        status = catalog_service.table_sync_status(self.target)
        self.assertEqual((status["reference_view_synced"], status["pending"]), (True, False))

        self.assertTrue(catalog_service._drop_reference_view(self.w.get_catalog(self.target)))
        self.assertIsNone(self.w.fetch_table(self.view))

    def test_un_cambio_de_campo_regenera_la_vista(self):
        self.sync(self.target)
        self.w.field(self.target, "folio")["activo"] = False
        result = {}
        catalog_service._sync_view_after_normal_field_change(self.target, self.w.active_fields(self.target), result)

        self.assertEqual(result["vista"]["reference_view"]["action"], "updated")
        self.assertNotIn("folio", self.w.rows(self.target, "__ref")[0])


class SwitchedOff(StageThreeBase):
    switch = False

    def test_sin_consultas_extra_y_solo_la_llave(self):
        _, _, target = self.scenario()
        catalog = self.w.get_catalog(target)

        self.assertEqual(catalog_service._read_ref(catalog, target), self.w.ref(target))
        self.assertEqual(catalog_service.sync_reference_view(target), {"action": "disabled"})
        self.assertIsNone(catalog_service._auto_sync_view(target))
        self.assertEqual(self.w.queries, [])
        self.assertNotIn("reference_view_required", catalog_service.table_sync_status(target))


class NotMigrated(SwitchedOff):
    switch = True
    migrated = False


if __name__ == "__main__":
    unittest.main()

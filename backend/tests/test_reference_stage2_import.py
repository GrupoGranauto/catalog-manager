"""CAT-LOOKUP etapa 2: importaciones protegidas (Normal e Historico) y operaciones del motor historico (CL-04, CL-06, CL-13 simulados). Sin red; datos sinteticos."""

import unittest
from datetime import date
from unittest import mock

from reference_stage2_world import StageTwoBase, cid, norm

from app.services import reference_guard as rg
from app.services import reference_import as ri_import
from app.services import reference_keys as rk
from app.services.catalog_import_service import catalog_import_service
from app.services.temporal_service import temporal_service

USER = "u-1"
O, D, H = cid(1), cid(2), cid(5)


def csv(*lines) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


class ImportBase(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, O, "marca")
        self.w.add(O, "r-a", clave="A1", nombre="Uno")
        self.w.add(O, "r-b", clave="B1", nombre="Dos")
        self.w.reserve(O, "A1", "r-a")
        self.w.reserve(O, "B1", "r-b")
        world = self.w

        def existing(catalog, table_ref, fields, field_names, key_indexes, valid_rows):
            catalog_id = catalog["catalogo_id"]
            out = {}

            for row in world.rows(catalog_id):
                key = tuple(str(row.get(fields[i]["nombre_campo"]) or "").strip().lower() for i in key_indexes)
                out[key] = row["registro_id"]

            return out

        for patcher in (
            mock.patch("app.services.catalog_import_service.lookup_existing_keys", existing),
            mock.patch("app.services.catalog_service.catalog_service.table_exists", lambda cid_: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_import(self, catalog_id, content, **kwargs):
        return catalog_import_service.import_records_into_catalog(catalog_id, "datos.csv", content, USER, **kwargs)


class DestinationImport(ImportBase):
    def test_una_fila_invalida_rechaza_todo_e_informa_cada_fila(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(D, csv("descripcion,marca", "uno,a1", "dos,ZZ", "tres,b1", "cuatro,QQ"))

        detail = caught.exception.detail
        self.assertEqual(detail["code"], rk.REFERENCE_IMPORT_REJECTED)
        self.assertEqual(detail["filas_rechazadas"], 2)
        self.assertTrue(detail["errors"][0].startswith("Fila 3:") and detail["errors"][1].startswith("Fila 5:"), detail["errors"])
        self.assertEqual(self.w.rows(D), [])
        self.assertEqual(self.w.commits, 0)

    def test_todas_validas_en_una_sola_transaccion(self):
        result = self.run_import(D, csv("descripcion,marca", "uno,a1", "dos, b1 ", "tres,"))

        self.assertEqual(result["registros_insertados"], 3)
        self.assertEqual(sorted(str(row["marca"]) for row in self.w.rows(D)), ["None", "a1", "b1"])
        self.assertEqual(self.w.commits, 1)

    def test_origen_que_cambia_entre_la_comprobacion_y_la_transaccion(self):
        """CL-13: la comprobacion previa paso; antes de los controles el origen deja inactivo B1 -> la comprobacion agregada lo detecta y no se escribe nada."""

        real = ri_import.problems_for

        def then_deactivate(plan, staging):
            problems = real(plan, staging)
            self.w.rows(O)[1]["_activo"] = False

            return problems

        with mock.patch.object(ri_import, "problems_for", then_deactivate), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(D, csv("descripcion,marca", "uno,a1", "dos,b1"))

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_INACTIVE)
        self.assertEqual(self.w.rows(D), [])

    def test_sin_un_parametro_por_celda_ni_tope_propio_de_filas(self):
        """CL-23 (simulado): 12 000 filas (mas que el limite de 10 000 parametros) en UNA transaccion cuyos parametros no crecen con las filas. La capacidad real se mide en DEV."""

        result = self.run_import(D, csv("descripcion,marca", *[f"d{i},a1" for i in range(12000)]))

        self.assertEqual((result["registros_insertados"], len(self.w.rows(D)), self.w.commits), (12000, 12000, 1))
        sql, params, _ = next(q for q in self.client.queries if q[0].startswith(rg.PLAN_MARK))
        self.assertLessEqual(len(params), 4)
        self.assertLess(len(sql), 20000)

    def test_el_staging_es_propio_expira_y_se_borra(self):
        self.run_import(D, csv("descripcion,marca", "uno,a1"))
        self.run_import(D, csv("descripcion,marca", "dos,b1"))

        created = [ref for action, ref in self.w.staging_log if action == "create"]
        self.assertEqual(len(set(created)), 2)                                                # aislado por importacion
        self.assertTrue(all(".ref_stg_" in ref for ref in created))
        self.assertEqual(self.w.staging, {})

    def test_rechazo_por_fila_y_fallo_de_carga_limpian_sin_escribir(self):
        with self.assertRaises(rk.ReferenceKeyRejection):
            self.run_import(D, csv("descripcion,marca", "uno,ZZ"))

        self.w.load_error = RuntimeError("carga fallida")

        with self.assertRaises(RuntimeError):
            self.run_import(D, csv("descripcion,marca", "uno,a1"))

        self.assertEqual((self.w.staging, self.w.rows(D), self.w.commits), ({}, [], 0))

    def test_resultado_ambiguo_conserva_el_staging(self):
        self.w.transaction_error = ConnectionError("respuesta perdida")

        with self.assertRaises(ConnectionError):
            self.run_import(D, csv("descripcion,marca", "uno,a1"))

        self.assertEqual(len(self.w.staging), 1)
        self.assertNotIn("delete", [action for action, _ in self.w.staging_log])
        self.assertIsNotNone(next(iter(self.w.staging.values()))["expires"])

    def test_staging_incompleto_no_escribe(self):
        real = ri_import.problems_for

        def then_truncate(plan, staging):
            problems = real(plan, staging)
            self.w.staging[staging]["rows"].pop()

            return problems

        with mock.patch.object(ri_import, "problems_for", then_truncate), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(D, csv("descripcion,marca", "uno,a1", "dos,b1"))

        self.assertEqual((caught.exception.code, self.w.rows(D)), (rk.REFERENCE_TARGET_INVALID, []))


class OriginImport(ImportBase):
    def test_llaves_nuevas_se_guardan_y_reservan(self):
        self.run_import(O, csv("clave,nombre", "c1,Tres", " d1 ,Cuatro"))

        self.assertEqual(sorted(row["clave"] for row in self.w.rows(O)), ["A1", "B1", "c1", "d1"])
        self.assertEqual(sorted(r["llave_normalizada"] for r in self.w.reservations), ["A1", "B1", "C1", "D1"])

    def test_repetida_en_el_archivo_tomada_o_reservada_se_rechaza_por_fila(self):
        self.w.reserve(O, "OLD", "r-borrado")

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(O, csv("clave,nombre", "x1,a", "X1,b", "a1,c", "old,d"))

        errors = caught.exception.detail["errors"]
        self.assertEqual([e.split(":")[0] for e in errors], ["Fila 3", "Fila 4", "Fila 5"])
        self.assertEqual(len(self.w.rows(O)), 2)

    def test_actualizacion_no_cambia_la_llave(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(O, csv("clave,nombre", "A9,Uno"), key_fields=["nombre"], on_duplicate="update")

        self.assertIn("no puede cambiar la llave", caught.exception.detail["errors"][0])
        self.assertEqual(self.w.rows(O)[0]["clave"], "A1")

    def test_carrera_con_un_alta_de_la_misma_llave(self):
        real = ri_import.problems_for

        def then_insert(plan, staging):
            problems = real(plan, staging)
            self.w.add(O, "r-intrusa", clave="E1")

            return problems

        with mock.patch.object(ri_import, "problems_for", then_insert), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(O, csv("clave,nombre", "e1,x", "f1,y"))

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_NOT_UNIQUE)
        self.assertEqual(sorted(row["clave"] for row in self.w.rows(O)), ["A1", "B1", "E1"])        # ninguna fila del archivo


class InactiveUpdate(ImportBase):
    """P6: la reimportacion con `update` no toca registros dados de baja."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fila_que_actualiza_un_inactivo_se_rechaza_y_no_escribe(self):
        self.w.rows(O)[1]["_activo"] = False

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(O, csv("clave,nombre", "A1,Nuevo", "B1,Otro"), key_fields=["clave"], on_duplicate="update")

        self.assertEqual([e.split(":")[0] for e in caught.exception.detail["errors"]], ["Fila 3"])
        self.assertEqual([row["nombre"] for row in self.w.rows(O)], ["Uno", "Dos"])

    def test_baja_entre_la_comprobacion_y_la_transaccion(self):
        real = ri_import.problems_for

        def then_deactivate(plan, staging):
            problems = real(plan, staging)
            self.w.rows(O)[1]["_activo"] = False

            return problems

        # La comprobacion previa ya paso: solo queda la de dentro de la transaccion.
        with mock.patch.object(ri_import, "problems_for", then_deactivate), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_import(O, csv("clave,nombre", "B1,Otro"), key_fields=["clave"], on_duplicate="update")

        self.assertEqual(caught.exception.code, rk.REFERENCE_RECORD_INACTIVE)
        self.assertEqual(self.w.rows(O)[1]["nombre"], "Dos")


class Historic(StageTwoBase):
    """Origen HISTORICO (catalogo 5): la llave declarada es su clave de negocio. Destino 2 referencia sus entidades."""

    def setUp(self):
        super().setUp()
        self.w.catalog(5, historic=True, key="codigo", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, H, "sucursal")
        self.w.add(H, "e-1", codigo="S1", nombre="Centro", _vigencia_desde=date(2026, 1, 1))
        self.w.add(H, "e-2", codigo="S2", nombre="Norte", _vigencia_desde=date(2026, 1, 1))
        self.w.reserve(H, "S1", "S1")
        self.w.reserve(H, "S2", "S2")
        world = self.w

        def versions(ctx, entidad_id):
            return [dict(row, _vigencia_desde=row.get("_vigencia_desde", date(2026, 1, 1))) for row in world.rows(H) if row["_entidad_id"] == entidad_id]

        patcher = mock.patch.object(temporal_service, "read_versions", versions)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cerrar_una_entidad_referenciada_es_409_sin_cambios(self):
        self.w.add(D, "d-1", sucursal="s1")

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.close(H, "e-1", "2026-06-30", 1, USER)

        self.assertEqual(caught.exception.code, rk.REFERENCE_IN_USE)
        self.assertIsNone(self.w.rows(H)[0]["_vigencia_hasta"])

    def test_cerrar_una_entidad_libre_y_despues_el_destino_la_ve_inactiva(self):
        temporal_service.close(H, "e-2", "2026-06-30", 1, USER)

        self.assertIsNotNone(self.w.rows(H)[1]["_vigencia_hasta"])
        from app.services.catalog_service import catalog_service

        self.assertRejected(rk.REFERENCE_KEY_INACTIVE, lambda: catalog_service.create_record(D, {"sucursal": "S2"}, USER))

    def test_alta_historica_valida_unicidad_normalizada_y_reserva_dentro_del_script(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.create_entity(H, {"codigo": "s1", "nombre": "Otra"}, USER, "2026-02-01")

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_NOT_UNIQUE)

        temporal_service.create_entity(H, {"codigo": " S3", "nombre": "Sur"}, USER, "2026-02-01")
        script = self.client.queries[-1][0]
        head, body = script.split("BEGIN TRANSACTION;", 1)

        self.assertNotIn("UPDATE", head)                                                     # solo DECLAREs antes de BEGIN
        self.assertLess(body.index("ref_ctl_c_"), body.index("`catalogo_id` = @catalogo_id"))  # controles antes del bloqueo propio del motor
        self.assertLess(body.index("catalog_reference_reservations` (catalogo_id"), body.index("COMMIT TRANSACTION;"))
        self.assertIn({"catalogo_id": H, "campo_id": self.w.key_field(H)["campo_id"], "llave_normalizada": "S3", "entidad": "S3"}, self.w.reservations)

    def test_correccion_historica_valida_las_referencias_escritas(self):
        self.w.catalog(6, historic=True, key="clave_h", extra=[("nota", "STRING")])
        self.w.reference(cid(6), H, "sucursal_h")
        self.w.add(cid(6), "h-1", clave_h="X1", sucursal_h="S1")
        self.w.reserve(cid(6), "X1", "X1")
        from app.services.catalog_service import catalog_service

        self.assertRejected(rk.REFERENCE_KEY_NOT_FOUND, lambda: catalog_service.update_record(cid(6), "h-1", {"sucursal_h": "S9"}, USER, _temporal=True))
        self.assertEqual(self.w.rows(cid(6))[0]["sucursal_h"], "S1")

    def test_importacion_historica_informa_la_fila_del_archivo_y_no_escribe(self):
        ctx = temporal_service.context(H)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.import_entities(ctx, [{"codigo": "N1", "nombre": "a"}, {"codigo": "n1", "nombre": "b"}], date(2026, 2, 1), USER, row_numbers=[2, 5])

        self.assertTrue(caught.exception.detail["errors"][0].startswith("Fila 5:"), caught.exception.detail["errors"])

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.import_entities(ctx, [{"codigo": "N2", "nombre": "a"}, {"codigo": "s2", "nombre": "b"}], date(2026, 2, 1), USER, row_numbers=[2, 3])

        self.assertTrue(caught.exception.detail["errors"][0].startswith("Fila 3:"), caught.exception.detail["errors"])
        self.assertEqual(self.w.commits, 0)

    def test_importacion_historica_valida_reserva_en_la_transaccion(self):
        temporal_service.import_entities(temporal_service.context(H), [{"codigo": " N3", "nombre": "a"}, {"codigo": "N4", "nombre": "b"}], date(2026, 2, 1), USER)

        self.assertEqual(sorted(r["llave_normalizada"] for r in self.w.reservations), ["N3", "N4", "S1", "S2"])
        self.assertEqual(self.w.commits, 1)

    def historic_destination(self):
        self.w.catalog(6, historic=True, key="clave_h", extra=[("nota", "STRING")])
        self.w.reference(cid(6), H, "sucursal_h")

        for field in self.w.fields:
            if field["catalogo_id"] == cid(6) and field["nombre_campo"] != "clave_h":
                field["versionado"] = True

        self.w.reserve(cid(6), "X1", "X1")

        return cid(6)

    def test_nueva_vigencia_valida_la_referencia_indicada(self):
        destination = self.historic_destination()
        row = self.w.add(destination, "h-1", clave_h="X1", sucursal_h="S1", nota="n", _vigencia_desde=date(2026, 1, 1))

        with mock.patch.object(temporal_service, "read_versions", lambda ctx, entidad_id: [dict(row)]), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.change(destination, "h-1", {"sucursal_h": "S9"}, "2026-03-01", 1, USER)

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_NOT_FOUND)
        self.assertEqual(self.w.commits, 0)

    def test_reingreso_exige_que_las_referencias_heredadas_sigan_activas(self):
        destination = self.historic_destination()
        row = self.w.add(destination, "h-1", clave_h="X1", sucursal_h="S2", nota="n", _vigencia_desde=date(2026, 1, 1), _vigencia_hasta=date(2026, 2, 1))
        self.w.rows(H)[1]["_vigencia_hasta"] = date(2026, 2, 1)                                   # la entidad referenciada ya esta cerrada

        with mock.patch.object(temporal_service, "read_versions", lambda ctx, entidad_id: [dict(row)]), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.reactivate(destination, "h-1", "2026-03-01", 1, USER)

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_INACTIVE)
        self.assertEqual(self.w.commits, 0)


if __name__ == "__main__":
    unittest.main()

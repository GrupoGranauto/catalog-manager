"""Vista previa en catalogos con llave/referencias e Historicos: informa lo mismo que rechazaria la importacion y no escribe. Todo simulado."""

import unittest
from unittest import mock

from google.api_core.exceptions import NotFound

from reference_stage2_world import StageTwoBase, cid

from app.services import catalog_import_service as mod
from app.services import reference_guard as rg
from app.services.catalog_import_service import catalog_import_service
from app.services.catalog_vigencia import TEMPORAL_ENTITY_EXISTS

from test_temporal_import import HEADER, Base as HistoricBase, Job

O, D = cid(1), cid(2)


def csv(*lines) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


class ProtectedPreview(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, O, "marca")
        self.w.add(O, "r-a", clave="A1", nombre="Uno")
        self.w.reserve(O, "A1", "r-a")
        world = self.w

        def existing(*, catalog, table_ref, fields, field_names, key_indexes, valid_rows, inactive=None):
            out = {}

            for row in world.rows(catalog["catalogo_id"]):
                out[tuple(str(row.get(fields[i]["nombre_campo"]) or "").strip().lower() for i in key_indexes)] = row["registro_id"]

                if inactive is not None and row.get("_activo") is False:
                    inactive.add(row["registro_id"])

            return out

        for patcher in (
            mock.patch.object(mod, "lookup_existing_keys", existing),
            mock.patch("app.services.catalog_service.catalog_service.table_exists", lambda cid_: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def preview(self, catalog_id, content, mapping, **kwargs):
        return catalog_import_service.preview_records(catalog_id, "a.csv", content, "u", mapping=mapping, **kwargs)["validacion"]

    def assertUntouched(self):
        self.assertEqual((self.w.commits, self.w.staging_log), (0, []))

    def test_referencia_inexistente_bloquea_todo_el_archivo(self):
        summary = self.preview(D, csv("m,d", "a1,uno", "ZZ,dos"), {"marca": 0, "descripcion": 1})

        self.assertTrue(summary["bloqueado"])
        self.assertEqual((summary["registros_a_insertar"], summary["errores"][0].split(":")[0]), (0, "Fila 3"))
        self.assertUntouched()

    def test_valido_coincide_con_la_importacion(self):
        content, mapping = csv("m,d", "a1,uno", "a1,dos"), {"marca": 0, "descripcion": 1}
        summary = self.preview(D, content, mapping)

        self.assertEqual((summary["bloqueado"], summary["registros_a_insertar"]), (False, 2))
        self.assertUntouched()
        self.assertEqual(catalog_import_service.import_records_into_catalog(D, "a.csv", content, "u", mapping=mapping)["registros_insertados"], 2)

    def test_la_referencia_no_se_puede_dejar_sin_columna(self):
        with self.assertRaises(Exception) as raised:
            self.preview(D, csv("d", "uno"), {"descripcion": 0})

        self.assertIn("marca", raised.exception.detail)

    def test_actualizar_un_inactivo_se_informa_antes(self):
        with mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo"):
            self.w.rows(O)[0]["_activo"] = False
            summary = self.preview(O, csv("clave,nombre", "A1,Nuevo"), {"clave": 0, "nombre": 1}, key_fields=["clave"], on_duplicate="update")

        self.assertTrue(summary["bloqueado"])
        self.assertIn("inactivo", summary["errores"][0])
        self.assertUntouched()


class HistoricPreview(HistoricBase):
    MAPPING = {"ID": 0, "NOMBRE": 1, "AGENCIA": 2, "EDAD": 3}

    def preview(self, text, existing=()):
        job = Job()
        job.result = lambda: list(existing)
        client = mock.Mock()
        client.query.return_value = job
        client.get_table.side_effect = NotFound("sin metadata de llaves")

        with mock.patch.object(mod.bigquery_service, "client", client), mock.patch.object(mod.catalog_service, "get_catalog_fields", lambda cid_: list(self.fields)):
            return catalog_import_service.preview_records("cat1", "a.csv", text.encode(), "u", mapping=self.MAPPING, effective_date="2026-01-01")["validacion"]

    def test_no_escribe_y_cuenta_las_entidades(self):
        summary = self.preview(HEADER + "A1,Ana,H,1\nA2,Beto,N,2\n")

        self.assertEqual(summary["registros_a_insertar"], 2)
        self.assertNothingWritten()

    def test_clave_existente_se_informa_antes(self):
        with self.assertRaises(Exception) as raised:
            self.preview(HEADER + "A1,Ana,H,1\nA2,Beto,N,2\n", existing=[{"ID": "A2"}])

        self.assertEqual((raised.exception.detail["code"], raised.exception.detail["rows"]), (TEMPORAL_ENTITY_EXISTS, [3]))
        self.assertNothingWritten()


if __name__ == "__main__":
    unittest.main()

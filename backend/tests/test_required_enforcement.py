"""Obligatorios en el servidor (D2) y bloqueo temporal de «Obligatorio» en imagenes (D8). Datos sinteticos, BigQuery SIMULADO.

    python -m unittest discover -s tests -p "test_required_enforcement.py" -v
"""

import unittest
from datetime import date
from unittest import mock

from fields_world import CAT, field_row, install
from test_import_records import FakeClient, make_csv
from test_required_observation import USER, RecordServiceParityTests, f, outcome
from test_temporal_import import Base as TemporalImportBase, field as import_field
from test_temporal_service import E, TODAY, Base as TemporalBase, row

from app.config import Settings, settings
from app.services import field_structure as fs
from app.services import image_operations, required_enforcement
from app.services.catalog_import_service import catalog_import_service
from app.services.catalog_service import catalog_service
from app.services.temporal_service import temporal_service

EMPTY = "Campo obligatorio vacio: "
MISSING = "Campo obligatorio faltante: "


def enforcement(value):
    return mock.patch.object(settings, "required_field_enforcement", value)


class ModeTests(unittest.TestCase):
    def test_apagado_por_omision_y_un_valor_desconocido_equivale_a_off_sin_imprimirlo(self):
        self.assertEqual(Settings.model_fields["required_field_enforcement"].default, "off")

        for value in ("observe", "true", "1", "SENSIBLE-X", None):
            required_enforcement._warned["invalid_mode"] = False

            with enforcement(value), self.assertLogs("app.required_fields", "WARNING") as logs:
                self.assertFalse(required_enforcement.enforcing())
                self.assertFalse(required_enforcement.enforcing())

            self.assertEqual(len(logs.output), 1)
            self.assertNotIn("SENSIBLE-X", logs.output[0])

        with enforcement(" ON "):
            self.assertTrue(required_enforcement.enforcing())


class RecordTests(unittest.TestCase):
    FIELDS = RecordServiceParityTests.FIELDS
    CATALOG = RecordServiceParityTests.CATALOG
    execute = RecordServiceParityTests.execute
    OK = {"TEXTO": "x", "NUMERO": 0, "BANDERA": False}

    def create(self, **changes):
        return self.execute(lambda: catalog_service.create_record("cat-1", {**self.OK, **changes}, USER))

    def update(self, data, current):
        return self.execute(lambda: catalog_service.update_record("cat-1", "r1", dict(data), USER, current_record=current))

    def test_alta_rechaza_vacio_y_espacios_antes_de_escribir(self):
        with enforcement("on"):
            for value in (None, "", "   ", "\t\n", " "):
                result, sent = self.create(TEXTO=value)

                self.assertEqual(result, ("HTTPException", EMPTY + "TEXTO"), repr(value))
                self.assertEqual(sent, [])

            self.assertEqual(self.create()[0][0], "ok")                        # 0 y False son valores
            self.assertEqual(self.create(LIBRE="  ")[0][0], "ok")              # un opcional no se toca

    def test_edicion_rechaza_vaciar_un_obligatorio(self):
        with enforcement("on"):
            for value in (None, "", "  "):
                result, sent = self.update({"TEXTO": value}, {"TEXTO": "antes", "NUMERO": 1})

                self.assertEqual(result, ("HTTPException", EMPTY + "TEXTO"))
                self.assertEqual(sent, [])

            self.assertEqual(self.update({"NUMERO": 0, "BANDERA": False}, {"TEXTO": "antes", "NUMERO": 1})[0][0], "ok")

    def test_edicion_no_bloquea_un_valor_heredado_vacio(self):
        with enforcement("on"):
            for inherited in (None, "", "  "):
                self.assertEqual(self.update({"LIBRE": "z"}, {"TEXTO": inherited, "LIBRE": "a"})[0][0], "ok")
                self.assertEqual(self.update({"TEXTO": inherited, "LIBRE": "z"}, {"TEXTO": inherited, "LIBRE": "a"})[0][0], "ok")

            self.assertEqual(self.update({"TEXTO": ""}, None)[0][0], "HTTPException")          # sin registro previo conocido: cuenta como modificado

    def test_apagado_se_comporta_como_antes(self):
        with enforcement("off"):
            self.assertEqual(self.create(TEXTO="  ")[0][0], "ok")
            self.assertEqual(self.create(TEXTO=None)[0], ("HTTPException", EMPTY + "TEXTO"))
            self.assertEqual(self.update({"TEXTO": None}, {"TEXTO": "antes"})[0][0], "ok")


class HistoricTests(TemporalBase):
    def setUp(self):
        super().setUp()
        item = next(x for x in temporal_service.context("cat-1")["normal"] if x["nombre_campo"] == "NOMBRE")
        before = item["obligatorio"]
        item["obligatorio"] = True
        self.addCleanup(lambda: item.update(obligatorio=before))
        self.enterContext(enforcement("on"))

    def rejects(self, call):
        self.executed.clear()
        self.assertEqual(outcome(call), ("HTTPException", EMPTY + "NOMBRE"))
        self.assertEqual(self.executed, [])

    def test_alta(self):
        self.rejects(lambda: temporal_service.create_entity("cat-1", {"ID": "A9", "NOMBRE": " "}, "u", "2026-01-01"))
        self.assertEqual(outcome(lambda: temporal_service.create_entity("cat-1", {"ID": "A9"}, "u", "2026-01-01")), ("HTTPException", MISSING + "NOMBRE"))

    def test_nueva_vigencia(self):
        self.rows[-1] = row(2, date(2026, 3, 15), AGENCIA="Nogales", NOMBRE="Ana")
        self.rejects(lambda: temporal_service.change("cat-1", E, {"AGENCIA": "Obregon", "NOMBRE": ""}, TODAY.isoformat(), 2, "u"))

    def test_nueva_vigencia_con_heredado_vacio(self):
        self.rows[-1] = row(2, date(2026, 3, 15), AGENCIA="Nogales", NOMBRE="")
        self.assertEqual(outcome(lambda: temporal_service.change("cat-1", E, {"AGENCIA": "Obregon"}, TODAY.isoformat(), 2, "u"))[0], "ok")

    def test_reingreso(self):
        self.rows[-1] = row(2, date(2026, 3, 15), date(2026, 6, 1), AGENCIA="Nogales", NOMBRE="Ana")
        self.rejects(lambda: temporal_service.reactivate("cat-1", E, "2026-09-01", 2, "u", {"NOMBRE": "  "}))

    def test_correccion_se_rechaza_antes_de_registrar_el_valor_anterior(self):
        ctx = temporal_service.context("cat-1")
        saved = []
        classified = {"ctx": {**ctx, "catalog": {**ctx["catalog"], "campo_fecha_inicio": "X"}}, "row": row(2, date(2026, 3, 15), NOMBRE="Ana"), "changed": ["NOMBRE"],
                      "data": {"NOMBRE": " "}, "closed": False, "new_version": False}

        self.rejects(lambda: temporal_service.correct("cat-1", "r2", {"NOMBRE": " "}, "u", classified=classified, before_overwrite=lambda *a: saved.append(a)))
        self.assertEqual(saved, [])


class ImportTests(unittest.TestCase):
    FIELDS = [f("ID"), f("NOMBRE"), f("FOTO", "IMAGEN", obligatorio=False), f("NOTA", obligatorio=False)]
    CATALOG = {"catalogo_id": "cat-1", "organizacion_id": "o", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "campo_nombre_imagen": "NOMBRE"}

    def run_import(self, headers, rows, **kwargs):
        client = FakeClient(None)

        with mock.patch.object(catalog_service, "get_catalog", return_value=self.CATALOG), mock.patch.object(catalog_service, "table_exists", return_value=True), \
                mock.patch.object(catalog_service, "get_catalog_fields", return_value=self.FIELDS), mock.patch.object(catalog_service, "assert_physical_columns"), \
                mock.patch("app.services.catalog_import_service.bigquery_service") as bq:
            bq.client = client
            result = outcome(lambda: catalog_import_service.import_records_into_catalog("cat-1", "a.csv", make_csv(headers, rows), USER, **kwargs))

        return result, client

    def test_columna_obligatoria_ausente_rechaza_la_fila_nueva_pero_no_por_la_imagen(self):
        with enforcement("off"):
            self.assertEqual(self.run_import(["ID", "NOTA"], [["1", "x"]])[0][1]["registros_insertados"], 1)

        with enforcement("on"):
            for extra in ({}, {"dry_run": True}):
                status, body = self.run_import(["ID", "NOTA"], [["1", "x"]], **extra)[0]

                self.assertEqual(status, "ok", body)
                self.assertEqual(body.get("registros_insertados", body.get("registros_a_insertar")), 0)
                self.assertEqual(body["errores"], ["Fila 2: NOMBRE: es obligatorio"])
                self.assertEqual(body["filas_omitidas"], 1)

            self.assertEqual(self.run_import(["ID", "NOMBRE", "NOTA"], [["1", "Ana", "x"]])[0][1]["registros_insertados"], 1)

    def test_foto_obligatoria_rechaza_el_archivo_completo_en_cualquier_modo(self):
        # D4: un archivo no puede traer la foto; ya no se importan filas sin ella.
        fields = [f("FOTO", "IMAGEN") if field["nombre_campo"] == "FOTO" else field for field in self.FIELDS]

        for mode in ("off", "on"):
            with self.subTest(mode), enforcement(mode), mock.patch.object(type(self), "FIELDS", fields):
                result, client = self.run_import(["ID", "NOMBRE", "NOTA"], [["1", "Ana", "x"]])

                self.assertEqual(result, ("HTTPException", image_operations.MSG_IMPORT_REQUIRED))
                self.assertEqual(client.calls, [])


class HistoricImportTests(TemporalImportBase):
    fields = [import_field("ID", key=True, obligatorio=True), import_field("NOMBRE", obligatorio=True), import_field("AGENCIA", versioned=True)]

    def test_sin_regresion(self):
        with enforcement("on"):
            result = outcome(lambda: catalog_import_service.import_historic_entities(dict(self.catalog), "a.csv", b"ID,NOMBRE,AGENCIA\nA1,Ana,N\n", USER, None, "skip", "2026-01-01"))

        self.assertEqual(result[0], "ok", result)


# --- D8 -----------------------------------------------------------------------------------------------------------------------


class RequiredImageTests(unittest.TestCase):
    ROWS = [field_row("A", "CAMPO_A", "STRING", 1), field_row("F", "FOTO", "IMAGEN", 2), {**field_row("G", "FIRMA", "IMAGEN", 3), "obligatorio": True}]
    MESSAGE = "Por ahora un campo de imagen no puede ser obligatorio."

    def setUp(self):
        self.client = install(self, rows=self.ROWS)

    def put(self, campo_id, orden, tipo, obligatorio, etiqueta="Nueva"):
        return outcome(lambda: catalog_service.update_catalog_field(CAT, campo_id, etiqueta, tipo, obligatorio, orden))

    def rejects(self, result):
        self.assertEqual(result, ("CatalogIntegrityRejection", self.MESSAGE))
        self.assertEqual(self.client.writes(), [])

    def test_alta(self):
        self.rejects(outcome(lambda: catalog_service.create_catalog_field(CAT, "FOTO2", "Foto 2", "IMAGEN", True, 9, "u")))
        self.assertEqual(outcome(lambda: catalog_service.create_catalog_field(CAT, "FOTO3", "Foto 3", "IMAGEN", False, 9, "u"))[0], "ok")

    def test_activar_en_uno_existente(self):
        self.rejects(self.put("F", 2, "IMAGEN", True))
        self.assertEqual(self.put("F", 2, "IMAGEN", False)[0], "ok")

    def test_uno_ya_obligatorio_se_puede_seguir_editando_y_desactivar(self):
        self.assertEqual(self.put("G", 3, "IMAGEN", True, "Otra etiqueta")[0], "ok")
        self.assertTrue(next(r for r in self.client.rows if r["campo_id"] == "G")["obligatorio"])          # no se altera solo
        self.assertEqual(self.put("G", 3, "IMAGEN", False)[0], "ok")

    def test_lote(self):
        def batch(tipo, obligatorio):
            return catalog_service.create_catalog_fields_batch(CAT, {"fields": [{"client_id": "c1", "nombre_campo": "NUEVO", "etiqueta": "Nuevo", "tipo": tipo, "obligatorio": obligatorio}]})

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            batch("IMAGEN", True)

        self.assertEqual((caught.exception.code, caught.exception.status_code), ("FIELD_IMAGE_REQUIRED_UNAVAILABLE", 400))
        self.assertIn(self.MESSAGE, str(caught.exception.detail))
        self.assertEqual(self.client.writes(), [])
        batch("IMAGEN", False)


# Las bases importadas solo se reutilizan: sus pruebas corren en su propio archivo.
del RecordServiceParityTests, TemporalBase, TemporalImportBase


if __name__ == "__main__":
    unittest.main()

"""Importador avanzado: deteccion de tipos, columnas elegidas al crear un catalogo, mapeo a campos existentes y vista previa sin escrituras. Sin BigQuery."""

import datetime
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.services import catalog_import_service as mod
    from app.services import import_config
    from app.services import reference_guard
    from google.cloud import bigquery
    from app.services.catalog_import_service import catalog_import_service, normalize_header
    from app.services.catalog_service import ALLOWED_FIELD_TYPES

from test_import_records import ImportBase

TYPES = ALLOWED_FIELD_TYPES


def column(index, name, kind="STRING"):
    return {"indice": index, "nombre_campo": name, "tipo": kind}


class DetectTypes(unittest.TestCase):
    def test_tipos_propuestos(self):
        for values, expected in (
            (["1", "25", None], "INT64"), (["1.5", "2"], "NUMERIC"), (["si", "NO", "true"], "BOOL"), (["0", "1"], "INT64"),
            (["2026-01-31"], "DATE"), (["2026-01-31 10:00:00"], "DATETIME"), (["00123", "5"], "STRING"),
            (["2026-02-30"], "STRING"), (["12", "doce"], "STRING"), (["1234567890123"], "STRING"), ([None, None], "STRING"), (["NaN"], "STRING"),
        ):
            with self.subTest(values=values):
                self.assertEqual(import_config.detect_type(values), expected)


class ResolveColumns(unittest.TestCase):
    HEADERS = ["a", "b", "c"]

    def resolve(self, columns):
        return import_config.resolve_columns(self.HEADERS, columns, TYPES)

    def test_orden_nombre_y_descarte(self):
        chosen = self.resolve([column(2, "total", "int64"), column(0, "NOMBRE")])

        self.assertEqual([(c["indice"], c["nombre_campo"], c["tipo"]) for c in chosen], [(2, "TOTAL", "INT64"), (0, "NOMBRE", "STRING")])

    def test_configuraciones_rechazadas(self):
        for columns in (
            [], [column(3, "X")], [column(True, "X")], [column(0, "X"), column(0, "Y")], [column(0, "X"), column(1, "x")],
            [column(0, "REGISTRO_ID")], [column(0, "1X")], [column(0, "con espacio")], [column(0, "X", "FLOAT64")], ["a"],
        ):
            with self.subTest(columns=columns), self.assertRaises(HTTPException) as raised:
                self.resolve(columns)

            self.assertEqual(raised.exception.status_code, 400)


class Mapping(unittest.TestCase):
    FIELDS = [{"nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING"}, {"nombre_campo": "EDAD", "etiqueta": "Edad", "tipo": "INT64"}]

    def test_sugerencia_no_adivina_encabezados_duplicados(self):
        mapping = import_config.suggest_mapping(self.FIELDS, ["edad", "Nombre", "nombre"], normalize_header)

        self.assertEqual(mapping, {"NOMBRE": None, "EDAD": 0})

    def test_mapeo_en_cualquier_orden(self):
        self.assertEqual(import_config.resolve_mapping(self.FIELDS, ["x", "y", "z"], {"NOMBRE": 2, "EDAD": 0}, {"NOMBRE"}), [2, 0])

    def test_mapeos_rechazados(self):
        for mapping in ({"OTRO": 0}, {"NOMBRE": 3}, {"NOMBRE": 0, "EDAD": 0}, {"EDAD": 1}, {}, {"NOMBRE": "0"}):
            with self.subTest(mapping=mapping), self.assertRaises(HTTPException) as raised:
                import_config.resolve_mapping(self.FIELDS, ["x", "y"], mapping, {"NOMBRE"})

            self.assertEqual(raised.exception.status_code, 400)


class PreviewNewCatalog(unittest.TestCase):
    CSV = "codigo,total,total,activo\n001,5,x,si\n002,doce,y,no\n,,,\n".encode()

    def test_analisis(self):
        result = catalog_import_service.preview_file("a.csv", self.CSV)

        self.assertEqual([f["nombre_campo"] for f in result["fields"]], ["CODIGO", "TOTAL", "TOTAL_2", "ACTIVO"])
        self.assertEqual([f["tipo"] for f in result["fields"]], ["STRING", "STRING", "STRING", "BOOL"])
        self.assertEqual([f["duplicado"] for f in result["fields"]], [False, True, True, False])
        self.assertEqual((result["total_filas"], len(result["muestra"])), (2, 2))
        self.assertNotIn("validacion", result)

    def test_validacion_por_fila_y_campo(self):
        result = catalog_import_service.preview_file("a.csv", self.CSV, columns=[column(1, "TOTAL", "INT64"), column(0, "CODIGO")])
        summary = result["validacion"]

        self.assertEqual((summary["registros_a_insertar"], summary["filas_omitidas"]), (1, 1))
        self.assertEqual(len(summary["errores"]), 1)
        self.assertIn("Fila 3: TOTAL", summary["errores"][0])


class RecordsWithMapping(ImportBase):
    """Mapeo y vista previa sobre el catalogo de prueba de la importacion de siempre."""

    def preview(self, content, mapping, **kwargs):
        return catalog_import_service.preview_records("c1", "a.csv", content, "u", mapping=mapping, **kwargs)

    def names(self):
        return [f["nombre_campo"] for f in mod.catalog_service.get_catalog_fields("c1")]

    def test_vista_previa_no_escribe_y_coincide_con_la_importacion(self):
        names = self.names()
        mapping = {name: None for name in names}
        mapping[names[0]] = 1
        content = "descartada,dato\nx,uno\ny,dos\n".encode()

        analysis = self.preview(content, None)
        self.assertEqual(analysis["total_filas"], 2)
        self.assertNotIn("validacion", analysis)

        with mock.patch.object(mod.catalog_import_service, "mandatory_fields", return_value=set()):
            summary = self.preview(content, mapping)["validacion"]
            self.assertEqual([sql for sql, _ in self.client.calls if not sql.strip().startswith("SELECT")], [])

            result = catalog_import_service.import_records_into_catalog("c1", "a.csv", content, "u", mapping=mapping)

        self.assertEqual((summary["registros_a_insertar"], summary["filas_omitidas"]), (result["registros_insertados"], result["filas_omitidas"]))
        self.assertEqual(len(self.client.statements("INSERT")), 1)

    def test_obligatorio_sin_columna_se_rechaza_sin_escribir(self):
        names = self.names()

        with mock.patch.object(mod.catalog_import_service, "mandatory_fields", return_value={names[0]}), self.assertRaises(HTTPException):
            catalog_import_service.import_records_into_catalog("c1", "a.csv", b"x\n1\n", "u", mapping={names[1]: 0})

        self.assertEqual(self.client.calls, [])




class TemporalKeys(unittest.TestCase):
    """Una clave de fecha y hora del archivo coincide con la guardada: si no, la importacion la daria por nueva y la duplicaria."""

    CASES = (
        ("DATETIME", "2024-01-01T10:00", datetime.datetime(2024, 1, 1, 10)),
        ("DATETIME", "2024-01-01 10:00:00", datetime.datetime(2024, 1, 1, 10)),
        ("TIMESTAMP", "2024-01-01 10:00:00", datetime.datetime(2024, 1, 1, 10, tzinfo=datetime.timezone.utc)),
        ("TIMESTAMP", "2024-01-01T03:00:00-07:00", datetime.datetime(2024, 1, 1, 10, tzinfo=datetime.timezone.utc)),
    )

    def test_archivo_y_tabla_coinciden(self):
        for kind, text, stored in self.CASES:
            with self.subTest(kind=kind, text=text):
                self.assertEqual(mod.key_part(text, kind), mod.key_part(stored, kind))
                self.assertEqual(mod.exact_part(text, kind), mod.exact_part(stored, kind))

    def test_momentos_distintos_no_coinciden(self):
        self.assertNotEqual(mod.key_part("2024-01-01 10:00:01", "TIMESTAMP"), mod.key_part("2024-01-01 10:00:00", "TIMESTAMP"))


class TemporalValues(unittest.TestCase):
    """Lo que la vista previa da por valido se envia en la forma que BigQuery acepta."""

    def test_forma_canonica(self):
        for kind, text, sent in (
            ("DATETIME", "2024-01-01 10:00", "2024-01-01T10:00:00"),
            ("DATETIME", "2024-01-01 10:00:05", "2024-01-01T10:00:05"),
            ("TIMESTAMP", "2024-01-01T03:00-07:00", "2024-01-01 10:00:00+00:00"),
            ("TIMESTAMP", "2024-01-01", "2024-01-01 07:00:00+00:00"),            # MOT-03: sin zona = hora de Hermosillo (antes se tomaba como UTC: 00:00:00)
            ("TIMESTAMP", "2024-01-01 10:00:00", "2024-01-01 17:00:00+00:00"),
            ("TIMESTAMP", "2024-01-01T10:00:00Z", "2024-01-01 10:00:00+00:00"),
            ("DATE", "20240131", "2024-01-31"),
        ):
            with self.subTest(kind=kind, text=text):
                self.assertEqual(mod.parse_value_strict(text, kind), (sent, kind))

    def test_la_libreria_puede_releer_lo_que_se_envia(self):
        for kind, text in (("DATETIME", "2024-01-01 10:00"), ("TIMESTAMP", "2024-01-01T03:00:00-07:00"), ("TIMESTAMP", "2024-01-01 10:00")):
            with self.subTest(kind=kind, text=text):
                parameter = bigquery.ScalarQueryParameter("v", kind, mod.parse_value_strict(text, kind)[0])
                self.assertEqual(len(bigquery.QueryJobConfig(query_parameters=[parameter]).query_parameters), 1)

    def test_la_transaccion_protegida_no_relee_los_parametros(self):
        """Un alta manual o por API llega con el texto de la persona: anadir los parametros del control no puede depender de releerlos."""

        row = bigquery.StructQueryParameter(None, bigquery.ScalarQueryParameter("f0", "DATETIME", "2024-01-01 10:00:00"))
        built = bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("rows", "STRUCT", [row])], maximum_bytes_billed=7)
        script = mock.Mock(params=[bigquery.ScalarQueryParameter("ref_x", "STRING", "x")])
        script.text.return_value = "SELECT 1"

        with mock.patch.object(reference_guard.bigquery_service, "client") as client:
            reference_guard.execute(script, lambda: built)

        sent = client.query.call_args.kwargs["job_config"].to_api_repr()
        self.assertEqual([p["name"] for p in sent["query"]["queryParameters"]], ["rows", "ref_x"])
        self.assertEqual(sent["query"]["parameterMode"], "NAMED")
        self.assertEqual(sent["query"]["maximumBytesBilled"], "7")

    def test_datetime_con_zona_se_rechaza(self):
        with self.assertRaises(ValueError):
            mod.parse_value_strict("2024-01-01 10:00:00+00:00", "DATETIME")


class DiscardedColumns(unittest.TestCase):
    def test_una_fila_con_valor_solo_en_columnas_descartadas_no_crea_un_registro_vacio(self):
        content = b"nota,nombre\nx,Ana\ny,\n"
        summary = catalog_import_service.preview_file("a.csv", content, columns=[column(1, "NOMBRE")])["validacion"]

        self.assertEqual((summary["registros_a_insertar"], summary["filas_omitidas"]), (1, 0))


class PreviewRoute(unittest.TestCase):
    """La ruta distingue «solo analizar» (sin mapping) de un mapeo vacio."""

    def call(self, mapping):
        import asyncio

        from app.routes import catalogs as routes

        seen = {}

        async def read(file):
            return b"a\n1\n"

        with mock.patch.object(routes, "authorize_catalog"), mock.patch.object(routes, "read_import_upload", read), \
                mock.patch.object(routes.catalog_import_service, "preview_records", lambda **kwargs: seen.update(kwargs) or {}):
            asyncio.run(routes.preview_records_import("c1", file=mock.Mock(filename="a.csv"), mapping=mapping, current_user={"usuario_id": "u"}))

        return seen["mapping"]

    def test_sin_mapeo_solo_analiza(self):
        self.assertIsNone(self.call(None))
        self.assertIsNone(self.call(""))
        self.assertEqual(self.call('{"NOMBRE": 0}'), {"NOMBRE": 0})


if __name__ == "__main__":
    unittest.main()

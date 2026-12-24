"""MOT-03: America/Hermosillo en exportaciones, importaciones, filtros y busqueda. Un TIMESTAMP es un instante (UTC al guardar); DATE y DATETIME son civiles y no se convierten. Sin BigQuery."""

import datetime
import io
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

import openpyxl

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import catalog_import_service as imp
    from app.services import hermosillo
    from app.services import timestamp_source
    from app.services.catalog_export_service import cell_key, catalog_export_service
    from app.services.record_filters import build_condition, key_expression

UTC = datetime.timezone.utc


def utc(*parts, micro=0):
    return datetime.datetime(*parts, micro, tzinfo=UTC)


# Instantes de borde: medianoche de Hermosillo (07:00 UTC), medianoche UTC (17:00 del dia anterior en Hermosillo), fin de dia, cambio de ano, bisiesto y fraccion de segundo.
INSTANTS = (
    utc(2026, 1, 31, 21, 30, 0),
    utc(2026, 1, 31, 7, 0, 0),
    utc(2026, 1, 31, 6, 59, 59),
    utc(2026, 2, 1, 0, 0, 0),
    utc(2026, 1, 1, 0, 0, 0),
    utc(2025, 12, 31, 23, 59, 59),
    utc(2028, 2, 29, 6, 0, 0),
    utc(2026, 7, 15, 12, 0, 0),
    utc(2026, 1, 31, 21, 30, 0, micro=123456),
    utc(2026, 1, 31, 21, 30, 0, micro=500000),
)


class Zone(unittest.TestCase):
    def test_hermosillo_es_utc_menos_siete(self):
        self.assertEqual(hermosillo.to_local(utc(2026, 1, 31, 21, 30)).isoformat(), "2026-01-31T14:30:00-07:00")
        self.assertEqual(hermosillo.to_local(utc(2026, 7, 15, 3, 0)).isoformat(), "2026-07-14T20:00:00-07:00")      # sin horario de verano

    def test_solo_los_datetime_con_zona_son_instantes(self):
        self.assertTrue(hermosillo.is_instant(utc(2026, 1, 1)))
        self.assertFalse(hermosillo.is_instant(datetime.datetime(2026, 1, 1)))
        self.assertFalse(hermosillo.is_instant(datetime.date(2026, 1, 1)))
        self.assertFalse(hermosillo.is_instant("2026-01-01T00:00:00Z"))

    def test_lectura_de_un_timestamp(self):
        for text, expected in (
            ("2026-01-31 14:30:00", utc(2026, 1, 31, 21, 30)),                  # sin zona = Hermosillo
            ("2026-01-31T14:30:00", utc(2026, 1, 31, 21, 30)),
            ("2026-01-31 14:30", utc(2026, 1, 31, 21, 30)),
            ("2026-01-31", utc(2026, 1, 31, 7, 0)),                              # fecha sola: medianoche de Hermosillo
            ("2026-01-31T21:30:00Z", utc(2026, 1, 31, 21, 30)),                  # con Z se respeta
            ("2026-01-31 21:30:00+00:00", utc(2026, 1, 31, 21, 30)),
            ("2026-01-31 14:30:00-07:00", utc(2026, 1, 31, 21, 30)),
            ("2026-01-31 16:30:00-05:00", utc(2026, 1, 31, 21, 30)),             # otro desfase explicito
            ("2026-01-31 14:30:00.123456", utc(2026, 1, 31, 21, 30, 0, micro=123456)),
        ):
            with self.subTest(text=text):
                self.assertEqual(hermosillo.read_timestamp(text), expected)
                self.assertEqual(hermosillo.read_timestamp(text).utcoffset(), datetime.timedelta(0))

    def test_texto_invalido_lanza_error(self):
        for text in ("", "ayer", "2026-13-01 10:00:00", "31/01/2026 10:00"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                hermosillo.read_timestamp(text)

    def test_el_sql_y_python_dan_el_mismo_dia(self):
        """`DATE(TIMESTAMP_SUB(col, INTERVAL 7 HOUR))` (UTC menos siete horas) es el dia de Hermosillo."""

        for moment in INSTANTS:
            with self.subTest(moment=moment):
                shifted = (moment - datetime.timedelta(hours=7)).date()
                self.assertEqual(shifted, hermosillo.local_day(moment))
                self.assertEqual(cell_key(moment, "TIMESTAMP"), shifted.isoformat())


class Import(unittest.TestCase):
    def test_timestamp_sin_zona_es_hermosillo_y_con_zona_se_respeta(self):
        for text, sent in (
            ("2024-01-01 10:00:00", "2024-01-01 17:00:00+00:00"),
            ("2024-01-01T03:00:00-07:00", "2024-01-01 10:00:00+00:00"),
            ("2024-01-01T10:00:00Z", "2024-01-01 10:00:00+00:00"),
            ("2024-01-01", "2024-01-01 07:00:00+00:00"),
            ("2024-01-01 10:00", "2024-01-01 17:00:00+00:00"),
        ):
            with self.subTest(text=text):
                self.assertEqual(imp.parse_value_strict(text, "TIMESTAMP"), (sent, "TIMESTAMP"))
                self.assertEqual(imp.cast_value(text, "TIMESTAMP"), (sent, "TIMESTAMP"))

    def test_date_y_datetime_no_cambian(self):
        self.assertEqual(imp.parse_value_strict("2024-01-01 10:00", "DATETIME"), ("2024-01-01T10:00:00", "DATETIME"))
        self.assertEqual(imp.parse_value_strict("2024-01-01 23:30:00", "DATE"), ("2024-01-01", "DATE"))
        self.assertEqual(imp.cast_value("2024-01-01 10:00:00", "DATETIME"), ("2024-01-01 10:00:00", "DATETIME"))
        self.assertEqual(imp.cast_value("2024-01-01", "DATE"), ("2024-01-01", "DATE"))
        with self.assertRaises(ValueError):
            imp.parse_value_strict("2024-01-01 10:00:00-07:00", "DATETIME")

    def test_un_valor_ilegible_se_comporta_como_antes(self):
        with self.assertRaises(ValueError):
            imp.parse_value_strict("ayer", "TIMESTAMP")

        self.assertEqual(imp.cast_value("ayer", "TIMESTAMP"), ("ayer", "TIMESTAMP"))
        self.assertEqual(imp.cast_value(None, "TIMESTAMP"), (None, "TIMESTAMP"))

    def test_la_clave_de_un_timestamp_importado_coincide_con_la_guardada(self):
        """Si el archivo trae la hora de Hermosillo de un instante ya guardado, la importacion lo reconoce (no lo duplica)."""

        stored = utc(2026, 1, 31, 21, 30)

        for text in ("2026-01-31 14:30:00", "2026-01-31T21:30:00Z", "2026-01-31 14:30:00-07:00"):
            with self.subTest(text=text):
                sent = imp.parse_value_strict(text, "TIMESTAMP")[0]
                self.assertEqual(imp.key_part(sent, "TIMESTAMP"), imp.key_part(stored, "TIMESTAMP"))
                self.assertEqual(imp.exact_part(sent, "TIMESTAMP"), imp.exact_part(stored, "TIMESTAMP"))

    def test_la_plantilla_indica_la_zona(self):
        self.assertIn("Hermosillo", imp.TEMPLATE_HINTS["TIMESTAMP"][1])
        self.assertNotIn("Hermosillo", imp.TEMPLATE_HINTS["DATETIME"][1])


FIELDS = [
    {"nombre_campo": "NOMBRE", "tipo": "STRING"},
    {"nombre_campo": "VISTO", "tipo": "TIMESTAMP"},
    {"nombre_campo": "CITA", "tipo": "DATETIME"},
    {"nombre_campo": "ALTA", "tipo": "DATE"},
]


def record(moment):
    return {"NOMBRE": "Ana", "VISTO": moment, "CITA": datetime.datetime(2026, 1, 31, 14, 30), "ALTA": datetime.date(2026, 1, 31)}


class Export(unittest.TestCase):
    def test_csv_escribe_el_instante_en_hora_de_hermosillo_y_deja_lo_civil(self):
        text = catalog_export_service.build_csv(FIELDS, [record(utc(2026, 1, 31, 21, 30))]).decode("utf-8-sig")

        self.assertEqual(text.splitlines()[1], "Ana,2026-01-31 14:30:00-07:00,2026-01-31 14:30:00,2026-01-31")

    def test_xlsx_escribe_la_hora_de_hermosillo_sin_zona_y_deja_lo_civil(self):
        sheet = openpyxl.load_workbook(io.BytesIO(catalog_export_service.build_xlsx(FIELDS, [record(utc(2026, 1, 31, 21, 30))]))).active
        row = [cell.value for cell in sheet[2]]

        self.assertEqual(row[1], datetime.datetime(2026, 1, 31, 14, 30))
        self.assertEqual(row[2], datetime.datetime(2026, 1, 31, 14, 30))
        self.assertEqual(row[3], datetime.datetime(2026, 1, 31))

    def test_xlsx_con_fraccion_de_segundo_va_como_texto_exacto(self):
        """Excel solo guarda milisegundos: con microsegundos el valor se escribe como texto con desfase para no perder el instante."""

        sheet = openpyxl.load_workbook(io.BytesIO(catalog_export_service.build_xlsx(FIELDS, [record(utc(2026, 1, 31, 21, 30, 0, micro=123456))]))).active

        self.assertEqual(sheet.cell(2, 2).value, "2026-01-31 14:30:00.123456-07:00")

    def test_valores_vacios_siguen_vacios(self):
        text = catalog_export_service.build_csv(FIELDS, [{"NOMBRE": "Ana", "VISTO": None}]).decode("utf-8-sig")

        self.assertEqual(text.splitlines()[1], "Ana,,,")

    def test_clave_de_celda(self):
        self.assertEqual(cell_key(utc(2026, 2, 1, 5, 0), "TIMESTAMP"), "2026-01-31")              # 22:00 del 31 en Hermosillo
        self.assertEqual(cell_key(utc(2026, 2, 1, 7, 0), "TIMESTAMP"), "2026-02-01")
        self.assertEqual(cell_key(datetime.datetime(2026, 2, 1, 5, 0), "DATETIME"), "2026-02-01")   # civil: sin conversion
        self.assertEqual(cell_key(datetime.date(2026, 2, 1), "DATE"), "2026-02-01")


class RoundTrip(unittest.TestCase):
    """Exportar y volver a importar conserva EXACTAMENTE el instante (sin conversion doble)."""

    def reimport(self, name: str, content: bytes, moment):
        headers, rows = imp.parse_file(name, content)
        self.assertEqual(headers, ["NOMBRE", "VISTO", "CITA", "ALTA"])
        cells = [imp.cell_to_text(value) for value in rows[0]]
        self.assertEqual(cells[0], "Ana")

        # El camino real de la importacion resuelve primero la zona de origen (MOT-03, archivos historicos).
        sent = imp.parse_value_strict(imp.cell_to_text(timestamp_source.localize(rows, {1: "VISTO"}, name, content)[0][0][1]), "TIMESTAMP")[0]

        # Lo civil tampoco cambia.
        self.assertEqual(imp.parse_value_strict(cells[2], "DATETIME")[0], "2026-01-31T14:30:00")
        self.assertEqual(imp.parse_value_strict(cells[3], "DATE")[0], "2026-01-31")

        return datetime.datetime.fromisoformat(sent)

    def test_csv(self):
        for moment in INSTANTS:
            with self.subTest(moment=moment):
                content = catalog_export_service.build_csv(FIELDS, [record(moment)])
                self.assertEqual(self.reimport("a.csv", content, moment), moment)

    def test_xlsx(self):
        for moment in INSTANTS:
            with self.subTest(moment=moment):
                content = catalog_export_service.build_xlsx(FIELDS, [record(moment)])
                self.assertEqual(self.reimport("a.xlsx", content, moment), moment)

    def test_doble_viaje_no_acumula_desfase(self):
        moment = utc(2026, 1, 31, 21, 30)
        first = catalog_export_service.build_csv(FIELDS, [record(moment)])
        again = self.reimport("a.csv", first, moment)
        second = catalog_export_service.build_csv(FIELDS, [record(again)])

        self.assertEqual(first, second)


class Filters(unittest.TestCase):
    TS = [{"nombre_campo": "VISTO", "tipo": "TIMESTAMP"}, {"nombre_campo": "CITA", "tipo": "DATETIME"}, {"nombre_campo": "ALTA", "tipo": "DATE"}]

    def sql(self, search=None, filters=None):
        return build_condition(self.TS, search, filters).sql

    def test_rango_por_dia_de_hermosillo_solo_en_timestamp(self):
        sql = self.sql(filters=[{"field": "VISTO", "from": "2026-01-01", "to": "2026-01-31"}])

        self.assertIn("DATE(TIMESTAMP_SUB(`VISTO`, INTERVAL 7 HOUR)) >=", sql)
        self.assertIn("DATE(TIMESTAMP_SUB(`VISTO`, INTERVAL 7 HOUR)) <=", sql)
        self.assertNotIn("CAST(`VISTO` AS DATE)", sql)

    def test_datetime_y_date_no_se_convierten(self):
        sql = self.sql(filters=[{"field": "CITA", "from": "2026-01-01"}, {"field": "ALTA", "to": "2026-01-31"}])

        self.assertIn("CAST(`CITA` AS DATE) >=", sql)
        self.assertIn("CAST(`ALTA` AS DATE) <=", sql)
        self.assertNotIn("TIMESTAMP_SUB", sql)

    def test_lista_de_valores_usa_el_dia_de_hermosillo(self):
        sql = self.sql(filters=[{"field": "VISTO", "values": ["2026-01-31"]}])

        self.assertIn("IFNULL(CAST(DATE(TIMESTAMP_SUB(`VISTO`, INTERVAL 7 HOUR)) AS STRING), '') IN UNNEST(", sql)
        self.assertEqual(key_expression("`C`", "DATETIME"), "IFNULL(CAST(CAST(`C` AS DATE) AS STRING), '')")
        self.assertEqual(key_expression("`C`", "DATE"), "IFNULL(CAST(CAST(`C` AS DATE) AS STRING), '')")

    def test_busqueda_ve_el_texto_que_se_muestra(self):
        sql = self.sql(search="14:30")

        self.assertIn("LOWER(FORMAT_TIMESTAMP('%F %T', TIMESTAMP_SUB(`VISTO`, INTERVAL 7 HOUR)))", sql)
        self.assertIn("LOWER(CAST(`CITA` AS STRING))", sql)
        self.assertIn("LOWER(CAST(`ALTA` AS STRING))", sql)

    def test_busqueda_en_la_presentacion_de_una_referencia(self):
        fields = [{"nombre_campo": "REF", "tipo": "STRING", "_presentacion": {"columna": "_ref_REF_presentacion", "tipo": "TIMESTAMP"}}]
        sql = build_condition(fields, "x", None).sql

        self.assertIn("FORMAT_TIMESTAMP('%F %T', TIMESTAMP_SUB(`_ref_REF_presentacion`, INTERVAL 7 HOUR))", sql)
        self.assertIn("LOWER(CAST(`REF` AS STRING))", sql)


if __name__ == "__main__":
    unittest.main()

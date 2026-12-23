"""Etapa 3: una fecha y hora sin segundos se completa con 00 antes de escribir (antes: 500 de BigQuery). Sin BigQuery real."""

import datetime
import unittest

from fastapi import HTTPException

import dataset_stub  # noqa: F401 - entorno sintetico
from app.services.field_limits import civil_message, prepare_field_value, zone_message

TS = {"nombre_campo": "MOMENTO", "tipo": "TIMESTAMP"}
DT = {"nombre_campo": "CITA", "tipo": "DATETIME"}


class SecondsOmitted(unittest.TestCase):
    def rejected(self, field, value, message):
        with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
            prepare_field_value(field, value)

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.detail, message)

    def test_timestamp_con_zona_completa_segundos_y_conserva_el_instante(self):
        for value, expected in (("2026-01-31T14:30Z", "2026-01-31T14:30:00Z"), ("2026-01-31 14:30-07:00", "2026-01-31 14:30:00-07:00"),
                                ("2026-01-31T14:30+05:45", "2026-01-31T14:30:00+05:45")):
            with self.subTest(value=value):
                self.assertEqual(prepare_field_value(TS, value), expected)

    def test_timestamp_sin_zona_o_invalido_sigue_en_400(self):
        for value in ("2026-01-31T14:30", "2026-01-31 14:30", "2026-01-31T24:00Z", "2026-02-30T14:30Z", "2026-01-31T14:30+15:00", "2026-01-31T14Z"):
            self.rejected(TS, value, zone_message("MOMENTO"))

    def test_datetime_sin_segundos_se_completa_sin_zona(self):
        self.assertEqual(prepare_field_value(DT, "2026-01-31T14:30"), "2026-01-31T14:30:00")
        self.assertEqual(prepare_field_value(DT, "2026-01-31 14:30"), "2026-01-31 14:30:00")

    def test_datetime_valido_no_se_toca(self):
        for value in ("2026-01-31T14:30:00", "2026-01-31 14:30:00.123456", "2026-1-5 4:5:6", "2026-01-31", None, datetime.datetime(2026, 1, 31, 14, 30)):
            with self.subTest(value=value):
                self.assertEqual(prepare_field_value(DT, value), value)

    def test_datetime_invalido_o_con_zona_da_400(self):
        for value in ("2026-01-31T14:30Z", "2026-01-31T14:30:00-07:00", "2026-02-30 10:00", "2026-01-31T24:00", "31/01/2026 14:30", "", 1700000000,
                      datetime.datetime(2026, 1, 31, tzinfo=datetime.timezone.utc)):
            self.rejected(DT, value, civil_message("CITA"))

    def test_otros_tipos_no_cambian(self):
        for kind, value in (("STRING", "2026-01-31T14:30"), ("DATE", "2026-01-31")):
            with self.subTest(kind=kind):
                self.assertEqual(prepare_field_value({"nombre_campo": "F", "tipo": kind}, value), value)


if __name__ == "__main__":
    unittest.main()

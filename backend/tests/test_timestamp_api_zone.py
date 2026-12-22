"""Cierre etapa 3: por la API, un TIMESTAMP exige zona. DATE y DATETIME no cambian. Sin BigQuery real."""

import datetime
import unittest
from unittest import mock

from fastapi import HTTPException

import dataset_stub  # noqa: F401 - entorno sintetico
from app.services import field_limits
from app.services.field_limits import validate_field_value

TS = {"nombre_campo": "MOMENTO", "tipo": "TIMESTAMP"}
CON_ZONA = ["2026-01-31T14:30:00Z", "2026-01-31 14:30:00-07:00", "2026-01-31T14:30:00.123456+05:45", "2026-01-31T14:30:00+14:00", "2026-01-31T14:30:00-12:00",
            "0001-01-02T00:00:00Z", "9999-12-31T23:59:59Z", datetime.datetime(2026, 1, 31, tzinfo=datetime.timezone.utc)]
SIN_ZONA = ["2026-01-31T14:30:00", "2026-01-31 14:30:00", "2026-01-31", "2026-01-31T14:30Z", "2026-01-31T14:30:00 America/Hermosillo", "2026-01-31T14:30:00+15:00",
            "2026-01-31T14:30:00-07", "2026-02-30T14:30:00Z", "2026-01-31T14:30:00z", "9999-12-31T23:59:59-07:00", "", "  ", 1700000000,
            "2026-01-31T14:30:00+14:30", "2026-01-31T14:30:00-14:59", "2026-01-31T24:00:00Z",
            datetime.datetime(2026, 1, 31)]


class TimestampZone(unittest.TestCase):
    def test_con_zona_se_acepta_y_el_valor_no_se_toca(self):
        for value in CON_ZONA:
            with self.subTest(value=value):
                self.assertIsNone(validate_field_value(TS, value))

    def test_sin_zona_o_invalido_da_400_sin_repetir_el_valor(self):
        for value in SIN_ZONA:
            with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
                validate_field_value(TS, value)

            self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(caught.exception.detail, field_limits.zone_message("MOMENTO"))

    def test_nulo_se_acepta(self):
        self.assertIsNone(validate_field_value(TS, None))

    def test_date_y_datetime_no_exigen_zona(self):
        for kind, value in (("DATE", "2026-01-31"), ("DATETIME", "2026-01-31T14:30:00"), ("datetime", "2026-01-31 14:30")):
            with self.subTest(kind=kind):
                self.assertIsNone(validate_field_value({"nombre_campo": "F", "tipo": kind}, value))


if __name__ == "__main__":
    unittest.main()

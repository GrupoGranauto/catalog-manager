"""Compuerta de captura del listado: solo se ofrece el alta donde la tabla existe y es del catalogo (lecturas simuladas)."""

import unittest
from unittest import mock

from fastapi import HTTPException

from app.services.catalog_service import catalog_service


class CaptureReadiness(unittest.TestCase):
    def test_solo_entran_los_catalogos_cuya_tabla_pasa_la_compuerta(self):
        def gate(catalog):
            failure = {"sin-tabla": HTTPException(404), "ajena": HTTPException(409), "sin-red": ConnectionError()}.get(catalog["catalogo_id"])

            if failure:
                raise failure

        rows = [{"catalogo_id": name} for name in ("lista", "sin-tabla", "ajena", "sin-red")]

        with mock.patch.object(catalog_service, "assert_managed_table", gate), self.assertLogs("app.services.catalog_service", "WARNING"):
            self.assertEqual(catalog_service.catalogs_ready_for_capture(rows), {"lista"})


if __name__ == "__main__":
    unittest.main()

"""PERF-5: el XLSX de exportacion se arma en modo de solo escritura sin perder la proteccion contra formulas.

    python -m unittest discover -s tests -v
"""

import datetime
import decimal
import io
import tracemalloc
import os
import threading
import unittest
from unittest import mock

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook

from app.services.catalog_export_service import catalog_export_service

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.routes import catalogs as catalogs_routes

FIELDS = [
    {"nombre_campo": "NOMBRE", "encabezado": "Nombre"},
    {"nombre_campo": "MONTO"},
    {"nombre_campo": "ALTA"},
    {"nombre_campo": "DIA"},
    {"nombre_campo": "ACTIVO"},
    {"nombre_campo": "VACIO"},
]


def read(content: bytes):
    sheet = load_workbook(io.BytesIO(content))["Registros"]

    return [[cell for cell in row] for row in sheet.iter_rows()]


def normal_mode_xlsx(fields, records) -> bytes:
    """El armado anterior (modo normal), solo para comparar la memoria."""

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Registros"
    sheet.append([f.get("encabezado") or f["nombre_campo"] for f in fields])

    for record in records:
        sheet.append([record.get(f["nombre_campo"]) for f in fields])

    buffer = io.BytesIO()
    workbook.save(buffer)

    return buffer.getvalue()


class XlsxContent(unittest.TestCase):
    def test_encabezados_y_tipos_de_valor(self):
        alta = datetime.datetime(2026, 12, 18, 10, 30, tzinfo=datetime.timezone.utc)
        records = [{"NOMBRE": "Ana", "MONTO": decimal.Decimal("12.50"), "ALTA": alta, "DIA": datetime.date(2026, 1, 2), "ACTIVO": True, "VACIO": None}]

        header, row = read(catalog_export_service.build_xlsx(FIELDS, records))

        self.assertEqual([c.value for c in header], ["Nombre", "MONTO", "ALTA", "DIA", "ACTIVO", "VACIO"])
        self.assertEqual(row[0].value, "Ana")
        self.assertEqual(row[1].value, 12.5)
        self.assertEqual(row[2].value, datetime.datetime(2026, 12, 18, 3, 30))        # MOT-03: un instante (TIMESTAMP) se escribe en hora de Hermosillo (UTC-7); antes salia en UTC (10:30)
        self.assertEqual(row[3].value.date(), datetime.date(2026, 1, 2))
        self.assertIs(row[4].value, True)
        self.assertIsNone(row[5].value)

    def test_los_textos_que_parecen_formula_quedan_como_texto(self):
        texts = ["=1+1", "+SUMA(A1)", "@cmd", "=HYPERLINK(\"http://x\")"]
        records = [{"NOMBRE": text} for text in texts]

        rows = read(catalog_export_service.build_xlsx(FIELDS[:1], records))[1:]

        for text, (cell,) in zip(texts, rows):
            self.assertEqual(cell.value, text)
            self.assertEqual(cell.data_type, "s", text)

    def test_sin_registros_solo_lleva_encabezados(self):
        rows = read(catalog_export_service.build_xlsx(FIELDS, []))

        self.assertEqual(len(rows), 1)

    def test_usa_menos_memoria_que_el_modo_normal(self):
        records = [{f["nombre_campo"]: f"valor {index}" for f in FIELDS} for index in range(5_000)]

        def peak(build):
            tracemalloc.start()
            try:
                build(FIELDS, records)
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        before = peak(normal_mode_xlsx)
        after = peak(catalog_export_service.build_xlsx)

        self.assertLess(after, before / 2, f"modo normal {before} B, solo escritura {after} B")



class ExportSlots(unittest.TestCase):
    def test_como_maximo_tres_exportaciones_a_la_vez(self):
        self.assertEqual(catalogs_routes.MAX_CONCURRENT_EXPORTS, 3)

    def test_sin_lugar_responde_503_con_retry_after_y_libera_al_terminar(self):
        release = threading.Event()
        started = threading.Barrier(catalogs_routes.MAX_CONCURRENT_EXPORTS + 1)

        def busy():
            with catalogs_routes.export_slot():
                started.wait()
                release.wait(5)

        workers = [threading.Thread(target=busy) for _ in range(catalogs_routes.MAX_CONCURRENT_EXPORTS)]
        for worker in workers:
            worker.start()
        started.wait()

        try:
            with mock.patch.object(catalogs_routes, "EXPORT_WAIT_SECONDS", 0.05):
                with self.assertRaises(HTTPException) as caught:
                    with catalogs_routes.export_slot():
                        pass
        finally:
            release.set()
            for worker in workers:
                worker.join()

        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.detail, catalogs_routes.MSG_EXPORT_BUSY)
        self.assertIn("Retry-After", caught.exception.headers)

        with catalogs_routes.export_slot():
            pass

    def test_un_error_dentro_de_la_exportacion_libera_el_lugar(self):
        for _ in range(catalogs_routes.MAX_CONCURRENT_EXPORTS + 1):
            with self.assertRaises(RuntimeError):
                with catalogs_routes.export_slot():
                    raise RuntimeError("fallo")

        with mock.patch.object(catalogs_routes, "EXPORT_WAIT_SECONDS", 0.05):
            with catalogs_routes.export_slot():
                pass

    def test_la_ruta_de_exportacion_usa_el_semaforo(self):
        import inspect

        source = inspect.getsource(catalogs_routes.export_catalog_records)

        self.assertLess(source.find("with export_slot():"), source.find("catalog_service.export_records("))
        self.assertLess(source.find("with export_slot():"), source.find("build_xlsx("))


if __name__ == "__main__":
    unittest.main()

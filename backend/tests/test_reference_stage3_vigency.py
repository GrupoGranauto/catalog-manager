"""CAT-LOOKUP etapa 3 (CL-04 corregido y region): vigencia por fecha de negocio de Hermosillo. SIMULADO y SQLite (no es BigQuery); sin red; datos sinteticos."""

import sqlite3
import unittest
from datetime import timedelta
from unittest import mock

from google.api_core.exceptions import NotFound

from reference_stage2_world import DATASET, PROJECT, StageTwoBase, business_today, cid, fid

from app.config import settings
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service

TODAY = "2026-12-08"
YESTERDAY, TOMORROW = "2026-12-07", "2026-12-09"


def matches(predicate: str, start, end) -> bool:
    """Ejecuta el predicado generado en SQLite con la fecha de negocio fija."""

    db = sqlite3.connect(":memory:")

    try:
        db.execute("CREATE TABLE o (_vigencia_desde TEXT, _vigencia_hasta TEXT)")
        db.execute("INSERT INTO o VALUES (?, ?)", (start, end))

        return db.execute(f"SELECT COUNT(*) FROM o WHERE {predicate.replace(rg.TODAY, repr(TODAY))}").fetchone()[0] == 1
    finally:
        db.close()


def historic() -> rg.Origin:
    return rg.Origin(cid(1), "p.d.t", "campo", "`clave`", "STRING", True, False)


class BusinessDate(unittest.TestCase):
    CASES = (
        # (desde, hasta, en vigor, no cerrada)
        (YESTERDAY, None, True, True),
        (TODAY, None, True, True),                    # inicia hoy
        (TOMORROW, None, False, True),                # programada: ocupa cupo pero no es referenciable
        (YESTERDAY, TOMORROW, True, True),            # cierra manana
        (YESTERDAY, TODAY, False, False),             # `hasta` es exclusivo
        ("2026-01-01", YESTERDAY, False, False),
    )

    def test_en_vigor_y_no_cerrada(self):
        for start, end, active, still_open in self.CASES:
            with self.subTest(start=start, end=end):
                self.assertEqual(matches(historic().active("o"), start, end), active)
                self.assertEqual(matches(historic().not_closed("o"), start, end), still_open)

    def test_usa_la_fecha_de_negocio_y_nunca_la_utc(self):
        for predicate in (historic().active("o"), historic().not_closed("o")):
            self.assertIn("CURRENT_DATE('America/Hermosillo')", predicate)
            self.assertNotIn("CURRENT_DATE()", predicate)

    def test_en_un_normal_cupo_y_vigencia_son_lo_mismo(self):
        normal = rg.Origin(cid(1), "p.d.t", "campo", "`clave`", "STRING", False, True)

        self.assertEqual(normal.not_closed("o"), normal.active("o"))


class HistoricOriginWrites(StageTwoBase):
    """Escritura del destino contra un origen Historico (simulado)."""

    switch = True

    def setUp(self):
        super().setUp()
        self.w.catalog(1, historic=True, key="clave", extra=[("nombre", "STRING")], protected=True)
        self.w.catalog(2, extra=[("descripcion", "STRING")], protected=True)
        self.w.reference(cid(2), cid(1), "marca", presentation=fid(102))
        today = business_today()
        self.w.add(cid(1), "vigente", clave="A", nombre="Alfa", _vigencia_desde=today)
        self.w.add(cid(1), "futura", clave="B", nombre="Beta", _vigencia_desde=today + timedelta(days=1))
        self.w.add(cid(1), "por-cerrar", clave="C", nombre="Gamma", _vigencia_desde=today - timedelta(days=9), _vigencia_hasta=today + timedelta(days=1))
        self.w.add(cid(1), "cerrada", clave="E", nombre="Epsilon", _vigencia_desde=today - timedelta(days=9), _vigencia_hasta=today)

    def write(self, value):
        return catalog_service.create_record(cid(2), {"marca": value, "descripcion": "x"}, "u-1")

    def test_acepta_las_llaves_en_vigor_hoy(self):
        self.write("A")
        self.write("C")

        self.assertEqual(len(self.w.rows(cid(2))), 2)

    def test_rechaza_la_programada_y_la_cerrada_hoy(self):
        for value in ("B", "E"):
            with self.subTest(value):
                self.assertRejected(rk.REFERENCE_KEY_INACTIVE, lambda: self.write(value))

        self.assertEqual(self.w.rows(cid(2)), [])


class Region(StageTwoBase):
    switch = True

    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")], dataset_bigquery="ds_origen")
        self.w.catalog(2)
        patcher = mock.patch.object(rg, "_dataset_allowed", lambda destination, origin, entries=None: True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def prepare(self):
        contract = {"v": 1, "catalogo_id": cid(1), "campo_llave_id": fid(101), "campo_presentacion_id": fid(102)}

        return rg.prepare_reference_field(dict(self.w.catalogs[cid(2)]), contract, None, calculated=False)

    def test_misma_region(self):
        self.assertEqual(self.prepare()[2], "STRING")

    def test_otra_region_se_rechaza(self):
        self.w.dataset_locations[f"{PROJECT}.ds_origen"] = "us-west1"

        self.assertEqual(self.assertRejected(rk.REFERENCE_FIELD_INVALID, self.prepare).detail["reason"], "other_region")

    def test_region_ilegible_no_continua(self):
        self.w.dataset_locations[f"{PROJECT}.{DATASET}"] = NotFound("dataset")

        self.assertRejected(rk.REFERENCE_STATE_UNAVAILABLE, self.prepare)

    def test_presentacion_sin_columna_fisica_se_rechaza(self):
        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()), mock.patch.object(catalog_service, "_physical_types", lambda table: {"CLAVE": "STRING"}):
            self.assertEqual(self.assertRejected(rk.REFERENCE_FIELD_INVALID, self.prepare).detail["reason"], "presentation_pending")


if __name__ == "__main__":
    unittest.main()

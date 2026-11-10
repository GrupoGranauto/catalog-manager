"""Tabla de control de estructura de campos (scripts/migrate_field_structure_control.py): creacion idempotente + backfill. Sin red.

    python -m unittest discover -s tests -p "test_field_structure_control_migration.py" -v
"""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_field_structure_control.py"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_field_structure_control", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()


class Targets(unittest.TestCase):
    def test_development_resuelve_el_dataset_dev(self):
        self.assertEqual(mig.resolve_dataset("development"), "catalog_manager_dev")

    def test_sin_entorno_o_con_entorno_desconocido_se_niega(self):
        for environment in (None, "staging", ""):
            with self.subTest(environment=environment), self.assertRaises(SystemExit):
                mig.resolve_dataset(environment)

    def test_produccion_exige_la_bandera_explicita(self):
        with self.assertRaises(SystemExit):
            mig.resolve_dataset("production")

        self.assertEqual(mig.resolve_dataset("production", allow_production=True), "catalog_manager")


class Plan(unittest.TestCase):
    def test_tabla_nueva_se_crea_y_se_rellena(self):
        statements = mig.plan("catalog_manager_dev", table_exists=False, missing=0)

        self.assertEqual(len(statements), 2)
        self.assertTrue(statements[0].startswith("CREATE TABLE IF NOT EXISTS `base-maestra-gn.catalog_manager_dev.catalog_field_structure_control`"))
        self.assertIn("catalogo_id STRING NOT NULL, version INT64 NOT NULL, updated_at TIMESTAMP NOT NULL", statements[0])
        self.assertTrue(statements[1].startswith("INSERT INTO"))

    def test_el_backfill_solo_inserta_las_filas_que_faltan(self):
        statements = mig.plan("catalog_manager_dev", table_exists=True, missing=3)

        self.assertEqual(len(statements), 1)
        self.assertIn("WHERE NOT EXISTS (SELECT 1 FROM `base-maestra-gn.catalog_manager_dev.catalog_field_structure_control` x WHERE x.catalogo_id = c.catalogo_id)", statements[0])
        self.assertIn("SELECT c.catalogo_id, 0, CURRENT_TIMESTAMP()", statements[0])

    def test_idempotente_sin_tabla_pendiente_no_hay_nada_que_hacer(self):
        self.assertEqual(mig.plan("catalog_manager_dev", table_exists=True, missing=0), [])

    def test_nunca_toca_campos_ni_borra(self):
        for statements in (mig.plan("d", False, 0), mig.plan("d", True, 5)):
            for statement in statements:
                self.assertNotIn("catalogos_campos", statement)
                self.assertNotIn("DELETE", statement.upper())
                self.assertNotIn("DROP", statement.upper())
                self.assertNotRegex(statement.upper(), r"UPDATE")


if __name__ == "__main__":
    unittest.main()

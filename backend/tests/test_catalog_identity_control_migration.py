"""Tabla de control de identidad de catalogos (scripts/migrate_catalog_identity_control.py): creacion idempotente + fila unica. Sin red.

    python -m unittest discover -s tests -p "test_catalog_identity_control_migration.py" -v
"""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_catalog_identity_control.py"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_catalog_identity_control", SCRIPT)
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
    def test_tabla_nueva_se_crea_y_se_siembra_su_unica_fila(self):
        statements = mig.plan("catalog_manager_dev", table_exists=False, rows=0)

        self.assertEqual(len(statements), 2)
        self.assertTrue(statements[0].startswith("CREATE TABLE IF NOT EXISTS `base-maestra-gn.catalog_manager_dev.catalog_identity_control`"))
        self.assertIn("scope STRING NOT NULL, version INT64 NOT NULL, updated_at TIMESTAMP NOT NULL", statements[0])
        self.assertIn("SELECT 'catalogs', 0, CURRENT_TIMESTAMP() FROM (SELECT 1) WHERE NOT EXISTS", statements[1])

    def test_tabla_existente_sin_fila_solo_siembra(self):
        statements = mig.plan("catalog_manager_dev", table_exists=True, rows=0)

        self.assertEqual(len(statements), 1)
        self.assertTrue(statements[0].startswith("INSERT INTO"))

    def test_idempotente_con_la_fila_presente_no_hay_nada_que_hacer(self):
        self.assertEqual(mig.plan("catalog_manager_dev", table_exists=True, rows=1), [])

    def test_nunca_toca_catalogos_ni_borra(self):
        for statements in (mig.plan("d", False, 0), mig.plan("d", True, 0)):
            for statement in statements:
                self.assertNotIn("catalogos`", statement)
                self.assertNotIn("DELETE", statement.upper())
                self.assertNotIn("DROP", statement.upper())
                self.assertNotRegex(statement.upper(), r"\bUPDATE\b")

    def test_la_fila_del_script_es_la_que_usa_el_servicio(self):
        from app.services import catalog_identity

        self.assertEqual(mig.CONTROL, catalog_identity.IDENTITY_CONTROL_TABLE)
        self.assertEqual(mig.SCOPE, catalog_identity.IDENTITY_SCOPE)


if __name__ == "__main__":
    unittest.main()

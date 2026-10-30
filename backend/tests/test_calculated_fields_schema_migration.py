"""Migracion aditiva de campos calculados (scripts/migrate_calculated_fields_schema.py): `catalogos_campos.calculo` JSON NULLABLE. Sin red: cliente de BigQuery simulado.

    python -m unittest discover -s tests -p "test_calculated_fields_schema_migration.py" -v
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_calculated_fields_schema.py"

DEV_TABLE = "base-maestra-gn.catalog_manager_dev.catalogos_campos"
BASE_COLUMNS = {"campo_id": "STRING", "catalogo_id": "STRING", "nombre_campo": "STRING", "etiqueta": "STRING", "tipo": "STRING", "obligatorio": "BOOLEAN",
                "orden": "INTEGER", "activo": "BOOLEAN", "fecha_creacion": "TIMESTAMP", "fecha_actualizacion": "TIMESTAMP"}


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_calculated_fields_schema", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()


class FakeClient:
    def __init__(self, columns):
        self.columns = dict(columns)
        self.executed = []

    def get_table(self, name):
        return SimpleNamespace(schema=[SimpleNamespace(name=k, field_type=v) for k, v in self.columns.items()])

    def query(self, sql):
        self.executed.append(sql)
        match = re.match(r"ALTER TABLE `([^`]+)` ADD COLUMN IF NOT EXISTS (\w+) (\w+)", sql)

        if match:
            self.columns.setdefault(match.group(2), match.group(3))

        return SimpleNamespace(result=lambda: [])


class Plan(unittest.TestCase):
    def test_agrega_calculo_json_a_la_tabla_del_entorno(self):
        self.assertEqual(
            mig.plan(DEV_TABLE, BASE_COLUMNS),
            [f"ALTER TABLE `{DEV_TABLE}` ADD COLUMN IF NOT EXISTS calculo JSON"],
        )

    def test_es_idempotente(self):
        self.assertEqual(mig.plan(DEV_TABLE, {**BASE_COLUMNS, "calculo": "JSON"}), [])

    def test_se_detiene_si_la_columna_existe_con_otro_tipo(self):
        with self.assertRaises(SystemExit):
            mig.plan(DEV_TABLE, {**BASE_COLUMNS, "calculo": "STRING"})

    def test_solo_es_aditiva(self):
        statements = " ".join(mig.plan(DEV_TABLE, BASE_COLUMNS)).upper()

        for forbidden in ("DROP", "DELETE", "TRUNCATE", "CREATE OR REPLACE", "UPDATE ", "INSERT", "NOT NULL", "RENAME", "ALTER COLUMN"):
            self.assertNotIn(forbidden, statements)

        self.assertIn("ADD COLUMN IF NOT EXISTS", statements)

    def test_la_fuente_solo_contiene_el_alter_aditivo(self):
        source = SCRIPT.read_text(encoding="utf-8")
        sql_lines = [line for line in source.splitlines() if "ALTER TABLE" in line and "f\"" in line]

        self.assertEqual(len(sql_lines), 1)
        self.assertNotRegex(source, r"(?i)\bDROP\s+(TABLE|COLUMN)|TRUNCATE|DELETE\s+FROM|CREATE\s+OR\s+REPLACE")


class Target(unittest.TestCase):
    def test_development_apunta_al_dataset_dev(self):
        self.assertEqual(mig.resolve_target("development"), DEV_TABLE)
        self.assertIn("catalog_manager_dev", mig.TARGETS["development"])

    def test_nunca_apunta_al_dataset_de_produccion(self):
        for table in mig.TARGETS.values():
            self.assertNotRegex(table, r"\.catalog_manager\.")

    def test_sin_entorno_produccion_o_desconocido_se_niega(self):
        for environment in (None, "production", "prod", "staging", "test", ""):
            with self.assertRaises(SystemExit, msg=repr(environment)):
                mig.resolve_target(environment)


class Account(unittest.TestCase):
    def test_solo_bdccenter(self):
        run = mock.Mock(return_value=SimpleNamespace(stdout="gduran@grupogranauto.mx\n", returncode=0))

        with self.assertRaises(SystemExit):
            mig.token(run=run, which=lambda name: "gcloud")

    def test_cuenta_correcta_devuelve_el_token(self):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(stdout="bdccenter@grupogranauto.mx\n" if "get-value" in args else "tok\n", returncode=0)

        self.assertEqual(mig.token(run=run, which=lambda name: "gcloud"), "tok")
        self.assertIn("--account=bdccenter@grupogranauto.mx", calls[1])


class Main(unittest.TestCase):
    def run_main(self, argv, columns):
        client = FakeClient(columns)

        with mock.patch.object(sys, "argv", ["migrate_calculated_fields_schema.py", *argv]), \
                mock.patch.object(mig, "token", lambda: "tok"), \
                mock.patch("google.cloud.bigquery.Client", lambda **kw: client), \
                mock.patch("google.oauth2.credentials.Credentials", lambda token: object()):
            mig.main()

        return client

    def test_dry_run_no_ejecuta_nada(self):
        client = self.run_main(["--environment", "development"], BASE_COLUMNS)

        self.assertEqual(client.executed, [])

    def test_apply_ejecuta_el_alter_una_sola_vez_y_es_idempotente(self):
        client = self.run_main(["--apply", "--environment", "development"], BASE_COLUMNS)

        self.assertEqual(client.executed, [f"ALTER TABLE `{DEV_TABLE}` ADD COLUMN IF NOT EXISTS calculo JSON"])

        again = self.run_main(["--apply", "--environment", "development"], client.columns)

        self.assertEqual(again.executed, [])

    def test_apply_sin_entorno_o_en_produccion_no_toca_nada(self):
        for argv in (["--apply"], ["--apply", "--environment", "production"], ["--environment", "production"]):
            with self.assertRaises(SystemExit):
                self.run_main(argv, BASE_COLUMNS)


if __name__ == "__main__":
    unittest.main()

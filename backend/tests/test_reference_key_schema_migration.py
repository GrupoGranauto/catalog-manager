"""CAT-LOOKUP etapa 1: migracion de metadata (scripts/migrate_reference_key_schema.py). Simulada e idempotente: BigQuery es un doble con esquemas en memoria. Sin red.

    python -m unittest tests.test_reference_key_schema_migration -v          (desde backend/, con PYTHONPATH=tests)
"""

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path

from google.api_core.exceptions import NotFound

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_reference_key_schema.py"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_reference_key_schema", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()


class Column:
    def __init__(self, name, field_type):
        self.name, self.field_type = name, field_type


class Table:
    def __init__(self, columns):
        self.schema = [Column(name, kind) for name, kind in columns.items()]


class FakeClient:
    """Esquemas en memoria. Aplicar una sentencia modifica el esquema como lo haria BigQuery (solo DDL aditivo)."""

    def __init__(self, dataset="catalog_manager_dev", reservations=False, **extra_columns):
        self.base = f"base-maestra-gn.{dataset}"
        self.tables = {
            "catalogos_campos": {"campo_id": "STRING", "catalogo_id": "STRING", "nombre_campo": "STRING", "tipo": "STRING"},
            "catalogos": {"catalogo_id": "STRING", "organizacion_id": "STRING", "activo": "BOOLEAN"},
        }

        for key, kind in extra_columns.items():
            table, column = key.split("__")
            self.tables[table][column] = kind

        if reservations:
            self.tables[mig.RESERVATIONS] = {"catalogo_id": "STRING"}

        self.executed = []

    def get_table(self, ref):
        name = ref.split(".")[-1]

        if not ref.startswith(self.base + ".") or name not in self.tables:
            raise NotFound(ref)

        return Table(self.tables[name])

    def apply(self, statement):
        self.executed.append(statement)

        if statement.startswith("ALTER TABLE"):
            table = statement.split("`")[1].split(".")[-1]
            _, column, kind = statement.rsplit(" ", 2)
            self.tables[table].setdefault(column, kind)
        elif statement.startswith(f"CREATE TABLE IF NOT EXISTS `{self.base}.{mig.RESERVATIONS}`"):
            self.tables.setdefault(mig.RESERVATIONS, {"catalogo_id": "STRING"})
        else:
            raise AssertionError(f"sentencia no permitida: {statement}")


def run(client, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        statements = mig.main(["migrate_reference_key_schema.py", *args], client_factory=lambda: client, apply_runner=client.apply)

    return statements, out.getvalue()


class Targets(unittest.TestCase):
    def test_development_resuelve_el_dataset_dev(self):
        self.assertEqual(mig.resolve_dataset("development"), "catalog_manager_dev")

    def test_sin_entorno_o_desconocido_se_niega(self):
        for environment in (None, "staging", ""):
            with self.subTest(environment=environment), self.assertRaises(SystemExit):
                mig.resolve_dataset(environment)

    def test_produccion_exige_la_bandera_explicita(self):
        with self.assertRaises(SystemExit):
            mig.resolve_dataset("production")

        self.assertEqual(mig.resolve_dataset("production", allow_production=True), "catalog_manager")


class Plan(unittest.TestCase):
    def test_esquema_sin_migrar_planifica_solo_ddl_aditivos(self):
        statements = mig.plan("catalog_manager_dev", {"catalogos_campos": {}, "catalogos": {}}, reservations_exists=False)

        self.assertEqual(statements, [
            "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos` ADD COLUMN IF NOT EXISTS proteccion_estado STRING",
            "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos_campos` ADD COLUMN IF NOT EXISTS clave_referencia BOOL",
            "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos_campos` ADD COLUMN IF NOT EXISTS referencia JSON",
            "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos` ADD COLUMN IF NOT EXISTS conserva_bajas BOOL",
            "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos` ADD COLUMN IF NOT EXISTS campo_fecha_inicio STRING",
            "CREATE TABLE IF NOT EXISTS `base-maestra-gn.catalog_manager_dev.catalog_reference_reservations` (" + mig.RESERVATIONS_COLUMNS + ") " + mig.RESERVATIONS_OPTIONS,
        ])

    def test_solo_lo_que_falta(self):
        statements = mig.plan("d", {"catalogos_campos": {"clave_referencia": "BOOLEAN", "referencia": "JSON"}, "catalogos": {"proteccion_estado": "STRING"}}, reservations_exists=True)

        self.assertEqual(statements, ["ALTER TABLE `base-maestra-gn.d.catalogos` ADD COLUMN IF NOT EXISTS conserva_bajas BOOL",
                                      "ALTER TABLE `base-maestra-gn.d.catalogos` ADD COLUMN IF NOT EXISTS campo_fecha_inicio STRING"])

    def test_tipo_distinto_detiene_todo(self):
        with self.assertRaises(SystemExit):
            mig.plan("d", {"catalogos_campos": {"referencia": "STRING"}, "catalogos": {}}, reservations_exists=False)

    def test_nunca_activa_conservar_bajas_ni_toca_filas_ni_tablas_de_catalogos(self):
        for statement in mig.plan("d", {"catalogos_campos": {}, "catalogos": {}}, False):
            upper = statement.upper()
            self.assertNotRegex(upper, r"\bUPDATE\b|\bDELETE\b|\bDROP\b|\bINSERT\b|\bMERGE\b|DEFAULT|SET OPTIONS")
            self.assertNotIn("_ACTIVO", upper)
            self.assertNotIn("_FECHA_BAJA", upper)
            self.assertTrue(upper.startswith("ALTER TABLE") or upper.startswith("CREATE TABLE IF NOT EXISTS"))

    def test_reservas_agrupadas_por_catalogo(self):
        create = mig.plan("d", {"catalogos_campos": {}, "catalogos": {}}, False)[-1]

        self.assertIn(") CLUSTER BY catalogo_id OPTIONS(", create)

    def test_el_plan_de_produccion_coincide_con_las_constantes(self):
        self.assertEqual(tuple(mig.plan("catalog_manager", {"catalogos_campos": {}, "catalogos": {}}, False)), mig.PRODUCTION_STATEMENTS)
        mig.guard_production(list(mig.PRODUCTION_STATEMENTS))

        with self.assertRaises(SystemExit):
            mig.guard_production(["ALTER TABLE `base-maestra-gn.catalog_manager.catalogos` ADD COLUMN IF NOT EXISTS otra BOOL"])


class Simulated(unittest.TestCase):
    def test_dry_run_por_defecto_no_ejecuta_nada(self):
        client = FakeClient()
        statements, out = run(client, "--environment", "development")

        self.assertEqual(len(statements), 6)
        self.assertEqual(client.executed, [])
        self.assertIn("Dry-run: no se ejecuto nada", out)

    def test_aplicar_y_repetir_es_idempotente(self):
        client = FakeClient()
        first, _ = run(client, "--apply", "--environment", "development")
        second, out = run(client, "--apply", "--environment", "development")

        self.assertEqual(len(first), 6)
        self.assertEqual(second, [])
        self.assertEqual(len(client.executed), 6)
        self.assertIn("Nada que hacer", out)

    def test_migracion_parcial_se_completa(self):
        client = FakeClient(catalogos_campos__clave_referencia="BOOLEAN")
        statements, _ = run(client, "--apply", "--environment", "development")

        self.assertEqual(len(statements), 5)
        self.assertNotIn("clave_referencia", " ".join(statements))

    def test_produccion_sin_bandera_se_niega_antes_de_conectar(self):
        with self.assertRaises(SystemExit):
            mig.main(["x", "--environment", "production"], client_factory=lambda: self.fail("no debe conectar"))

    def test_produccion_dry_run_simulado_respeta_la_guarda(self):
        client = FakeClient(dataset="catalog_manager")
        statements, out = run(client, "--environment", "production", "--allow-production")

        self.assertEqual(tuple(statements), mig.PRODUCTION_STATEMENTS)
        self.assertEqual(client.executed, [])
        self.assertIn("--allow-production.", out)

    def test_no_imprime_credenciales(self):
        _, out = run(FakeClient(), "--environment", "development")

        self.assertNotIn("token", out.lower())


if __name__ == "__main__":
    unittest.main()

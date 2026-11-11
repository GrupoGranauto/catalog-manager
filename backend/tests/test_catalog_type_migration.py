"""Migracion de `catalogos.tipo_catalogo` (scripts/migrate_catalog_type.py): plan idempotente, objetivos de DEV/PROD, verificacion y dry-run. Sin red.

    python -m unittest discover -s tests -p "test_catalog_type_migration.py" -v
"""

import importlib.util
import io
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_catalog_type.py"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_catalog_type", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()


class Targets(unittest.TestCase):
    def test_development_resuelve_el_dataset_dev(self):
        self.assertEqual(mig.resolve_dataset("development"), "catalog_manager_dev")

    def test_sin_entorno_o_con_entorno_desconocido_se_niega_incluso_el_dry_run(self):
        for environment in (None, "staging", ""):
            with self.subTest(environment=environment), self.assertRaises(SystemExit):
                mig.resolve_dataset(environment)

    def test_produccion_exige_la_bandera_explicita(self):
        with self.assertRaises(SystemExit):
            mig.resolve_dataset("production")

        self.assertEqual(mig.resolve_dataset("production", allow_production=True), "catalog_manager")

    def test_la_cuenta_obligatoria_es_bdccenter_y_el_proyecto_base_maestra(self):
        self.assertEqual(mig.ACCOUNT, "bdccenter@grupogranauto.mx")
        self.assertEqual(mig.PROJECT, "base-maestra-gn")

    def test_otra_cuenta_se_niega(self):
        class Result:
            stdout = "otra@cuenta.mx\n"
            returncode = 0

        with self.assertRaises(SystemExit):
            mig.token(run=lambda *a, **k: Result(), which=lambda name: "gcloud")


class Plan(unittest.TestCase):
    def test_columna_ausente_se_agrega_y_se_rellena(self):
        statements = mig.plan("catalog_manager_dev", column_exists=False, nulls=0)

        self.assertEqual(len(statements), 2)
        self.assertEqual(statements[0], "ALTER TABLE `base-maestra-gn.catalog_manager_dev.catalogos` ADD COLUMN IF NOT EXISTS tipo_catalogo STRING")
        self.assertEqual(statements[1], "UPDATE `base-maestra-gn.catalog_manager_dev.catalogos` SET tipo_catalogo = 'normal' WHERE tipo_catalogo IS NULL")

    def test_columna_presente_con_nulos_solo_rellena(self):
        statements = mig.plan("catalog_manager_dev", column_exists=True, nulls=4)

        self.assertEqual(len(statements), 1)
        self.assertTrue(statements[0].startswith("UPDATE"))

    def test_idempotente_todo_al_dia_no_hace_nada(self):
        self.assertEqual(mig.plan("catalog_manager_dev", column_exists=True, nulls=0), [])

    def test_solo_rellena_null_y_solo_con_normal_nunca_cambia_un_valor_existente(self):
        for statements in (mig.plan("d", False, 0), mig.plan("d", True, 9)):
            for statement in statements:
                upper = statement.upper()

                self.assertNotIn("DELETE", upper)
                self.assertNotIn("DROP", upper)
                self.assertNotIn("TRUNCATE", upper)
                self.assertNotIn("catalogos_campos", statement)
                self.assertNotIn("objetivos", statement)

                if upper.startswith("UPDATE"):
                    self.assertTrue(statement.endswith("WHERE tipo_catalogo IS NULL"))
                    self.assertEqual(re.findall(r"SET (.*?) WHERE", statement), ["tipo_catalogo = 'normal'"], "no toca ninguna otra columna")

    def test_el_dataset_de_cada_entorno_aparece_en_las_sentencias(self):
        self.assertIn("catalog_manager_dev", mig.plan("catalog_manager_dev", False, 0)[0])
        self.assertIn("`base-maestra-gn.catalog_manager.catalogos`", mig.plan("catalog_manager", False, 0)[0])


class Verify(unittest.TestCase):
    def test_sin_problemas(self):
        self.assertEqual(mig.verify(0, []), [])

    def test_nulos_restantes_y_valores_no_validos_se_informan(self):
        self.assertEqual(len(mig.verify(2, [])), 1)
        self.assertIn("xyz", mig.verify(0, ["xyz", "xyz"])[0])
        self.assertEqual(len(mig.verify(1, ["a"])), 2)


class FakeBigQuery:
    """BigQuery falso con estado: una tabla `catalogos` en memoria. Aplica ALTER y UPDATE como lo hace BigQuery para las sentencias de este script."""

    def __init__(self, rows, with_column=False):
        self.rows = [dict(row) for row in rows]
        self.has_column = with_column
        self.executed = []

        if with_column:
            for row in self.rows:
                row.setdefault("tipo_catalogo", None)

    def get_table(self, ref):
        columns = [mock.Mock(**{"name": name}) for name in ("catalogo_id", "nombre")]

        for column, name in zip(columns, ("catalogo_id", "nombre")):
            column.name = name

        if self.has_column:
            extra = mock.Mock()
            extra.name = "tipo_catalogo"
            columns.append(extra)

        return mock.Mock(schema=columns)

    def query(self, sql, *a, **k):
        text = " ".join(sql.split())
        self.executed.append(text)

        if text.startswith("ALTER TABLE"):
            if not self.has_column:
                self.has_column = True

                for row in self.rows:
                    row["tipo_catalogo"] = None

            return mock.Mock(result=lambda: [])

        if text.startswith("UPDATE"):
            for row in self.rows:
                if row.get("tipo_catalogo") is None:
                    row["tipo_catalogo"] = "normal"

            return mock.Mock(result=lambda: [])

        if "COUNT(*)" in text:
            return mock.Mock(result=lambda: [{"n": sum(1 for row in self.rows if row.get("tipo_catalogo") is None)}])

        if "SELECT DISTINCT" in text:
            valid = {"normal", "objetivos"}

            return mock.Mock(result=lambda: [{"v": row["tipo_catalogo"]} for row in self.rows if row.get("tipo_catalogo") not in (None, *valid)])

        raise AssertionError(text)


class Flow(unittest.TestCase):
    """Primera y segunda ejecucion contra una tabla simulada: columna nueva, NULL -> normal, datos intactos, segunda pasada sin efecto."""

    ROWS = [{"catalogo_id": "c1", "nombre": "A"}, {"catalogo_id": "c2", "nombre": "B"}]

    def run_once(self, client):
        state = mig.inspect_state(client, "catalog_manager_dev")
        statements = mig.plan("catalog_manager_dev", state[0], state[1])

        for statement in statements:
            client.query(statement)

        return state, statements, mig.inspect_state(client, "catalog_manager_dev")

    def test_primera_ejecucion_agrega_la_columna_y_rellena_normal_sin_tocar_el_resto(self):
        client = FakeBigQuery(self.ROWS)
        before = [dict(row) for row in client.rows]

        state, statements, after = self.run_once(client)

        self.assertFalse(state[0])
        self.assertEqual(len(statements), 2)
        self.assertEqual(after, (True, 0, []))
        self.assertEqual([row["tipo_catalogo"] for row in client.rows], ["normal", "normal"])
        self.assertEqual([{k: v for k, v in row.items() if k != "tipo_catalogo"} for row in client.rows], before)

    def test_segunda_ejecucion_no_falla_no_duplica_ni_altera_valores(self):
        client = FakeBigQuery(self.ROWS)
        self.run_once(client)
        client.rows[1]["tipo_catalogo"] = "objetivos"                      # un catalogo creado despues con el codigo nuevo
        snapshot = [dict(row) for row in client.rows]
        executed_before = len(client.executed)

        _, statements, after = self.run_once(client)

        self.assertEqual(statements, [])
        self.assertEqual(client.rows, snapshot)
        self.assertEqual(after, (True, 0, []))
        self.assertTrue(all(not text.startswith(("ALTER", "UPDATE")) for text in client.executed[executed_before:]))

    def test_columna_existente_con_nulos_solo_rellena_y_conserva_objetivos(self):
        client = FakeBigQuery([{"catalogo_id": "c1", "tipo_catalogo": None}, {"catalogo_id": "c2", "tipo_catalogo": "objetivos"}], with_column=True)

        _, statements, after = self.run_once(client)

        self.assertEqual(len(statements), 1)
        self.assertEqual([row["tipo_catalogo"] for row in client.rows], ["normal", "objetivos"])
        self.assertEqual(after, (True, 0, []))

    def test_un_valor_no_valido_se_informa_y_no_se_corrige(self):
        client = FakeBigQuery([{"catalogo_id": "c1", "tipo_catalogo": "otro"}], with_column=True)

        _, statements, after = self.run_once(client)

        self.assertEqual(statements, [])
        self.assertEqual(client.rows[0]["tipo_catalogo"], "otro")
        self.assertEqual(after[2], ["otro"])
        self.assertEqual(len(mig.verify(after[1], after[2])), 1)


class DryRun(unittest.TestCase):
    """`main()` sin --apply no ejecuta ninguna sentencia que escriba."""

    def run_main(self, argv, client):
        with mock.patch.object(sys, "argv", ["migrate_catalog_type.py", *argv]), \
             mock.patch.object(mig, "token", lambda *a, **k: "t"), \
             mock.patch("google.cloud.bigquery.Client", lambda **k: client), \
             mock.patch("google.oauth2.credentials.Credentials", lambda t: object()), \
             redirect_stdout(io.StringIO()) as out:
            mig.main()

        return out.getvalue()

    def test_dry_run_por_defecto_no_escribe(self):
        client = FakeBigQuery([{"catalogo_id": "c1"}])
        output = self.run_main(["--environment", "development"], client)

        self.assertIn("Dry-run", output)
        self.assertFalse(any(text.startswith(("ALTER", "UPDATE")) for text in client.executed))
        self.assertFalse(client.has_column)

    def test_apply_en_development_ejecuta_y_verifica(self):
        client = FakeBigQuery([{"catalogo_id": "c1"}])
        output = self.run_main(["--apply", "--environment", "development"], client)

        self.assertIn("Verificado", output)
        self.assertEqual(client.rows[0]["tipo_catalogo"], "normal")

    def test_produccion_sin_bandera_se_niega_antes_de_conectar(self):
        client = FakeBigQuery([{"catalogo_id": "c1"}])

        with self.assertRaises(SystemExit):
            self.run_main(["--environment", "production"], client)

        self.assertEqual(client.executed, [])

    def test_sin_entorno_se_niega_antes_de_conectar(self):
        client = FakeBigQuery([{"catalogo_id": "c1"}])

        with self.assertRaises(SystemExit):
            self.run_main(["--apply"], client)

        self.assertEqual(client.executed, [])

    def test_el_script_es_independiente_del_control_estructural(self):
        text = SCRIPT.read_text(encoding="utf-8")

        self.assertNotIn("catalog_field_structure_control", text.split('"""', 2)[2])
        self.assertIn("migrate_field_structure_control.py", text.split('"""', 2)[1], "el orden de migraciones esta documentado")


if __name__ == "__main__":
    unittest.main()

"""Migracion de la metadata de vigencia (scripts/migrate_catalog_vigencia.py): plan idempotente, dry-run por omision, produccion protegida y solo metadata. BigQuery SIMULADO con estado (sin red).

    python -m unittest discover -s tests -p "test_catalog_vigencia_migration.py" -v
"""

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_catalog_vigencia", SCRIPTS / "migrate_catalog_vigencia.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load()


class Col:
    def __init__(self, name):
        self.name = name


class FakeBQ:
    """`catalogos` (con filas) y `catalogos_campos` en memoria; aplica ALTER ... ADD COLUMN IF NOT EXISTS y UPDATE ... SET modo_vigencia como lo hace BigQuery."""

    def __init__(self, rows, mode_column=False, flags=()):
        self.rows = [({"modo_vigencia": None} | dict(r)) if mode_column else dict(r) for r in rows]
        self.mode_column = mode_column
        self.flags = set(flags)
        self.writes = []

    def get_table(self, ref):
        if ref.endswith(".catalogos_campos"):
            return mock.Mock(schema=[Col("campo_id"), *[Col(f) for f in sorted(self.flags)]])

        return mock.Mock(schema=[Col("catalogo_id"), *([Col("modo_vigencia")] if self.mode_column else [])])

    def query(self, sql, *a, **k):
        text = " ".join(sql.split())

        if text.startswith("SELECT COUNT(*)"):
            return Result([{"n": sum(1 for r in self.rows if r.get("modo_vigencia") is None)}])

        if text.startswith("SELECT DISTINCT"):
            return Result([{"v": r["modo_vigencia"]} for r in self.rows if r.get("modo_vigencia") not in (None, "actual", "historico")])

        self.writes.append(text)

        if text.startswith("ALTER TABLE") and ".catalogos_campos`" in text:
            self.flags.add("clave_negocio" if "clave_negocio" in text else "versionado")
        elif text.startswith("ALTER TABLE"):
            self.mode_column = True

            for r in self.rows:
                r.setdefault("modo_vigencia", None)
        elif text.startswith("UPDATE"):
            for r in self.rows:
                if r.get("modo_vigencia") is None:
                    r["modo_vigencia"] = "actual"

        return Result([])


class Result:
    def __init__(self, rows):
        self.rows = rows

    def result(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


def run(client, *argv):
    out = io.StringIO()

    with mock.patch.object(sys, "argv", ["mig", *argv]), mock.patch.object(mig, "token", return_value="t"), \
            mock.patch("google.cloud.bigquery.Client", return_value=client), mock.patch("google.oauth2.credentials.Credentials"), redirect_stdout(out):
        try:
            mig.main()
            code = 0
        except SystemExit as exit_:
            code = exit_.code if exit_.code is not None else 0

    return code, out.getvalue()


DEV = ("--environment", "development")
ROWS = [{"catalogo_id": "c1"}, {"catalogo_id": "c2"}]


class Targets(unittest.TestCase):
    def test_entornos(self):
        self.assertEqual(mig.resolve_dataset("development"), "catalog_manager_dev")
        self.assertEqual(mig.resolve_dataset("production", True), "catalog_manager")

        for bad in (None, "staging", ""):
            with self.assertRaises(SystemExit):
                mig.resolve_dataset(bad)

    def test_produccion_exige_flag_incluso_en_dry_run_y_no_toca_nada(self):
        client = FakeBQ(ROWS)
        code, _ = run(client, "--environment", "production")

        self.assertNotEqual(code, 0)
        self.assertEqual(client.writes, [])

    def test_cuenta_obligatoria(self):
        self.assertEqual(mig.ACCOUNT, "bdccenter@grupogranauto.mx")

        class R:
            stdout = "otra@x.mx\n"
            returncode = 0

        with self.assertRaises(SystemExit):
            mig.token(run=lambda *a, **k: R(), which=lambda n: "gcloud")


class Plan(unittest.TestCase):
    def test_todo_ausente(self):
        statements = mig.plan("catalog_manager_dev", False, 0, ["clave_negocio", "versionado"])

        self.assertEqual(len(statements), 4)
        self.assertTrue(all(s.startswith(("ALTER TABLE", "UPDATE")) for s in statements))
        self.assertIn("ADD COLUMN IF NOT EXISTS modo_vigencia STRING", statements[0])

    def test_al_dia_no_hace_nada(self):
        self.assertEqual(mig.plan("d", True, 0, []), [])

    def test_solo_rellena_nulos_y_solo_con_actual(self):
        statements = mig.plan("d", True, 5, [])

        self.assertEqual(len(statements), 1)
        self.assertTrue(statements[0].endswith("SET modo_vigencia = 'actual' WHERE modo_vigencia IS NULL"))

    def test_nunca_borra_ni_transforma_tablas_de_catalogo(self):
        for statements in (mig.plan("d", False, 0, ["clave_negocio", "versionado"]), mig.plan("d", True, 9, [])):
            for statement in statements:
                upper = statement.upper()

                for forbidden in ("DELETE", "DROP", "TRUNCATE", "RAW_CATALOGOS", "_ENTIDAD_ID", "_VIGENCIA_DESDE", "_VIGENCIA_HASTA"):
                    self.assertNotIn(forbidden, upper)

                self.assertRegex(statement, r"`[^`]*\.(catalogos|catalogos_campos)`")

    def test_no_escribe_banderas_de_los_campos(self):
        self.assertFalse([s for s in mig.plan("d", False, 3, ["clave_negocio", "versionado"]) if s.startswith("UPDATE") and "catalogos_campos" in s])

    def test_verify(self):
        self.assertEqual(mig.verify(0, [], []), [])
        self.assertEqual(len(mig.verify(2, [], [])), 1)
        self.assertIn("xyz", mig.verify(0, ["xyz"], [])[0])
        self.assertIn("versionado", mig.verify(0, [], ["versionado"])[0])


class Execution(unittest.TestCase):
    def test_dry_run_no_escribe(self):
        client = FakeBQ(ROWS)
        code, out = run(client, *DEV)

        self.assertEqual(code, 0)
        self.assertEqual(client.writes, [])
        self.assertIn("Dry-run", out)
        self.assertFalse(client.mode_column)

    def test_primera_ejecucion_agrega_columnas_y_marca_actual(self):
        client = FakeBQ(ROWS)
        code, out = run(client, "--apply", *DEV)

        self.assertEqual(code, 0, out)
        self.assertTrue(client.mode_column)
        self.assertEqual(client.flags, {"clave_negocio", "versionado"})
        self.assertEqual({r["modo_vigencia"] for r in client.rows}, {"actual"})
        self.assertIn("Hecho", out)

    def test_segunda_ejecucion_no_hace_nada(self):
        client = FakeBQ(ROWS)
        run(client, "--apply", *DEV)
        client.writes.clear()
        code, out = run(client, "--apply", *DEV)

        self.assertEqual((code, client.writes), (0, []))
        self.assertIn("al dia", out)

    def test_nunca_cambia_un_valor_existente(self):
        client = FakeBQ([{"catalogo_id": "c1", "modo_vigencia": "historico"}, {"catalogo_id": "c2", "modo_vigencia": None}], mode_column=True, flags=("clave_negocio", "versionado"))
        run(client, "--apply", *DEV)

        self.assertEqual([r["modo_vigencia"] for r in client.rows], ["historico", "actual"])

    def test_valores_no_validos_se_informan_sin_corregir(self):
        client = FakeBQ([{"catalogo_id": "c1", "modo_vigencia": "raro"}], mode_column=True, flags=("clave_negocio", "versionado"))
        code, out = run(client, *DEV)

        self.assertIn("raro", out)
        self.assertEqual(client.rows[0]["modo_vigencia"], "raro")


if __name__ == "__main__":
    unittest.main()

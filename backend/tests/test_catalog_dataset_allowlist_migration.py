"""Migracion de la allowlist de datasets (scripts/migrate_catalog_dataset_allowlist.py) con un BigQuery simulado con estado. Sin red.

    python -m unittest discover -s tests -p "test_catalog_dataset_allowlist_migration.py" -v
"""

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from google.api_core.exceptions import NotFound

from app.services.catalog_dataset_policy import AllowlistEntry

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
P = "base-maestra-gn"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_catalog_dataset_allowlist", SCRIPTS / "migrate_catalog_dataset_allowlist.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()


class FakeResult:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def result(self):
        return self.rows


class FakeBQ:
    """Estado: organizaciones, tabla de allowlist (o None si no existe) y registro de sentencias de escritura."""

    def __init__(self, orgs, table=None):
        self.orgs = orgs
        self.table = table
        self.writes = []

    def get_table(self, ref):
        if self.table is None:
            raise NotFound("no existe")

        return object()

    def query(self, sql, job_config=None):
        if sql.startswith("SELECT organizacion_id, proyecto_bigquery, dataset_catalogos"):
            return FakeResult(self.orgs)

        if sql.startswith("SELECT organizacion_id, proyecto_bigquery, dataset_bigquery"):
            return FakeResult(dict(organizacion_id=e.organizacion_id, proyecto_bigquery=e.proyecto_bigquery, dataset_bigquery=e.dataset_bigquery, es_default=e.es_default, activo=e.activo) for e in self.table)

        self.writes.append(sql)

        if sql.startswith("CREATE TABLE IF NOT EXISTS"):
            self.table = self.table if self.table is not None else []
        elif sql.startswith("INSERT INTO"):
            p = {q.name: q.value for q in job_config.query_parameters}
            key = (p["organizacion_id"], p["proyecto_bigquery"], p["dataset_bigquery"])

            if not any(e.key == key for e in self.table):
                self.table.append(AllowlistEntry(*key, es_default=p["es_default"], activo=True))
        else:
            raise AssertionError(f"sentencia inesperada: {sql}")

        return FakeResult()


def org(oid, project=P, dataset="raw_catalogos_dev"):
    return {"organizacion_id": oid, "proyecto_bigquery": project, "dataset_catalogos": dataset}


def run(client, *argv):
    out = io.StringIO()

    with mock.patch.object(sys, "argv", ["migrate", *argv]), mock.patch.object(mig, "token", return_value="t"), \
            mock.patch("google.cloud.bigquery.Client", return_value=client), mock.patch("google.oauth2.credentials.Credentials"), \
            redirect_stdout(out):
        try:
            mig.main()
            code = 0
        except SystemExit as exit_:
            code = exit_.code if exit_.code is not None else 0

    return code, out.getvalue()


DEV = ("--environment", "development")


class Objetivos(unittest.TestCase):
    def test_entornos(self):
        self.assertEqual(mig.resolve_dataset("development"), "catalog_manager_dev")
        self.assertEqual(mig.resolve_dataset("production", True), "catalog_manager")

        for bad in (None, "staging"):
            with self.assertRaises(SystemExit):
                mig.resolve_dataset(bad)

    def test_produccion_exige_flag_tambien_en_dry_run(self):
        client = FakeBQ([org("o1")])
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


class Ejecucion(unittest.TestCase):
    def test_dry_run_no_escribe_y_reporta(self):
        client = FakeBQ([org("o1"), org("o2")])
        code, out = run(client, *DEV)

        self.assertEqual(code, 0)
        self.assertEqual(client.writes, [])
        self.assertIsNone(client.table)
        for text in ("Organizaciones inspeccionadas: 2", "Filas a insertar: 2", "NO ejecutado", "NO existe"):
            self.assertIn(text, out)

    def test_primera_ejecucion_crea_tabla_e_inserta_default_unico(self):
        client = FakeBQ([org("o1"), org("o2")])
        code, out = run(client, "--apply", *DEV)

        self.assertEqual(code, 0, out)
        self.assertTrue(client.writes[0].startswith("CREATE TABLE IF NOT EXISTS"))
        self.assertEqual(len(client.table), 2)
        self.assertTrue(all(e.es_default and e.activo for e in client.table))
        self.assertIn("Verificado", out)

    def test_segunda_ejecucion_es_idempotente(self):
        client = FakeBQ([org("o1")])
        run(client, "--apply", *DEV)
        before = list(client.table)
        client.writes.clear()
        code, out = run(client, "--apply", *DEV)

        self.assertEqual(code, 0)
        self.assertEqual(client.writes, [])
        self.assertEqual(client.table, before)
        self.assertIn("al dia", out)

    def test_organizacion_ya_migrada_y_nueva(self):
        client = FakeBQ([org("o1"), org("o2")], table=[AllowlistEntry("o1", P, "raw_catalogos_dev", True, True)])
        run(client, "--apply", *DEV)

        self.assertEqual(sorted(e.organizacion_id for e in client.table), ["o1", "o2"])
        self.assertFalse(any(w.startswith("CREATE") for w in client.writes))
        self.assertEqual(sum(1 for w in client.writes if w.startswith("INSERT")), 1)

    def test_dataset_distinto_por_organizacion_en_dev_se_rechaza_si_no_esta_en_el_entorno(self):
        client = FakeBQ([org("o1"), org("o2", dataset="otro_dataset")])
        code, out = run(client, "--apply", *DEV)

        self.assertEqual([e.organizacion_id for e in client.table], ["o1"])
        self.assertIn("not_in_environment", out)

    def test_dataset_prohibido_se_reporta_y_no_se_inserta(self):
        client = FakeBQ([org("o1"), org("o2", dataset="catalog_manager_dev")])
        _, out = run(client, "--apply", *DEV)

        self.assertEqual([e.organizacion_id for e in client.table], ["o1"])
        self.assertIn("forbidden_dataset", out)

    def test_datos_invalidos_se_reportan_sin_corregir(self):
        client = FakeBQ([org("o1", dataset=""), org("o2", project=""), org("o3", dataset="a b"), org("o4")])
        _, out = run(client, "--apply", *DEV)

        self.assertEqual([e.organizacion_id for e in client.table], ["o4"])
        self.assertIn("Anomalias / datasets rechazados: 3", out)

    def test_allowlist_existente_inconsistente_aborta_sin_escribir(self):
        bad = [AllowlistEntry("o1", P, "raw_catalogos_dev", True, True), AllowlistEntry("o1", P, "raw_catalogos_dev", True, True)]
        client = FakeBQ([org("o1")], table=bad)
        code, out = run(client, "--apply", *DEV)

        self.assertNotEqual(code, 0)
        self.assertEqual(client.writes, [])
        self.assertIn("duplicate", out)

    def test_no_toca_catalogos_ni_organizaciones(self):
        client = FakeBQ([org("o1")])
        run(client, "--apply", *DEV)

        for sql in client.writes:
            self.assertNotIn("`catalogos`", sql)
            self.assertNotIn(".organizaciones`", sql)
            self.assertNotIn("catalogos.", sql)

    def test_insert_esta_parametrizado(self):
        sql = mig.insert_statement("catalog_manager_dev")
        for name in ("@organizacion_id", "@proyecto_bigquery", "@dataset_bigquery", "@es_default", "NOT EXISTS"):
            self.assertIn(name, sql)


if __name__ == "__main__":
    unittest.main()

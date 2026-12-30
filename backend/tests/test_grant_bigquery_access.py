"""scripts/grant_bigquery_access.py (F-D): destinos desde organizaciones + allowlist, barrera explicita, IAM dataset-level, simulacro por defecto y apply protegido. BigQuery simulado, sin red.

    python -m unittest discover -s tests -p "test_grant_bigquery_access.py" -v
"""

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from google.api_core.exceptions import NotFound

from app.environments import Environment, catalog_barrier

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SA = "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com"
P = "base-maestra-gn"
META = "catalog_manager"


def load():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("grant_bigquery_access", SCRIPTS / "grant_bigquery_access.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


gba = load()
BARRIER = catalog_barrier(Environment.PRODUCTION)


class Job:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def result(self):
        return self.rows


class FakeDataset:
    def __init__(self, ref, writers=()):
        self.etag = "etag"
        self.location = "US"
        self.access_entries = [gba.bigquery.AccessEntry("OWNER", "userByEmail", "owner@example.invalid")] + [gba.bigquery.AccessEntry("WRITER", "userByEmail", w) for w in writers]


class FakeClient:
    def __init__(self, orgs, allowlist=None, with_access=()):
        self.orgs = orgs                    # [(proyecto, dataset)]
        self.allowlist = allowlist          # None = tabla inexistente; [(proyecto, dataset)] activos
        self.with_access = set(with_access) # refs donde la cuenta YA es WRITER
        self.got = []
        self.updated = []
        self.queries = []

    def query(self, sql, **kwargs):
        self.queries.append(sql)

        assert sql.lstrip().upper().startswith("SELECT"), "el script solo lee metadata"

        if "organization_catalog_datasets" in sql:
            if self.allowlist is None:
                raise NotFound("tabla")

            return Job([{"proyecto_bigquery": p, "dataset_bigquery": d} for p, d in self.allowlist])

        return Job([{"proyecto_bigquery": p, "dataset_catalogos": d} for p, d in self.orgs])

    def get_dataset(self, ref):
        self.got.append(ref)

        return FakeDataset(ref, [SA] if ref in self.with_access else [])

    def update_dataset(self, ds, fields):
        self.updated.append((ds, fields))


def run(client, *argv, identity=lambda: "token-sintetico"):
    out = io.StringIO()

    with mock.patch.object(sys, "argv", ["grant", "--service-account", SA, *argv]), mock.patch.object(gba.bigquery, "Client", return_value=client), \
            mock.patch.object(gba, "token", identity), \
            mock.patch.object(gba, "save_backup", lambda ref, ds, stamp: Path(f"{ref}.json")), redirect_stdout(out):
        try:
            code = gba.main()
        except SystemExit as exit_:
            code = exit_.code if exit_.code is not None else 0

    return code, out.getvalue()


class Identity(unittest.TestCase):
    """OPS-01: la identidad se comprueba antes de escribir; la simulacion no la pide."""

    def test_apply_sin_identidad_no_escribe(self):
        client = FakeClient([(P, "raw_catalogos")])

        def sin_sesion():
            raise SystemExit("sin sesion")

        code, _ = run(client, "--apply", "--environment", "production", identity=sin_sesion)

        self.assertEqual(code, "sin sesion")
        self.assertEqual(client.updated, [])

    def test_la_simulacion_no_pide_token(self):
        identity = mock.Mock()
        run(FakeClient([(P, "raw_catalogos")]), identity=identity)

        identity.assert_not_called()


class Targets(unittest.TestCase):
    def collect(self, client):
        return {t.ref: t for t in gba.collect_targets(client, P, META, BARRIER)}

    def test_metadata_organizaciones_y_allowlist(self):
        client = FakeClient([(P, "raw_catalogos")], allowlist=[("base-maestra-mena", "raw_catalogos")])
        targets = self.collect(client)

        self.assertEqual(set(targets), {f"{P}.{META}", f"{P}.raw_catalogos", "base-maestra-mena.raw_catalogos"})
        self.assertEqual(targets[f"{P}.{META}"].sources, {"metadata"})
        self.assertEqual(targets[f"{P}.raw_catalogos"].sources, {"organizacion"})
        self.assertEqual(targets["base-maestra-mena.raw_catalogos"].sources, {"allowlist"})

    def test_un_dataset_compartido_une_sus_fuentes_y_no_se_duplica(self):
        targets = self.collect(FakeClient([(P, "raw_catalogos")], allowlist=[(P, "raw_catalogos")]))
        self.assertEqual(targets[f"{P}.raw_catalogos"].sources, {"organizacion", "allowlist"})
        self.assertEqual(len(targets), 2)

    def test_sin_tabla_de_allowlist_se_usan_solo_las_organizaciones(self):
        targets = self.collect(FakeClient([(P, "raw_catalogos")], allowlist=None))
        self.assertEqual(set(targets), {f"{P}.{META}", f"{P}.raw_catalogos"})

    def test_solo_filas_activas_de_la_allowlist(self):
        client = FakeClient([], allowlist=[])
        self.collect(client)
        self.assertTrue(any("activo = TRUE" in sql and "organization_catalog_datasets" in sql for sql in client.queries))

    def test_la_barrera_omite_datasets_prohibidos_invalidos_o_fuera_del_entorno(self):
        client = FakeClient(
            [(P, "catalog_manager_backups"), (P, "raw_catalogos_dev")],
            allowlist=[(P, "catalog_manager_dev"), (P, "a b"), ("", "raw_catalogos"), (P, "raw_objetivos")],
        )
        targets = self.collect(client)

        for ref in (f"{P}.catalog_manager_backups", f"{P}.raw_catalogos_dev", f"{P}.catalog_manager_dev", f"{P}.a b", f"{P}.raw_objetivos"):
            self.assertIsNotNone(targets[ref].skipped, ref)

        self.assertIsNotNone(targets[".raw_catalogos"].skipped)
        self.assertIsNone(targets[f"{P}.{META}"].skipped, "el acceso tecnico a metadata se mantiene (no es un destino)")

    def test_el_nombre_no_autoriza(self):
        targets = self.collect(FakeClient([], allowlist=[(P, "raw_nuevo"), (P, "int_objetivos")]))
        self.assertIsNone(targets[f"{P}.raw_nuevo"].skipped, "production admite el dataset que registre la organizacion")
        self.assertIsNotNone(targets[f"{P}.int_objetivos"].skipped)

    def test_un_error_de_lectura_distinto_de_tabla_inexistente_falla_cerrado(self):
        class Broken(FakeClient):
            def query(self, sql, **kwargs):
                if "organization_catalog_datasets" in sql:
                    raise RuntimeError("sin permiso")

                return super().query(sql, **kwargs)

        with self.assertRaises(RuntimeError):
            gba.collect_targets(Broken([]), P, META, BARRIER)


class Execution(unittest.TestCase):
    ORGS = [(P, "raw_catalogos"), ("base-maestra-mena", "raw_catalogos")]

    def client(self, **kwargs):
        return FakeClient(self.ORGS, **kwargs)

    def test_el_simulacro_es_el_valor_por_omision_y_no_escribe(self):
        client = self.client(allowlist=[], with_access={f"{P}.{META}"})
        code, out = run(client)

        self.assertEqual(code, 0)
        self.assertEqual(client.updated, [])
        self.assertIn("SIMULACION", out)
        self.assertIn(f"AGREGARIA {P}.raw_catalogos  [organizacion]", out)
        self.assertIn(f"YA TIENE  {P}.{META}  [metadata]", out)

    def test_distingue_permitido_en_metadata_de_acceso_del_runtime(self):
        client = FakeClient(self.ORGS, allowlist=[(P, "raw_catalogos")], with_access={f"{P}.{META}", f"{P}.raw_catalogos"})
        _, out = run(client)

        self.assertIn("le FALTA acceso en 1", out)                 # solo mena.raw_catalogos
        self.assertIn("NO implica que el runtime ya tenga IAM", out)
        self.assertIn("[allowlist+organizacion]", out)

    def test_todo_con_acceso_no_avisa(self):
        client = FakeClient(self.ORGS, allowlist=[], with_access={f"{P}.{META}", f"{P}.raw_catalogos", "base-maestra-mena.raw_catalogos"})
        _, out = run(client)

        self.assertIn("le FALTA acceso en 0", out)
        self.assertNotIn("NO implica", out)

    def test_apply_exige_environment_production_y_no_escribe_sin_el(self):
        for argv in (("--apply",), ("--apply", "--environment", "development"), ("--apply", "--environment", "staging")):
            client = self.client(allowlist=[])
            code, _ = run(client, *argv)

            self.assertNotEqual(code, 0, argv)
            self.assertEqual(client.updated, [], argv)
            self.assertEqual(client.got, [], "ni siquiera se lee: se niega antes")

    def test_apply_production_solo_agrega_writer_a_nivel_de_dataset(self):
        client = self.client(allowlist=[(P, "raw_catalogos")], with_access={f"{P}.{META}"})
        code, out = run(client, "--apply", "--environment", "production")

        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(ds.access_entries[-1].entity_id for ds, _ in client.updated), [SA, SA])
        self.assertTrue(all(fields == ["access_entries"] for _, fields in client.updated), "solo se toca access_entries")
        self.assertTrue(all(ds.access_entries[-1].role == "WRITER" for ds, _ in client.updated), "nunca un rol de proyecto ni administrativo")
        self.assertEqual(len(client.updated), 2, "solo los que faltan: raw_catalogos de gn y de mena")

    def test_un_destino_omitido_por_la_barrera_nunca_se_lee_ni_se_concede(self):
        client = FakeClient(self.ORGS, allowlist=[(P, "catalog_manager_backups"), (P, "raw_objetivos")])
        code, out = run(client, "--apply", "--environment", "production")

        self.assertEqual(code, 0)
        self.assertNotIn(f"{P}.catalog_manager_backups", client.got)
        self.assertNotIn(f"{P}.raw_objetivos", client.got)
        self.assertEqual({ds.access_entries[-1].entity_id for ds, _ in client.updated}, {SA})
        self.assertIn("OMITIDO", out)
        self.assertIn("omitidos por la barrera: 2", out)

    def test_apply_es_idempotente(self):
        client = FakeClient(self.ORGS, allowlist=[], with_access={f"{P}.{META}", f"{P}.raw_catalogos", "base-maestra-mena.raw_catalogos"})
        run(client, "--apply", "--environment", "production")

        self.assertEqual(client.updated, [])

    def test_revoke_tambien_es_simulacro_por_omision(self):
        client = self.client(allowlist=[], with_access={f"{P}.{META}", f"{P}.raw_catalogos"})
        _, out = run(client, "--revoke")

        self.assertEqual(client.updated, [])
        self.assertIn("RETIRARIA", out)

    def test_no_imprime_secretos(self):
        _, out = run(self.client(allowlist=[]))

        for marker in ("private_key", "token", "BEGIN", "password"):
            self.assertNotIn(marker, out)

    def test_la_cuenta_obligatoria_se_pasa_por_argumento_y_no_se_concede_nada_global(self):
        source = (SCRIPTS / "grant_bigquery_access.py").read_text(encoding="utf8")

        for forbidden in ("set_iam_policy", "projects/", "roles/owner", "roles/editor", "roles/bigquery.admin"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()

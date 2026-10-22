"""A-20: scripts/backup_catalog_manager.py (sin red: el cliente de BigQuery es un doble)."""

import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup_catalog_manager.py"
spec = importlib.util.spec_from_file_location("backup_catalog_manager", SCRIPT)
bk = importlib.util.module_from_spec(spec)
sys.modules["backup_catalog_manager"] = bk
spec.loader.exec_module(bk)

NOW = datetime(2026, 10, 22, 1, 0, tzinfo=timezone.utc)          # jueves
CAT_ID = "bf3b118d-2099-466c-9a3e-d9bef52e5bb6"


class NotFound(Exception):
    pass


class FakeClient:
    def __init__(self, tables=None, catalogs=None):
        self.tables = dict(tables or {})
        self.catalogs = catalogs if catalogs is not None else [
            {"catalogo_id": CAT_ID, "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos",
             "tabla_bigquery": "catalogo_asesores"}]
        self.queries = []

        for table in bk.CONTROL_TABLES:
            self.tables[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.{table}"] = SimpleNamespace(num_rows=3, num_bytes=100, labels={})

        self.tables.setdefault("base-maestra-huerpel.raw_catalogos.catalogo_asesores", SimpleNamespace(
            num_rows=0, num_bytes=0, labels={"managed_by": "catalog-manager", "catalogo_id": CAT_ID}))

    def get_table(self, ref):
        if ref not in self.tables:
            raise NotFound(ref)
        return self.tables[ref]

    def query(self, sql, location=None):
        self.queries.append(sql)

        if "FROM `base-maestra-gn.catalog_manager.catalogos`" in sql:
            return SimpleNamespace(result=lambda: self.catalogs)

        if sql.startswith("CREATE SNAPSHOT TABLE"):
            self.tables[sql.split("`")[1]] = SimpleNamespace(num_rows=0, num_bytes=0, labels={})
        if sql.startswith("CREATE TABLE"):
            self.tables[sql.split("`")[1]] = SimpleNamespace(num_rows=0, num_bytes=0, labels={})

        return SimpleNamespace(result=lambda: [])

    @property
    def ddl(self):
        return [q for q in self.queries if q.startswith(("CREATE", "DROP", "ALTER", "INSERT", "UPDATE", "DELETE"))]


NotFound.__name__ = "NotFound"


class Identity(unittest.TestCase):
    def run_with(self, account, token_rc=0, token="tok"):
        def run(cmd, **kwargs):
            if "get-value" in cmd:
                return SimpleNamespace(stdout=account + "\n", returncode=0)
            return SimpleNamespace(stdout=token, returncode=token_rc)

        return bk.check_identity(run=run, which=lambda name: "gcloud")

    def test_bdccenter_devuelve_el_token(self):
        self.assertEqual(self.run_with(bk.ACCOUNT), "tok")

    def test_otra_cuenta_aborta_sin_pedir_token(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return SimpleNamespace(stdout="otra@grupogranauto.mx", returncode=0)

        with self.assertRaises(bk.Abort):
            bk.check_identity(run=run, which=lambda name: "gcloud")

        self.assertEqual(len(calls), 1, "no se intento pedir token de otra cuenta")

    def test_sin_sesion_valida_aborta(self):
        with self.assertRaises(bk.Abort):
            self.run_with(bk.ACCOUNT, token_rc=1, token="")

    def test_main_no_toca_gcp_si_la_identidad_es_incorrecta(self):
        original = bk.check_identity
        bk.check_identity = lambda *a, **k: (_ for _ in ()).throw(bk.Abort("cuenta incorrecta"))
        try:
            with self.assertRaises(SystemExit):
                bk.main(["backup", "--apply"])
        finally:
            bk.check_identity = original


class DryRun(unittest.TestCase):
    def test_dry_run_no_escribe_nada(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=False, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(client.ddl, [])
        self.assertEqual({i["status"] for i in manifest["items"]}, {"PLANNED"})
        self.assertTrue(manifest["dry_run"])

    def test_apply_crea_un_snapshot_por_tabla_y_ninguno_usa_or_replace(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES) + 1)
        self.assertEqual({i["status"] for i in manifest["items"]}, {"CREATED"})

        for sql in client.ddl:
            self.assertTrue(sql.startswith("CREATE SNAPSHOT TABLE"))
            self.assertNotIn("REPLACE", sql.upper())

    def test_or_replace_esta_prohibido_aunque_alguien_lo_intente(self):
        with self.assertRaises(bk.Abort):
            bk.Backups(FakeClient(), apply=True, log=lambda *_: None).sql("CREATE OR REPLACE TABLE x AS SELECT 1")

    def test_un_respaldo_existente_no_se_sobrescribe(self):
        client = FakeClient()
        backups = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None)
        backups.backup("auto")
        client.queries.clear()
        again = backups.backup("auto")

        self.assertEqual(client.ddl, [])
        self.assertEqual({i["status"] for i in again["items"]}, {"SKIPPED_EXISTS"})


class Scope(unittest.TestCase):
    def test_solo_tablas_de_control_y_catalogos_administrados(self):
        items = bk.plan_items([{"catalogo_id": CAT_ID, "proyecto": "p", "dataset": "d", "tabla": "t"}], "daily", NOW)
        sources = {i["source"] for i in items}

        self.assertEqual(sources, {f"{bk.PROJECT}.{bk.CONTROL_DATASET}.{t}" for t in bk.CONTROL_TABLES} | {"p.d.t"})

    def test_tabla_sin_etiquetas_o_con_catalogo_distinto_se_omite(self):
        client = FakeClient()
        ref = "base-maestra-huerpel.raw_catalogos.catalogo_asesores"

        client.tables[ref].labels = {}
        self.assertEqual(bk.Backups(client, log=lambda *_: None).catalog_rows(), [])

        client.tables[ref].labels = {"managed_by": "catalog-manager", "catalogo_id": "otro"}
        self.assertEqual(bk.Backups(client, log=lambda *_: None).catalog_rows(), [])

        client.tables[ref].labels = {"managed_by": "otro-sistema", "catalogo_id": CAT_ID}
        self.assertEqual(bk.Backups(client, log=lambda *_: None).catalog_rows(), [])

    def test_catalogo_cuya_tabla_no_existe_se_omite(self):
        client = FakeClient(catalogs=[{"catalogo_id": CAT_ID, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "falta"}])

        self.assertEqual(bk.Backups(client, log=lambda *_: None).catalog_rows(), [])

    def test_los_snapshots_van_al_dataset_de_respaldos_y_los_nombres_no_llevan_datos(self):
        for item in bk.plan_items([{"catalogo_id": CAT_ID, "proyecto": "p", "dataset": "d", "tabla": "t"}], "daily", NOW):
            self.assertTrue(item["snapshot"].startswith(f"{bk.PROJECT}.{bk.BACKUP_DATASET}."))
            self.assertNotIn("@", item["snapshot"])
            self.assertRegex(item["snapshot"].split(".")[-1], r"^daily_20261022_(ctl|cat)_[a-z0-9_]+$")


class RetentionAndNaming(unittest.TestCase):
    def test_nombre_determinista(self):
        self.assertEqual(bk.snapshot_name("daily", NOW.date(), "ctl", "usuarios"), "daily_20261022_ctl_usuarios")
        self.assertEqual(bk.snapshot_name("daily", NOW.date(), "ctl", "usuarios"), bk.snapshot_name("daily", NOW.date(), "ctl", "usuarios"))

    def test_tier_auto_segun_el_calendario(self):
        self.assertEqual(bk.resolve_tier("auto", datetime(2026, 11, 1).date()), "monthly")
        self.assertEqual(bk.resolve_tier("auto", datetime(2026, 10, 25).date()), "weekly")      # domingo
        self.assertEqual(bk.resolve_tier("auto", datetime(2026, 10, 22).date()), "daily")
        self.assertEqual(bk.resolve_tier("manual", datetime(2026, 11, 1).date()), "manual")

    def test_retencion_por_tier(self):
        self.assertEqual({t: (bk.expiration(t, NOW) - NOW).days for t in ("daily", "weekly", "monthly")},
                         {"daily": 30, "weekly": 84, "monthly": 365})


class Restore(unittest.TestCase):
    def test_el_destino_debe_ser_una_tabla_temporal_restore(self):
        for bad in ("usuarios", "catalog_manager.usuarios", "base-maestra-gn.catalog_manager.usuarios", "restore_x`; DROP TABLE y",
                    "raw_catalogos.restore_x", "", "restore_"):
            with self.subTest(target=bad):
                with self.assertRaises(bk.Abort):
                    bk.restore_target_guard(bad)

        self.assertEqual(bk.restore_target_guard("restore_usuarios_1"), f"{bk.PROJECT}.{bk.BACKUP_DATASET}.restore_usuarios_1")

    def test_el_snapshot_debe_tener_el_formato_esperado(self):
        for bad in ("usuarios", "daily_20261022_ctl_usuarios`; DROP TABLE x", "a.b.c", "daily_2026_ctl_x"):
            with self.subTest(snapshot=bad):
                with self.assertRaises(bk.Abort):
                    bk.snapshot_guard(bad)

    def test_restore_crea_clone_nuevo_en_respaldos_y_nunca_toca_produccion(self):
        client = FakeClient()
        snapshot = "daily_20261022_ctl_usuarios"
        client.tables[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{snapshot}"] = SimpleNamespace()
        bk.Backups(client, apply=True, log=lambda *_: None).restore(snapshot, "restore_usuarios_1")

        self.assertEqual(client.ddl, [f"CREATE TABLE `{bk.PROJECT}.{bk.BACKUP_DATASET}.restore_usuarios_1` "
                                      f"CLONE `{bk.PROJECT}.{bk.BACKUP_DATASET}.{snapshot}`"])

        for sql in client.ddl:
            self.assertNotIn(f"{bk.CONTROL_DATASET}.", sql.replace(bk.BACKUP_DATASET, ""))

    def test_restore_no_sobrescribe_un_destino_existente(self):
        client = FakeClient()
        snapshot = "daily_20261022_ctl_usuarios"
        client.tables[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{snapshot}"] = SimpleNamespace()
        client.tables[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.restore_usuarios_1"] = SimpleNamespace()

        with self.assertRaises(bk.Abort):
            bk.Backups(client, apply=True, log=lambda *_: None).restore(snapshot, "restore_usuarios_1")

        self.assertEqual(client.ddl, [])

    def test_restore_en_dry_run_no_escribe(self):
        client = FakeClient()
        bk.Backups(client, apply=False, log=lambda *_: None).restore("daily_20261022_ctl_usuarios", "restore_usuarios_1")

        self.assertEqual(client.ddl, [])

    def test_drop_solo_borra_tablas_restore(self):
        client = FakeClient()

        with self.assertRaises(bk.Abort):
            bk.Backups(client, apply=True, log=lambda *_: None).drop_restore("usuarios")

        self.assertEqual(client.ddl, [])

    def test_orden_de_restauracion_cubre_todas_las_tablas_de_control(self):
        self.assertEqual(set(bk.RESTORE_ORDER), set(bk.CONTROL_TABLES))
        self.assertLess(bk.RESTORE_ORDER.index("organizaciones"), bk.RESTORE_ORDER.index("catalogos"))
        self.assertLess(bk.RESTORE_ORDER.index("usuarios"), bk.RESTORE_ORDER.index("usuario_organizacion"))
        self.assertLess(bk.RESTORE_ORDER.index("catalogos"), bk.RESTORE_ORDER.index("catalogos_campos"))


class NoSecrets(unittest.TestCase):
    def test_el_script_no_copia_secretos_ni_credenciales(self):
        source = SCRIPT.read_text(encoding="utf-8").lower()

        for word in ("secretmanager", "ftp_password", "access_token=", "private_key"):
            self.assertNotIn(word, source)

    def test_el_script_solo_escribe_en_el_dataset_de_respaldos(self):
        self.assertNotEqual(bk.BACKUP_DATASET, bk.CONTROL_DATASET)
        self.assertNotIn("INSERT", SCRIPT.read_text(encoding="utf-8").replace("INSERT_", ""))


if __name__ == "__main__":
    unittest.main()

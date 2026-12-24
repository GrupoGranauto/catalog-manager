"""A-20: scripts/backup_catalog_manager.py (sin red: el cliente de BigQuery es un doble)."""

import importlib.util
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
    def __init__(self, tables=None, catalogs=None, dataset=None):
        self.tables = dict(tables or {})
        self.catalogs = catalogs if catalogs is not None else [
            {"catalogo_id": CAT_ID, "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos",
             "tabla_bigquery": "catalogo_asesores"}]
        self.queries = []
        self.listed = []              # datasets listados (descubrimiento dinamico)
        self.errors = {}              # ref -> excepcion que lanza get_table
        self.query_errors = []        # (fragmento de SQL, excepcion)
        self.page_size = None         # fuerza el tamano de pagina del listado
        self.list_fail_at_page = None
        self.list_error = None

        for table in bk.CONTROL_TABLES:
            self.tables[f"{bk.PROJECT}.{dataset or bk.CONTROL_DATASET}.{table}"] = SimpleNamespace(num_rows=3, num_bytes=100, labels={})

        self.tables.setdefault("base-maestra-huerpel.raw_catalogos.catalogo_asesores", SimpleNamespace(
            num_rows=0, num_bytes=0, labels={"managed_by": "catalog-manager", "catalogo_id": CAT_ID}))

    def get_table(self, ref):
        if ref in self.errors:
            raise self.errors[ref]
        if ref not in self.tables:
            raise NotFound(ref)
        return self.tables[ref]

    def list_tables(self, dataset, page_size=None, **kwargs):
        self.listed.append(dataset)
        prefix = dataset + "."
        names = sorted(ref[len(prefix):] for ref in self.tables if ref.startswith(prefix) and "." not in ref[len(prefix):])
        size = self.page_size or page_size or max(len(names), 1)
        pages = [names[i:i + size] for i in range(0, len(names), size)] or [[]]

        def generate():
            for number, page in enumerate(pages, start=1):
                if self.list_fail_at_page == number:
                    raise self.list_error
                yield [SimpleNamespace(table_id=name) for name in page]

        if self.list_fail_at_page == 0:
            raise self.list_error

        return SimpleNamespace(pages=generate())

    def query(self, sql, location=None):
        self.queries.append(sql)

        for fragment, error in self.query_errors:
            if fragment in sql:
                raise error

        if sql.startswith("SELECT catalogo_id") and ".catalogos`" in sql:
            return SimpleNamespace(result=lambda: self.catalogs)
        if sql.startswith("SELECT COUNT(*)"):
            return SimpleNamespace(result=lambda: [{"n": 3, "h": 1}])

        requested = re.search(r"expiration_timestamp=TIMESTAMP '([^']+) UTC'", sql)
        expiry = {"expires": datetime.strptime(requested.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)} if requested else {}

        if sql.startswith("CREATE SNAPSHOT TABLE"):
            self.tables[sql.split("`")[1]] = SimpleNamespace(num_rows=0, num_bytes=0, labels={},
                                                             snapshot_definition=SimpleNamespace(snapshot_time=NOW), **expiry)
        if sql.startswith("CREATE TABLE"):
            self.tables[sql.split("`")[1]] = SimpleNamespace(num_rows=0, num_bytes=0, labels={}, **expiry)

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
        self.assertEqual({i["status"] for i in manifest["items"]} - {"SKIPPED_MISSING_OPTIONAL"}, {"PLANNED"})
        self.assertTrue(manifest["dry_run"])

    def test_apply_crea_un_snapshot_por_tabla_y_ninguno_usa_or_replace(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES) + 1)
        self.assertEqual({i["status"] for i in manifest["items"]} - {"SKIPPED_MISSING_OPTIONAL"}, {"CREATED"})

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
        self.assertEqual({i["status"] for i in again["items"]} - {"SKIPPED_MISSING_OPTIONAL"}, {"SKIPPED_EXISTS"})


class Scope(unittest.TestCase):
    def test_solo_tablas_de_control_y_catalogos_administrados(self):
        items = bk.plan_items([{"catalogo_id": CAT_ID, "proyecto": "p", "dataset": "d", "tabla": "t"}], "daily", NOW)
        sources = {i["source"] for i in items}

        self.assertEqual(sources, {f"{bk.PROJECT}.{bk.CONTROL_DATASET}.{t}" for t in bk.ALL_CONTROL_TABLES} | {"p.d.t"})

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

    def test_restore_con_expire_days_pone_vencimiento_a_la_copia(self):
        client = FakeClient()
        snapshot = "daily_20261022_ctl_usuarios"
        client.tables[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{snapshot}"] = SimpleNamespace()
        bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).restore(snapshot, "restore_usuarios_1", expire_days=7)

        self.assertTrue(client.ddl[0].endswith(" OPTIONS(expiration_timestamp=TIMESTAMP '2026-10-29 01:00:00 UTC')"), client.ddl[0])

    def test_pii_retention_days_solo_acorta_los_snapshots_con_datos_personales(self):
        base = {i["table"]: i for i in bk.plan_items([], "monthly", NOW) if i["kind"] == "ctl"}
        short = {i["table"]: i for i in bk.plan_items([], "monthly", NOW, pii_retention_days=90) if i["kind"] == "ctl"}

        for table, item in short.items():
            with self.subTest(table=table):
                expected = "2027-01-20 01:00:00 UTC" if item["pii"] else base[table]["expires"]
                self.assertEqual(item["expires"], expected)

        daily = bk.plan_items([], "daily", NOW, pii_retention_days=90)
        self.assertEqual({i["expires"] for i in daily}, {"2026-11-21 01:00:00 UTC"})

    def test_dias_fuera_de_rango_o_en_otro_comando_se_rechazan(self):
        for argv in (["restore", "--expire-days", "0"], ["restore", "--expire-days", "31"], ["backup", "--pii-retention-days", "0"],
                     ["backup", "--expire-days", "7"], ["list", "--pii-retention-days", "90"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit):
                    bk.main(argv, client=FakeClient())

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
        self.assertEqual(set(bk.RESTORE_ORDER), set(bk.ALL_CONTROL_TABLES))
        self.assertEqual(len(bk.RESTORE_ORDER), len(set(bk.RESTORE_ORDER)))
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


def field(name, kind="STRING", mode="NULLABLE"):
    return SimpleNamespace(name=name, field_type=kind, mode=mode)


class Coverage(unittest.TestCase):
    """D1: cobertura ampliada (esperadas + opcionales de Usuarios; D1.2 suma 4 esperadas y 2 opcionales)."""

    EXPECTED = {"usuario_catalogo", "organizacion_dominios", "filtros_guardados", "preferencias_catalogo"}
    OPTIONAL = {"usuario_perfil", "puestos", "usuario_vista", "catalog_reference_reservations", "operaciones_registro_imagen"}

    def test_las_tablas_nuevas_estan_cubiertas(self):
        self.assertTrue(self.EXPECTED <= set(bk.CONTROL_TABLES))
        self.assertEqual(set(bk.OPTIONAL_CONTROL_TABLES), self.OPTIONAL)
        self.assertFalse(set(bk.CONTROL_TABLES) & set(bk.OPTIONAL_CONTROL_TABLES))
        self.assertTrue({"auditoria", "catalogos", "catalogos_campos", "organizaciones", "storage_config",
                         "usuario_organizacion", "usuarios"} <= set(bk.CONTROL_TABLES), "compatibilidad con las 7 originales")

    def test_sin_las_tablas_de_usuarios_se_omiten_sin_error_y_el_resto_se_respalda(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")
        status = {i["table"]: i["status"] for i in manifest["items"] if i["kind"] == "ctl"}

        self.assertEqual({t for t, s in status.items() if s == "SKIPPED_MISSING_OPTIONAL"}, self.OPTIONAL)
        self.assertEqual(manifest["missing_optional"], sorted(self.OPTIONAL))
        self.assertEqual(manifest["missing_required"], [])
        self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES) + 1)

    def test_cuando_las_tablas_nuevas_existen_se_respaldan_sin_cambiar_el_script(self):
        client = FakeClient()

        for table in bk.OPTIONAL_CONTROL_TABLES:
            client.tables[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.{table}"] = SimpleNamespace(num_rows=0, num_bytes=0, labels={})

        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(len(client.ddl), len(bk.ALL_CONTROL_TABLES) + 1)
        self.assertEqual(manifest["missing_optional"], [])
        self.assertTrue(any("usuario_perfil" in q for q in client.ddl))

    def test_tabla_esperada_ausente_no_detiene_el_resto_y_queda_registrada(self):
        client = FakeClient()
        del client.tables[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.usuario_catalogo"]
        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(manifest["missing_required"], ["usuario_catalogo"])
        self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES) - 1 + 1)

    def test_main_termina_con_codigo_2_si_falta_una_tabla_esperada_y_con_0_si_solo_faltan_opcionales(self):
        client = FakeClient()
        bk.main(["backup"], client=client)                                    # opcionales ausentes: no sale con error

        del client.tables[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.filtros_guardados"]

        with self.assertRaises(SystemExit) as caught:
            bk.main(["backup"], client=client)

        self.assertEqual(caught.exception.code, 2)

    def test_dry_run_con_tablas_ausentes_no_escribe(self):
        client = FakeClient()
        del client.tables[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.organizacion_dominios"]
        bk.Backups(client, apply=False, now=NOW, log=lambda *_: None).backup("auto")

        self.assertEqual(client.ddl, [])

    def test_nombres_de_snapshot_de_las_tablas_nuevas_son_validos_para_restore(self):
        for table in bk.ALL_CONTROL_TABLES:
            name = bk.snapshot_name("daily", NOW.date(), "ctl", table)
            self.assertEqual(bk.snapshot_guard(name), f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{name}")


class RestoreOrder(unittest.TestCase):
    def test_padres_antes_que_hijos_en_las_tablas_nuevas(self):
        order = bk.RESTORE_ORDER.index
        self.assertLess(order("puestos"), order("usuario_perfil"))
        self.assertLess(order("usuarios"), order("usuario_perfil"))
        self.assertLess(order("usuarios"), order("usuario_catalogo"))
        self.assertLess(order("catalogos"), order("usuario_catalogo"))
        self.assertLess(order("organizaciones"), order("organizacion_dominios"))
        self.assertLess(order("catalogos"), order("filtros_guardados"))
        self.assertLess(order("usuarios"), order("usuario_vista"))
        self.assertEqual(bk.RESTORE_ORDER[-1], "auditoria")

    def test_plan_de_restauracion_marca_opcionales_y_datos_personales(self):
        steps = {s["tabla"]: s for s in bk.restore_plan("daily", NOW.date())}

        self.assertEqual(len(steps), len(bk.ALL_CONTROL_TABLES))
        self.assertTrue(steps["puestos"]["opcional"] and not steps["usuarios"]["opcional"])
        self.assertTrue(steps["usuario_perfil"]["pii"] and not steps["puestos"]["pii"])
        self.assertEqual(steps["usuarios"]["snapshot"], "daily_20261022_ctl_usuarios")

    def test_restore_plan_por_cli_no_abre_sesion_ni_toca_gcp(self):
        original = bk.check_identity
        bk.check_identity = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no debe pedir identidad"))
        try:
            bk.main(["restore-plan", "--snapshot-date", "20261217"])
            with self.assertRaises(SystemExit):
                bk.main(["restore-plan", "--snapshot-date", "2026"])
        finally:
            bk.check_identity = original


class Pii(unittest.TestCase):
    def test_los_snapshots_de_tablas_con_datos_personales_llevan_la_etiqueta(self):
        client = FakeClient()
        bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto")
        by_table = {t: next(q for q in client.ddl if f"_ctl_{t}`" in q) for t in ("usuarios", "usuario_catalogo", "organizaciones")}

        self.assertIn('("backup_pii","true")', by_table["usuarios"])
        self.assertIn('("backup_pii","true")', by_table["usuario_catalogo"])
        self.assertIn('("backup_pii","false")', by_table["organizaciones"])

    def test_manifiesto_y_log_no_contienen_datos_personales(self):
        lines = []
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, log=lines.append).backup("auto")
        text = json.dumps(manifest, default=str) + "\n".join(map(str, lines))

        self.assertNotIn("@", text)
        self.assertTrue(set(bk.PII_TABLES) <= set(bk.ALL_CONTROL_TABLES))


class Integrity(unittest.TestCase):
    def manifest_for(self, tmp):
        class Fake(FakeClient):
            def query(self, sql, location=None):
                if sql.startswith("SELECT COUNT(*)"):
                    return SimpleNamespace(result=lambda: [{"n": 3, "h": 1}])
                return super().query(sql, location)

        client = Fake()
        manifest = bk.Backups(client, apply=True, now=NOW, log=lambda *_: None).backup("auto", with_hash=True)
        path = str(Path(tmp) / "m.json")
        bk.write_manifest(manifest, path)

        return manifest, path

    def test_manifiesto_con_huella_sha256_y_deteccion_de_alteracion(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, path = self.manifest_for(tmp)

            self.assertEqual(bk.load_manifest(path)["backup_id"], manifest["backup_id"])
            self.assertTrue(Path(path + ".sha256").exists())

            Path(path).write_text(Path(path).read_text(encoding="utf-8").replace("CREATED", "PLANNED"), encoding="utf-8")

            with self.assertRaises(bk.Abort):
                bk.load_manifest(path)

    def test_manifiesto_antiguo_sin_sha256_ni_campos_nuevos_sigue_siendo_valido(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "old.json")
            Path(path).write_text(json.dumps({"backup_id": "x", "items": [{"snapshot": "p.d.daily_20261017_ctl_usuarios"}]}), encoding="utf-8")

            self.assertEqual(bk.load_manifest(path)["backup_id"], "x")

    def test_el_manifiesto_registra_esquema_filas_y_hash_de_cada_snapshot(self):
        class Fake(FakeClient):
            def get_table(self, ref):
                table = super().get_table(ref)
                table.schema = [field("usuario_id"), field("activo", "BOOL")]
                return table

            def query(self, sql, location=None):
                if sql.startswith("SELECT COUNT(*)"):
                    return SimpleNamespace(result=lambda: [{"n": 3, "h": 42}])
                return super().query(sql, location)

        manifest = bk.Backups(Fake(), apply=True, now=NOW, log=lambda *_: None).backup("auto", with_hash=True)
        item = next(i for i in manifest["items"] if i.get("table") == "usuarios")

        self.assertEqual(item["hash_logico"], 42)
        self.assertEqual(item["snapshot_schema_sha256"], item["schema_sha256"])
        self.assertEqual(len(item["schema_sha256"]), 64)

    def test_verify_con_manifiesto_detecta_diferencias(self):
        snap = "daily_20261022_ctl_usuarios"
        sref, rref = f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{snap}", f"{bk.PROJECT}.{bk.BACKUP_DATASET}.restore_usuarios_1"
        schema = [field("usuario_id")]
        table = lambda: SimpleNamespace(schema=schema, time_partitioning=None, clustering_fields=None)

        class Fake(FakeClient):
            def query(self, sql, location=None):
                if sql.startswith("SELECT COUNT(*)"):
                    return SimpleNamespace(result=lambda: [{"n": 3, "h": 7}])
                return super().query(sql, location)

        client = Fake(tables={sref: table(), rref: table()})
        entry = {"snapshot": sref, "snapshot_schema_sha256": bk.schema_signature(table()), "snapshot_rows": 3, "hash_logico": 7}
        verify = lambda e: bk.Backups(client, log=lambda *_: None).verify(snap, "restore_usuarios_1", {"items": [e]})

        self.assertTrue(verify(entry))
        self.assertFalse(verify({**entry, "hash_logico": 8}))
        self.assertFalse(verify({**entry, "snapshot_rows": 4}))
        self.assertFalse(verify({**entry, "snapshot_schema_sha256": "0" * 64}))
        self.assertTrue(verify({"snapshot": sref}), "manifiesto antiguo sin campos nuevos")

        with self.assertRaises(bk.Abort):
            bk.Backups(client, log=lambda *_: None).verify(snap, "restore_usuarios_1", {"items": []})

    def test_sin_las_tablas_nuevas_el_dry_run_sigue_sin_escribir_y_sin_consultar_datos(self):
        client = FakeClient()
        bk.Backups(client, apply=False, now=NOW, log=lambda *_: None).backup("auto")

        self.assertFalse([q for q in client.queries if q.startswith("SELECT COUNT(*)")])


# ------------------------------------------------------------------------------------------------
# D1.2: cobertura ampliada, descubrimiento de ref_ctl_*, --require, manifiesto v2, prueba aislada
# ------------------------------------------------------------------------------------------------

class Forbidden(Exception):
    code = 403


class HttpError(Exception):
    def __init__(self, code):
        super().__init__("error http")
        self.code = code


HEX_C = "0123456789abcdef0123456789abcdef"
HEX_O = "fedcba9876543210fedcba9876543210"
REF_C, REF_O = f"ref_ctl_c_{HEX_C}", f"ref_ctl_o_{HEX_O}"
CAT_CONTROL = f"ref_ctl_c_{CAT_ID.replace('-', '')}"
NEW_EXPECTED = ("organization_catalog_datasets", "imagenes_pendientes", "catalog_identity_control", "catalog_field_structure_control")
NEW_OPTIONAL = ("catalog_reference_reservations", "operaciones_registro_imagen")
QUIET = dict(log=lambda *_: None)


def ctl(table, dataset=None):
    return f"{bk.PROJECT}.{dataset or bk.CONTROL_DATASET}.{table}"


def add(client, *tables, dataset=None):
    for table in tables:
        client.tables[ctl(table, dataset)] = SimpleNamespace(num_rows=1, num_bytes=10, labels={})


def run_main(argv, client):
    """main() con salida capturada: devuelve (codigo, stdout+stderr)."""

    import contextlib
    import io

    buffer = io.StringIO()

    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        try:
            bk.main(argv, client=client)
            code = 0
        except SystemExit as caught:
            code = caught.code

    return code, buffer.getvalue()


class D12Coverage(unittest.TestCase):
    def test_quince_esperadas_y_cinco_opcionales_sin_solapes(self):
        self.assertEqual(len(bk.CONTROL_TABLES), 15)
        self.assertEqual(len(bk.OPTIONAL_CONTROL_TABLES), 5)
        self.assertTrue(set(NEW_EXPECTED) <= set(bk.CONTROL_TABLES))
        self.assertTrue(set(NEW_OPTIONAL) | {"puestos", "usuario_perfil", "usuario_vista"} == set(bk.OPTIONAL_CONTROL_TABLES))
        self.assertFalse(set(bk.CONTROL_TABLES) & set(bk.OPTIONAL_CONTROL_TABLES))
        self.assertEqual(set(bk.ACTIVATION_CONDITIONS), set(bk.OPTIONAL_CONTROL_TABLES))

    def test_cada_esperada_nueva_presente_se_respalda(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")

        for table in NEW_EXPECTED:
            with self.subTest(table=table):
                self.assertTrue(any(f"_ctl_{table}`" in q for q in client.ddl))
        self.assertEqual(manifest["exit_code"], 0)
        self.assertTrue(manifest["complete"])

    def test_cada_esperada_nueva_ausente_da_missing_required_y_codigo_2(self):
        for table in NEW_EXPECTED:
            with self.subTest(table=table):
                client = FakeClient()
                del client.tables[ctl(table)]
                manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")

                self.assertEqual(manifest["missing_required"], [table])
                self.assertEqual(manifest["exit_code"], 2)
                self.assertFalse(manifest["complete"])
                self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES) - 1 + 1, "el resto se respalda")
                self.assertEqual(run_main(["backup"], client)[0], 2)

    def test_opcionales_nuevas_ausentes_salen_con_0(self):
        client = FakeClient()
        code, _ = run_main(["backup"], client)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(code, 0)
        self.assertTrue(set(NEW_OPTIONAL) <= set(manifest["missing_optional"]))
        self.assertEqual(manifest["exit_code"], 0)

    def test_opcional_existente_se_respalda_siempre(self):
        client = FakeClient()
        add(client, *NEW_OPTIONAL)
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        status = {i["table"]: i["status"] for i in manifest["items"] if i["kind"] == "ctl"}

        for table in NEW_OPTIONAL:
            self.assertEqual(status[table], "CREATED")
        self.assertEqual(manifest["exit_code"], 0)


class Require(unittest.TestCase):
    def test_require_de_una_opcional_ausente_da_codigo_2_y_queda_registrado(self):
        client = FakeClient()
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto", require=["operaciones_registro_imagen"])
        item = next(i for i in manifest["items"] if i.get("table") == "operaciones_registro_imagen")

        self.assertEqual(manifest["required_by_flag"], ["operaciones_registro_imagen"])
        self.assertTrue(item["required"] and item["required_by_flag"])
        self.assertEqual(item["status"], "MISSING_REQUIRED")
        self.assertEqual(manifest["missing_required"], ["operaciones_registro_imagen"])
        self.assertEqual(manifest["exit_code"], 2)
        self.assertEqual(run_main(["backup", "--require", "operaciones_registro_imagen"], client)[0], 2)

    def test_require_de_una_opcional_presente_la_respalda_y_sale_0(self):
        client = FakeClient()
        add(client, "catalog_reference_reservations")
        code, _ = run_main(["backup", "--require", "catalog_reference_reservations", "--require", "catalog_reference_reservations"], client)

        self.assertEqual(code, 0)

    def test_require_con_nombre_invalido_se_rechaza_sin_tocar_bigquery(self):
        for bad in ("usuarios", "catalog_manager", REF_C, "operaciones", ""):
            with self.subTest(name=bad):
                client = FakeClient()
                code, _ = run_main(["backup", "--require", bad], client)

                self.assertIsInstance(code, str, "aborta con mensaje")
                self.assertEqual(client.queries, [])
                self.assertEqual(client.listed, [])

                with self.assertRaises(bk.Abort):
                    bk.Backups(client, now=NOW, **QUIET).backup("auto", require=[bad])

    def test_require_solo_aplica_a_backup(self):
        code, _ = run_main(["list", "--require", "puestos"], FakeClient())

        self.assertIsInstance(code, str)


class Discovery(unittest.TestCase):
    def test_el_patron_es_el_mismo_que_el_del_backend(self):
        source = (SCRIPT.parents[1] / "backend" / "app" / "utils" / "sql_identifiers.py").read_text(encoding="utf-8")
        backend = __import__("re").search(r'REFERENCE_CONTROL_NAME = re\.compile\(r"([^"]+)"', source).group(1)

        self.assertEqual(bk.REFERENCE_CONTROL_NAME.pattern, backend)

    def test_dinamicas_validas_se_descubren_y_respaldan_como_clase_D(self):
        client = FakeClient()
        add(client, REF_C, REF_O)
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        items = {i["table"]: i for i in manifest["items"] if i["kind"] == "ctl"}

        self.assertEqual(manifest["dynamic_discovered"], sorted([REF_C, REF_O]))
        self.assertTrue(manifest["discovery_complete"])
        self.assertEqual(manifest["exit_code"], 0)

        for name in (REF_C, REF_O):
            with self.subTest(name=name):
                self.assertEqual(items[name]["class"], "D")
                self.assertFalse(items[name]["required"])
                self.assertEqual(items[name]["status"], "CREATED")
                snapshot = items[name]["snapshot"].split(".")[-1]
                self.assertEqual(snapshot, f"daily_20261022_ctl_{name}")
                bk.snapshot_guard(snapshot)
                self.assertTrue(bk.restore_target_guard(f"restore_{name}_1").endswith(f"restore_{name}_1"))

    def test_nombres_laxos_se_ignoran_y_se_reportan_sin_respaldarse(self):
        lax = [f"ref_ctl_c_{HEX_C[:-1]}", f"ref_ctl_c_{HEX_C.upper()}", f"ref_ctl_x_{HEX_C}", f"ref_ctl_c_{HEX_C}_old",
               f"ref_ctl_c_{HEX_C}0", f"ref_ctlc_{HEX_C}", f"xref_ctl_c_{HEX_C}", "tabla_nueva"]
        client = FakeClient()
        add(client, *lax)
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["dynamic_discovered"], [])
        self.assertEqual(manifest["unclassified_tables"], sorted(lax))
        self.assertFalse([q for q in client.ddl if any(f"`{bk.PROJECT}.{bk.CONTROL_DATASET}.{n}`" in q for n in lax)])
        self.assertEqual(manifest["exit_code"], 0, "las no clasificadas son un aviso, no un fallo")

    def test_descubrimiento_en_varias_paginas(self):
        names = [f"ref_ctl_c_{i:032x}" for i in range(5)]
        client = FakeClient()
        client.page_size = 3
        add(client, *names)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["dynamic_discovered"], names)
        self.assertGreaterEqual(manifest["discovery_pages"], 3)
        self.assertTrue(manifest["discovery_complete"])

    def test_error_a_mitad_de_la_paginacion_deja_el_descubrimiento_incompleto_y_codigo_2(self):
        client = FakeClient()
        client.page_size = 3
        client.list_fail_at_page = 2
        client.list_error = RuntimeError("corte de red")
        add(client, REF_C)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertFalse(manifest["discovery_complete"])
        self.assertEqual(manifest["discovery_error"], {"status": "FAILED", "error": "RuntimeError"})
        self.assertEqual(manifest["discovery_pages"], 1)
        self.assertFalse(manifest["complete"])
        self.assertIn("descubrimiento_incompleto", manifest["problems"])
        self.assertEqual(manifest["exit_code"], 2)
        self.assertEqual(run_main(["backup"], client)[0], 2)

    def test_listado_sin_permisos_es_forbidden_y_codigo_2(self):
        client = FakeClient()
        client.list_fail_at_page = 0
        client.list_error = Forbidden("sin permiso")
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["discovery_error"]["status"], "FORBIDDEN")
        self.assertEqual(manifest["exit_code"], 2)

    def test_tope_max_dynamic(self):
        names = [f"ref_ctl_o_{i:032x}" for i in range(3)]
        client = FakeClient()
        add(client, *names)
        over = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto", max_dynamic=2)

        self.assertTrue(over["dynamic_over_limit"])
        self.assertEqual(over["dynamic_discovered"], names)
        self.assertFalse([q for q in client.ddl if "ref_ctl_" in q], "ningun snapshot dinamico")
        self.assertEqual(over["exit_code"], 2)
        self.assertEqual(run_main(["backup", "--max-dynamic", "2"], client)[0], 2)

        client = FakeClient()
        add(client, *names)
        ok = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto", max_dynamic=3)

        self.assertFalse(ok["dynamic_over_limit"])
        self.assertEqual(len([q for q in client.ddl if "ref_ctl_" in q]), 3)
        self.assertEqual(ok["exit_code"], 0)
        self.assertEqual(bk.DEFAULT_MAX_DYNAMIC, 200)

    def test_max_dynamic_negativo_se_rechaza(self):
        self.assertIsInstance(run_main(["backup", "--max-dynamic", "-1"], FakeClient())[0], str)

        with self.assertRaises(bk.Abort):
            bk.Backups(FakeClient(), now=NOW, **QUIET).backup("auto", max_dynamic=-1)

    def test_catalogo_protegido_sin_su_control_da_codigo_2(self):
        catalogs = [{"catalogo_id": CAT_ID, "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos",
                     "tabla_bigquery": "catalogo_asesores", "proteccion_estado": "PROTEGIDO"}]
        client = FakeClient(catalogs=catalogs)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["missing_reference_controls"], [CAT_CONTROL])
        self.assertEqual(manifest["exit_code"], 2)
        self.assertEqual(run_main(["backup"], client)[0], 2)

        add(client, CAT_CONTROL)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["missing_reference_controls"], [])
        self.assertEqual(manifest["exit_code"], 0)

    def test_sin_campo_proteccion_estado_o_nulo_no_cuenta_como_fallo(self):
        for extra in ({}, {"proteccion_estado": None}):
            with self.subTest(extra=extra):
                row = {"catalogo_id": CAT_ID, "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos",
                       "tabla_bigquery": "catalogo_asesores", **extra}
                manifest = bk.Backups(FakeClient(catalogs=[row]), now=NOW, **QUIET).backup("auto")

                self.assertEqual(manifest["missing_reference_controls"], [])
                self.assertEqual(manifest["exit_code"], 0)

    def test_la_columna_proteccion_estado_solo_se_pide_si_existe_en_el_esquema(self):
        client = FakeClient()
        bk.Backups(client, now=NOW, **QUIET).catalog_rows()
        self.assertNotIn("proteccion_estado", client.queries[-1])

        client.tables[ctl("catalogos")].schema = [field("catalogo_id"), field("proteccion_estado")]
        bk.Backups(client, now=NOW, **QUIET).catalog_rows()
        self.assertIn("proteccion_estado", client.queries[-1])

    def test_el_descubrimiento_solo_lista_catalog_manager(self):
        client = FakeClient()
        client.tables["otro-proyecto.catalog_manager." + REF_C] = SimpleNamespace(num_rows=0, num_bytes=0, labels={})
        client.tables[f"{bk.PROJECT}.raw_catalogos.{REF_O}"] = SimpleNamespace(num_rows=0, num_bytes=0, labels={})
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(client.listed, [f"{bk.PROJECT}.{bk.CONTROL_DATASET}"])
        self.assertEqual(manifest["dynamic_discovered"], [])

    def test_dinamicas_idempotentes_y_dry_run_sin_escrituras(self):
        client = FakeClient()
        add(client, REF_C)
        bk.Backups(client, apply=False, now=NOW, **QUIET).backup("auto")
        self.assertEqual(client.ddl, [])

        backups = bk.Backups(client, apply=True, now=NOW, **QUIET)
        backups.backup("auto")
        client.queries.clear()
        again = backups.backup("auto")
        item = next(i for i in again["items"] if i.get("table") == REF_C)

        self.assertEqual(client.ddl, [])
        self.assertEqual(item["status"], "SKIPPED_EXISTS")


class PartialErrors(unittest.TestCase):
    def test_forbidden_en_una_tabla_es_estado_propio_distinto_de_no_existe(self):
        client = FakeClient()
        client.errors[ctl("usuarios")] = Forbidden("sin permiso")
        client.errors[ctl("puestos")] = Forbidden("sin permiso")       # opcional: tampoco se da por ausente
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        status = {i["table"]: i["status"] for i in manifest["items"] if i["kind"] == "ctl"}

        self.assertEqual(status["usuarios"], "FORBIDDEN")
        self.assertEqual(status["puestos"], "FORBIDDEN")
        self.assertEqual(manifest["forbidden"], ["puestos", "usuarios"])
        self.assertNotIn("usuarios", manifest["missing_required"])
        self.assertNotIn("puestos", manifest["missing_optional"])
        self.assertEqual(status["catalogos"], "CREATED", "el resto continua")
        self.assertEqual(manifest["exit_code"], 2)
        self.assertEqual(run_main(["backup"], client)[0], 2)

    def test_un_403_por_codigo_tambien_es_forbidden(self):
        client = FakeClient()
        client.errors[ctl("auditoria")] = HttpError(403)
        manifest = bk.Backups(client, now=NOW, **QUIET).backup("auto")

        self.assertEqual(manifest["forbidden"], ["auditoria"])
        self.assertEqual(bk.error_kind(HttpError(404)), "NOT_FOUND")
        self.assertEqual(bk.error_kind(HttpError(500)), "FAILED")

    def test_una_tabla_falla_al_crear_el_snapshot_y_el_resto_continua(self):
        client = FakeClient()
        client.query_errors.append(("_ctl_catalogos` CLONE", RuntimeError("fallo transitorio")))
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        status = {i["table"]: i["status"] for i in manifest["items"] if i["kind"] == "ctl"}

        self.assertEqual(status["catalogos"], "FAILED")
        self.assertEqual(manifest["failed"], ["catalogos"])
        self.assertEqual(sum(1 for s in status.values() if s == "CREATED"), len(bk.CONTROL_TABLES) - 1)
        self.assertEqual(manifest["exit_code"], 2)
        self.assertFalse(manifest["interrupted"])
        self.assertEqual(run_main(["backup", "--apply", "--environment", "production"], FakeClient())[0], 0)

        failing = FakeClient()
        failing.query_errors.append(("_ctl_catalogos` CLONE", RuntimeError("fallo transitorio")))
        self.assertEqual(run_main(["backup", "--apply", "--environment", "production"], failing)[0], 2)

    def test_error_al_leer_catalogos_no_detiene_las_tablas_de_control(self):
        client = FakeClient()
        client.query_errors.append(("SELECT catalogo_id", Forbidden("sin permiso")))
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")

        self.assertFalse(manifest["catalogs_read_complete"])
        self.assertEqual(manifest["catalog_errors"], [{"source": "catalogos", "status": "FORBIDDEN", "error": "Forbidden"}])
        self.assertEqual(len(client.ddl), len(bk.CONTROL_TABLES))
        self.assertEqual(manifest["exit_code"], 2)

    def test_los_mensajes_de_error_no_llegan_al_log_ni_al_manifiesto(self):
        lines = []
        client = FakeClient()
        client.errors[ctl("usuarios")] = Forbidden("Access Denied: persona@example.com sin permiso")
        client.query_errors.append(("_ctl_auditoria` CLONE", RuntimeError("fila con persona@example.com")))
        client.list_fail_at_page = 1
        client.list_error = RuntimeError("persona@example.com")
        manifest = bk.Backups(client, apply=True, now=NOW, log=lines.append).backup("auto")
        code, output = run_main(["backup"], client)

        self.assertNotIn("@", json.dumps(manifest, default=str) + "\n".join(map(str, lines)) + output)
        self.assertEqual(code, 2)


class Interruption(unittest.TestCase):
    def test_corte_a_mitad_deja_manifiesto_con_interrupted_true_y_sha256_valido(self):
        class Cut(FakeClient):
            calls = 0

            def get_table(self, ref):
                if ref.startswith(f"{bk.PROJECT}.{bk.CONTROL_DATASET}.") and not ref.endswith(".catalogos"):
                    Cut.calls += 1
                    if Cut.calls == 3:
                        raise KeyboardInterrupt()
                return super().get_table(ref)

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "m.json")

            with self.assertRaises(KeyboardInterrupt):
                bk.Backups(Cut(), apply=True, now=NOW, **QUIET).backup("auto", manifest_path=path)

            manifest = bk.load_manifest(path)                 # la huella .sha256 coincide

        self.assertTrue(manifest["interrupted"])
        self.assertEqual(manifest["completed_items"], 2)
        self.assertEqual(manifest["exit_code"], 2)
        self.assertIn("interrumpido", manifest["problems"])
        self.assertEqual(sum(1 for i in manifest["items"] if i["status"] == "PENDING"), len(manifest["items"]) - 2)

    def test_corte_antes_de_planificar_tambien_deja_manifiesto(self):
        client = FakeClient()
        client.query_errors.append(("SELECT catalogo_id", KeyboardInterrupt()))

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "m.json")

            with self.assertRaises(KeyboardInterrupt):
                bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto", manifest_path=path)

            manifest = bk.load_manifest(path)

        self.assertTrue(manifest["interrupted"])
        self.assertEqual(manifest["items"], [])
        self.assertEqual(manifest["exit_code"], 2)

    def test_manifiesto_v2_completo_con_campos_nuevos_y_sha256(self):
        client = FakeClient()
        add(client, REF_C, "tabla_nueva")

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "m.json")
            code, output = run_main(["backup", "--apply", "--environment", "production", "--manifest", path,
                                     "--require", "puestos"], client)
            sha = Path(path + ".sha256").read_text(encoding="utf-8")
            manifest = bk.load_manifest(path)

            self.assertEqual(sha.split()[1], "m.json")
            Path(path).write_text(Path(path).read_text(encoding="utf-8").replace('"interrupted": false', '"interrupted": true'),
                                  encoding="utf-8")

            with self.assertRaises(bk.Abort):
                bk.load_manifest(path)

        self.assertEqual(code, 2, "puestos exigida y ausente")
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(manifest["required_by_flag"], ["puestos"])
        self.assertEqual(manifest["dynamic_discovered"], [REF_C])
        self.assertEqual(manifest["unclassified_tables"], ["tabla_nueva"])
        self.assertTrue(manifest["discovery_complete"])
        self.assertFalse(manifest["interrupted"])
        self.assertEqual(manifest["completed_items"], len(manifest["items"]))
        created = [i for i in manifest["items"] if i["status"] == "CREATED"]
        self.assertTrue(created and all(i["snapshot_time"] == NOW.isoformat() for i in created))
        self.assertNotIn("@", output)


class HistoricalCompatibility(unittest.TestCase):
    HISTORICAL = ["daily_20261217_ctl_" + t for t in ("organizaciones", "storage_config", "usuarios", "catalogos",
                                                       "catalogos_campos", "usuario_organizacion", "auditoria")]

    def test_snapshots_historicos_siguen_pasando_los_guardias(self):
        for name in self.HISTORICAL + [f"daily_20261217_cat_{CAT_ID.replace('-', '_')}"]:
            with self.subTest(name=name):
                self.assertEqual(bk.snapshot_guard(name), f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{name}")

    def test_restore_plan_marca_no_disponibles_sin_fallar(self):
        steps = {s["tabla"]: s for s in bk.restore_plan("daily", datetime(2026, 12, 17).date(), self.HISTORICAL)}

        self.assertTrue(steps["usuarios"]["disponible"])
        self.assertFalse(steps["organization_catalog_datasets"]["disponible"])
        self.assertFalse(steps["puestos"]["disponible"])
        self.assertEqual(len(steps), len(bk.RESTORE_ORDER))

    def test_restore_plan_por_cli_con_lista_de_snapshots(self):
        original = bk.check_identity
        bk.check_identity = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no debe pedir identidad"))

        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "snapshots.txt"
                path.write_text("\n".join(self.HISTORICAL + [f"daily_20261217_ctl_{REF_C}", "basura"]), encoding="utf-8")
                code, output = run_main(["restore-plan", "--snapshot-date", "20261217", "--snapshot-list", str(path)], None)
        finally:
            bk.check_identity = original

        self.assertEqual(code, 0)
        self.assertIn("NO DISPONIBLE: no existe el snapshot daily_20261217_ctl_organization_catalog_datasets", output)
        self.assertIn(f"--target restore_{REF_C}_1", output)
        self.assertIn("--target restore_usuarios_1", output)

    def test_manifiesto_v1_sin_campos_nuevos_ni_sha256_se_acepta(self):
        v1 = {"backup_id": "20261217T010000Z-abcd1234", "timestamp": "2026-12-17T01:00:00+00:00", "tier": "daily",
              "dry_run": False, "missing_required": [], "missing_optional": ["puestos"],
              "items": [{"kind": "ctl", "table": "usuarios", "required": True, "pii": True, "status": "CREATED",
                         "snapshot": f"{bk.PROJECT}.{bk.BACKUP_DATASET}.daily_20261217_ctl_usuarios", "snapshot_rows": 3}]}

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "v1.json")
            Path(path).write_text(json.dumps(v1), encoding="utf-8")
            loaded = bk.load_manifest(path)

        self.assertEqual(loaded, v1)
        self.assertNotIn("schema_version", loaded)

    def test_la_clasificacion_es_por_nombre_no_por_etiqueta(self):
        self.assertEqual(bk.table_class("usuarios"), "E")
        self.assertEqual(bk.table_class("imagenes_pendientes"), "E")
        self.assertEqual(bk.table_class("operaciones_registro_imagen"), "O")
        self.assertEqual(bk.table_class(REF_O), "D")
        self.assertIsNone(bk.table_class(f"ref_ctl_c_{HEX_C}_old"))


class RestoreOrderD12(unittest.TestCase):
    def test_orden_con_las_20_tablas_y_dependencias(self):
        order = bk.RESTORE_ORDER.index

        self.assertEqual(len(bk.RESTORE_ORDER), 20)
        self.assertEqual(set(bk.RESTORE_ORDER), set(bk.ALL_CONTROL_TABLES))
        self.assertLess(order("organizaciones"), order("organization_catalog_datasets"))
        self.assertLess(order("organization_catalog_datasets"), order("usuarios"))
        for child in ("catalog_identity_control", "catalog_field_structure_control", "catalog_reference_reservations", "imagenes_pendientes"):
            self.assertLess(order("catalogos_campos"), order(child))
        self.assertLess(order("imagenes_pendientes"), order("operaciones_registro_imagen"))
        self.assertLess(order("preferencias_catalogo"), order("imagenes_pendientes"))
        self.assertEqual(bk.RESTORE_ORDER[-1], "auditoria")

    def test_las_dinamicas_van_tras_los_controles_de_catalogo_y_antes_de_los_accesos(self):
        full = bk.restore_order([REF_C, REF_O, "ref_ctl_c_malo", REF_C])
        index = full.index

        self.assertEqual(len(full), 22)
        self.assertNotIn("ref_ctl_c_malo", full)
        self.assertLess(index("catalog_field_structure_control"), index(REF_O))
        self.assertLess(index("catalog_reference_reservations"), index(REF_O))
        self.assertLess(index(REF_O), index(REF_C), "primero organizacion, luego catalogo")
        self.assertLess(index(REF_C), index("usuario_organizacion"))
        self.assertEqual(full[-1], "auditoria")

    def test_restore_plan_incluye_las_dinamicas_existentes_con_destino_valido(self):
        existing = {f"daily_20261022_ctl_{t}" for t in bk.CONTROL_TABLES} | {f"daily_20261022_ctl_{REF_C}"}
        steps = {s["tabla"]: s for s in bk.restore_plan("daily", NOW.date(), existing)}

        self.assertEqual(steps[REF_C]["clase"], "D")
        self.assertTrue(steps[REF_C]["opcional"] and steps[REF_C]["disponible"])
        bk.restore_target_guard(steps[REF_C]["destino"])
        self.assertEqual(steps["imagenes_pendientes"]["sensibilidad"], "files")


class IsolatedTestDataset(unittest.TestCase):
    TEST = "catalog_manager_recovery_test_20261218"

    def test_dataset_de_prueba_aceptado_y_todo_queda_dentro(self):
        client = FakeClient(dataset=self.TEST)
        add(client, REF_C, dataset=self.TEST)
        client.tables[f"{bk.PROJECT}.{self.TEST}.manual_20261022_ctl_usuarios"] = SimpleNamespace(
            expires=NOW + timedelta(hours=12))                                                        # snapshot previo, dentro de 24 h
        manifest = bk.Backups(client, apply=True, now=NOW, test_dataset=self.TEST, **QUIET).backup("manual")

        self.assertEqual(bk.test_dataset_guard(self.TEST), self.TEST)
        self.assertEqual(client.listed, [f"{bk.PROJECT}.{self.TEST}"])
        self.assertTrue(manifest["test_mode"])
        self.assertEqual(manifest["unclassified_tables"], [])
        self.assertFalse([i for i in manifest["items"] if i["kind"] == "cat"], "sin tablas de catalogo reales")
        for item in manifest["items"]:
            self.assertTrue(item["source"].startswith(f"{bk.PROJECT}.{self.TEST}."))
            self.assertTrue(item["snapshot"].startswith(f"{bk.PROJECT}.{self.TEST}."))
        for sql in client.ddl:
            self.assertNotIn(f".{bk.CONTROL_DATASET}.", sql)
            self.assertNotIn(bk.BACKUP_DATASET, sql)
            self.assertNotIn("raw_catalogos", sql)
        self.assertEqual(manifest["exit_code"], 0)
        self.assertEqual(bk.restore_target_guard("restore_x_1", self.TEST), f"{bk.PROJECT}.{self.TEST}.restore_x_1")

    def test_dataset_de_prueba_rechazado(self):
        for bad in ("catalog_manager", "catalog_manager_backups", "raw_catalogos", "raw_catalogos_mena", "catalog_manager_dev",
                    "catalog_manager_recovery_test_", "catalog_manager_recovery_test_ABC", "catalog_manager_recovery_test_x.y",
                    "otro", "catalog_manager_recovery_test_x`; DROP", ""):
            with self.subTest(dataset=bad):
                with self.assertRaises(bk.Abort):
                    bk.test_dataset_guard(bad)

                client = FakeClient()
                code, _ = run_main(["backup", "--test-dataset", bad], client)

                self.assertIsInstance(code, str)
                self.assertEqual(client.queries, [])

    def test_los_guardias_de_restore_rechazan_datasets_de_produccion(self):
        for dataset in (bk.CONTROL_DATASET, "raw_catalogos", "catalog_manager_dev"):
            with self.subTest(dataset=dataset):
                with self.assertRaises(bk.Abort):
                    bk.restore_target_guard("restore_usuarios_1", dataset)
                with self.assertRaises(bk.Abort):
                    bk.snapshot_guard("daily_20261022_ctl_usuarios", dataset)


class TestDatasetRetention24h(unittest.TestCase):
    """M15: ninguna tabla NUEVA de la prueba aislada vive mas de 24 h, sea cual sea el nivel, los dias o la repeticion."""

    TEST = "catalog_manager_recovery_test_20261221"
    LIMIT = "2026-10-23 01:00:00 UTC"                  # NOW + 24 h
    SNAPSHOT = "daily_20261022_ctl_usuarios"

    @staticmethod
    def expiries(client):
        return [re.search(r"expiration_timestamp=TIMESTAMP '([^']+)'", q).group(1) for q in client.ddl]

    def expiries_in(self, client):
        return [datetime.strptime(text, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc) for text in self.expiries(client)]

    def backup(self, client=None, tier="daily", **options):
        client = client or FakeClient(dataset=self.TEST)
        lines = []
        manifest = bk.Backups(client, apply=True, now=NOW, log=lines.append, test_dataset=self.TEST).backup(tier, **options)
        return client, manifest, lines

    # -- backup --------------------------------------------------------------------------------------
    def test_todo_snapshot_nuevo_vence_a_las_24_horas_en_cualquier_nivel(self):
        for tier in ("daily", "weekly", "monthly", "manual", "auto"):
            with self.subTest(tier=tier):
                client, manifest, lines = self.backup(tier=tier)

                self.assertTrue(client.ddl)
                self.assertEqual(set(self.expiries(client)), {self.LIMIT})
                self.assertEqual({i["expires"] for i in manifest["items"]}, {self.LIMIT})
                self.assertEqual(manifest["test_retention_limit"], self.LIMIT)
                self.assertEqual(manifest["exit_code"], 0)
                self.assertFalse([i for i in manifest["items"] if i.get("retention_exceeds_limit")])
                self.assertIn("limitada a 24 h", next(l for l in lines if l.startswith("Respaldo ")))

                for ref, table in client.tables.items():                          # lo que BigQuery informaria
                    if ".daily_" in ref or ".weekly_" in ref or ".monthly_" in ref or ".manual_" in ref:
                        self.assertLessEqual(table.expires, NOW + timedelta(hours=24), ref)

    def test_dias_de_datos_personales_solo_acortan_nunca_alargan_el_limite(self):
        for days, expected in ((1, self.LIMIT), (365, self.LIMIT)):
            with self.subTest(days=days):
                client, manifest, _ = self.backup(tier="monthly", pii_retention_days=days)

                self.assertEqual(set(self.expiries(client)), {expected})
                self.assertEqual(manifest["pii_retention_days"], days)

    def test_la_cli_con_nivel_largo_y_datos_personales_tampoco_supera_24_horas(self):
        client = FakeClient(dataset=self.TEST)
        code, _ = run_main(["backup", "--tier", "monthly", "--pii-retention-days", "90", "--test-dataset", self.TEST,
                            "--apply", "--environment", "production"], client)

        self.assertEqual(code, 0)
        self.assertTrue(client.ddl)
        self.assertEqual(len(self.expiries_in(client)), len(client.ddl))
        # La CLI usa el reloj real: todo vence como mucho 24 h despues del momento de la ejecucion.
        self.assertTrue(all(moment <= datetime.now(timezone.utc) + timedelta(hours=24) for moment in self.expiries_in(client)))
        self.assertTrue(all(moment > datetime.now(timezone.utc) + timedelta(hours=23) for moment in self.expiries_in(client)))

    def test_dry_run_planifica_24_horas_y_el_manifiesto_lo_dice(self):
        client = FakeClient(dataset=self.TEST)
        manifest = bk.Backups(client, apply=False, now=NOW, test_dataset=self.TEST, **QUIET).backup("weekly")

        self.assertEqual({i["expires"] for i in manifest["items"]}, {self.LIMIT})
        self.assertEqual(client.ddl, [], "dry-run: no se envia nada")
        self.assertEqual(manifest["test_retention_limit"], self.LIMIT)

    def test_sin_prueba_aislada_la_retencion_del_nivel_no_cambia(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("monthly")

        self.assertIsNone(manifest["test_retention_limit"])
        self.assertEqual({i["expires"] for i in manifest["items"]}, {"2027-10-22 01:00:00 UTC"})
        self.assertNotIn("retencion_de_prueba_excedida", manifest["problems"])

    def test_el_manifiesto_guardado_conserva_limite_y_vencimientos(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "manifest.json")
            self.backup(manifest_path=path)
            saved = bk.load_manifest(path)

        self.assertEqual(saved["test_retention_limit"], self.LIMIT)
        self.assertEqual({i["expires"] for i in saved["items"]}, {self.LIMIT})

    def test_la_proteccion_final_aborta_un_vencimiento_mayor_antes_de_crear(self):
        client = FakeClient(dataset=self.TEST)
        backups = bk.Backups(client, apply=True, now=NOW, test_dataset=self.TEST, **QUIET)
        item = {"kind": "ctl", "table": "usuarios", "class": "E", "required": True, "required_by_flag": False, "pii": True,
                "sensitivity": None, "source": f"{bk.PROJECT}.{self.TEST}.usuarios",
                "snapshot": f"{bk.PROJECT}.{self.TEST}.daily_20261022_ctl_usuarios", "expires": "2026-10-23 01:00:01 UTC"}

        with self.assertRaises(bk.Abort):
            backups.backup_item(item, "daily", False, None, bk.test_retention_limit(NOW))

        self.assertEqual(client.ddl, [])

    def test_si_bigquery_informa_un_vencimiento_mayor_se_marca_incumplimiento(self):
        client = FakeClient(dataset=self.TEST)
        original = client.query

        def ignoring_options(sql, location=None):
            result = original(sql, location=location)

            if sql.startswith("CREATE SNAPSHOT TABLE"):
                client.tables[sql.split("`")[1]].expires = NOW + timedelta(days=30)

            return result

        client.query = ignoring_options
        _, manifest, lines = self.backup(client)

        self.assertEqual(manifest["exit_code"], 2)
        self.assertIn("retencion_de_prueba_excedida", manifest["problems"])
        self.assertTrue(all(i["retention_exceeds_limit"] for i in manifest["items"] if i["status"] == "CREATED"))
        self.assertTrue([l for l in lines if "ATENCION" in l and "24 h" in l])

    # -- repeticion y snapshots existentes -----------------------------------------------------------------
    def test_repetir_el_respaldo_reutiliza_e_informa_el_vencimiento_real(self):
        client, _, _ = self.backup()
        client.queries.clear()
        _, manifest, lines = self.backup(client)

        self.assertEqual(client.ddl, [])
        reused = [i for i in manifest["items"] if i["status"] == "SKIPPED_EXISTS"]

        self.assertEqual({i["status"] for i in manifest["items"]}, {"SKIPPED_EXISTS", "SKIPPED_MISSING_OPTIONAL"})
        self.assertTrue(reused)
        self.assertEqual({i["expires"] for i in reused}, {self.LIMIT})
        self.assertEqual(manifest["exit_code"], 0)

    def test_snapshot_existente_que_excede_24_horas_se_informa_sin_modificarlo_ni_ocultarlo(self):
        for label, expires in (("30 dias", NOW + timedelta(days=30)), ("sin vencimiento", None), ("24 h y un segundo", NOW + timedelta(hours=24, seconds=1))):
            with self.subTest(snapshot=label):
                client = FakeClient(dataset=self.TEST)
                client.tables[f"{bk.PROJECT}.{self.TEST}.{self.SNAPSHOT}"] = SimpleNamespace(expires=expires)
                client.queries.clear()
                _, manifest, lines = self.backup(client)
                item = next(i for i in manifest["items"] if i.get("table") == "usuarios")

                self.assertEqual(item["status"], "SKIPPED_EXISTS")
                self.assertTrue(item["retention_exceeds_limit"])
                self.assertEqual(item["expires"], None if expires is None else bk.timestamp_text(expires))
                self.assertEqual(manifest["exit_code"], 2)
                self.assertIn("retencion_de_prueba_excedida", manifest["problems"])
                self.assertTrue([l for l in lines if "INCUMPLE" in l and self.SNAPSHOT in l])
                self.assertFalse([q for q in client.ddl if self.SNAPSHOT in q and ("DROP" in q or "ALTER" in q)], "no se modifica")
                self.assertFalse([i for i in manifest["items"] if i.get("table") != "usuarios" and i.get("retention_exceeds_limit")])

    def test_incumplimiento_y_datos_personales_se_informan_juntos(self):
        client = FakeClient(dataset=self.TEST)
        client.tables[f"{bk.PROJECT}.{self.TEST}.{self.SNAPSHOT}"] = SimpleNamespace(expires=NOW + timedelta(days=30))
        _, _, lines = self.backup(client, pii_retention_days=7)
        line = next(l for l in lines if l.startswith("  existe") and self.SNAPSHOT in l)

        self.assertIn("--pii-retention-days no modifica", line)
        self.assertIn("INCUMPLE", line)
        self.assertNotIn("drop-restore", line)

    def test_un_snapshot_que_cumple_muestra_su_vencimiento_en_el_log_de_la_prueba(self):
        client, _, _ = self.backup()
        _, _, lines = self.backup(client)
        line = next(l for l in lines if l.startswith("  existe") and self.SNAPSHOT in l)

        self.assertIn(f"vence: {self.LIMIT}", line)

    def test_snapshot_existente_exactamente_en_el_limite_cumple(self):
        client = FakeClient(dataset=self.TEST)
        client.tables[f"{bk.PROJECT}.{self.TEST}.{self.SNAPSHOT}"] = SimpleNamespace(expires=NOW + timedelta(hours=24))
        _, manifest, _ = self.backup(client)

        self.assertEqual(manifest["exit_code"], 0)

    # -- restore --------------------------------------------------------------------------------------------
    def restore_client(self, **metadata):
        client = FakeClient(dataset=self.TEST)
        client.tables[f"{bk.PROJECT}.{self.TEST}.{self.SNAPSHOT}"] = SimpleNamespace(**metadata)
        return client

    def restore(self, client, expire_days=None, apply=True):
        lines = []
        bk.Backups(client, apply=apply, now=NOW, log=lines.append, test_dataset=self.TEST).restore(
            self.SNAPSHOT, "restore_usuarios_1", expire_days=expire_days)
        self.sql_logged = [l for l in lines if "CREATE TABLE" in l]         # tambien en dry-run, donde no se envia nada
        return "\n".join(lines)

    def test_la_restauracion_de_prueba_siempre_lleva_vencimiento_explicito_de_24_horas(self):
        for snapshot_expires in (None, NOW + timedelta(days=30), NOW + timedelta(hours=24)):
            for expire_days in (None, 1):
                for apply in (True, False):
                    with self.subTest(snapshot=snapshot_expires, expire_days=expire_days, apply=apply):
                        client = self.restore_client(expires=snapshot_expires)
                        self.restore(client, expire_days, apply=apply)

                        self.assertEqual(len(self.sql_logged), 1)
                        self.assertIn(f"expiration_timestamp=TIMESTAMP '{self.LIMIT}'", self.sql_logged[0])
                        self.assertEqual(self.expiries(client), [self.LIMIT] if apply else [])

    def test_la_restauracion_de_prueba_no_vive_mas_que_su_snapshot(self):
        client = self.restore_client(expires=NOW + timedelta(hours=6))
        log = self.restore(client, None)

        self.assertEqual(self.expiries(client), ["2026-10-22 07:00:00 UTC"])
        self.assertIn("recortado", log)
        self.assertNotIn("--expire-days None", log)

    def test_la_cli_de_restauracion_de_prueba_tampoco_evade_el_limite(self):
        for extra in ([], ["--expire-days", "1"]):
            with self.subTest(extra=extra):
                client = self.restore_client(expires=datetime.now(timezone.utc) + timedelta(days=30))     # la CLI usa el reloj real
                code, _ = run_main(["restore", "--snapshot", self.SNAPSHOT, "--target", "restore_usuarios_1", *extra,
                                    "--test-dataset", self.TEST, "--apply", "--environment", "production"], client)
                [moment] = self.expiries_in(client)

                self.assertEqual(code, 0)
                self.assertLessEqual(moment, datetime.now(timezone.utc) + timedelta(hours=24))
                self.assertGreater(moment, datetime.now(timezone.utc) + timedelta(hours=23))

    # -- dias invalidos ---------------------------------------------------------------------------------------
    def test_dias_invalidos_se_rechazan_antes_de_enviar_nada(self):
        for days in (0, -1, 31, 1000, True, "7", 1.5):
            with self.subTest(restore=days):
                client = self.restore_client(expires=NOW + timedelta(days=30))

                with self.assertRaises(bk.Abort):
                    self.restore(client, days)

                self.assertEqual(client.ddl, [])

        for days in (0, -1, 366, True, "7", 1.5):
            with self.subTest(pii=days):
                client = FakeClient(dataset=self.TEST)

                with self.assertRaises(bk.Abort):
                    bk.Backups(client, apply=True, now=NOW, test_dataset=self.TEST, **QUIET).backup("daily", pii_retention_days=days)

                self.assertEqual(client.queries, [])

    def test_la_cli_rechaza_dias_invalidos(self):
        for argv in (["backup", "--pii-retention-days", "0"], ["backup", "--pii-retention-days", "-3"], ["backup", "--pii-retention-days", "366"],
                     ["restore", "--snapshot", self.SNAPSHOT, "--target", "restore_usuarios_1", "--expire-days", "0"],
                     ["restore", "--snapshot", self.SNAPSHOT, "--target", "restore_usuarios_1", "--expire-days", "31"]):
            with self.subTest(argv=argv):
                client = self.restore_client(expires=NOW + timedelta(days=30))
                code, _ = run_main([*argv, "--test-dataset", self.TEST, "--apply", "--environment", "production"], client)

                self.assertIsInstance(code, str)
                self.assertEqual(client.ddl, [])


class OperacionesRegistroImagenPii(unittest.TestCase):
    """P03: con E3.2, operaciones_registro_imagen.datos guarda el JSON del registro recibido (datos personales posibles).
    Debe llevar backup_pii=true SIN perder backup_sensitivity=files ni su caracter opcional. Solo dobles y datos ficticios."""

    TABLE = "operaciones_registro_imagen"
    PII_ANTES = {"auditoria", "filtros_guardados", "preferencias_catalogo", "usuario_catalogo", "usuario_organizacion",
                 "usuario_perfil", "usuario_vista", "usuarios"}

    @staticmethod
    def labels(client, table):
        sql = next(q for q in client.ddl if f"_ctl_{table}`" in q)

        return ('("backup_pii","true")' in sql, '("backup_pii","false")' in sql,
                '("backup_sensitivity","files")' in sql, "backup_sensitivity" in sql)

    def test_la_tabla_esta_en_ambas_clasificaciones_y_sigue_siendo_opcional(self):
        self.assertIn(self.TABLE, bk.PII_TABLES)
        self.assertIn(self.TABLE, bk.FILE_SENSITIVE_TABLES)
        self.assertIn(self.TABLE, bk.OPTIONAL_CONTROL_TABLES)
        self.assertNotIn(self.TABLE, bk.CONTROL_TABLES)
        self.assertEqual(bk.table_class(self.TABLE), "O")
        self.assertEqual(bk.sensitivity(self.TABLE), "files")

    def test_pii_tables_solo_cambia_en_esta_tabla(self):
        self.assertEqual(set(bk.PII_TABLES), self.PII_ANTES | {self.TABLE})
        self.assertEqual(len(bk.PII_TABLES), len(set(bk.PII_TABLES)))
        self.assertEqual(set(bk.FILE_SENSITIVE_TABLES), {"imagenes_pendientes", self.TABLE})
        self.assertEqual(len(bk.CONTROL_TABLES), 15)
        self.assertEqual(len(bk.OPTIONAL_CONTROL_TABLES), 5)

    def test_con_la_tabla_presente_el_snapshot_lleva_pii_true_y_sensibilidad_de_archivos(self):
        client = FakeClient()
        add(client, self.TABLE)
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        item = next(i for i in manifest["items"] if i.get("table") == self.TABLE)

        self.assertEqual(self.labels(client, self.TABLE), (True, False, True, True))
        self.assertEqual(item["status"], "CREATED")
        self.assertIs(item["pii"], True)
        self.assertEqual(item["sensitivity"], "files")
        self.assertFalse(item["required"])
        self.assertEqual(manifest["exit_code"], 0)

    def test_tablas_ajenas_conservan_sus_etiquetas(self):
        client = FakeClient()
        add(client, *bk.OPTIONAL_CONTROL_TABLES, REF_C)
        bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        # tabla -> (backup_pii=true, backup_pii=false, backup_sensitivity=files, hay backup_sensitivity)
        expected = {"usuarios": (True, False, False, False), "usuario_perfil": (True, False, False, False),
                    "auditoria": (True, False, False, False), "organizaciones": (False, True, False, False),
                    "catalogos": (False, True, False, False), "catalog_reference_reservations": (False, True, False, False),
                    "imagenes_pendientes": (False, True, True, True), "puestos": (False, True, False, False),
                    REF_C: (False, True, False, False)}

        for table, flags in expected.items():
            with self.subTest(table=table):
                self.assertEqual(self.labels(client, table), flags)

    def test_ausente_sigue_siendo_opcional_y_no_genera_snapshot(self):
        client = FakeClient()
        manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        item = next(i for i in manifest["items"] if i.get("table") == self.TABLE)

        self.assertIn(self.TABLE, manifest["missing_optional"])
        self.assertNotIn(self.TABLE, manifest["missing_required"])
        self.assertFalse(item["required"])
        self.assertNotEqual(item["status"], "CREATED")
        self.assertFalse([q for q in client.ddl if f"_ctl_{self.TABLE}`" in q])
        self.assertEqual(manifest["exit_code"], 0)
        self.assertEqual(run_main(["backup"], FakeClient())[0], 0)

    def test_el_contrato_del_manifiesto_no_cambia(self):
        ausente, presente = FakeClient(), FakeClient()
        add(presente, self.TABLE)
        manifests = [bk.Backups(c, apply=True, now=NOW, **QUIET).backup("auto") for c in (ausente, presente)]
        keys = lambda m: {i["table"]: set(i) for i in m["items"] if i.get("kind") == "ctl"}

        self.assertEqual(set(manifests[0]), set(manifests[1]))
        self.assertEqual(set(keys(manifests[0])), set(keys(manifests[1])))
        self.assertEqual(keys(manifests[0])[self.TABLE], keys(manifests[0])["puestos"])         # ausente: igual que otra opcional ausente
        self.assertEqual(keys(manifests[1])[self.TABLE], keys(manifests[1])["usuarios"])        # presente: igual que otra tabla creada
        self.assertEqual(len(manifests[1]["items"]), len(manifests[0]["items"]))

    def test_el_plan_de_restauracion_marca_pii_y_archivos(self):
        step = next(s for s in bk.restore_plan("daily", NOW.date()) if s["tabla"] == self.TABLE)

        self.assertTrue(step["pii"] and step["opcional"])
        self.assertEqual(step["sensibilidad"], "files")

        code, text = run_main(["restore-plan", "--snapshot-date", "20261022"], FakeClient())
        line = next(l for l in text.splitlines() if f". {self.TABLE} " in l)

        self.assertEqual(code, 0)
        self.assertIn("[datos personales]", line)
        self.assertIn("[rutas de archivo]", line)
        self.assertIn("opcional", line)

    def test_ni_el_manifiesto_ni_el_log_ni_el_sql_contienen_datos_de_la_tabla(self):
        ficticio = "persona.ficticia@ejemplo.invalid"
        client = FakeClient()
        client.tables[ctl(self.TABLE)] = SimpleNamespace(num_rows=2, num_bytes=10, labels={}, datos=ficticio)
        lines = []
        manifest = bk.Backups(client, apply=True, now=NOW, log=lines.append).backup("auto")
        text = json.dumps(manifest, default=str) + "\n".join(map(str, lines)) + "\n".join(client.queries)

        self.assertNotIn(ficticio, text)
        self.assertNotIn("@", text)


class QaActivityLabels(unittest.TestCase):
    """K04: etiqueta de trabajo qa=<actividad> en todas las consultas de D1 cuando se indica una actividad. Solo dobles
    y datos ficticios; sin actividad el envio es identico al anterior (sin configuracion de trabajo)."""

    ACTIVITY = "k04-s_20261219"

    class LabelClient(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.configs = []                      # un elemento por consulta: job_config enviado o None

        def query(self, sql, location=None, job_config=None):
            self.configs.append(job_config)

            return super().query(sql, location=location)

    @staticmethod
    def complete(client):
        for table in client.tables.values():
            for name, value in (("schema", []), ("time_partitioning", None), ("clustering_fields", None)):
                if not hasattr(table, name):
                    setattr(table, name, value)

    def full_cycle(self, qa=None):
        """backup con hash, list, restore, verify y drop-restore sobre un doble; devuelve el cliente."""

        client = self.LabelClient()
        add(client, REF_C)
        backups = bk.Backups(client, apply=True, now=NOW, qa_activity=qa, **QUIET)
        manifest = backups.backup("manual", with_hash=True)
        snapshot = next(i["snapshot"] for i in manifest["items"] if i.get("table") == "usuarios").split(".")[-1]
        backups.list()
        backups.restore(snapshot, "restore_usuarios")
        self.complete(client)
        backups.verify(snapshot, "restore_usuarios")
        backups.drop_restore("restore_usuarios")

        return client

    def test_con_actividad_todos_los_trabajos_llevan_solo_la_etiqueta_qa(self):
        client = self.full_cycle(self.ACTIVITY)

        self.assertGreaterEqual(len(client.configs), 40)
        self.assertEqual(len(client.configs), len(client.queries))

        for config in client.configs:
            self.assertEqual(config.labels, {"qa": self.ACTIVITY})

    def test_sin_actividad_no_se_envia_configuracion_de_trabajo(self):
        client = self.full_cycle(None)

        self.assertGreaterEqual(len(client.configs), 40)
        self.assertTrue(all(config is None for config in client.configs))

    def test_el_sql_y_las_etiquetas_de_tabla_son_identicos_con_y_sin_actividad(self):
        sin, con = self.full_cycle(None), self.full_cycle(self.ACTIVITY)

        self.assertEqual(sin.queries, con.queries)
        self.assertTrue(any('("backup_pii","true")' in q for q in con.queries))
        self.assertTrue(all(self.ACTIVITY not in q for q in con.queries), "la actividad solo va en la etiqueta del trabajo")

    def test_el_dry_run_tambien_etiqueta_la_consulta_de_catalogos(self):
        client = self.LabelClient()
        bk.Backups(client, apply=False, now=NOW, qa_activity=self.ACTIVITY, **QUIET).backup("manual")

        self.assertEqual(len(client.configs), 1)
        self.assertEqual(client.configs[0].labels, {"qa": self.ACTIVITY})

    def test_el_manifiesto_y_el_resultado_no_cambian_con_la_actividad(self):
        def run(qa):
            client = self.LabelClient()
            add(client, REF_C)

            return bk.Backups(client, apply=True, now=NOW, qa_activity=qa, **QUIET).backup("manual", with_hash=True)

        sin, con = run(None), run(self.ACTIVITY)
        strip = lambda m: {k: v for k, v in m.items() if k not in ("backup_id", "timestamp")}

        self.assertEqual(strip(sin), strip(con))
        self.assertEqual(set(con), set(sin))

    def test_valores_validos_en_los_limites(self):
        for value in ("a", "0", "k04", "a" * 63, "k04-s_1"):
            with self.subTest(value=value):
                self.assertEqual(bk.qa_activity_guard(value), value)

        self.assertIsNone(bk.qa_activity_guard(None))

    def test_valores_invalidos_se_rechazan_sin_repetir_el_valor(self):
        invalid = ["", "A", "-k04", "_k04", "a" * 64, "con espacio", "a.b", "persona@example.invalid", "token=abc123",
                   "ruta/x", "nombre\u00f1", "k04\n", 5, ["k04"]]

        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(bk.Abort) as caught:
                    bk.Backups(self.LabelClient(), qa_activity=value)

                if isinstance(value, str) and len(value) > 3:
                    self.assertNotIn(value, str(caught.exception))

    def test_cli_etiqueta_con_la_opcion_y_rechaza_valores_invalidos_sin_tocar_el_cliente(self):
        client = self.LabelClient()
        code, _ = run_main(["backup", "--apply", "--environment", "production", "--qa-activity", self.ACTIVITY], client)

        self.assertEqual(code, 0)
        self.assertTrue(client.configs and all(c.labels == {"qa": self.ACTIVITY} for c in client.configs))

        bad = self.LabelClient()
        code, output = run_main(["backup", "--apply", "--environment", "production", "--qa-activity", "Persona@Example.invalid"], bad)

        self.assertNotEqual(code, 0)
        self.assertEqual((bad.queries, bad.configs), ([], []))
        self.assertNotIn("Persona", output)

    def test_cli_usa_la_variable_de_entorno_y_la_opcion_manda(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {bk.QA_ENV_VAR: "desde-entorno"}):
            env_client, flag_client, empty_client = self.LabelClient(), self.LabelClient(), self.LabelClient()
            run_main(["backup"], env_client)
            run_main(["backup", "--qa-activity", "desde-opcion"], flag_client)

            self.assertEqual({c.labels["qa"] for c in env_client.configs}, {"desde-entorno"})
            self.assertEqual({c.labels["qa"] for c in flag_client.configs}, {"desde-opcion"})

        with mock.patch.dict(os.environ, {bk.QA_ENV_VAR: ""}):
            run_main(["backup"], empty_client)

            self.assertTrue(all(c is None for c in empty_client.configs))

        with mock.patch.dict(os.environ, {bk.QA_ENV_VAR: "Invalida@x"}):
            code, _ = run_main(["backup"], self.LabelClient())

            self.assertNotEqual(code, 0)

    def test_la_prueba_aislada_conserva_su_alcance_con_actividad(self):
        dataset = "catalog_manager_recovery_test_20261219"
        client = self.LabelClient(dataset=dataset)
        add(client, "organizaciones", dataset=dataset)
        manifest = bk.Backups(client, apply=True, now=NOW, test_dataset=dataset, qa_activity=self.ACTIVITY, **QUIET).backup("manual")

        self.assertTrue(manifest["test_mode"])
        self.assertTrue(all(c.labels == {"qa": self.ACTIVITY} for c in client.configs))
        self.assertTrue(all(dataset in q for q in client.ddl))


class SafetyRegressions(unittest.TestCase):
    def test_apply_sin_environment_production_se_rechaza(self):
        for argv in (["backup", "--apply"], ["backup", "--apply", "--environment", "dev"],
                     ["backup", "--apply", "--test-dataset", "catalog_manager_recovery_test_x"]):
            with self.subTest(argv=argv):
                client = FakeClient()
                code, _ = run_main(argv, client)

                self.assertIsInstance(code, str)
                self.assertEqual(client.queries, [])

    def test_restore_hacia_catalog_manager_o_sin_prefijo_restore_bloqueado(self):
        for target in ("catalog_manager.usuarios", "usuarios", f"{bk.PROJECT}.{bk.CONTROL_DATASET}.restore_x", "restore_x.y"):
            with self.subTest(target=target):
                client = FakeClient()
                client.tables[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.daily_20261022_ctl_usuarios"] = SimpleNamespace()
                code, _ = run_main(["restore", "--snapshot", "daily_20261022_ctl_usuarios", "--target", target,
                                    "--apply", "--environment", "production"], client)

                self.assertIsInstance(code, str)
                self.assertEqual(client.ddl, [])

    def test_etiquetas_backup_pii_y_backup_sensitivity(self):
        client = FakeClient()
        add(client, "operaciones_registro_imagen", REF_C)
        bk.Backups(client, apply=True, now=NOW, **QUIET).backup("auto")
        sql = lambda t: next(q for q in client.ddl if f"_ctl_{t}`" in q)

        for table in ("imagenes_pendientes", "operaciones_registro_imagen"):
            self.assertIn('("backup_sensitivity","files")', sql(table))
        self.assertIn('("backup_pii","false")', sql("imagenes_pendientes"))
        self.assertIn('("backup_pii","true")', sql("operaciones_registro_imagen"))      # E3.2: `datos` puede contener datos personales
        for table in ("usuarios", "organizaciones", "catalog_identity_control", REF_C):
            self.assertNotIn("backup_sensitivity", sql(table))
        self.assertIn('("backup_pii","true")', sql("usuarios"))
        self.assertIn('("backup_pii","false")', sql(REF_C))

    def test_salidas_del_cli_sin_arroba_ni_valores_de_filas(self):
        client = FakeClient()
        add(client, REF_C)
        code, output = run_main(["backup", "--apply", "--environment", "production", "--with-hash"], client)

        self.assertEqual(code, 0)
        self.assertNotIn("@", output)
        self.assertFalse([q for q in client.queries if q.startswith("SELECT") and "TO_JSON_STRING(t))) AS h" not in q
                          and "SELECT catalogo_id" not in q], "solo conteos/hash y la lista de catalogos")


class RetentionOptions(unittest.TestCase):
    """PR 35: --expire-days y --pii-retention-days nunca alargan la retencion ni afirman vencimientos no comprobados."""

    TEST = "catalog_manager_recovery_test_20261221"
    SNAPSHOT = "daily_20261022_ctl_usuarios"

    def restore_client(self, dataset=None, **metadata):
        client = FakeClient()
        client.tables[f"{bk.PROJECT}.{dataset or bk.BACKUP_DATASET}.{self.SNAPSHOT}"] = SimpleNamespace(**metadata)
        return client

    def restore(self, client, expire_days, apply=True, test_dataset=None):
        lines = []
        backups = bk.Backups(client, apply=apply, now=NOW, log=lines.append, test_dataset=test_dataset)
        backups.restore(self.SNAPSHOT, "restore_usuarios_1", expire_days=expire_days)
        return "\n".join(lines)

    @staticmethod
    def expiry(sql):
        found = re.search(r"expiration_timestamp=TIMESTAMP '([^']+)'", sql)
        return found.group(1) if found else None

    def expiry_of(self, client, table):
        return self.expiry(next(q for q in client.ddl if f"_ctl_{table}`" in q))

    def assert_days_from_now(self, value, days, before, after):
        moment = datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
        self.assertGreaterEqual(moment, before.replace(microsecond=0) + timedelta(days=days))
        self.assertLessEqual(moment, after + timedelta(days=days))

    # -- --expire-days ---------------------------------------------------------------------------
    def test_prueba_aislada_no_admite_alargar_las_24_horas(self):
        for days in (2, 30):
            for apply in (True, False):
                with self.subTest(days=days, apply=apply):
                    client = self.restore_client(self.TEST)
                    with self.assertRaises(bk.Abort):
                        self.restore(client, days, apply=apply, test_dataset=self.TEST)
                    self.assertEqual(client.queries, [])

        client = self.restore_client(self.TEST)
        code, _ = run_main(["restore", "--snapshot", self.SNAPSHOT, "--target", "restore_usuarios_1", "--expire-days", "2",
                            "--test-dataset", self.TEST, "--apply", "--environment", "production"], client)
        self.assertIsInstance(code, str)
        self.assertEqual(client.queries, [])

    def test_prueba_aislada_admite_1_dia_y_sin_la_opcion_fija_24_horas(self):
        client = self.restore_client(self.TEST)
        self.restore(client, 1, test_dataset=self.TEST)
        self.assertEqual(self.expiry(client.ddl[0]), "2026-10-23 01:00:00 UTC")

        # Sin la opcion, la prueba aislada fija igualmente un vencimiento explicito de 24 h (no depende del valor por defecto del dataset).
        client = self.restore_client(self.TEST)
        self.restore(client, None, test_dataset=self.TEST)
        self.assertEqual(self.expiry(client.ddl[0]), "2026-10-23 01:00:00 UTC")

    def test_la_copia_nunca_vence_despues_que_su_snapshot(self):
        client = self.restore_client(expires=NOW + timedelta(days=3))
        log = self.restore(client, 7)

        self.assertEqual(self.expiry(client.ddl[0]), "2026-10-25 01:00:00 UTC")
        self.assertIn("recortado", log)
        self.assertIn("2026-10-25 01:00:00 UTC", log)

    def test_sin_recorte_cuando_el_snapshot_dura_lo_mismo_o_mas(self):
        for snapshot_days in (7, 30):
            with self.subTest(snapshot_days=snapshot_days):
                client = self.restore_client(expires=NOW + timedelta(days=snapshot_days))
                log = self.restore(client, 7)

                self.assertEqual(self.expiry(client.ddl[0]), "2026-10-29 01:00:00 UTC")
                self.assertNotIn("recortado", log)
                self.assertNotIn("Dry-run", log)

    def test_sin_expire_days_la_copia_no_recibe_el_vencimiento_del_snapshot(self):
        client = self.restore_client(expires=NOW + timedelta(days=3))
        self.restore(client, None)

        self.assertNotIn("OPTIONS", client.ddl[0])

    def test_dry_run_no_consulta_el_snapshot_y_avisa_que_puede_recortarse(self):
        client = self.restore_client()
        client.errors[f"{bk.PROJECT}.{bk.BACKUP_DATASET}.{self.SNAPSHOT}"] = RuntimeError("no debe consultarse")

        self.assertIn("con --apply la copia no vencera despues", self.restore(client, 7, apply=False))
        self.assertNotIn("con --apply", self.restore(client, None, apply=False))
        self.assertEqual(client.ddl, [])

    def test_restore_de_un_snapshot_inexistente_aborta(self):
        for days in (None, 7):
            with self.subTest(days=days):
                client = FakeClient()
                with self.assertRaises(bk.Abort):
                    self.restore(client, days)
                self.assertEqual(client.ddl, [])

    def test_limites_de_expire_days_por_cli(self):
        argv = ["restore", "--snapshot", self.SNAPSHOT, "--target", "restore_usuarios_1", "--apply", "--environment", "production"]

        for days in (1, 30):
            with self.subTest(days=days):
                client = self.restore_client()
                before = datetime.now(timezone.utc)
                self.assertEqual(run_main(argv + ["--expire-days", str(days)], client)[0], 0)
                self.assert_days_from_now(self.expiry(client.ddl[0]), days, before, datetime.now(timezone.utc))

        for days in (-1, 0, 31):
            with self.subTest(days=days):
                client = self.restore_client()
                self.assertIsInstance(run_main(argv + ["--expire-days", str(days)], client)[0], str)
                self.assertEqual(client.queries, [])

    # -- --pii-retention-days --------------------------------------------------------------------
    def test_limites_de_pii_retention_days_por_cli(self):
        for days in (1, 365):
            with self.subTest(days=days):
                self.assertEqual(run_main(["backup", "--pii-retention-days", str(days)], FakeClient())[0], 0)

        for days in (-1, 0, 366):
            with self.subTest(days=days):
                client = FakeClient()
                self.assertIsInstance(run_main(["backup", "--pii-retention-days", str(days)], client)[0], str)
                self.assertEqual(client.queries, [])

    def test_la_opcion_llega_del_cli_al_sql_y_al_manifiesto(self):
        client = FakeClient()

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "manifest.json")
            before = datetime.now(timezone.utc)
            code, _ = run_main(["backup", "--apply", "--environment", "production", "--tier", "monthly",
                                "--pii-retention-days", "7", "--manifest", path], client)
            after = datetime.now(timezone.utc)
            manifest = bk.load_manifest(path)

        self.assertEqual(code, 0)
        self.assertEqual(manifest["pii_retention_days"], 7)
        self.assert_days_from_now(self.expiry_of(client, "usuarios"), 7, before, after)
        self.assert_days_from_now(self.expiry_of(client, "organizaciones"), 365, before, after)

        for item in manifest["items"]:
            if item["status"] == "CREATED":
                self.assertIn(f"TIMESTAMP '{item['expires']}'", next(q for q in client.ddl if f"`{item['snapshot']}`" in q))

    def test_la_cabecera_del_log_dice_la_retencion_realmente_usada(self):
        def header(**options):
            lines = []
            bk.Backups(FakeClient(), now=NOW, log=lines.append).backup("daily", **options)
            return next(line for line in lines if line.startswith("Respaldo ")).split(" | ", 1)[1]

        plain = header()

        self.assertIn("retencion=30 dias | ", plain)
        self.assertNotIn("datos personales", plain)
        self.assertIn("retencion=30 dias (datos personales: 29 dias, solo en snapshots nuevos) | ",
                      header(pii_retention_days=29))

        for days in (30, 90):          # no acorta: la retencion del nivel es la que se usa
            with self.subTest(days=days):
                self.assertEqual(header(pii_retention_days=days), plain)

    # -- snapshots que ya existian y vencimientos no comprobados ---------------------------------
    def repeated(self, metadata, **options):
        """Respalda dos veces; antes de la segunda fija los metadatos de los snapshots ya creados."""

        client = FakeClient()
        bk.Backups(client, apply=True, now=NOW, **QUIET).backup("daily")

        for ref, table in client.tables.items():
            if f".{bk.BACKUP_DATASET}." in ref:
                for name, value in metadata.items():
                    setattr(table, name, value)

        client.queries.clear()
        lines = []

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "manifest.json")
            bk.Backups(client, apply=True, now=NOW, log=lines.append).backup("daily", manifest_path=path, **options)
            manifest = bk.load_manifest(path)

        self.assertEqual(client.ddl, [])
        skipped = {i["table"]: i for i in manifest["items"] if i["status"] == "SKIPPED_EXISTS" and i["kind"] == "ctl"}
        return skipped, lines

    def test_snapshot_existente_registra_su_vencimiento_real_y_no_el_pedido(self):
        skipped, lines = self.repeated({"expires": NOW + timedelta(days=30)}, pii_retention_days=7)

        self.assertEqual({i["expires"] for i in skipped.values()}, {"2026-11-21 01:00:00 UTC"})
        self.assertNotIn("2026-10-29", "\n".join(lines))

        for table, item in skipped.items():
            with self.subTest(table=table):
                line = next(l for l in lines if l.startswith("  existe") and item["snapshot"] in l)
                if item["pii"]:
                    self.assertIn("no modifica snapshots ya creados; vence: 2026-11-21 01:00:00 UTC", line)
                else:
                    self.assertTrue(line.endswith(item["snapshot"]), line)

    def test_snapshot_existente_sin_vencimiento_legible_queda_como_no_comprobado(self):
        skipped, lines = self.repeated({"expires": None}, pii_retention_days=7)      # el doble ya no omite el atributo: se anula

        self.assertEqual({i["expires"] for i in skipped.values()}, {None})
        self.assertIn("vence: no comprobado", next(l for l in lines if "_ctl_usuarios" in l and l.startswith("  existe")))

    def test_snapshot_existente_sin_la_opcion_informa_su_vencimiento_real(self):
        skipped, lines = self.repeated({"expires": NOW + timedelta(days=5)})

        # M15: tambien sin --pii-retention-days se informa el vencimiento REAL del snapshot reutilizado, no el planificado.
        self.assertEqual({i["expires"] for i in skipped.values()}, {"2026-10-27 01:00:00 UTC"})
        self.assertFalse([l for l in lines if "sin cambios" in l])
        self.assertFalse([i for i in skipped.values() if i.get("retention_exceeds_limit")])

    def test_lo_que_no_se_creo_no_afirma_un_vencimiento(self):
        def run(**options):
            client = FakeClient()
            client.query_errors.append(("_ctl_usuarios`", Forbidden("403")))                       # falla al crear
            client.errors[f"{bk.PROJECT}.{bk.CONTROL_DATASET}.auditoria"] = Forbidden("403")        # falla al leer
            manifest = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("daily", **options)
            return {i["table"]: i for i in manifest["items"] if i["kind"] == "ctl"}

        items = run(pii_retention_days=7)

        for table in ("usuarios", "auditoria", "puestos"):          # no creado, ilegible, ausente
            with self.subTest(table=table):
                self.assertIsNone(items[table]["expires"])

        self.assertEqual(items["usuario_catalogo"]["expires"], "2026-10-29 01:00:00 UTC")
        self.assertEqual(run()["usuarios"]["expires"], "2026-11-21 01:00:00 UTC", "sin la opcion, como antes")

    def test_dry_run_conserva_los_vencimientos_planificados(self):
        manifest = bk.Backups(FakeClient(), now=NOW, **QUIET).backup("daily", pii_retention_days=7)
        planned = {i["table"]: i["expires"] for i in manifest["items"] if i["status"] == "PLANNED" and i["kind"] == "ctl"}

        self.assertEqual(planned["usuarios"], "2026-10-29 01:00:00 UTC")
        self.assertEqual(planned["organizaciones"], "2026-11-21 01:00:00 UTC")

    def test_creado_con_fallo_posterior_conserva_el_vencimiento_enviado(self):
        class Unreadable(FakeClient):
            def get_table(self, ref):
                if ref.endswith("_ctl_usuarios") and ref in self.tables:
                    raise RuntimeError("fallo al releer")
                return super().get_table(ref)

        manifest = bk.Backups(Unreadable(), apply=True, now=NOW, **QUIET).backup("daily", pii_retention_days=7)
        item = next(i for i in manifest["items"] if i.get("table") == "usuarios")

        self.assertEqual((item["status"], item["snapshot_created"]), ("FAILED", True))
        self.assertEqual(item["expires"], "2026-10-29 01:00:00 UTC")

    def test_respaldo_cortado_no_afirma_vencimientos_de_lo_pendiente(self):
        client = FakeClient()
        client.query_errors.append(("_ctl_catalogos`", KeyboardInterrupt()))

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "manifest.json")
            with self.assertRaises(KeyboardInterrupt):
                bk.Backups(client, apply=True, now=NOW, **QUIET).backup("daily", pii_retention_days=7, manifest_path=path)
            manifest = bk.load_manifest(path)

        pending = [i for i in manifest["items"] if i["status"] == "PENDING"]

        self.assertTrue(pending)
        self.assertEqual({i["expires"] for i in pending}, {None})


class ReviewFindings(unittest.TestCase):
    """Hallazgos de la revision independiente del 22-12-2026."""

    ORG = "11111111-2222-3333-4444-555555555555"
    TABLE = "base-maestra-huerpel.raw_catalogos.catalogo_asesores"

    def backup(self, client, **options):
        return bk.Backups(client, now=NOW, **QUIET).backup("auto", **options)

    def missing(self, events=0, declared=True, error=None):
        """Respaldo con la tabla del catalogo ausente; `events` es lo que responde la auditoria."""

        class Audit(FakeClient):
            def query(self, sql, location=None):
                if sql.startswith("SELECT COUNT(1) AS eventos"):
                    self.queries.append(sql)

                    if error:
                        raise error

                    return SimpleNamespace(result=lambda: [{"eventos": events}])

                return super().query(sql, location)

        client = Audit()
        del client.tables[self.TABLE]

        return client, self.backup(client, uninitialized=[CAT_ID] if declared else [])

    def test_catalogo_declarado_y_sin_rastro_queda_exento(self):
        client, manifest = self.missing()
        entry = manifest["catalogs_skipped"][0]

        self.assertEqual((entry["reason"], entry["catalogo_id"], entry["table_events"]), ("NOT_INITIALIZED", CAT_ID, 0))
        self.assertEqual((manifest["problems"], manifest["exit_code"], manifest["uninitialized_declared"]), ([], 0, [CAT_ID]))
        statement = next(q for q in client.queries if q.startswith("SELECT COUNT(1)"))
        self.assertIn(f"catalogo_id = '{CAT_ID}'", statement)
        self.assertIn("'IMPORT_CATALOG_FROM_FILE'", statement)

        for action in ("ENTITY_CREATED", "VERSION_CREATED", "UPDATE_RECORD", "DELETE_CATALOG_TABLE_DELETED"):
            self.assertIn(f"'{action}'", statement)

        from app.services.audit_service import AuditAction

        self.assertLessEqual(set(bk.TABLE_EVIDENCE_ACTIONS), {action.value for action in AuditAction})

    def test_tabla_ausente_no_exenta_deja_el_respaldo_incompleto(self):
        cases = {"sin declarar": ({"declared": False}, "UNDETERMINED"), "existio": ({"events": 2}, "EXPECTED"),
                 "existio sin declarar": ({"events": 1, "declared": False}, "EXPECTED"), "auditoria sin permiso": ({"error": Forbidden("no")}, "UNDETERMINED"),
                 "auditoria caida": ({"error": HttpError(500)}, "UNDETERMINED")}

        for name, (options, reason) in cases.items():
            with self.subTest(name=name):
                _, manifest = self.missing(**options)

                self.assertEqual(manifest["catalogs_skipped"][0]["reason"], reason)
                self.assertEqual((manifest["problems"], manifest["complete"], manifest["exit_code"]), (["catalogos_sin_tabla"], False, 2))

    def test_error_al_comprobar_la_tabla_no_cuenta_como_inexistencia(self):
        client = FakeClient()
        client.errors[self.TABLE] = Forbidden("no")
        manifest = self.backup(client, uninitialized=[CAT_ID])

        self.assertEqual(manifest["catalogs_skipped"], [])
        self.assertEqual(manifest["catalog_errors"][0]["status"], "FORBIDDEN")
        self.assertEqual(manifest["exit_code"], 2)

    def test_declaracion_invalida_aborta(self):
        with self.assertRaises(bk.Abort):
            self.backup(FakeClient(), uninitialized=["x' OR 1=1"])

    def test_tabla_existente_sin_etiquetas_deja_el_respaldo_incompleto(self):
        client = FakeClient()
        client.tables[self.TABLE].labels = {}
        manifest = self.backup(client)

        self.assertEqual(manifest["catalogs_skipped"], [{"source": self.TABLE, "catalogo_id": CAT_ID, "reason": "UNMANAGED"}])
        self.assertEqual(manifest["problems"], ["catalogos_sin_administrar"])
        self.assertEqual(manifest["exit_code"], 2)

    def test_catalogo_protegido_exige_tambien_el_control_de_su_organizacion(self):
        client = FakeClient(catalogs=[{"catalogo_id": CAT_ID, "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos",
                                       "tabla_bigquery": "catalogo_asesores", "organizacion_id": self.ORG, "proteccion_estado": "PROTEGIDO"}])
        add(client, CAT_CONTROL)
        organization = f"ref_ctl_o_{self.ORG.replace('-', '')}"

        self.assertEqual(self.backup(client)["missing_reference_controls"], [organization])

        add(client, organization)
        self.assertEqual(self.backup(client)["exit_code"], 0)

    def test_sin_esquema_legible_de_catalogos_el_respaldo_no_es_completo(self):
        client = FakeClient()
        client.errors[ctl("catalogos")] = HttpError(500)
        manifest = self.backup(client)

        self.assertIn("catalogos (esquema)", [e["source"] for e in manifest["catalog_errors"]])
        self.assertIn("catalogos_incompletos", manifest["problems"])
        self.assertEqual(manifest["exit_code"], 2)

    def test_un_snapshot_ya_existente_informa_sus_propias_filas(self):
        client = FakeClient()
        first = bk.Backups(client, apply=True, now=NOW, **QUIET).backup("manual")
        snapshot = next(i["snapshot"] for i in first["items"] if i["source"] == self.TABLE)
        client.tables[snapshot] = SimpleNamespace(num_rows=10, num_bytes=1, labels={}, expires=None)
        client.tables[self.TABLE].num_rows = 99
        lines = []
        second = bk.Backups(client, apply=True, now=NOW, log=lines.append).backup("manual")
        item = next(i for i in second["items"] if i["source"] == self.TABLE)

        self.assertEqual((item["status"], item["rows"], item["snapshot_rows"]), ("SKIPPED_EXISTS", 99, 10))
        self.assertTrue(any("NO se volvieron a copiar" in line for line in lines))

    def test_un_corte_al_escribir_el_manifiesto_no_deja_un_archivo_truncado(self):
        import os
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "manifiesto.json")
            bk.write_manifest({"items": []}, path)

            with mock.patch.object(bk.json, "dump", side_effect=OSError("disco lleno")), self.assertRaises(OSError):
                bk.write_manifest({"items": [1]}, path)

            self.assertEqual(bk.load_manifest(path), {"items": []})

class Cut(BaseException):
    """Corte del proceso: ni siquiera un `except Exception` lo atrapa."""


class NotFoundDataset(Exception):
    code = 404


class InitClient:
    """Solo datasets. `defaults=True` simula que el alta anadiera igualmente los accesos por defecto; `cut` corta en `create_before`, `create_after`, `update_before` o `update_after`."""

    def __init__(self, dataset=None, defaults=False, cut=None):
        self.dataset, self.defaults, self.cut, self.writes = dataset, defaults, cut, []

    def _cut(self, point):
        if self.cut == point:
            self.cut = None
            raise Cut(point)

    def get_dataset(self, ref):
        if self.dataset is None:
            raise NotFoundDataset(ref)

        return SimpleNamespace(access_entries=list(self.dataset.access_entries), labels=dict(self.dataset.labels))

    def create_dataset(self, dataset):
        self._cut("create_before")
        entries = list(dataset.access_entries) + (list(PROJECT_DEFAULTS) if self.defaults else [])
        self.dataset = SimpleNamespace(access_entries=entries, labels=dict(dataset.labels))
        self.writes.append("create")
        self._cut("create_after")

        return self.get_dataset(None)

    def update_dataset(self, dataset, fields):
        self._cut("update_before")
        assert fields == ["access_entries", "labels"]
        self.dataset = SimpleNamespace(access_entries=list(dataset.access_entries), labels={k: v for k, v in dataset.labels.items() if v is not None})
        self.writes.append("update")
        self._cut("update_after")


def access(role, kind, who):
    return SimpleNamespace(role=role, entity_type=kind, entity_id=who)


PROJECT_DEFAULTS = (access("WRITER", "specialGroup", "projectWriters"), access("READER", "specialGroup", "projectReaders"))
FOREIGN = access("READER", "userByEmail", "auditor@example.test")


class InitAccess(unittest.TestCase):
    def init(self, client, apply=True):
        bk.Backups(client, apply=apply, now=NOW, **QUIET).init()

    def who(self, client):
        return sorted(e.entity_id for e in client.dataset.access_entries)

    def test_el_alta_ya_lleva_solo_los_accesos_definitivos(self):
        client = InitClient()
        self.init(client)

        self.assertEqual(self.who(client), sorted(["projectOwners", bk.ACCOUNT]))
        self.assertNotIn(bk.INIT_MARK, client.dataset.labels)

    def test_un_corte_en_cada_limite_no_deja_lectores_tras_repetir(self):
        for defaults in (False, True):
            for point in ("create_before", "create_after", "update_before", "update_after"):
                with self.subTest(point=point, defaults=defaults):
                    client = InitClient(defaults=defaults, cut=point)

                    with self.assertRaises(Cut):
                        self.init(client)

                    if not defaults and client.dataset is not None:
                        self.assertEqual(self.who(client), sorted(["projectOwners", bk.ACCOUNT]))

                    self.init(client)
                    self.init(client)

                    self.assertEqual(self.who(client), sorted(["projectOwners", bk.ACCOUNT]))
                    self.assertNotIn(bk.INIT_MARK, client.dataset.labels)

    def test_recuperar_conserva_los_accesos_ajenos(self):
        client = InitClient(SimpleNamespace(access_entries=[*PROJECT_DEFAULTS, FOREIGN], labels={bk.INIT_MARK: "pending", "equipo": "bi"}))
        self.init(client)

        self.assertEqual(client.dataset.access_entries, [FOREIGN])
        self.assertEqual(client.dataset.labels, {"equipo": "bi"})

    def test_sin_marca_propia_no_se_modifica_y_se_avisa(self):
        client = InitClient(SimpleNamespace(access_entries=[*PROJECT_DEFAULTS], labels={"managed_by": "catalog-manager-backups"}))

        with self.assertRaises(bk.Abort):
            self.init(client)

        self.assertEqual(client.writes, [])

    def test_dataset_sano_o_dry_run_no_escriben(self):
        healthy = InitClient(SimpleNamespace(access_entries=[FOREIGN], labels={}))
        pending = InitClient(SimpleNamespace(access_entries=[*PROJECT_DEFAULTS], labels={bk.INIT_MARK: "pending"}))
        missing = InitClient()

        for client in (healthy, pending, missing):
            self.init(client, apply=client is healthy)
            self.assertEqual(client.writes, [])


if __name__ == "__main__":
    unittest.main()

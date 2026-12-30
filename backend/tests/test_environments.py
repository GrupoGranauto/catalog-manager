"""A-21: separacion DEV / PROD. Sin red: ningun recurso real se toca."""

import ftplib
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pydantic import ValidationError

from app import environments as env
from app.config import Settings, settings as active_settings
from app.services.bq_policy import GovernedClient

BACKEND = Path(__file__).resolve().parent.parent
SCRIPT_ENV = Path(__file__).resolve().parents[2] / "scripts" / "_environment.py"

DEV = dict(environment="development", catalog_manager_dataset="catalog_manager_dev", ftp_host="localhost",
           ftp_user="u", ftp_password="p")
PROD = dict(environment="production", catalog_manager_dataset="catalog_manager", ftp_host="ftp.example.com",
            ftp_user="u", ftp_password="p", cors_origins="https://catalogos.example.com")

PROD_TABLE = "base-maestra-gn.catalog_manager.usuarios"
PROD_CATALOG = "base-maestra-huerpel.raw_catalogos.nis_capturistas"
DEV_TABLE = "base-maestra-gn.catalog_manager_dev.usuarios"
DEV_CATALOG = "base-maestra-gn.raw_catalogos_dev.demo"


def build(**values):
    return Settings(_env_file=None, **values)


class Inner:
    """Doble del cliente de BigQuery: registra si algo llego a salir."""

    def __init__(self):
        self.calls = []

    def query(self, sql, job_config=None, **kwargs):
        self.calls.append(sql)
        return SimpleNamespace(result=lambda: [])

    def get_table(self, ref, *a, **k):
        self.calls.append(ref)
        return SimpleNamespace()


def governed(settings):
    inner = Inner()
    client = GovernedClient(inner, settings.catalog_manager_dataset,
                            sql_guard=lambda sql: env.check_sql(settings, sql),
                            ref_guard=lambda ref: env.check_table_ref(settings, ref))

    return client, inner


# ---------------------------------------------------------------------------
# 1) La suite corre en TEST, aislada
# ---------------------------------------------------------------------------
class SuiteIsolation(unittest.TestCase):
    def test_la_suite_corre_en_test_y_no_lee_el_env_real(self):
        self.assertIs(active_settings.environment, env.Environment.TEST)
        self.assertTrue(active_settings.is_test)
        self.assertFalse(active_settings.is_production)
        self.assertIsNone(Settings.model_config["env_file"])

    def test_un_cliente_real_de_bigquery_falla_antes_de_la_red(self):
        from google.cloud.bigquery import client as bigquery_client       # la clase real, no un doble

        with self.assertRaises(env.RealResourceInTest):
            bigquery_client.Client.query(object(), "SELECT 1")

        with self.assertRaises(env.RealResourceInTest):
            bigquery_client.Client.get_table(object(), "p.d.t")

    def test_un_ftp_real_falla_antes_de_la_red(self):
        with self.assertRaises(env.RealResourceInTest):
            ftplib.FTP().connect("ftp.example.com")

    def test_un_doble_que_reemplaza_la_clase_sigue_funcionando(self):
        with mock.patch("google.cloud.bigquery.Client") as client:
            client.return_value.query.return_value = "ok"

            from google.cloud import bigquery

            self.assertEqual(bigquery.Client().query("SELECT 1"), "ok")


# ---------------------------------------------------------------------------
# 2) Matriz de configuracion
# ---------------------------------------------------------------------------
class ConfigurationMatrix(unittest.TestCase):
    def assert_rejected(self, text, **values):
        with self.assertRaises(ValidationError) as ctx:
            build(**values)

        self.assertIn(text, str(ctx.exception))

    def test_test_con_recursos_falsos_es_valido(self):
        self.assertTrue(build(environment="test", ftp_host="ftp.test.invalid", ftp_user="u", ftp_password="p").is_test)

    def test_dev_con_recursos_dev_es_valido(self):
        settings = build(**DEV)

        self.assertFalse(settings.is_production)
        self.assertEqual(settings.catalog_manager_dataset, "catalog_manager_dev")

    def test_prod_con_recursos_prod_es_valido(self):
        self.assertTrue(build(**PROD).is_production)

    def test_dev_contra_el_dataset_de_control_de_produccion_falla(self):
        self.assert_rejected("CATALOG_MANAGER_DATASET 'catalog_manager' no pertenece a development",
                             **{**DEV, "catalog_manager_dataset": "catalog_manager"})

    def test_dev_con_otro_proyecto_falla(self):
        self.assert_rejected("GOOGLE_CLOUD_PROJECT 'base-maestra-mena' no pertenece a development",
                             **{**DEV, "google_cloud_project": "base-maestra-mena"})

    def test_dev_con_el_ftp_real_falla(self):
        self.assert_rejected("FTP_HOST apunta a un servidor real", **{**DEV, "ftp_host": "svgs422.serverneubox.com.mx"})

    def test_dev_con_ftp_local_o_falso_es_valido(self):
        for host in ("localhost", "127.0.0.1", "ftp.dev.invalid", "ftp.dev.test"):
            with self.subTest(host=host):
                self.assertFalse(build(**{**DEV, "ftp_host": host}).is_production)

    def test_prod_con_dataset_dev_falla(self):
        self.assert_rejected("CATALOG_MANAGER_DATASET 'catalog_manager_dev' no pertenece a production",
                             **{**PROD, "catalog_manager_dataset": "catalog_manager_dev"})

    def test_no_basta_con_que_el_nombre_termine_en_dev(self):
        # La pertenencia sale de la allowlist, no del sufijo: un dataset *_dev desconocido tampoco vale.
        self.assert_rejected("no pertenece a development", **{**DEV, "catalog_manager_dataset": "otro_dev"})

    def test_prod_con_origenes_locales_falla(self):
        for origin in ("http://localhost:3000", "http://127.0.0.1:3000", "https://localhost"):
            with self.subTest(origin=origin):
                self.assert_rejected("origen local", **{**PROD, "cors_origins": origin})

    def test_prod_con_origen_http_o_vacio_falla(self):
        self.assert_rejected("debe usar https", **{**PROD, "cors_origins": "http://catalogos.example.com"})
        self.assert_rejected("no puede estar vacio", **{**PROD, "cors_origins": ""})

    def test_prod_con_ftp_local_o_falso_falla(self):
        self.assert_rejected("FTP_HOST es un FTP local/falso", **{**PROD, "ftp_host": "localhost"})

    def test_firebase_de_otro_proyecto_no_es_valido(self):
        self.assert_rejected("FIREBASE_PROJECT_ID 'otro' no pertenece", **{**DEV, "firebase_project_id": "otro"})
        self.assert_rejected("FIREBASE_PROJECT_ID 'otro' no pertenece", **{**PROD, "firebase_project_id": "otro"})

    def test_el_firebase_de_qa_solo_se_admite_en_development(self):
        for project in ("catalog-manager-qa", "catalog-manager-qa-gga1"):
            with self.subTest(project=project):
                self.assertEqual(build(**DEV, firebase_project_id=project).firebase_project, project)
                self.assert_rejected(f"FIREBASE_PROJECT_ID '{project}' no pertenece", **{**PROD, "firebase_project_id": project})

        for project in ("catalog-manager-qa-", "catalog-manager-qaX", "otro-catalog-manager-qa", "catalog-manager-prod"):
            with self.subTest(project=project):
                self.assert_rejected("no pertenece", **{**DEV, "firebase_project_id": project})

    def test_cabecera_de_cuota_solo_en_development_contra_qa(self):
        self.assertEqual(env.identity_admin_headers(build(**DEV, firebase_project_id="catalog-manager-qa")), {"x-goog-user-project": "catalog-manager-qa"})
        self.assertEqual(env.identity_admin_headers(build(**DEV)), {})
        self.assertEqual(env.identity_admin_headers(build(**PROD)), {})

    def test_firebase_por_omision_es_el_proyecto_de_gcp(self):
        self.assertEqual(build(**DEV).firebase_project, "base-maestra-gn")
        self.assertEqual(env.firebase_project(build(**PROD)), "base-maestra-gn")

    def test_un_entorno_desconocido_impide_arrancar(self):
        for bad in ("prod", "staging", "", "produccion"):
            with self.subTest(environment=bad):
                with self.assertRaises(ValidationError):
                    build(**{**DEV, "environment": bad})

    def test_el_entorno_se_normaliza(self):
        self.assertTrue(build(**{**PROD, "environment": " Production "}).is_production)


# ---------------------------------------------------------------------------
# 3) Arranque real (subprocesos): nunca por omision hacia PROD; DEV -> PROD falla antes de cualquier I/O
# ---------------------------------------------------------------------------
class RealStartup(unittest.TestCase):
    def run_config(self, env_vars, cwd=None):
        base = {k: v for k, v in os.environ.items() if k not in ("ENVIRONMENT", "CATALOG_MANAGER_DATASET", "FTP_HOST",
                                                                   "GOOGLE_CLOUD_PROJECT", "CORS_ORIGINS")}
        base.update({"FTP_USER": "u", "FTP_PASSWORD": "p", "PYTHONPATH": str(BACKEND)}, **env_vars)
        code = "from app.config import settings; print('STARTED', settings.environment.value, settings.catalog_manager_dataset)"

        return subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=cwd or BACKEND, env=base,
                              capture_output=True, text=True, timeout=60)

    def test_dev_apuntando_a_recursos_de_produccion_no_arranca(self):
        result = self.run_config({"ENVIRONMENT": "development", "CATALOG_MANAGER_DATASET": "catalog_manager",
                                  "FTP_HOST": "localhost"})

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no pertenece a development", result.stderr)
        self.assertNotIn("STARTED", result.stdout)

    def test_dev_con_recursos_dev_arranca(self):
        result = self.run_config({"ENVIRONMENT": "development", "CATALOG_MANAGER_DATASET": "catalog_manager_dev",
                                  "FTP_HOST": "localhost"})

        self.assertIn("STARTED development catalog_manager_dev", result.stdout)

    def test_sin_environment_nunca_es_production(self):
        with tempfile.TemporaryDirectory() as empty:                  # sin .env que pueda definirlo
            result = self.run_config({"FTP_HOST": "localhost"}, cwd=empty)

        self.assertNotIn("production", result.stdout)
        self.assertIn("(development)", result.stderr)                 # el default es DEV y rechaza los recursos de PROD

    def test_production_con_recursos_dev_no_arranca(self):
        result = self.run_config({"ENVIRONMENT": "production", "CATALOG_MANAGER_DATASET": "catalog_manager_dev",
                                  "FTP_HOST": "ftp.example.com", "CORS_ORIGINS": "https://catalogos.example.com"})

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no pertenece a production", result.stderr)


# ---------------------------------------------------------------------------
# 4) Guardia de BigQuery: bloquea ANTES de salir del proceso
# ---------------------------------------------------------------------------
class QueryGuard(unittest.TestCase):
    def test_dev_no_puede_consultar_ni_escribir_el_control_de_produccion(self):
        client, inner = governed(build(**DEV))

        for sql in (f"SELECT * FROM `{PROD_TABLE}`",
                    f"INSERT INTO `{PROD_TABLE}` (a) VALUES (1)",
                    "INSERT INTO `base-maestra-gn.catalog_manager.auditoria` (a) VALUES (1)",
                    f"UPDATE `{PROD_TABLE}` SET a = 1 WHERE TRUE"):
            with self.subTest(sql=sql[:50]):
                with self.assertRaises(env.EnvironmentViolation):
                    client.query(sql)

        self.assertEqual(inner.calls, [], "nada salio hacia BigQuery")

    def test_dev_no_puede_tocar_catalogos_de_produccion(self):
        client, inner = governed(build(**DEV))

        for sql in (f"SELECT * FROM `{PROD_CATALOG}`", f"DELETE FROM `{PROD_CATALOG}` WHERE TRUE",
                    "CREATE TABLE `base-maestra-gn.raw_catalogos.x` (a INT64)"):
            with self.subTest(sql=sql[:50]):
                with self.assertRaises(env.EnvironmentViolation):
                    client.query(sql)

        with self.assertRaises(env.EnvironmentViolation):
            client.get_table(PROD_CATALOG)

        self.assertEqual(inner.calls, [])

    def test_un_catalogo_con_el_mismo_catalog_id_no_cruza_de_entorno(self):
        # Los destinos salen de la tabla organizaciones (datos): aunque un registro DEV apuntara a PROD, se bloquea.
        client, inner = governed(build(**DEV))
        hostile = {"proyecto_bigquery": "base-maestra-mena", "dataset_bigquery": "raw_catalogos", "tabla_bigquery": "nis_apv"}

        with self.assertRaises(env.EnvironmentViolation):
            client.query(f"SELECT * FROM `{hostile['proyecto_bigquery']}.{hostile['dataset_bigquery']}.{hostile['tabla_bigquery']}`")

        self.assertEqual(inner.calls, [])

    def test_dev_si_puede_usar_sus_recursos(self):
        client, inner = governed(build(**DEV))
        client.query(f"SELECT * FROM `{DEV_TABLE}`")
        client.query(f"INSERT INTO `{DEV_CATALOG}` (a) VALUES (1)")
        client.get_table(DEV_CATALOG)

        self.assertEqual(len(inner.calls), 3)

    def test_prod_no_puede_tocar_recursos_dev(self):
        client, inner = governed(build(**PROD))

        for sql in (f"SELECT * FROM `{DEV_TABLE}`", f"SELECT * FROM `{DEV_CATALOG}`"):
            with self.assertRaises(env.EnvironmentViolation):
                client.query(sql)

        self.assertEqual(inner.calls, [])

    def test_prod_si_puede_usar_control_y_catalogos_productivos(self):
        client, inner = governed(build(**PROD))
        client.query(f"SELECT * FROM `{PROD_TABLE}`")
        client.query(f"SELECT * FROM `{PROD_CATALOG}`")

        self.assertEqual(len(inner.calls), 2)

    def test_proyecto_desconocido_se_bloquea_en_dev_y_pasa_en_production(self):
        client, inner = governed(build(**DEV))

        with self.assertRaises(env.EnvironmentViolation):
            client.query("SELECT * FROM `proyecto-ajeno.raw_catalogos.x`")

        self.assertEqual(inner.calls, [])

        client, inner = governed(build(**PROD))

        with self.assertRaises(env.EnvironmentViolation):
            client.query("SELECT * FROM `proyecto-ajeno.catalog_manager.usuarios`")

        self.assertEqual(inner.calls, [])
        client.query("SELECT * FROM `proyecto-ajeno.raw_catalogos.x`")
        self.assertEqual(len(inner.calls), 1)

    def test_auditoria_de_dev_nunca_escribe_en_la_de_produccion(self):
        dev = build(**DEV)
        table = f"{dev.google_cloud_project}.{dev.catalog_manager_dataset}.auditoria"

        self.assertEqual(table, "base-maestra-gn.catalog_manager_dev.auditoria")
        env.check_sql(dev, f"INSERT INTO `{table}` (a) VALUES (1)")

        with self.assertRaises(env.EnvironmentViolation):
            env.check_sql(dev, "INSERT INTO `base-maestra-gn.catalog_manager.auditoria` (a) VALUES (1)")

    def test_el_mensaje_no_incluye_la_consulta_ni_datos(self):
        with self.assertRaises(env.EnvironmentViolation) as ctx:
            env.check_sql(build(**DEV), f"SELECT secreto FROM `{PROD_TABLE}` WHERE email = 'a@b.c'")

        self.assertNotIn("secreto", str(ctx.exception))
        self.assertNotIn("a@b.c", str(ctx.exception))

    def test_en_test_la_guardia_de_recursos_no_interfiere_con_los_dobles(self):
        env.check_sql(active_settings, f"SELECT * FROM `{PROD_TABLE}`")      # TEST: los dobles usan nombres de PROD


# ---------------------------------------------------------------------------
# 5) Producto: wiring real, documentacion y banner
# ---------------------------------------------------------------------------
class Wiring(unittest.TestCase):
    def test_el_cliente_real_del_servicio_lleva_las_guardias(self):
        from app.services.bigquery_service import bigquery_service

        self.assertIsNotNone(bigquery_service.client._sql_guard)
        self.assertIsNotNone(bigquery_service.client._ref_guard)

    def test_docs_solo_fuera_de_produccion(self):
        self.assertFalse(build(**DEV).is_production)
        self.assertTrue(build(**PROD).is_production)

        main = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('"docs_url": None, "redoc_url": None, "openapi_url": None', main)

    def test_el_banner_de_arranque_no_incluye_secretos(self):
        text = env.describe(build(**{**DEV, "ftp_password": "SECRETO-FTP", "ftp_user": "usuario-ftp"}))

        self.assertIn("environment=development", text)
        self.assertIn("control_dataset=catalog_manager_dev", text)
        self.assertNotIn("SECRETO-FTP", text)
        self.assertNotIn("usuario-ftp", text)

    def test_ninguna_ruta_ni_servicio_lee_el_entorno_como_string(self):
        offenders = []

        for path in (BACKEND / "app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")

            if path.name != "environments.py" and ("environment.strip" in text or '== "production"' in text):
                offenders.append(path.name)

        self.assertEqual(offenders, [])


# ---------------------------------------------------------------------------
# 6) Scripts administrativos: escribir exige --environment production
# ---------------------------------------------------------------------------
class AdminScripts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("script_environment", SCRIPT_ENV)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_escribir_sin_entorno_explicito_aborta(self):
        with self.assertRaises(SystemExit):
            self.mod.require_environment(None, True)

    def test_dry_run_sin_entorno_esta_permitido(self):
        self.mod.require_environment(None, False)

    def test_production_explicito_permite_escribir(self):
        self.mod.require_environment("production", True)

    def test_development_no_existe_para_estos_scripts(self):
        for apply in (False, True):
            with self.assertRaises(SystemExit):
                self.mod.require_environment("development", apply)

    def test_se_lee_el_argumento_de_la_linea_de_comandos(self):
        self.assertEqual(self.mod.environment_from_argv(["--apply", "--environment", "production"]), "production")
        self.assertEqual(self.mod.environment_from_argv(["--environment=development"]), "development")
        self.assertIsNone(self.mod.environment_from_argv(["--apply"]))

    def test_todos_los_scripts_de_escritura_en_bigquery_exigen_el_entorno(self):
        scripts = BACKEND.parent / "scripts"

        for name in ("migrate_audit_schema.py", "label_managed_tables.py", "grant_bigquery_access.py", "backup_catalog_manager.py"):
            with self.subTest(script=name):
                text = (scripts / name).read_text(encoding="utf-8")

                self.assertTrue("require_environment" in text or "--environment production" in text, name)


# ---------------------------------------------------------------------------
# 6) F-A: barrera explicita de DESTINO de catalogo y guardia de get_dataset / list_datasets
# ---------------------------------------------------------------------------
class CatalogDestinationBarrier(unittest.TestCase):
    def test_los_destinos_del_perfil_no_intersectan_los_prohibidos(self):
        forbidden = {name.lower() for name in env.FORBIDDEN_CATALOG_DATASETS}

        for profile in env.PROFILES.values():
            self.assertFalse({dataset.lower() for _, dataset in profile.catalog_destinations} & forbidden)

    def test_la_lista_prohibida_es_explicita_e_incluye_metadatos_y_backups(self):
        self.assertTrue({"catalog_manager", "catalog_manager_dev", "catalog_manager_backups"} <= env.FORBIDDEN_CATALOG_DATASETS)

    def test_el_metadata_es_acceso_tecnico_pero_no_destino(self):
        for values, project, dataset in ((DEV, "base-maestra-gn", "catalog_manager_dev"), (PROD, "base-maestra-gn", "catalog_manager")):
            settings = build(**values)
            self.assertTrue(env._allowed_pair(settings, project, dataset), "acceso tecnico interno")
            self.assertFalse(env.is_catalog_destination(settings, project, dataset), "no es destino")

    def test_destinos_validos_por_entorno(self):
        self.assertTrue(env.is_catalog_destination(build(**DEV), "base-maestra-gn", "raw_catalogos_dev"))
        self.assertTrue(env.is_catalog_destination(build(**PROD), "base-maestra-huerpel", "raw_catalogos"))
        self.assertTrue(env.is_catalog_destination(build(**PROD), "granauto-ai", "raw_catalogos"))
        self.assertTrue(env.is_catalog_destination(build(**PROD), "proyecto-nuevo", "catalogos"))   # production: sin lista de proyectos ni de datasets
        self.assertFalse(env.is_catalog_destination(build(**DEV), "proyecto-nuevo", "catalogos"))

    def test_dev_y_prod_no_se_mezclan(self):
        self.assertFalse(env.is_catalog_destination(build(**DEV), "base-maestra-gn", "raw_catalogos"))
        self.assertFalse(env.is_catalog_destination(build(**PROD), "base-maestra-gn", "raw_catalogos_dev"))

    def test_el_nombre_no_autoriza(self):
        for dataset in ("raw_nuevo", "int_catalogos", "bi_ventas", "raw_catalogos_backup"):
            self.assertFalse(env.is_catalog_destination(build(**DEV), "base-maestra-gn", dataset), dataset)

    def test_production_conserva_fuera_lo_interno_lo_de_dev_y_los_planes(self):
        for dataset in ("catalog_manager", "CATALOG_MANAGER_BACKUPS", "catalog_manager_dev", "raw_catalogos_dev", "int_objetivos_dev", "raw_objetivos", "int_objetivos"):
            self.assertFalse(env.is_catalog_destination(build(**PROD), "proyecto-nuevo", dataset), dataset)

    def test_los_planes_publican_en_raw_objetivos_de_cualquier_proyecto(self):
        self.assertTrue(env.is_plan_destination(build(**PROD), "proyecto-nuevo", "raw_objetivos"))
        self.assertFalse(env.is_plan_destination(build(**PROD), "proyecto-nuevo", "raw_catalogos"))
        self.assertFalse(env.is_plan_destination(build(**DEV), "proyecto-nuevo", "raw_objetivos"))

    def test_backups_nunca_es_destino(self):
        for values in (DEV, PROD):
            self.assertFalse(env.is_catalog_destination(build(**values), "base-maestra-gn", "catalog_manager_backups"))


class DatasetGuard(unittest.TestCase):
    def client(self, values):
        settings = build(**values)
        inner = Inner()
        inner.get_dataset = lambda ref, *a, **k: inner.calls.append(ref) or SimpleNamespace()
        inner.list_datasets = lambda *a, **k: inner.calls.append("list") or []

        def guard(ref):
            project, dataset = ref.split(".", 1)
            env.check_dataset_ref(settings, project, dataset)

        return GovernedClient(inner, settings.catalog_manager_dataset, dataset_guard=guard), inner

    def test_get_dataset_del_entorno_pasa(self):
        client, inner = self.client(DEV)
        client.get_dataset("base-maestra-gn.raw_catalogos_dev")
        self.assertEqual(inner.calls, ["base-maestra-gn.raw_catalogos_dev"])

    def test_get_dataset_de_otro_entorno_o_ajeno_se_bloquea_antes_de_salir(self):
        client, inner = self.client(DEV)

        for ref in ("base-maestra-gn.catalog_manager", "base-maestra-gn.raw_catalogos", "base-maestra-gn.cualquiera", "otro-proyecto-x.raw_catalogos_dev"):
            with self.subTest(ref=ref), self.assertRaises(env.EnvironmentViolation):
                client.get_dataset(ref)

        self.assertEqual(inner.calls, [])

    def test_get_dataset_sin_guardia_o_sin_referencia_cadena_falla_cerrado(self):
        inner = Inner()
        inner.get_dataset = lambda *a, **k: inner.calls.append("x")

        with self.assertRaises(PermissionError):
            GovernedClient(inner, "m").get_dataset("p.d")

        client, inner2 = self.client(DEV)

        with self.assertRaises(PermissionError):
            client.get_dataset(SimpleNamespace(project="p", dataset_id="d"))

        self.assertEqual(inner.calls + inner2.calls, [])

    def test_list_datasets_esta_bloqueado(self):
        client, inner = self.client(DEV)

        with self.assertRaises(PermissionError):
            client.list_datasets()

        self.assertEqual(inner.calls, [])

    def test_los_guards_de_test_bloquean_list_datasets_del_cliente_real(self):
        from google.cloud.bigquery import client as bigquery_client

        env.install_test_guards()
        self.assertTrue(hasattr(bigquery_client.Client, "list_datasets"))

        with self.assertRaises(env.RealResourceInTest):
            bigquery_client.Client.list_datasets(object())


if __name__ == "__main__":
    unittest.main()

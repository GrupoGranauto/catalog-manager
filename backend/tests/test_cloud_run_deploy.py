"""A-26: scripts/deploy_cloud_run.py (despliegue seguro, hoy NO ejecutado) y supuestos de runtime en Cloud Run.

Sin GCP real: la API de lectura y el ejecutor de `gcloud` son dobles. Se prueba que el dry-run no despliega, que
`--apply` exige TODO y que el comando generado no contiene secretos, `:latest`, `--source` ni la cuenta de Compute.
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from starlette.requests import Request

from app.utils import rate_limit as rl

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy_cloud_run.py"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    return module


dep = load(SCRIPT, "deploy_cloud_run")
mon = load(ROOT / "scripts" / "configure_monitoring_alerts.py", "configure_monitoring_alerts_a26")

DIGEST = "a" * 64
IMAGE = f"us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/api@sha256:{DIGEST}"


def args(**overrides):
    base = dict(service=dep.PROD_SERVICE, region="us-central1", image=IMAGE, max_instances=3, min_instances=None, concurrency=None,
                timeout=None, cors_origins="https://catalogos.example.com", allowed_email_domains="example.com",
                super_admin_emails="admin@example.com", ftp_user_secret_version="3", ftp_password_secret_version="5",
                allow_public_invoker=False, environment="production", apply=False)
    base.update(overrides)

    return SimpleNamespace(**base)


class FakeApi:
    def __init__(self, **overrides):
        self.state = dict(sa={"exists": True, "disabled": False, "user_keys": 0}, act_as=True,
                          permissions={"run.services.create", "run.services.update", "run.services.setIamPolicy"},
                          service=None, image=True, secrets={"ftp-user": "ENABLED", "ftp-password": "ENABLED"})
        self.state.update(overrides)

    def runtime_sa(self):
        return self.state["sa"]

    def can_act_as(self):
        return self.state["act_as"]

    def project_permissions(self):
        return self.state["permissions"]

    def service(self, region, name):
        return self.state["service"]

    def secret_version_state(self, secret, version):
        return self.state["secrets"].get(secret)

    def image_exists(self, image):
        return self.state["image"]


def run(arguments, api=None, executor=None):
    lines = []
    result = dep.run(arguments, api, executor, lines.append)

    return result, "\n".join(lines)


# ---------------------------------------------------------------------------
# 1) Dry-run
# ---------------------------------------------------------------------------
class DryRun(unittest.TestCase):
    def test_no_despliega_nada_aunque_todo_este_listo(self):
        executor = mock.Mock()
        result, output = run(args(), FakeApi(), executor)

        self.assertEqual(result, "DRY_RUN")
        executor.assert_not_called()
        self.assertIn("Apply allowed: SI", output)

    def test_funciona_sin_sesion_y_con_datos_pendientes(self):
        result, output = run(args(image=None, max_instances=None, cors_origins=None, allowed_email_domains=None, super_admin_emails=None,
                                  ftp_user_secret_version=None, ftp_password_secret_version=None, environment=None), None)

        self.assertEqual(result, "DRY_RUN")
        self.assertIn("image: PENDIENTE", output)
        self.assertIn("max instances: PENDIENTE (propuesta provisional: 3)", output)
        self.assertIn("Apply allowed: NO", output)

    def test_muestra_el_plan_sin_valores_secretos(self):
        _, output = run(args(), FakeApi())

        for expected in ("project: base-maestra-gn", "region: us-central1", "service: catalog-manager-api-prod",
                         "runtime_sa: catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com", "environment: production",
                         "ingress: all", "max instances: 3", "min instances: 0", "concurrency: 10", "timeout: 300s", "cpu: 1",
                         "memory: 1Gi", "ftp-user -> FTP_USER", "ftp-password -> FTP_PASSWORD"):
            self.assertIn(expected, output)

        self.assertNotIn("admin@example.com", output)                     # los correos de SUPER_ADMIN no se imprimen
        self.assertNotRegex(output.replace("TOKEN_REVOCATION_CHECK", ""), r"(?i)password=|passwd|token")      # el nombre del ajuste A-31 no es un secreto

    def test_la_region_es_obligatoria_y_no_se_asume(self):
        for bad in (None, "", "us central", "US-CENTRAL1", "x"):
            with self.subTest(region=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_region(bad)

        self.assertEqual(dep.validate_region("us-central1"), "us-central1")


# ---------------------------------------------------------------------------
# 2) Identidad, proyecto, servicio y runtime SA
# ---------------------------------------------------------------------------
class Scope(unittest.TestCase):
    def test_identidad_distinta_de_bdccenter_aborta_sin_pedir_token(self):
        calls = []

        def runner(cmd, **kwargs):
            calls.append(cmd)
            return SimpleNamespace(stdout="otra@grupogranauto.mx", returncode=0)

        with self.assertRaises(dep.Abort):
            dep.check_identity(run=runner, which=lambda name: "gcloud")

        self.assertEqual(len(calls), 1)

    def test_main_no_toca_gcp_con_identidad_incorrecta(self):
        def identity(need_token):
            raise dep.Abort("cuenta incorrecta")

        executor = mock.Mock()

        with self.assertRaises(SystemExit):
            dep.main(["--region", "us-central1", "--apply"], identity=identity, executor=executor)

        executor.assert_not_called()

    def test_el_proyecto_es_fijo_y_no_hay_parametro(self):
        self.assertEqual(dep.ALLOWED_PROJECT, "base-maestra-gn")

        with self.assertRaises(SystemExit):
            dep.main(["--region", "us-central1", "--project", "base-maestra-huerpel"], identity=lambda need_token: None)

        self.assertNotIn("--project\"", SCRIPT.read_text(encoding="utf-8").replace('"--project", ALLOWED_PROJECT', ""))

    def test_servicio_desconocido_aborta(self):
        for bad in ("inventario-api", "catalog-manager-web", "catalog-manager-api", "cloudtalk-allcalls", "*", ""):
            with self.subTest(service=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_service(bad)

        self.assertEqual(dep.validate_service("catalog-manager-api-prod"), "catalog-manager-api-prod")

    def test_development_esta_bloqueado(self):
        with self.assertRaises(dep.Abort) as ctx:
            dep.build_plan(args(service="catalog-manager-api-dev"))

        self.assertIn("A-21", str(ctx.exception))

    def test_la_cuenta_de_compute_por_defecto_se_rechaza(self):
        for sa in ("573195873234-compute@developer.gserviceaccount.com", "base-maestra-gn@appspot.gserviceaccount.com"):
            with self.subTest(sa=sa):
                with self.assertRaises(dep.Abort):
                    dep.validate_runtime_sa(sa)

    def test_otra_runtime_sa_se_rechaza(self):
        for sa in ("otra@base-maestra-gn.iam.gserviceaccount.com", "", None, "firebase-adminsdk-fbsvc@base-maestra-gn.iam.gserviceaccount.com"):
            with self.subTest(sa=sa):
                with self.assertRaises(dep.Abort):
                    dep.validate_runtime_sa(sa)

        self.assertEqual(dep.validate_runtime_sa(dep.RUNTIME_SA), dep.RUNTIME_SA)

    def test_la_runtime_sa_no_es_un_parametro(self):
        with self.assertRaises(SystemExit):
            dep.main(["--region", "us-central1", "--service-account", "otra@x.iam.gserviceaccount.com"], identity=lambda need_token: None)

        self.assertNotIn("compute@developer", SCRIPT.read_text(encoding="utf-8").replace("-compute@developer\\.gserviceaccount", ""))

    def test_la_convencion_de_nombre_es_compatible_con_el_monitoreo_de_a24(self):
        self.assertEqual(mon.validate_service_name(dep.PROD_SERVICE), dep.PROD_SERVICE)


# ---------------------------------------------------------------------------
# 3) Imagen inmutable y limites
# ---------------------------------------------------------------------------
class Image(unittest.TestCase):
    def test_solo_se_acepta_un_digest_de_artifact_registry_del_proyecto(self):
        for bad in (None, "", "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/api:latest",
                    "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/api:1.0",
                    "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/api",
                    f"us-central1-docker.pkg.dev/otro-proyecto/catalog-manager/api@sha256:{DIGEST}",
                    f"docker.io/library/nginx@sha256:{DIGEST}", "us-central1-docker.pkg.dev/base-maestra-gn/r/api@sha256:abc",
                    f"gcr.io/base-maestra-gn/api@sha256:{DIGEST}"):
            with self.subTest(image=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_image(bad)

        self.assertTrue(dep.validate_image(IMAGE))

    def test_la_imagen_debe_estar_en_la_region_del_servicio(self):
        with self.assertRaises(dep.Abort):
            dep.validate_image(IMAGE, "us-east1")

    def test_apply_sin_imagen_o_con_latest_se_bloquea(self):
        for image in (None, IMAGE.split("@")[0] + ":latest"):
            with self.subTest(image=image):
                with self.assertRaises(dep.Abort):
                    run(args(apply=True, image=image), FakeApi())

    def test_no_se_usa_source_en_el_script_ni_en_el_comando(self):
        plan = dep.build_plan(args())
        command = dep.build_command(args(), plan)

        self.assertNotIn("--source", command)
        self.assertNotIn("--source", SCRIPT.read_text(encoding="utf-8").replace("nunca `--source`", "").replace("tags y --source", "").replace("--source`", ""))
        self.assertFalse([part for part in command if "latest" in part and "secret" not in part.lower()])


class Limits(unittest.TestCase):
    def test_max_instances_es_obligatorio_para_aplicar(self):
        with self.assertRaises(dep.Abort):
            run(args(apply=True, max_instances=None), FakeApi())

    def test_max_instances_invalido(self):
        for bad in (0, -1, 11, 1000, True, None, "3", 2.5):
            with self.subTest(value=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_range("--max-instances", bad, dep.MAX_INSTANCES_RANGE)

        for good in (1, 3, 10):
            self.assertEqual(dep.validate_range("--max-instances", good, dep.MAX_INSTANCES_RANGE), good)

    def test_los_valores_provisionales_estan_en_rango_y_no_son_extremos(self):
        p = dep.PROVISIONAL

        self.assertTrue(dep.MAX_INSTANCES_RANGE[0] <= p["max_instances"] <= dep.MAX_INSTANCES_RANGE[1])
        self.assertEqual(p["min_instances"], 0)
        self.assertLessEqual(p["concurrency"], 20)                        # imports de 10 MB y Pillow: concurrencia moderada
        self.assertLessEqual(p["timeout"], 600)

    def test_min_no_supera_max_y_concurrency_timeout_acotados(self):
        with self.assertRaises(dep.Abort):
            dep.build_plan(args(min_instances=5, max_instances=3))

        for field, bad in (("concurrency", 0), ("concurrency", 500), ("timeout", 5), ("timeout", 3600)):
            with self.subTest(field=field, value=bad):
                with self.assertRaises(dep.Abort):
                    dep.build_plan(args(**{field: bad}))


# ---------------------------------------------------------------------------
# 4) Entorno, secretos, CORS
# ---------------------------------------------------------------------------
class Environment(unittest.TestCase):
    def test_apply_exige_environment_production(self):
        for env in (None, "development", "test"):
            with self.subTest(env=env):
                with self.assertRaises(dep.Abort):
                    run(args(apply=True, environment=env), FakeApi())

    def test_el_servicio_arranca_con_environment_production_y_recursos_de_produccion(self):
        env = dep.env_vars(args(), dep.build_plan(args()))

        self.assertEqual(env["ENVIRONMENT"], "production")
        self.assertEqual(env["GOOGLE_CLOUD_PROJECT"], "base-maestra-gn")
        self.assertEqual(env["CATALOG_MANAGER_DATASET"], "catalog_manager")
        self.assertNotIn("_dev", " ".join(env.values()))
        self.assertEqual(env["FTP_SECURITY"], "tls")

    def test_las_variables_del_despliegue_pasan_la_validacion_de_produccion_de_a21(self):
        from app.config import Settings

        env = dep.env_vars(args(), dep.build_plan(args()))
        settings = Settings(_env_file=None, environment=env["ENVIRONMENT"], google_cloud_project=env["GOOGLE_CLOUD_PROJECT"],
                            catalog_manager_dataset=env["CATALOG_MANAGER_DATASET"], ftp_host=env["FTP_HOST"], ftp_user="x", ftp_password="x",
                            cors_origins=env["CORS_ORIGINS"], allowed_email_domains=env["ALLOWED_EMAIL_DOMAINS"])

        self.assertTrue(settings.is_production)

    def test_cors_de_produccion_solo_https_sin_localhost_ni_comodines(self):
        for bad in ("", "http://catalogos.example.com", "https://localhost:3000", "*", "https://*.run.app", "https://x.invalid"):
            with self.subTest(cors=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_cors(bad)

        self.assertEqual(dep.validate_cors("https://a.example.com/, https://b.example.com"), ["https://a.example.com", "https://b.example.com"])


class Secrets(unittest.TestCase):
    def command(self):
        a = args()

        return dep.build_command(a, dep.build_plan(a))

    def test_los_secretos_van_por_secret_manager_con_version_fija(self):
        command = self.command()
        secrets = command[command.index("--set-secrets") + 1]

        self.assertEqual(secrets, "FTP_USER=ftp-user:3,FTP_PASSWORD=ftp-password:5")
        self.assertNotIn("latest", secrets)

    def test_solo_ftp_user_y_ftp_password_nunca_credenciales_json(self):
        self.assertEqual(dep.ALLOWED_SECRETS, ("ftp-user", "ftp-password"))
        self.assertNotIn("credenciales-json", " ".join(self.command()))
        self.assertNotRegex(SCRIPT.read_text(encoding="utf-8"), r"credenciales-json|GOOGLE_APPLICATION_CREDENTIALS|credentials_json")

    def test_el_comando_no_lleva_valores_de_secretos_ni_ftp_user_password_en_env(self):
        command = self.command()
        env = command[command.index("--set-env-vars") + 1]

        self.assertNotRegex(env, r"FTP_USER=|FTP_PASSWORD=")

    def test_versiones_invalidas(self):
        for bad in ("latest", "0", "-1", "abc", "1.5", "07", "9999999"):
            with self.subTest(version=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_secret_version("--v", bad)

        self.assertEqual(dep.validate_secret_version("--v", "12"), "12")

    def test_apply_sin_versiones_fijas_se_bloquea(self):
        with self.assertRaises(dep.Abort):
            run(args(apply=True, ftp_user_secret_version=None), FakeApi())


# ---------------------------------------------------------------------------
# 5) --apply: lecturas reales de permisos y comando exacto
# ---------------------------------------------------------------------------
class Apply(unittest.TestCase):
    def blocked(self, api, **overrides):
        executor = mock.Mock()

        with self.assertRaises(dep.Abort):
            run(args(apply=True, **overrides), api, executor)

        executor.assert_not_called()

    def test_con_todo_correcto_ejecuta_un_solo_comando_sin_shell(self):
        executor = mock.Mock()
        result, _ = run(args(apply=True), FakeApi(), executor)

        self.assertEqual(result, "DEPLOYED")
        executor.assert_called_once()
        (command,), kwargs = executor.call_args

        self.assertIsInstance(command, list)                                # sin shell
        self.assertNotIn("shell", kwargs)
        self.assertEqual(command[:3], ["gcloud", "run", "deploy"])

        def flag(name):
            return command[command.index(name) + 1]

        self.assertEqual(flag("--service-account"), dep.RUNTIME_SA)
        self.assertEqual(flag("--image"), IMAGE)
        self.assertEqual(flag("--ingress"), "all")
        self.assertEqual(flag("--max-instances"), "3")
        self.assertEqual(flag("--min-instances"), "0")
        self.assertEqual(flag("--project"), "base-maestra-gn")
        self.assertIn("--no-allow-unauthenticated", command)
        self.assertIn("httpGet.path=/health", flag("--startup-probe"))
        self.assertIn("application=catalog-manager", flag("--labels"))
        self.assertNotIn("--no-traffic", command)                           # primera revision

    def test_si_el_servicio_ya_existe_la_nueva_revision_no_recibe_trafico(self):
        service = {"template": {"serviceAccount": dep.RUNTIME_SA}}
        executor = mock.Mock()
        run(args(apply=True), FakeApi(service=service), executor)

        self.assertIn("--no-traffic", executor.call_args[0][0])

    def test_un_servicio_existente_con_otra_sa_no_se_sobrescribe(self):
        self.blocked(FakeApi(service={"template": {"serviceAccount": "573195873234-compute@developer.gserviceaccount.com"}}))

    def test_sin_actas_sobre_la_runtime_sa_bloquea(self):
        self.blocked(FakeApi(act_as=False))

    def test_sin_permiso_para_crear_servicios_bloquea(self):
        self.blocked(FakeApi(permissions=set()))

    def test_runtime_sa_con_llaves_descargables_o_inexistente_bloquea(self):
        self.blocked(FakeApi(sa={"exists": True, "disabled": False, "user_keys": 1}))
        self.blocked(FakeApi(sa=None))
        self.blocked(FakeApi(sa={"exists": True, "disabled": True, "user_keys": 0}))

    def test_imagen_inexistente_bloquea(self):
        self.blocked(FakeApi(image=False))

    def test_sin_sesion_bloquea(self):
        with self.assertRaises(dep.Abort):
            run(args(apply=True), None)

    def test_el_invoker_publico_solo_si_se_pide_y_hay_permiso(self):
        self.blocked(FakeApi(permissions={"run.services.create", "run.services.update"}), allow_public_invoker=True)

        result, _ = run(args(apply=True, allow_public_invoker=True), FakeApi(), mock.Mock())
        self.assertEqual(result, "DEPLOYED")

    def test_el_script_no_modifica_iam_de_nadie(self):
        source = SCRIPT.read_text(encoding="utf-8").lower()

        self.assertNotRegex(source, r"add-iam-policy-binding|set-iam-policy|setiampolicy\"?,|allusers\s*[\"']|roles/editor|roles/owner|run\.admin")

    def test_default_compute_nunca_aparece_como_valor_utilizable(self):
        command = " ".join(dep.build_command(args(), dep.build_plan(args())))

        self.assertNotIn("compute@developer", command)
        self.assertIn(dep.RUNTIME_SA, command)


# ---------------------------------------------------------------------------
# 6) Supuestos de runtime del backend en Cloud Run
# ---------------------------------------------------------------------------
class RuntimeAssumptions(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")

    def test_escucha_en_0_0_0_0_puerto_de_cloud_run_y_un_solo_proceso(self):
        self.assertIn("--host 0.0.0.0", self.dockerfile)
        self.assertIn("--port ${PORT}", self.dockerfile)
        code = "\n".join(line for line in self.dockerfile.splitlines() if not line.lstrip().startswith("#"))

        self.assertNotIn("--workers", code)                                 # los contadores de A-15 son por proceso

    def test_uvicorn_no_reescribe_la_ip_con_x_forwarded_for(self):
        self.assertIn("--no-proxy-headers", self.dockerfile)
        self.assertNotIn("--proxy-headers ", self.dockerfile.replace("--no-proxy-headers", ""))
        self.assertNotIn("forwarded-allow-ips", self.dockerfile)

    def test_uvicorn_no_anuncia_su_nombre_en_server(self):
        cmd = [line for line in self.dockerfile.splitlines() if line.startswith("CMD")]

        self.assertEqual(len(cmd), 1)
        self.assertIn("--no-server-header", cmd[0])

    def test_la_imagen_trae_su_healthcheck_sin_curl_ni_wget(self):
        # PERF-5: Coolify usa el HEALTHCHECK del Dockerfile; la imagen slim no tiene curl ni wget.
        healthcheck = [line for line in self.dockerfile.splitlines() if line.startswith("HEALTHCHECK") or "urllib.request.urlopen" in line]

        self.assertTrue(healthcheck)
        self.assertIn("127.0.0.1", "\n".join(healthcheck))
        self.assertIn("/health", "\n".join(healthcheck))
        self.assertNotIn("curl", "\n".join(healthcheck))

    def test_la_imagen_corre_sin_root_y_en_produccion_por_defecto(self):
        self.assertIn("USER appuser", self.dockerfile)
        self.assertIn("ENVIRONMENT=production", self.dockerfile)

    def test_health_es_barato_y_no_depende_de_bigquery_ni_ftp(self):
        source = (ROOT / "backend" / "app" / "routes" / "health.py").read_text(encoding="utf-8").lower()

        for dependency in ("bigquery", "ftp", "audit", "settings", "requests"):
            self.assertNotIn(dependency, source)

    def test_el_backend_no_escribe_archivos_locales(self):
        offenders = []

        for path in (ROOT / "backend" / "app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")

            if re.search(r"(?<!Image\.)\bopen\(|tempfile|NamedTemporaryFile|os\.makedirs|\.write_(text|bytes)\(", text):
                offenders.append(path.name)

        self.assertEqual(offenders, [], "el disco de Cloud Run es efimero: no debe haber estado local persistente")


class ProxyChain(unittest.TestCase):
    """A-15 detras de Cloud Run: el frontal de Google AGREGA al final de X-Forwarded-For la IP que le llego, asi que con
    1 salto de confianza se lee el ULTIMO valor y lo que escriba el cliente queda a la izquierda. PROVISIONAL: validar en
    un Cloud Run real (docs/cloud-run-seguridad.md)."""

    @staticmethod
    def request(xff, peer="169.254.1.1"):
        headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []

        return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 1234), "query_string": b""})

    def test_cadena_legitima_de_cloud_run(self):
        self.assertEqual(rl.client_ip(self.request("203.0.113.7"), hops=1), "203.0.113.7")

    def test_el_cliente_no_puede_cambiar_su_ip_anteponiendo_valores(self):
        real = "203.0.113.7"

        for forged in ("1.1.1.1", "1.1.1.1, 2.2.2.2", "8.8.8.8, 9.9.9.9, 10.10.10.10", "::1", "127.0.0.1, 127.0.0.2"):
            with self.subTest(forged=forged):
                self.assertEqual(rl.client_ip(self.request(f"{forged}, {real}"), hops=1), real)

    def test_un_valor_basura_o_ausente_cae_a_la_ip_del_socket(self):
        peer = "169.254.1.1"

        self.assertEqual(rl.client_ip(self.request(None), hops=1), peer)
        self.assertEqual(rl.client_ip(self.request("1.1.1.1, no-es-ip"), hops=1), peer)

    def test_con_cero_saltos_la_cabecera_se_ignora(self):
        self.assertEqual(rl.client_ip(self.request("1.1.1.1, 203.0.113.7"), hops=0), "169.254.1.1")

    def test_el_despliegue_fija_los_saltos_de_confianza_explicitamente_y_en_modo_provisional(self):
        env = dep.env_vars(args(), dep.build_plan(args()))

        self.assertEqual(env["RATE_LIMIT_TRUSTED_PROXY_HOPS"], "1")
        self.assertGreaterEqual(int(env["RATE_LIMIT_TRUSTED_PROXY_HOPS"]), 1)      # 0 en produccion avisa en el arranque (A-15)


class ExplicitProductionSettings(unittest.TestCase):
    """A-26/A-31/A-34: el despliegue ENVIA los ajustes sensibles de forma explicita y no hay forma de cambiarlos por argumento."""

    def command(self, **overrides):
        executor = mock.Mock()
        run(args(apply=True, **overrides), FakeApi(), executor)

        return executor.call_args[0][0]

    def env_of(self, command):
        raw = command[command.index("--set-env-vars") + 1]
        self.assertTrue(raw.startswith("^|^"))
        pairs = raw[3:].split("|")

        return dict(pair.split("=", 1) for pair in pairs)

    def test_el_separador_no_parte_correos_ni_listas(self):
        env = self.env_of(self.command(super_admin_emails="admin@example.com", allowed_email_domains="a.com,b.com",
                                       cors_origins="https://x.run.app,https://y.run.app"))

        self.assertEqual(env["SUPER_ADMIN_EMAILS"], "admin@example.com")
        self.assertEqual(env["ALLOWED_EMAIL_DOMAINS"], "a.com,b.com")
        self.assertEqual(env["CORS_ORIGINS"], "https://x.run.app,https://y.run.app")
        for value in env.values():
            self.assertNotIn("|", value)

    def test_el_comando_de_produccion_envia_los_ajustes_explicitos(self):
        env = self.env_of(self.command())

        self.assertEqual(env["ENVIRONMENT"], "production")
        self.assertEqual(env["FTP_SECURITY"], "tls")
        self.assertEqual(env["IMAGE_STORAGE_BACKEND"], "ftps")
        self.assertEqual(env["TOKEN_REVOCATION_CHECK"], "off")
        self.assertEqual(env["FTP_HOST"], dep.PROD_FTP_HOST)

    def test_los_valores_son_validos_para_la_configuracion_real_de_la_aplicacion(self):
        from app.services.gcs_image_storage import ImageStorageSettings
        from app.services.token_revocation import RevocationSettings

        env = self.env_of(self.command())

        self.assertEqual(ImageStorageSettings(image_storage_backend=env["IMAGE_STORAGE_BACKEND"]).image_storage_backend, "ftps")
        self.assertFalse(RevocationSettings(token_revocation_check=env["TOKEN_REVOCATION_CHECK"]).enforced)

    def test_gcs_y_enforce_no_se_pueden_activar_por_linea_de_comandos(self):
        for flags in (["--image-storage-backend", "gcs"], ["--token-revocation-check", "enforce"], ["--image-storage-bucket", "catalog-manager-x"]):
            with self.subTest(flags=flags):
                with self.assertRaises(SystemExit):
                    dep.main(["--region", "us-central1", *flags], api=None, identity=lambda need_token=False: None)

    def test_los_valores_fijos_del_script(self):
        self.assertEqual((dep.IMAGE_STORAGE_BACKEND, dep.TOKEN_REVOCATION_CHECK), ("ftps", "off"))
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn('"gcs"', source)
        self.assertNotIn('"enforce"', source.replace("\"enforce\" solo con", ""))

    def test_max_instances_aprobado_y_sin_invoker_publico(self):
        command = self.command()

        self.assertEqual(command[command.index("--max-instances") + 1], "3")
        self.assertIn("--no-allow-unauthenticated", command)
        self.assertNotIn("--allow-unauthenticated", command)

    def test_origenes_planeados_de_cloud_run(self):
        self.assertEqual(dep.planned_url(dep.FRONTEND_SERVICE, "us-central1"), "https://catalog-manager-web-prod-573195873234.us-central1.run.app")
        self.assertEqual(dep.planned_url(dep.PROD_SERVICE, "us-central1"), "https://catalog-manager-api-prod-573195873234.us-central1.run.app")
        _, output = run(args(), None)
        self.assertIn("PLANNED_FRONTEND_ORIGIN: https://catalog-manager-web-prod-573195873234.us-central1.run.app", output)
        self.assertIn("status.url", output)

    def test_el_origen_planeado_es_un_origen_cors_valido_y_sin_comodines(self):
        origin = dep.planned_url(dep.FRONTEND_SERVICE, "us-central1")

        self.assertEqual(dep.validate_cors(origin), [origin])
        with self.assertRaises(dep.Abort):
            dep.validate_cors("*")
        with self.assertRaises(dep.Abort):
            dep.validate_cors(origin + ",*")

class Documentation(unittest.TestCase):
    def test_el_documento_cubre_lo_comprometido(self):
        text = (ROOT / "docs" / "cloud-run-seguridad.md").read_text(encoding="utf-8").lower()

        for needle in ("runtime sa", "default compute", "digest", "max instances", "a-15", "a-17", "a-22", "a-24", "a-25", "a-27",
                       "rollback", "provisional", "x-forwarded-for", "no desplegado", "invoker", "multi-instancia"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()

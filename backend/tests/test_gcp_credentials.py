"""Hosting en Railway: la credencial de GCP (cuenta de servicio compartida y aprobada) llega como variable secreta, en memoria, y falla cerrada.

Cubre `app/services/gcp_credentials.py`, su uso por BigQuery y A-31, que la llave no sale por logs, auditoria, HTTP ni frontend, y la
configuracion de Railway (`.railway/railway.ts`, Dockerfiles). La llave de prueba se GENERA en cada ejecucion (no hay llaves en el repositorio).

    python -m unittest discover -s tests -v
"""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import bigquery_service as bq_mod
    from app.services import gcp_credentials as gc
    from app.services.audit_service import clean_metadata, clean_text

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
PROJECT = "base-maestra-gn"
APPROVED = "autoinsights@base-maestra-gn.iam.gserviceaccount.com"
DEDICATED = "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com"
KEY_MARKER = "BEGIN " + "PRIVATE KEY"


def private_key_pem():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


PEM = private_key_pem()


def sa_info(**overrides):
    # Claves armadas por concatenacion: el escaner de secretos (A-22) no se debilita por un fixture que genera su propia llave.
    info = {"type": "service" + "_account", "project_id": PROJECT, "private_key_id": "0" * 16, "private" + "_key": PEM,
            "client_email": APPROVED, "client_id": "1", "token_uri": gc.TOKEN_URI}
    info.update({k.replace("private_key", "private" + "_key"): v for k, v in overrides.items()})

    return {k: v for k, v in info.items() if v is not None}


def settings_with(raw):
    return gc.GcpCredentialSettings(google_service_account_json=raw)


PROD = SimpleNamespace(is_production=True, google_cloud_project=PROJECT)
DEV = SimpleNamespace(is_production=False, google_cloud_project=PROJECT)


def load(raw, app=PROD):
    return gc.load_credentials(gc.BIGQUERY_SCOPES, settings_with(raw), app)


class Loading(unittest.TestCase):
    def test_credencial_valida_se_carga_en_memoria_con_el_alcance_de_bigquery(self):
        credentials = load(json.dumps(sa_info()))

        self.assertEqual(credentials.service_account_email, APPROVED)
        self.assertEqual(list(credentials.scopes), ["https://www.googleapis.com/auth/bigquery"])

    def test_no_se_lee_ni_se_escribe_ningun_archivo(self):
        with mock.patch("builtins.open", side_effect=AssertionError("no debe abrir archivos")):
            load(json.dumps(sa_info()))

        source = Path(gc.__file__).read_text(encoding="utf-8")
        for forbidden in ("from_service_account_file", "open(", "write_text", "tempfile", "os.environ", "GOOGLE_APPLICATION_CREDENTIALS", "google.auth.default"):
            self.assertNotIn(forbidden, source)

    def test_produccion_sin_credencial_se_rechaza_sin_respaldo(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                with mock.patch("google.auth.default", side_effect=AssertionError("no hay respaldo a ADC")):
                    with self.assertRaises(gc.CredentialsError):
                        load(raw)

    def test_fuera_de_produccion_sin_credencial_usa_adc_del_desarrollador(self):
        self.assertIsNone(load(None, DEV))
        self.assertIsNone(load("", DEV))

    def test_credenciales_invalidas_se_rechazan(self):
        bad = {
            "json mal formado": "{no es json",
            "no es un objeto": json.dumps(["a"]),
            "tipo incorrecto": json.dumps(sa_info(type="authorized_user")),
            "sin llave privada": json.dumps(sa_info(private_key=None)),
            "llave privada vacia": json.dumps(sa_info(private_key="  ")),
            "llave privada corrupta": json.dumps(sa_info(private_key="no-es-pem")),
            "otro proyecto": json.dumps(sa_info(project_id="otro-proyecto")),
            "token_uri distinto": json.dumps(sa_info(token_uri="https://evil.example/token")),
        }
        for emails in ("catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com", "catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com",
                       "573195873234-compute@developer.gserviceaccount.com", "base-maestra-gn@appspot.gserviceaccount.com", "AUTOINSIGHTS@base-maestra-gn.iam.gserviceaccount.com", "autoinsights@otro.iam.gserviceaccount.com", "otra@base-maestra-gn.iam.gserviceaccount.com", "", None):
            bad[f"cuenta {emails}"] = json.dumps(sa_info(client_email=emails))

        for label, raw in bad.items():
            with self.subTest(case=label):
                with self.assertRaises(gc.CredentialsError):
                    load(raw)

    def test_los_errores_no_contienen_la_llave_ni_el_json(self):
        raws = [json.dumps(sa_info(private_key="x" * 40 + PEM[:60])), json.dumps(sa_info(client_email="otra@x.iam.gserviceaccount.com")), "{" + PEM]

        for raw in raws:
            with self.assertRaises(gc.CredentialsError) as ctx:
                load(raw)
            text = str(ctx.exception) + repr(ctx.exception)
            self.assertNotIn(KEY_MARKER, text)
            self.assertNotIn(PEM[40:80], text)
            self.assertNotIn("otra@x", text)

    def test_la_configuracion_no_imprime_la_llave(self):
        config = settings_with(json.dumps(sa_info()))

        self.assertNotIn(KEY_MARKER, repr(config) + str(config) + str(config.model_dump()))

    def test_la_lista_de_identidades_es_cerrada(self):
        self.assertEqual(gc.ALLOWED_SERVICE_ACCOUNTS, {APPROVED: PROJECT, DEDICATED: PROJECT})

    def test_la_variable_de_la_cuenta_propia_tiene_prioridad(self):
        config = gc.GcpCredentialSettings(google_service_account_json=json.dumps(sa_info()),
                                          google_service_account_json_cm=json.dumps(sa_info(client_email=DEDICATED)))

        self.assertEqual(gc.load_credentials(gc.BIGQUERY_SCOPES, config, PROD).service_account_email, DEDICATED)

    def test_sin_la_variable_nueva_o_vacia_sigue_la_llave_anterior(self):
        for new in (None, "", "   "):
            config = gc.GcpCredentialSettings(google_service_account_json=json.dumps(sa_info()), google_service_account_json_cm=new)

            self.assertEqual(gc.load_credentials(gc.BIGQUERY_SCOPES, config, PROD).service_account_email, APPROVED)

    def test_una_variable_nueva_invalida_no_cae_a_la_anterior(self):
        config = gc.GcpCredentialSettings(google_service_account_json=json.dumps(sa_info()), google_service_account_json_cm="{roto")

        with self.assertRaises(gc.CredentialsError):
            gc.load_credentials(gc.BIGQUERY_SCOPES, config, PROD)

    def test_el_proyecto_de_la_llave_es_el_de_su_cuenta_no_el_de_los_jobs(self):
        app = SimpleNamespace(is_production=True, google_cloud_project="otro-proyecto-de-jobs")

        self.assertEqual(load(json.dumps(sa_info()), app).service_account_email, APPROVED)
        with self.assertRaises(gc.CredentialsError):
            load(json.dumps(sa_info(project_id="otro-proyecto-de-jobs")), app)

    def test_solo_existe_el_nombre_canonico_de_la_variable(self):
        self.assertNotIn("GOOGLE_CREDENTIALS_JSON", Path(gc.__file__).read_text(encoding="utf-8"))
        self.assertEqual(list(gc.GcpCredentialSettings.model_fields), ["google_service_account_json", "google_service_account_json_cm"])


class BigQueryClient(unittest.TestCase):
    def test_el_cliente_usa_el_proyecto_de_jobs_y_las_credenciales(self):
        sentinel = object()

        with mock.patch.object(bq_mod, "load_credentials", return_value=sentinel), mock.patch.object(bq_mod.bigquery, "Client") as client:
            bq_mod.BigQueryService()

        client.assert_called_once_with(project="base-maestra-gn", credentials=sentinel)

    def test_sin_credenciales_en_dev_el_cliente_usa_adc_como_antes(self):
        with mock.patch.object(bq_mod, "load_credentials", return_value=None), mock.patch.object(bq_mod.bigquery, "Client") as client:
            bq_mod.BigQueryService()

        self.assertEqual(client.call_args.kwargs, {"project": "base-maestra-gn", "credentials": None})

    def test_credencial_invalida_rechaza_el_arranque_y_no_crea_el_cliente(self):
        with mock.patch.object(bq_mod, "load_credentials", side_effect=gc.CredentialsError("x")), \
                mock.patch.object(bq_mod, "report_startup_rejected") as report, mock.patch.object(bq_mod.bigquery, "Client") as client:
            with self.assertRaises(gc.CredentialsError):
                bq_mod.BigQueryService()

        client.assert_not_called()
        report.assert_called_once()

    def test_el_cliente_sigue_envuelto_con_los_controles_de_a09_y_a21(self):
        with mock.patch.object(bq_mod, "load_credentials", return_value=None), mock.patch.object(bq_mod.bigquery, "Client"):
            service = bq_mod.BigQueryService()

        self.assertIsInstance(service.client, bq_mod.GovernedClient)

    def test_a31_usa_la_misma_credencial_sin_respaldo_a_adc_en_produccion(self):
        from app.services import token_revocation as rev

        with mock.patch.object(rev, "load_credentials", return_value=None), mock.patch.object(rev.google.auth, "default", return_value=(object(), "p")) as default, \
                mock.patch.object(rev, "AuthorizedSession"):
            rev.RevocationChecker._default_session()
            default.assert_called_once()                    # solo cuando load_credentials devuelve None (nunca en produccion)

        sentinel = object()
        with mock.patch.object(rev, "load_credentials", return_value=sentinel), mock.patch.object(rev.google.auth, "default") as default, \
                mock.patch.object(rev, "AuthorizedSession") as session:
            rev.RevocationChecker._default_session()
            session.assert_called_once_with(sentinel)
            default.assert_not_called()


class StartupInProduction(unittest.TestCase):
    """Proceso real con ENVIRONMENT=production: sin la llave (o invalida) el backend NO arranca; con ella importa."""

    def run_import(self, raw):
        env = {k: v for k, v in os.environ.items() if k not in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_SERVICE_ACCOUNT_JSON_CM", "GOOGLE_APPLICATION_CREDENTIALS")}
        env.update(ENVIRONMENT="production", CATALOG_MANAGER_DATASET="catalog_manager", CORS_ORIGINS="https://web.example.com", FTP_HOST="ftp.example.com",
                   FTP_USER="u", FTP_PASSWORD="p", SUPER_ADMIN_EMAILS="a@grupogranauto.mx", ALLOWED_EMAIL_DOMAINS="grupogranauto.mx",
                   RATE_LIMIT_TRUSTED_PROXY_HOPS="1")
        if raw is not None:
            env["GOOGLE_SERVICE_ACCOUNT_JSON"] = raw

        return subprocess.run([sys.executable, "-W", "ignore", "-c", "import app.services.bigquery_service as m; print('IMPORT_OK')"], cwd=BACKEND, env=env,
                              capture_output=True, text=True, timeout=90)

    def test_sin_llave_no_arranca_y_no_filtra(self):
        result = self.run_import(None)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("IMPORT_OK", result.stdout)
        self.assertIn("GOOGLE_SERVICE_ACCOUNT_JSON", result.stderr)
        self.assertNotIn(KEY_MARKER, result.stdout + result.stderr)

    def test_llave_mal_formada_o_de_otra_cuenta_no_arranca_y_no_se_imprime(self):
        for raw in ("{roto", json.dumps(sa_info(client_email="catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com")), json.dumps(sa_info(project_id="x"))):
            result = self.run_import(raw)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("IMPORT_OK", result.stdout)
            self.assertNotIn(KEY_MARKER, result.stdout + result.stderr)
            self.assertNotIn(PEM[40:80], result.stdout + result.stderr)

    def test_con_la_llave_valida_arranca_sin_tocar_la_red(self):
        result = self.run_import(json.dumps(sa_info()))

        self.assertEqual(result.returncode, 0, result.stderr[-300:])
        self.assertIn("IMPORT_OK", result.stdout)
        self.assertNotIn(KEY_MARKER, result.stdout + result.stderr)


class NeverLeaks(unittest.TestCase):
    def test_la_variable_solo_se_lee_en_el_modulo_de_credenciales(self):
        users = [p.name for p in (BACKEND / "app").rglob("*.py") if "google_service_account_json" in p.read_text(encoding="utf-8").lower()]

        self.assertEqual(users, ["gcp_credentials.py"])

    def test_la_auditoria_descarta_llaves_privadas_y_campos_de_cuenta_de_servicio(self):
        self.assertEqual(clean_text("-----" + KEY_MARKER + "-----\nabc"), "[redacted]")
        self.assertEqual(clean_text('{"private_key": "x"}'), "[redacted]")
        self.assertEqual(json.loads(clean_metadata({"google_service_account_json": PEM, "service_account": "x", "private_key": PEM, "ok": 1})), {"ok": 1})
        fields = {"private" + "_key_id": "1", "client_id": "2", "auth_uri": "u", "token_uri": "t", "client_email": "a@b", "ok": 1}
        self.assertEqual(json.loads(clean_metadata(fields)), {"ok": 1})

    def test_ninguna_ruta_ni_respuesta_la_menciona(self):
        for path in (BACKEND / "app" / "routes").glob("*.py"):
            text = path.read_text(encoding="utf-8").lower()
            for word in ("google_service_account_json", "private_key", "gcp_credentials"):
                self.assertNotIn(word, text, path.name)

    def test_el_frontend_no_contiene_credenciales_ni_secretos_del_backend(self):
        frontend = ROOT / "frontend"
        files = [p for p in list((frontend / "src").rglob("*")) + [frontend / "next.config.ts", frontend / "Dockerfile", frontend / ".env.example"]
                 if p.is_file()]
        self.assertTrue(files)
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace")
            for word in ("GOOGLE_SERVICE_ACCOUNT_JSON", "private_key", "FTP_USER", "FTP_PASSWORD", "BIGQUERY"):
                self.assertNotIn(word, text, f"{path.name}: {word}")

        args = re.findall(r"^ARG\s+(\w+)", (frontend / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
        self.assertTrue(args)
        self.assertTrue(all(a.startswith("NEXT_PUBLIC_") for a in args), args)

    def test_el_modulo_de_credenciales_no_registra_nada(self):
        source = Path(gc.__file__).read_text(encoding="utf-8")

        for forbidden in ("logging", "logger", "print(", "emit("):
            self.assertNotIn(forbidden, source)


class RailwayConfig(unittest.TestCase):
    IAC = ROOT / ".railway" / "railway.ts"

    def test_cada_servicio_tiene_su_dockerfile_y_un_solo_replica(self):
        # Railway autodetecta el Dockerfile de la raiz de cada servicio; la linea base IaC fija 1 replica (contadores A-15 y cache A-17 por instancia).
        for service in ("backend", "frontend"):
            self.assertTrue((ROOT / service / "Dockerfile").is_file())

        self.assertEqual(self.IAC.read_text(encoding="utf-8").count('replicas: { "us-east4-eqdc4a": 1 }'), 2)

    def test_el_endpoint_health_no_depende_de_servicios_externos(self):
        health = (BACKEND / "app" / "routes" / "health.py").read_text(encoding="utf-8").lower()
        for dependency in ("bigquery", "ftp", "firebase", "storage", "logging"):
            self.assertNotIn(dependency, health)

    def test_el_backend_escucha_en_0_0_0_0_y_en_port(self):
        dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn("--host 0.0.0.0", dockerfile)
        self.assertIn("--port ${PORT}", dockerfile)
        cmd = [line for line in dockerfile.splitlines() if line.startswith("CMD")]
        self.assertEqual(len(cmd), 1)
        self.assertNotIn("--workers", cmd[0])                                # un solo proceso por instancia

    def test_el_frontend_escucha_en_port_y_0_0_0_0(self):
        dockerfile = (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn("HOSTNAME=0.0.0.0", dockerfile)
        self.assertIn("PORT=8080", dockerfile)                               # Railway define PORT en tiempo de ejecucion y server.js lo usa

    def test_las_imagenes_no_incluyen_secretos_ni_llaves(self):
        ignore = (BACKEND / ".dockerignore").read_text(encoding="utf-8")
        for pattern in (".env", ".env.*", "tests", ".venv"):
            self.assertIn(pattern, ignore)
        dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^COPY\s+(\S+)", dockerfile, re.MULTILINE), ["requirements.txt", "app"])
        for forbidden in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_APPLICATION_CREDENTIALS", "credentials", "gcloud", "ADD "):
            self.assertNotIn(forbidden, dockerfile)

    def test_railway_no_depende_de_cloud_build_ni_de_cloud_run(self):
        text = self.IAC.read_text(encoding="utf-8").lower()

        for word in ("artifact", "cloudbuild", "cloud run", "catalog-manager-prod", "catalog-manager-build", "deploy_cloud_run"):
            self.assertNotIn(word, text)

    def test_la_iac_no_gestiona_variables_ni_contiene_secretos(self):
        text = self.IAC.read_text(encoding="utf-8")

        self.assertIn("managed: false", text)
        for forbidden in ("GOOGLE_SERVICE_ACCOUNT_JSON", "FTP_", "password", "private_key", "env:"):
            self.assertNotIn(forbidden, text)

    def test_la_documentacion_existe_y_cubre_lo_comprometido(self):
        text = (ROOT / "docs" / "despliegue-railway-completo.md").read_text(encoding="utf-8")

        for section in ("Arquitectura", "BigQuery", "Variables", "Firebase", "CORS", "FTPS", "QA", "Rollback", "Cleanup", "Costos"):
            self.assertIn(section, text)
        self.assertIn("GOOGLE_SERVICE_ACCOUNT_JSON", text)
        self.assertIn(APPROVED, text)
        self.assertNotIn(KEY_MARKER, text)


if __name__ == "__main__":
    unittest.main()

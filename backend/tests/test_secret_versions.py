"""A-27: versiones fijas de Secret Manager en el despliegue de produccion.

Sin Secret Manager real y sin leer jamas un payload: la API es un doble y el cliente REST se prueba con una sesion falsa que
registra cada URL (solo se admite GET de METADATA de una version, nunca `:access`).
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy_cloud_run.py"
spec = importlib.util.spec_from_file_location("deploy_cloud_run_a27", SCRIPT)
dep = importlib.util.module_from_spec(spec)
sys.modules["deploy_cloud_run_a27"] = dep
spec.loader.exec_module(dep)

IMAGE = "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/api@sha256:" + "b" * 64


def args(**overrides):
    base = dict(service=dep.PROD_SERVICE, region="us-central1", image=IMAGE, max_instances=3, min_instances=None, concurrency=None,
                timeout=None, cors_origins="https://catalogos.example.com", allowed_email_domains="example.com",
                super_admin_emails="admin@example.com", ftp_user_secret_version="3", ftp_password_secret_version="8",
                allow_public_invoker=False, environment="production", apply=False)
    base.update(overrides)

    return SimpleNamespace(**base)


class MetadataOnlyApi:
    """Solo metadata; cualquier intento de leer un payload falla de inmediato."""

    def __init__(self, states=None, **overrides):
        self.states = states if states is not None else {("ftp-user", "3"): "ENABLED", ("ftp-password", "8"): "ENABLED"}
        self.state = dict(sa={"exists": True, "disabled": False, "user_keys": 0}, act_as=True,
                          permissions={"run.services.create", "run.services.update", "run.services.setIamPolicy"}, service=None, image=True)
        self.state.update(overrides)
        self.calls = []

    def access_secret_version(self, *a, **k):
        raise AssertionError("se intento leer el PAYLOAD de un secreto")

    def runtime_sa(self):
        return self.state["sa"]

    def can_act_as(self):
        return self.state["act_as"]

    def project_permissions(self):
        return self.state["permissions"]

    def service(self, region, name):
        return self.state["service"]

    def image_exists(self, image):
        return self.state["image"]

    def secret_version_state(self, secret, version):
        self.calls.append((secret, version))
        return self.states.get((secret, version))


def run(arguments, api, executor=None):
    lines = []
    result = dep.run(arguments, api, executor, lines.append)

    return result, "\n".join(lines)


# ---------------------------------------------------------------------------
# 1) Solo versiones numericas
# ---------------------------------------------------------------------------
class NumericOnly(unittest.TestCase):
    def test_versiones_numericas_se_aceptan(self):
        for good in ("1", "3", "8", "12", "999999", 7):
            with self.subTest(version=good):
                self.assertEqual(dep.validate_secret_version("--v", good), str(good))

    def test_latest_y_cualquier_alias_o_forma_invalida_se_rechazan(self):
        for bad in ("latest", "LATEST", "Latest", "0", "-1", "abc", "1.0", "01", "", " 3", "3 ", "1e3", "1,2", "9999999",
                    "projects/p/secrets/ftp-user/versions/latest", "versions/3", "$LATEST"):
            with self.subTest(version=bad):
                with self.assertRaises(dep.Abort):
                    dep.validate_secret_version("--v", bad)

    def test_la_cli_rechaza_latest_antes_de_tocar_gcp(self):
        executor = mock.Mock()

        def identity(need_token):
            raise AssertionError("no debe llegar a la identidad / GCP")

        for flag in ("--ftp-user-secret-version", "--ftp-password-secret-version"):
            with self.subTest(flag=flag):
                with self.assertRaises(SystemExit):
                    dep.main(["--region", "us-central1", flag, "latest"], identity=identity, executor=executor)

        executor.assert_not_called()

    def test_apply_sin_alguna_de_las_dos_versiones_aborta_sin_fallback_a_latest(self):
        for missing in ("ftp_user_secret_version", "ftp_password_secret_version"):
            with self.subTest(missing=missing):
                executor = mock.Mock()

                with self.assertRaises(dep.Abort):
                    run(args(apply=True, **{missing: None}), MetadataOnlyApi(), executor)

                executor.assert_not_called()

    def test_el_comando_generado_nunca_contiene_latest(self):
        command = dep.build_command(args(), dep.build_plan(args()))

        self.assertFalse([part for part in command if "latest" in part.lower()])

    def test_las_versiones_pueden_ser_distintas_entre_usuario_y_password(self):
        command = dep.build_command(args(ftp_user_secret_version="3", ftp_password_secret_version="8"), dep.build_plan(args()))

        self.assertEqual(command[command.index("--set-secrets") + 1], "FTP_USER=ftp-user:3,FTP_PASSWORD=ftp-password:8")


# ---------------------------------------------------------------------------
# 2) La version debe existir y estar ENABLED (solo metadata)
# ---------------------------------------------------------------------------
class VersionState(unittest.TestCase):
    def test_enabled_se_acepta(self):
        self.assertIsNone(dep.secret_version_problem("ftp-user", "3", "ENABLED"))

    def test_disabled_destroyed_e_inexistente_se_rechazan(self):
        for state in ("DISABLED", "DESTROYED", None, "STATE_UNSPECIFIED"):
            with self.subTest(state=state):
                self.assertIsNotNone(dep.secret_version_problem("ftp-user", "3", state))

    def test_version_ausente_se_rechaza(self):
        self.assertIn("falta", dep.secret_version_problem("ftp-user", None, "ENABLED"))

    def test_apply_aborta_si_la_version_no_esta_enabled_o_no_existe(self):
        for states in ({("ftp-user", "3"): "DISABLED", ("ftp-password", "8"): "ENABLED"},
                       {("ftp-user", "3"): "ENABLED", ("ftp-password", "8"): "DESTROYED"},
                       {("ftp-user", "3"): "ENABLED"},                                         # ftp-password:8 no existe
                       {}):
            with self.subTest(states=states):
                executor = mock.Mock()

                with self.assertRaises(dep.Abort):
                    run(args(apply=True), MetadataOnlyApi(states=states), executor)

                executor.assert_not_called()

    def test_apply_con_ambas_versiones_enabled_despliega(self):
        executor = mock.Mock()
        result, _ = run(args(apply=True), MetadataOnlyApi(), executor)

        self.assertEqual(result, "DEPLOYED")

    def test_se_consulta_cada_version_pedida_y_nada_mas(self):
        api = MetadataOnlyApi()
        run(args(), api)

        self.assertEqual(sorted(api.calls), [("ftp-password", "8"), ("ftp-user", "3")])


# ---------------------------------------------------------------------------
# 3) Nunca se lee el payload
# ---------------------------------------------------------------------------
class NoPayload(unittest.TestCase):
    def test_validar_funciona_con_una_api_que_falla_si_se_lee_un_payload(self):
        api = MetadataOnlyApi()

        run(args(), api)                                             # dry-run completo
        run(args(apply=True), api, mock.Mock())                      # y apply: ninguna llamada a access_secret_version

    def test_el_cliente_rest_solo_hace_get_de_metadata_de_la_version(self):
        urls = []

        class Session:
            def request(self, method, url, **kwargs):
                urls.append((method, url))
                return SimpleNamespace(status_code=200, content=b"x",
                                       json=lambda: {"name": "projects/1/secrets/ftp-user/versions/3", "state": "ENABLED",
                                                     "payload": {"data": "c2VjcmV0by1yZWFs"}})

        api = dep.Api("token-falso", session=Session())

        self.assertEqual(api.secret_version_state("ftp-user", "3"), "ENABLED")
        self.assertEqual(urls, [("GET", "https://secretmanager.googleapis.com/v1/projects/base-maestra-gn/secrets/ftp-user/versions/3")])
        self.assertNotIn(":access", urls[0][1])

    def test_una_version_inexistente_devuelve_none(self):
        class Session:
            def request(self, *a, **k):
                return SimpleNamespace(status_code=404, content=b"x", json=lambda: {"error": {"message": "no existe"}})

        self.assertIsNone(dep.Api("t", session=Session()).secret_version_state("ftp-user", "999999999"))

    def test_el_cliente_rechaza_secretos_fuera_de_la_allowlist(self):
        class Session:
            def request(self, *a, **k):
                raise AssertionError("no debe hacer ninguna llamada")

        with self.assertRaises(dep.Abort):
            dep.Api("t", session=Session()).secret_version_state("credenciales-json", "1")

    def test_el_script_no_contiene_ningun_acceso_a_payload(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertNotRegex(source, r":access|versions access|access_secret_version|secretmanager\.versions\.access|payload\.data|b64decode")

    def test_la_salida_no_muestra_payloads_ni_valores(self):
        _, output = run(args(), MetadataOnlyApi())

        self.assertIn("payload accessed: no", output)
        self.assertNotIn("c2VjcmV0", output)
        self.assertNotRegex(output, r"(?i)FTP_(USER|PASSWORD)=")

    def test_el_dry_run_muestra_version_existencia_y_estado(self):
        _, output = run(args(), MetadataOnlyApi())

        self.assertIn("ftp-user -> FTP_USER: version 3 | exists: yes | enabled: yes | payload accessed: no", output)
        self.assertIn("ftp-password -> FTP_PASSWORD: version 8 | exists: yes | enabled: yes | payload accessed: no", output)

    def test_el_dry_run_senala_versiones_deshabilitadas_inexistentes_o_desconocidas(self):
        _, output = run(args(), MetadataOnlyApi(states={("ftp-user", "3"): "DISABLED"}))

        self.assertIn("version 3 | exists: yes | enabled: no (DISABLED)", output)
        self.assertIn("ftp-password -> FTP_PASSWORD: version 8 | exists: no | enabled: no", output)

        _, output = run(args(), None)                                  # sin sesion

        self.assertIn("exists: unknown", output)

    def test_validar_es_idempotente_y_no_escribe(self):
        api = MetadataOnlyApi()
        executor = mock.Mock()
        first = run(args(), api, executor)
        second = run(args(), api, executor)

        self.assertEqual(first, second)
        executor.assert_not_called()


# ---------------------------------------------------------------------------
# 4) Allowlist, credenciales-json, DEV
# ---------------------------------------------------------------------------
class Allowlist(unittest.TestCase):
    def test_solo_ftp_user_y_ftp_password(self):
        self.assertEqual(dep.ALLOWED_SECRETS, ("ftp-user", "ftp-password"))
        self.assertEqual(dep.SECRET_BINDINGS, {"FTP_USER": "ftp-user", "FTP_PASSWORD": "ftp-password"})

        for name in ("ftp-user", "ftp-password"):
            self.assertEqual(dep.validate_secret_name(name), name)

    def test_credenciales_json_y_cualquier_otro_secreto_aborta(self):
        for name in ("credenciales-json", "ftp-password-2", "ftp-", "firebase-key", "*", "", None):
            with self.subTest(secret=name):
                with self.assertRaises(dep.Abort):
                    dep.validate_secret_name(name)

    def test_no_hay_parametro_para_elegir_otro_secreto(self):
        with self.assertRaises(SystemExit):
            dep.main(["--region", "us-central1", "--secret", "credenciales-json"], identity=lambda need_token: None)

    def test_el_nombre_de_la_variable_coincide_con_lo_que_lee_el_backend(self):
        config = (ROOT / "backend" / "app" / "config.py").read_text(encoding="utf-8")

        for env_name in dep.SECRET_BINDINGS:
            self.assertRegex(config, rf"\b{env_name.lower()}\b")

    def test_development_con_secretos_de_produccion_esta_bloqueado(self):
        with self.assertRaises(dep.Abort):
            run(args(service="catalog-manager-api-dev"), MetadataOnlyApi())

        from app.config import Settings
        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            Settings(_env_file=None, environment="development", catalog_manager_dataset="catalog_manager_dev",
                     ftp_host=dep.PROD_FTP_HOST, ftp_user="x", ftp_password="x")


# ---------------------------------------------------------------------------
# 5) Referencias operativas en el repositorio
# ---------------------------------------------------------------------------
MUTABLE_REFERENCE = re.compile(
    r"(ftp-user|ftp-password|credenciales-json)\s*[:=]\s*latest|versions\s+access\s+latest|secrets/[A-Za-z0-9_-]+/versions/latest", re.IGNORECASE)


class RepositoryReferences(unittest.TestCase):
    def operative_files(self):
        patterns = ["scripts/*.py", ".github/workflows/*.yml", "backend/Dockerfile", "frontend/Dockerfile", "frontend/cloudbuild.yaml",
                    "backend/.env.example", "frontend/.env.example", "docs/*.md"]
        skip = {"scripts/ci_secret_scan.py", "scripts/check_workflows.py"}                 # contienen patrones de deteccion

        for pattern in patterns:
            for path in ROOT.glob(pattern):
                if path.relative_to(ROOT).as_posix() not in skip:
                    yield path

    def test_ninguna_referencia_operativa_usa_el_alias_latest_para_secretos(self):
        offenders = []

        for path in self.operative_files():
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if MUTABLE_REFERENCE.search(line):
                    offenders.append(f"{path.relative_to(ROOT).as_posix()}:{number}")

        self.assertEqual(offenders, [])

    def test_ningun_artefacto_de_despliegue_referencia_credenciales_json(self):
        for relative in ("scripts/deploy_cloud_run.py", ".github/workflows/ci.yml", ".github/workflows/deploy.yml", "backend/Dockerfile",
                         "frontend/Dockerfile", "frontend/cloudbuild.yaml", "backend/.env.example"):
            with self.subTest(file=relative):
                self.assertNotIn("credenciales-json", (ROOT / relative).read_text(encoding="utf-8"))

        for path in (ROOT / "backend" / "app").rglob("*.py"):
            self.assertNotIn("credenciales-json", path.read_text(encoding="utf-8"), path.name)

    def test_las_imagenes_y_el_ci_no_incrustan_credenciales_ftp(self):
        for relative in ("backend/Dockerfile", "frontend/Dockerfile", "frontend/cloudbuild.yaml", ".github/workflows/ci.yml",
                         ".github/workflows/deploy.yml"):
            with self.subTest(file=relative):
                self.assertNotRegex((ROOT / relative).read_text(encoding="utf-8"), r"FTP_(USER|PASSWORD)\b")

    def test_los_workflows_no_traen_versiones_de_secretos_ni_leen_payloads(self):
        for path in (ROOT / ".github" / "workflows").glob("*.yml"):
            text = path.read_text(encoding="utf-8")

            self.assertNotRegex(text, r"secretmanager|secret_version|versions access|ftp-user|ftp-password")


class Documentation(unittest.TestCase):
    def test_el_documento_cubre_lo_comprometido(self):
        text = (ROOT / "docs" / "secretos-versiones.md").read_text(encoding="utf-8").lower()

        for needle in ("latest", "ftp-user", "ftp-password", "enabled", "metadata", "rollback", "rotaci", "a-05", "a-22", "a-26",
                       "secretaccessor", "ftp-", "payload", "versions list", "versions describe", "disable"):
            self.assertIn(needle, text, needle)

    def test_la_documentacion_no_recomienda_leer_payloads_como_procedimiento_normal(self):
        text = (ROOT / "docs" / "secretos-versiones.md").read_text(encoding="utf-8")

        self.assertNotRegex(text, r"gcloud secrets versions access")


if __name__ == "__main__":
    unittest.main()

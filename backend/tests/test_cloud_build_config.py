"""A-26: build manual y aislado del backend (backend/cloudbuild.yaml + backend/.gcloudignore). Pruebas estaticas: no se ejecuta ningun build.

    python -m unittest discover -s tests -v
"""

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
CONFIG = BACKEND / "cloudbuild.yaml"
IGNORE = BACKEND / ".gcloudignore"
HANDOFF = ROOT / "docs" / "catalog-manager-build-iam.md"

BUILD_SA = "projects/base-maestra-gn/serviceAccounts/catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com"
IMAGE = "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager-prod/backend:${_TAG}"


def config():
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


class BuildIdentity(unittest.TestCase):
    def test_usa_la_cuenta_de_build_propia(self):
        self.assertEqual(config()["serviceAccount"], BUILD_SA)

    def test_no_aparece_ninguna_otra_identidad(self):
        text = CONFIG.read_text(encoding="utf-8")

        for forbidden in ("@cloudbuild.gserviceaccount.com", "-compute@developer.gserviceaccount.com", "@appspot.gserviceaccount.com",
                          "catalog-manager-api@", "gcp-sa-cloudbuild"):
            self.assertNotIn(forbidden, text)

        self.assertEqual(re.findall(r"[\w.-]+@[\w.-]+\.gserviceaccount\.com", text), ["catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com"])

    def test_los_logs_van_a_cloud_logging(self):
        self.assertEqual(config()["options"]["logging"], "CLOUD_LOGGING_ONLY")
        self.assertNotIn("logsBucket", config()["options"])


class BuildSteps(unittest.TestCase):
    def test_solo_construye_y_sube_la_imagen_exacta(self):
        data = config()

        self.assertEqual(len(data["steps"]), 1)
        step = data["steps"][0]
        self.assertEqual(step["name"], "gcr.io/cloud-builders/docker")
        self.assertEqual(step["args"][0], "build")
        self.assertIn(IMAGE, step["args"])
        self.assertEqual(data["images"], [IMAGE])
        self.assertEqual(step["args"][-1], ".")

    def test_repositorio_y_region_exactos(self):
        text = CONFIG.read_text(encoding="utf-8")
        locations = set(re.findall(r"([a-z0-9-]+)-docker\.pkg\.dev/([a-z0-9-]+)/([a-z0-9-]+)/", text))

        self.assertEqual(locations, {("us-central1", "base-maestra-gn", "catalog-manager-prod")})

    def test_el_tag_es_una_sustitucion_sin_valor_por_defecto_y_nunca_latest(self):
        data = config()

        code = "\n".join(line for line in CONFIG.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))

        self.assertEqual(data["substitutions"], {"_TAG": ""})
        tags = re.findall(r"/backend:([^\s\"']+)", code)
        self.assertEqual(len(tags), 2)                                   # el paso de build y la lista de imagenes
        for tag in tags:
            self.assertEqual(tag, "${_TAG}")
        self.assertNotRegex(code, r":(latest|prod|stable)\b")

    def test_no_hay_un_digest_escrito_a_mano(self):
        self.assertNotRegex(CONFIG.read_text(encoding="utf-8"), r"sha256:[0-9a-f]{64}")

    def test_no_despliega_no_lee_secretos_ni_toca_iam(self):
        text = CONFIG.read_text(encoding="utf-8").lower()
        data = config()

        for forbidden in ("run deploy", "gcloud run", "secretmanager", "availablesecrets", "secretenv", "add-iam", "set-iam", "migrate_", "bq ", "--allow-unauthenticated"):
            self.assertNotIn(forbidden, text)
        self.assertNotIn("availableSecrets", data)
        for step in data["steps"]:
            self.assertNotIn("entrypoint", step)
            self.assertNotIn("secretEnv", step)

    def test_el_digest_se_obtiene_despues_de_leer_el_registro(self):
        text = CONFIG.read_text(encoding="utf-8")

        self.assertIn("image_summary.fully_qualified_digest", text)
        self.assertIn("El despliegue usa el DIGEST, nunca el tag", text)


class SourceContext(unittest.TestCase):
    def rules(self):
        return [line.strip() for line in IGNORE.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")]

    def test_lista_blanca_igual_a_lo_que_copia_el_dockerfile(self):
        copies = re.findall(r"^COPY\s+(\S+)\s", (BACKEND / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
        allowed = [r[1:] for r in self.rules() if r.startswith("!")]

        self.assertEqual(sorted(copies), ["app", "requirements.txt"])
        self.assertEqual(self.rules()[0], "*")
        self.assertEqual(sorted(allowed), ["Dockerfile", "app/", "app/**", "requirements.txt"])
        for source in copies:
            self.assertTrue(any(rule.rstrip("/") in (source, f"{source}/**") or rule == source for rule in allowed), source)

    def test_se_excluyen_los_archivos_sensibles_comunes_tambien_dentro_de_app(self):
        rules = self.rules()
        position = rules.index("!app/**")
        after = rules[position + 1:]

        for pattern in (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "application_default_credentials.json",
                        "*service-account*.json", "*credentials*.json", ".git/", "__pycache__/", "*.pyc", "tests/"):
            self.assertIn(pattern, after, pattern)
        self.assertFalse([r for r in after if r.startswith("!")], "nada se vuelve a incluir despues de las exclusiones")

    def test_no_se_re_incluye_el_env_de_ejemplo_ni_la_configuracion_local(self):
        for pattern in ("!.env", "!.env.example", "!.venv", "!tests"):
            self.assertNotIn(pattern, self.rules())

    def test_el_contexto_es_solo_backend(self):
        self.assertTrue(IGNORE.is_file())
        self.assertFalse((ROOT / ".gcloudignore").exists())
        text = CONFIG.read_text(encoding="utf-8")
        self.assertIn("gcloud builds submit backend", text)


class Handoff(unittest.TestCase):
    def test_el_documento_del_owner_separa_lo_requerido_de_lo_no_requerido(self):
        text = HANDOFF.read_text(encoding="utf-8")

        for heading in ("## REQUIRED", "## NOT REQUIRED"):
            self.assertIn(heading, text)
        for role in ("roles/artifactregistry.writer", "roles/logging.logWriter", "roles/storage.objectViewer", "roles/iam.serviceAccountUser"):
            self.assertIn(role, text)
        required, _, not_required = text.partition("## NOT REQUIRED")
        for role in ("roles/owner", "roles/editor", "roles/storage.admin", "roles/secretmanager.secretAccessor", "roles/run.admin",
                     "roles/iam.serviceAccountTokenCreator", "roles/artifactregistry.admin", "roles/logging.admin"):
            self.assertNotIn(f"| `{role}`", required.split("## REQUIRED")[-1], role)
            self.assertIn(role, not_required)

    def test_el_documento_no_pide_llaves_json(self):
        text = HANDOFF.read_text(encoding="utf-8")

        self.assertIn("USER_MANAGED", text)
        self.assertRegex(text, r"(?i)sin llaves|0 llaves|ninguna llave")


if __name__ == "__main__":
    unittest.main()

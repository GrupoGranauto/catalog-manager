"""A-36: scripts/quarterly_iam_review.py. Auditoria de IAM de SOLO LECTURA. Sin GCP real: un doble responde a los comandos de lectura.

    python -m unittest discover -s tests -v
"""

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "quarterly_iam_review.py"
spec = importlib.util.spec_from_file_location("quarterly_iam_review", SCRIPT)
rv = importlib.util.module_from_spec(spec)
sys.modules["quarterly_iam_review"] = rv
spec.loader.exec_module(rv)

RUNTIME = f"serviceAccount:{rv.RUNTIME_SA}"
NUMBER = "573195873234"
CONDITION = {"title": "solo-secretos-ftp", "expression": f'resource.name.startsWith("projects/{NUMBER}/secrets/ftp-")'}


class FakeGcp:
    """Responde a gcloud/bq de lectura y registra cada comando recibido."""

    def __init__(self):
        self.commands = []
        self.policies = {p: [] for p in rv.ALLOWED_PROJECTS}
        self.policies["base-maestra-gn"] = [
            {"role": "roles/bigquery.jobUser", "members": [RUNTIME]},
            {"role": "roles/secretmanager.secretAccessor", "members": [RUNTIME], "condition": CONDITION},
        ]
        self.service_accounts = {p: [] for p in rv.ALLOWED_PROJECTS}
        self.service_accounts["base-maestra-gn"] = [rv.RUNTIME_SA]
        self.user_keys = {}
        self.datasets = {}
        self.secrets = ["ftp-user", "ftp-password", "credenciales-json"]
        self.secret_policies = {}
        self.services = []
        self.service_policies = {}
        self.deny = set()
        self.registered_projects = list(rv.ALLOWED_PROJECTS[:3])
        self.buckets = [{"name": "otro-sistema"}]
        self.pools = []

    def __call__(self, argv):
        rv.assert_read_only(argv)                                # TODO el trafico del doble pasa por la guardia de solo lectura
        self.commands.append(list(argv))
        text = " ".join(argv)

        for fragment in self.deny:
            if fragment in text:
                return rv.Result(1, "", "ERROR: (gcloud) PERMISSION_DENIED: 403 Forbidden")

        tool = Path(argv[0]).name.lower()

        if tool.startswith("bq"):
            if argv[1] == "query":
                return rv.Result(0, json.dumps([{"p": p} for p in self.registered_projects]))
            project_dataset = argv[-1]
            project, dataset = project_dataset.split(":")
            if (project, dataset) not in self.datasets:
                return rv.Result(1, "", "BigQuery error: Not found: Dataset")
            return rv.Result(0, json.dumps({"access": self.datasets[(project, dataset)]}))

        words = [a for a in argv[1:] if not a.startswith("-")]
        flags = {a.split("=")[0]: a.split("=", 1)[1] for a in argv if a.startswith("--") and "=" in a}
        project = flags.get("--project")

        def out(data):
            return rv.Result(0, json.dumps(data))

        if words[:2] == ["projects", "get-iam-policy"]:
            return out({"bindings": self.policies[words[2]]})
        if words[:3] == ["iam", "service-accounts", "list"]:
            return out([{"email": e} for e in self.service_accounts[project]])
        if words[:4] == ["iam", "service-accounts", "keys", "list"]:
            return out([{"name": f"k{i}"} for i in range(self.user_keys.get(flags["--iam-account"], 0))])
        if words[:2] == ["secrets", "list"]:
            return out([{"name": f"projects/{NUMBER}/secrets/{s}"} for s in self.secrets])
        if words[:2] == ["secrets", "get-iam-policy"]:
            return out({"bindings": self.secret_policies.get(words[2], [])})
        if words[:3] == ["run", "services", "list"]:
            return out([{"metadata": {"name": s, "labels": {"cloud.googleapis.com/location": "us-central1"}}} for s in self.services])
        if words[:3] == ["run", "services", "get-iam-policy"]:
            return out({"bindings": self.service_policies.get(words[3], [])})
        if words[:3] == ["storage", "buckets", "list"]:
            return out(self.buckets)
        if words[:3] == ["logging", "sinks", "list"] or words[:3] == ["logging", "buckets", "list"]:
            return out([])
        if words[:2] == ["organizations", "get-iam-policy"]:
            return rv.Result(1, "", "PERMISSION_DENIED: 403")
        if words[:3] == ["iam", "workload-identity-pools", "list"]:
            return out(self.pools)
        if words[:2] == ["iam", "roles"]:
            return out([])

        return rv.Result(1, "", "comando desconocido")


def run_review(fake):
    return rv.review(rv.Collector(fake, gcloud="gcloud", bq="bq"), project_number=NUMBER)


def findings(snapshot, text=None, severity=None):
    return [f for f in snapshot["findings"] if (text is None or text in f["finding"] or text in f["resource"])
            and (severity is None or f["severity"] == severity)]


class Safety(unittest.TestCase):
    def test_solo_admite_la_cuenta_bdccenter(self):
        run = mock.Mock(return_value=SimpleNamespace(stdout="otra@example.test\n", returncode=0))
        with self.assertRaises(rv.Abort):
            rv.check_identity(run=run, which=lambda name: "gcloud")
        self.assertEqual(run.call_count, 1, "no pide token de otra cuenta")

    def test_sin_sesion_valida_se_detiene(self):
        calls = iter([SimpleNamespace(stdout=rv.ACCOUNT + "\n", returncode=0), SimpleNamespace(stdout="", returncode=1)])
        with self.assertRaises(rv.Abort):
            rv.check_identity(run=lambda *a, **k: next(calls), which=lambda name: "gcloud")

    def test_proyecto_distinto_se_rechaza(self):
        for project in ("otro-proyecto", "base-maestra-huerpel", "*", ""):
            with self.assertRaises(SystemExit):
                rv.main(["--project", project], runner=FakeGcp(), identity=lambda: "gcloud", out=lambda *_: None)

    def test_ningun_comando_toca_un_proyecto_fuera_de_la_lista_cerrada(self):
        fake = FakeGcp()
        run_review(fake)
        seen = set()
        for argv in fake.commands:
            seen.update(a.split("=", 1)[1] for a in argv if a.startswith("--project="))
            if argv[1:3] == ["projects", "get-iam-policy"]:
                seen.add(argv[3])
            if argv[0].startswith("bq") and argv[1] == "show":
                seen.add(argv[-1].split(":")[0])
        self.assertTrue(seen)
        self.assertTrue(seen <= set(rv.ALLOWED_PROJECTS), seen - set(rv.ALLOWED_PROJECTS))

    def test_guardia_rechaza_toda_escritura(self):
        forbidden = [
            ["gcloud", "projects", "add-iam-policy-binding", "base-maestra-gn", "--member=x", "--role=y"],
            ["gcloud", "projects", "remove-iam-policy-binding", "base-maestra-gn"],
            ["gcloud", "projects", "set-iam-policy", "base-maestra-gn", "p.json"],
            ["gcloud", "iam", "service-accounts", "keys", "create", "k.json", "--iam-account=a@b"],
            ["gcloud", "iam", "service-accounts", "keys", "delete", "id", "--iam-account=a@b"],
            ["gcloud", "iam", "service-accounts", "add-iam-policy-binding", "a@b"],
            ["gcloud", "iam", "service-accounts", "create", "x"],
            ["gcloud", "secrets", "add-iam-policy-binding", "s"],
            ["gcloud", "run", "services", "add-iam-policy-binding", "s"],
            ["gcloud", "run", "services", "delete", "s"],
            ["gcloud", "services", "enable", "recommender.googleapis.com"],
            ["gcloud", "storage", "buckets", "add-iam-policy-binding", "gs://b"],
            ["gcloud", "storage", "buckets", "create", "gs://b"],
            ["gcloud", "logging", "sinks", "create", "s", "d"],
            ["gcloud", "projects", "get-iam-policy", "base-maestra-gn", "--apply"],
            ["bq", "update", "p:d"], ["bq", "rm", "-r", "p:d"], ["bq", "mk", "p:d"],
            ["bq", "query", "--use_legacy_sql=false", "DROP TABLE x"],
            ["bq", "query", "--use_legacy_sql=false", "SELECT 1; DELETE FROM t WHERE TRUE"],
            ["curl", "https://example.test"], ["powershell", "-c", "x"],
        ]
        for argv in forbidden:
            with self.subTest(argv=argv):
                with self.assertRaises(rv.Abort):
                    rv.assert_read_only(argv)

    def test_guardia_admite_las_lecturas_conocidas(self):
        allowed = [
            ["gcloud", "projects", "get-iam-policy", "base-maestra-gn", "--format=json"],
            ["gcloud", "iam", "service-accounts", "list", "--project=base-maestra-gn"],
            ["gcloud", "iam", "service-accounts", "keys", "list", "--iam-account=a@b", "--managed-by=user"],
            ["gcloud", "secrets", "get-iam-policy", "ftp-user"], ["gcloud", "run", "services", "get-iam-policy", "s"],
            ["bq", "show", "--format=prettyjson", "p:d"],
            ["bq", "query", "--use_legacy_sql=false", "SELECT DISTINCT proyecto_bigquery FROM t"],
        ]
        for argv in allowed:
            rv.assert_read_only(argv)

    def test_el_script_no_tiene_opciones_de_escritura_ni_llama_a_la_red_por_su_cuenta(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for option in ("--apply", "--fix", "--delete", "--remove", "--grant", "--revoke"):
            self.assertFalse(re.search(r'add_argument\(\s*"' + option, source), option)
        self.assertEqual(len(re.findall(r"subprocess\.run\(", source)), 1)                   # unico lugar que ejecuta: el runner, detras de assert_read_only
        for forbidden in ("requests", "urllib", "setIamPolicy(", "gcloud\", \"services", "services enable"):
            self.assertFalse(forbidden in source.replace('"setiampolicy|', ""), forbidden)

    def test_la_revision_completa_solo_emite_lecturas(self):
        fake = FakeGcp()
        fake.services = ["svc"]
        run_review(fake)                                           # FakeGcp ya pasa cada comando por assert_read_only
        self.assertGreater(len(fake.commands), 20)


class Findings(unittest.TestCase):
    def test_permiso_denegado_es_no_verificable_nunca_sin_hallazgos(self):
        fake = FakeGcp()
        fake.deny = {"projects get-iam-policy gasme-bi"}
        snapshot = run_review(fake)
        self.assertIn("IAM del proyecto gasme-bi", snapshot["not_verifiable"])
        self.assertTrue(findings(snapshot, "NO_VERIFICABLE", "INFO") or findings(snapshot, "IAM del proyecto", "INFO"))
        self.assertIn("IAM de la organizacion", snapshot["not_verifiable"])
        self.assertTrue(any(f["status"] == "BLOCKED" for f in snapshot["findings"]))

    def test_la_organizacion_invisible_se_declara_y_no_se_audita_org_wide(self):
        snapshot = run_review(FakeGcp())
        self.assertTrue(findings(snapshot, "Organizacion"))
        self.assertIn("no es una auditoria org-wide", findings(snapshot, "Organizacion")[0]["finding"])

    def test_personas_enmascaradas_y_cuentas_de_servicio_exactas(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"].append({"role": "roles/owner", "members": ["user:alicia.perez@grupogranauto.mx", "serviceAccount:tecnica@base-maestra-gn.iam.gserviceaccount.com"]})
        snapshot = run_review(fake)
        text = json.dumps(snapshot)
        self.assertNotIn("alicia.perez", text)
        self.assertIn("user:al***@grupogranauto.mx", text)
        self.assertIn("serviceAccount:tecnica@base-maestra-gn.iam.gserviceaccount.com", text)
        self.assertEqual(rv.mask_principal("deleted:user:bob@x.mx?uid=123"), "deleted:user:bo***@x.mx")
        self.assertEqual(rv.mask_principal("allUsers"), "allUsers")

    def test_llaves_user_managed(self):
        fake = FakeGcp()
        fake.service_accounts["gasme-bi"] = ["otra@gasme-bi.iam.gserviceaccount.com"]
        fake.user_keys = {"otra@gasme-bi.iam.gserviceaccount.com": 2}
        snapshot = run_review(fake)
        self.assertEqual(len(findings(snapshot, "USER_MANAGED", "HIGH")), 1)
        fake.user_keys[rv.RUNTIME_SA] = 1
        snapshot = run_review(fake)
        self.assertEqual(findings(snapshot, "USER_MANAGED", "CRITICAL")[0]["resource"], f"cuenta de servicio {rv.RUNTIME_SA}")

    def test_owner_editor_y_roles_amplios(self):
        fake = FakeGcp()
        fake.policies["base-maestra-huerpel"] = [
            {"role": "roles/owner", "members": ["user:uno@grupogranauto.mx"]},
            {"role": "roles/editor", "members": ["serviceAccount:default@developer.gserviceaccount.com"]},
            {"role": "roles/bigquery.admin", "members": ["user:dos@grupogranauto.mx"]},
        ]
        snapshot = run_review(fake)
        self.assertEqual(len(findings(snapshot, "roles/owner", "HIGH")), 1)
        self.assertEqual(len(findings(snapshot, "roles/editor", "HIGH")), 1)
        self.assertEqual(len(findings(snapshot, "roles/bigquery.admin", "MEDIUM")), 1)

    def test_token_creator_y_service_account_user(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"] += [
            {"role": "roles/iam.serviceAccountTokenCreator", "members": ["serviceAccount:x@base-maestra-gn.iam.gserviceaccount.com"]},
            {"role": "roles/iam.serviceAccountUser", "members": ["user:tres@grupogranauto.mx"]},
        ]
        snapshot = run_review(fake)
        self.assertEqual(len(findings(snapshot, "serviceAccountTokenCreator", "HIGH")), 1)
        self.assertEqual(len(findings(snapshot, "serviceAccountUser", "HIGH")), 1)

    def test_all_users_en_proyecto_y_en_cloud_run(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"].append({"role": "roles/viewer", "members": ["allUsers"]})
        fake.services = ["ajeno", "catalog-manager-api-prod"]
        fake.service_policies = {"ajeno": [{"role": "roles/run.invoker", "members": ["allUsers"]}],
                                 "catalog-manager-api-prod": [{"role": "roles/run.invoker", "members": ["allUsers"]}]}
        snapshot = run_review(fake)
        self.assertTrue(findings(snapshot, "allUsers tiene roles/viewer", "HIGH"))
        self.assertEqual(findings(snapshot, "Cloud Run ajeno")[0]["severity"], "MEDIUM")
        self.assertEqual(findings(snapshot, "Cloud Run catalog-manager-api-prod")[0]["severity"], "HIGH")
        self.assertEqual(sorted(snapshot["cloud_run"]["public"]), ["ajeno", "catalog-manager-api-prod"])
        self.assertTrue(snapshot["cloud_run"]["catalog_manager_deployed"])

    def test_catalog_manager_sin_cloud_run_ni_bucket_ni_archivo_de_auditoria(self):
        snapshot = run_review(FakeGcp())
        self.assertIs(snapshot["cloud_run"]["catalog_manager_deployed"], False)
        self.assertIs(snapshot["storage"]["catalog_manager_bucket"], False)
        self.assertEqual(snapshot["logging"], {"audit_bucket": False, "audit_sink": False})
        self.assertEqual(snapshot["identities"]["workload_identity_pools"], 0)
        self.assertIs(snapshot["identities"]["deploy_service_account"], False)

    def test_secretos_acceso_efectivo_con_la_condicion(self):
        snapshot = run_review(FakeGcp())
        self.assertEqual(snapshot["runtime_secret_access"], {"ftp-user": "si", "ftp-password": "si", "credenciales-json": "no"})
        self.assertFalse(findings(snapshot, "credenciales-json"))

    def test_secret_accessor_sin_condicion_es_una_regresion_de_a04(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"] = [{"role": "roles/secretmanager.secretAccessor", "members": [RUNTIME]}]
        snapshot = run_review(fake)
        self.assertEqual(snapshot["runtime_secret_access"]["credenciales-json"], "si")
        self.assertTrue(findings(snapshot, "credenciales-json", "HIGH"))
        self.assertTrue(findings(snapshot, "SIN condicion", "HIGH"))

    def test_condicion_no_evaluable_no_se_da_por_segura(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"] = [{"role": "roles/secretmanager.secretAccessor", "members": [RUNTIME],
                                              "condition": {"title": "rara", "expression": 'request.time < timestamp("2030-01-01T00:00:00Z")'}}]
        snapshot = run_review(fake)
        self.assertEqual(snapshot["runtime_secret_access"]["credenciales-json"], "indeterminado")
        self.assertTrue(findings(snapshot, "credenciales-json", "HIGH"))

    def test_secreto_con_binding_propio_para_la_runtime(self):
        fake = FakeGcp()
        fake.secret_policies["credenciales-json"] = [{"role": "roles/secretmanager.secretAccessor", "members": [RUNTIME]}]
        self.assertEqual(run_review(fake)["runtime_secret_access"]["credenciales-json"], "si")

    def test_runtime_con_roles_fuera_de_perfil_y_firebase_viewer(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"] += [{"role": "roles/editor", "members": [RUNTIME]}, {"role": "roles/firebaseauth.viewer", "members": [RUNTIME]}]
        snapshot = run_review(fake)
        self.assertTrue(findings(snapshot, "fuera de su perfil", "HIGH"))
        self.assertTrue(findings(snapshot, "firebaseauth.viewer", "INFO"))
        self.assertFalse(findings(run_review(FakeGcp()), "firebaseauth.viewer"))

    def test_acceso_de_la_runtime_a_datasets(self):
        fake = FakeGcp()
        sa = {"userByEmail": rv.RUNTIME_SA, "role": "WRITER"}
        fake.datasets = {("base-maestra-gn", "catalog_manager"): [sa], ("base-maestra-gn", "catalog_manager_backups"): [sa],
                         ("base-maestra-gn", "catalog_manager_dev"): [sa], ("base-maestra-gn", "raw_catalogos"): [sa]}
        snapshot = run_review(fake)
        self.assertTrue(findings(snapshot, "auditoria mutable", "MEDIUM"))
        self.assertTrue(findings(snapshot, "respaldos", "HIGH"))
        self.assertTrue(findings(snapshot, "DEV", "LOW"))
        self.assertIn(f"dataset|base-maestra-gn.raw_catalogos|{RUNTIME}|WRITER", snapshot["entries"])

    def test_dataset_publico(self):
        fake = FakeGcp()
        fake.datasets = {("base-maestra-gn", "raw_catalogos"): [{"specialGroup": "allAuthenticatedUsers", "role": "READER"}]}
        self.assertTrue(findings(run_review(fake), "Acceso publico", "HIGH"))

    def test_principals_eliminados_y_dominio_externo(self):
        fake = FakeGcp()
        fake.policies["base-maestra-mena"] = [{"role": "roles/bigquery.user", "members": ["deleted:user:viejo@grupogranauto.mx?uid=1", "user:ext@otro.com"]}]
        snapshot = run_review(fake)
        self.assertTrue(findings(snapshot, "Principal eliminado", "LOW"))
        self.assertTrue(findings(snapshot, "dominio externo", "MEDIUM"))

    def test_proyecto_nuevo_en_la_tabla_de_organizaciones(self):
        fake = FakeGcp()
        fake.registered_projects = ["base-maestra-gn", "proyecto-nuevo"]
        self.assertTrue(findings(run_review(fake), "proyecto-nuevo", "HIGH"))

    def test_severidades_y_estados_validos(self):
        fake = FakeGcp()
        fake.policies["base-maestra-gn"].append({"role": "roles/owner", "members": ["user:uno@grupogranauto.mx"]})
        for item in run_review(fake)["findings"]:
            self.assertIn(item["severity"], rv.SEVERITIES)
            self.assertIn(item["status"], rv.STATUSES)
            self.assertTrue(item["owner"])


class Comparison(unittest.TestCase):
    def snapshot(self, mutate=None):
        fake = FakeGcp()
        fake.policies["base-maestra-huerpel"] = [{"role": "roles/bigquery.user", "members": ["user:ana@grupogranauto.mx"]}]
        if mutate:
            mutate(fake)
        return run_review(fake)

    def test_sin_cambios(self):
        base = self.snapshot()
        changes = rv.compare(base, self.snapshot())
        self.assertEqual({k: len(v) for k, v in changes.items()}, {"added": 0, "removed": 0, "condition_changed": 0, "new_user_managed_keys": 0, "new_public": 0})

    def test_nuevo_principal_y_rol_agregado(self):
        before = self.snapshot()
        after = self.snapshot(lambda f: f.policies["base-maestra-huerpel"].append({"role": "roles/editor", "members": ["user:ana@grupogranauto.mx"]}))
        self.assertEqual(rv.compare(before, after)["added"], ["iam|base-maestra-huerpel|user:an***@grupogranauto.mx|roles/editor|-"])

    def test_rol_eliminado(self):
        before = self.snapshot()
        after = self.snapshot(lambda f: f.policies.__setitem__("base-maestra-huerpel", []))
        self.assertEqual(rv.compare(before, after)["removed"], ["iam|base-maestra-huerpel|user:an***@grupogranauto.mx|roles/bigquery.user|-"])

    def test_llave_nueva_y_binding_publico_nuevo(self):
        before = self.snapshot()

        def mutate(fake):
            fake.service_accounts["gasme-bi"] = ["x@gasme-bi.iam.gserviceaccount.com"]
            fake.user_keys["x@gasme-bi.iam.gserviceaccount.com"] = 1
            fake.services = ["svc"]
            fake.service_policies = {"svc": [{"role": "roles/run.invoker", "members": ["allUsers"]}]}

        changes = rv.compare(before, self.snapshot(mutate))
        self.assertEqual(changes["new_user_managed_keys"], ["sakey|x@gasme-bi.iam.gserviceaccount.com|USER_MANAGED=1"])
        self.assertEqual(changes["new_public"], ["public|run:svc|allUsers|roles/run.invoker"])

    def test_condicion_cambiada(self):
        before = self.snapshot()

        def mutate(fake):
            fake.policies["base-maestra-gn"][1]["condition"] = {"title": CONDITION["title"], "expression": 'resource.name.startsWith("projects/1/secrets/")'}

        changes = rv.compare(before, self.snapshot(mutate))
        self.assertEqual(len(changes["condition_changed"]), 1)
        self.assertIn("secretAccessor", changes["condition_changed"][0])
        # la condicion nueva ya no cubre ftp-*: el acceso efectivo a los secretos cambia y tambien se detecta
        self.assertTrue(all(e.startswith("secret-access|") for e in changes["added"] + changes["removed"]))
        self.assertTrue(any("ftp-user|no" in e for e in changes["added"]))


class Baseline(unittest.TestCase):
    """La primera revision (docs/iam-reviews/2026-Q4.json) esta sanitizada y es comparable."""

    @classmethod
    def setUpClass(cls):
        path = ROOT / "docs" / "iam-reviews" / "2026-Q4.json"
        cls.text = path.read_text(encoding="utf-8")
        cls.data = json.loads(cls.text)

    def test_formato_y_alcance(self):
        self.assertEqual(self.data["schema"], rv.SCHEMA_VERSION)
        self.assertEqual(self.data["account"], rv.ACCOUNT)
        self.assertEqual(self.data["projects"], list(rv.ALLOWED_PROJECTS))
        self.assertIn("IAM de la organizacion", self.data["not_verifiable"])

    def test_sin_datos_personales_ni_secretos(self):
        self.assertIsNone(re.search(r"(user|group|deleted:user|deleted:group):[A-Za-z0-9._-]{3,}@", self.text))
        self.assertIsNone(re.search(r"BEGIN [A-Z ]*PRIVATE KEY|ya29\.|eyJ[A-Za-z0-9_-]{10,}|\b[0-9a-f]{32}\b", self.text))

    def test_estado_de_la_runtime_en_la_base(self):
        self.assertEqual(self.data["runtime_secret_access"]["credenciales-json"], "no")
        self.assertIn(f"sakey|{rv.RUNTIME_SA}|USER_MANAGED=0", self.data["entries"])
        self.assertFalse([e for e in self.data["entries"] if "firebaseauth.viewer" in e and rv.RUNTIME_SA in e])


if __name__ == "__main__":
    unittest.main()

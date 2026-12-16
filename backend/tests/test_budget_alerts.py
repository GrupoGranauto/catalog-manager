"""A-25: scripts/configure_budget_alerts.py y etiquetas de atribucion de costos de BigQuery.

Sin Billing real: el cliente REST es un doble. El presupuesto no se puede aplicar hoy (sin permiso de Billing), asi que
aqui se prueba que el script solo crea cuando TODO esta aprobado y verificado, y que nunca modifica ni borra.
"""

import importlib.util
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from app.services.bq_policy import GovernedClient, safe_label_value

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "configure_budget_alerts.py"
spec = importlib.util.spec_from_file_location("configure_budget_alerts", SCRIPT)
bud = importlib.util.module_from_spec(spec)
sys.modules["configure_budget_alerts"] = bud
spec.loader.exec_module(bud)

ACCOUNT_ID = "billingAccounts/ABCDEF-123456-885FEA"      # ficticio, con el sufijo esperado
CHANNEL = "1234567890"


class FakeApi:
    def __init__(self, **overrides):
        self.state = dict(billing=(200, {"billingEnabled": True, "billingAccountName": ACCOUNT_ID}), number="424242",
                          api_enabled=True, can_manage=True, currency="XXX", budgets=[])
        self.state.update(overrides)
        self.created = []
        self.requests = []

    def billing_info(self):
        return self.state["billing"]

    def project_number(self):
        return self.state["number"]

    def budget_api_enabled(self):
        return self.state["api_enabled"]

    def billing_account(self, account):
        return (200, {"currencyCode": self.state["currency"]}) if self.state["currency"] else (403, {})

    def can_manage_budgets(self, account):
        return self.state["can_manage"]

    def list_budgets(self, account):
        return list(self.state["budgets"])

    def create_budget(self, account, body):
        self.created.append((account, body))
        return {"name": "x"}


def args(**overrides):
    base = dict(amount=Decimal("1234"), channel=f"projects/base-maestra-gn/notificationChannels/{CHANNEL}",
                environment="production", apply=False)
    base.update(overrides)

    return SimpleNamespace(**base)


def run(arguments, api):
    lines = []
    result = bud.run(arguments, api, lines.append)

    return result, "\n".join(lines)


# ---------------------------------------------------------------------------
# 1) Umbrales y cuerpo del presupuesto
# ---------------------------------------------------------------------------
class Definition(unittest.TestCase):
    def test_umbrales_son_exactamente_50_90_100(self):
        self.assertEqual(bud.THRESHOLDS, (0.5, 0.9, 1.0))

        rules = bud.build_budget("424242", Decimal("10"), "XXX", "projects/p/notificationChannels/123456")["thresholdRules"]

        self.assertEqual([r["thresholdPercent"] for r in rules], [0.5, 0.9, 1.0])
        self.assertEqual({r["spendBasis"] for r in rules}, {"CURRENT_SPEND"})

    def test_el_presupuesto_mide_solo_este_proyecto_y_solo_notifica(self):
        body = bud.build_budget("424242", Decimal("2500.50"), "XXX", "projects/p/notificationChannels/123456")

        self.assertEqual(body["budgetFilter"]["projects"], ["projects/424242"])
        self.assertEqual(body["amount"]["specifiedAmount"], {"currencyCode": "XXX", "units": "2500", "nanos": 500000000})
        self.assertEqual(set(body), {"displayName", "budgetFilter", "amount", "thresholdRules", "notificationsRule"})
        self.assertEqual(set(body["notificationsRule"]), {"monitoringNotificationChannels", "disableDefaultIamRecipients"})
        self.assertNotIn("pubsubTopic", json.dumps(body))                 # sin automatizacion (apagado, etc.)

    def test_el_nombre_aclara_que_es_el_proyecto_compartido(self):
        self.assertIn("proyecto compartido", bud.BUDGET_NAME)
        self.assertIn("base-maestra-gn", bud.BUDGET_NAME)

    def test_no_hay_monto_ni_moneda_por_omision(self):
        self.assertIsNone(bud.parse_amount(None))
        self.assertNotRegex(SCRIPT.read_text(encoding="utf-8"), r"\b(USD|MXN|EUR)\b")

    def test_monto_invalido(self):
        for bad in ("0", "-5", "abc", "NaN", "Infinity", "1.234"):
            with self.subTest(amount=bad):
                with self.assertRaises(bud.Abort):
                    bud.parse_amount(bad)

        self.assertEqual(bud.parse_amount("1500"), Decimal("1500"))

    def test_canal_es_un_id_no_un_correo_ni_un_webhook(self):
        for bad in ("a@b.mx", "https://hooks.example.com/x", "projects/otro/notificationChannels/123456", "12"):
            with self.subTest(channel=bad):
                with self.assertRaises(bud.Abort):
                    bud.validate_channel(bad)

        self.assertIsNone(bud.validate_channel(None))


# ---------------------------------------------------------------------------
# 2) Dry-run
# ---------------------------------------------------------------------------
class DryRun(unittest.TestCase):
    def test_no_escribe_nada_ni_siquiera_cuando_todo_esta_listo(self):
        api = FakeApi()
        result, _ = run(args(apply=False), api)

        self.assertEqual(result, "DRY_RUN")
        self.assertEqual(api.created, [])

    def test_funciona_sin_sesion_y_muestra_pendientes(self):
        result, output = run(args(amount=None, channel=None, environment=None), None)

        self.assertEqual(result, "DRY_RUN")
        self.assertIn("Budget amount: PENDIENTE", output)
        self.assertIn("Currency: PENDIENTE", output)
        self.assertIn("Notification: PENDIENTE", output)
        self.assertIn("Apply allowed: NO", output)
        self.assertIn("Billing account: PENDIENTE", output)

    def test_muestra_los_umbrales_y_el_alcance_compartido(self):
        _, output = run(args(), FakeApi())

        for percent in ("- 50 %", "- 90 %", "- 100 %"):
            self.assertIn(percent, output)

        self.assertIn("proyecto compartido", output)

    def test_la_cuenta_de_facturacion_sale_enmascarada(self):
        _, output = run(args(), FakeApi())

        self.assertIn("Billing account: ******885FEA", output)
        self.assertNotIn("ABCDEF", output)
        self.assertNotIn("123456-885FEA", output)

    def test_con_todo_listo_el_dry_run_dice_que_se_podria_aplicar(self):
        _, output = run(args(), FakeApi())

        self.assertIn("Apply allowed: SI", output)

    def test_sin_permiso_de_billing_y_con_api_apagada_dice_por_que_no(self):
        _, output = run(args(), FakeApi(can_manage=False, api_enabled=False, currency=None))

        self.assertIn("Apply allowed: NO", output)
        self.assertIn("insufficient Billing permissions", output)
        self.assertIn("Budget API deshabilitada", output)
        self.assertIn("moneda", output)


# ---------------------------------------------------------------------------
# 3) --apply exige TODO
# ---------------------------------------------------------------------------
class Apply(unittest.TestCase):
    def assert_blocked(self, api, **overrides):
        with self.assertRaises(bud.Abort):
            run(args(apply=True, **overrides), api)

        self.assertEqual(api.created, [])

    def test_monto_ausente(self):
        self.assert_blocked(FakeApi(), amount=None)

    def test_canal_ausente(self):
        self.assert_blocked(FakeApi(), channel=None)

    def test_sin_environment_production(self):
        for env in (None, "development"):
            self.assert_blocked(FakeApi(), environment=env)

    def test_sin_permiso_de_billing(self):
        self.assert_blocked(FakeApi(can_manage=False))

    def test_api_de_presupuestos_deshabilitada_y_el_script_no_la_habilita(self):
        api = FakeApi(api_enabled=False)
        self.assert_blocked(api)

        source = SCRIPT.read_text(encoding="utf-8").lower()

        for forbidden in ("services enable", ":enable", "serviceusage.googleapis.com/v1/projects/{allowed_project}/services/{budget_api}:"):
            self.assertNotIn(forbidden, source)

    def test_moneda_no_obtenida(self):
        self.assert_blocked(FakeApi(currency=None))

    def test_sin_sesion(self):
        with self.assertRaises(bud.Abort):
            run(args(apply=True), None)

    def test_cuenta_de_facturacion_distinta_de_la_esperada(self):
        self.assert_blocked(FakeApi(billing=(200, {"billingEnabled": True, "billingAccountName": "billingAccounts/AAAAAA-BBBBBB-CCCCCC"})))

    def test_cuenta_no_verificable(self):
        self.assert_blocked(FakeApi(billing=(403, {})))

    def test_facturacion_deshabilitada(self):
        self.assert_blocked(FakeApi(billing=(200, {"billingEnabled": False, "billingAccountName": ACCOUNT_ID})))

    def test_con_todo_correcto_crea_un_presupuesto_con_la_moneda_de_la_cuenta(self):
        api = FakeApi(currency="ZZZ")
        result, output = run(args(apply=True), api)

        self.assertEqual(result, "CREATED")
        self.assertEqual(len(api.created), 1)

        account, body = api.created[0]

        self.assertEqual(account, ACCOUNT_ID)
        self.assertEqual(body["amount"]["specifiedAmount"], {"currencyCode": "ZZZ", "units": "1234"})
        self.assertEqual(body["budgetFilter"]["projects"], ["projects/424242"])
        self.assertEqual(body["notificationsRule"]["monitoringNotificationChannels"],
                         [f"projects/base-maestra-gn/notificationChannels/{CHANNEL}"])
        self.assertNotIn("ABCDEF", output)

    def test_presupuesto_existente_no_se_sobrescribe(self):
        by_name = {"displayName": bud.BUDGET_NAME, "thresholdRules": []}
        by_scope = {"displayName": "otro", "budgetFilter": {"projects": ["projects/424242"]},
                    "thresholdRules": [{"thresholdPercent": t} for t in (0.5, 0.9, 1.0)]}

        for existing in (by_name, by_scope):
            api = FakeApi(budgets=[existing])
            result, _ = run(args(apply=True), api)

            self.assertEqual(result, "SKIPPED_EXISTS")
            self.assertEqual(api.created, [])

    def test_presupuestos_ajenos_no_cuentan_como_equivalentes(self):
        other = {"displayName": "Presupuesto de otro sistema", "budgetFilter": {"projects": ["projects/999"]},
                 "thresholdRules": [{"thresholdPercent": 0.8}]}
        api = FakeApi(budgets=[other])
        result, _ = run(args(apply=True), api)

        self.assertEqual(result, "CREATED")
        self.assertEqual(len(api.created), 1)


# ---------------------------------------------------------------------------
# 4) Alcance cerrado, identidad y ausencia de acciones destructivas
# ---------------------------------------------------------------------------
class Scope(unittest.TestCase):
    def test_solo_base_maestra_gn_y_no_hay_parametro_de_proyecto(self):
        self.assertEqual(bud.ALLOWED_PROJECT, "base-maestra-gn")

        with self.assertRaises(SystemExit):
            bud.main(["--project", "base-maestra-huerpel"], identity=lambda need_token: None)

        source = SCRIPT.read_text(encoding="utf-8")

        self.assertNotIn("--project", source.replace("(no hay --project)", ""))
        self.assertNotIn("base-maestra-huerpel", source)
        self.assertNotIn("base-maestra-mena", source)

    def test_identidad_distinta_de_bdccenter_aborta_sin_pedir_token(self):
        calls = []

        def runner(cmd, **kwargs):
            calls.append(cmd)
            return SimpleNamespace(stdout="otra@grupogranauto.mx", returncode=0)

        with self.assertRaises(bud.Abort):
            bud.check_identity(run=runner, which=lambda name: "gcloud")

        self.assertEqual(len(calls), 1)

    def test_main_no_toca_billing_si_la_identidad_es_incorrecta(self):
        def identity(need_token):
            raise bud.Abort("cuenta incorrecta")

        with self.assertRaises(SystemExit):
            bud.main(["--apply"], identity=identity)

    def test_sin_sesion_el_dry_run_sigue_y_apply_aborta(self):
        def runner(cmd, **kwargs):
            if "get-value" in cmd:
                return SimpleNamespace(stdout=bud.ACCOUNT, returncode=0)
            return SimpleNamespace(stdout="", returncode=1)

        self.assertIsNone(bud.check_identity(run=runner, which=lambda name: "gcloud", need_token=False))

        with self.assertRaises(bud.Abort):
            bud.check_identity(run=runner, which=lambda name: "gcloud", need_token=True)

    def test_no_existe_borrado_modificacion_ni_apagado_automatico(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertNotRegex(source, r'"(DELETE|PATCH|PUT)"')
        self.assertNotRegex(source.lower(), r"projects/.*:disable|billingenabled\"?\s*[:=]\s*false|updatebillinginfo|stop_service|shutdown|"
                                            r"pubsubtopic|cloudfunctions|delete_budget")

    def test_solo_el_metodo_post_crea_y_el_unico_post_de_escritura_es_el_presupuesto(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertEqual(source.count('"POST"'), 2)                         # testIamPermissions (solo lectura) y crear presupuesto
        self.assertIn("/budgets", source)

    def test_el_token_no_se_imprime_ni_se_guarda(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertNotRegex(source, r"print\([^)]*token|log\([^)]*token")

    def test_el_id_completo_de_la_cuenta_no_esta_en_el_repositorio(self):
        self.assertEqual(bud.EXPECTED_BILLING_SUFFIX, "885FEA")
        self.assertEqual(len(bud.EXPECTED_BILLING_SUFFIX), 6)

        for path in (SCRIPT, ROOT / "docs" / "presupuesto-costos.md"):
            if path.exists():
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"[0-9A-F]{6}-[0-9A-F]{6}-885FEA")


# ---------------------------------------------------------------------------
# 5) Atribucion de costos: etiquetas de BigQuery
# ---------------------------------------------------------------------------
class FakeJob:
    pass


class FakeInner:
    def __init__(self):
        self.configs = []

    def query(self, sql, job_config=None, **kwargs):
        self.configs.append(job_config)
        return FakeJob()


class CostLabels(unittest.TestCase):
    def labels_of(self, base_labels, sql="SELECT 1"):
        inner = FakeInner()
        GovernedClient(inner, "catalog_manager", base_labels=base_labels).query(sql)

        return inner.configs[0].labels

    def test_los_jobs_llevan_application_y_environment(self):
        labels = self.labels_of({"application": "catalog-manager", "environment": "production"})

        self.assertEqual(labels["application"], "catalog-manager")
        self.assertEqual(labels["environment"], "production")

    def test_se_conservan_las_etiquetas_de_a09(self):
        labels = self.labels_of({"application": "catalog-manager", "environment": "development"})

        self.assertEqual(labels["app"], "catalog-manager")
        self.assertIn("operation", labels)

    def test_sin_etiquetas_base_el_comportamiento_de_a09_no_cambia(self):
        self.assertEqual(self.labels_of(None), {"app": "catalog-manager", "operation": "data-read", "cm_protocol": "lk2"})

    def test_valores_no_seguros_no_se_etiquetan_nunca(self):
        labels = self.labels_of({"application": "catalog-manager", "environment": "usuario@correo.mx", "request_id": "a/b"})

        self.assertEqual(labels["application"], "catalog-manager")
        self.assertNotIn("environment", labels)
        self.assertNotIn("request_id", labels)

    def test_el_servicio_real_etiqueta_con_el_entorno_activo_y_sin_pii(self):
        from app.services.bigquery_service import bigquery_service

        base = bigquery_service.client._base_labels

        self.assertEqual(base, {"application": "catalog-manager", "environment": "test"})
        self.assertEqual(set(base), {"application", "environment"})        # nada de email, request_id, ids

        for value in base.values():
            self.assertNotIn("@", value)
            self.assertEqual(safe_label_value(value), value)


class Documentation(unittest.TestCase):
    def test_el_documento_cubre_lo_comprometido(self):
        text = (ROOT / "docs" / "presupuesto-costos.md").read_text(encoding="utf-8").lower()

        for needle in ("proyecto compartido", "50 %", "90 %", "100 %", "pendiente", "dry-run", "a-21", "bigquery",
                       "atribuible", "no atribuible", "billing export", "a-12", "no hace"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()

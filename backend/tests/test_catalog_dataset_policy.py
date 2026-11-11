"""Politica pura de datasets destino (F-A): sin BigQuery, FastAPI, red ni credenciales.

    python -m unittest discover -s tests -p "test_catalog_dataset_policy.py" -v
"""

import unittest

from app.services import catalog_dataset_policy as policy
from app.services.catalog_dataset_policy import AllowlistEntry, Barrier

P = "base-maestra-gn"
BARRIER = Barrier(
    destinations=frozenset({(P, "raw_catalogos"), (P, "raw_extra")}),
    forbidden=frozenset({"catalog_manager", "catalog_manager_dev", "catalog_manager_backups"}),
    technical=frozenset({(P, "catalog_manager")}),
)


def entry(org="o1", dataset="raw_catalogos", default=False, active=True, project=P):
    return AllowlistEntry(org, project, dataset, default, active)


class Formato(unittest.TestCase):
    def test_dataset_valido(self):
        for value in ("raw_catalogos", "A1_b2", "x"):
            self.assertIsNone(policy.dataset_format_problem(value), value)

    def test_dataset_invalido(self):
        for value in ("", None, 5, "con espacio", "a-b", "a.b", "a`b", " raw", "raw ", "ñ", "a" * 1025, "a;b"):
            self.assertIsNotNone(policy.dataset_format_problem(value), repr(value))

    def test_proyecto(self):
        self.assertIsNone(policy.project_format_problem("base-maestra-gn"))
        for value in ("", None, "ABC-123", "a", "-abc-def", "abc-def-", "abc def"):
            self.assertIsNotNone(policy.project_format_problem(value), repr(value))


class Evaluacion(unittest.TestCase):
    def evaluate(self, entries, requested, project=P):
        return policy.evaluate_catalog_dataset("o1", project, entries, requested, BARRIER)

    def test_sin_dataset_pedido_usa_el_default(self):
        d = self.evaluate([entry(default=True)], None)
        self.assertTrue(d.allowed)
        self.assertEqual((d.project, d.dataset, d.is_default), (P, "raw_catalogos", True))

    def test_sin_default_falla(self):
        d = self.evaluate([entry()], None)
        self.assertEqual((d.allowed, d.reason), (False, policy.REASON_NO_DEFAULT))

    def test_default_inactivo_no_cuenta(self):
        d = self.evaluate([entry(default=True, active=False)], None)
        self.assertEqual(d.reason, policy.REASON_NO_DEFAULT)

    def test_varios_permitidos(self):
        entries = [entry(default=True), entry(dataset="raw_extra")]
        d = self.evaluate(entries, "raw_extra")
        self.assertTrue(d.allowed)
        self.assertFalse(d.is_default)
        self.assertTrue(self.evaluate(entries, "raw_catalogos").is_default)

    def test_formato_invalido_antes_que_nada(self):
        for value in ("", "a b", "a.b", "x`y"):
            self.assertEqual(self.evaluate([entry(default=True)], value).reason, policy.REASON_INVALID_FORMAT, value)

    def test_proyecto_incorrecto(self):
        self.assertEqual(self.evaluate([entry(default=True)], None, project="").reason, policy.REASON_INVALID_FORMAT)
        # la allowlist es de otro proyecto: no coincide con el de la organizacion
        d = self.evaluate([entry(default=True, project="otro-proyecto-x")], "raw_catalogos")
        self.assertEqual(d.reason, policy.REASON_NOT_IN_ORGANIZATION_ALLOWLIST)

    def test_no_en_allowlist_organizacional(self):
        self.assertEqual(self.evaluate([entry(default=True)], "raw_extra").reason, policy.REASON_NOT_IN_ORGANIZATION_ALLOWLIST)

    def test_allowlist_de_otra_organizacion_no_cuenta(self):
        d = policy.evaluate_catalog_dataset("o1", P, [entry(org="o2", default=True)], "raw_catalogos", BARRIER)
        self.assertEqual(d.reason, policy.REASON_NOT_IN_ORGANIZATION_ALLOWLIST)

    def test_inactivo(self):
        self.assertEqual(self.evaluate([entry(default=True), entry(dataset="raw_extra", active=False)], "raw_extra").reason, policy.REASON_INACTIVE)

    def test_permitido_por_organizacion_pero_bloqueado_por_entorno(self):
        d = self.evaluate([entry(default=True), entry(dataset="raw_otro")], "raw_otro")
        self.assertEqual(d.reason, policy.REASON_NOT_IN_ENVIRONMENT)

    def test_dataset_de_metadata_y_backups_prohibidos_aunque_la_organizacion_los_liste(self):
        for dataset in ("catalog_manager", "catalog_manager_dev", "catalog_manager_backups"):
            entries = [entry(dataset=dataset, default=True)]
            self.assertEqual(self.evaluate(entries, dataset).reason, policy.REASON_FORBIDDEN_DATASET, dataset)
            self.assertEqual(self.evaluate(entries, None).reason, policy.REASON_FORBIDDEN_DATASET, dataset)

    def test_prohibido_sin_distinguir_mayusculas(self):
        entries = [entry(dataset="Catalog_Manager", default=True)]
        self.assertEqual(self.evaluate(entries, "Catalog_Manager").reason, policy.REASON_FORBIDDEN_DATASET)

    def test_el_nombre_no_autoriza(self):
        # raw_/int_/bi_ no estan en la barrera: no se admiten por convencion de nombre
        for dataset in ("raw_nuevo", "int_catalogos", "bi_ventas"):
            entries = [entry(dataset=dataset, default=True)]
            self.assertEqual(self.evaluate(entries, dataset).reason, policy.REASON_NOT_IN_ENVIRONMENT, dataset)


class ConfigOrganizacion(unittest.TestCase):
    def test_valida(self):
        self.assertTrue(policy.evaluate_organization_config(P, "raw_catalogos", BARRIER).allowed)

    def test_rechazos(self):
        cases = [
            (("", "raw_catalogos"), policy.REASON_INVALID_FORMAT),
            ((P, ""), policy.REASON_INVALID_FORMAT),
            ((P, "a b"), policy.REASON_INVALID_FORMAT),
            ((P, "catalog_manager"), policy.REASON_FORBIDDEN_DATASET),
            ((P, "raw_otro"), policy.REASON_NOT_IN_ENVIRONMENT),
            (("otro-proyecto-x", "raw_catalogos"), policy.REASON_NOT_IN_ENVIRONMENT),
        ]
        for args, reason in cases:
            self.assertEqual(policy.evaluate_organization_config(*args, BARRIER).reason, reason, args)


class Integridad(unittest.TestCase):
    ORGS = {"o1": P, "o2": P}

    def codes(self, entries, barrier=BARRIER):
        return {p.code for p in policy.allowlist_problems(self.ORGS, entries, barrier)}

    def test_valida(self):
        self.assertEqual(self.codes([entry("o1", default=True), entry("o2", default=True)]), set())

    def test_varias_orgs_mismo_dataset_y_dataset_distinto_por_org(self):
        self.assertEqual(self.codes([entry("o1", default=True), entry("o2", "raw_extra", default=True)]), set())

    def test_duplicado(self):
        self.assertIn(policy.PROBLEM_DUPLICATE, self.codes([entry("o1", default=True), entry("o1"), entry("o2", default=True)]))

    def test_dos_defaults(self):
        found = self.codes([entry("o1", default=True), entry("o1", "raw_extra", default=True), entry("o2", default=True)])
        self.assertIn(policy.PROBLEM_MULTIPLE_DEFAULTS, found)

    def test_default_inactivo(self):
        found = self.codes([entry("o1", default=True, active=False), entry("o1", "raw_extra"), entry("o2", default=True)])
        self.assertIn(policy.PROBLEM_INACTIVE_DEFAULT, found)

    def test_organizacion_sin_activos(self):
        self.assertIn(policy.PROBLEM_NO_ACTIVE_ENTRY, self.codes([entry("o1", default=True)]))

    def test_proyecto_distinto_al_de_la_organizacion(self):
        found = self.codes([entry("o1", default=True, project="otro-proyecto-x"), entry("o2", default=True)])
        self.assertIn(policy.PROBLEM_PROJECT_MISMATCH, found)

    def test_vacios_y_formato(self):
        self.assertIn(policy.PROBLEM_EMPTY_VALUE, self.codes([entry("o1", dataset="", default=True), entry("o2", default=True)]))
        self.assertIn(policy.PROBLEM_INVALID_FORMAT, self.codes([entry("o1", dataset="a b", default=True), entry("o2", default=True)]))

    def test_prohibido_y_fuera_de_entorno(self):
        found = self.codes([entry("o1", "catalog_manager", default=True), entry("o2", "raw_otro", default=True)])
        self.assertIn(policy.PROBLEM_FORBIDDEN_DATASET, found)
        self.assertIn(policy.PROBLEM_NOT_IN_ENVIRONMENT, found)


class Backfill(unittest.TestCase):
    def orgs(self, *rows):
        return [{"organizacion_id": o, "proyecto_bigquery": p, "dataset_catalogos": d} for o, p, d in rows]

    def test_inserta_default_activo(self):
        plan = policy.plan_backfill(self.orgs(("o1", P, "raw_catalogos")), [], BARRIER)
        self.assertEqual(plan.inserts, [AllowlistEntry("o1", P, "raw_catalogos", True, True)])
        self.assertEqual((plan.already, plan.anomalies), ([], []))

    def test_idempotente(self):
        existing = [entry("o1", default=True)]
        plan = policy.plan_backfill(self.orgs(("o1", P, "raw_catalogos")), existing, BARRIER)
        self.assertEqual(plan.inserts, [])
        self.assertEqual(len(plan.already), 1)

    def test_org_con_default_distinto_no_roba_el_default(self):
        existing = [entry("o1", "raw_extra", default=True)]
        plan = policy.plan_backfill(self.orgs(("o1", P, "raw_catalogos")), existing, BARRIER)
        self.assertEqual([e.es_default for e in plan.inserts], [False])

    def test_anomalias_no_se_insertan_ni_se_corrigen(self):
        rows = self.orgs(("o1", P, ""), ("o2", "", "raw_catalogos"), ("o3", P, "catalog_manager"), ("o4", P, "raw_otro"), ("o5", P, "a b"), ("", P, "raw_catalogos"))
        plan = policy.plan_backfill(rows, [], BARRIER)
        self.assertEqual(plan.inserts, [])
        self.assertEqual(len(plan.anomalies), 6)
        self.assertEqual(
            [p.code for p in plan.anomalies],
            [policy.PROBLEM_EMPTY_VALUE, policy.PROBLEM_EMPTY_VALUE, policy.PROBLEM_FORBIDDEN_DATASET, policy.PROBLEM_NOT_IN_ENVIRONMENT, policy.PROBLEM_INVALID_FORMAT, policy.PROBLEM_EMPTY_VALUE],
        )

    def test_varias_orgs_mismo_dataset(self):
        plan = policy.plan_backfill(self.orgs(("o1", P, "raw_catalogos"), ("o2", P, "raw_catalogos")), [], BARRIER)
        self.assertEqual(len(plan.inserts), 2)
        self.assertTrue(all(e.es_default for e in plan.inserts))


class Pureza(unittest.TestCase):
    def test_no_importa_infraestructura(self):
        import ast
        from pathlib import Path

        tree = ast.parse(Path(policy.__file__).read_text(encoding="utf8"))
        imported = {n.module.split(".")[0] if isinstance(n, ast.ImportFrom) else a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in (n.names if isinstance(n, ast.Import) else [n])}
        self.assertFalse(imported & {"google", "fastapi", "requests", "httpx", "urllib", "socket", "app"}, imported)


if __name__ == "__main__":
    unittest.main()

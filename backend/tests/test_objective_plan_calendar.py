"""Tabla de dias de los planes de objetivos: periodos generados y candado de entorno. Datos inventados; sin BigQuery."""

import unittest
from datetime import date
from types import SimpleNamespace

from app.environments import Environment, EnvironmentViolation, check_sql
from app.services import objective_plan as op
from app.services import objective_plan_calendar as calendar
from app.services.bq_policy import GovernedClient

TABLE = "otro-proyecto.calendarios.nis_dias"


def row(month, period, start, end):
    return {"mes": month, "periodo": period, "desde": date.fromisoformat(start), "hasta": date.fromisoformat(end)}


ROWS = [
    row("2027-01", "SEMANA 1", "2027-01-01", "2027-01-03"),
    row("2027-01", "SEMANA 6", "2027-02-01", "2027-02-01"),
    row("2027-01", "CIERRE", "2027-02-02", "2027-02-02"),
    row("2027-02", "SEMANA 1", "2027-02-03", "2027-02-07"),
]


def settings(env):
    return SimpleNamespace(environment=env, google_cloud_project="base-maestra-gn", catalog_manager_dataset="catalog_manager")


class CalendarTest(unittest.TestCase):
    def test_month_periods_follow_the_table_and_not_the_natural_month(self):
        self.assertEqual(calendar.periods(ROWS, "meses", "2027-01", 2), [
            {"key": "2027-01", "start": "2027-01-01", "end": "2027-02-02"},
            {"key": "2027-02", "start": "2027-02-03", "end": "2027-02-07"},
        ])

    def test_week_keys_follow_the_bi_convention(self):
        self.assertEqual([item["key"] for item in calendar.periods(ROWS, "semanas", "2027-01", 1)], ["2027-01 SEMANA 1", "2027-01 SEMANA 6", "2027-01 CIERRE"])

    def test_a_missing_month_stops_everything(self):
        with self.assertRaises(op.PlanError) as raised:
            calendar.periods(ROWS, "meses", "2027-01", 3)
        self.assertIn("2027-03", raised.exception.message)

    def test_a_period_with_two_ranges_is_rejected(self):
        with self.assertRaises(op.PlanError):
            calendar.periods(ROWS + [row("2027-01", "SEMANA 1", "2027-01-02", "2027-01-03")], "semanas", "2027-01", 1)

    def test_month_range_crosses_the_year(self):
        self.assertEqual(calendar.month_range("2027-11", 4), (date(2027, 11, 1), date(2028, 2, 1)))
        for first, months in (("2027-13", 1), ("2027-01", 0), ("2027-01", 25), ("", 1)):
            with self.assertRaises(op.PlanError):
                calendar.month_range(first, months)

    def test_only_a_full_path_is_accepted(self):
        self.assertEqual(calendar.clean_table(f" `{TABLE}` "), TABLE)
        self.assertEqual(calendar.clean_table(""), "")
        for bad in ("catalogos.nis_dias", "a.b.c` UNION SELECT 1 --", "otro-proyecto.calendarios.nis dias", "otro-proyecto.calendarios.nis_dias; DROP"):
            with self.assertRaises(op.PlanError):
                calendar.clean_table(bad)

    def test_the_guard_only_opens_the_configured_table_in_production(self):
        sql = calendar.query(TABLE)
        check_sql(settings(Environment.PRODUCTION), sql, TABLE)

        for env, source in ((Environment.PRODUCTION, None), (Environment.PRODUCTION, "otro-proyecto.otro.nis_dias"), (Environment.DEVELOPMENT, TABLE)):
            with self.assertRaises(EnvironmentViolation):
                check_sql(settings(env), sql, source)

    def test_the_control_dataset_is_never_an_external_source(self):
        control = "otro-proyecto.catalog_manager.usuarios"
        with self.assertRaises(EnvironmentViolation):
            check_sql(settings(Environment.PRODUCTION), f"SELECT 1 FROM `{control}`", control)

    def test_an_external_source_only_admits_a_read(self):
        client = GovernedClient(SimpleNamespace(), metadata_dataset="catalog_manager", sql_guard=lambda *args: None)
        with self.assertRaises(ValueError):
            client.query(f"DELETE FROM `{TABLE}` WHERE TRUE", external_source=TABLE)


if __name__ == "__main__":
    unittest.main()

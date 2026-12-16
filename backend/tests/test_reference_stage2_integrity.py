"""CAT-LOOKUP §36: palabra reservada (B1), WITH RECURSIVE (B2), fallo seguro del estado de inactivos (R1) y etiqueta de version de los jobs. Sin red.

NADA de esto valida SQL en BigQuery: son comprobaciones estaticas del texto contra reglas documentadas de GoogleSQL y simulaciones de Python.
"""

import re
import unittest
from pathlib import Path
from unittest import mock

from google.api_core.exceptions import Forbidden, ServiceUnavailable
from google.cloud import bigquery

from reference_stage2_world import StageTwoBase, cid

from app.services import bq_policy
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [*sorted((ROOT / "backend" / "app" / "services").glob("reference_*.py")), ROOT / "scripts" / "activate_reference_protection.py"]
# https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/lexical#reserved_keywords
RESERVED = frozenset("""all and any array as asc assert_rows_modified at between by case cast collate contains create cross cube current default define desc distinct else end enum escape
except exclude exists extract false fetch following for from full group grouping groups hash having if ignore in inner intersect interval into is join lateral left like limit lookup merge
natural new no not null nulls of on or order outer over partition preceding proto qualify range recursive respect right rollup rows select set some struct tablesample then to treat true
unbounded union unnest using when where window with within""".split())
SYNTAX_AFTER_AS = frozenset({"struct", "select"})          # `SELECT AS STRUCT` y `CREATE TABLE ... AS SELECT` son sintaxis, no un alias
USER = "u-1"
P = cid(1)


def reserved_aliases(sql: str) -> list[str]:
    return [word for word in re.findall(r"\bAS\s+([A-Za-z_]+)\b", sql) if word.lower() in RESERVED - SYNTAX_AFTER_AS]


class ReservedWords(unittest.TestCase):
    def test_ningun_alias_es_palabra_reservada(self):
        self.assertEqual(reserved_aliases("SELECT ARRAY(SELECT 1) AS rows"), ["rows"])               # control negativo
        self.assertEqual({path.name: reserved_aliases(path.read_text(encoding="utf-8")) for path in SOURCES}, {path.name: [] for path in SOURCES})


class CycleCheck(unittest.TestCase):
    def statements(self):
        return rg.reference_field_steps([], {"catalogo_id": cid(2), "campo_llave_id": "k", "campo_presentacion_id": "p"})[0].split("\n")

    def test_with_recursive_es_una_sentencia_de_nivel_superior(self):
        found = [line for line in self.statements() if "WITH RECURSIVE" in line]

        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("WITH RECURSIVE "))
        self.assertTrue(found[0].endswith("FROM reach;"))

    def test_aborta_con_el_codigo_de_ciclo_tambien_al_agotar_la_profundidad(self):
        line = next(line for line in self.statements() if line.startswith("WITH RECURSIVE "))

        self.assertIn(f"IF(COUNTIF(reach.node = @catalogo_id OR reach.depth >= {rg.MAX_CYCLE_DEPTH}) = 0, 'ok', ERROR('{rk.REFERENCE_CYCLE}'))", line)
        self.assertIn(f"WHERE reach.depth < {rg.MAX_CYCLE_DEPTH}", line)
        self.assertEqual(rk.code_from_error(Exception(rk.REFERENCE_CYCLE)), rk.REFERENCE_CYCLE)


class FailClosed(StageTwoBase):
    """Si no se puede saber si hay registros inactivos, no se escribe."""

    def setUp(self):
        super().setUp()
        self.w.catalog(1, protected=True, conserva_bajas=True, extra=[("clave", "STRING"), ("foto", "IMAGEN")])
        self.w.add(P, "r-a", clave="A1")

    def test_error_al_leer_la_tabla_no_escribe(self):
        writes = {
            "alta": lambda: catalog_service.create_record(P, {"clave": "B1"}, USER),
            "edicion": lambda: catalog_service.update_record(P, "r-a", {"clave": "Z"}, USER),
            "imagen": lambda: catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER),
            "previa a la subida": lambda: rg.assert_record_active(catalog_service.get_catalog(P), "r-a"),
        }

        for error in (ServiceUnavailable("x"), Forbidden("x"), TimeoutError()):
            for name, write in writes.items():
                before = [dict(r) for r in self.w.rows(P)]

                with self.subTest(f"{name} {type(error).__name__}"), mock.patch.object(catalog_service, "_fetch_table", side_effect=error):
                    with self.assertRaises(rk.ReferenceKeyRejection) as rejected:
                        write()

                    self.assertEqual((rejected.exception.code, rejected.exception.status_code), (rk.REFERENCE_STATE_UNAVAILABLE, 503))
                    self.assertEqual((self.w.rows(P), self.w.commits), (before, 0))

    def test_tabla_inexistente_sigue_significando_sin_columna(self):
        with mock.patch.object(catalog_service, "_fetch_table", return_value=None):
            self.assertIs(rg._has_column(catalog_service.get_catalog(P), "_activo"), False)

    def test_un_catalogo_no_involucrado_no_consulta_la_columna(self):
        self.w.catalogs[P].update(proteccion_estado=None, conserva_bajas=False)

        with mock.patch.object(rg, "_has_column", side_effect=AssertionError("no debe consultarse")):
            self.assertIsNone(rg.involved_plan(catalog_service.get_catalog(P)))


class DeactivationDate(unittest.TestCase):
    def test_fecha_de_baja_es_date_de_hermosillo(self):
        source = (ROOT / "backend" / "app" / "services" / "reference_guard.py").read_text(encoding="utf-8")

        self.assertEqual(re.findall(r"`_fecha_baja` = ([A-Z_]+(?:\('[^']*'\)|\(\))?)", source), ["CURRENT_DATE('America/Hermosillo')", "NULL"])


class VersionLabel(unittest.TestCase):
    def test_consultas_y_cargas_de_la_api_llevan_la_etiqueta(self):
        raw = mock.MagicMock()
        client = bq_policy.GovernedClient(raw, "metadata_test")

        client.query("SELECT 1")
        self.assertEqual(raw.query.call_args.kwargs["job_config"].labels[bq_policy.PROTOCOL_LABEL], bq_policy.PROTOCOL_VALUE)

        client.load_table_from_file(b"", "p.d.t", job_config=bigquery.LoadJobConfig())
        self.assertEqual(raw.load_table_from_file.call_args.kwargs["job_config"].labels[bq_policy.PROTOCOL_LABEL], bq_policy.PROTOCOL_VALUE)


if __name__ == "__main__":
    unittest.main()

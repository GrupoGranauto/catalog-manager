"""Colores del icono de la organizacion (fondo y letras): formato #RRGGBB, normalizacion, predeterminados y escritura parametrizada.

    python -m unittest discover -s tests -v
"""

import unittest
from unittest import mock

from dataset_stub import legacy_organization_validation

from fastapi import HTTPException

from app.services import organization_service as org_module
from app.services import visibility as vis
from app.utils import org_colors as oc

DEFAULT_BG, DEFAULT_FG = "#EEEDF7", "#4F46A5"


class FakeJob:
    num_dml_affected_rows = 1

    def result(self):
        return []


class FakeClient:
    def __init__(self):
        self.queries = []

    def query(self, sql, job_config=None):
        self.queries.append((sql, {p.name: p.value for p in (job_config.query_parameters if job_config else [])}))

        return FakeJob()


def patched_service():
    client = FakeClient()
    bq = mock.Mock(client=client)

    return client, mock.patch.object(org_module, "bigquery_service", bq), mock.patch.object(org_module.OrganizationService, "_check_duplicates", lambda *a, **k: None)


class HexFormat(unittest.TestCase):
    def test_validos_y_normalizados_a_mayusculas(self):
        for raw, expected in (("#FFFFFF", "#FFFFFF"), ("#000000", "#000000"), ("#4F46A5", "#4F46A5"), ("#c3002f", "#C3002F"), ("#aBcDeF", "#ABCDEF")):
            self.assertEqual(oc.normalize_hex(raw), expected, raw)

    def test_invalidos_se_rechazan(self):
        for raw in ("red", "rgb(1,2,3)", "#FFF", "FFFFFF", "#GGGGGG", "javascript:alert(1)", "#FFFFFF ", " #FFFFFF", "#FFFFFFF", "#12345", "", None, 123, "#FFFFFF;color:red", "url(x)"):
            self.assertIsNone(oc.normalize_hex(raw), repr(raw))


class DefaultsOnRead(unittest.TestCase):
    def test_null_vacio_ausente_o_invalido_usan_los_predeterminados(self):
        for organization in ({}, {"color_icono_fondo": None, "color_icono_texto": None}, {"color_icono_fondo": "", "color_icono_texto": " "},
                             {"color_icono_fondo": "red", "color_icono_texto": "#FFF"}):
            resolved = oc.with_resolved_colors(organization)

            self.assertEqual(resolved["color_icono_fondo"], DEFAULT_BG, organization)
            self.assertEqual(resolved["color_icono_texto"], DEFAULT_FG, organization)

    def test_valores_personalizados_se_conservan_normalizados(self):
        resolved = oc.with_resolved_colors({"color_icono_fondo": "#c3002f", "color_icono_texto": "#ffffff", "nombre": "X"})

        self.assertEqual((resolved["color_icono_fondo"], resolved["color_icono_texto"], resolved["nombre"]), ("#C3002F", "#FFFFFF", "X"))

    def test_fondo_y_letras_son_independientes(self):
        resolved = oc.with_resolved_colors({"color_icono_fondo": "#1F1F28", "color_icono_texto": None})

        self.assertEqual((resolved["color_icono_fondo"], resolved["color_icono_texto"]), ("#1F1F28", DEFAULT_FG))

    def test_no_muta_lo_que_recibe(self):
        organization = {"color_icono_fondo": "#c3002f"}

        oc.with_resolved_colors(organization)

        self.assertEqual(organization, {"color_icono_fondo": "#c3002f"})


class PayloadValidation(unittest.TestCase):
    def test_ausente_no_se_toca_y_presente_se_normaliza(self):
        self.assertEqual(oc.parse_color_payload({"nombre": "X"}), {})
        self.assertEqual(oc.parse_color_payload({"color_icono_fondo": "#c3002f"}), {"color_icono_fondo": "#C3002F"})
        self.assertEqual(oc.parse_color_payload({"color_icono_fondo": "#c3002f", "color_icono_texto": "#ffffff"}), {"color_icono_fondo": "#C3002F", "color_icono_texto": "#FFFFFF"})

    def test_vacio_o_null_vuelve_al_predeterminado(self):
        self.assertEqual(oc.parse_color_payload({"color_icono_fondo": None, "color_icono_texto": ""}), {"color_icono_fondo": None, "color_icono_texto": None})

    def test_un_valor_invalido_es_400(self):
        for bad in ("red", "rgb(1,2,3)", "#FFF", "FFFFFF", "#GGGGGG", "javascript:alert(1)", 5, ["#FFFFFF"]):
            with self.assertRaises(HTTPException) as caught:
                oc.parse_color_payload({"color_icono_texto": bad})

            self.assertEqual(caught.exception.status_code, 400, repr(bad))


class Persistence(unittest.TestCase):
    def setUp(self):
        legacy_organization_validation(self)

    def test_update_escribe_solo_los_colores_recibidos_y_parametrizados(self):
        client, bq, dup = patched_service()

        with bq, dup:
            org_module.organization_service.update_organization("o1", "Granauto", "GRANAUTO", "p", "d", None, None, colors={"color_icono_fondo": "#C3002F", "color_icono_texto": "#FFFFFF"})

        sql, params = client.queries[0]

        self.assertIn("color_icono_fondo = @color_icono_fondo", sql)
        self.assertIn("color_icono_texto = @color_icono_texto", sql)
        self.assertEqual((params["color_icono_fondo"], params["color_icono_texto"]), ("#C3002F", "#FFFFFF"))
        self.assertNotIn("#C3002F", sql)                                           # el valor nunca va concatenado en el SQL

    def test_update_sin_colores_no_toca_las_columnas_nuevas(self):
        client, bq, dup = patched_service()

        with bq, dup:
            org_module.organization_service.update_organization("o1", "Granauto", "GRANAUTO", "p", "d", None, None)

        sql, params = client.queries[0]

        self.assertNotIn("color_icono", sql)
        self.assertNotIn("color_icono_fondo", params)

    def test_update_con_null_restablece_el_predeterminado(self):
        client, bq, dup = patched_service()

        with bq, dup:
            org_module.organization_service.update_organization("o1", "Granauto", "GRANAUTO", "p", "d", None, None, colors={"color_icono_fondo": None})

        sql, params = client.queries[0]

        self.assertIn("color_icono_fondo = @color_icono_fondo", sql)
        self.assertIsNone(params["color_icono_fondo"])
        self.assertNotIn("color_icono_texto", sql)

    def test_create_guarda_colores_o_null(self):
        client, bq, dup = patched_service()

        with bq, dup:
            org_module.organization_service.create_organization("Nueva", "NUEVA", "p", "d", None, None, colors={"color_icono_fondo": "#C3002F"})
            org_module.organization_service.create_organization("Otra", "OTRA", "p", "d", None, None)

        (sql1, params1), (_, params2) = client.queries

        self.assertIn("color_icono_fondo, color_icono_texto", sql1)
        self.assertEqual((params1["color_icono_fondo"], params1["color_icono_texto"]), ("#C3002F", None))
        self.assertEqual((params2["color_icono_fondo"], params2["color_icono_texto"]), (None, None))


class Visibility(unittest.TestCase):
    def test_los_colores_son_funcionales_y_no_tecnicos(self):
        for field in oc.COLOR_FIELDS:
            self.assertIn(field, vis.ORGANIZATION_FUNCTIONAL)
            self.assertNotIn(field, vis.ORGANIZATION_ADMIN_TECHNICAL)

    def test_viewer_los_recibe_junto_con_el_nombre_y_nada_tecnico(self):
        viewer = {"usuario_id": "v", "is_super_admin": False, "roles": [{"organizacion_id": "A", "rol": "VIEWER"}], "catalog_grants": []}
        organization = vis.serialize_organization(viewer, {"organizacion_id": "A", "nombre": "X", "codigo": "X", "proyecto_bigquery": "p", "color_icono_fondo": "#C3002F", "color_icono_texto": "#FFFFFF"})

        self.assertEqual(organization, {"organizacion_id": "A", "nombre": "X", "color_icono_fondo": "#C3002F", "color_icono_texto": "#FFFFFF"})

    def test_la_edicion_sigue_siendo_solo_super_admin(self):
        import inspect

        from app.routes import organizations as routes

        source = inspect.getsource(routes)

        self.assertRegex(source, r'@router\.put\(\s*"/\{organization_id\}",\s*dependencies=\[Depends\(require_super_admin\)\]')


if __name__ == "__main__":
    unittest.main()

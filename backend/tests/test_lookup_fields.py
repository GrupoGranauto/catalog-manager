import unittest
from unittest import mock

from fastapi import HTTPException

from app.services import calculated_fields, calculated_view
from app.services.catalog_service import CalculatedFieldRejection, catalog_service

LOCAL = [
    {"campo_id": "auto", "nombre_campo": "AUTO", "tipo": "STRING", "orden": 1, "activo": True},
    {"campo_id": "foto", "nombre_campo": "FOTO", "tipo": "IMAGEN", "orden": 2, "activo": True},
]
FORMULA = {"v": 1, "op": "LOOKUP", "args": [{"field": "auto"}], "origen": {"catalogo_id": "gamas", "llave_id": "k", "valor_id": "g"}, "tipo": "STRING"}
ORIGIN_FIELDS = [
    {"campo_id": "k", "nombre_campo": "AUTO", "tipo": "STRING", "activo": True},
    {"campo_id": "g", "nombre_campo": "GAMA", "tipo": "STRING", "activo": True},
]


def catalog(catalog_id, organization="org", **extra):
    return {"catalogo_id": catalog_id, "organizacion_id": organization, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": catalog_id, **extra}


def source(**extra):
    return calculated_view.LookupSource("p.d.gamas", "AUTO", "GAMA", "STRING", extra.get("only_active", False))


class Formula(unittest.TestCase):
    def test_el_tipo_es_el_del_campo_que_se_trae(self):
        compiled = calculated_fields.validate_formula(FORMULA, LOCAL)

        self.assertEqual(compiled.output_type, "STRING")
        self.assertEqual(compiled.dependencies, ("auto",))
        self.assertEqual(compiled.to_dict(), FORMULA)

    def test_no_se_cruza_por_una_imagen_ni_sin_origen(self):
        for bad in ({**FORMULA, "args": [{"field": "foto"}]}, {**FORMULA, "origen": {"catalogo_id": "gamas"}}, {**FORMULA, "tipo": "IMAGEN"}):
            with self.assertRaises(calculated_fields.CalculatedFieldValidationError, msg=bad):
                calculated_fields.validate_formula(bad, LOCAL)


class Deletion(unittest.TestCase):
    def test_no_se_elimina_un_catalogo_del_que_otro_trae_datos(self):
        with mock.patch("app.services.catalog_service.bigquery_service") as service:
            service.client.query.return_value.result.return_value = [{"total": 1}]

            with self.assertRaises(HTTPException) as raised:
                catalog_service._assert_not_looked_up("gamas")

        self.assertEqual(raised.exception.status_code, 409)


class View(unittest.TestCase):
    def plan(self, **kwargs):
        fields = [*LOCAL, {"campo_id": "c", "nombre_campo": "GAMA", "tipo": "STRING", "orden": 3, "activo": True, "calculado": True, "calculo": FORMULA}]

        return calculated_view.build_view_plan("p", "d", "autos", fields, ["registro_id", "AUTO", "FOTO"], {}, **kwargs)

    def test_une_por_coincidencia_y_avisa_si_hay_varias(self):
        sql = self.plan(lookups={"c": source()}).select_sql

        self.assertIn("LEFT JOIN", sql)
        self.assertIn("FROM `p.d.autos` AS `__t`", sql)
        self.assertIn("FROM `p.d.gamas`", sql)
        self.assertIn("'Varias coincidencias'", sql)
        self.assertNotIn("_activo", sql)

    def test_las_bajas_del_origen_no_cuentan(self):
        self.assertIn("`_activo` IS NOT FALSE", self.plan(lookups={"c": source(only_active=True)}).select_sql)

    def test_sin_origen_resuelto_no_hay_vista(self):
        with self.assertRaises(calculated_view.CalculatedViewError):
            self.plan()


class Origin(unittest.TestCase):
    def resolve(self, origin, formula=FORMULA, fields=ORIGIN_FIELDS):
        with mock.patch.object(catalog_service, "get_catalog", return_value=origin), mock.patch.object(catalog_service, "get_catalog_fields", return_value=fields):
            return catalog_service._lookup_source(catalog("autos"), formula)

    def test_el_tipo_sale_del_origen(self):
        value_type, found = self.resolve(catalog("gamas", conserva_bajas=True), {**FORMULA, "tipo": "BOOL"})

        self.assertEqual((value_type, found.table_ref, found.only_active), ("STRING", "p.d.gamas", True))

    def test_solo_otro_catalogo_de_la_misma_organizacion(self):
        for origin in (catalog("gamas", "otra"), catalog("autos")):
            with self.assertRaises(CalculatedFieldRejection, msg=origin):
                self.resolve(origin)

    def test_solo_campos_activos_del_origen(self):
        with self.assertRaises(CalculatedFieldRejection):
            self.resolve(catalog("gamas"), fields=[ORIGIN_FIELDS[0], {**ORIGIN_FIELDS[1], "activo": False}])


if __name__ == "__main__":
    unittest.main()

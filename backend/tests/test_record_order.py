import unittest

from fastapi import HTTPException

from app.services.record_filters import order_clause

FIELDS = [
    {"nombre_campo": "NOMBRE", "tipo": "STRING"},
    {"nombre_campo": "PRECIO", "tipo": "NUMERIC"},
    {"nombre_campo": "FOTO", "tipo": "IMAGEN"},
]


class RecordOrderTests(unittest.TestCase):
    def test_el_texto_ignora_mayusculas_y_acentos(self):
        sql, field = order_clause(FIELDS, "nombre", "asc")

        self.assertEqual(sql, "REGEXP_REPLACE(NORMALIZE(LOWER(`NOMBRE`), NFD), r'\\pM', '') ASC NULLS LAST")
        self.assertEqual(field["nombre_campo"], "NOMBRE")

    def test_los_numeros_se_ordenan_por_su_valor(self):
        self.assertEqual(order_clause(FIELDS, "PRECIO", "desc")[0], "`PRECIO` DESC NULLS LAST")

    def test_solo_columnas_del_catalogo_y_sentidos_validos(self):
        for name, direction in (("OTRA", "asc"), ("NOMBRE; DROP", "asc"), ("FOTO", "asc"), ("NOMBRE", "ASC; --")):
            with self.assertRaises(HTTPException, msg=(name, direction)) as raised:
                order_clause(FIELDS, name, direction)

            self.assertEqual(raised.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()

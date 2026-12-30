"""Opcion "varias filas pueden compartir la misma foto": validacion de los nombres antes de crear nada."""

import unittest
from unittest import mock

from fastapi import HTTPException

from app.services.catalog_import_service import assert_photo_names
import test_field_limits as base


class SharedPhotoNamesTests(unittest.TestCase):
    def test_nombres_repetidos_y_vacios_se_aceptan(self):
        assert_photo_names([["a", "KICKS_2027.png"], ["b", "KICKS_2027.png"], ["c", None], ["d", "  "], ["e"]], 1, "AUTO_IMAGEN")

    def test_un_nombre_no_valido_rechaza_con_la_fila(self):
        with self.assertRaises(HTTPException) as caught:
            assert_photo_names([["KICKS 2027.png"], ["ok.png"], ["sin_extension"]], 0, "AUTO_IMAGEN")

        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("2 fila(s)", caught.exception.detail)
        self.assertIn("fila 2", caught.exception.detail)
        self.assertIn("fila 4", caught.exception.detail)


class CreateWithSharedPhotosTests(unittest.TestCase):
    setUp = base.ImportCreatingACatalog.setUp

    def run_import(self, rows, **extra):
        return base.import_mod.catalog_import_service.import_from_file(
            organization_id="o1", nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=True, campo_nombre_imagen="AUTO_IMAGEN",
            filename="d.csv", content=base.make_csv(["NOMBRE", "AUTO_IMAGEN"], rows), user="u", field_types={}, **extra)

    def test_foto_se_llena_solo_con_la_opcion(self):
        rows = [["Ana", "KICKS.png"], ["Beto", "KICKS.png"], ["Cris", ""]]
        sent = []
        original = self.client.query

        def query(sql, job_config=None):
            if sql.lstrip().startswith("INSERT"):
                sent.append((sql, {p.name: p.value for p in job_config.query_parameters}))

            return original(sql, job_config=job_config)

        self.client.query = query

        self.assertEqual(self.run_import(rows, fotos_compartidas=True)["registros_insertados"], 3)
        sql, params = sent.pop()
        self.assertIn("`FOTO`", sql)
        self.assertEqual([params["r0_f2"], params["r1_f2"], params["r2_f2"]], ["KICKS.png", "KICKS.png", None])

        self.run_import(rows)
        sql, params = sent.pop()
        self.assertNotIn("`FOTO`", sql)
        self.assertNotIn("r0_f2", params)


if __name__ == "__main__":
    unittest.main()

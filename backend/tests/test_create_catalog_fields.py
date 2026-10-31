"""Al crear un catalogo que permite imagenes se crean por defecto el campo que
nombra la imagen y el campo FOTO (tipo IMAGEN). Sin BigQuery: cliente falso."""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import NotFound

    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as mod
    from app.services.catalog_service import catalog_service


class FakeJob:
    def result(self):
        return []


class FakeClient:
    def query(self, sql, job_config=None):
        return FakeJob()

    def get_table(self, table_ref):
        # A-06: crear un catalogo comprueba que el nombre de tabla este libre.
        raise NotFound(table_ref)


class CreateCatalogFields(unittest.TestCase):
    def setUp(self):
        self.fields = []

        def record(**kwargs):
            self.fields.append(kwargs)
            return {"status": "ok"}

        patchers = [
            mock.patch.object(
                catalog_service,
                "get_organization",
                lambda org: {"proyecto_bigquery": "p", "dataset_catalogos": "d"},
            ),
            mock.patch.object(mod.bigquery_service, "client", FakeClient()),
            mock.patch.object(catalog_service, "create_catalog_field", record),
            # La carpeta FTP de imagenes se prueba en test_catalog_image_folders.py; aqui solo importan los campos.
            mock.patch.object(
                mod.catalog_folder_service, "prepare",
                lambda organization, name, rows: SimpleNamespace(reference=f"{name}/", public_url=None, created=False),
            ),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def create(self, **kwargs):
        defaults = dict(
            organization_id="o1",
            nombre="Vendedores",
            descripcion="",
            tabla_bigquery="vendedores",
            carpeta_imagenes="Gerentes",
            user="u",
        )
        defaults.update(kwargs)

        return catalog_service.create_catalog(**defaults)

    def summary(self):
        return [(f["nombre_campo"], f["tipo"], f["orden"]) for f in self.fields]

    def test_con_imagenes_se_crean_el_campo_de_nombre_y_el_campo_foto(self):
        result = self.create(permite_imagenes=True, campo_nombre_imagen="apv_img")

        self.assertEqual(
            self.summary(),
            [("APV_IMG", "STRING", 1), ("FOTO", "IMAGEN", 2)],
        )
        self.assertTrue(result["campo_nombre_imagen_creado"])
        self.assertTrue(result["campo_imagen_creado"])

    def test_el_campo_foto_no_es_obligatorio_y_se_llama_foto(self):
        self.create(permite_imagenes=True, campo_nombre_imagen="APV_IMG")
        foto = self.fields[1]

        self.assertEqual(foto["etiqueta"], "Foto")
        self.assertFalse(foto["obligatorio"])

    def test_con_imagenes_pero_sin_campo_de_nombre_solo_se_crea_foto(self):
        result = self.create(permite_imagenes=True, campo_nombre_imagen=None)

        self.assertEqual(self.summary(), [("FOTO", "IMAGEN", 1)])
        self.assertFalse(result["campo_nombre_imagen_creado"])
        self.assertTrue(result["campo_imagen_creado"])

    def test_si_el_campo_de_nombre_se_llama_foto_el_de_imagen_no_choca(self):
        self.create(permite_imagenes=True, campo_nombre_imagen="foto")

        self.assertEqual(
            self.summary(),
            [("FOTO", "STRING", 1), ("FOTO_IMAGEN", "IMAGEN", 2)],
        )

    def test_sin_imagenes_no_se_crea_ningun_campo(self):
        result = self.create(permite_imagenes=False, campo_nombre_imagen="APV_IMG")

        self.assertEqual(self.fields, [])
        self.assertFalse(result["campo_imagen_creado"])

    def test_la_importacion_desde_archivo_pide_que_no_se_cree_foto(self):
        seen = {}

        class Stop(Exception):
            pass

        def fake_create_catalog(**kwargs):
            seen.update(kwargs)
            raise Stop()

        with mock.patch.object(catalog_service, "create_catalog", fake_create_catalog):
            with self.assertRaises(Stop):
                import_mod.catalog_import_service.import_from_file(
                    organization_id="o1",
                    nombre="N",
                    descripcion="",
                    tabla_bigquery="t",
                    permite_imagenes=True,
                    campo_nombre_imagen="APV_IMG",
                    filename="d.csv",
                    content="ID,NOMBRE\n1,Ana\n".encode(),
                    user="u",
                )

        self.assertIs(seen["create_image_field"], False)


if __name__ == "__main__":
    unittest.main()

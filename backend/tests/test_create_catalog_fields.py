"""Al crear un catalogo que permite imagenes se crean por defecto el campo que
nombra la imagen y el campo FOTO (tipo IMAGEN). Sin BigQuery: cliente falso."""

import identity_script
import os
import unittest
from types import SimpleNamespace
from unittest import mock
from dataset_stub import legacy_dataset_resolution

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
    def __init__(self):
        self.calls = []

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        self.calls.append((" ".join(sql.split()), {p.name: p.value for p in (job_config.query_parameters if job_config else [])}))

        return FakeJob()

    def get_table(self, table_ref):
        # A-06: crear un catalogo comprueba que el nombre de tabla este libre.
        raise NotFound(table_ref)


class CreateCatalogFields(unittest.TestCase):
    def setUp(self):
        legacy_dataset_resolution(self)
        self.fields = []
        self.client = FakeClient()

        def record(**kwargs):
            self.fields.append(kwargs)
            return {"status": "ok"}

        patchers = [
            mock.patch.object(
                catalog_service,
                "get_organization",
                lambda org: {"proyecto_bigquery": "p", "dataset_catalogos": "d"},
            ),
            mock.patch.object(mod.bigquery_service, "client", self.client),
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

    def test_la_fila_de_control_nace_con_el_catalogo_y_antes_de_su_fila_principal(self):
        result = self.create(permite_imagenes=False)
        heads = [sql.split(" (")[0] for sql, _ in self.client.calls if sql.startswith("INSERT INTO")]

        self.assertEqual(len(heads), 2)
        self.assertTrue(heads[0].endswith(".catalog_field_structure_control`"), "primero la fila de control (nunca perezosa en la primera alta de campos)")
        self.assertTrue(heads[1].endswith(".catalogos`"))

        control_sql, control_params = next(call for call in self.client.calls if call[0].startswith("INSERT INTO") and "catalog_field_structure_control" in call[0])

        self.assertIn("VALUES (@catalogo_id, 0, CURRENT_TIMESTAMP())", control_sql)
        self.assertEqual(control_params["catalogo_id"], result["catalogo_id"])

    def test_los_altas_internos_de_un_catalogo_recien_creado_se_marcan_fresh(self):
        self.create(permite_imagenes=True, campo_nombre_imagen="APV_IMG")

        self.assertEqual(len(self.fields), 2)
        self.assertTrue(all(field["fresh_catalog"] is True for field in self.fields), "su id aun no es conocido por nadie mas: sin escritor concurrente")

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

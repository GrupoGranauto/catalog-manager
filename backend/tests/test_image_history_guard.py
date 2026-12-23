"""Imagenes en catalogos historicos: sin permiso de historial no se consulta una version sustituida, y no se sube ninguna foto.

    python -m unittest discover -s tests -p "test_image_history_guard.py" -v
"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_infrastructure_visibility import EDITOR, VIEWER

from app.routes import images
from app.services import catalog_vigencia

CATALOG = {"catalogo_id": "c1", "organizacion_id": "org", "ruta_imagenes": None, "modo_vigencia": "historico", "campo_nombre_imagen": "NOMBRE"}


def context(role):
    return SimpleNamespace(catalog=CATALOG, role=role)


def service():
    return mock.Mock(
        get_organization=lambda organization_id: {"organizacion_id": organization_id, "ruta_ftp_base": None},
        get_catalog_fields=lambda catalog_id: [{"campo_id": "f1", "nombre_campo": "FOTO", "tipo": "IMAGEN"}],
        get_record=lambda **kwargs: {"registro_id": "r1", "FOTO": "ana.png"},
    )


class HistoryImageGuard(unittest.TestCase):
    def exists(self, role, superseded):
        with mock.patch.object(images, "authorize_catalog", return_value=context(role)), mock.patch.object(images, "catalog_service", service()), \
                mock.patch.object(images, "names_for", return_value=SimpleNamespace(inn=lambda name: name)), \
                mock.patch.object(images.temporal_service, "is_superseded", return_value=superseded):
            return images.check_record_image_exists("c1", "r1", "FOTO", VIEWER)

    def test_una_version_sustituida_no_revela_su_archivo_sin_permiso_de_historial(self):
        for role in ("VIEWER", "EDITOR"):
            with self.assertRaises(HTTPException) as caught:
                self.exists(role, superseded=True)

            self.assertEqual(caught.exception.status_code, 404)
            self.assertNotIn("ana.png", str(caught.exception.detail))

    def test_con_permiso_de_historial_o_version_vigente_se_responde_como_siempre(self):
        for role, superseded in (("ADMIN", True), ("VIEWER", False)):
            with self.assertRaises(HTTPException) as caught:          # llega a la comprobacion de almacenamiento (sin configurar en este doble)
                self.exists(role, superseded)

            self.assertEqual(caught.exception.status_code, 400)

    def test_no_se_sube_una_foto_en_un_historico(self):
        with mock.patch.object(images, "authorize_catalog", return_value=context("EDITOR")), mock.patch.object(images, "catalog_service", service()):
            with self.assertRaises(catalog_vigencia.TemporalRejection):
                asyncio.run(images.upload_record_image("c1", "r1", None, "FOTO", SimpleNamespace(filename="a.png"), EDITOR))



if __name__ == "__main__":
    unittest.main()

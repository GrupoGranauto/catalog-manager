"""D6: leer la foto guardada de UN registro (GET /images/catalogs/{id}/records/{id}). El FTPS y BigQuery son dobles."""

import io
import unittest
from ftplib import error_perm
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from app.routes import images as routes
from app.services.ftp_service import ImageTooLargeToRead, ftp_service, retrieve

ORG = {"organizacion_id": "orgA", "ruta_ftp_base": "/public_html/Fotos/Mena/"}
CATALOG = {"catalogo_id": "c1", "organizacion_id": "orgA", "ruta_imagenes": "APV/", "modo_vigencia": "actual"}
FIELDS = [{"nombre_campo": "FOTO", "tipo": "IMAGEN"}, {"nombre_campo": "NOMBRE", "tipo": "STRING"}]


def image(fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(out, fmt)

    return out.getvalue()


def user(role, org="orgA"):
    return {"usuario_id": "u", "is_super_admin": False, "roles": [{"organizacion_id": org, "rol": role}],
            "catalog_grants": [{"organizacion_id": org, "catalogo_id": "c1"}]}


class Ftp:
    def __init__(self, files):
        self.files, self.calls = files, []

    def cwd(self, path):
        self.calls.append(("cwd", path))

    def retrbinary(self, command, callback):
        self.calls.append(command)
        name = command.split(" ", 1)[1]

        if name not in self.files:
            raise error_perm("550 No such file")

        for start in range(0, len(self.files[name]), 8):
            callback(self.files[name][start:start + 8])

    def quit(self):
        self.calls.append("quit")


class ReadPhoto(unittest.TestCase):
    def read(self, files=None, record=None, role="VIEWER", catalog=CATALOG, field="FOTO", connect=None, org=ORG):
        self.ftp = Ftp(files if files is not None else {"ana.png": image()})
        service = mock.Mock(
            get_organization=lambda _: org, get_catalog_fields=lambda _: FIELDS, get_catalog=lambda _: catalog,
            get_catalog_organization_id=lambda _: catalog["organizacion_id"],
            get_record=lambda **_: {"FOTO": "ana.png"} if record is None else record,
        )

        with mock.patch.object(routes, "catalog_service", service), mock.patch("app.services.catalog_service.catalog_service.get_catalog", lambda _: catalog), \
                mock.patch("app.services.catalog_service.catalog_service.get_catalog_organization_id", lambda _: catalog["organizacion_id"]), \
                mock.patch.object(routes, "names_for", lambda *_: mock.Mock(inn=lambda name: name)), \
                mock.patch.object(type(ftp_service), "connect", connect or (lambda _self: self.ftp)):
            return routes.read_record_image("c1", "r1", field, current_user=user(role))

    def rejected(self, status, **kw):
        with self.assertRaises(HTTPException) as ctx:
            self.read(**kw)

        self.assertEqual(ctx.exception.status_code, status)

        return str(ctx.exception.detail)

    def test_todos_los_roles_de_lectura_reciben_la_imagen_sin_nombre_ni_ruta(self):
        for role in ("VIEWER", "EDITOR", "ADMIN"):
            response = self.read(role=role)
            self.assertEqual((response.status_code, response.media_type, response.body), (200, "image/png", image()))
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertNotIn("ana", str(dict(response.headers)))
            self.assertNotIn("Fotos", str(dict(response.headers)))

    def test_el_tipo_sale_del_contenido(self):
        self.assertEqual(self.read(files={"ana.png": image("JPEG")}).media_type, "image/jpeg")
        self.assertEqual(self.read(files={"ana.png": image("WEBP")}).media_type, "image/webp")

    def test_otra_organizacion_se_deniega_sin_tocar_el_almacenamiento(self):
        connect = mock.Mock()
        with mock.patch("app.services.catalog_service.catalog_service.get_catalog", lambda _: CATALOG), \
                mock.patch("app.services.catalog_service.catalog_service.get_catalog_organization_id", lambda _: "orgA"), \
                mock.patch.object(type(ftp_service), "connect", connect):
            with self.assertRaises(HTTPException) as ctx:
                routes.read_record_image("c1", "r1", "FOTO", current_user=user("ADMIN", org="orgB"))

        self.assertIn(ctx.exception.status_code, (403, 404))
        connect.assert_not_called()

    def test_sin_foto_faltante_o_que_no_es_imagen_responde_404(self):
        for kw in ({"record": {"FOTO": None}}, {"files": {}}, {"files": {"ana.png": b"<?php echo 1;"}}, {"files": {"ana.png": b""}}, {"record": {"FOTO": "../../x.png"}},
                   {"catalog": {**CATALOG, "modo_vigencia": "historico"}}, {"org": {**ORG, "ruta_ftp_base": None}, "catalog": {**CATALOG, "ruta_imagenes": None}}):
            self.assertEqual(self.rejected(404, **kw), routes.MSG_PHOTO_MISSING)

    def test_un_campo_que_no_es_imagen_se_rechaza(self):
        self.rejected(400, field="NOMBRE")

    def test_un_fallo_del_almacenamiento_responde_503_sin_detalles(self):
        def down(_self):
            raise OSError("530 host secreto /public_html/Fotos")

        with self.assertLogs("app.routes.images", "ERROR"):
            detail = self.rejected(503, connect=down)

        self.assertEqual(detail, routes.MSG_PHOTO_UNAVAILABLE)

    def test_la_lectura_esta_acotada_y_cierra_la_conexion(self):
        with mock.patch.object(routes, "MAX_STORED_IMAGE_BYTES", 10):
            self.rejected(404)

        self.assertEqual(self.ftp.calls[-1], "quit")

        with self.assertRaises(ImageTooLargeToRead):
            retrieve(Ftp({"a.png": b"x" * 11}), "a.png", 10)


if __name__ == "__main__":
    unittest.main()

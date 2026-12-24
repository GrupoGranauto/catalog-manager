"""PERF-4: limite general del cuerpo y vaciado del cache de metadatos solo cuando cambian metadatos.

* Cualquier escritura sin limite propio se corta en 1 MB durante la recepcion, aun sin token.
* Las rutas con limite propio (imagenes, logo, fotografia de perfil, importaciones) conservan el suyo.
* Contar una apertura o fijar/quitar un favorito no vacia el cache de metadatos; el resto de las escrituras si.

Sin red: BigQuery se sustituye al importar la app.

    python -m unittest discover -s tests -v
"""

import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.main import DEFAULT_MAX_REQUEST_SIZE, app, writes_metadata
    from app.utils.cache import metadata_cache

from test_image_security import big_stream, call_asgi

ORG = "org-1"
TOO_LARGE = "La petición supera el tamaño permitido".encode("utf-8")
JSON = ("content-type", "application/json")


class DefaultBodyLimit(unittest.TestCase):
    def test_una_escritura_sin_limite_propio_se_rechaza_antes_de_leer_el_cuerpo(self):
        for method, path in (
            ("PUT", "/access/users/u1/roles"),
            ("POST", "/catalogs/c1/records"),
            ("PUT", "/catalogs/c1/records/r1"),
            ("DELETE", "/catalogs/c1/records/r1"),
            ("PATCH", "/cualquier/ruta"),
        ):
            status, _, body, state = call_asgi(
                app, path, method=method, headers=[JSON, ("content-length", str(50 * 1024 * 1024))],
                chunks=big_stream(50 * 1024 * 1024))

            self.assertEqual(status, 413, path)
            self.assertIn(TOO_LARGE, body, path)
            self.assertEqual(state["bytes"], 0, path)

    def test_sin_content_length_se_corta_durante_la_lectura(self):
        total = 40 * 1024 * 1024
        status, _, _, state = call_asgi(app, "/catalogs/c1/records", headers=[JSON], chunks=big_stream(total))

        self.assertEqual(status, 413)
        self.assertLess(state["bytes"], 2 * DEFAULT_MAX_REQUEST_SIZE)

    def test_una_escritura_normal_sigue_hasta_la_autenticacion(self):
        status, _, _, _ = call_asgi(
            app, "/catalogs/c1/records", headers=[JSON, ("content-length", "2048")], chunks=[b"{" + b" " * 2046 + b"}"])

        self.assertEqual(status, 401)

    def test_las_lecturas_no_tienen_limite_de_cuerpo(self):
        status, _, _, _ = call_asgi(app, "/auth/me", method="GET", headers=[("content-length", str(50 * 1024 * 1024))])

        self.assertNotEqual(status, 413)

    def test_las_rutas_con_limite_propio_conservan_su_limite(self):
        # 1.5 MB: mayor que el limite general, dentro del propio. Sin token termina en 401, no en 413.
        size = 1_500_000
        for method, path in (
            ("PUT", "/me/photo"),
            ("POST", "/access/users"),
            ("PUT", "/access/users/u1"),
            ("POST", "/images/catalogs/c1/records/r1"),
            ("PUT", f"/organizations/{ORG}/logo"),
            ("POST", "/catalogs/c1/import-records"),
        ):
            status, _, body, _ = call_asgi(
                app, path, method=method, headers=[JSON, ("content-length", str(size))], chunks=[b" " * size])

            self.assertNotEqual(status, 413, path)
            self.assertNotIn(TOO_LARGE, body, path)

    def test_la_edicion_de_un_usuario_con_fotografia_tiene_limite(self):
        status, _, body, _ = call_asgi(
            app, "/access/users/u1", method="PUT", headers=[JSON, ("content-length", str(3 * 1024 * 1024))])

        self.assertEqual(status, 413)
        self.assertIn(TOO_LARGE, body)

    def test_el_413_general_lleva_cabeceras_cors(self):
        _, headers, _, _ = call_asgi(
            app, "/catalogs/c1/records", headers=[JSON, ("content-length", str(50 * 1024 * 1024))],
            origin="http://localhost:3000")

        self.assertEqual(headers.get(b"access-control-allow-origin"), b"http://localhost:3000")


class MetadataCacheInvalidation(unittest.TestCase):
    def test_las_preferencias_propias_no_vacian_el_cache(self):
        for method, path in (
            ("POST", f"/organizations/{ORG}/catalogs/c1/usage"),
            ("POST", f"/organizations/{ORG}/favorites/c1"),
            ("DELETE", f"/organizations/{ORG}/favorites/c1"),
            ("POST", f"/organizations/{ORG}/favorites/c1/"),
        ):
            self.assertFalse(writes_metadata(method, path), path)

    def test_el_resto_de_las_escrituras_si_vacian_el_cache(self):
        for method, path in (
            ("POST", f"/organizations/{ORG}/catalogs"),
            ("PUT", f"/organizations/{ORG}"),
            ("POST", "/catalogs/c1/records"),
            ("DELETE", "/catalogs/c1"),
            ("PUT", f"/organizations/{ORG}/catalogs/c1/usage"),
            ("POST", f"/organizations/{ORG}/catalogs/c1/usage/extra"),
            ("PUT", f"/organizations/{ORG}/favorites/c1"),
        ):
            self.assertTrue(writes_metadata(method, path), path)

    def test_las_lecturas_no_vacian_el_cache(self):
        for method in ("GET", "HEAD", "OPTIONS"):
            self.assertFalse(writes_metadata(method, "/catalogs"))

    def test_en_la_app_contar_una_apertura_conserva_el_cache(self):
        metadata_cache.set(("prueba", "perf3"), True)
        self.addCleanup(metadata_cache.clear)

        status, _, _, _ = call_asgi(app, f"/organizations/{ORG}/catalogs/c1/usage", headers=[("content-length", "0")])

        self.assertEqual(status, 401)
        self.assertTrue(metadata_cache.get(("prueba", "perf3"))[0])

    def test_en_la_app_otra_escritura_vacia_el_cache(self):
        metadata_cache.set(("prueba", "perf3"), True)
        self.addCleanup(metadata_cache.clear)

        call_asgi(app, "/catalogs/c1/records", headers=[("content-length", "0")])

        self.assertFalse(metadata_cache.get(("prueba", "perf3"))[0])


if __name__ == "__main__":
    unittest.main()

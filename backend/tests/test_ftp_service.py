"""Conexion al FTP: FTPS con validacion explicita; el modo plano solo para un FTP local de desarrollo (A-35). No abre conexiones reales: se sustituyen las clases de ftplib."""

import os
import ssl
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import ftp_service as mod


class Recorder:
    """Registra el orden de las llamadas de una conexion."""

    def __init__(self, calls, label, context=None):
        self.calls = calls
        self.label = label
        self.context = context

    def connect(self, host=None, port=None, timeout=None):
        self.calls.append((self.label, "connect", host, port, timeout))

    def auth(self):
        self.calls.append((self.label, "auth"))

    def login(self, user=None, passwd=None):
        self.calls.append((self.label, "login", user))

    def prot_p(self):
        self.calls.append((self.label, "prot_p"))

    def cwd(self, path):
        self.calls.append((self.label, "cwd", path))

    def nlst(self):
        return ["a.png", "b.png"]

    def storbinary(self, cmd, stream):
        self.calls.append((self.label, "storbinary", cmd, stream.read()))

    def quit(self):
        self.calls.append((self.label, "quit"))


class FtpConnection(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.contexts = []

        def make_tls(context=None):
            self.contexts.append(context)
            return Recorder(self.calls, "tls", context)

        patchers = [
            mock.patch.object(mod, "FTP_TLS", make_tls),
            mock.patch.object(mod, "FTP", lambda: Recorder(self.calls, "plain")),
            mock.patch.object(mod.settings, "ftp_host", "svgs.example.com"),
            mock.patch.object(mod.settings, "ftp_port", 21),
            mock.patch.object(mod.settings, "ftp_user", "u"),
            mock.patch.object(mod.settings, "ftp_password", "p"),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def set_mode(self, mode):
        p = mock.patch.object(mod.settings, "ftp_security", mode)
        p.start()
        self.addCleanup(p.stop)

    def test_por_defecto_es_tls(self):
        from app.config import Settings

        self.assertEqual(Settings.model_fields["ftp_security"].default, "tls")

    def test_tls_autentica_cifra_y_protege_el_canal_de_datos_en_ese_orden(self):
        self.set_mode("tls")
        mod.ftp_service.connect()

        steps = [c[1] for c in self.calls]
        self.assertEqual(steps, ["connect", "auth", "login", "prot_p"])
        self.assertTrue(all(c[0] == "tls" for c in self.calls))
        self.assertEqual(self.calls[0][2:], ("svgs.example.com", 21, 20))

    def test_tls_valida_certificado_y_nombre_del_servidor(self):
        self.set_mode("tls")
        mod.ftp_service.connect()

        context = self.contexts[0]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_modo_plain_no_usa_tls(self):
        # A-35: el FTP sin cifrar solo existe para un FTP local/falso fuera de produccion.
        self.set_mode("plain")
        host = mock.patch.object(mod.settings, "ftp_host", "localhost")
        host.start()
        self.addCleanup(host.stop)
        mod.ftp_service.connect()

        self.assertEqual([c[1] for c in self.calls], ["connect", "login"])
        self.assertTrue(all(c[0] == "plain" for c in self.calls))
        self.assertEqual(self.contexts, [])

    def test_el_modo_no_distingue_mayusculas_ni_espacios(self):
        self.set_mode("  TLS ")
        mod.ftp_service.connect()
        self.assertIn(("tls", "prot_p"), self.calls)

    def test_modo_invalido_se_rechaza_sin_conectar(self):
        self.set_mode("ftps-raro")

        with self.assertRaises(ValueError):
            mod.ftp_service.connect()

        self.assertEqual(self.calls, [])

    def test_subir_una_imagen_usa_la_conexion_segura_y_cierra(self):
        self.set_mode("tls")

        # Las operaciones exigen una carpeta validada (A-01): ya no aceptan texto crudo.
        folder = mod.ftp_service.resolve_folder("/public_html/Fotos/Mena/APV/")

        mod.ftp_service.upload_image(folder, "ana.png", b"datos")

        steps = [c[1] for c in self.calls]
        self.assertEqual(
            steps,
            ["connect", "auth", "login", "prot_p", "cwd", "storbinary", "quit"],
        )
        self.assertEqual(self.calls[-3], ("tls", "cwd", "/public_html/Fotos/Mena/APV/"))
        self.assertEqual(self.calls[-2][2:], ("STOR ana.png", b"datos"))

    def test_las_demas_operaciones_tambien_pasan_por_connect(self):
        self.set_mode("tls")

        folder = mod.ftp_service.resolve_folder("/public_html/Fotos/Mena/APV/")

        self.assertTrue(mod.ftp_service.file_exists(folder, "a.png"))
        self.assertEqual(mod.ftp_service.list_directory(folder), ["a.png", "b.png"])
        self.assertEqual(
            [c[1] for c in self.calls].count("prot_p"), 2,
            "cada operacion abre su propia conexion cifrada",
        )


if __name__ == "__main__":
    unittest.main()

"""F17: scripts/validate_ftps_synthetic.py. Sin --apply no conecta; con --apply se ejercita SOLO contra el FTPS local de pruebas.

    python -m unittest discover -s tests -p "test_validate_ftps_script.py" -v
"""

import contextlib
import ftplib
import importlib.util
import io
import socket
import unittest
from pathlib import Path
from unittest import mock

import local_ftps
import test_ftps_transport as certificates
from image_operations_world import Disk

from app.config import settings
from app.services import ftp_service as ftp_module

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "validate_ftps_synthetic.py"
FOLDER = "/public_html/Fotos/qaF17/"


def delete(session, argument):
    """DELE, que el servidor local de pruebas no trae."""

    if session.disk.files.pop(session.path(argument), None) is None:
        return session.reply("550 no existe")

    session.reply("250 borrado")


def load():
    spec = importlib.util.spec_from_file_location("validate_ftps_synthetic", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def run(*arguments):
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        code = load().main(list(arguments))

    return code, output.getvalue()


class WithoutApply(unittest.TestCase):
    def test_sin_apply_no_conecta(self):
        forbidden = mock.Mock(side_effect=AssertionError("no debe conectar"))

        with mock.patch.object(socket.socket, "connect", forbidden), mock.patch.object(socket, "create_connection", forbidden), \
                mock.patch.object(ftplib.FTP, "connect", forbidden), mock.patch.object(ftp_module.FTPService, "connect", forbidden):
            code, output = run("--folder", FOLDER)

        self.assertEqual(code, 0)
        self.assertIn("PLAN (sin conexion)", output)
        forbidden.assert_not_called()

    def test_rechaza_carpetas_que_no_son_sinteticas(self):
        for folder in ("/public_html/Fotos/OrgA/", "/public_html/Fotos/", "/public_html/Fotos/qa/../OrgA/", "/public_html/Fotos/qa1/sub/", "/otra/qa1/"):
            with self.subTest(folder=folder), self.assertRaises(SystemExit):
                run("--folder", folder, "--apply")


class AgainstLocalFtps(unittest.TestCase):
    def setUp(self):
        self.disk = Disk()
        self.disk.folders.add(FOLDER)
        self.server = local_ftps.Server(self.disk)
        self.addCleanup(self.server.close)
        real_context = ftp_module.tls_context
        port = self.server.port

        def context():
            trusted = real_context()
            trusted.load_verify_locations(cadata=certificates.pem(certificates.CA_CERT).decode())

            return trusted

        def connect(client, host="", port_=0, timeout=-999, source_address=None):
            self.assertEqual(client_host := "localhost", host or client_host)
            client.host, client.timeout = "localhost", 1
            client.sock = socket.create_connection(("127.0.0.1", port), timeout=1)
            client.af = client.sock.family
            client.file = client.sock.makefile("r", encoding=client.encoding)
            client.welcome = client.getresp()

            return client.welcome

        for patcher in (
            mock.patch.object(local_ftps._Session, "do_dele", delete, create=True),
            mock.patch.object(ftp_module, "tls_context", context),
            mock.patch.object(ftplib.FTP, "connect", lambda client, host="", port=0, timeout=-999, source_address=None: connect(client, host)),
            mock.patch.object(settings, "ftp_host", "localhost"),
            mock.patch.object(settings, "ftp_security", "tls"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        # El script envuelve ftp_service.connect para contar: se restaura al terminar cada caso.
        self.addCleanup(ftp_module.ftp_service.__dict__.pop, "connect", None)

    def files(self):
        return [path for path in self.disk.files if path.startswith(FOLDER)]

    def test_los_ocho_casos_pasan_y_no_dejan_residuos(self):
        code, output = run("--folder", FOLDER, "--apply")

        self.assertEqual(code, 0, output)
        self.assertEqual(output.count(" OK"), 8, output)
        self.assertEqual(self.files(), [])
        self.assertNotIn("localhost", output)

    def test_credenciales_pedidas_fuerzan_tls_y_no_se_imprimen(self):
        for name in ("ftp_user", "ftp_password", "ftp_port"):
            patcher = mock.patch.object(settings, name, getattr(settings, name))
            patcher.start()
            self.addCleanup(patcher.stop)

        settings.ftp_security = "plain"

        with mock.patch("builtins.input", side_effect=["localhost", "usuario-secreto"]), mock.patch("getpass.getpass", return_value="clave-secreta"):
            code, output = run("--folder", FOLDER, "--apply", "--ask-credentials")

        self.assertEqual(code, 0, output)
        self.assertEqual(settings.ftp_security, "tls")
        self.assertEqual((settings.ftp_user, settings.ftp_password), ("usuario-secreto", "clave-secreta"))
        self.assertNotIn("secret", output)

    def test_sin_datos_no_conecta_y_un_fallo_de_conexion_no_revela_el_servidor(self):
        for name in ("ftp_user", "ftp_password", "ftp_port"):
            patcher = mock.patch.object(settings, name, getattr(settings, name))
            patcher.start()
            self.addCleanup(patcher.stop)

        with mock.patch("builtins.input", side_effect=["", ""]), mock.patch("getpass.getpass", return_value=""), self.assertRaises(SystemExit):
            run("--folder", FOLDER, "--apply", "--ask-credentials")

        with mock.patch("builtins.input", side_effect=["servidor-oculto.test", "u"]), mock.patch("getpass.getpass", return_value="c"):
            code, output = run("--folder", FOLDER, "--apply", "--ask-credentials")

        self.assertEqual(code, 1, output)
        self.assertIn("FALLA al conectar", output)
        self.assertNotIn("servidor-oculto", output)

    def test_carpeta_con_archivos_no_ejecuta_nada(self):
        self.disk.files[FOLDER + "ajeno.jpg"] = b"x"
        code, output = run("--folder", FOLDER, "--apply")

        self.assertEqual(code, 2, output)
        self.assertEqual(self.files(), [FOLDER + "ajeno.jpg"])

    def test_un_fallo_detiene_y_limpia(self):
        for command in ("RNFR", "RETR", "MKD"):
            with self.subTest(command=command):
                ftp_module.ftp_service.__dict__.pop("connect", None)
                self.disk.files.clear()
                self.server.drop = (command, False)
                code, output = run("--folder", FOLDER, "--apply")

                self.assertEqual(code, 1, output)
                self.assertIn("FALLA", output)
                self.assertIn("no ejecutado" if command != "MKD" else "papelera", output)
                self.assertRegex(output, r"limpieza\s+OK")
                self.assertEqual(self.files(), [])


if __name__ == "__main__":
    unittest.main()

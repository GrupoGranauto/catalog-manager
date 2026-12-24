"""Tareas de operacion de la imagen de la API. Sin red: FTPS en memoria y servicio simulado."""

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.maintenance import check_private_photos as check
from app.maintenance import purge_photos
from app.services.private_photo_storage import PrivatePhotoStorage


class CheckPrivatePhotosTests(unittest.TestCase):
    def run_check(self, ftp, **kwargs):
        lines = []
        ok = check.run_check(PrivatePhotoStorage(ftp), out=lines.append, **kwargs)

        return ok, lines

    def test_ciclo_completo_sin_dejar_archivos(self):
        ftp = check.MemoryFtp()
        ok, lines = self.run_check(ftp)

        self.assertTrue(ok, lines)
        self.assertEqual(ftp.files, {})
        self.assertTrue(all(line.startswith("PASS ") for line in lines), lines)

    def test_si_el_archivo_se_sirve_por_https_falla(self):
        ok, _ = self.run_check(check.MemoryFtp(), public_url="https://ejemplo.test", status=lambda url: 200)

        self.assertFalse(ok)

    def test_un_fallo_de_almacenamiento_se_reporta_y_no_se_oculta(self):
        ftp = check.MemoryFtp()
        ftp.storbinary = mock.Mock(side_effect=OSError("detalle interno"))
        ok, lines = self.run_check(ftp)

        self.assertFalse(ok)
        self.assertNotIn("detalle interno", " ".join(lines))

    def test_cleanup_borra_solo_los_restos_de_qa(self):
        ftp = check.MemoryFtp()
        ftp.files = {"/home/qa/FotosPrivadas/_qa/Usuarios/qa-check/a.png": b"a", "/home/qa/FotosPrivadas/Org/Usuarios/u1/b.png": b"b"}

        self.assertEqual(check.cleanup(PrivatePhotoStorage(ftp), out=lambda line: None), 1)
        self.assertEqual(list(ftp.files), ["/home/qa/FotosPrivadas/Org/Usuarios/u1/b.png"])

    def test_sin_modo_no_hace_nada(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            check.main([])


class PurgePhotosTests(unittest.TestCase):
    def test_sin_apply_solo_cuenta(self):
        service = mock.Mock()
        service.purge_expired.return_value = {"vencidas": 2, "eliminadas": 0}
        lines = []

        purge_photos.main([], service=service, out=lines.append)

        service.purge_expired.assert_called_once_with(False)
        self.assertIn("dry-run", lines[0])


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)

    with mock.patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
        spec.loader.exec_module(module)

    return module


class OperationScriptTests(unittest.TestCase):
    """OPS-01: dry-run por omision y entorno explicito para escribir."""

    def test_purga_con_apply_exige_entorno(self):
        shim, runner = load_script("purge_expired_photos"), mock.Mock()

        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            shim.cli(["purge", "--apply"], runner)

        runner.assert_not_called()

    def test_purga_en_simulacion_o_con_produccion_declarada(self):
        shim, runner = load_script("purge_expired_photos"), mock.Mock()

        with redirect_stdout(io.StringIO()):
            bind = mock.Mock()
            shim.cli(["purge"], runner, bind)
            bind.assert_not_called()
            shim.cli(["purge", "--apply", "--environment", "production"], runner, bind)

        bind.assert_called_once_with()
        self.assertEqual(runner.call_count, 2)

    def test_purga_no_borra_con_otra_configuracion(self):
        shim, runner = load_script("purge_expired_photos"), mock.Mock()

        with mock.patch.object(sys, "path", [str(SCRIPTS), *sys.path]), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
            shim.cli(["purge", "--apply", "--environment", "production"], runner)

        self.assertIn("no es la de production", str(caught.exception))
        runner.assert_not_called()

    def test_purga_de_produccion_usa_la_cuenta_comprobada(self):
        from app.services import gcp_credentials

        shim = load_script("purge_expired_photos")
        production = mock.Mock(is_production=True, google_cloud_project="base-maestra-gn", catalog_manager_dataset="catalog_manager")
        token = mock.Mock(return_value="token-sintetico")

        with mock.patch.object(gcp_credentials, "load_credentials"), mock.patch("app.config.settings", production), \
                mock.patch.dict(sys.modules, {"migrate_image_cleanup_table": mock.Mock(token=token)}):
            shim.bind_production()

            self.assertEqual(gcp_credentials.load_credentials(()).token, "token-sintetico")

        token.assert_called_once_with()

    def test_migracion_de_operaciones_de_imagen(self):
        migration, out = load_script("migrate_image_operations_table"), io.StringIO()

        with mock.patch.object(sys, "argv", ["migrate"]), redirect_stdout(out):
            migration.main()

        self.assertIn("Dry-run", out.getvalue())

        with mock.patch.object(sys, "argv", ["migrate", "--apply"]), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            migration.main()


class AuthQaServerTests(unittest.TestCase):
    """El servidor local de QA de autenticacion solo arranca en development contra el Firebase de QA, y respeta el tope de jobs."""

    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "scripts" / "qa-harness" / "auth_qa_server.py"
        spec = importlib.util.spec_from_file_location("auth_qa_server", path)
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)

    def test_rechaza_produccion_y_el_firebase_compartido(self):
        make = lambda environment, project: SimpleNamespace(environment=environment, firebase_project=project, firebase_project_id=project)

        self.assertIn("development", self.server.refusal(make("production", "catalog-manager-qa")))
        self.assertIn("QA", self.server.refusal(make("development", "base-maestra-gn")))
        self.assertIsNone(self.server.refusal(make("development", "catalog-manager-qa-x1")))

    def test_el_tope_de_jobs_detiene_y_el_dry_run_no_cuenta(self):
        class Client:
            def query(self, sql, job_config=None):
                return sql

        used = self.server.cap_jobs(Client, 2, out=lambda line: None)
        client = Client()
        client.query("a", job_config=SimpleNamespace(dry_run=True))
        client.query("b")
        client.query("c")

        with self.assertRaises(RuntimeError):
            client.query("d")

        self.assertEqual(used, [2])

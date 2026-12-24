import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("load_read_probe", Path(__file__).resolve().parents[2] / "scripts" / "load_read_probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class Guards(unittest.TestCase):
    def test_produccion_se_rechaza_aunque_se_autorice_el_host(self):
        for host in probe.PRODUCTION_HOSTS:
            with self.subTest(host=host), self.assertRaises(SystemExit):
                probe.guard_url(f"https://{host}/health", allow_host=host)

    def test_un_host_no_local_exige_repetirlo(self):
        with self.assertRaises(SystemExit):
            probe.guard_url("https://dev.example.test/health")

        self.assertTrue(probe.guard_url("https://dev.example.test/health", allow_host="dev.example.test"))
        self.assertTrue(probe.guard_url("http://127.0.0.1:8000/health"))

    def test_limites_de_volumen(self):
        for argv in (["--requests", "2001"], ["--concurrency", "33"], ["--requests", "0"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                probe.main(["--url", "http://127.0.0.1/", *argv], fetcher=lambda *_: (200, 1.0))


class Summary(unittest.TestCase):
    def test_percentiles_errores_y_umbral(self):
        results = [(200, float(ms)) for ms in range(1, 101)]

        self.assertEqual(probe.summarize(results, 95)["p95_ms"], 95)
        self.assertTrue(probe.summarize(results, 95)["ok"])
        self.assertFalse(probe.summarize(results, 94)["ok"])
        self.assertFalse(probe.summarize(results + [(500, 1.0)])["ok"])

    def test_el_resultado_define_el_codigo_de_salida(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main(["--url", "http://localhost/", "--requests", "4"], fetcher=lambda *_: (200, 1.0)), 0)
            self.assertEqual(probe.main(["--url", "http://localhost/", "--requests", "4"], fetcher=lambda *_: (0, 1.0)), 1)


if __name__ == "__main__":
    unittest.main()

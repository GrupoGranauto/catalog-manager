"""A-34: almacenamiento privado de fotografias en GCS (app/services/gcs_image_storage.py) y scripts/configure_private_image_bucket.py.

Sin GCS real: la API JSON de Storage se simula en memoria (generaciones, precondiciones, rewrite). Sin imagenes ni nombres de personas.

    python -m unittest discover -s tests -v
"""

import importlib.util
import json
import os
import re
import sys
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote, urlparse

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

import requests

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import gcs_image_storage as gcs
    from app.services.ftp_service import ALLOWED_IMAGE_EXTENSIONS
    from app.services.image_service import MAX_FILE_SIZE

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND.parent / "scripts" / "configure_private_image_bucket.py"
spec = importlib.util.spec_from_file_location("configure_private_image_bucket", SCRIPT)
cfg = importlib.util.module_from_spec(spec)
sys.modules["configure_private_image_bucket"] = cfg
spec.loader.exec_module(cfg)

BUCKET = "catalog-manager-images-test"
ORG_A, ORG_B = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa", "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
CAT = "cccccccc-3333-4333-8333-cccccccccccc"
REC = "dddddddd-4444-4444-8444-dddddddddddd"
CLEANUP = "eeeeeeee-5555-4555-8555-eeeeeeeeeeee"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"


class Response:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}

    def json(self):
        return self._body


class FakeGcs:
    """Doble de la API JSON de GCS: objetos con generacion, precondiciones y rewrite."""

    def __init__(self):
        self.objects = {}
        self.calls = []
        self.next_generation = 1000
        self.fail = {}                       # operacion -> estado HTTP a devolver una vez
        self.error = None
        self.rewrite_rounds = 1

    def _store(self, key, data):
        self.next_generation += 1
        self.objects[key] = {"generation": self.next_generation, "data": data, "crc32c": str(zlib.crc32(data))}

        return self.next_generation

    def put_direct(self, key, data=PNG):
        return self._store(key, data)

    def request(self, method, url, params=None, headers=None, data=None, json=None, timeout=None):
        params = params or {}
        self.calls.append((method, url, dict(params)))

        if self.error:
            raise self.error

        operation = ("upload" if "/upload/" in url else "rewrite" if "/rewriteTo/" in url else method.lower())

        if operation in self.fail:
            return Response(self.fail.pop(operation))

        path = urlparse(url).path

        if operation == "upload":
            text = bytes(data)
            metadata = text.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0]
            name = __import__("json").loads(metadata)["name"]
            payload = text.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
            current = self.objects.get(name)
            required = int(params["ifGenerationMatch"])
            if (required == 0 and current) or (required != 0 and (not current or current["generation"] != required)):
                return Response(412)
            self.uploaded_metadata = __import__("json").loads(metadata)
            return Response(200, {"generation": str(self._store(name, payload))})

        if operation == "rewrite":
            source, destination = (unquote(part) for part in re.search(r"/o/(.+)/rewriteTo/b/[^/]+/o/(.+)$", path).groups())
            if source not in self.objects:
                return Response(404)
            if int(params["ifSourceGenerationMatch"]) != self.objects[source]["generation"]:
                return Response(412)
            if int(params["ifGenerationMatch"]) == 0 and destination in self.objects:
                return Response(412)
            if self.rewrite_rounds > 1 and "rewriteToken" not in params:
                return Response(200, {"done": False, "rewriteToken": "t"})
            self._store(destination, self.objects[source]["data"])
            return Response(200, {"done": True})

        key = unquote(path.split("/o/", 1)[1])

        if method == "GET":
            item = self.objects.get(key)
            if not item:
                return Response(404)
            return Response(200, {"generation": str(item["generation"]), "size": str(len(item["data"])), "crc32c": item["crc32c"]})

        if method == "DELETE":
            item = self.objects.get(key)
            if not item:
                return Response(404)
            if "ifGenerationMatch" in params and int(params["ifGenerationMatch"]) != item["generation"]:
                return Response(412)
            del self.objects[key]
            return Response(204)

        return Response(400)


def make_storage(fake=None):
    fake = fake or FakeGcs()
    session = SimpleNamespace(request=fake.request)

    return gcs.GcsImageStorage(BUCKET, session_factory=lambda: session), fake


ACTIVE = gcs.active_key(ORG_A, CAT, REC, "APV_IMG", ".png")
TRASH = gcs.trash_key(ORG_A, CAT, CLEANUP, ".png")


class Naming(unittest.TestCase):
    def test_nombres_opacos_derivados_del_servidor(self):
        self.assertEqual(ACTIVE, f"active/{ORG_A}/{CAT}/{REC}/APV_IMG.png")
        self.assertEqual(TRASH, f"trash/{ORG_A}/{CAT}/{CLEANUP}.png")

    def test_ningun_componente_admite_rutas_ni_datos_libres(self):
        for bad in ("../x", "a/b", "a b", "x\x00", "Juan Perez", "a@b.mx", "", "a" * 65, "x`", "a\\b"):
            with self.subTest(bad=repr(bad)):
                for build in (lambda v: gcs.active_key(v, CAT, REC, "F", ".png"), lambda v: gcs.active_key(ORG_A, v, REC, "F", ".png"),
                              lambda v: gcs.active_key(ORG_A, CAT, v, "F", ".png"), lambda v: gcs.active_key(ORG_A, CAT, REC, v, ".png"),
                              lambda v: gcs.trash_key(ORG_A, CAT, v, ".png")):
                    with self.assertRaises(gcs.StorageError):
                        build(bad)

    def test_extensiones_las_mismas_que_a07(self):
        self.assertEqual(set(gcs.CONTENT_TYPES), set(ALLOWED_IMAGE_EXTENSIONS))
        for bad in (".gif", ".svg", ".html", "", ".png/../x", ".PNG.exe"):
            with self.assertRaises(gcs.StorageError):
                gcs.active_key(ORG_A, CAT, REC, "F", bad)
        self.assertEqual(gcs.active_key(ORG_A, CAT, REC, "F", ".PNG"), f"active/{ORG_A}/{CAT}/{REC}/F.png")

    def test_organizaciones_distintas_dan_prefijos_distintos(self):
        self.assertNotEqual(gcs.active_key(ORG_A, CAT, REC, "F", ".png"), gcs.active_key(ORG_B, CAT, REC, "F", ".png"))
        self.assertTrue(gcs.active_key(ORG_B, CAT, REC, "F", ".png").startswith(f"active/{ORG_B}/"))

    def test_limite_de_tamano_igual_al_de_a07(self):
        self.assertEqual(gcs.MAX_OBJECT_BYTES, MAX_FILE_SIZE)


class PutAndStat(unittest.TestCase):
    def test_sube_con_tipo_y_cache_del_servidor_y_no_pisa(self):
        storage, fake = make_storage()
        generation = storage.put(ACTIVE, PNG, ".png")
        self.assertEqual(fake.objects[ACTIVE]["data"], PNG)
        self.assertEqual(fake.uploaded_metadata["contentType"], "image/png")
        self.assertEqual(fake.uploaded_metadata["cacheControl"], "private, no-store")
        self.assertEqual(fake.calls[0][2]["ifGenerationMatch"], "0")
        with self.assertRaises(gcs.ObjectConflict):
            storage.put(ACTIVE, b"otra", ".png")                       # colision: no sobrescribe
        self.assertEqual(fake.objects[ACTIVE]["data"], PNG)
        self.assertEqual(storage.stat(ACTIVE)["generation"], generation)

    def test_reemplazo_exige_la_generacion_actual(self):
        storage, fake = make_storage()
        generation = storage.put(ACTIVE, PNG, ".png")
        new = storage.put(ACTIVE, b"nueva-imagen", ".png", replace_generation=generation)
        self.assertNotEqual(new, generation)
        with self.assertRaises(gcs.ObjectConflict):
            storage.put(ACTIVE, b"tercera", ".png", replace_generation=generation)      # generacion vieja
        self.assertEqual(fake.objects[ACTIVE]["data"], b"nueva-imagen")

    def test_imagen_invalida_no_llega_a_gcs(self):
        storage, fake = make_storage()
        for data in (b"", None, "texto", b"x" * (gcs.MAX_OBJECT_BYTES + 1)):
            with self.assertRaises(gcs.StorageError):
                storage.put(ACTIVE, data, ".png")
        with self.assertRaises(gcs.StorageError):
            storage.put(ACTIVE, PNG, ".gif")
        self.assertEqual(fake.calls, [])

    def test_stat_exacto_y_objeto_inexistente(self):
        storage, fake = make_storage()
        self.assertIsNone(storage.stat(ACTIVE))
        storage.put(ACTIVE, PNG, ".png")
        info = storage.stat(ACTIVE)
        self.assertEqual((info["size"], info["crc32c"]), (len(PNG), str(zlib.crc32(PNG))))
        self.assertIsNone(storage.stat(gcs.active_key(ORG_B, CAT, REC, "APV_IMG", ".png")))

    def test_cross_org_no_toca_el_objeto_de_otra_organizacion(self):
        storage, fake = make_storage()
        storage.put(ACTIVE, PNG, ".png")
        for method, url, params in fake.calls:
            self.assertNotIn(ORG_B, unquote(url))          # las operaciones de A nunca nombran a B
        other = gcs.active_key(ORG_B, CAT, REC, "APV_IMG", ".png")
        self.assertIsNone(storage.stat(other))             # el objeto de B (que no existe) no se confunde con el de A
        self.assertIn(ACTIVE, fake.objects)

    def test_errores_son_genericos_y_no_filtran_nada(self):
        storage, fake = make_storage()
        for error in (requests.Timeout("host-interno " + ACTIVE), OSError("secreto")):
            fake.error = error
            with self.assertRaises(gcs.StorageError) as ctx:
                storage.stat(ACTIVE)
            self.assertNotIn(ACTIVE, str(ctx.exception))
            self.assertNotIn("interno", str(ctx.exception))
        fake.error = None
        fake.fail["get"] = 500
        with self.assertRaises(gcs.StorageError) as ctx:
            storage.stat(ACTIVE)
        self.assertNotIn("500", str(ctx.exception))
        self.assertNotIn(BUCKET, str(ctx.exception))


class Trash(unittest.TestCase):
    def setUp(self):
        self.storage, self.fake = make_storage()
        self.fake.put_direct(ACTIVE)

    def test_mueve_a_la_papelera_privada_de_la_misma_organizacion(self):
        self.assertEqual(self.storage.move_to_trash(ACTIVE, TRASH), gcs.COMPLETED)
        self.assertNotIn(ACTIVE, self.fake.objects)
        self.assertEqual(self.fake.objects[TRASH]["data"], PNG)
        self.assertTrue(TRASH.startswith(f"trash/{ORG_A}/"))

    def test_la_copia_usa_precondiciones_de_generacion(self):
        generation = self.fake.objects[ACTIVE]["generation"]
        self.storage.move_to_trash(ACTIVE, TRASH)
        rewrite = next(p for m, u, p in self.fake.calls if "/rewriteTo/" in u)
        self.assertEqual(rewrite["ifSourceGenerationMatch"], str(generation))
        self.assertEqual(rewrite["ifGenerationMatch"], "0")
        delete = next(p for m, u, p in self.fake.calls if m == "DELETE")
        self.assertEqual(delete["ifGenerationMatch"], str(generation))

    def test_idempotente_si_ya_esta_en_la_papelera(self):
        self.storage.move_to_trash(ACTIVE, TRASH)
        self.assertEqual(self.storage.move_to_trash(ACTIVE, TRASH), gcs.COMPLETED)
        self.assertEqual(self.fake.objects[TRASH]["data"], PNG)

    def test_copia_ok_y_falla_el_borrado_del_origen_el_reintento_termina(self):
        self.fake.fail["delete"] = 500
        with self.assertRaises(gcs.StorageError):
            self.storage.move_to_trash(ACTIVE, TRASH)
        self.assertIn(ACTIVE, self.fake.objects)                       # el origen sigue ahi: nada se pierde
        self.assertIn(TRASH, self.fake.objects)
        self.assertEqual(self.storage.move_to_trash(ACTIVE, TRASH), gcs.COMPLETED)      # sin corrupcion ni duplicados
        self.assertNotIn(ACTIVE, self.fake.objects)
        self.assertEqual(self.fake.objects[TRASH]["data"], PNG)

    def test_falla_la_copia_el_origen_queda_intacto(self):
        self.fake.fail["rewrite"] = 500
        with self.assertRaises(gcs.StorageError):
            self.storage.move_to_trash(ACTIVE, TRASH)
        self.assertEqual(self.fake.objects[ACTIVE]["data"], PNG)
        self.assertNotIn(TRASH, self.fake.objects)

    def test_copia_en_varias_llamadas(self):
        self.fake.rewrite_rounds = 2
        self.assertEqual(self.storage.move_to_trash(ACTIVE, TRASH), gcs.COMPLETED)
        self.assertEqual(sum("/rewriteTo/" in u for m, u, p in self.fake.calls), 2)

    def test_origen_inexistente_es_missing_y_no_toca_nada(self):
        self.fake.objects.clear()
        self.assertEqual(self.storage.move_to_trash(ACTIVE, TRASH), gcs.MISSING)
        self.assertEqual(self.fake.objects, {})

    def test_el_origen_cambio_despues_de_copiar_no_se_borra(self):
        original = self.storage.stat

        def stat_then_replace(key):
            info = original(key)
            if key == ACTIVE and not getattr(self, "replaced", False):
                self.replaced = True
                self.fake.put_direct(ACTIVE, b"imagen-nueva-del-mismo-nombre")      # otro objeto con el mismo nombre
            return info

        with mock.patch.object(self.storage, "stat", stat_then_replace):
            with self.assertRaises(gcs.StorageError):
                self.storage.move_to_trash(ACTIVE, TRASH)
        self.assertEqual(self.fake.objects[ACTIVE]["data"], b"imagen-nueva-del-mismo-nombre")      # el retry no borra al nuevo

    def test_destino_con_otro_contenido_no_se_pisa_ni_se_borra_el_origen(self):
        self.fake.put_direct(TRASH, b"otra-cosa")
        with self.assertRaises(gcs.ObjectConflict):
            self.storage.move_to_trash(ACTIVE, TRASH)
        self.assertEqual(self.fake.objects[ACTIVE]["data"], PNG)
        self.assertEqual(self.fake.objects[TRASH]["data"], b"otra-cosa")

    def test_cross_org_la_papelera_de_otra_organizacion_se_rechaza_por_nombre(self):
        with self.assertRaises(gcs.StorageError):
            gcs.trash_key("../" + ORG_B, CAT, CLEANUP, ".png")


class Settings(unittest.TestCase):
    def test_por_defecto_ftps_y_gcs_no_se_construye(self):
        self.assertEqual(gcs.ImageStorageSettings().image_storage_backend, "ftps")
        with self.assertRaises(gcs.StorageError):
            gcs.build_from_settings(gcs.ImageStorageSettings())

    def test_valor_de_backend_invalido_impide_arrancar(self):
        for value in ("s3", "GCS ", "", "public"):
            with self.assertRaises(Exception):
                gcs.ImageStorageSettings(image_storage_backend=value)

    def test_gcs_exige_bucket_de_catalog_manager(self):
        for bucket in (None, "", "otro-sistema", "gn-loker", "catalog-manager-", "Catalog-Manager-X", "catalog-manager-a/../b", "catalog-manager-x "):
            with self.subTest(bucket=bucket):
                with self.assertRaises(gcs.StorageError):
                    gcs.ImageStorageSettings(image_storage_backend="gcs", image_storage_bucket=bucket).validate_for("production")

    def test_dev_y_test_no_pueden_usar_el_bucket_de_produccion(self):
        prod = gcs.ImageStorageSettings(image_storage_backend="gcs", image_storage_bucket="catalog-manager-images")
        prod.validate_for("production")
        for environment in ("development", "test"):
            with self.assertRaises(gcs.StorageError):
                prod.validate_for(environment)
        dev = gcs.ImageStorageSettings(image_storage_backend="gcs", image_storage_bucket="catalog-manager-images-dev")
        dev.validate_for("development")
        with self.assertRaises(gcs.StorageError):
            dev.validate_for("production")

    def test_en_la_suite_no_se_contacta_gcs_y_no_hay_respaldo(self):
        with self.assertRaises(gcs.StorageError):
            gcs.build_from_settings(gcs.ImageStorageSettings(image_storage_backend="gcs", image_storage_bucket="catalog-manager-images"))   # prod-bucket en test

    def test_el_modulo_no_usa_llaves_ni_credenciales_json_ni_ftp(self):
        source = Path(gcs.__file__).read_text(encoding="utf-8")
        for forbidden in ("from_service_account", "service_account_info", "GOOGLE_APPLICATION_CREDENTIALS", "credenciales-json",
                          "private_key", "ftp_service", "allUsers", "publicRead", "signed", "generate_signed_url"):
            self.assertNotIn(forbidden, source)


class NotWired(unittest.TestCase):
    """A-34 esta PREPARADO: las rutas siguen en FTPS y ninguna respuesta de la API expone el almacenamiento."""

    def test_las_rutas_no_importan_el_almacenamiento_gcs_todavia(self):
        for name in ("images.py", "catalogs.py", "admin.py"):
            self.assertNotIn("gcs_image_storage", (BACKEND / "app" / "routes" / name).read_text(encoding="utf-8"))

    def test_ninguna_ruta_ni_respuesta_expone_bucket_ruta_o_url(self):
        for name in ("images.py", "catalogs.py", "admin.py", "users.py", "organizations.py"):
            text = (BACKEND / "app" / "routes" / name).read_text(encoding="utf-8")
            for leak in ("gs://", "storage.googleapis.com", "ftp_path", "gcs_path", "bucket", "signed_url", "serviceAccount"):
                self.assertNotIn(leak, text, f"{name}: {leak}")


class FakeBucketApi:
    def __init__(self, state="absent", bucket=None):
        self.state, self.bucket, self.created = state, bucket, []

    def get_bucket(self, name):
        if self.created:
            return "found", build_created(self.created[-1])
        return self.state, self.bucket

    def create_bucket(self, body):
        self.created.append(body)
        return body


def build_created(body):
    return dict(body)


def run_script(argv, api):
    options = {"bucket": None, "location": None, "environment": None, "apply": False}
    items = iter(argv)
    for item in items:
        if item == "--apply":
            options["apply"] = True
        else:
            options[item[2:]] = next(items)
    out = []

    return cfg.run(SimpleNamespace(**options), api, log=out.append), out


class Script(unittest.TestCase):
    ARGS = ["--bucket", "catalog-manager-images", "--location", "us-central1"]

    def test_alcance_fijo(self):
        self.assertEqual((cfg.ACCOUNT, cfg.PROJECT), ("bdccenter@grupogranauto.mx", "base-maestra-gn"))
        body = cfg.build_bucket("catalog-manager-images", "US-CENTRAL1")
        self.assertIs(body["iamConfiguration"]["uniformBucketLevelAccess"]["enabled"], True)
        self.assertEqual(body["iamConfiguration"]["publicAccessPrevention"], "enforced")
        self.assertNotIn("acl", body)
        self.assertNotIn("defaultObjectAcl", body)
        self.assertNotIn("allUsers", json.dumps(body))

    def test_dry_run_no_crea_nada(self):
        api = FakeBucketApi()
        action, out = run_script(self.ARGS, api)
        self.assertEqual((action, api.created), ("CREAR", []))
        self.assertTrue(any("Dry-run" in line for line in out))

    def test_ubicacion_pendiente_se_informa_y_no_se_inventa(self):
        _, out = run_script(["--bucket", "catalog-manager-images"], FakeBucketApi())
        self.assertTrue(any("PENDIENTE" in line for line in out))

    def test_apply_exige_production_bucket_ubicacion_y_sesion(self):
        for argv, api in ((self.ARGS + ["--apply"], FakeBucketApi()),
                          (self.ARGS + ["--apply", "--environment", "development"], FakeBucketApi()),
                          (["--bucket", "catalog-manager-images", "--apply", "--environment", "production"], FakeBucketApi()),
                          (self.ARGS + ["--apply", "--environment", "production"], None)):
            with self.subTest(argv=argv):
                with self.assertRaises(cfg.Abort):
                    run_script(argv, api)

    def test_bucket_ajeno_se_rechaza(self):
        for name in ("gn-loker", "jdpower_images", "catalog-manager-", "Catalog-Manager-x", "../x", "catalog-manager-x/y", None, ""):
            with self.subTest(name=name):
                with self.assertRaises(cfg.Abort):
                    cfg.validate_bucket(name)

    def test_apply_crea_privado_y_verifica(self):
        api = FakeBucketApi()
        _, out = run_script(self.ARGS + ["--apply", "--environment", "production"], api)
        self.assertEqual(len(api.created), 1)
        self.assertEqual(api.created[0]["location"], "US-CENTRAL1")
        self.assertTrue(any("Verificado" in line for line in out))

    def test_existente_diferente_se_reporta_y_no_se_corrige(self):
        public = {"location": "US", "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": False}, "publicAccessPrevention": "inherited"}}
        api = FakeBucketApi("found", public)
        action, _ = run_script(self.ARGS + ["--apply", "--environment", "production"], api)
        self.assertTrue(action.startswith("DIFIERE"))
        for fragment in ("uniformBucketLevelAccess", "publicAccessPrevention", "ubicacion"):
            self.assertIn(fragment, action)
        self.assertEqual(api.created, [])

    def test_existente_correcto_es_skipped_exists(self):
        good = cfg.build_bucket("catalog-manager-images", "US-CENTRAL1")
        action, _ = run_script(self.ARGS + ["--apply", "--environment", "production"], FakeBucketApi("found", good))
        self.assertEqual(action, "SKIPPED_EXISTS")

    def test_sin_storage_buckets_get_no_se_afirma_nada(self):
        api = FakeBucketApi("unverifiable")
        action, _ = run_script(self.ARGS + ["--apply", "--environment", "production"], api)
        self.assertIn("no verificable", action)
        self.assertEqual(api.created, [])

    def test_el_script_no_borra_no_cambia_iam_ni_publica(self):
        source = SCRIPT.read_text(encoding="utf-8")
        code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith(("#", '"', "-", "python")))
        for forbidden in ("delete", "DELETE", "setIamPolicy", "add-iam", "roles/", "allUsers", "allAuthenticatedUsers", "publicRead", "defaultObjectAcl"):
            self.assertNotIn(forbidden, code.replace("allUsers / allAuthenticatedUsers", ""), forbidden)

    def test_identidad_distinta_de_bdccenter_aborta(self):
        run = mock.Mock(return_value=SimpleNamespace(stdout="otra@example.test\n", returncode=0))
        with self.assertRaises(cfg.Abort):
            cfg.check_identity(run=run, which=lambda name: "gcloud")
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()

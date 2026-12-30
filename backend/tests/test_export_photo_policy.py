"""A-30: politica de exportacion y exposicion de fotografias (parte aplicada en codigo).

Decisiones que NO se toman aqui (quedan PENDIENTES en docs/exportacion-fotografias.md):
  - si VIEWER debe poder exportar (hoy puede, por la matriz A-17: se documenta con una prueba explicita);
  - si las fotos activas pueden ser publicas, y la exposicion HTTP de `_papelera` y del listado de directorios (hosting).

    python -m unittest discover -s tests -v
"""

import asyncio
import csv
import datetime
import inspect
import io
import os
import re
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from openpyxl import load_workbook

    from app.routes import catalogs as catalogs_routes
    from app.routes import images as images_routes
    from app.services import catalog_service as mod
    from app.services import ftp_trash
    from app.services import hermosillo
    from app.services.bq_policy import limits
    from app.services.catalog_export_service import catalog_export_service
    from app.services.catalog_service import catalog_service
    from app.utils.authorization import ROLE_PERMISSIONS, Permission, Role
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"


def user(role, org="orgA", superadmin=False):
    return {"usuario_id": "u1", "email": "x@example.test", "is_super_admin": superadmin,
            "roles": [{"organizacion_id": org, "rol": role}] if role else [],
            "catalog_grants": [{"organizacion_id": org, "catalogo_id": CAT}] if role in ("VIEWER", "EDITOR") else []}


def field(name, tipo="STRING", orden=1):
    return {"campo_id": name, "nombre_campo": name, "etiqueta": name, "tipo": tipo, "orden": orden,
            "obligatorio": False, "activo": True}


FIELDS = [field("NOMBRE", orden=1), field("EDAD", "INT64", 2), field("FOTO", "IMAGEN", 3)]


class FakeJob:
    def __init__(self, rows):
        self.rows = rows

    def result(self):
        return self.rows


class FakeBQ:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.queries = []

    def query(self, sql, job_config=None):
        self.queries.append((" ".join(sql.split()), job_config))
        return FakeJob(self.rows)


class RouteBase(unittest.TestCase):
    catalog_org = "orgA"

    def setUp(self):
        self.bq = FakeBQ()
        self.audit = []
        self.export_calls = []
        catalog = {"catalogo_id": CAT, "organizacion_id": self.catalog_org, "nombre": "A", "proyecto_bigquery": "p",
                   "dataset_bigquery": "d", "tabla_bigquery": "t", "permite_imagenes": True,
                   "campo_nombre_imagen": "NOMBRE", "ruta_imagenes": None, "activo": True}

        def export_records(*args, **kwargs):
            self.export_calls.append((args, kwargs))
            return [{"NOMBRE": "Ana", "EDAD": 3, "FOTO": "ana.png"}]

        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.bq),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(catalog)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(FIELDS)),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: self.catalog_org),
            mock.patch.object(catalog_service, "export_records", export_records),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **k: self.audit.append((a, k))),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def export(self, current_user, **kwargs):
        params = {"catalog_id": CAT, "format": "csv", "columns": None, "filters": None, "search": None,
                  "current_user": current_user}
        params.update(kwargs)
        return catalogs_routes.export_catalog_records(**params)

    def assertDenied(self, call, status=403):
        with self.assertRaises(HTTPException) as ctx:
            call()
        self.assertEqual(ctx.exception.status_code, status)


class Policy(unittest.TestCase):
    """Politica vigente de A-17 que A-30 deja documentada con pruebas explicitas."""

    def test_viewer_puede_exportar_politica_vigente_pendiente_de_decision_de_negocio(self):
        self.assertIn(Permission.EXPORT, ROLE_PERMISSIONS[Role.VIEWER])

    def test_todos_los_roles_de_organizacion_exportan_y_la_exportacion_no_da_escritura(self):
        for role in Role:
            self.assertIn(Permission.EXPORT, ROLE_PERMISSIONS[role], role)
        self.assertNotIn(Permission.WRITE_RECORDS, ROLE_PERMISSIONS[Role.VIEWER])

    def test_el_permiso_se_verifica_con_permission_export_no_con_texto_de_rol(self):
        source = inspect.getsource(catalogs_routes.export_catalog_records)
        self.assertIn("Permission.EXPORT", source)
        for text in ('"VIEWER"', "'VIEWER'", '"EDITOR"', '"ADMIN"'):
            self.assertNotIn(text, source)


class ExportScope(RouteBase):
    def test_viewer_de_la_organizacion_exporta(self):
        response = self.export(user("VIEWER"))
        self.assertEqual(response.status_code, 200)

    def test_sin_rol_no_exporta_y_no_consulta_bigquery(self):
        self.assertDenied(lambda: self.export(user(None)))
        self.assertEqual(self.export_calls, [])
        self.assertEqual(self.bq.queries, [])

    def test_admin_de_otra_organizacion_no_exporta_el_catalogo_ajeno(self):
        for role in ("VIEWER", "EDITOR", "ADMIN"):
            with self.subTest(role=role):
                self.assertDenied(lambda: self.export(user(role, org="orgB")))
        self.assertEqual(self.export_calls, [])
        self.assertEqual(self.bq.queries, [])

    def test_la_fuente_sale_del_catalogo_del_servidor_no_del_request(self):
        parameters = inspect.signature(catalogs_routes.export_catalog_records).parameters
        for name in ("organization_id", "project", "proyecto", "dataset", "table", "tabla", "sql", "query"):
            self.assertNotIn(name, parameters)
        self.export(user("VIEWER"))
        args, kwargs = self.export_calls[0]
        self.assertEqual(args, (CAT,))

    def test_columnas_solo_del_esquema_autorizado(self):
        for columns in ("*", "NOMBRE,*", "registro_id", "fecha_creacion", "NOMBRE; DROP TABLE x", "COUNT(*)",
                        "NOMBRE AS X", "OTRO_CATALOGO", "x`", "NOMBRE,../x"):
            with self.subTest(columns=columns):
                self.assertDenied(lambda: self.export(user("VIEWER"), columns=columns), 400)
        self.assertEqual(self.export_calls, [])
        self.assertEqual(self.bq.queries, [])

    def test_columnas_validas_son_interseccion_en_orden_del_catalogo(self):
        self.export(user("VIEWER"), columns="edad,nombre")
        _, kwargs = self.export_calls[0]
        self.assertEqual(kwargs["field_names"], ["NOMBRE", "EDAD"])
        self.assertEqual(kwargs["column_count"], 2)

    def test_sin_columns_se_exportan_solo_campos_del_catalogo_no_internos(self):
        self.export(user("VIEWER"))
        _, kwargs = self.export_calls[0]
        self.assertEqual(kwargs["field_names"], ["NOMBRE", "EDAD", "FOTO"])
        for internal in ("registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"):
            self.assertNotIn(internal, kwargs["field_names"])

    def test_archivo_sin_columnas_internas(self):
        response = self.export(user("VIEWER"))
        header = response.body.decode("utf-8-sig").splitlines()[0]
        self.assertEqual(header, "NOMBRE,EDAD,FOTO")

    def test_nombre_de_archivo_fijo_sin_datos_ni_entrada_libre(self):
        response = self.export(user("VIEWER"), format="xlsx")
        disposition = response.headers["content-disposition"]
        self.assertRegex(disposition, r'^attachment; filename="export_\d{4}-\d{2}-\d{2}\.xlsx"$')
        self.assertIn(datetime.datetime.now(hermosillo.ZONE).date().isoformat(), disposition)
        self.assertDenied(lambda: self.export(user("VIEWER"), format="../x"), 400)
        self.assertDenied(lambda: self.export(user("VIEWER"), format="xlsx;rm"), 400)

    def test_auditoria_solo_metadata_segura(self):
        self.export(user("VIEWER"), search="Ana Perez", filters=None)
        (args, kwargs), = self.audit
        self.assertEqual(kwargs["organization_id"], "orgA")
        self.assertEqual(kwargs["catalog_id"], CAT)
        self.assertEqual(set(kwargs["metadata"]),
                         {"row_count", "column_count", "format", "filters_applied", "search_applied"})
        self.assertNotIn("Ana", repr(kwargs))


class ExportQuery(unittest.TestCase):
    def setUp(self):
        self.bq = FakeBQ([])
        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.bq),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: {
                "catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d",
                "tabla_bigquery": "t", "activo": True}),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(FIELDS)),
            mock.patch.object(catalog_service, "assert_managed_table", lambda catalog, fresh=False: None),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda catalog, columns, reading=False: None),      # el preflight por columnas tiene sus pruebas en test_read_path_sync
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def test_solo_se_leen_las_columnas_que_se_exportan(self):
        catalog_service.export_records(CAT, column_count=2, field_names=["NOMBRE", "EDAD"])
        sql, _ = self.bq.queries[-1]
        self.assertIn("SELECT `NOMBRE`, `EDAD` FROM `p.d.t`", sql)
        self.assertNotIn("SELECT *", sql)

    def test_nombres_de_columna_invalidos_fallan_antes_de_bigquery(self):
        for name in ("NOMBRE`; DROP", "x y", "../x", "a\x00"):
            with self.subTest(name=repr(name)):
                with self.assertRaises(HTTPException):
                    catalog_service.export_records(CAT, column_count=1, field_names=[name])
        self.assertEqual(self.bq.queries, [])

    def test_la_exportacion_no_evade_los_controles_de_a09(self):
        catalog_service.export_records(CAT, column_count=3, field_names=["NOMBRE"])
        sql, config = self.bq.queries[-1]
        self.assertIn("LIMIT @export_limit", sql)
        self.assertIsNotNone(config.maximum_bytes_billed)
        self.assertGreater(config.maximum_bytes_billed, 0)
        self.assertEqual(config.labels["operation"], "export-records")
        values = {p.name: p.value for p in config.query_parameters}
        self.assertEqual(values["export_limit"], catalog_service.export_max_rows(3) + 1)
        self.assertLessEqual(values["export_limit"], limits.max_export_rows + 1)

    def test_exceder_el_maximo_se_rechaza_sin_acumular_filas(self):
        limit = catalog_service.export_max_rows(1)
        self.bq.rows = ({"NOMBRE": str(i)} for i in range(limit + 1))
        with self.assertRaises(mod.ExportTooLarge):
            catalog_service.export_records(CAT, column_count=1, field_names=["NOMBRE"])


class FormulaInjection(unittest.TestCase):
    FIELDS = [field("T")]

    def csv_rows(self, values):
        content = catalog_export_service.build_csv(self.FIELDS, [{"T": v} for v in values])
        return [row[0] for row in csv.reader(io.StringIO(content.decode("utf-8-sig")))][1:]

    def test_textos_que_empiezan_como_formula_se_neutralizan(self):
        for text in ("=1+1", "+1", "-1+1", "-cmd", "@SUM(A1)", "\t=1"):
            with self.subTest(text=repr(text)):
                self.assertEqual(self.csv_rows([text]), ["'" + text])

    def test_numeros_negativos_siguen_siendo_numeros(self):
        self.assertEqual(self.csv_rows([-5, -1.5]), ["-5", "-1.5"])

    def test_texto_normal_no_se_altera(self):
        self.assertEqual(self.csv_rows(["Ana", "a-b", "5-3", ""]), ["Ana", "a-b", "5-3", ""])

    def test_xlsx_guarda_los_textos_como_texto(self):
        content = catalog_export_service.build_xlsx(self.FIELDS, [{"T": "=1+1"}, {"T": "-1+1"}, {"T": "@x"}])
        sheet = load_workbook(io.BytesIO(content)).active
        for row in range(2, 5):
            self.assertEqual(sheet.cell(row, 1).data_type, "s")

    def test_no_se_escriben_archivos_temporales(self):
        import app.services.catalog_export_service as export_module
        source = inspect.getsource(export_module)
        for forbidden in ("tempfile", "NamedTemporaryFile", "open(", "os.remove"):
            self.assertNotIn(forbidden, source)


class Photos(unittest.TestCase):
    def test_las_respuestas_de_imagen_no_exponen_la_ruta_del_servidor(self):
        source = inspect.getsource(images_routes)
        self.assertNotIn("ftp_path", source)
        self.assertNotIn("folder.path", source)

    def test_el_frontend_no_declara_ftp_path(self):
        path = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "src", "components", "RecordThumbnail.tsx")
        with open(path, encoding="utf-8") as handle:
            self.assertNotIn("ftp_path", handle.read())

    def test_ninguna_ruta_lista_fotos_ni_directorios(self):
        routes = list(images_routes.router.routes)
        self.assertEqual(sorted((tuple(sorted(r.methods)), r.path) for r in routes), [
            (("GET",), "/images/catalogs/{catalog_id}/records/{registro_id}"),                  # D6: la foto de UN registro
            (("GET",), "/images/catalogs/{catalog_id}/records/{registro_id}/exists"),
            (("POST",), "/images/catalogs/{catalog_id}/records/{registro_id}"),
        ])
        for module in (images_routes, catalogs_routes):
            source = inspect.getsource(module)
            for name in ("list_directory", "list_photos_root", "nlst"):
                self.assertNotIn(name, source, module.__name__)

    def test_la_papelera_solo_la_usan_los_servicios_de_limpieza(self):
        root = os.path.join(os.path.dirname(__file__), "..", "app")
        users = []
        for folder, _, files in os.walk(root):
            for name in files:
                if name.endswith(".py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as handle:
                        if "_papelera" in handle.read() or "TRASH_DIR" in handle.read():
                            users.append(name)
        self.assertTrue(set(users) <= {"ftp_trash.py", "image_cleanup_service.py", "ftp_service.py"}, users)
        self.assertEqual(ftp_trash.TRASH_DIR, "_papelera")

    def test_exists_de_otra_organizacion_se_deniega_antes_del_ftp(self):
        ftp_calls = []
        with mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: "orgB"), \
                mock.patch.object(catalog_service, "get_catalog", lambda cid: {"organizacion_id": "orgB"}), \
                mock.patch.object(images_routes.ftp_service, "file_exists", lambda *a: ftp_calls.append(a)):
            with self.assertRaises(HTTPException) as ctx:
                images_routes.check_record_image_exists(CAT, "r1", "FOTO", current_user=user("ADMIN", org="orgA"))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ftp_calls, [])

    def test_subir_foto_en_otra_organizacion_se_deniega_antes_del_ftp(self):
        class Upload:
            filename = "a.png"
            content_type = "image/png"

            async def read(self, size=-1):
                return b""

        ftp_calls = []
        with mock.patch.object(catalog_service, "get_catalog", lambda cid: {"organizacion_id": "orgB"}), \
                mock.patch.object(images_routes.ftp_service, "upload_image", lambda *a: ftp_calls.append(a)):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(images_routes.upload_record_image(
                    CAT, "r1", "FOTO", Upload(), current_user=user("ADMIN", org="orgA")))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ftp_calls, [])


class NoPhotoBulk(unittest.TestCase):
    def test_no_hay_descarga_masiva_de_fotos(self):
        for module in (images_routes, catalogs_routes):
            source = inspect.getsource(module)
            for name in ("zipfile", "ZipFile", "make_archive", "retrbinary"):
                self.assertNotIn(name, source, module.__name__)

    def test_el_backend_no_genera_urls_publicas_de_fotos(self):
        root = os.path.join(os.path.dirname(__file__), "..", "app")
        for folder, _, files in os.walk(root):
            for name in files:
                if name.endswith(".py") and name in ("images.py", "catalogs.py", "image_service.py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as handle:
                        text = handle.read()
                    self.assertIsNone(re.search(r"https?://[^\s\"']*(Fotos|public_html)", text), name)


if __name__ == "__main__":
    unittest.main()

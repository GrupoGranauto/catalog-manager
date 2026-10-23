"""A-16: auditoria normalizada, minima en datos personales y trazable.

Nivel 1: el servicio (normalizacion, sanitizacion, limites, fail-open sin recursion).
Nivel 2: las rutas reales por ASGI, con los servicios sustituidos y `AuditService._write` capturando
las filas que se insertarian en BigQuery (nada toca la red).

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import os
import threading
import unittest
import uuid
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.main import app
    from app.routes import catalogs as catalogs_routes
    from app.routes import images as images_routes
    from app.routes import users as users_routes
    from app.services import audit_service as audit_mod
    from app.services.audit_service import (
        AuditAction, AuditService, Outcome, audit_service, clean_metadata, mask_email,
    )
    from app.utils import error_handling as eh
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user

from test_image_security import ApiBase, BytesUpload, EDITOR_A, jpeg

ACTOR = {"usuario_id": "11111111-1111-1111-1111-111111111111", "email": "gduran@grupogranauto.mx",
         "nombre": "G", "is_super_admin": True, "roles": []}
CATALOG = {"organizacion_id": "org1", "campo_nombre_imagen": None, "ruta_imagenes": None, "catalogo_id": "c1"}
SECRETS = ("SECRET_PASSWORD", "Bearer abc123", "SELECT * FROM sensitive_table", "C:\\Users\\Antonio\\x.txt")


# ---------------------------------------------------------------------------
# 1) Servicio
# ---------------------------------------------------------------------------
class ServiceModel(unittest.TestCase):
    def row(self, **kw):
        return audit_service.build_row(ACTOR, AuditAction.CREATE_RECORD, **kw)

    def test_fila_normalizada(self):
        row = self.row(organization_id="o", catalog_id="c", record_id="r", status_code=200)

        self.assertEqual(row["accion"], "CREATE_RECORD")
        self.assertEqual(row["resultado"], "SUCCESS")
        self.assertEqual(row["codigo_estado"], 200)
        self.assertEqual(row["usuario_id"], ACTOR["usuario_id"])
        self.assertEqual((row["organizacion_id"], row["catalogo_id"], row["registro_id"]), ("o", "c", "r"))

    def test_event_id_es_uuid_v4_del_servidor_y_unico_bajo_concurrencia(self):
        ids, lock = [], threading.Lock()

        def worker():
            for _ in range(50):
                value = self.row()["auditoria_id"]
                with lock:
                    ids.append(value)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        self.assertEqual(len(set(ids)), 800)
        self.assertTrue(all(uuid.UUID(i).version == 4 for i in ids))

    def test_el_cliente_no_puede_fijar_event_id_ni_fecha_ni_actor(self):
        for forbidden in ("auditoria_id", "fecha_evento", "usuario_id", "timestamp", "event_id"):
            with self.subTest(forbidden=forbidden), self.assertRaises(TypeError):
                audit_service.build_row(ACTOR, AuditAction.CREATE_RECORD, **{forbidden: "x"})

    def test_la_fecha_la_pone_bigquery_en_utc_no_el_cliente(self):
        captured = {}

        def fake_query(sql, job_config=None):
            captured["sql"], captured["params"] = sql, {p.name for p in job_config.query_parameters}
            return mock.Mock(result=lambda: None)

        with mock.patch.object(audit_mod.bigquery_service, "client", mock.Mock(query=fake_query)):
            self.assertTrue(audit_service.event(ACTOR, AuditAction.CREATE_RECORD))

        self.assertIn("CURRENT_TIMESTAMP()", captured["sql"])
        self.assertNotIn("fecha_evento", captured["params"])

    def test_request_id_sale_del_contexto_de_a10(self):
        token = eh._request_id.set("5c85c1c2-0000-4000-8000-000000000001")

        try:
            row = self.row()
        finally:
            eh._request_id.reset(token)

        self.assertEqual(row["request_id"], "5c85c1c2-0000-4000-8000-000000000001")
        self.assertIsNone(self.row()["request_id"])             # fuera de una peticion

    def test_accion_y_resultado_son_enumeraciones_cerradas(self):
        with self.assertRaises(ValueError):
            audit_service.build_row(ACTOR, "update", )
        with self.assertRaises(ValueError):
            self.row(outcome="ok")

        self.assertEqual({o.value for o in Outcome}, {"SUCCESS", "REJECTED", "FAILURE"})

    def test_mask_email(self):
        self.assertEqual(mask_email("antonio@grupogranauto.mx"), "an***@grupogranauto.mx")
        self.assertIsNone(mask_email("sin-arroba"))
        self.assertIsNone(mask_email(None))


class Sanitization(unittest.TestCase):
    def test_secretos_sql_y_rutas_no_llegan_a_ningun_campo(self):
        for secret in SECRETS:
            with self.subTest(secret=secret):
                row = audit_service.build_row(
                    ACTOR, AuditAction.UPDATE_RECORD, field=secret, before=secret, after=secret,
                    resource_id=secret, record_id=secret,
                    metadata={"nota": secret, "lista": [secret, "ok"], "token": "valor", "password": secret})

                self.assertNotIn(secret, json.dumps(row))
                self.assertNotIn("SECRET_PASSWORD", json.dumps(row))
                self.assertEqual(json.loads(row["metadata"]), {"lista": ["[redacted]", "ok"], "nota": "[redacted]"})

    def test_claves_prohibidas_se_descartan(self):
        metadata = {"Authorization": "Bearer x", "api_key": "k", "contenido": "fila completa", "email": "a@b.mx",
                    "sql": "x", "stack": "y", "archivo": "z", "filtros": "[{...}]", "ok": "si", "inserted": 3}

        self.assertEqual(json.loads(clean_metadata(metadata)), {"inserted": 3, "ok": "si"})

    def test_lo_anidado_se_descarta(self):
        self.assertEqual(json.loads(clean_metadata({"fila": {"nombre": "x"}, "n": 1})), {"n": 1})
        self.assertEqual(json.loads(clean_metadata({"l": [{"a": 1}, "b"]})), {"l": ["b"]})

    def test_tamano_acotado(self):
        row = audit_service.build_row(
            ACTOR, AuditAction.UPDATE_RECORD, field="x" * 100_000, before="y" * 100_000, record_id="z" * 100_000,
            resource_id="w" * 100_000, metadata={f"k{i}": "v" * 10_000 for i in range(100)})

        for key in ("campo", "valor_anterior", "registro_id", "recurso_id"):
            self.assertLessEqual(len(row[key]), audit_mod.MAX_TEXT)

        self.assertLessEqual(len(row["metadata"]), audit_mod.MAX_METADATA_CHARS)

    def test_metadata_excesiva_se_reduce_a_un_resumen(self):
        text = clean_metadata({f"k{i}": "v" * 199 for i in range(20)})

        self.assertLessEqual(len(text), audit_mod.MAX_METADATA_CHARS)
        self.assertTrue(json.loads(text)["truncated"])

    def test_listas_largas_se_recortan(self):
        self.assertEqual(len(json.loads(clean_metadata({"campos": list(range(500))}))["campos"]), audit_mod.MAX_LIST_ITEMS)

    def test_serializacion_estable(self):
        self.assertEqual(clean_metadata({"b": 1, "a": 2}), '{"a":2,"b":1}')
        self.assertIsNone(clean_metadata({}))
        self.assertIsNone(clean_metadata({"password": "x"}))


class FailOpen(unittest.TestCase):
    def test_un_fallo_de_bigquery_no_propaga_se_loguea_y_no_se_audita_a_si_mismo(self):
        calls = []

        def boom(row):
            calls.append(row["accion"])
            raise RuntimeError("SQL SECRET_INTERNAL /home/x")

        with mock.patch.object(audit_service, "_write", side_effect=boom):
            with self.assertLogs("app", level="ERROR") as logs:
                result = audit_service.event(ACTOR, AuditAction.EXPORT_RECORDS)

        self.assertFalse(result)
        self.assertEqual(calls, ["EXPORT_RECORDS"], "un unico intento: no hay recursion ni AUDIT_EVENT_FAILED")
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_datos_invalidos_tampoco_rompen_la_operacion(self):
        with self.assertLogs("app", level="ERROR"):
            self.assertFalse(audit_service.event(ACTOR, "ACCION_INEXISTENTE"))
            self.assertFalse(audit_service.event({}, AuditAction.CREATE_RECORD))


# ---------------------------------------------------------------------------
# 2) Rutas reales por ASGI
# ---------------------------------------------------------------------------
async def arequest(method, path, headers=(), query="", body=b""):
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path,
        "raw_path": path.encode(), "query_string": query.encode(),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    chunks, sent = [body], []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(), "more_body": False}
        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")

    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}, b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def call(method, path, **kw):
    return asyncio.run(arequest(method, path, **kw))


def json_body(data):
    return {"headers": [("content-type", "application/json")], "body": json.dumps(data).encode()}


def multipart(extra=None):
    parts = [f'--xyz\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in (extra or {}).items()]
    parts.append('--xyz\r\nContent-Disposition: form-data; name="file"; filename="plantilla.csv"\r\n'
                 "Content-Type: text/csv\r\n\r\nA,B\r\n1,2\r\n--xyz--\r\n")

    return {"headers": [("content-type", "multipart/form-data; boundary=xyz")], "body": "".join(parts).encode()}


class RoutesBase(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.user = dict(ACTOR)
        app.dependency_overrides[get_current_user] = lambda: self.user
        rl.rate_limiter.reset()

        patcher = mock.patch.object(audit_service, "_write", side_effect=self.rows.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def stub(self, owner, name, value=None, **kw):
        raises = isinstance(value, BaseException) or callable(value)
        patcher = mock.patch.object(owner, name, **({"side_effect": value} if raises else {"return_value": value}), **kw)
        patcher.start()
        self.addCleanup(patcher.stop)

    def only(self):
        self.assertEqual(len(self.rows), 1, [r["accion"] for r in self.rows])

        return self.rows[0]


class Roles(RoutesBase):
    """Pagina antigua de roles: las rutas pasan por el servicio central de accesos, que es quien audita."""

    def setUp(self):
        super().setUp()
        from test_access_admin import AccessService, MemoryRepo

        self.repo = MemoryRepo()
        patcher = mock.patch.object(users_routes, "access_service", AccessService(self.repo))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_asignar_rol_un_evento_con_actor_real_y_usuario_objetivo_enmascarado(self):
        # El cliente intenta suplantar al actor y el rol efectivo desde el cuerpo.
        status, _, _ = call("POST", "/users/organizations/orgA/roles", **json_body(
            {"email": "rh@x.mx", "rol": "admin", "usuario_id": "ATACANTE",
             "actualizado_por": "admin@evil.mx", "created_by": "otro", "fecha_evento": "2000-01-01"}))

        row = self.only()

        self.assertEqual(status, 200)
        self.assertEqual((row["accion"], row["resultado"], row["organizacion_id"]), ("ORG_ROLE_GRANTED", "SUCCESS", "orgA"))
        self.assertEqual(row["usuario_id"], ACTOR["usuario_id"])
        self.assertEqual(row["tipo_recurso"], "usuario_organizacion")
        self.assertEqual(row["valor_nuevo"], "ADMIN")
        self.assertEqual(row["campo"], "rh***@x.mx")
        self.assertNotIn("rh@x.mx", json.dumps(row))
        self.assertNotIn("ATACANTE", json.dumps(row))
        self.assertNotIn("evil", json.dumps(row))

    def test_la_pagina_antigua_ya_no_concede_viewer_ni_editor(self):
        for rol in ("viewer", "EDITOR"):
            status, _, body = call("POST", "/users/organizations/orgA/roles", **json_body({"email": "rh@x.mx", "rol": rol}))

            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["detail"]["code"], "USE_ACCESS_ADMIN")

        self.assertEqual(self.rows, [])
        self.assertEqual(self.repo.uo_for("u-rh", "orgA"), [])

    def test_revocar_rol_registra_organizacion_y_rol(self):
        uo = self.repo.uo_for("u-both", "orgA")[0]["usuario_organizacion_id"]

        call("DELETE", f"/users/roles/{uo}")
        row = self.only()

        self.assertEqual((row["accion"], row["organizacion_id"], row["recurso_id"]), ("ORG_ROLE_REVOKED", "orgA", uo))
        self.assertEqual(row["valor_anterior"], "VIEWER")

    def test_revocar_algo_inexistente_no_deja_evento_de_exito(self):
        self.assertEqual(call("DELETE", "/users/roles/uo-x")[0], 404)
        self.assertEqual(self.rows, [])

class Records(RoutesBase):
    def setUp(self):
        super().setUp()
        service = catalogs_routes.catalog_service
        self.stub(service, "get_catalog", dict(CATALOG))
        self.stub(service, "get_catalog_organization_id", "org1")
        self.stub(service, "get_organization", {"ruta_ftp_base": None})
        self.stub(service, "get_catalog_fields", [{"nombre_campo": "ACTIVO", "etiqueta": "Activo", "tipo": "BOOL", "orden": 1}])

    def test_crear_registro_un_evento_sin_el_contenido_de_la_fila(self):
        self.stub(catalogs_routes.catalog_service, "create_record", {"registro_id": "r-1"})

        call("POST", "/catalogs/c1/records", **json_body({"NOMBRE": "Ana Perez", "TEL": "5512345678"}))
        row = self.only()

        self.assertEqual((row["accion"], row["registro_id"]), ("CREATE_RECORD", "r-1"))
        self.assertNotIn("Ana", json.dumps(row))
        self.assertNotIn("5512345678", json.dumps(row))

    def test_actualizar_registro_un_solo_evento_con_nombres_de_campos_y_sin_valores(self):
        self.stub(catalogs_routes.catalog_service, "get_record", {"ACTIVO": True, "NOMBRE": "Ana Perez", "CIUDAD": "X"})
        self.stub(catalogs_routes.catalog_service, "update_record", {"status": "ok"})

        call("PUT", "/catalogs/c1/records/r-1", **json_body(
            {"ACTIVO": False, "NOMBRE": "Beatriz Gomez", "CIUDAD": "X", "actualizado_por": "admin@evil.mx"}))
        row = self.only()          # 2 campos cambiaron: sigue siendo UN evento

        self.assertEqual((row["accion"], row["registro_id"], row["usuario_id"]), ("UPDATE_RECORD", "r-1", ACTOR["usuario_id"]))
        self.assertEqual(row["campo"], "ACTIVO, NOMBRE, actualizado_por")
        self.assertEqual(json.loads(row["metadata"])["changed_fields"], ["ACTIVO", "NOMBRE", "actualizado_por"])
        self.assertIsNone(row["valor_anterior"])
        self.assertIsNone(row["valor_nuevo"])
        for private in ("Ana", "Beatriz", "Gomez", "evil.mx"):
            self.assertNotIn(private, json.dumps(row))

    def test_actualizar_sin_cambios_no_genera_evento(self):
        self.stub(catalogs_routes.catalog_service, "get_record", {"ACTIVO": True})
        self.stub(catalogs_routes.catalog_service, "update_record", {"status": "ok"})

        call("PUT", "/catalogs/c1/records/r-1", **json_body({"ACTIVO": True}))

        self.assertEqual(self.rows, [])

    def test_borrar_registro_guarda_conteos_no_la_fila(self):
        self.stub(catalogs_routes.catalog_service, "get_record_image_files", [])
        self.stub(catalogs_routes.catalog_service, "delete_record", {"status": "ok"})

        call("DELETE", "/catalogs/c1/records/r-7")
        row = self.only()

        self.assertEqual((row["accion"], row["registro_id"]), ("DELETE_RECORD", "r-7"))
        self.assertEqual(json.loads(row["metadata"]), {"trashed_images": 0, "missing_images": 0, "shared_images": 0, "pending_images": 0, "rejected_images": 0})

    def test_las_lecturas_normales_no_se_auditan(self):
        self.stub(catalogs_routes.catalog_service, "list_records_page", {"total": 0, "data": []})
        self.stub(catalogs_routes.catalog_service, "get_distinct_values", {"values": []})
        self.stub(catalogs_routes.catalog_service, "get_record", {"x": 1})
        self.stub(catalogs_routes.catalog_service, "get_catalog_schema", {}) if hasattr(catalogs_routes.catalog_service, "get_catalog_schema") else None

        for path, query in (("/catalogs/c1/records", "search=ana&page=2"), ("/catalogs/c1/records/distinct", "field=X"),
                            ("/catalogs/c1/records/r1", ""), ("/health", ""), ("/", "")):
            call("GET", path, query=query)

        self.assertEqual(self.rows, [])


class ExportAndImport(RoutesBase):
    def setUp(self):
        super().setUp()
        service = catalogs_routes.catalog_service
        self.stub(service, "get_catalog", dict(CATALOG))
        self.stub(service, "get_catalog_organization_id", "org1")
        self.stub(service, "get_catalog_fields", [{"nombre_campo": "A", "etiqueta": "A", "tipo": "STRING", "orden": 1}])

    def test_exportar_audita_conteos_y_banderas_sin_valores_de_filtros_ni_contenido(self):
        self.stub(catalogs_routes.catalog_service, "export_records", [{"A": "Ana Perez"}] * 3)

        status, _, body = call("GET", "/catalogs/c1/export", query="format=csv&search=Ana%20Perez&filters=%5B%7B%22field%22%3A%22A%22%2C%22value%22%3A%22Ana%22%7D%5D")
        row = self.only()

        self.assertEqual(status, 200)
        self.assertEqual(row["accion"], "EXPORT_RECORDS")
        self.assertEqual(json.loads(row["metadata"]), {"column_count": 1, "filters_applied": True, "format": "csv",
                                                       "row_count": 3, "search_applied": True})
        self.assertNotIn("Ana", json.dumps(row))
        self.assertIn(b"Ana", body)                 # el archivo si lleva datos; la auditoria no

    def test_exportacion_rechazada_por_limite_se_audita_como_rechazo_422(self):
        from app.services.bq_policy import QueryBudgetExceeded

        self.stub(catalogs_routes.catalog_service, "export_records", QueryBudgetExceeded())

        self.assertEqual(call("GET", "/catalogs/c1/export")[0], 422)
        row = self.only()

        self.assertEqual((row["accion"], row["resultado"], row["codigo_estado"]), ("QUERY_REJECTED_LIMIT", "REJECTED", 422))

    def test_importacion_de_muchas_filas_genera_un_solo_evento_resumen(self):
        self.stub(catalogs_routes, "read_import_upload", b"A,B\r\n")
        self.stub(catalogs_routes.catalog_import_service, "import_records_into_catalog",
                  {"registros_insertados": 40_000, "registros_actualizados": 9_000, "duplicados_omitidos": 500,
                   "filas_omitidas": 500, "errores": ["Fila 2: no se pudo guardar"] * 100})

        status, _, _ = call("POST", "/catalogs/c1/import-records", **multipart({"key_fields": '["A"]', "on_duplicate": "update"}))
        row = self.only()

        self.assertEqual(status, 200)
        self.assertEqual((row["accion"], row["resultado"]), ("IMPORT_RECORDS", "SUCCESS"))
        self.assertEqual(json.loads(row["metadata"]), {"duplicates_skipped": 500, "inserted": 40_000, "key_fields": ["A"],
                                                       "on_duplicate": "update", "rejected_rows": 500, "updated": 9_000})
        self.assertNotIn("plantilla.csv", json.dumps(row))       # ni el nombre ni el contenido del archivo

    def test_importacion_rechazada_deja_un_evento_rejected(self):
        self.stub(catalogs_routes, "read_import_upload", HTTPException(413, "grande"))

        self.assertEqual(call("POST", "/catalogs/c1/import-records", **multipart())[0], 413)
        row = self.only()

        self.assertEqual((row["accion"], row["resultado"], row["codigo_estado"]), ("IMPORT_RECORDS", "REJECTED", 413))

    def test_importacion_con_fallo_inesperado_es_failure_sin_el_mensaje_interno(self):
        self.stub(catalogs_routes, "read_import_upload", b"x")
        self.stub(catalogs_routes.catalog_import_service, "import_records_into_catalog",
                  RuntimeError("SQL SECRET_INTERNAL SELECT * FROM t /home/x"))

        with self.assertLogs("app", level="ERROR"):
            status, _, body = call("POST", "/catalogs/c1/import-records", **multipart())

        row = self.only()

        self.assertEqual(status, 500)
        self.assertEqual((row["resultado"], row["codigo_estado"]), ("FAILURE", 500))
        for text in (json.dumps(row), body.decode()):
            self.assertNotIn("SECRET_INTERNAL", text)
            self.assertNotIn("SELECT", text)
            self.assertNotIn("RuntimeError", text)

    def test_la_importacion_no_audita_un_evento_por_fila(self):
        self.stub(catalogs_routes, "read_import_upload", b"x")
        self.stub(catalogs_routes.catalog_import_service, "import_records_into_catalog",
                  {"registros_insertados": 50_000, "registros_actualizados": 0, "duplicados_omitidos": 0, "filas_omitidas": 0})

        call("POST", "/catalogs/c1/import-records", **multipart())

        self.assertEqual(len(self.rows), 1)


class Correlation(RoutesBase):
    def test_request_id_de_la_respuesta_es_el_de_la_auditoria(self):
        self.stub(catalogs_routes.catalog_service, "get_catalog_organization_id", "org1")
        self.stub(catalogs_routes.catalog_service, "get_catalog", dict(CATALOG))
        self.stub(catalogs_routes.catalog_service, "create_record", {"registro_id": "r-1"})

        _, headers, _ = call("POST", "/catalogs/c1/records", **json_body({"A": "1"}))

        self.assertEqual(self.only()["request_id"], headers["x-request-id"])
        self.assertEqual(uuid.UUID(headers["x-request-id"]).version, 4)

    def test_la_operacion_no_se_rompe_si_falla_la_auditoria(self):
        self.stub(catalogs_routes.catalog_service, "get_catalog_organization_id", "org1")
        self.stub(catalogs_routes.catalog_service, "get_catalog", dict(CATALOG))
        self.stub(catalogs_routes.catalog_service, "create_record", {"registro_id": "r-1"})

        with mock.patch.object(audit_service, "_write", side_effect=RuntimeError("SELECT SECRET_INTERNAL")):
            with self.assertLogs("app", level="ERROR"):
                status, _, body = call("POST", "/catalogs/c1/records", **json_body({"A": "1"}))

        self.assertEqual(status, 200)
        self.assertNotIn(b"SECRET_INTERNAL", body)


class Images(ApiBase):
    """Subida de imagen (harness de A-07/A-01): el evento no lleva el nombre del archivo ni la ruta FTP."""

    def test_subida_un_evento_sin_nombre_de_archivo_ni_ruta(self):
        rows = []

        # ApiBase sustituye `event` por un no-op; aqui se usa el servicio real y se captura su INSERT.
        with mock.patch.object(audit_service, "_write", side_effect=rows.append), \
                mock.patch.object(audit_service, "event", lambda *a, **kw: AuditService.event(audit_service, *a, **kw)):
            asyncio.run(images_routes.upload_record_image(
                catalog_id="c1", registro_id="r1", field_name="FOTO", file=BytesUpload(jpeg(), "foto.jpg", "image/jpeg"),
                current_user=EDITOR_A))

        self.assertEqual(len(rows), 1)

        row = rows[0]
        meta = json.loads(row["metadata"])

        self.assertEqual((row["accion"], row["campo"], row["registro_id"]), ("UPLOAD_IMAGE", "FOTO", "r1"))
        self.assertEqual(meta["extension"], ".jpg")
        self.assertGreater(meta["size_bytes"], 0)
        self.assertNotIn("replaced", {k for k, v in meta.items() if v is None})
        self.assertIsNone(row["valor_nuevo"])
        for private in ("Juan", "Perez", "JUAN", "public_html", "Fotos"):
            self.assertNotIn(private, json.dumps(row))


class CodeGuards(unittest.TestCase):
    def test_ninguna_ruta_construye_sql_de_auditoria_ni_usa_el_api_vieja(self):
        from pathlib import Path

        app_dir = Path(__file__).resolve().parent.parent / "app"
        offenders = []

        for path in app_dir.rglob("*.py"):
            text = path.read_text(encoding="utf-8")

            if path.name != "audit_service.py" and ("INTO `" in text and ".auditoria" in text):
                offenders.append(f"{path.name}: INSERT de auditoria fuera del servicio")

            if "audit_service.log(" in text:
                offenders.append(f"{path.name}: usa audit_service.log (API anterior)")

        self.assertEqual(offenders, [])

    def test_acciones_no_se_escriben_como_cadenas_sueltas_en_las_rutas(self):
        from pathlib import Path

        routes = Path(__file__).resolve().parent.parent / "app" / "routes"

        for path in routes.glob("*.py"):
            self.assertNotIn("accion=", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()

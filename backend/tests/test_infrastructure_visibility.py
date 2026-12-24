"""Visibilidad de la metadata de infraestructura: VIEWER y EDITOR no reciben (ni pueden descubrir) proyectos/datasets/tablas de BigQuery, rutas/hosts del FTPS ni
almacenamiento de imagenes. La proteccion es del BACKEND (listas blancas en app/services/visibility.py); no se prueba un ocultamiento visual, se prueba el JSON.

Tambien: la pagina antigua de roles pasa por el servicio central de accesos y ya no puede crear VIEWER/EDITOR sin catalogos.

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import unittest
from pathlib import Path
from unittest import mock

from google.api_core import exceptions as google_exceptions

from test_access_admin import AccessService, MemoryRepo
from test_authorization import arequest
from test_export_photo_policy import CAT, RouteBase, user as export_user

from fastapi import HTTPException

from app.main import app
from app.routes import catalogs as catalogs_routes
from app.routes import images as images_routes
from app.routes import organizations as organizations_routes
from app.routes import users as users_routes
from app.services import visibility as vis
from app.services.audit_service import audit_service
from app.utils import authorization as az
from app.utils import rate_limit as rl
from app.utils.auth import get_current_user
from app.utils.cache import metadata_cache

ROOT = Path(__file__).resolve().parents[2]
A, B = "orgA", "orgB"

# Lo que NUNCA debe aparecer en una respuesta para VIEWER/EDITOR.
FORBIDDEN_TOKENS = ("base-maestra", "raw_catalogos", "catalog_manager", "/public_html/", "ftp", "dataset", "project_id", "logo_ruta", "serverneubox",
                    "storage", "personal_huerpel", "proyecto_bigquery", "tabla_bigquery", "ruta_imagenes")
FORBIDDEN_KEYS = ("proyecto_bigquery", "dataset_catalogos", "dataset_bigquery", "tabla_bigquery", "ruta_ftp_base", "url_publica_base", "ruta_imagenes",
                  "url_publica_imagenes", "storage_id", "storage_config", "logo_ruta", "borrado_solicitado_por")


def raw_organization(org=A, name="Huerpel"):
    return {"organizacion_id": org, "nombre": name, "codigo": name.upper(), "activo": True, "color_icono_fondo": "#EEEDF7", "color_icono_texto": "#4F46A5", "tiene_logo": True,
            "proyecto_bigquery": "base-maestra-huerpel", "dataset_catalogos": "raw_catalogos",
            "ruta_ftp_base": "/public_html/Fotos/Huerpel/", "url_publica_base": "https://svgs422.serverneubox.com.mx/Fotos",
            "logo_ruta": "_branding/logo.png", "storage_config": {"host": "ftp.interno"}, "columna_nueva_sin_clasificar": "catalog_manager.interno"}


def raw_catalog(cid="c1", org=A, nombre="Personal"):
    return {"catalogo_id": cid, "organizacion_id": org, "nombre": nombre, "descripcion": "Empleados", "permite_imagenes": True,
            "campo_nombre_imagen": "NOMBRE", "tipo_catalogo": "normal", "modo_vigencia": "actual", "conserva_bajas": False, "campo_fecha_inicio": None, "activo": True, "fecha_creacion": "2026-01-01", "fecha_actualizacion": "2026-01-02",
            "proyecto_bigquery": "base-maestra-huerpel", "dataset_bigquery": "raw_catalogos", "tabla_bigquery": "personal_huerpel",
            "storage_id": "storage-1", "ruta_imagenes": "/public_html/Fotos/Huerpel/APV/", "url_publica_imagenes": "https://svgs422.serverneubox.com.mx/Fotos/",
            "borrado_solicitado": False, "borrado_solicitado_por": "admin@grupogranauto.mx", "columna_nueva_sin_clasificar": "catalog_manager.interno"}


def person(uid, roles=(), grants=(), super_admin=False):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles],
            "catalog_grants": [{"organizacion_id": o, "catalogo_id": c} for o, c in grants]}


VIEWER = person("viewer", [(A, "VIEWER")], [(A, "c1")])
EDITOR = person("editor", [(A, "EDITOR")], [(A, "c1")])
ADMIN_A = person("admin-a", [(A, "ADMIN")])
ADMIN_B = person("admin-b", [(B, "ADMIN")])
SUPER = person("super", super_admin=True)
MIXED = person("mixed", [(A, "ADMIN"), (B, "VIEWER")], [(B, "c9")])


class FakeCatalogs:
    def __init__(self):
        self.catalogs = {"c1": raw_catalog("c1"), "c3": raw_catalog("c3", nombre="Objetivos"), "c9": raw_catalog("c9", B, "Inventario")}
        self.error = None

    def get_catalogs(self, organization_id, activo=True):
        return [dict(c) for c in self.catalogs.values() if c["organizacion_id"] == organization_id]

    def get_catalog(self, catalog_id):
        if catalog_id not in self.catalogs:
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return dict(self.catalogs[catalog_id])

    def get_catalog_organization_id(self, catalog_id):
        return self.get_catalog(catalog_id)["organizacion_id"]

    def get_catalog_fields(self, catalog_id):
        return [{"campo_id": "f1", "catalogo_id": catalog_id, "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING", "obligatorio": True,
                 "orden": 1, "activo": True}]

    def table_sync_status(self, catalog_id):
        return {"exists": True, "synchronized": True, "pending": False, "missing_columns": [], "type_mismatches": [], "physical_fields": []}

    def table_exists(self, catalog_id):
        return True

    def list_records_page(self, catalog_id, **kwargs):
        if self.error:
            raise self.error

        return {"total": 1, "total_unfiltered": 1, "limit": 50, "offset": 0, "data": [{"NOMBRE": "Ana"}]}


class HttpCase(unittest.TestCase):
    def setUp(self):
        self.actor = VIEWER
        self.service = FakeCatalogs()
        app.dependency_overrides[get_current_user] = lambda: self.actor
        rl.rate_limiter.reset()
        metadata_cache.clear()
        orgs = [raw_organization(A, "Huerpel"), raw_organization(B, "Mena")]

        for patcher in (
            mock.patch.object(catalogs_routes, "catalog_service", self.service),
            mock.patch.object(az, "catalog_service", self.service),
            mock.patch.object(organizations_routes.bigquery_service, "query_to_list", lambda query: [dict(o) for o in orgs]),
            mock.patch.object(audit_service, "event", lambda *a, **k: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)
        self.addCleanup(metadata_cache.clear)

    def get(self, path, actor=None):
        self.actor = actor or self.actor
        status, _, body = asyncio.run(arequest("GET", path))

        return status, body.decode("utf-8"), json.loads(body or b"null")

    def assertClean(self, text, payload, label):
        lowered = text.lower()

        for token in FORBIDDEN_TOKENS:
            self.assertNotIn(token.lower(), lowered, f"{label}: {token}")

        self.assertEqual(self.keys_in(payload) & set(FORBIDDEN_KEYS), set(), label)

    def keys_in(self, value):
        if isinstance(value, dict):
            return set(value) | {k for v in value.values() for k in self.keys_in(v)}
        if isinstance(value, list):
            return {k for v in value for k in self.keys_in(v)}

        return set()


class Serializer(unittest.TestCase):
    def test_solo_los_campos_funcionales_salen_para_quien_no_es_administrador(self):
        for actor in (VIEWER, EDITOR, person("x", [(A, "ADMIN")]) | {"roles": []}):
            organization = vis.serialize_organization(actor, raw_organization())
            catalog = vis.serialize_catalog(actor, raw_catalog())

            self.assertEqual(set(organization), set(vis.ORGANIZATION_FUNCTIONAL))
            self.assertEqual(set(catalog), set(vis.CATALOG_FUNCTIONAL))

    def test_el_campo_esta_ausente_no_es_null(self):
        organization = vis.serialize_organization(VIEWER, raw_organization())
        catalog = vis.serialize_catalog(EDITOR, raw_catalog())

        for key in FORBIDDEN_KEYS:
            self.assertNotIn(key, organization)
            self.assertNotIn(key, catalog)
            self.assertNotIn(f'"{key}"', json.dumps(organization) + json.dumps(catalog))

    def test_admin_de_la_organizacion_y_super_admin_reciben_la_metadata_administrativa(self):
        for actor in (ADMIN_A, SUPER):
            organization = vis.serialize_organization(actor, raw_organization())
            catalog = vis.serialize_catalog(actor, raw_catalog())

            for key in vis.ORGANIZATION_ADMIN_TECHNICAL:
                self.assertIn(key, organization)
            for key in vis.CATALOG_ADMIN_TECHNICAL:
                self.assertIn(key, catalog)

    def test_ser_admin_de_una_organizacion_no_da_la_metadata_de_otra(self):
        organization = vis.serialize_organization(ADMIN_B, raw_organization(A))
        catalog = vis.serialize_catalog(ADMIN_B, raw_catalog("c1", A))

        self.assertEqual(set(organization), set(vis.ORGANIZATION_FUNCTIONAL))
        self.assertEqual(set(catalog), set(vis.CATALOG_FUNCTIONAL))

    def test_admin_en_una_organizacion_y_viewer_en_otra(self):
        self.assertIn("proyecto_bigquery", vis.serialize_organization(MIXED, raw_organization(A)))
        self.assertNotIn("proyecto_bigquery", vis.serialize_organization(MIXED, raw_organization(B)))
        self.assertNotIn("tabla_bigquery", vis.serialize_catalog(MIXED, raw_catalog("c9", B)))

    def test_lo_solo_interno_no_sale_ni_para_super_admin(self):
        for actor in (SUPER, ADMIN_A):
            organization = vis.serialize_organization(actor, raw_organization())
            catalog = vis.serialize_catalog(actor, raw_catalog())

            self.assertNotIn("logo_ruta", organization)
            self.assertNotIn("storage_id", catalog)
            self.assertNotIn("storage_config", organization)

    def test_un_campo_nuevo_de_la_base_no_sale_hasta_clasificarlo(self):
        for actor in (VIEWER, EDITOR, ADMIN_A, SUPER):
            self.assertNotIn("columna_nueva_sin_clasificar", vis.serialize_organization(actor, raw_organization()))
            self.assertNotIn("columna_nueva_sin_clasificar", vis.serialize_catalog(actor, raw_catalog()))

    def test_no_muta_lo_que_recibe(self):
        organization, catalog = raw_organization(), raw_catalog()
        before = (dict(organization), dict(catalog))

        vis.serialize_organization(VIEWER, organization)
        vis.serialize_catalog(VIEWER, catalog)

        self.assertEqual((organization, catalog), before)

    def test_can_view_infrastructure_metadata(self):
        self.assertTrue(vis.can_view_infrastructure_metadata(SUPER, A))
        self.assertTrue(vis.can_view_infrastructure_metadata(ADMIN_A, A))
        self.assertFalse(vis.can_view_infrastructure_metadata(ADMIN_A, B))
        self.assertFalse(vis.can_view_infrastructure_metadata(VIEWER, A))
        self.assertFalse(vis.can_view_infrastructure_metadata(EDITOR, A))
        self.assertFalse(vis.can_view_infrastructure_metadata(person("n"), A))
        self.assertFalse(vis.can_view_infrastructure_metadata(ADMIN_A, None))
        self.assertFalse(vis.can_view_infrastructure_metadata({**VIEWER, "is_super_admin": "true"}, A))

    def test_las_clases_no_se_solapan(self):
        groups = [vis.ORGANIZATION_FUNCTIONAL, vis.ORGANIZATION_ADMIN_TECHNICAL, vis.ORGANIZATION_INTERNAL_ONLY]

        self.assertEqual(len({f for g in groups for f in g}), sum(len(g) for g in groups))

        groups = [vis.CATALOG_FUNCTIONAL, vis.CATALOG_ADMIN_TECHNICAL, vis.CATALOG_INTERNAL_ONLY]

        self.assertEqual(len({f for g in groups for f in g}), sum(len(g) for g in groups))


class ViewerAndEditorPayloads(HttpCase):
    """Lo que viajaria por la pestana Network: el JSON de cada endpoint que usan VIEWER y EDITOR."""

    ENDPOINTS = ["/organizations", "/catalogs?organization_id=orgA", "/catalogs/c1", "/catalogs/c1/schema", "/catalogs/c1/records", "/auth/me"]

    def test_ningun_endpoint_expone_infraestructura_a_viewer_ni_editor(self):
        for actor in (VIEWER, EDITOR):
            for path in self.ENDPOINTS:
                with self.subTest(actor=actor["usuario_id"], path=path):
                    status, text, payload = self.get(path, actor)

                    self.assertEqual(status, 200)
                    self.assertClean(text, payload, f"{actor['usuario_id']} {path}")

    def test_ni_viewer_ni_editor_pueden_consultar_el_estado_de_la_tabla_fisica(self):
        for actor in (VIEWER, EDITOR):
            status, text, _ = self.get("/catalogs/c1/table-status", actor)

            self.assertEqual(status, 403, actor["usuario_id"])
            self.assertNotIn("exists", text)
            self.assertNotIn("missing_columns", text)

    def test_admin_y_super_admin_consultan_el_estado_de_la_tabla_fisica(self):
        for actor in (ADMIN_A, SUPER):
            status, _, payload = self.get("/catalogs/c1/table-status", actor)

            self.assertEqual(status, 200)
            self.assertEqual(set(payload), {"exists", "synchronized", "pending", "missing_columns", "type_mismatches", "physical_fields"})

    def test_organizaciones_solo_trae_los_campos_funcionales(self):
        for actor in (VIEWER, EDITOR):
            _, _, payload = self.get("/organizations", actor)

            self.assertEqual(payload["total"], 1)
            self.assertEqual(set(payload["data"][0]), set(vis.ORGANIZATION_FUNCTIONAL))
            self.assertEqual(payload["data"][0]["nombre"], "Huerpel")

            # Ni el codigo ni el estado (activa/inactiva) son del VIEWER/EDITOR: las claves estan AUSENTES (no son null).
            self.assertNotIn("codigo", payload["data"][0])
            self.assertNotIn("activo", payload["data"][0])

    def test_organizaciones_anuncia_si_hay_logo_sin_exponer_la_referencia(self):
        # La fila trae logo_ruta: la respuesta solo dice que hay logo.
        for actor in (VIEWER, ADMIN_A, SUPER):
            _, _, payload = self.get("/organizations", actor)

            self.assertIs(payload["data"][0]["tiene_logo"], True)
            self.assertNotIn("logo_ruta", json.dumps(payload))
            self.assertNotIn("_branding", json.dumps(payload))

    def test_alta_y_baja_de_logo_vacian_la_lista_cacheada(self):
        from app.main import writes_metadata

        for method in ("PUT", "DELETE"):
            self.assertTrue(writes_metadata(method, "/organizations/orgA/logo"))

    def test_catalogos_solo_trae_metadata_funcional_y_solo_los_asignados(self):
        for actor in (VIEWER, EDITOR):
            _, _, payload = self.get("/catalogs?organization_id=orgA", actor)

            self.assertEqual([c["catalogo_id"] for c in payload["data"]], ["c1"])
            # Las claves que nombran columnas fisicas no viajan en el listado de VIEWER/EDITOR.
            self.assertEqual(set(payload["data"][0]), set(vis.CATALOG_FUNCTIONAL) - {"campo_nombre_imagen", "campo_fecha_inicio"})

    def test_el_esquema_del_viewer_es_solo_lo_necesario_para_dibujar_la_tabla(self):
        _, _, payload = self.get("/catalogs/c1/schema", VIEWER)

        self.assertEqual(set(payload["fields"][0]), {"campo_id", "nombre_campo", "etiqueta", "tipo", "orden", "activo"})
        self.assertEqual(payload["fields"][0]["tipo"], "STRING")                      # los filtros y las celdas lo necesitan
        self.assertNotIn("obligatorio", payload["fields"][0])
        self.assertNotIn("catalogo_id", payload["fields"][0])
        self.assertNotIn("permite_imagenes", payload["catalog"])                       # configuracion del catalogo: no es del VIEWER

    def test_el_esquema_del_editor_conserva_lo_que_los_formularios_necesitan(self):
        _, _, payload = self.get("/catalogs/c1/schema", EDITOR)

        # Esquema funcional + `obligatorio` (formularios de captura); nada de la configuracion completa de campos (catalogo_id...).
        self.assertEqual(set(payload["fields"][0]), {"campo_id", "nombre_campo", "etiqueta", "tipo", "orden", "activo", "obligatorio"})
        self.assertNotIn("catalogo_id", payload["fields"][0])
        # El formulario y la importacion lo necesitan: viaja el alias del campo, nunca el nombre de la columna.
        self.assertEqual((payload["catalog"]["campo_nombre_imagen"], payload["fields"][0]["nombre_campo"]), ("c_f1", "c_f1"))
        self.assertNotIn("permite_imagenes", payload["catalog"])

    def test_admin_y_super_admin_reciben_codigo_estado_y_permite_imagenes(self):
        for actor in (ADMIN_A, SUPER):
            _, _, orgs = self.get("/organizations", actor)
            _, _, schema = self.get("/catalogs/c1/schema", actor)

            self.assertEqual((orgs["data"][0]["codigo"], orgs["data"][0]["activo"]), ("HUERPEL", True))
            self.assertTrue(schema["catalog"]["permite_imagenes"])
            self.assertIn("obligatorio", schema["fields"][0])
            self.assertIn("catalogo_id", schema["fields"][0])

    def test_serialize_fields_sin_rol_no_devuelve_nada(self):
        fields = [{"campo_id": "f", "nombre_campo": "X", "etiqueta": "X", "tipo": "STRING", "obligatorio": True, "orden": 1, "activo": True, "catalogo_id": "c1"}]

        self.assertEqual(vis.serialize_fields(person("n"), A, fields), [])
        self.assertEqual(vis.serialize_fields(ADMIN_B, A, fields), [])
        self.assertEqual(vis.serialize_fields(VIEWER, None, fields), [])

    def test_los_registros_siguen_llegando(self):
        _, _, payload = self.get("/catalogs/c1/records", VIEWER)

        self.assertEqual(payload["data"], [{"c_f1": "Ana"}])

    def test_ninguna_lectura_de_viewer_ni_editor_nombra_columnas_fisicas(self):
        for actor in (VIEWER, EDITOR):
            for path in ("/catalogs?organization_id=orgA", "/catalogs/c1", "/catalogs/c1/schema", "/catalogs/c1/records"):
                with self.subTest(actor=actor["usuario_id"], path=path):
                    status, text, _ = self.get(path, actor)

                    self.assertEqual(status, 200)
                    self.assertNotIn("NOMBRE", text)

    def test_auth_me_no_trae_infraestructura(self):
        _, text, payload = self.get("/auth/me", VIEWER)

        self.assertClean(text, payload, "auth/me")


class AuditAndAdminRoutes(HttpCase):
    """La auditoria y las solicitudes de borrado (que si traen detalle interno) son solo de SUPER_ADMIN."""

    def test_ni_viewer_ni_editor_ni_admin_acceden(self):
        for actor in (VIEWER, EDITOR, ADMIN_A, MIXED):
            for path in ("/users/organizations/orgA/audit", "/users/organizations/orgA/roles", "/admin/deletion-requests"):
                with self.subTest(actor=actor["usuario_id"], path=path):
                    status, text, _ = self.get(path, actor)

                    self.assertEqual(status, 403)
                    self.assertClean(text, {}, path)


class AdminAndSuperAdminPayloads(HttpCase):
    def test_admin_de_su_organizacion_recibe_la_metadata_tecnica(self):
        _, _, orgs = self.get("/organizations", ADMIN_A)
        _, _, catalogs = self.get("/catalogs?organization_id=orgA", ADMIN_A)
        _, _, detail = self.get("/catalogs/c1", ADMIN_A)
        _, _, schema = self.get("/catalogs/c1/schema", ADMIN_A)

        self.assertEqual([o["organizacion_id"] for o in orgs["data"]], [A])
        for key in vis.ORGANIZATION_ADMIN_TECHNICAL:
            self.assertIn(key, orgs["data"][0])
        for payload in (catalogs["data"][0], detail, schema["catalog"]):
            for key in ("proyecto_bigquery", "dataset_bigquery", "tabla_bigquery"):
                self.assertIn(key, payload)

    def test_super_admin_recibe_la_metadata_tecnica_de_todas(self):
        _, _, orgs = self.get("/organizations", SUPER)

        self.assertEqual([o["organizacion_id"] for o in orgs["data"]], [A, B])
        for organization in orgs["data"]:
            self.assertIn("proyecto_bigquery", organization)

    def test_lo_solo_interno_no_sale_ni_para_administradores(self):
        for actor in (ADMIN_A, SUPER):
            for path in ("/organizations", "/catalogs?organization_id=orgA", "/catalogs/c1", "/catalogs/c1/schema"):
                _, _, payload = self.get(path, actor)
                keys = self.keys_in(payload)

                for hidden in ("logo_ruta", "storage_id", "storage_config", "columna_nueva_sin_clasificar"):
                    self.assertNotIn(hidden, keys, f"{actor['usuario_id']} {path}")

    def test_un_admin_no_recibe_organizaciones_ni_catalogos_ajenos(self):
        _, _, orgs = self.get("/organizations", ADMIN_A)
        status_catalogs, _, _ = self.get("/catalogs?organization_id=orgB", ADMIN_A)
        status_detail, _, _ = self.get("/catalogs/c9", ADMIN_A)
        status_schema, _, _ = self.get("/catalogs/c9/schema", ADMIN_A)

        self.assertEqual([o["organizacion_id"] for o in orgs["data"]], [A])
        self.assertEqual((status_catalogs, status_detail, status_schema), (403, 403, 403))
        self.assertNotIn("Mena", json.dumps(orgs))

    def test_admin_en_una_organizacion_y_viewer_en_otra_recibe_tecnica_solo_de_la_primera(self):
        _, _, orgs = self.get("/organizations", MIXED)
        by_id = {o["organizacion_id"]: o for o in orgs["data"]}

        self.assertIn("proyecto_bigquery", by_id[A])
        self.assertNotIn("proyecto_bigquery", by_id[B])
        _, _, catalogs = self.get("/catalogs?organization_id=orgB", MIXED)
        self.assertEqual(set(catalogs["data"][0]), set(vis.CATALOG_FUNCTIONAL) - {"campo_nombre_imagen", "campo_fecha_inicio"})


class ErrorsDoNotLeak(HttpCase):
    SECRET_MESSAGES = (
        "404 Not found: Dataset base-maestra-gn:raw_catalogos was not found in location US; table base-maestra-huerpel.raw_catalogos.personal_huerpel",
        "Access Denied: Table base-maestra-huerpel:raw_catalogos.personal_huerpel: User does not have bigquery.tables.getData permission",
        "550 /public_html/Fotos/Huerpel/APV/ana.png: no such file on ftp.interno",
        "SELECT * FROM `base-maestra-gn.catalog_manager.usuarios` job_id=job_abc123 catalog_manager",
    )

    def assertGeneric(self, status, text):
        self.assertIn(status, (500, 503))
        lowered = text.lower()

        for token in FORBIDDEN_TOKENS + ("job_abc123", "bigquery.tables", "select *", "traceback"):
            self.assertNotIn(token.lower(), lowered, token)

    def test_errores_de_bigquery_o_ftp_no_llegan_a_viewer_ni_editor(self):
        errors = [Exception(m) for m in self.SECRET_MESSAGES] + [
            google_exceptions.NotFound(self.SECRET_MESSAGES[0]), google_exceptions.Forbidden(self.SECRET_MESSAGES[1]),
            google_exceptions.BadRequest(self.SECRET_MESSAGES[3]), google_exceptions.ServiceUnavailable(self.SECRET_MESSAGES[0]),
            OSError(self.SECRET_MESSAGES[2]),
        ]

        for actor in (VIEWER, EDITOR):
            for error in errors:
                with self.subTest(actor=actor["usuario_id"], error=type(error).__name__):
                    self.service.error = error

                    with self.assertLogs("app.utils.error_handling", level="ERROR") as logs:
                        status, text, _ = self.get("/catalogs/c1/records", actor)

                    self.assertGeneric(status, text)
                    # El detalle tecnico sigue disponible, solo, en el log interno del servidor.
                    self.assertIsNotNone(logs.records[0].exc_info)

    def test_el_mensaje_generico_es_funcional(self):
        self.service.error = Exception(self.SECRET_MESSAGES[0])

        _, _, payload = self.get("/catalogs/c1/records", VIEWER)

        self.assertEqual(payload["detail"], "Ocurrió un error interno")
        self.assertEqual(set(payload), {"detail", "request_id"})

    def test_la_comprobacion_de_imagenes_no_filtra_el_ftp(self):
        organization = {"organizacion_id": A, "ruta_ftp_base": "/public_html/Fotos/Huerpel/"}
        record = {"NOMBRE": "Ana", "FOTO": "ana.png"}
        fields = [{"nombre_campo": "FOTO", "tipo": "IMAGEN"}]

        with mock.patch.object(images_routes, "catalog_service", mock.Mock(
                get_organization=lambda org: organization, get_catalog_fields=lambda cid: fields, get_record=lambda **kw: record,
                get_catalog=lambda cid: self.service.get_catalog(cid))), \
                mock.patch.object(images_routes.ftp_service, "file_exists", side_effect=OSError(self.SECRET_MESSAGES[2])):
            with self.assertLogs("app.utils.error_handling", level="ERROR"):
                status, text, _ = self.get("/images/catalogs/c1/records/r1/exists?field_name=FOTO", VIEWER)

        self.assertGeneric(status, text)

    def test_sin_almacenamiento_configurado_el_mensaje_no_habla_de_ftp(self):
        organization = {"organizacion_id": A, "ruta_ftp_base": None}
        self.service.catalogs["c1"]["ruta_imagenes"] = None

        with mock.patch.object(images_routes, "catalog_service", mock.Mock(
                get_organization=lambda org: organization, get_catalog_fields=lambda cid: [{"nombre_campo": "FOTO", "tipo": "IMAGEN"}],
                get_record=lambda **kw: {"FOTO": "ana.png"}, get_catalog=lambda cid: self.service.get_catalog(cid))):
            status, text, payload = self.get("/images/catalogs/c1/records/r1/exists?field_name=FOTO", VIEWER)

        self.assertEqual(status, 400)
        self.assertEqual(payload["detail"], "La organizacion no tiene almacenamiento de imagenes configurado")
        self.assertNotIn("ftp", text.lower())

    def test_los_mensajes_de_validacion_de_la_importacion_son_funcionales(self):
        import re

        source = (ROOT / "backend" / "app" / "services" / "catalog_import_service.py").read_text(encoding="utf-8")
        messages = re.findall(r'detail=\(?\s*f?"([^"]+)"', source)

        self.assertTrue(messages)
        for message in messages:
            for token in ("dataset", "base-maestra", "raw_catalogos", "job", "query"):
                self.assertNotIn(token, message.lower(), message)

        from app.services.catalog_import_service import MSG_CHUNK_FAILED, chunk_error_message

        self.assertEqual(chunk_error_message(Exception(self.SECRET_MESSAGES[0])), MSG_CHUNK_FAILED)


class ExportHasNoInfrastructure(RouteBase):
    def test_la_exportacion_solo_contiene_los_datos_del_catalogo(self):
        sensitive = raw_catalog("c1", "orgA") | {"catalogo_id": CAT}

        with mock.patch.object(catalogs_routes.catalog_service, "get_catalog", lambda cid: dict(sensitive)):
            for role in ("VIEWER", "EDITOR"):
                for fmt in ("csv", "xlsx"):
                    with self.subTest(role=role, format=fmt):
                        response = self.export(export_user(role), format=fmt)
                        content = response.body.decode("utf-8-sig") if fmt == "csv" else self.workbook_text(response.body)
                        headers = json.dumps(dict(response.headers)).lower()

                        for token in FORBIDDEN_TOKENS:
                            self.assertNotIn(token.lower(), content.lower(), token)
                            self.assertNotIn(token.lower(), headers, token)

    @staticmethod
    def workbook_text(data):
        import io

        from openpyxl import load_workbook

        sheet = load_workbook(io.BytesIO(data)).active

        return "\n".join(",".join(str(cell.value) for cell in row) for row in sheet.iter_rows())


class LegacyRolesPage(unittest.TestCase):
    """Pagina antigua de roles (solo SUPER_ADMIN): las acciones pasan por el servicio central; no se crean VIEWER/EDITOR sin catalogos."""

    def setUp(self):
        self.repo = MemoryRepo()
        self.events = []
        app.dependency_overrides[get_current_user] = lambda: SUPER
        rl.rate_limiter.reset()

        for patcher in (mock.patch.object(users_routes, "access_service", AccessService(self.repo)),
                        mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((action.value, kw)))):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def call(self, method, path, body=None):
        headers = [("content-type", "application/json")] if body is not None else []
        status, _, payload = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, json.loads(payload or b"null")

    def test_no_se_puede_crear_viewer_ni_editor_por_la_ruta_antigua(self):
        before = (len(self.repo.uo), len(self.repo.uc), len(self.repo.users))

        for rol in ("VIEWER", "viewer", "EDITOR", "Editor"):
            for email in ("rh@x.mx", "nueva@x.mx"):
                with self.subTest(rol=rol, email=email):
                    status, payload = self.call("POST", "/users/organizations/orgA/roles", {"email": email, "rol": rol})

                    self.assertEqual((status, payload["detail"]["code"]), (400, "USE_ACCESS_ADMIN"))

        self.assertEqual((len(self.repo.uo), len(self.repo.uc), len(self.repo.users)), before)
        self.assertEqual(self.events, [])

    def test_ninguna_concesion_antigua_deja_un_viewer_o_editor_efectivo_sin_catalogos(self):
        for rol in ("viewer", "editor", "admin", "ADMIN", "SUPER_ADMIN", "x"):
            self.call("POST", "/users/organizations/orgA/roles", {"email": "rh@x.mx", "rol": rol})

        for usuario in self.repo.users:
            for assignment in self.repo.roles_for(usuario):
                if assignment["rol"] in ("VIEWER", "EDITOR"):
                    self.assertTrue([g for g in self.repo.grants_for(usuario) if g["organizacion_id"] == assignment["organizacion_id"]],
                                    f"{usuario}: {assignment}")

    def test_admin_se_concede_por_el_servicio_central(self):
        status, payload = self.call("POST", "/users/organizations/orgA/roles", {"email": "RH@X.mx", "rol": "admin"})

        self.assertEqual((status, payload["status"], payload["rol_existente"], payload["usuario_pendiente"]), (200, "ok", False, False))
        self.assertEqual(self.repo.uo_for("u-rh", "orgA")[0]["rol"], "ADMIN")
        self.assertEqual([action for action, _ in self.events], ["ORG_ROLE_GRANTED"])

    def test_una_persona_nueva_se_pre_registra_y_recibe_admin(self):
        created = []

        def create(email):
            self.repo.add_user("u-new", email)
            created.append(email)

            return {"usuario_id": "u-new", "email": email, "nombre": email, "activo": True}

        # Sin las tablas del perfil la ruta antigua sigue pre-registrando; con ellas el alta pide los datos obligatorios en Accesos.
        from app.services.access_service import access_service

        with mock.patch("app.services.access_service.auth_service.create_pending_user", create), \
                mock.patch.object(access_service.profiles, "available", return_value=False):
            status, payload = self.call("POST", "/users/organizations/orgA/roles", {"email": "  Nueva@Grupo.mx ", "rol": "admin"})

        self.assertEqual((status, payload["usuario_pendiente"]), (200, True))
        self.assertIn("aun no ha iniciado sesion", payload["message"])
        self.assertEqual(created, ["nueva@grupo.mx"])
        self.assertEqual([action for action, _ in self.events], ["USER_CREATED", "ORG_ROLE_GRANTED"])

    def test_pasar_a_admin_desde_viewer_da_de_baja_las_asignaciones_de_catalogo(self):
        status, payload = self.call("POST", "/users/organizations/orgA/roles", {"email": "both@x.mx", "rol": "ADMIN"})

        self.assertEqual((status, payload["rol_existente"]), (200, True))
        self.assertEqual(self.repo.uo_for("u-both", "orgA")[0]["rol"], "ADMIN")
        self.assertEqual(self.repo.active_uc("u-both", "orgA"), [], "el mismo comportamiento que en /accesos")
        # El rol es unico por persona: ascenderla aplica a todas sus organizaciones, con un evento por cada una.
        self.assertEqual((self.repo.uo_for("u-both", "orgB")[0]["rol"], self.repo.active_uc("u-both", "orgB")), ("ADMIN", []))
        self.assertEqual([action for action, _ in self.events], ["ORG_ROLE_CHANGED", "ORG_ROLE_CHANGED"])

    def test_correo_invalido(self):
        for email in ("", "sin-arroba", "a@b"):
            status, payload = self.call("POST", "/users/organizations/orgA/roles", {"email": email, "rol": "ADMIN"})

            self.assertEqual((status, payload["detail"]["code"]), (400, "INVALID_EMAIL"))

    def test_revocar_por_la_ruta_antigua_desactiva_vinculo_y_catalogos(self):
        uo = self.repo.uo_for("u-both", "orgB")[0]["usuario_organizacion_id"]

        status, _ = self.call("DELETE", f"/users/roles/{uo}")

        self.assertEqual(status, 200)
        self.assertEqual(self.repo.uo_for("u-both", "orgB"), [])
        self.assertEqual(self.repo.active_uc("u-both", "orgB"), [])
        self.assertEqual([action for action, _ in self.events], ["ORG_ROLE_REVOKED"])

    def test_la_ruta_antigua_hereda_la_proteccion_del_ultimo_admin(self):
        uo = self.repo.uo_for("u-admin-a", "orgA")[0]["usuario_organizacion_id"]

        status, payload = self.call("DELETE", f"/users/roles/{uo}")

        self.assertEqual((status, payload["detail"]["code"]), (409, "LAST_ADMIN"))
        self.assertEqual(len(self.repo.uo_for("u-admin-a", "orgA")), 1)

    def test_las_rutas_antiguas_no_usan_el_modelo_anterior(self):
        source = (ROOT / "backend" / "app" / "routes" / "users.py").read_text(encoding="utf-8")

        self.assertIn("access_service.assign_admin_by_email", source)
        self.assertIn("access_service.revoke_organization", source)
        for old in ("assign_role", "revoke_role", "get_role_assignment"):
            self.assertNotIn(old, source)


class Docs(unittest.TestCase):
    def test_la_matriz_esta_documentada(self):
        text = (ROOT / "docs" / "visibilidad-infraestructura.md").read_text(encoding="utf-8")

        for needle in ("BigQuery project", "Dataset", "Physical table", "FTP path", "Internal logo path", "Functional catalog fields", "VIEWER", "EDITOR",
                       "ADMIN", "SUPER_ADMIN", "serialize_organization", "serialize_catalog", "can_view_infrastructure_metadata", "ADMIN_TECHNICAL",
                       "INTERNAL_ONLY", "PUBLIC_FUNCTIONAL", "Administrar desde Accesos", "/organizations/[organizationId]/roles"):
            self.assertIn(needle, text)

    def test_las_rutas_serializan_por_la_capa_central(self):
        for name, needles in (("organizations.py", ("serialize_organizations",)), ("catalogs.py", ("serialize_catalog(", "serialize_catalogs("))):
            source = (ROOT / "backend" / "app" / "routes" / name).read_text(encoding="utf-8")

            for needle in needles:
                self.assertIn(needle, source, name)

    def test_las_rutas_no_quitan_campos_a_mano(self):
        for path in (ROOT / "backend" / "app" / "routes").glob("*.py"):
            text = path.read_text(encoding="utf-8")

            for pattern in (".pop(\"proyecto_bigquery", ".pop('proyecto_bigquery", "del organization[", "del catalog["):
                self.assertNotIn(pattern, text, path.name)


if __name__ == "__main__":
    unittest.main()

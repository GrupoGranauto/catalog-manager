"""Autorizacion por catalogo (segundo nivel de A-17): USUARIO -> ORGANIZACION -> CATALOGO.

    SUPER_ADMIN  todas las organizaciones, todos los catalogos
    ADMIN        sus organizaciones, todos los catalogos de esas organizaciones (sin asignaciones)
    VIEWER       sus organizaciones, SOLO los catalogos asignados (solo lectura)
    EDITOR       sus organizaciones, SOLO los catalogos asignados (capacidades de EDITOR)

Se prueba la regla pura (`authorize_catalog`), las rutas reales por ASGI (listados y operaciones con un catalogo no asignado), la
consulta de catalogos efectivos, el gate de plataforma y la invalidacion. Sin red.

    python -m unittest discover -s tests -v
"""

import inspect
import re
import unittest
from pathlib import Path
from unittest import mock

from test_auth_security import AuthBase, FakeClient, FakeJob, call_api, make_token, mod, user_row
from test_authorization import CATALOGS, EXPECTED, ROUTES, AuthzBase, call
from test_rate_limit import api_routes

from fastapi import HTTPException

from app.main import app
from app.routes import auth as auth_routes
from app.routes import organizations as organizations_routes
from app.utils import authorization as az
from app.utils.auth import get_current_user, require_super_admin
from app.utils.authorization import Permission, authorize_catalog, authorize_organization, catalog_scope, visible_organization_ids
from app.utils.cache import invalidate_user_access, metadata_cache

ROOT = Path(__file__).resolve().parents[2]
A, B, C = "orgA", "orgB", "orgC"

# Catalogos de las pruebas: c1, c3, c4 son de orgA; c9, c10 de orgB.
CATS = {
    "c1": {"catalogo_id": "c1", "organizacion_id": A, "nombre": "Personal", "campo_nombre_imagen": None, "ruta_imagenes": None},
    "c3": {"catalogo_id": "c3", "organizacion_id": A, "nombre": "Objetivos", "campo_nombre_imagen": None, "ruta_imagenes": None},
    "c4": {"catalogo_id": "c4", "organizacion_id": A, "nombre": "Vacaciones", "campo_nombre_imagen": None, "ruta_imagenes": None},
    "c9": {"catalogo_id": "c9", "organizacion_id": B, "nombre": "Inventario", "campo_nombre_imagen": None, "ruta_imagenes": None},
    "c10": {"catalogo_id": "c10", "organizacion_id": B, "nombre": "Personal B", "campo_nombre_imagen": None, "ruta_imagenes": None},
}


def person(uid, roles=(), grants=(), super_admin=False):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles],
            "catalog_grants": [{"organizacion_id": o, "catalogo_id": c} for o, c in grants]}


SUPER = person("super", super_admin=True)
ADMIN_A = person("admin-a", [(A, "ADMIN")])
VIEWER_A = person("viewer-a", [(A, "VIEWER")], [(A, "c1")])
EDITOR_A = person("editor-a", [(A, "EDITOR")], [(A, "c1")])
MULTI = person("multi", [(A, "VIEWER"), (B, "EDITOR")], [(A, "c1"), (B, "c9"), (B, "c10")])


class FakeCatalogs:
    def __init__(self):
        self.catalogs = CATS

    def get_catalog_organization_id(self, catalog_id):
        if catalog_id not in self.catalogs:
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return self.catalogs[catalog_id]["organizacion_id"]

    def get_catalog(self, catalog_id):
        self.get_catalog_organization_id(catalog_id)

        return dict(self.catalogs[catalog_id])


class RuleCase(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(az, "catalog_service", FakeCatalogs()), mock.patch.object(az.audit_service, "event"),
                        mock.patch.object(az, "emit")):
            patcher.start()
            self.addCleanup(patcher.stop)

        az.rate_limiter.reset()

    def allowed(self, who, catalog, permission=Permission.READ):
        context = authorize_catalog(who, catalog, permission)

        self.assertEqual(context.catalog_id, catalog)

        return context

    def denied(self, who, catalog, permission=Permission.READ, code=None):
        with self.assertRaises(HTTPException) as caught:
            authorize_catalog(who, catalog, permission)

        error = caught.exception
        self.assertEqual(error.status_code, 403)

        if code is not None:
            self.assertEqual(error.detail["code"], code)
        else:
            self.assertEqual(error.detail, az.MSG_DENIED)

        return error


class Matrix(RuleCase):
    def test_super_admin_accede_a_todos_los_catalogos(self):
        for catalog in CATS:
            for permission in Permission:
                if permission in (Permission.IMPORT_FILE,):
                    continue
                self.allowed(SUPER, catalog, permission)

    def test_admin_accede_a_todos_los_catalogos_de_su_organizacion_sin_asignaciones(self):
        self.assertEqual(ADMIN_A["catalog_grants"], [])

        for catalog in ("c1", "c3", "c4"):
            for permission in Permission:
                self.allowed(ADMIN_A, catalog, permission)

    def test_admin_no_accede_a_otra_organizacion(self):
        for catalog in ("c9", "c10"):
            self.denied(ADMIN_A, catalog)

    def test_viewer_lee_y_exporta_solo_el_catalogo_asignado(self):
        self.allowed(VIEWER_A, "c1", Permission.READ)
        self.allowed(VIEWER_A, "c1", Permission.EXPORT)

    def test_viewer_no_accede_a_un_catalogo_no_asignado_de_su_organizacion(self):
        for catalog in ("c3", "c4"):
            self.denied(VIEWER_A, catalog, code=az.CODE_CATALOG_ACCESS_DENIED)

    def test_viewer_conserva_solo_lectura_aun_en_su_catalogo(self):
        for permission in (Permission.WRITE_RECORDS, Permission.IMPORT_RECORDS, Permission.UPLOAD_IMAGE, Permission.MANAGE_FIELDS,
                           Permission.MANAGE_CATALOG):
            self.denied(VIEWER_A, "c1", permission)

    def test_viewer_no_accede_a_otra_organizacion(self):
        for catalog in ("c9", "c10"):
            self.denied(VIEWER_A, catalog)

    def test_editor_hace_lo_de_editor_solo_en_el_catalogo_asignado(self):
        for permission, roles in EXPECTED.items():
            with self.subTest(permission=permission):
                if "EDITOR" in roles:
                    self.allowed(EDITOR_A, "c1", Permission(permission))
                else:
                    self.denied(EDITOR_A, "c1", Permission(permission))

    def test_editor_no_accede_a_un_catalogo_no_asignado(self):
        for permission in (Permission.READ, Permission.WRITE_RECORDS, Permission.IMPORT_RECORDS, Permission.UPLOAD_IMAGE, Permission.EXPORT):
            with self.subTest(permission=permission):
                self.denied(EDITOR_A, "c3", permission, code=az.CODE_CATALOG_ACCESS_DENIED)

    def test_asignacion_inactiva_no_llega_al_usuario_y_se_deniega(self):
        # AuthService solo entrega asignaciones efectivas (ver la prueba de la consulta): una inactiva simplemente no esta.
        sin_asignacion = person("viewer-x", [(A, "VIEWER")], [(A, "c4")])

        self.denied(sin_asignacion, "c1", code=az.CODE_CATALOG_ACCESS_DENIED)
        self.allowed(sin_asignacion, "c4")

    def test_varias_organizaciones_cada_una_con_sus_catalogos(self):
        self.allowed(MULTI, "c1")
        self.denied(MULTI, "c3", code=az.CODE_CATALOG_ACCESS_DENIED)
        self.allowed(MULTI, "c9", Permission.WRITE_RECORDS)
        self.allowed(MULTI, "c10", Permission.IMPORT_RECORDS)
        self.denied(MULTI, "c1", Permission.WRITE_RECORDS)                    # en A es VIEWER

    def test_el_codigo_de_catalogo_no_es_el_de_plataforma(self):
        error = self.denied(VIEWER_A, "c3", code=az.CODE_CATALOG_ACCESS_DENIED)

        self.assertEqual(set(error.detail), {"code", "message"})
        self.assertNotEqual(error.detail["code"], "ACCESS_NOT_AUTHORIZED")
        self.assertEqual(az.CODE_CATALOG_ACCESS_DENIED, "CATALOG_ACCESS_DENIED")


class Integrity(RuleCase):
    def test_una_asignacion_sin_vinculo_de_organizacion_no_autoriza(self):
        huerfano = person("huerfano", roles=[], grants=[(A, "c1")])

        self.denied(huerfano, "c1")

    def test_una_asignacion_no_concede_rol(self):
        self.assertIsNone(az.role_for(person("x", grants=[(A, "c1")]), A))

    def test_una_asignacion_con_organizacion_manipulada_no_autoriza(self):
        # La fila dice organizacion A pero el catalogo c9 es de B: se contrasta con la organizacion REAL del catalogo.
        manipulado = person("manipulado", [(A, "VIEWER")], [(A, "c9")])

        self.denied(manipulado, "c9")

    def test_una_asignacion_con_organizacion_manipulada_tampoco_sirve_si_tiene_rol_en_la_real(self):
        manipulado = person("manipulado", [(A, "VIEWER"), (B, "VIEWER")], [(A, "c9")])

        self.denied(manipulado, "c9")

    def test_duplicados_logicos_no_amplian_permisos(self):
        duplicado = person("dup", [(A, "VIEWER")], [(A, "c1"), (A, "c1"), (A, "c1")])

        self.assertEqual(catalog_scope(duplicado, A), {"c1"})
        self.allowed(duplicado, "c1")
        self.denied(duplicado, "c3", code=az.CODE_CATALOG_ACCESS_DENIED)

    def test_un_catalogo_inexistente_es_404_no_403(self):
        with self.assertRaises(HTTPException) as caught:
            authorize_catalog(VIEWER_A, "no-existe", Permission.READ)

        self.assertEqual(caught.exception.status_code, 404)

    def test_viewer_sin_catalogos_en_la_organizacion_no_pasa_la_autorizacion_de_organizacion(self):
        vacio = person("vacio", [(A, "VIEWER")])

        with self.assertRaises(HTTPException) as caught:
            authorize_organization(vacio, A, Permission.READ)

        self.assertEqual(caught.exception.status_code, 403)

    def test_organizacion_y_catalogo_deben_coincidir_cuando_la_ruta_manda_ambos(self):
        with self.assertRaises(HTTPException):
            authorize_catalog(ADMIN_A, "c1", Permission.READ, organization_id=B)


class Scope(unittest.TestCase):
    def test_alcance_de_catalogos_por_rol(self):
        self.assertIsNone(catalog_scope(SUPER, A))
        self.assertIsNone(catalog_scope(ADMIN_A, A))
        self.assertEqual(catalog_scope(VIEWER_A, A), {"c1"})
        self.assertEqual(catalog_scope(MULTI, B), {"c9", "c10"})
        self.assertEqual(catalog_scope(VIEWER_A, B), set())

    def test_organizaciones_visibles(self):
        sin_catalogos = person("v", [(A, "VIEWER")])
        mixto = person("m", [(A, "ADMIN"), (B, "VIEWER")], [])

        self.assertIsNone(visible_organization_ids(SUPER))
        self.assertEqual(visible_organization_ids(ADMIN_A), {A})
        self.assertEqual(visible_organization_ids(VIEWER_A), {A})
        self.assertEqual(visible_organization_ids(MULTI), {A, B})
        self.assertEqual(visible_organization_ids(sin_catalogos), set())               # nunca una organizacion vacia
        self.assertEqual(visible_organization_ids(mixto), {A})                          # ADMIN de A; en B no tiene catalogos


class ListingRoutes(AuthzBase):
    """GET /catalogs y GET /organizations vistos por la app ASGI real: lo que el backend envia, no lo que React filtre."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(CATALOGS, {k: v for k, v in CATS.items() if k not in CATALOGS})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service.get_catalogs = lambda org, activo=True: [dict(c) for c in CATS.values() if c["organizacion_id"] == org]
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

        orgs = [{"organizacion_id": o, "nombre": o} for o in (A, B, C)]
        patcher = mock.patch.object(organizations_routes.bigquery_service, "query_to_list", lambda query: [dict(o) for o in orgs])
        patcher.start()
        self.addCleanup(patcher.stop)

    def get_json(self, path):
        import json

        status, _, body = call("GET", path)

        return status, json.loads(body)

    def catalogs(self, who, org=A):
        self.actor = who
        status, body = self.get_json(f"/catalogs?organization_id={org}")

        return status, body

    def ids(self, body):
        return [c["catalogo_id"] for c in body["data"]]

    def test_super_admin_recibe_todos(self):
        status, body = self.catalogs(SUPER)

        self.assertEqual((status, self.ids(body)), (200, ["c1", "c3", "c4"]))

    def test_admin_recibe_todos_los_de_su_organizacion(self):
        status, body = self.catalogs(ADMIN_A)

        self.assertEqual((status, self.ids(body)), (200, ["c1", "c3", "c4"]))

    def test_viewer_recibe_solo_los_asignados_y_los_demas_nunca_salen_del_backend(self):
        status, body = self.catalogs(VIEWER_A)

        self.assertEqual((status, self.ids(body), body["total"]), (200, ["c1"], 1))
        text = repr(body)
        for hidden in ("c3", "c4", "Objetivos", "Vacaciones"):
            self.assertNotIn(hidden, text)

    def test_editor_recibe_solo_los_asignados(self):
        editor = person("editor-2", [(A, "EDITOR")], [(A, "c3"), (A, "c4")])

        status, body = self.catalogs(editor)

        self.assertEqual((status, self.ids(body)), (200, ["c3", "c4"]))

    def test_varias_organizaciones_cada_una_muestra_solo_los_suyos(self):
        self.assertEqual(self.ids(self.catalogs(MULTI, A)[1]), ["c1"])
        self.assertEqual(self.ids(self.catalogs(MULTI, B)[1]), ["c9", "c10"])

    def test_otra_organizacion_es_403_y_no_envia_catalogos(self):
        for who in (ADMIN_A, VIEWER_A, EDITOR_A):
            with self.subTest(who=who["usuario_id"]):
                status, body = self.catalogs(who, B)

                self.assertEqual(status, 403)
                self.assertNotIn("data", body)

    def test_viewer_sin_catalogos_en_la_organizacion_recibe_403(self):
        status, body = self.catalogs(person("vacio", [(A, "VIEWER")]), A)

        self.assertEqual(status, 403)
        self.assertNotIn("data", body)

    def test_el_listado_de_inactivos_nunca_le_da_catalogos_a_un_viewer(self):
        self.actor = VIEWER_A
        self.service.get_catalogs = lambda org, activo=True: [] if activo else [dict(CATS["c1"])]

        status, body = self.get_json(f"/catalogs?organization_id={A}&activo=false")

        self.assertEqual(status, 200)
        self.assertEqual(self.ids(body), ["c1"])                # solo si estuviera asignado (las asignaciones solo cubren catalogos activos)

    def capture(self, who, ready, activo="true"):
        self.actor = who
        asked = []
        self.service.catalogs_ready_for_capture = lambda rows: asked.extend(r["catalogo_id"] for r in rows) or set(ready)
        status, body = self.get_json(f"/catalogs?organization_id={A}&activo={activo}&capture=true")

        return status, {c["catalogo_id"]: c["puede_capturar"] for c in body["data"]}, asked

    def test_captura_exige_rol_y_tabla_valida(self):
        self.assertEqual(self.capture(ADMIN_A, ["c1", "c3"])[:2], (200, {"c1": True, "c3": True, "c4": False}))
        self.assertEqual(self.capture(EDITOR_A, [])[1], {c: False for c in self.capture(EDITOR_A, [])[1]})

    def test_captura_solo_comprueba_los_catalogos_asignados(self):
        editor = person("editor-3", [(A, "EDITOR")], [(A, "c3")])

        self.assertEqual(self.capture(editor, ["c1", "c3"]), (200, {"c3": True}, ["c3"]))

    def test_viewer_e_inactivos_nunca_capturan_ni_se_comprueban_tablas(self):
        self.assertEqual(self.capture(VIEWER_A, ["c1"]), (200, {"c1": False}, []))

        status, flags, asked = self.capture(ADMIN_A, ["c1"], activo="false")
        self.assertEqual((status, set(flags.values()), asked), (200, {False}, []))

    def test_sin_capture_el_listado_es_el_de_siempre(self):
        self.assertNotIn("puede_capturar", self.catalogs(ADMIN_A)[1]["data"][0])

    def organizations(self, who):
        self.actor = who
        status, body = self.get_json("/organizations")

        return status, [o["organizacion_id"] for o in body["data"]]

    def test_listado_de_organizaciones_por_rol(self):
        self.assertEqual(self.organizations(SUPER), (200, [A, B, C]))
        self.assertEqual(self.organizations(ADMIN_A), (200, [A]))
        self.assertEqual(self.organizations(VIEWER_A), (200, [A]))
        self.assertEqual(self.organizations(MULTI), (200, [A, B]))

    def test_una_organizacion_sin_catalogos_asignados_no_aparece_para_viewer_ni_editor(self):
        for rol in ("VIEWER", "EDITOR"):
            self.assertEqual(self.organizations(person("sin", [(A, rol)])), (200, []))

    def test_admin_ve_su_organizacion_aunque_no_exista_ninguna_asignacion(self):
        self.assertEqual(self.organizations(person("a", [(C, "ADMIN")])), (200, [C]))

    def test_auth_me_no_expone_los_catalogos_asignados(self):
        self.actor = VIEWER_A
        status, body = self.get_json("/auth/me")

        self.assertEqual(status, 200)
        self.assertNotIn("catalog_grants", body)
        self.assertEqual(body["roles"], VIEWER_A["roles"])


class RealRoutes(AuthzBase):
    """Cada ruta real que recibe un catalogo, con un catalogo NO asignado."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(CATALOGS, {k: v for k, v in CATS.items() if k not in CATALOGS})
        patcher.start()
        self.addCleanup(patcher.stop)

    def catalog_routes(self):
        return [(perm, method, path.replace("/c1", "/c3"), kind) for perm, method, path, kind in ROUTES if "/c1" in path]

    def test_rutas_inventariadas(self):
        permissions = {perm for perm, *_ in self.catalog_routes()}

        # registros, esquema/campos, importacion, exportacion, imagenes y metadatos del catalogo.
        self.assertEqual(permissions, {"READ", "EXPORT", "WRITE_RECORDS", "IMPORT_RECORDS", "UPLOAD_IMAGE", "MANAGE_FIELDS", "MANAGE_CATALOG"})
        self.assertGreaterEqual(len(self.catalog_routes()), 20)

    def test_un_viewer_o_editor_no_asignado_recibe_403_en_todas_las_rutas_sin_tocar_nada(self):
        import json

        for actor in (VIEWER_A, EDITOR_A):
            for permission, method, path, kind in self.catalog_routes():
                with self.subTest(actor=actor["usuario_id"], route=f"{method} {path}"):
                    self.actor = actor
                    self.service.work.clear()

                    status, _, body = call(method, path, kind)
                    detail = json.loads(body)["detail"]

                    self.assertEqual(status, 403)
                    self.assertEqual(self.service.work, [], "un 403 no debe haber tocado BigQuery, FTP ni archivos")
                    self.assertTrue(detail == az.MSG_DENIED or detail.get("code") == az.CODE_CATALOG_ACCESS_DENIED, detail)

    def test_admin_y_super_admin_llegan_al_trabajo_en_el_mismo_catalogo(self):
        for actor in (ADMIN_A, SUPER):
            for permission, method, path, kind in self.catalog_routes():
                with self.subTest(actor=actor["usuario_id"], route=f"{method} {path}"):
                    self.actor = actor

                    self.assertIn(call(method, path, kind)[0], (418, 200))

    def test_el_catalogo_asignado_sigue_funcionando_segun_la_matriz_del_rol(self):
        for permission, method, path, kind in ROUTES:
            if "/c1" not in path:
                continue

            for actor, role in ((VIEWER_A, "VIEWER"), (EDITOR_A, "EDITOR")):
                with self.subTest(actor=role, route=f"{method} {path}"):
                    self.actor = actor
                    status = call(method, path, kind)[0]

                    if role in EXPECTED[permission]:
                        self.assertIn(status, (418, 200))
                    else:
                        self.assertEqual(status, 403)

    def test_toda_ruta_con_catalogo_pasa_por_authorize_catalog(self):
        checked = 0

        for route, _ in api_routes():
            if "{catalog_id}" not in route.path:
                continue

            exempt = any(dep.call is require_super_admin for dep in route.dependant.dependencies)
            source = inspect.getsource(route.endpoint)

            self.assertTrue(exempt or "authorize_catalog(" in source, f"{sorted(route.methods)} {route.path}")
            checked += 1

        self.assertGreaterEqual(checked, 20)

    def test_ninguna_ruta_autoriza_solo_con_la_organizacion_del_cliente(self):
        for name in ("catalogs.py", "images.py"):
            source = (ROOT / "backend" / "app" / "routes" / name).read_text(encoding="utf-8")

            self.assertNotIn("role_for(", source, name)
            self.assertNotIn("catalog_grants", source, name)


class EffectiveGrantsQuery(AuthBase):
    """Las condiciones de integridad viven en la consulta de catalogos efectivos."""

    def sql(self):
        recorded = []

        class Recording(FakeClient):
            def query(inner, sql, job_config=None):           # noqa: N805
                recorded.append(" ".join(sql.split()))

                return FakeJob([])

        with mock.patch.object(mod.bigquery_service, "client", Recording()):
            mod.auth_service.get_user_catalog_grants("u1")

        return recorded[0]

    def test_todas_las_condiciones_de_integridad(self):
        sql = self.sql()

        for needle in (
            "uc.activo = TRUE",                                                   # asignacion activa
            "uo.activo = TRUE",                                                   # vinculo de organizacion activo
            "UPPER(uo.rol) IN ('VIEWER', 'EDITOR')",                             # la tabla nunca concede rol; ADMIN no pasa por aqui
            "uo.usuario_id = uc.usuario_id",
            "uo.organizacion_id = uc.organizacion_id",                            # mismo usuario y organizacion que la asignacion
            "o.activo = TRUE",                                                    # organizacion activa
            "c.activo = TRUE",                                                    # catalogo activo
            "c.organizacion_id = uc.organizacion_id",                             # el catalogo pertenece realmente a esa organizacion
            "c.catalogo_id = uc.catalogo_id",
            "SELECT DISTINCT",                                                    # duplicados logicos: una sola vez
            "WHERE uc.usuario_id = @usuario_id",
        ):
            self.assertIn(needle, sql)

        self.assertEqual(len(re.findall(r"\bJOIN\b", sql)), 3)

    def test_usa_parametros_y_no_concatena_el_usuario(self):
        self.assertIn("@usuario_id", self.sql())
        self.assertNotIn("u1", self.sql())


class GateAndRevocation(AuthBase):
    def denied(self, **overrides):
        error = self.assertStatus(403, **overrides)
        self.assertEqual(error.detail, mod.FORBIDDEN_DETAIL)

    def test_el_ultimo_catalogo_revocado_corta_el_acceso_en_la_siguiente_peticion(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "VIEWER"}]
        self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}]
        token = make_token()

        self.assertEqual(len(self.resolve(token)["catalog_grants"]), 1)

        self.client.grants = []                       # se revoca el ultimo catalogo
        self.resolve(token)                           # control: sin invalidar, la identidad cacheada sigue (hasta 60 s)
        invalidate_user_access(user_row()["usuario_id"])

        self.denied(token=token)

    def test_con_acceso_en_otra_organizacion_la_revocacion_no_lo_saca(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "VIEWER"}, {"organizacion_id": "orgB", "rol": "EDITOR"}]
        self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}, {"organizacion_id": "orgB", "catalogo_id": "c9"}]
        token = make_token()
        self.resolve(token)

        self.client.grants = [{"organizacion_id": "orgB", "catalogo_id": "c9"}]
        invalidate_user_access()

        self.assertEqual(len(self.resolve(token)["catalog_grants"]), 1)

    def test_con_acceso_solo_por_catalogos_de_una_organizacion_revocada_es_403(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "VIEWER"}, {"organizacion_id": "orgB", "rol": "EDITOR"}]
        self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}]               # orgB no tiene catalogos
        token = make_token()
        self.resolve(token)

        self.client.grants = []
        invalidate_user_access()

        self.denied(token=token)

    def test_un_admin_no_depende_de_las_asignaciones(self):
        self.client.roles = [{"organizacion_id": "orgA", "rol": "ADMIN"}]
        self.client.grants = []

        self.assertEqual(len(self.resolve()["roles"]), 1)

    def test_invalidate_user_access_vacia_la_cache_de_identidad(self):
        token = make_token()
        self.resolve(token)
        queries = len(self.client.queries)
        self.resolve(token)
        self.assertEqual(len(self.client.queries), queries)

        invalidate_user_access()
        self.resolve(token)

        self.assertGreater(len(self.client.queries), queries)

    def test_cambiar_el_estado_de_un_catalogo_invalida_las_concesiones_efectivas(self):
        source = (ROOT / "backend" / "app" / "services" / "catalog_service.py").read_text(encoding="utf-8")

        for name in ("deactivate_catalog", "reactivate_catalog", "approve_permanent_deletion"):
            self.assertRegex(source, rf"@invalidates_users\n    @invalidates_metadata\n    def {name}\(")

    def test_no_hay_funciones_que_escriban_asignaciones_todavia(self):
        source = (ROOT / "backend" / "app" / "services" / "auth_service.py").read_text(encoding="utf-8")

        self.assertNotRegex(source, r"(INSERT INTO|UPDATE|DELETE FROM)\s+`[^`]*usuario_catalogo")


class Docs(unittest.TestCase):
    def test_la_documentacion_cubre_la_regla(self):
        text = (ROOT / "docs" / "acceso-catalogos.md").read_text(encoding="utf-8")

        for needle in ("SUPER_ADMIN", "ADMIN", "VIEWER", "EDITOR", "usuario_organizacion", "usuario_catalogo", "authorize_catalog",
                       "GET /catalogs", "ACCESS_NOT_AUTHORIZED", "CATALOG_ACCESS_DENIED",
                       "Un permiso de catálogo nunca sustituye un rol de organización."):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()

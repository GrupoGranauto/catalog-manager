"""A-17: autorizacion central (authorize_organization / authorize_catalog) y matriz de permisos.

Se prueba contra la app ASGI real con las rutas verdaderas. Los servicios se sustituyen por un doble que
SOLO sabe resolver a que organizacion pertenece cada catalogo y que, para cualquier otra operacion (BigQuery,
FTP, Pillow, parseo de archivos), lanza `Reached` (418): si la respuesta es 418, la autorizacion dejo pasar la
peticion; si es 403, se rechazo ANTES de hacer trabajo caro (el doble confirma que no se toco nada).

La matriz esperada esta escrita aqui a mano e independiente de `ROLE_PERMISSIONS`, para que un error en el
codigo no pase desapercibido.

    python -m unittest discover -s tests -v
"""

import asyncio
import inspect
import json
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.main import app
    from app.routes import admin as admin_routes
    from app.routes import catalogs as catalogs_routes
    from app.routes import me as me_routes
    from app.routes import images as images_routes
    from app.routes import organizations as organizations_routes
    from app.services import access_service as access_mod
    from app.services import branding_service as branding_mod
    from app.services import email_domains as domains_mod
    from app.services import auth_service as auth_mod
    from app.services.audit_service import audit_service
    from app.services.catalog_dataset_service import catalog_dataset_service
    from app.utils import authorization as az
    from app.utils import rate_limit as rl
    from app.routes.access import require_access_admin
    from app.utils.auth import get_current_user, require_super_admin
    from app.utils.authorization import Permission, authorize_catalog, authorize_organization
    from app.utils.cache import user_cache

from test_rate_limit import api_routes

ORG_A, ORG_B = "orgA", "orgB"
CATALOGS = {
    "c1": {"catalogo_id": "c1", "organizacion_id": ORG_A, "campo_nombre_imagen": None, "ruta_imagenes": None},
    "c2": {"catalogo_id": "c2", "organizacion_id": ORG_B, "campo_nombre_imagen": None, "ruta_imagenes": None},
}


def user(uid, roles=(), super_admin=False, grants=()):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles],
            "catalog_grants": [{"organizacion_id": o, "catalogo_id": c} for o, c in grants]}


ACTORS = {
    "VIEWER": user("u-viewer", [(ORG_A, "VIEWER")], grants=[(ORG_A, "c1")]),
    "EDITOR": user("u-editor", [(ORG_A, "EDITOR")], grants=[(ORG_A, "c1")]),
    "ADMIN": user("u-admin", [(ORG_A, "ADMIN")]),
    "SUPER_ADMIN": user("u-super", super_admin=True),
    "SIN_ROL": user("u-norole"),
    "ADMIN_OTRA_ORG": user("u-admin-b", [(ORG_B, "ADMIN")]),
    "ROL_DESCONOCIDO": user("u-weird", [(ORG_A, "ROOT"), (ORG_A, "")]),
}

# Matriz esperada (independiente del codigo).
EXPECTED = {
    "READ": {"VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN"},
    "EXPORT": {"VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN"},
    "WRITE_RECORDS": {"EDITOR", "ADMIN", "SUPER_ADMIN"},
    "IMPORT_RECORDS": {"EDITOR", "ADMIN", "SUPER_ADMIN"},
    "UPLOAD_IMAGE": {"EDITOR", "ADMIN", "SUPER_ADMIN"},
    "IMPORT_FILE": {"ADMIN", "SUPER_ADMIN"},
    "MANAGE_FIELDS": {"ADMIN", "SUPER_ADMIN"},
    "MANAGE_CATALOG": {"ADMIN", "SUPER_ADMIN"},
    "VIEW_HISTORY": {"ADMIN", "SUPER_ADMIN"},
}

# (permiso, metodo, ruta, tipo de cuerpo) de las rutas reales de recursos organizacionales.
ROUTES = [
    ("READ", "GET", "/catalogs?organization_id=orgA", None),
    ("READ", "GET", "/catalogs/c1", None),
    ("READ", "GET", "/catalogs/c1/schema", None),
    ("MANAGE_FIELDS", "GET", "/catalogs/c1/table-status", None),      # administracion de campos: solo ADMIN y SUPER_ADMIN
    ("READ", "GET", "/catalogs/c1/records", None),
    ("READ", "GET", "/catalogs/c1/records/distinct?field=X", None),
    ("READ", "GET", "/catalogs/c1/records/r1", None),
    ("READ", "GET", "/images/catalogs/c1/records/r1/exists?field_name=FOTO", None),
    ("EXPORT", "GET", "/catalogs/c1/export", None),
    ("WRITE_RECORDS", "GET", "/catalogs/c1/record-operations/k1", None),
    ("WRITE_RECORDS", "POST", "/catalogs/c1/record-operations/k1/close", None),
    ("WRITE_RECORDS", "POST", "/catalogs/c1/records", "json"),
    ("WRITE_RECORDS", "PUT", "/catalogs/c1/records/r1", "json"),
    ("WRITE_RECORDS", "DELETE", "/catalogs/c1/records/r1", None),
    ("IMPORT_RECORDS", "GET", "/catalogs/c1/import-template", None),
    ("IMPORT_RECORDS", "POST", "/catalogs/c1/import-records", "file"),
    ("IMPORT_RECORDS", "POST", "/catalogs/preview-file", "preview"),
    ("UPLOAD_IMAGE", "POST", "/images/catalogs/c1/records/r1", "image"),
    ("WRITE_RECORDS", "POST", "/catalogs/c1/records/with-image", "record_image"),
    ("WRITE_RECORDS", "GET", "/catalogs/c1/image-operations/k1", None),
    ("IMPORT_FILE", "POST", "/catalogs/import-file", "import_file"),
    ("MANAGE_FIELDS", "POST", "/catalogs/c1/fields", "json"),
    ("MANAGE_FIELDS", "PUT", "/catalogs/c1/fields/f1", "json"),
    ("MANAGE_FIELDS", "DELETE", "/catalogs/c1/fields/f1", None),
    ("MANAGE_CATALOG", "POST", "/catalogs", "create_catalog"),
    ("MANAGE_CATALOG", "POST", "/catalogs/c1/create-table", None),
    ("MANAGE_CATALOG", "POST", "/catalogs/c1/cancel-pending", None),
    ("MANAGE_CATALOG", "DELETE", "/catalogs/c1", None),
    ("MANAGE_CATALOG", "POST", "/catalogs/c1/reactivate", None),
    ("MANAGE_CATALOG", "POST", "/catalogs/c1/request-deletion", None),
    ("READ", "GET", "/organizations/orgA/logo", None),
    ("MANAGE_CATALOG", "PUT", "/organizations/orgA/logo", "logo"),
    ("MANAGE_CATALOG", "DELETE", "/organizations/orgA/logo", None),
]

# Rutas que solo puede usar SUPER_ADMIN (require_super_admin): ningun rol de organizacion, ni ADMIN.
SUPER_ONLY = [
    ("POST", "/catalogs/c1/approve-deletion", "json"),
    ("DELETE", "/catalogs/c1/deletion-request", None),
    ("GET", "/users/organizations/orgA/roles", None),
    ("POST", "/users/organizations/orgA/roles", "json"),
    ("DELETE", "/users/roles/uo-1", None),
    ("GET", "/users/organizations/orgA/audit", None),
    ("POST", "/organizations", "json"),
    ("PUT", "/organizations/orgA", "json"),
    ("GET", "/admin/deletion-requests", None),
]


class Reached(HTTPException):
    def __init__(self):
        super().__init__(status_code=418, detail="reached")


class GuardedCatalogService:
    """Solo resuelve la organizacion de cada catalogo; todo lo demas es trabajo caro y lanza Reached."""

    def __init__(self):
        self.resolutions = []
        self.work = []

    def get_catalog(self, catalog_id):
        self.resolutions.append(catalog_id)

        if catalog_id not in CATALOGS:
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return dict(CATALOGS[catalog_id])

    def get_catalog_organization_id(self, catalog_id):
        return self.get_catalog(catalog_id)["organizacion_id"]

    def __getattr__(self, name):
        def work(*args, **kwargs):
            self.work.append(name)
            raise Reached()

        return work


def multipart(fields=None):
    parts = [f'--xyz\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in (fields or {}).items()]
    parts.append('--xyz\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n'
                 "Content-Type: text/csv\r\n\r\nA,B\r\n1,2\r\n--xyz--\r\n")

    return [("content-type", "multipart/form-data; boundary=xyz")], "".join(parts).encode()


GENERIC_JSON = {"nombre": "n", "codigo": "c", "proyecto_bigquery": "p", "dataset_catalogos": "d", "email": "a@grupogranauto.mx",
                "rol": "VIEWER", "nombre_campo": "X", "etiqueta": "E", "tipo": "STRING", "orden": 1, "obligatorio": False}


def body_for(kind, organization=ORG_A):
    if kind == "json":
        return [("content-type", "application/json")], json.dumps(GENERIC_JSON).encode()
    if kind == "objective":          # CAT-OBJETIVOS: un cuerpo que satisface a cualquiera de sus modelos (las claves sobrantes se ignoran)
        return [("content-type", "application/json")], json.dumps({
            "organizacion_id": organization, "nombre": "n", "dataset": "d", "configuracion": {}, "usuarios": [], "usuario_id": "u", "capacidades": [], "tabla": "",
            "base_version": 0, "changes": [], "draft_version": 1, "digest": "0" * 64, "reason": "r",
            "cell": {"period": "p", "block": "b", "members": ["m"], "indicator": "i"}}).encode()
    if kind == "create_catalog":
        return [("content-type", "application/json")], json.dumps(
            {"organizacion_id": organization, "nombre": "n", "tabla_bigquery": "t"}).encode()
    if kind == "file":
        return multipart()
    if kind == "preview":
        return multipart({"organization_id": organization})
    if kind == "import_file":
        return multipart({"organization_id": organization, "nombre": "n", "tabla_bigquery": "t"})
    if kind == "image":
        return multipart({"field_name": "FOTO"})
    if kind == "record_image":
        return multipart({"data": "{}"})
    if kind == "logo":
        return [("content-type", "multipart/form-data; boundary=xyz")], (
            b'--xyz\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\nContent-Type: image/png\r\n\r\nPNG\r\n--xyz--\r\n')

    return [], b""


async def arequest(method, path, headers=(), body=b""):
    path, _, query = path.partition("?")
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


def call(method, path, kind=None, organization=ORG_A):
    headers, body = body_for(kind, organization)

    return asyncio.run(arequest(method, path, headers=headers, body=body))


class AuthzBase(unittest.TestCase):
    def setUp(self):
        self.actor = ACTORS["VIEWER"]
        self.service = GuardedCatalogService()
        self.events = []
        app.dependency_overrides[get_current_user] = lambda: self.actor
        rl.rate_limiter.reset()
        user_cache.clear()

        reached = HTTPException
        patchers = [
            mock.patch.object(catalogs_routes, "catalog_service", self.service),
            mock.patch.object(catalogs_routes, "temporal_service", self.service),            # H-B: operaciones de historial por vigencia = trabajo caro
            mock.patch.object(admin_routes, "catalog_service", self.service),
            mock.patch.object(images_routes, "catalog_service", self.service),
            mock.patch.object(az, "catalog_service", self.service),
            mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((actor, action, kw))),
            # El trabajo caro de las rutas (archivos, FTP, Pillow, importacion/exportacion) tambien es "Reached".
            mock.patch.object(catalogs_routes, "read_import_upload", side_effect=Reached),
            mock.patch.object(images_routes, "ftp_service", self.service),
            mock.patch.object(images_routes, "process_uploaded_image", side_effect=Reached),
            mock.patch.object(images_routes, "read_upload_limited", side_effect=Reached),
            mock.patch.object(catalogs_routes, "catalog_import_service", self.service),
            mock.patch.object(catalogs_routes, "catalog_export_service", self.service),
            mock.patch.object(me_routes, "user_profile_service", self.service),            # perfil propio: leer o guardar = trabajo
            mock.patch.object(admin_routes, "user_lifecycle_service", self.service),
            mock.patch.object(catalogs_routes, "saved_filters", self.service),                  # filtros guardados: leer o guardar la metadata = trabajo
            mock.patch.object(catalogs_routes, "ftp_service", self.service),
            mock.patch.object(access_mod.access_service, "revoke_organization", side_effect=Reached),
            mock.patch.object(access_mod.access_service, "assign_admin_by_email", side_effect=Reached),
            mock.patch.object(organizations_routes, "read_upload_limited", side_effect=Reached),
            mock.patch.object(organizations_routes, "catalog_service", self.service),   # F-B: opciones de dataset (get_organization = trabajo caro)
            mock.patch.object(catalog_dataset_service, "validate_organization_write", side_effect=Reached),   # D13: validar la config BigQuery es trabajo caro
            mock.patch.object(branding_mod.branding_service, "read", side_effect=Reached),
            mock.patch.object(branding_mod.branding_service, "save", side_effect=Reached),
            mock.patch.object(branding_mod.branding_service, "remove", side_effect=Reached),
            mock.patch.object(domains_mod.email_domain_service, "list_domains", side_effect=Reached),
            mock.patch.object(domains_mod.email_domain_service, "create_domain", side_effect=Reached),
            mock.patch.object(domains_mod.email_domain_service, "update_domain", side_effect=Reached),
            mock.patch.object(domains_mod.email_domain_service, "disable_domain", side_effect=Reached),
            mock.patch.object(users_service(), "list_organization_roles", side_effect=Reached),
            mock.patch.object(audit_service, "list_events", side_effect=Reached),
            mock.patch.object(catalogs_routes, "record_operation_status", side_effect=Reached),     # E2: consultar jobs de BigQuery es trabajo caro
            mock.patch.object(catalogs_routes, "close_record_operation", side_effect=Reached),     # E2-5: cerrar una operacion tambien es trabajo de BigQuery
        ]
        del reached

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def as_actor(self, name):
        self.actor = ACTORS[name]


def users_service():
    return auth_mod.auth_service


def rejection_events(events):
    return [e for e in events if e[1].value == "ACCESS_REJECTED"]


# ---------------------------------------------------------------------------
# 1) Modelo
# ---------------------------------------------------------------------------
class PermissionModel(unittest.TestCase):
    def test_matriz_de_permisos_coincide_con_la_esperada_para_cada_rol(self):
        for permission, roles in EXPECTED.items():
            for role in ("VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN"):
                with self.subTest(permission=permission, role=role):
                    self.assertEqual(az.can(role, Permission(permission)), role in roles)

    def test_sin_rol_nada(self):
        for permission in Permission:
            self.assertFalse(az.can(None, permission))

    def test_cada_permiso_esta_en_la_matriz_esperada(self):
        self.assertEqual({p.value for p in Permission}, set(EXPECTED))

    def test_role_for(self):
        self.assertEqual(az.role_for(ACTORS["SUPER_ADMIN"], "cualquiera"), "SUPER_ADMIN")
        self.assertEqual(az.role_for(ACTORS["EDITOR"], ORG_A), "EDITOR")
        self.assertIsNone(az.role_for(ACTORS["EDITOR"], ORG_B))
        self.assertIsNone(az.role_for(ACTORS["ROL_DESCONOCIDO"], ORG_A))
        self.assertIsNone(az.role_for(user("x"), ORG_A))

    def test_varias_filas_en_la_misma_organizacion_gana_la_de_mas_permisos(self):
        both = user("u", [(ORG_A, "VIEWER"), (ORG_A, "ADMIN")])

        self.assertEqual(az.role_for(both, ORG_A), "ADMIN")

    def test_el_rol_en_minusculas_de_la_base_se_normaliza(self):
        self.assertEqual(az.role_for(user("u", [(ORG_A, "editor")]), ORG_A), "EDITOR")

    def test_authorize_organization_devuelve_el_contexto_validado(self):
        ctx = authorize_organization(ACTORS["EDITOR"], ORG_A, Permission.WRITE_RECORDS)

        self.assertEqual((ctx.organization_id, ctx.role, ctx.permission), (ORG_A, "EDITOR", Permission.WRITE_RECORDS))


# ---------------------------------------------------------------------------
# 2) Matriz sobre las rutas reales (ASGI)
# ---------------------------------------------------------------------------
class RoleMatrixOnRealRoutes(AuthzBase):
    def test_cada_rol_en_cada_ruta_real_segun_la_matriz(self):
        for permission, method, path, kind in ROUTES:
            for role in ACTORS:
                with self.subTest(route=f"{method} {path}", role=role):
                    self.as_actor(role)
                    self.service.work.clear()
                    self.events.clear()

                    with self.assertLogs("app", level="DEBUG") if False else _null():
                        status, _, _ = call(method, path, kind)

                    allowed = role in EXPECTED[permission]

                    if allowed:
                        # Paso la autorizacion: la ruta siguio (418 = llego al trabajo; 200 = la ruta no tenia mas).
                        self.assertIn(status, (418, 200), f"{role} {method} {path}")
                    else:
                        self.assertEqual(status, 403, f"{role} {method} {path}")

                    if not allowed:
                        self.assertEqual(self.service.work, [], "un 403 no debe haber tocado BigQuery/FTP/Pillow/archivos")

    def test_rutas_solo_super_admin_ni_siquiera_admin_de_organizacion(self):
        for method, path, kind in SUPER_ONLY:
            for role in ("VIEWER", "EDITOR", "ADMIN", "SIN_ROL", "ADMIN_OTRA_ORG"):
                with self.subTest(route=f"{method} {path}", role=role):
                    self.as_actor(role)
                    self.service.work.clear()

                    status, _, body = call(method, path, kind)

                    self.assertEqual(status, 403)
                    self.assertEqual(self.service.work, [])

            with self.subTest(route=f"{method} {path}", role="SUPER_ADMIN"):
                self.as_actor("SUPER_ADMIN")

                self.assertIn(call(method, path, kind)[0], (418, 200))

    def test_las_rutas_super_admin_usan_require_super_admin(self):
        by_path = {(m, r.path): [d.call for d in r.dependant.dependencies] for r, _ in api_routes() for m in r.methods}

        for method, path, _ in SUPER_ONLY:
            template = path
            matches = [calls for (m, p), calls in by_path.items() if m == method and _same(p, template)]

            self.assertTrue(matches, f"{method} {path}")
            self.assertTrue(any(require_super_admin in calls for calls in matches), f"{method} {path}")


def _same(template, concrete):
    t, c = template.strip("/").split("/"), concrete.strip("/").split("/")

    return len(t) == len(c) and all(a == b or a.startswith("{") for a, b in zip(t, c))


class _null:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


# ---------------------------------------------------------------------------
# 3) IDOR: otra organizacion, otro catalogo, intercambio de ids, suplantacion por cuerpo
# ---------------------------------------------------------------------------
class IdorProtection(AuthzBase):
    ORG_B_ROUTES = [(p, m, path.replace("/c1", "/c2"), kind) for p, m, path, kind in ROUTES if "/c1" in path]

    def test_rol_valido_en_org_a_no_opera_el_catalogo_de_org_b_con_ningun_permiso(self):
        for permission, method, path, kind in self.ORG_B_ROUTES:
            for role in ("VIEWER", "EDITOR", "ADMIN"):
                with self.subTest(route=f"{method} {path}", role=role):
                    self.as_actor(role)
                    self.service.work.clear()

                    self.assertEqual(call(method, path, kind)[0], 403)
                    self.assertEqual(self.service.work, [])

    def test_cambiar_solo_el_catalog_id_de_una_peticion_legitima(self):
        self.as_actor("ADMIN")

        self.assertEqual(call("GET", "/catalogs/c1/schema")[0], 418)                 # su catalogo
        self.assertEqual(call("GET", "/catalogs/c2/schema")[0], 403)                 # el de otra organizacion

    def test_cambiar_solo_el_organization_id(self):
        self.as_actor("ADMIN")

        self.assertEqual(call("GET", f"/catalogs?organization_id={ORG_A}")[0], 418)
        self.assertEqual(call("GET", f"/catalogs?organization_id={ORG_B}")[0], 403)
        self.assertEqual(call("POST", "/catalogs", "create_catalog", organization=ORG_A)[0], 418)
        self.assertEqual(call("POST", "/catalogs", "create_catalog", organization=ORG_B)[0], 403)
        self.assertEqual(call("POST", "/catalogs/preview-file", "preview", organization=ORG_B)[0], 403)
        self.assertEqual(call("POST", "/catalogs/import-file", "import_file", organization=ORG_B)[0], 403)

    def test_el_cuerpo_no_cambia_la_organizacion_ni_el_rol(self):
        self.as_actor("VIEWER")
        spoof = json.dumps({"organization_id": ORG_A, "organizacion_id": ORG_A, "catalog_id": "c1", "role": "SUPER_ADMIN",
                            "is_super_admin": True, "rol": "ADMIN"}).encode()

        for method, path in (("POST", "/catalogs/c1/records"), ("PUT", "/catalogs/c1/records/r1"),
                             ("POST", "/catalogs/c1/fields"), ("POST", "/users/organizations/orgA/roles")):
            with self.subTest(route=f"{method} {path}"):
                status, _, _ = asyncio.run(arequest(method, path, headers=[("content-type", "application/json")], body=spoof))

                self.assertEqual(status, 403)

        self.assertEqual(self.service.work, [])

    def test_la_organizacion_del_cuerpo_de_un_catalogo_de_otra_org_no_sirve(self):
        # ADMIN de B que dice en el cuerpo que el catalogo c1 (de A) es de B.
        self.as_actor("ADMIN_OTRA_ORG")
        spoof = json.dumps({"organizacion_id": ORG_B}).encode()

        status, _, _ = asyncio.run(arequest("PUT", "/catalogs/c1/fields/f1", headers=[("content-type", "application/json")], body=spoof))

        self.assertEqual(status, 403)

    def test_authorize_catalog_con_organizacion_incoherente_se_deniega(self):
        with self.assertRaises(HTTPException) as ctx:
            authorize_catalog(ACTORS["SUPER_ADMIN"], "c1", Permission.READ, organization_id=ORG_B)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(authorize_catalog(ACTORS["ADMIN"], "c1", Permission.READ, organization_id=ORG_A).organization_id, ORG_A)

    def test_la_organizacion_sale_del_catalogo_en_el_servidor(self):
        ctx = authorize_catalog(ACTORS["EDITOR"], "c1", Permission.WRITE_RECORDS, load_catalog=True)

        self.assertEqual(ctx.organization_id, ORG_A)
        self.assertEqual(ctx.catalog["catalogo_id"], "c1")
        self.assertEqual(ctx.catalog_id, "c1")

    def test_una_sola_resolucion_del_catalogo_por_peticion(self):
        self.as_actor("ADMIN")
        self.service.resolutions.clear()

        call("GET", "/catalogs/c1/records")

        self.assertEqual(self.service.resolutions, ["c1"])


class RecordAndFieldSwap(unittest.TestCase):
    """Dentro de una organizacion, un id de registro o de campo de OTRO catalogo no cruza: el SQL de los
    servicios siempre va acotado a la tabla / al catalogo autorizado."""

    def test_el_sql_de_campos_y_registros_esta_acotado_al_catalogo_autorizado(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent / "app" / "services" / "catalog_service.py").read_text(encoding="utf-8")

        for statement in ("SET\n            etiqueta", "WHERE campo_id = @campo_id\n          AND catalogo_id = @catalogo_id"):
            self.assertIn(statement.split("\n")[-1].strip(), source)

        # Cada UPDATE de `catalogos_campos` (editar, editar un campo calculado, eliminar) lleva el filtro por campo Y catalogo: ninguno puede quedar sin acotar.
        updates = source.count(".catalogos_campos`\n        SET")
        scoped = source.count("WHERE campo_id = @campo_id\n          AND catalogo_id = @catalogo_id")

        self.assertGreaterEqual(updates, 2)
        self.assertEqual(scoped, updates)

    def test_un_registro_se_busca_siempre_en_la_tabla_del_catalogo_de_la_ruta(self):
        from app.services.catalog_service import catalog_service

        calls = []

        def fake_get_catalog(cid):
            calls.append(cid)
            return {"proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": f"t_{cid}", "catalogo_id": cid}

        queries = []

        with mock.patch.object(catalog_service, "get_catalog", fake_get_catalog), \
                mock.patch.object(catalog_service, "assert_managed_table"), \
                mock.patch.object(catalog_service, "_data_job_config", return_value=None), \
                mock.patch("app.services.catalog_service.bigquery_service") as bq:
            bq.client.query.side_effect = lambda sql, job_config=None: queries.append(sql) or mock.Mock(result=lambda: [])

            with self.assertRaises(HTTPException) as ctx:
                catalog_service.get_record("cat-A", "id-que-pertenece-a-cat-B")

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("`p.d.t_cat-A`", queries[0])
        self.assertNotIn("t_cat-B", queries[0])


# ---------------------------------------------------------------------------
# 4) Identidad, 404 vs 403, orden de seguridad
# ---------------------------------------------------------------------------
class IdentityAndPolicy(AuthzBase):
    def test_catalogo_inexistente_es_404_y_otra_organizacion_es_403_con_el_mismo_mensaje_generico(self):
        self.as_actor("VIEWER")

        missing = call("GET", "/catalogs/no-existe/schema")
        other = call("GET", "/catalogs/c2/schema")
        no_role = None

        self.assertEqual(missing[0], 404)
        self.assertEqual(other[0], 403)

        self.as_actor("SIN_ROL")
        no_role = call("GET", "/catalogs/c1/schema")

        self.assertEqual(no_role[0], 403)
        self.assertEqual(other[2], no_role[2])                          # mismo cuerpo
        self.assertEqual(json.loads(other[2]), {"detail": az.MSG_DENIED})

        for private in (ORG_A, ORG_B, "c1", "c2", "VIEWER", "ADMIN", "catalog"):
            self.assertNotIn(private, other[2].decode())

    def test_usuario_inactivo_o_sin_registro_no_llega_a_la_autorizacion(self):
        app.dependency_overrides.clear()

        def resolve(token):
            if token == "inactivo.x.y":
                raise auth_mod.forbidden()
            raise auth_mod.unauthorized()

        with mock.patch.object(auth_mod.auth_service, "resolve_current_user", side_effect=resolve):
            for token, expected in (("inactivo.x.y", 403), ("invalido.x.y", 401)):
                with self.subTest(token=token):
                    status, headers, _ = asyncio.run(arequest(
                        "GET", "/catalogs/c1/schema", headers=[("Authorization", f"Bearer {token}")]))

                    self.assertEqual(status, expected)

        self.assertEqual(self.service.resolutions, [], "ni siquiera se resolvio el catalogo")
        self.assertEqual(self.events, [], "una identidad invalida no se audita (evita DoS a BigQuery)")

    def test_super_admin_tambien_necesita_identidad_valida(self):
        app.dependency_overrides.clear()

        with mock.patch.object(auth_mod.auth_service, "resolve_current_user", side_effect=auth_mod.unauthorized()):
            status, headers, _ = asyncio.run(arequest(
                "DELETE", "/catalogs/c1", headers=[("Authorization", "Bearer super.admin.token")]))

        self.assertEqual(status, 401)
        self.assertEqual(headers["www-authenticate"], "Bearer")
        self.assertEqual(self.service.work, [])

    def test_sin_token_es_401_no_403(self):
        app.dependency_overrides.clear()

        self.assertEqual(asyncio.run(arequest("GET", "/catalogs/c1/schema"))[0], 401)

    def test_el_limite_de_frecuencia_se_aplica_antes_que_la_autorizacion(self):
        self.as_actor("VIEWER")

        with mock.patch.object(rl.limits, "rate_limit_import_requests", 2):
            statuses = [call("POST", "/catalogs/c1/import-records", "file")[0] for _ in range(4)]

        self.assertEqual(statuses[:2], [403, 403])
        self.assertEqual(statuses[2:], [429, 429])           # sigue activo para quien insiste aun sin permiso

    def test_los_catalogos_inactivos_siguen_la_misma_matriz(self):
        # La autorizacion no depende de `activo`: lo decide el servicio de catalogos (get_catalog solo
        # devuelve activos). Aqui se fija que el rol manda igual: un VIEWER no gana permisos por eso.
        self.as_actor("VIEWER")

        self.assertEqual(call("POST", "/catalogs/c1/reactivate")[0], 403)


# ---------------------------------------------------------------------------
# 5) Revocacion inmediata (cache de identidad)
# ---------------------------------------------------------------------------
class Revocation(unittest.TestCase):
    def test_revocar_un_rol_vacia_la_cache_de_identidad(self):
        repo = mock.Mock()
        repo.get_assignment.return_value = {"usuario_organizacion_id": "uo-1", "usuario_id": "u", "organizacion_id": ORG_A, "rol": "VIEWER"}
        repo.count_active_admins.return_value = 2
        repo.deactivate_assignment.return_value = 1
        repo.deactivate_catalog_rows.return_value = 0
        repo.get_user.return_value = {"email": "x@y.mx"}
        repo.list_assignments.return_value = [{"organizacion_id": ORG_A}, {"organizacion_id": "otra"}]
        service = access_mod.AccessService(repo)

        user_cache.set("token-hash", {"usuario_id": "u", "roles": [{"organizacion_id": ORG_A, "rol": "ADMIN"}]})
        self.assertTrue(user_cache.get("token-hash")[0])

        with mock.patch.object(audit_service, "event", lambda *a, **k: True):
            service.revoke_organization({"usuario_id": "sa", "is_super_admin": True, "roles": []}, "uo-1")

        self.assertFalse(user_cache.get("token-hash")[0], "la cache de identidad debe vaciarse al revocar")

    def test_los_metodos_que_cambian_roles_estan_decorados(self):
        source = inspect.getsource(access_mod.AccessService)

        for name in ("grant_organization", "change_role", "revoke_organization", "add_catalogs", "revoke_catalog"):
            self.assertRegex(source, rf"@invalidates_users\s+def {name}\(")

    def test_la_pagina_antigua_usa_el_servicio_central_y_no_los_metodos_eliminados(self):
        source = inspect.getsource(auth_mod.AuthService)

        for name in ("assign_role", "revoke_role", "get_role_assignment"):
            self.assertNotIn(f"def {name}(", source)


# ---------------------------------------------------------------------------
# 6) Auditoria de rechazos (A-16)
# ---------------------------------------------------------------------------
class RejectionAudit(AuthzBase):
    def test_un_rechazo_autenticado_deja_un_evento_normalizado_sin_datos_de_la_peticion(self):
        self.as_actor("VIEWER")

        call("POST", "/catalogs/c1/import-records", "file")
        events = rejection_events(self.events)

        self.assertEqual(len(events), 1)

        actor, action, details = events[0]

        self.assertEqual(actor["usuario_id"], "u-viewer")
        self.assertEqual(action.value, "ACCESS_REJECTED")
        self.assertEqual(details["outcome"].value, "REJECTED")
        self.assertEqual(details["status_code"], 403)
        self.assertEqual((details["organization_id"], details["catalog_id"]), (ORG_A, "c1"))
        self.assertEqual(details["metadata"], {"permission": "IMPORT_RECORDS"})

    def test_el_rechazo_repetido_no_inunda_la_auditoria(self):
        self.as_actor("VIEWER")

        for _ in range(30):
            call("DELETE", "/catalogs/c1/records/r1")

        self.assertEqual(len(rejection_events(self.events)), 1)

        call("POST", "/catalogs/c1/import-records", "file")      # otro permiso: otro evento

        self.assertEqual(len(rejection_events(self.events)), 2)

    def test_no_se_audita_lo_que_no_es_un_rechazo_de_un_usuario_autenticado(self):
        self.as_actor("ADMIN")
        call("GET", "/catalogs/c1/records")                      # permitido
        call("GET", "/catalogs/no-existe/schema")                # 404
        app.dependency_overrides.clear()
        asyncio.run(arequest("GET", "/catalogs/c1/schema"))      # 401 anonimo

        self.assertEqual(rejection_events(self.events), [])

    def test_cross_org_se_audita_con_la_organizacion_real_del_catalogo(self):
        self.as_actor("ADMIN")

        call("GET", "/catalogs/c2/schema")
        _, _, details = rejection_events(self.events)[0]

        self.assertEqual((details["organization_id"], details["catalog_id"]), (ORG_B, "c2"))

    def test_las_rutas_solo_super_admin_no_generan_evento_de_acceso_para_un_admin(self):
        self.as_actor("ADMIN")

        self.assertEqual(call("GET", "/users/organizations/orgA/roles")[0], 403)
        self.assertEqual(rejection_events(self.events), [])


# ---------------------------------------------------------------------------
# 7) Cobertura de rutas y guardias de codigo
# ---------------------------------------------------------------------------
class RouteCoverage(unittest.TestCase):
    PUBLIC_OR_SELF_FILTERED = {"/", "/health", "/auth/me", "/organizations"}      # /organizations GET filtra por usuario
    # Solo la fila de quien llama (no aceptan ids). username-login es previa a la sesion y solo devuelve el correo con la contrasena correcta.
    SELF_ONLY = {"/me/profile", "/me/photo", "/me/photo/restore", "/me/email-change", "/auth/username-login", "/dashboard/overview"}

    def test_toda_ruta_de_recursos_autoriza_por_organizacion_o_es_solo_super_admin(self):
        uncovered = []

        for route, _ in api_routes():
            methods = route.methods - {"HEAD", "OPTIONS"}

            if (route.path in self.PUBLIC_OR_SELF_FILTERED and methods <= {"GET"}) or route.path in self.SELF_ONLY:
                continue

            calls = [d.call for d in route.dependant.dependencies]
            source = inspect.getsource(route.endpoint)

            if require_super_admin in calls or require_access_admin in calls or "authorize_catalog(" in source or "authorize_organization(" in source:
                continue

            uncovered.append(f"{sorted(methods)} {route.path}")

        self.assertEqual(uncovered, [])

    def test_las_rutas_de_catalogos_e_imagenes_no_usan_roles_sueltos(self):
        from pathlib import Path

        routes = Path(__file__).resolve().parent.parent / "app" / "routes"

        for path in routes.glob("*.py"):
            text = path.read_text(encoding="utf-8")

            for forbidden in ("check_org_permission", "ADMIN_ROLES", "EDITOR_ROLES", "ANY_ROLES", 'in ("ADMIN"', "in {'ADMIN'"):
                self.assertNotIn(forbidden, text, f"{path.name}: {forbidden}")

            for string in ('"VIEWER"', '"EDITOR"', '"ADMIN"'):
                self.assertNotIn(string, text, f"{path.name}: rol como cadena suelta {string}")

    def test_la_autorizacion_precede_al_trabajo_caro_en_las_rutas_costosas(self):
        # En el codigo fuente de cada ruta, authorize_* aparece antes de leer archivos / consultar / FTP.
        for func, work_markers in (
            (catalogs_routes.export_catalog_records, ("export_records(",)),
            (catalogs_routes.import_records_into_catalog, ("read_import_upload(", "catalog_import_service.import_records_into_catalog")),
            (catalogs_routes.preview_catalog_file, ("read_import_upload(", "catalog_import_service.preview_file")),
            (catalogs_routes.import_catalog_from_file, ("read_import_upload(", "catalog_import_service.import_from_file")),
            (images_routes.upload_record_image, ("process_uploaded_image(", "upload_image(", "read_upload_limited(")),
        ):
            source = inspect.getsource(func)
            found = [i for i in (source.find("authorize_catalog("), source.find("authorize_organization(")) if i >= 0]

            self.assertTrue(found, func.__name__)

            auth = min(found)

            for marker in work_markers:
                position = source.find(marker)

                if position >= 0:
                    self.assertLess(auth, position, f"{func.__name__}: {marker} antes de autorizar")


class UiHidingIsNotAuthorization(AuthzBase):
    """Defensa en profundidad: la interfaz oculta controles segun el rol, pero quien llama a la API a mano sigue topandose con el backend."""

    def status(self, role, method, path, kind=None):
        self.as_actor(role)
        rl.rate_limiter.reset()

        return call(method, path, kind)[0]

    def test_viewer_no_puede_modificar_registros_ni_el_catalogo_llamando_a_la_api(self):
        for method, path, kind in (
            ("PUT", "/catalogs/c1/records/r1", "json"),          # editar registro (la API usa PUT, no PATCH)
            ("DELETE", "/catalogs/c1/records/r1", None),         # eliminar registro
            ("POST", "/catalogs/c1/records", "json"),            # crear registro
            ("POST", "/catalogs/c1/import-records", "file"),     # importar
            ("POST", "/images/catalogs/c1/records/r1", "image"),  # subir imagen
            ("DELETE", "/catalogs/c1", None),                    # eliminar (desactivar) catalogo
            ("POST", "/catalogs/c1/fields", "json"),             # crear campo
            ("POST", "/catalogs/c1/reactivate", None),
        ):
            with self.subTest(f"VIEWER {method} {path}"):
                self.assertEqual(self.status("VIEWER", method, path, kind), 403)

        self.assertEqual(self.service.work, [], "ninguna operacion de trabajo se ejecuto para un VIEWER")

    def test_editor_conserva_la_edicion_de_registros_pero_no_puede_eliminar_el_catalogo(self):
        for method, path, kind in (("PUT", "/catalogs/c1/records/r1", "json"), ("DELETE", "/catalogs/c1/records/r1", None), ("POST", "/catalogs/c1/records", "json")):
            with self.subTest(f"EDITOR {method} {path}"):
                self.assertEqual(self.status("EDITOR", method, path, kind), 418)      # llega al trabajo: autorizado

        for method, path, kind in (("DELETE", "/catalogs/c1", None), ("POST", "/catalogs/c1/fields", "json"), ("POST", "/catalogs/c1/reactivate", None)):
            with self.subTest(f"EDITOR {method} {path}"):
                self.assertEqual(self.status("EDITOR", method, path, kind), 403)

    def test_admin_y_super_admin_si_pueden_eliminar_el_catalogo(self):
        for role in ("ADMIN", "SUPER_ADMIN"):
            with self.subTest(role):
                self.assertEqual(self.status(role, "DELETE", "/catalogs/c1"), 418)

    def test_admin_de_otra_organizacion_no_puede_eliminar_el_catalogo(self):
        self.assertEqual(self.status("ADMIN_OTRA_ORG", "DELETE", "/catalogs/c1"), 403)


if __name__ == "__main__":
    unittest.main()

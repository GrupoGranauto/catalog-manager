"""A-18: autenticacion y autorizacion de TODAS las rutas HTTP, con un manifiesto explicito.

`ROUTE_SECURITY` declara, para cada par (metodo, plantilla de ruta), su clase de proteccion:

    PUBLIC          sin autenticacion (health, raiz)
    AUTHENTICATED   cualquier usuario valido (el resultado se filtra por sus roles)
    <Permission>    permiso minimo de organizacion/catalogo (matriz de A-17, docs/autorizacion.md)
    SUPER_ADMIN     solo SUPER_ADMIN
    ACCESS_ADMIN    ADMIN o SUPER_ADMIN (administracion de accesos, /access); su alcance por organizacion y su comportamiento se prueban en
                    test_access_admin.py y quedan fuera de los bucles genericos de abajo

Una prueba guardia compara el manifiesto con las rutas REALES de la app (por metodo + ruta, no por nombre de
funcion): una ruta o un metodo nuevo sin clasificar rompe la suite. El resto verifica el comportamiento por ASGI
(sin frontend): 401 sin token / token invalido, 403 sin rol / inactivo, matriz por rol, cross-org, spoofing,
trabajo caro, auditoria, cabeceras, preflight y salud. La matriz de roles es la de A-17 (`EXPECTED`): no se copia.

    python -m unittest discover -s tests -v          (desde backend/)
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
    from fastapi import APIRouter, HTTPException

    from app.main import app
    from app.routes import objective_plans as objective_routes
    from app.routes import organizations as organizations_routes
    from app.services import auth_service as auth_mod
    from app.utils import authorization as az
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user

from test_authorization import (
    ACTORS, EXPECTED, GENERIC_JSON, ORG_A, ORG_B, AuthzBase, GuardedCatalogService, arequest, body_for, rejection_events,
)
from test_rate_limit import api_routes

ORIGIN = "http://localhost:3000"
PUBLIC, AUTHENTICATED, SUPER_ADMIN, ACCESS_ADMIN = "PUBLIC", "AUTHENTICATED", "SUPER_ADMIN", "ACCESS_ADMIN"

# (metodo, plantilla) -> (clase, query de ejemplo, tipo de cuerpo)
PLAN_QUERY = f"organizacion_id={ORG_A}"

ROUTE_SECURITY = {
    ("GET", "/"): (PUBLIC, "", None),
    ("GET", "/health"): (PUBLIC, "", None),
    ("GET", "/auth/me"): (AUTHENTICATED, "", None),
    ("POST", "/auth/username-login"): (PUBLIC, "", "json"),                      # apagada por omision (404); no emite tokens
    ("GET", "/me/photo"): (AUTHENTICATED, "", None),                             # solo la fotografia propia
    ("PUT", "/me/photo"): (AUTHENTICATED, "", "json"),
    ("DELETE", "/me/photo"): (AUTHENTICATED, "", None),
    ("POST", "/me/photo/restore"): (AUTHENTICATED, "", None),
    ("POST", "/me/email-change"): (AUTHENTICATED, "", "json"),
    ("PUT", "/access/users/{usuario_id}"): (ACCESS_ADMIN, "", "json"),
    ("GET", "/access/users/{usuario_id}/photo"): (ACCESS_ADMIN, "", None),
    ("POST", "/access/users/{usuario_id}/deactivate"): (ACCESS_ADMIN, "", "json"),
    ("POST", "/access/users/{usuario_id}/reactivate"): (ACCESS_ADMIN, "", None),
    ("POST", "/access/users/{usuario_id}/deletion-request"): (ACCESS_ADMIN, "", "json"),
    ("GET", "/access/job-titles"): (ACCESS_ADMIN, "", None),
    ("POST", "/access/job-titles"): (ACCESS_ADMIN, "", "json"),
    ("PUT", "/access/job-titles/{puesto_id}"): (ACCESS_ADMIN, "", "json"),
    ("GET", "/me/profile"): (AUTHENTICATED, "", None),                          # solo la fila propia
    ("PUT", "/me/profile"): (AUTHENTICATED, "", "json"),
    ("PUT", "/me/last-organization"): (AUTHENTICATED, "", "json"),              # el servicio exige acceso a la organizacion indicada
    ("GET", "/organizations/{organization_id}/dashboard"): ("READ", "", None),                   # Inicio: el rol decide que indicadores recibe
    ("GET", "/organizations/{organization_id}/analytics"): ("READ", "", None),                   # Analisis: metricas temporales solo para ADMIN y SUPER_ADMIN
    ("GET", "/dashboard/overview"): (AUTHENTICATED, "", None),                                   # Resumen general: el alcance sale de los roles de quien llama
    ("GET", "/organizations/{organization_id}/favorites"): ("READ", "", None),
    ("POST", "/organizations/{organization_id}/favorites/{catalog_id}"): ("READ", "", None),     # favorito PROPIO de un catalogo autorizado
    ("DELETE", "/organizations/{organization_id}/favorites/{catalog_id}"): ("READ", "", None),
    ("POST", "/organizations/{organization_id}/catalogs/{catalog_id}/usage"): ("READ", "", None),   # uso propio de un catalogo autorizado
    ("GET", "/access/options"): (ACCESS_ADMIN, "", None),
    ("GET", "/access/users"): (ACCESS_ADMIN, "", None),
    ("POST", "/access/users"): (ACCESS_ADMIN, "", "json"),
    ("POST", "/access/organizations"): (ACCESS_ADMIN, "", "json"),
    ("PUT", "/access/organizations/{usuario_organizacion_id}"): (ACCESS_ADMIN, "", "json"),
    ("DELETE", "/access/organizations/{usuario_organizacion_id}"): (ACCESS_ADMIN, "", None),
    ("POST", "/access/organizations/{usuario_organizacion_id}/catalogs"): (ACCESS_ADMIN, "", "json"),
    ("DELETE", "/access/organizations/{usuario_organizacion_id}/catalogs/{catalogo_id}"): (ACCESS_ADMIN, "", None),
    ("GET", "/organizations"): (AUTHENTICATED, "", None),                      # filtra por los roles del usuario
    ("POST", "/organizations"): (SUPER_ADMIN, "", "json"),
    ("PUT", "/organizations/{organization_id}"): (SUPER_ADMIN, "", "json"),
    ("GET", "/organizations/{organization_id}/catalog-datasets"): ("MANAGE_CATALOG", "", None),                # F-B: opciones de dataset; ADMIN de ESA organizacion o SUPER_ADMIN
    ("GET", "/organizations/{organization_id}/domains"): ("MANAGE_CATALOG", "", None),                  # SUPER_ADMIN y el ADMIN de esa organizacion (solo lectura)
    ("POST", "/organizations/{organization_id}/domains"): (SUPER_ADMIN, "", "json"),
    ("PUT", "/organizations/{organization_id}/domains/{domain_id}"): (SUPER_ADMIN, "", "json"),
    ("DELETE", "/organizations/{organization_id}/domains/{domain_id}"): (SUPER_ADMIN, "", None),
    ("GET", "/organizations/{organization_id}/logo"): ("READ", "", None),                               # acceso efectivo a la organizacion (VIEWER/EDITOR con catalogo, ADMIN, SUPER_ADMIN)
    ("PUT", "/organizations/{organization_id}/logo"): ("MANAGE_CATALOG", "", "logo"),                   # SUPER_ADMIN y ADMIN de esa organizacion
    ("DELETE", "/organizations/{organization_id}/logo"): ("MANAGE_CATALOG", "", None),
    ("GET", "/admin/deletion-requests"): (SUPER_ADMIN, "", None),
    ("GET", "/admin/user-deletion-requests"): (SUPER_ADMIN, "", None),
    ("POST", "/admin/user-deletion-requests/{usuario_id}/approve"): (SUPER_ADMIN, "", None),
    ("POST", "/admin/user-deletion-requests/{usuario_id}/reject"): (SUPER_ADMIN, "", None),
    ("POST", "/admin/image-cleanup/retry"): (SUPER_ADMIN, "", None),
    ("GET", "/users/organizations/{organization_id}/roles"): (SUPER_ADMIN, "", None),
    ("POST", "/users/organizations/{organization_id}/roles"): (SUPER_ADMIN, "", "json"),
    ("DELETE", "/users/roles/{usuario_organizacion_id}"): (SUPER_ADMIN, "", None),
    ("GET", "/users/organizations/{organization_id}/audit"): (SUPER_ADMIN, "", None),
    ("POST", "/catalogs/{catalog_id}/approve-deletion"): (SUPER_ADMIN, "", "json"),
    ("DELETE", "/catalogs/{catalog_id}/deletion-request"): (SUPER_ADMIN, "", None),
    ("GET", "/catalogs"): ("READ", "organization_id=orgA", None),
    ("GET", "/catalogs/{catalog_id}"): ("READ", "", None),
    ("GET", "/catalogs/{catalog_id}/schema"): ("READ", "", None),
    ("GET", "/catalogs/{catalog_id}/table-status"): ("MANAGE_FIELDS", "", None),   # administracion de campos: solo ADMIN y SUPER_ADMIN
    ("GET", "/catalogs/{catalog_id}/records"): ("READ", "", None),
    ("GET", "/catalogs/{catalog_id}/filter-sets"): ("READ", "", None),
    ("GET", "/catalogs/{catalog_id}/last-view"): ("READ", "", None),                                       # solo la propia
    ("PUT", "/catalogs/{catalog_id}/last-view"): ("READ", "", "json"),
    ("PUT", "/catalogs/{catalog_id}/filter-sets"): ("READ", "", "json"),                                 # preferencia personal: no cambia el catalogo
    ("PUT", "/catalogs/{catalog_id}/filter-default"): ("MANAGE_CATALOG", "", "json"),                    # predeterminado del catalogo
    ("DELETE", "/catalogs/{catalog_id}/filter-sets/{filter_id}"): ("READ", "", None),                     # solo el propio (el servicio filtra por usuario)
    ("DELETE", "/catalogs/{catalog_id}/filter-default"): ("MANAGE_CATALOG", "", None),
    ("GET", "/catalogs/{catalog_id}/entities/{entidad_id}/history"): ("READ", "", None),                 # H-B: historial por vigencia
    ("POST", "/catalogs/{catalog_id}/entities/{entidad_id}/versions"): ("WRITE_RECORDS", "", "json"),   # nueva vigencia
    ("POST", "/catalogs/{catalog_id}/entities/{entidad_id}/close"): ("WRITE_RECORDS", "", "json"),      # baja
    ("POST", "/catalogs/{catalog_id}/entities/{entidad_id}/reactivate"): ("WRITE_RECORDS", "", "json"), # reingreso
    ("PUT", "/catalogs/{catalog_id}/vigencia-config"): ("MANAGE_FIELDS", "", "json"),                   # clave de negocio y campos versionados (antes de crear la tabla)
    ("PUT", "/catalogs/{catalog_id}/reference-key"): ("MANAGE_FIELDS", "", "json"),                    # CAT-LOOKUP etapa 1: declarar / retirar la llave de referencia
    ("POST", "/catalogs/{catalog_id}/reference-key/control/repair"): ("MANAGE_FIELDS", "", None),       # CAT-LOOKUP etapa 1: reparacion auditada de las tablas de control
    ("POST", "/catalogs/{catalog_id}/retention"): ("MANAGE_CATALOG", "", None),                          # activar «conservar bajas» en un catalogo ya creado
    ("DELETE", "/catalogs/{catalog_id}/reference-protection"): (SUPER_ADMIN, "", None),                # CAT-LOOKUP etapa 2: salida del modo protegido
    ("GET", "/catalogs/{catalog_id}/fields/{campo_id}/reference-options"): ("WRITE_RECORDS", "", None),   # CAT-LOOKUP etapa 3: selector (captura en el destino)
    ("GET", "/catalogs/{catalog_id}/references"): ("MANAGE_CATALOG", "", None),                          # CAT-LOOKUP etapa 3: referencias entrantes
    ("GET", "/catalogs/{catalog_id}/records/distinct"): ("READ", "field=X", None),
    ("GET", "/catalogs/{catalog_id}/records/{registro_id}"): ("READ", "", None),
    ("GET", "/images/catalogs/{catalog_id}/records/{registro_id}/exists"): ("READ", "field_name=FOTO", None),
    ("GET", "/images/catalogs/{catalog_id}/records/{registro_id}"): ("READ", "field_name=FOTO", None),       # D6: la foto guardada de un registro
    ("GET", "/catalogs/{catalog_id}/export"): ("EXPORT", "", None),
    ("GET", "/catalogs/{catalog_id}/record-operations/{operation_key}"): ("WRITE_RECORDS", "", None),   # E2: estado de un alta propia (idempotencia)
    ("POST", "/catalogs/{catalog_id}/record-operations/{operation_key}/close"): ("WRITE_RECORDS", "", None),   # E2-5: cierre de un alta propia
    ("POST", "/catalogs/{catalog_id}/records"): ("WRITE_RECORDS", "", "json"),
    ("GET", "/catalogs/{catalog_id}/image-operations/{operation_key}"): ("WRITE_RECORDS", "", None),    # E3: estado de un alta con foto propia
    ("GET", "/catalogs/{catalog_id}/image-operations"): ("WRITE_RECORDS", "", None),                     # E3.2: envios recibidos de la propia persona
    ("POST", "/catalogs/{catalog_id}/image-operations/{operation_key}/resume"): ("WRITE_RECORDS", "", None),   # E3.2: reanudar (exige ademas UPLOAD_IMAGE)
    ("GET", "/catalogs/{catalog_id}/image-operations/{operation_key}/recover"): ("WRITE_RECORDS", "", None),  # E3.2: datos recuperables del autor
    ("GET", "/catalogs/{catalog_id}/image-operations/{operation_key}/photo"): ("WRITE_RECORDS", "", None),    # E3.2: foto recuperable del autor
    ("POST", "/catalogs/{catalog_id}/records/with-image"): ("WRITE_RECORDS", "", "record_image"),       # E3: exige ademas UPLOAD_IMAGE (mismo rol)
    ("PUT", "/catalogs/{catalog_id}/records/{registro_id}"): ("WRITE_RECORDS", "", "json"),
    ("DELETE", "/catalogs/{catalog_id}/records/{registro_id}"): ("WRITE_RECORDS", "", None),
    ("POST", "/catalogs/{catalog_id}/records/{registro_id}/reactivate"): ("MANAGE_CATALOG", "", None),   # baja logica: reactivar es solo de administradores
    ("GET", "/catalogs/{catalog_id}/import-template"): ("IMPORT_RECORDS", "", None),
    ("POST", "/catalogs/{catalog_id}/import-records"): ("IMPORT_RECORDS", "", "file"),
    ("POST", "/catalogs/{catalog_id}/import-preview"): ("IMPORT_RECORDS", "", "file"),
    ("POST", "/catalogs/preview-file"): ("IMPORT_RECORDS", "", "preview"),
    ("POST", "/images/catalogs/{catalog_id}/records/{registro_id}"): ("UPLOAD_IMAGE", "", "image"),
    ("POST", "/catalogs/import-file"): ("IMPORT_FILE", "", "import_file"),
    ("POST", "/catalogs/{catalog_id}/fields"): ("MANAGE_FIELDS", "", "json"),
    ("POST", "/catalogs/{catalog_id}/fields/batch"): ("MANAGE_FIELDS", "", "json"),          # Paso D: creacion de campos por lote
    ("PUT", "/catalogs/{catalog_id}/fields/order"): ("MANAGE_FIELDS", "", "json"),          # Paso D: reordenamiento en bloque
    ("PUT", "/catalogs/{catalog_id}/fields/{campo_id}"): ("MANAGE_FIELDS", "", "json"),
    ("DELETE", "/catalogs/{catalog_id}/fields/{campo_id}"): ("MANAGE_FIELDS", "", None),
    ("PUT", "/catalogs/{catalog_id}/fields/{campo_id}/description"): ("MANAGE_FIELDS", "", "json"),   # descripcion funcional del campo
    ("POST", "/catalogs"): ("MANAGE_CATALOG", "", "create_catalog"),
    ("POST", "/catalogs/{catalog_id}/create-table"): ("MANAGE_CATALOG", "", None),
    ("POST", "/catalogs/{catalog_id}/cancel-pending"): ("MANAGE_CATALOG", "", None),
    ("DELETE", "/catalogs/{catalog_id}"): ("MANAGE_CATALOG", "", None),
    ("POST", "/catalogs/{catalog_id}/reactivate"): ("MANAGE_CATALOG", "", None),
    ("POST", "/catalogs/{catalog_id}/request-deletion"): ("MANAGE_CATALOG", "", None),
    # CAT-OBJETIVOS: autorizacion central por rol en la organizacion REAL del plan; el servicio exige ademas concesion o ser aprobador (test_objective_plan_security.py). Apagadas: 404.
    ("GET", "/objective-plans"): ("READ", PLAN_QUERY, None),
    ("POST", "/objective-plans"): ("MANAGE_CATALOG", "", "objective"),
    ("GET", "/objective-plans/destinations"): ("MANAGE_CATALOG", PLAN_QUERY, None),
    ("GET", "/objective-plans/people"): ("MANAGE_CATALOG", PLAN_QUERY, None),
    ("GET", "/objective-plans/calendar"): ("MANAGE_CATALOG", PLAN_QUERY + "&desde=2027-01&meses=1&dividir=meses", None),
    ("GET", "/objective-plans/calendar-table"): ("MANAGE_CATALOG", PLAN_QUERY, None),
    ("PUT", "/objective-plans/calendar-table"): (SUPER_ADMIN, "", "objective"),
    ("PUT", "/objective-plans/approvers"): ("MANAGE_CATALOG", "", "objective"),
    ("PUT", "/objective-plans/permissions"): ("MANAGE_CATALOG", "", "objective"),
    ("GET", "/objective-plans/{plan_id}"): ("READ", "", None),
    ("PUT", "/objective-plans/{plan_id}/configuration"): ("MANAGE_CATALOG", "", "objective"),
    ("GET", "/objective-plans/{plan_id}/dimensions/{dimension}/members"): ("READ", "", None),
    ("GET", "/objective-plans/{plan_id}/pending-approvals"): ("READ", "", None),
    ("GET", "/objective-plans/{plan_id}/history"): ("READ", "", None),
    ("GET", "/objective-plans/{plan_id}/users"): ("MANAGE_CATALOG", "", None),
    ("GET", "/objective-plans/{plan_id}/periods/{period}/blocks/{block}"): ("READ", "", None),
    ("PUT", "/objective-plans/{plan_id}/periods/{period}/blocks/{block}/draft"): ("READ", "", "objective"),
    ("GET", "/objective-plans/{plan_id}/periods/{period}/blocks/{block}/checks"): ("READ", "", None),
    ("POST", "/objective-plans/{plan_id}/periods/{period}/blocks/{block}/approval"): ("READ", "", "objective"),
    ("POST", "/objective-plans/{plan_id}/periods/{period}/blocks/{block}/publish"): ("READ", "", "objective"),
    ("POST", "/objective-plans/{plan_id}/periods/{period}/reopen-approval"): ("READ", "", "objective"),
    ("POST", "/objective-plans/{plan_id}/periods/{period}/reopen"): ("READ", "", "objective"),
    ("POST", "/objective-plans/{plan_id}/void-approvals"): ("READ", "", "objective"),
    ("POST", "/objective-plans/{plan_id}/voids"): ("READ", "", "objective"),
}

# Rutas que FastAPI/Starlette agregan solas (documentacion interactiva; no existen en produccion).
AUTOMATIC_ROUTES = {
    ("GET", "/openapi.json"): "esquema OpenAPI automatico (deshabilitado con ENVIRONMENT=production)",
    ("GET", "/docs"): "Swagger UI automatico (deshabilitado en produccion)",
    ("GET", "/docs/oauth2-redirect"): "redireccion OAuth2 de Swagger UI (deshabilitada en produccion)",
    ("GET", "/redoc"): "ReDoc automatico (deshabilitado en produccion)",
}

SAMPLE_IDS = {"catalog_id": "c1", "campo_id": "f1", "registro_id": "r1", "operation_key": "k1", "organization_id": ORG_A,
              "usuario_organizacion_id": "uo-1", "domain_id": "d1"}
DENIED_MESSAGES = {az.MSG_DENIED, "Requiere rol SUPER_ADMIN"}
LEAKS = ("orgA", "orgB", "c1", "c2", "VIEWER", "EDITOR", "dataset", "SELECT", "grupogranauto", "Traceback", "proyecto")


def concrete(template, catalog="c1", organization=ORG_A):
    ids = dict(SAMPLE_IDS, catalog_id=catalog, organization_id=organization)
    path = template

    for name, value in ids.items():
        path = path.replace("{" + name + "}", value)

    return path


def discover():
    """(metodo, ruta) de las rutas REALES de la API + rutas automaticas de Starlette."""

    api = {(m, r.path) for r, _ in api_routes() for m in r.methods if m != "HEAD"}
    automatic = {(m, r.path) for r in app.routes if type(r).__name__ == "Route" for m in r.methods if m != "HEAD"}

    return api, automatic


def unclassified():
    api, automatic = discover()
    problems = [f"Route {m} {p} has no security classification (add it to ROUTE_SECURITY)"
                for m, p in sorted(api - set(ROUTE_SECURITY))]
    problems += [f"Automatic route {m} {p} is not in AUTOMATIC_ROUTES (with a reason)"
                 for m, p in sorted(automatic - set(AUTOMATIC_ROUTES))]
    problems += [f"Manifest lists {m} {p} but the app has no such route (stale entry)"
                 for m, p in sorted(set(ROUTE_SECURITY) - api)]

    return problems


async def request(method, path, headers=(), body=b""):
    return await arequest(method, path, headers=headers, body=body)


def send(method, template, query="", kind=None, headers=(), catalog="c1", organization=ORG_A):
    path = concrete(template, catalog, organization) + (f"?{query}" if query else "")
    body_headers, body = body_for(kind, organization)

    return asyncio.run(arequest(method, path, headers=[*body_headers, *headers], body=body))


def protected_routes():
    return [(m, t, spec) for (m, t), spec in ROUTE_SECURITY.items() if spec[0] not in (PUBLIC, ACCESS_ADMIN)]


# ---------------------------------------------------------------------------
# 1) Inventario y guardia CI
# ---------------------------------------------------------------------------
class RouteInventoryGuard(unittest.TestCase):
    def test_toda_ruta_real_esta_clasificada_y_el_manifiesto_no_tiene_entradas_viejas(self):
        self.assertEqual(unclassified(), [])

    def test_el_inventario_encuentra_la_superficie_completa(self):
        api, automatic = discover()

        self.assertEqual(len(api), 139)                     # si cambia, hay que revisar el manifiesto a conciencia
        self.assertEqual(automatic, set(AUTOMATIC_ROUTES))  # en desarrollo la documentacion automatica existe

    def test_una_ruta_nueva_sin_clasificar_rompe_la_guardia(self):
        extra = APIRouter()

        @extra.post("/__a18/dangerous-new-route")
        def dangerous():
            return {}

        routes = app.router.routes
        before = list(routes)
        app.include_router(extra)

        try:
            self.assertIn("Route POST /__a18/dangerous-new-route has no security classification (add it to ROUTE_SECURITY)",
                          unclassified())
        finally:
            routes[:] = before

        self.assertEqual(unclassified(), [])

    def test_un_metodo_nuevo_en_una_ruta_existente_rompe_la_guardia(self):
        extra = APIRouter()

        @extra.delete("/health")                           # /health ya esta clasificada como GET
        def sneaky():
            return {}

        routes = app.router.routes
        before = list(routes)
        app.include_router(extra)

        try:
            self.assertEqual(unclassified(), ["Route DELETE /health has no security classification (add it to ROUTE_SECURITY)"])
        finally:
            routes[:] = before

    def test_las_exclusiones_tienen_motivo(self):
        for key, reason in AUTOMATIC_ROUTES.items():
            self.assertTrue(reason.strip(), key)

    def test_la_clase_declarada_coincide_con_el_permiso_que_pide_la_ruta_en_el_codigo(self):
        by_key = {(m, r.path): r for r, _ in api_routes() for m in r.methods}

        for (method, template), (klass, _, _) in ROUTE_SECURITY.items():
            source = inspect.getsource(by_key[(method, template)].endpoint)
            calls = [d.call for d in by_key[(method, template)].dependant.dependencies]

            with self.subTest(route=f"{method} {template}", klass=klass):
                if klass == PUBLIC:
                    self.assertFalse(any(c is get_current_user for c in calls))
                elif klass == SUPER_ADMIN:
                    from app.utils.auth import require_super_admin
                    self.assertIn(require_super_admin, calls)
                elif klass == ACCESS_ADMIN:
                    from app.routes.access import require_access_admin
                    self.assertIn(require_access_admin, calls)
                elif klass == AUTHENTICATED:
                    self.assertTrue(any(c is get_current_user for c in calls))
                else:
                    self.assertIn(f"Permission.{klass}", source)

    def test_clases_de_permiso_validas(self):
        valid = {PUBLIC, AUTHENTICATED, SUPER_ADMIN, ACCESS_ADMIN} | set(EXPECTED)

        self.assertEqual({spec[0] for spec in ROUTE_SECURITY.values()} - valid, set())


# ---------------------------------------------------------------------------
# 2) Sin token / token invalido / identidad no valida (capa A-02 comun a todas las rutas)
# ---------------------------------------------------------------------------
class Authentication(AuthzBase):
    def setUp(self):
        super().setUp()
        app.dependency_overrides.clear()                    # aqui SI corre get_current_user

    def assert_401(self, status, headers, label):
        self.assertEqual(status, 401, label)
        self.assertEqual(headers.get("www-authenticate"), "Bearer", label)
        self.assertTrue(headers.get("x-request-id"), label)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff", label)

    def test_toda_ruta_protegida_sin_token_es_401_con_www_authenticate(self):
        for method, template, (_, query, kind) in protected_routes():
            rl.rate_limiter.reset()

            with self.subTest(route=f"{method} {template}"):
                status, headers, body = send(method, template, query, kind)

                self.assert_401(status, headers, f"{method} {template}")
                self.assertEqual(json.loads(body), {"detail": auth_mod.MSG_UNAUTHENTICATED})

        self.assertEqual(self.service.resolutions, [], "no se resolvio ningun catalogo para un anonimo")
        self.assertEqual(self.service.work, [])

    def test_la_autenticacion_va_antes_que_la_validacion_del_cuerpo(self):
        # Cuerpo ausente o con forma incorrecta en rutas con cuerpo: 401, no 422 ni 400.
        for method, template, (_, query, kind) in protected_routes():
            if kind is None:
                continue

            rl.rate_limiter.reset()

            for headers, body in (([("content-type", "application/json")], b"{}"), ([], b"")):
                with self.subTest(route=f"{method} {template}", body=body[:8]):
                    path = concrete(template) + (f"?{query}" if query else "")
                    status, _, _ = asyncio.run(arequest(method, path, headers=headers, body=body))

                    self.assertEqual(status, 401)

    def test_limite_documentado_json_malformado_se_rechaza_con_422_antes_de_autenticar(self):
        # FastAPI decodifica el JSON antes de resolver dependencias: un cuerpo sintacticamente roto da 422 sin token.
        # No hay datos ni trabajo caro de por medio (solo el parseo del JSON); el 422 no filtra nada del sistema.
        for method, template, (_, query, kind) in protected_routes():
            if kind != "json":
                continue

            rl.rate_limiter.reset()

            with self.subTest(route=f"{method} {template}"):
                path = concrete(template) + (f"?{query}" if query else "")
                status, headers, body = asyncio.run(arequest(method, path, headers=[("content-type", "application/json")],
                                                             body=b"{no es json"))

                self.assertEqual(status, 422)
                self.assertTrue(headers.get("x-request-id"))

                for private in ("Traceback", "orgA", "dataset", "grupogranauto"):
                    self.assertNotIn(private, body.decode())

    def test_token_invalido_en_toda_ruta_protegida_es_401_sin_detalles(self):
        for token in ("garbage", "aaa.bbb.ccc", "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.firma"):
            for method, template, (_, query, kind) in protected_routes():
                rl.rate_limiter.reset()

                with self.subTest(route=f"{method} {template}", token=token[:6]):
                    status, headers, body = send(method, template, query, kind,
                                                 headers=[("Authorization", f"Bearer {token}"), ("Origin", ORIGIN)])

                    self.assert_401(status, headers, f"{method} {template}")
                    self.assertEqual(headers.get("access-control-allow-origin"), ORIGIN)
                    self.assertEqual(json.loads(body), {"detail": auth_mod.MSG_UNAUTHENTICATED})

                    for private in ("issuer", "audience", "signature", "certificate", "Invalid", "ValueError", "jwt"):
                        self.assertNotIn(private.lower(), body.decode().lower())

    def test_esquemas_de_autorizacion_incorrectos_tambien_son_401(self):
        for header in ("Basic abc", "Bearer", "bearer abc.def.ghi", "Token abc.def.ghi"):
            rl.rate_limiter.reset()
            status, headers, _ = send("GET", "/auth/me", headers=[("Authorization", header)])

            self.assert_401(status, headers, header)

    def test_identidad_no_valida_usuario_inactivo_dominio_no_permitido_es_403_antes_de_autorizar(self):
        def resolve(token):
            raise auth_mod.forbidden()

        with mock.patch.object(auth_mod.auth_service, "resolve_current_user", side_effect=resolve):
            for method, template, (_, query, kind) in protected_routes():
                rl.rate_limiter.reset()

                with self.subTest(route=f"{method} {template}"):
                    status, headers, body = send(method, template, query, kind, headers=[("Authorization", "Bearer inac.tivo.x")])

                    self.assertEqual(status, 403)
                    self.assertNotIn("www-authenticate", headers, "403 no finge ser 401")
                    self.assertEqual(json.loads(body), {"detail": auth_mod.FORBIDDEN_DETAIL})

        self.assertEqual(self.service.resolutions, [])
        self.assertEqual(self.events, [], "una identidad invalida no genera auditoria (evita DoS a BigQuery)")

    def test_super_admin_no_se_salta_la_identidad(self):
        # El correo de un SUPER_ADMIN no es un bypass: sin token valido, 401; inactivo, 403.
        for error, expected in ((auth_mod.unauthorized(), 401), (auth_mod.forbidden(), 403)):
            with mock.patch.object(auth_mod.auth_service, "resolve_current_user", side_effect=error):
                for method, template, (klass, query, kind) in protected_routes():
                    if klass != SUPER_ADMIN:
                        continue

                    rl.rate_limiter.reset()

                    with self.subTest(route=f"{method} {template}", expected=expected):
                        self.assertEqual(send(method, template, query, kind, headers=[("Authorization", "Bearer su.per.admin")])[0], expected)

    def test_todas_las_rutas_pasan_por_la_misma_capa_de_identidad(self):
        # Si alguna ruta se saltara get_current_user, esta comprobacion estructural la delataria.
        by_key = {(m, r.path): r for r, _ in api_routes() for m in r.methods}

        for method, template, _ in protected_routes():
            calls = [d.call for d in by_key[(method, template)].dependant.dependencies]

            with self.subTest(route=f"{method} {template}"):
                self.assertTrue(any(c is get_current_user or getattr(c, "__name__", "") in {"enforce_rate_limit", "require_super_admin"}
                                    for c in calls))


# ---------------------------------------------------------------------------
# 3) Matriz por rol sobre TODAS las rutas
# ---------------------------------------------------------------------------
class RoleMatrixAllRoutes(AuthzBase):
    def setUp(self):
        super().setUp()
        double = GuardedCatalogService()
        double.work = self.service.work
        double.organization_of = lambda plan_id: ORG_A          # CAT-OBJETIVOS: todo plan de la matriz es de A
        plans = mock.patch.object(objective_routes, "service", double)
        plans.start()
        self.addCleanup(plans.stop)
        app.dependency_overrides[objective_routes.idempotency_key] = lambda: "k"
        patcher = mock.patch.object(organizations_routes.bigquery_service, "query_to_list", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cases = 0

    @staticmethod
    def expected_allowed(klass, role):
        if klass == AUTHENTICATED:
            return True
        if klass == SUPER_ADMIN:
            return role == "SUPER_ADMIN"

        return role in EXPECTED[klass]

    def test_rol_por_ruta_y_metodo(self):
        for method, template, (klass, query, kind) in protected_routes():
            for role in ("VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN", "SIN_ROL", "ADMIN_OTRA_ORG"):
                rl.rate_limiter.reset()
                self.as_actor(role)
                self.service.work.clear()
                self.events.clear()
                self.cases += 1

                status, headers, body = send(method, template, query, kind, headers=[("Origin", ORIGIN)])
                allowed = self.expected_allowed(klass, role) if role != "ADMIN_OTRA_ORG" or klass in (AUTHENTICATED, SUPER_ADMIN) \
                    else False                                  # ADMIN de B sobre un recurso de A: nunca
                label = f"{role} {method} {template} [{klass}] esperado={'ALLOW' if allowed else '403'} real={status}"

                with self.subTest(label):
                    if allowed:
                        self.assertIn(status, (200, 418), label)
                    else:
                        self.assertEqual(status, 403, label)
                        self.assertEqual(self.service.work, [], label + " (toco trabajo caro)")
                        self.assertIn(json.loads(body)["detail"], DENIED_MESSAGES, label)
                        self.assertTrue(headers.get("x-request-id"), label)
                        self.assertEqual(headers.get("x-content-type-options"), "nosniff", label)
                        self.assertEqual(headers.get("access-control-allow-origin"), ORIGIN, label)
                        self.assertNotIn("www-authenticate", headers, label)

                        for leak in LEAKS:
                            self.assertNotIn(leak, body.decode(), label)

        self.assertEqual(self.cases, len(protected_routes()) * 6)

    def test_resumen_de_la_matriz_por_rol(self):
        allowed_by_role = {r: 0 for r in ("VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN")}

        for method, template, (klass, _, _) in protected_routes():
            for role in allowed_by_role:
                allowed_by_role[role] += self.expected_allowed(klass, role)

        # Las cuentas dependen solo del manifiesto y de A-17; si alguien mueve una ruta de clase, cambia aqui.
        self.assertEqual(allowed_by_role, {"VIEWER": 47, "EDITOR": 67, "ADMIN": 102, "SUPER_ADMIN": 120})

    def test_cada_delete_real_requiere_su_rol_minimo(self):
        deletes = [(m, t, s[0]) for m, t, s in protected_routes() if m == "DELETE"]

        self.assertEqual(sorted(t for _, t, _ in deletes), sorted([
            "/users/roles/{usuario_organizacion_id}", "/catalogs/{catalog_id}", "/catalogs/{catalog_id}/fields/{campo_id}",
            "/catalogs/{catalog_id}/records/{registro_id}", "/catalogs/{catalog_id}/deletion-request",
            "/organizations/{organization_id}/domains/{domain_id}", "/organizations/{organization_id}/logo", "/catalogs/{catalog_id}/reference-protection",
            "/catalogs/{catalog_id}/filter-sets/{filter_id}", "/catalogs/{catalog_id}/filter-default", "/me/photo",
            "/organizations/{organization_id}/favorites/{catalog_id}"]))

        for _, template, klass in deletes:
            minimum = {"READ": "VIEWER", "WRITE_RECORDS": "EDITOR", "MANAGE_FIELDS": "ADMIN", "MANAGE_CATALOG": "ADMIN", SUPER_ADMIN: "SUPER_ADMIN", AUTHENTICATED: "VIEWER"}[klass]
            order = ["VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN"]

            for role in order:
                rl.rate_limiter.reset()
                self.as_actor(role)

                with self.subTest(route=f"DELETE {template}", role=role):
                    status = send("DELETE", template)[0]

                    self.assertEqual(status != 403, order.index(role) >= order.index(minimum))

    def test_metodos_distintos_de_una_misma_ruta_se_protegen_por_separado(self):
        # /catalogs/{id}/records/{rid}: GET (VIEWER) / PUT y DELETE (EDITOR). /catalogs: GET (VIEWER) / POST (ADMIN).
        self.as_actor("VIEWER")

        self.assertNotEqual(send("GET", "/catalogs/{catalog_id}/records/{registro_id}")[0], 403)
        self.assertEqual(send("PUT", "/catalogs/{catalog_id}/records/{registro_id}", kind="json")[0], 403)
        self.assertEqual(send("DELETE", "/catalogs/{catalog_id}/records/{registro_id}")[0], 403)
        self.assertNotEqual(send("GET", "/catalogs", "organization_id=orgA")[0], 403)
        self.assertEqual(send("POST", "/catalogs", kind="create_catalog")[0], 403)

    def test_imagen_exists_es_viewer_y_upload_es_editor(self):
        self.as_actor("VIEWER")

        self.assertNotEqual(send("GET", "/images/catalogs/{catalog_id}/records/{registro_id}/exists", "field_name=FOTO")[0], 403)
        self.assertEqual(send("POST", "/images/catalogs/{catalog_id}/records/{registro_id}", kind="image")[0], 403)

    def test_plantilla_preview_import_records_e_import_file_por_rol(self):
        expected = {"VIEWER": (403, 403, 403, 403), "EDITOR": (1, 1, 1, 403), "ADMIN": (1, 1, 1, 1), "SUPER_ADMIN": (1, 1, 1, 1)}

        for role, wanted in expected.items():
            self.as_actor(role)

            for (method, template, query, kind), want in zip((
                ("GET", "/catalogs/{catalog_id}/import-template", "", None),
                ("POST", "/catalogs/preview-file", "", "preview"),
                ("POST", "/catalogs/{catalog_id}/import-records", "", "file"),
                ("POST", "/catalogs/import-file", "", "import_file"),
            ), wanted):
                rl.rate_limiter.reset()

                with self.subTest(role=role, route=f"{method} {template}"):
                    status = send(method, template, query, kind)[0]

                    self.assertEqual(status == 403, want == 403)

    def test_export_viewer_permitido_sin_rol_y_otra_org_denegados(self):
        for role, denied in (("VIEWER", False), ("SIN_ROL", True), ("ADMIN_OTRA_ORG", True)):
            rl.rate_limiter.reset()
            self.as_actor(role)

            with self.subTest(role=role):
                self.assertEqual(send("GET", "/catalogs/{catalog_id}/export")[0] == 403, denied)

    def test_create_table_solo_admin_y_super_admin(self):
        for role, denied in (("VIEWER", True), ("EDITOR", True), ("ADMIN", False), ("SUPER_ADMIN", False)):
            rl.rate_limiter.reset()
            self.as_actor(role)

            with self.subTest(role=role):
                self.assertEqual(send("POST", "/catalogs/{catalog_id}/create-table")[0] == 403, denied)

    def test_ftp_test_no_existe_ni_para_super_admin_ni_conecta_al_ftp(self):
        # A-19: el diagnostico FTP se retiro de la API; pedir la URL no puede tocar el FTP.
        from app.routes import images as images_routes

        def fail(*args, **kwargs):
            raise AssertionError("se intento usar el FTP")

        with mock.patch.object(images_routes.ftp_service, "list_photos_root", side_effect=fail), \
                mock.patch.object(images_routes.ftp_service, "list_directory", side_effect=fail):
            for role in ("VIEWER", "ADMIN", "SUPER_ADMIN"):
                rl.rate_limiter.reset()
                self.as_actor(role)

                for method in ("GET", "POST", "PUT", "DELETE"):
                    with self.subTest(role=role, method=method):
                        self.assertEqual(send(method, "/images/ftp-test")[0], 404)

            app.dependency_overrides.clear()
            self.assertEqual(send("GET", "/images/ftp-test")[0], 404, "sin token tambien: la ruta no existe")

    def test_ftp_test_no_aparece_en_openapi_ni_en_las_rutas(self):
        self.assertNotIn("ftp-test", json.dumps(app.openapi()))
        self.assertFalse([r.path for r, _ in api_routes() if "ftp-test" in r.path or "ftp_test" in r.path])

    def test_ninguna_ruta_http_expone_un_diagnostico_del_ftp(self):
        # Los unicos endpoints que usan el FTP son los de imagenes (subir / comprobar); ninguno es un "probar conexion".
        from app.routes import images as images_routes

        usan_ftp = {r.path for r, _ in api_routes() if "ftp_service" in inspect.getsource(r.endpoint)}

        self.assertEqual(usan_ftp, {"/images/catalogs/{catalog_id}/records/{registro_id}",
                                    "/images/catalogs/{catalog_id}/records/{registro_id}/exists",
                                    "/catalogs/{catalog_id}/records/{registro_id}"})
        self.assertFalse(hasattr(images_routes, "ftp_test"))


# ---------------------------------------------------------------------------
# 4) IDOR, intercambio de ids, spoofing, 404 (representativo sobre las rutas reales)
# ---------------------------------------------------------------------------
class CrossOrgAndSpoofing(AuthzBase):
    def test_toda_ruta_con_catalog_id_deniega_el_catalogo_de_otra_organizacion(self):
        self.as_actor("ADMIN")

        for method, template, (klass, query, kind) in protected_routes():
            if "{catalog_id}" not in template or klass in (SUPER_ADMIN, PUBLIC):
                continue

            rl.rate_limiter.reset()
            self.service.work.clear()

            with self.subTest(route=f"{method} {template}"):
                self.assertEqual(send(method, template, query, kind, catalog="c2")[0], 403)
                self.assertEqual(self.service.work, [])

    def test_super_admin_si_alcanza_otras_organizaciones(self):
        self.as_actor("SUPER_ADMIN")

        self.assertNotEqual(send("GET", "/catalogs/{catalog_id}/schema", catalog="c2")[0], 403)

    def test_cambiar_solo_organization_id_en_rutas_que_lo_reciben(self):
        self.as_actor("ADMIN")

        for method, template, query, kind in (
            ("GET", "/catalogs", f"organization_id={ORG_B}", None),
            ("POST", "/catalogs", "", "create_catalog"),
            ("POST", "/catalogs/preview-file", "", "preview"),
            ("POST", "/catalogs/import-file", "", "import_file"),
        ):
            rl.rate_limiter.reset()

            with self.subTest(route=f"{method} {template}"):
                self.assertEqual(send(method, template, query, kind, organization=ORG_B)[0], 403)

    def test_campos_de_suplantacion_en_el_cuerpo_no_escalan_permisos(self):
        self.as_actor("VIEWER")
        spoof = json.dumps({**GENERIC_JSON, "organization_id": ORG_A, "organizacion_id": ORG_A, "role": "SUPER_ADMIN",
                            "rol": "ADMIN", "usuario_id": "u-super", "actualizado_por": "root@x.mx", "is_super_admin": True}).encode()

        for method, template, (klass, query, kind) in protected_routes():
            if kind != "json" or klass in (AUTHENTICATED, "READ"):
                continue

            rl.rate_limiter.reset()

            with self.subTest(route=f"{method} {template}"):
                path = concrete(template) + (f"?{query}" if query else "")
                status, _, _ = asyncio.run(arequest(method, path, headers=[("content-type", "application/json")], body=spoof))

                self.assertEqual(status, 403)

        self.assertEqual(self.service.work, [])

    def test_inexistente_es_404_y_sin_permiso_es_403_con_politica_estable(self):
        self.as_actor("ADMIN")

        for template in ("/catalogs/{catalog_id}", "/catalogs/{catalog_id}/schema", "/catalogs/{catalog_id}/records",
                         "/catalogs/{catalog_id}/export"):
            rl.rate_limiter.reset()

            with self.subTest(template=template):
                missing = send("GET", template, catalog="no-existe")
                forbidden = send("GET", template, catalog="c2")

                self.assertEqual(missing[0], 404)
                self.assertEqual(forbidden[0], 403)
                self.assertEqual(json.loads(forbidden[2]), {"detail": az.MSG_DENIED})
                self.assertTrue(missing[1].get("x-request-id") and forbidden[1].get("x-request-id"))


# ---------------------------------------------------------------------------
# 5) Preflight, salud, raiz, limite de frecuencia y auditoria
# ---------------------------------------------------------------------------
class PublicAndTransport(AuthzBase):
    def test_health_y_raiz_son_publicos_y_no_se_limitan(self):
        app.dependency_overrides.clear()

        for category in rl.Category:
            if category is not rl.Category.AUTH_FAILURES:
                for attr in (f"rate_limit_{category.value.lower()}_requests",):
                    patcher = mock.patch.object(rl.limits, attr, 1)
                    patcher.start()
                    self.addCleanup(patcher.stop)

        for method, template in (("GET", "/health"), ("GET", "/")):
            with self.subTest(route=template):
                results = {send(method, template)[0] for _ in range(30)}

                self.assertEqual(results, {200})

        status, headers, body = send("GET", "/health")

        self.assertEqual(json.loads(body)["status"], "ok")
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")

    def test_preflight_cors_de_toda_ruta_protegida_no_exige_jwt_ni_consume_cuota(self):
        app.dependency_overrides.clear()

        for method, template, (_, query, kind) in protected_routes():
            with self.subTest(route=f"{method} {template}"):
                status, headers, _ = send("OPTIONS", template, query, headers=[
                    ("Origin", ORIGIN), ("Access-Control-Request-Method", method), ("Access-Control-Request-Headers", "authorization")])

                self.assertEqual(status, 200)
                self.assertEqual(headers.get("access-control-allow-origin"), ORIGIN)
                self.assertTrue(headers.get("x-request-id"))

        self.assertEqual(len(rl.rate_limiter), 0, "los preflight no tocan ningun cubo de frecuencia")
        self.assertEqual(self.events, [])

    def test_el_limite_pre_auth_agotado_responde_429_aunque_la_ruta_exija_autenticacion(self):
        app.dependency_overrides.clear()

        with mock.patch.object(rl.limits, "rate_limit_auth_failures_requests", 3):
            statuses = [send("GET", "/catalogs/{catalog_id}/schema", headers=[("Authorization", f"Bearer bad{i}.x.y")])[0]
                        for i in range(6)]

        self.assertEqual(statuses[:3], [401, 401, 401])
        self.assertEqual(statuses[3:], [429, 429, 429])

    def test_ruta_protegida_agotada_por_usuario_da_429_no_403(self):
        self.as_actor("VIEWER")

        with mock.patch.object(rl.limits, "rate_limit_export_requests", 2):
            statuses = [send("GET", "/catalogs/{catalog_id}/export")[0] for _ in range(4)]

        self.assertEqual(statuses, [418, 418, 429, 429])

    def test_auditoria_403_autenticado_si_401_y_429_no(self):
        self.as_actor("VIEWER")
        self.assertEqual(send("POST", "/catalogs/{catalog_id}/import-records", kind="file")[0], 403)

        events = rejection_events(self.events)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][2]["outcome"].value, "REJECTED")
        self.assertEqual(events[0][2]["status_code"], 403)

        self.events.clear()
        app.dependency_overrides.clear()

        send("GET", "/catalogs/{catalog_id}/schema")                                              # 401 anonimo
        send("GET", "/catalogs/{catalog_id}/schema", headers=[("Authorization", "Bearer bad.x.y")])  # 401 token invalido

        with mock.patch.object(rl.limits, "rate_limit_auth_failures_requests", 1):
            send("GET", "/auth/me", headers=[("Authorization", "Bearer bad.x.y")])
            self.assertEqual(send("GET", "/auth/me", headers=[("Authorization", "Bearer bad2.x.y")])[0], 429)

        self.assertEqual(self.events, [])

    def test_el_rechazo_de_trabajo_caro_ocurre_antes_de_tocar_nada(self):
        for role, method, template, kind in (("SIN_ROL", "GET", "/catalogs/{catalog_id}/export", None),
                                             ("VIEWER", "POST", "/catalogs/{catalog_id}/import-records", "file"),
                                             ("VIEWER", "POST", "/catalogs/preview-file", "preview"),
                                             ("VIEWER", "POST", "/images/catalogs/{catalog_id}/records/{registro_id}", "image")):
            rl.rate_limiter.reset()
            self.as_actor(role)
            self.service.work.clear()

            with self.subTest(route=f"{method} {template}"):
                self.assertEqual(send(method, template, kind=kind)[0], 403)
                self.assertEqual(self.service.work, [], "BigQuery/parser/Pillow/FTP no se tocaron")

    def test_docs_y_openapi_estan_deshabilitados_en_produccion(self):
        # En produccion main.py no monta la documentacion: nada que clasificar ni exponer.
        from pathlib import Path

        main = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")

        self.assertIn('"docs_url": None, "redoc_url": None, "openapi_url": None', main)
        self.assertIn("settings.is_production", main)


if __name__ == "__main__":
    unittest.main()

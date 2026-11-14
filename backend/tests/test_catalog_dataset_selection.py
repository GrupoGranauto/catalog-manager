"""F-B: seleccion de dataset destino (endpoint de opciones, POST /catalogs, import-file, errores, auditoria, inmutabilidad, sin estado parcial). Sin red: BigQuery y FTP simulados.

    python -m unittest discover -s tests -p "test_catalog_dataset_selection.py" -v
"""

import identity_script
import asyncio
import inspect
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import Forbidden, NotFound

from test_catalog_image_folders import A, ftp_with
from test_import_security import user
from test_rate_limit import api_routes

from app.main import app
from app.routes import catalogs as catalogs_routes
from app.routes import organizations as organizations_routes
from app.services import catalog_dataset_policy as policy
from app.services import catalog_dataset_service as svc_mod
from app.services import catalog_folders as cf
from app.services import catalog_import_service as import_mod
from app.services import catalog_service as cs_mod
from app.services.audit_service import Outcome
from app.services.catalog_dataset_policy import AllowlistEntry, Barrier
from app.services.catalog_dataset_service import CatalogDatasetRejection, CatalogDatasetService, catalog_dataset_service
from app.services.catalog_service import catalog_service

P = "base-maestra-gn"
B = "orgB"
BARRIER = Barrier(
    destinations=frozenset({(P, "raw_a"), (P, "raw_b"), (P, "raw_c")}),
    forbidden=frozenset({"catalog_manager", "catalog_manager_dev", "catalog_manager_backups"}),
    technical=frozenset({(P, "catalog_manager")}),
)
ORG = {"organizacion_id": A, "proyecto_bigquery": P, "dataset_catalogos": "raw_a", "ruta_ftp_base": "/public_html/Fotos/DelBravo/APV/", "url_publica_base": None}


def row(org, dataset, default=False, active=True, project=P):
    return {"organizacion_id": org, "proyecto_bigquery": project, "dataset_bigquery": dataset, "es_default": default, "activo": active}


class Job:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def result(self):
        return self.rows


class World:
    """BigQuery falso: allowlist (None = tabla inexistente), datasets existentes y registro de escrituras y de get_dataset."""

    def __init__(self, allowlist=None, existing=("raw_a", "raw_b", "raw_c", "catalog_manager", "catalog_manager_backups"), unverifiable=()):
        self.allowlist = allowlist
        self.existing = set(existing)
        self.unverifiable = set(unverifiable)
        self.dataset_calls = []
        self.inserts = []
        self.writes = []

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        text = " ".join(sql.split())

        if "organization_catalog_datasets" in text:
            if self.allowlist is None:
                raise NotFound("tabla")

            org = {p.name: p.value for p in job_config.query_parameters}["organizacion_id"]

            return Job([r for r in self.allowlist if r["organizacion_id"] == org])

        if text.startswith("INSERT INTO"):
            self.writes.append(text)

            if "catalogos`" in text and "catalogos_campos" not in text:
                self.inserts.append({p.name: p.value for p in job_config.query_parameters})

        return Job()

    def get_dataset(self, ref):
        self.dataset_calls.append(ref)
        dataset = ref.split(".", 1)[1]

        if dataset in self.unverifiable:
            raise Forbidden("sin permiso")

        if dataset not in self.existing:
            raise NotFound(ref)

        return SimpleNamespace()

    def get_table(self, ref):
        raise NotFound(ref)


def service_for(world, barrier=BARRIER):
    return CatalogDatasetService(client_provider=lambda: world, barrier_provider=lambda: barrier)


def code_of(func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except HTTPException as error:
        return error.status_code, error.detail["code"], error.detail["message"]

    raise AssertionError("no se lanzo HTTPException")


# --- resolver ---------------------------------------------------------------------------------------------------------------------------

class Resolve(unittest.TestCase):
    def world(self, **kwargs):
        return World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_b"), row(A, "raw_c", active=False), row(B, "raw_c", default=True)], **kwargs)

    def resolve(self, world, requested=None, org=ORG, org_id=A):
        return service_for(world).resolve(org, org_id, requested)

    def test_sin_dataset_usa_el_default(self):
        self.assertEqual(self.resolve(self.world()), (P, "raw_a"))

    def test_dataset_explicito_permitido(self):
        self.assertEqual(self.resolve(self.world(), "raw_b"), (P, "raw_b"))

    def test_la_existencia_se_verifica_solo_despues_de_la_politica(self):
        world = self.world()

        for requested in ("raw_c", "raw_x", "catalog_manager", "catalog_manager_backups", "a b", "", "a.b", "x`y"):
            with self.subTest(requested=requested), self.assertRaises(CatalogDatasetRejection):
                self.resolve(world, requested)

        self.assertEqual(world.dataset_calls, [], "ningun dataset rechazado por politica se consulta en BigQuery")

    def test_codigos_estables(self):
        world = self.world()
        cases = {
            "raw_x": ("CATALOG_DATASET_NOT_ALLOWED", 400),          # no esta en la allowlist
            "raw_c": ("CATALOG_DATASET_NOT_ALLOWED", 400),          # inactivo (y de otra organizacion activo)
            "catalog_manager": ("CATALOG_DATASET_NOT_ALLOWED", 400),
            "catalog_manager_backups": ("CATALOG_DATASET_NOT_ALLOWED", 400),
            "a b": ("CATALOG_DATASET_INVALID", 400),
            "": ("CATALOG_DATASET_INVALID", 400),
        }

        for requested, (code, status) in cases.items():
            with self.subTest(requested=requested):
                self.assertEqual(code_of(self.resolve, world, requested)[:2], (status, code))

        self.assertEqual(code_of(self.resolve, world, 5)[1], "CATALOG_DATASET_INVALID")

    def test_dataset_de_otra_organizacion_se_rechaza(self):
        world = World(allowlist=[row(A, "raw_a", default=True), row(B, "raw_b", default=True)])
        self.assertEqual(code_of(self.resolve, world, "raw_b")[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_permitido_por_la_organizacion_pero_no_por_el_entorno(self):
        world = World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_zzz")], existing=("raw_a", "raw_zzz"))
        self.assertEqual(code_of(self.resolve, world, "raw_zzz")[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_metadata_en_la_allowlist_no_se_acepta_ni_como_default(self):
        world = World(allowlist=[row(A, "catalog_manager", default=True)])
        self.assertEqual(code_of(self.resolve, world, None)[1], "CATALOG_DATASET_NOT_ALLOWED")
        self.assertEqual(world.dataset_calls, [])

    def test_inexistente_es_not_found(self):
        world = World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_b")], existing=("raw_a",))
        self.assertEqual(code_of(self.resolve, world, "raw_b")[:2], (400, "CATALOG_DATASET_NOT_FOUND"))

    def test_no_se_puede_verificar_falla_cerrada(self):
        world = World(allowlist=[row(A, "raw_a", default=True)], unverifiable=("raw_a",))
        self.assertEqual(code_of(self.resolve, world, None)[1], "CATALOG_DATASET_NOT_FOUND")

    def test_proyecto_incorrecto_en_la_allowlist(self):
        world = World(allowlist=[row(A, "raw_a", default=True, project="otro-proyecto-x")])
        self.assertEqual(code_of(self.resolve, world, None)[1], "CATALOG_DATASET_NOT_AVAILABLE")

    def test_varias_organizaciones_pueden_compartir_el_mismo_dataset(self):
        world = World(allowlist=[row(A, "raw_a", default=True), row(B, "raw_a", default=True)])
        org_b = dict(ORG, organizacion_id=B)
        self.assertEqual(self.resolve(world, "raw_a"), (P, "raw_a"))
        self.assertEqual(self.resolve(world, "raw_a", org=org_b, org_id=B), (P, "raw_a"))


class Transition(unittest.TestCase):
    def test_tabla_sin_migrar_usa_la_configuracion_de_la_organizacion(self):
        world = World(allowlist=None)
        self.assertEqual(service_for(world).resolve(ORG, A, None), (P, "raw_a"))
        self.assertEqual(code_of(service_for(world).resolve, ORG, A, "raw_b")[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_organizacion_sin_filas_usa_su_configuracion_y_pasa_por_la_barrera(self):
        world = World(allowlist=[row(B, "raw_b", default=True)])
        self.assertEqual(service_for(world).resolve(ORG, A, None), (P, "raw_a"))
        bad = dict(ORG, dataset_catalogos="catalog_manager")
        self.assertEqual(code_of(service_for(world).resolve, bad, A, None)[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_una_allowlist_rota_no_se_esconde_con_el_fallback(self):
        # la organizacion TIENE filas (todas inactivas): la allowlist manda, no se usa dataset_catalogos
        world = World(allowlist=[row(A, "raw_a", default=True, active=False)])
        self.assertEqual(code_of(service_for(world).resolve, ORG, A, None)[1], "CATALOG_DATASET_NOT_AVAILABLE")
        self.assertEqual(world.dataset_calls, [])


# --- opciones ---------------------------------------------------------------------------------------------------------------------------

class Options(unittest.TestCase):
    def options(self, world, org=ORG, org_id=A):
        return service_for(world).options(org, org_id)

    def test_un_dataset(self):
        result = self.options(World(allowlist=[row(A, "raw_a", default=True)]))
        self.assertEqual(result, {"project": P, "datasets": [{"dataset": "raw_a", "is_default": True}]})

    def test_varios_con_el_default_primero(self):
        result = self.options(World(allowlist=[row(A, "raw_b"), row(A, "raw_a", default=True), row(A, "raw_c")]))
        self.assertEqual([d["dataset"] for d in result["datasets"]], ["raw_a", "raw_b", "raw_c"])
        self.assertEqual([d["is_default"] for d in result["datasets"]], [True, False, False])

    def test_inactivos_prohibidos_ajenos_y_de_otra_organizacion_no_aparecen(self):
        world = World(allowlist=[
            row(A, "raw_a", default=True), row(A, "raw_b", active=False), row(A, "catalog_manager"), row(A, "raw_zzz"),
            row(A, "raw_c", project="otro-proyecto-x"), row(B, "raw_c"),
        ], existing=("raw_a", "raw_b", "raw_c", "catalog_manager", "raw_zzz"))

        self.assertEqual(self.options(world)["datasets"], [{"dataset": "raw_a", "is_default": True}])
        self.assertNotIn(f"{P}.catalog_manager", world.dataset_calls, "un dataset prohibido nunca se consulta")

    def test_un_dataset_inexistente_se_omite_sin_romper_la_lista(self):
        world = World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_b")], existing=("raw_b",))
        self.assertEqual(self.options(world)["datasets"], [{"dataset": "raw_b", "is_default": False}])

    def test_lista_vacia_es_not_available_sin_fallback(self):
        for allowlist in ([row(A, "raw_a", default=True, active=False)], [row(A, "catalog_manager", default=True)]):
            with self.subTest(allowlist=allowlist):
                self.assertEqual(code_of(self.options, World(allowlist=allowlist))[:2], (409, "CATALOG_DATASET_NOT_AVAILABLE"))

        self.assertEqual(code_of(self.options, World(allowlist=[row(A, "raw_a", default=True)], existing=()))[1], "CATALOG_DATASET_NOT_AVAILABLE")

    def test_no_enumera_bigquery(self):
        world = World(allowlist=[row(A, "raw_a", default=True)])
        world.list_datasets = mock.Mock(side_effect=AssertionError("list_datasets"))
        self.options(world)
        world.list_datasets.assert_not_called()

    def test_respuesta_solo_con_lo_necesario(self):
        result = self.options(World(allowlist=[row(A, "raw_a", default=True)]))
        self.assertEqual(set(result), {"project", "datasets"})
        self.assertEqual(set(result["datasets"][0]), {"dataset", "is_default"})


class OptionsEndpoint(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.world = World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_b")])

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda oid: dict(ORG)),
            mock.patch.object(catalog_dataset_service, "_client_provider", lambda: self.world),
            mock.patch.object(catalog_dataset_service, "_barrier_provider", lambda: BARRIER),
            mock.patch("app.utils.authorization.audit_service.event", lambda *a, **kw: self.events.append(kw)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, current_user, org=A):
        return organizations_routes.list_catalog_datasets(org, current_user)

    def test_admin_de_la_organizacion_y_super_admin(self):
        for current_user in (user("ADMIN"), user(super_admin=True)):
            self.assertEqual(self.get(current_user)["datasets"][0], {"dataset": "raw_a", "is_default": True})

    def test_viewer_editor_sin_rol_y_admin_de_otra_organizacion_reciben_403(self):
        for current_user in (user("VIEWER"), user("EDITOR"), user(None), user("ADMIN", org="orgZ")):
            with self.subTest(roles=current_user["roles"]), self.assertRaises(HTTPException) as ctx:
                self.get(current_user)

            self.assertEqual(ctx.exception.status_code, 403)

        self.assertEqual(self.world.dataset_calls, [], "sin permiso no se toca BigQuery")

    def test_no_se_enumeran_datasets_de_otra_organizacion(self):
        with self.assertRaises(HTTPException) as ctx:
            self.get(user("ADMIN"), org=B)

        self.assertEqual(ctx.exception.status_code, 403)

    def test_la_ruta_existe_y_es_get(self):
        found = {(method, route.path) for route, _ in api_routes() for method in getattr(route, "methods", ())}
        self.assertIn(("GET", "/organizations/{organization_id}/catalog-datasets"), found)


# --- create_catalog: sin estado parcial -------------------------------------------------------------------------------------------------

class CreateCatalog(unittest.TestCase):
    def setUp(self):
        self.world = World(allowlist=[row(A, "raw_a", default=True), row(A, "raw_b"), row(A, "raw_c", active=False), row(B, "raw_c", default=True)])
        self.ftp = ftp_with()
        self.fields = []

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda org: dict(ORG)),
            mock.patch.object(cs_mod.bigquery_service, "client", self.world),
            mock.patch.object(catalog_dataset_service, "_client_provider", lambda: self.world),
            mock.patch.object(catalog_dataset_service, "_barrier_provider", lambda: BARRIER),
            mock.patch.object(catalog_service, "create_catalog_field", lambda **kw: self.fields.append(kw) or {"status": "ok"}),
            mock.patch.object(cs_mod, "catalog_folder_service", cf.CatalogFolderService(self.ftp)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, **kwargs):
        defaults = dict(organization_id=A, nombre="Gerentes", descripcion="", tabla_bigquery="gerentes", user="u")
        defaults.update(kwargs)

        return catalog_service.create_catalog(**defaults)

    def test_sin_dataset_usa_el_default_y_persiste_proyecto_y_dataset(self):
        result = self.create()
        self.assertEqual((self.world.inserts[0]["proyecto_bigquery"], self.world.inserts[0]["dataset_bigquery"]), (P, "raw_a"))
        self.assertEqual((result["proyecto_bigquery"], result["dataset_bigquery"]), (P, "raw_a"))

    def test_dataset_explicito_permitido(self):
        self.create(dataset_bigquery="raw_b")
        self.assertEqual(self.world.inserts[0]["dataset_bigquery"], "raw_b")
        self.assertEqual(self.world.inserts[0]["proyecto_bigquery"], P)

    def test_dataset_invalido_no_deja_estado_parcial(self):
        cases = {
            "raw_x": "CATALOG_DATASET_NOT_ALLOWED", "raw_c": "CATALOG_DATASET_NOT_ALLOWED", "catalog_manager": "CATALOG_DATASET_NOT_ALLOWED",
            "catalog_manager_backups": "CATALOG_DATASET_NOT_ALLOWED", "a b": "CATALOG_DATASET_INVALID",
        }

        for requested, code in cases.items():
            for kwargs in ({}, {"permite_imagenes": True, "carpeta_imagenes": "Gerentes", "campo_nombre_imagen": "APV_IMG"}, {"tipo_catalogo": "objetivos"}):
                with self.subTest(requested=requested, kwargs=sorted(kwargs)):
                    self.assertEqual(code_of(self.create, dataset_bigquery=requested, **kwargs)[1], code)

        self.assertEqual(self.world.inserts, [], "no se inserta el catalogo")
        self.assertEqual(self.world.writes, [], "ni la fila de control de estructura ni nada mas")
        self.assertEqual(self.ftp.connections, 0, "no se toca el FTP: ninguna carpeta")
        self.assertEqual(self.fields, [], "ningun campo inicial")

    def test_inexistente_no_deja_estado_parcial(self):
        self.world.existing.discard("raw_b")
        self.assertEqual(code_of(self.create, dataset_bigquery="raw_b", permite_imagenes=True, carpeta_imagenes="G")[1], "CATALOG_DATASET_NOT_FOUND")
        self.assertEqual((self.world.writes, self.ftp.connections, self.fields), ([], 0, []))

    def test_normal_con_imagenes_sigue_igual(self):
        self.create(dataset_bigquery="raw_b", permite_imagenes=True, carpeta_imagenes="Gerentes", campo_nombre_imagen="APV_IMG")
        self.assertEqual(self.world.inserts[0]["dataset_bigquery"], "raw_b")
        self.assertEqual(self.world.inserts[0]["ruta_imagenes"], "Gerentes/")
        self.assertEqual([f["nombre_campo"] for f in self.fields], ["APV_IMG", "FOTO"])

    def test_objetivos_funciona_igual_y_sigue_sin_imagenes(self):
        self.create(dataset_bigquery="raw_b", tipo_catalogo="objetivos")
        self.assertEqual((self.world.inserts[0]["tipo_catalogo"], self.world.inserts[0]["dataset_bigquery"]), ("objetivos", "raw_b"))
        self.assertEqual(code_of(self.create, nombre="Otro", tabla_bigquery="otro", tipo_catalogo="objetivos", permite_imagenes=True, dataset_bigquery="raw_b")[1], "OBJECTIVE_IMAGES_NOT_ALLOWED")

    def test_el_proyecto_nunca_se_elige(self):
        self.assertNotIn("proyecto_bigquery", inspect.signature(catalog_service.create_catalog).parameters)
        self.assertNotIn("proyecto", inspect.signature(catalog_dataset_service.resolve).parameters)

    def test_dos_organizaciones_comparten_dataset_si_ambas_lo_tienen(self):
        self.world.allowlist.append(row(B, "raw_a"))
        self.world.allowlist[:] = [r for r in self.world.allowlist]
        org_b = dict(ORG, organizacion_id=B)

        with mock.patch.object(catalog_service, "get_organization", lambda org: dict(org_b)):
            self.create(organization_id=B, dataset_bigquery="raw_a")

        self.assertEqual(self.world.inserts[0]["dataset_bigquery"], "raw_a")


# --- rutas: POST /catalogs e import-file ---------------------------------------------------------------------------------------------------

class CreateRoute(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.created = []
        self.reject_with = None

        def create(**kwargs):
            self.created.append(kwargs)

            if self.reject_with:
                raise CatalogDatasetRejection(self.reject_with)

            return {"status": "ok", "catalogo_id": "c9", "tipo_catalogo": "normal", "proyecto_bigquery": P, "dataset_bigquery": "raw_b"}

        for patcher in (
            mock.patch.object(catalog_service, "create_catalog", create),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: self.events.append((a[1], kw))),
            mock.patch.object(catalogs_routes, "authorize_organization", lambda *a, **kw: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, **data):
        return catalogs_routes.create_catalog(data={"organizacion_id": A, "nombre": "N", "tabla_bigquery": "t", **data}, current_user=user("ADMIN"))

    def test_el_dataset_llega_al_servicio_y_su_ausencia_es_none(self):
        self.post(dataset_bigquery="raw_b")
        self.post()
        self.assertEqual([c["dataset_bigquery"] for c in self.created], ["raw_b", None])

    def test_el_proyecto_enviado_se_ignora(self):
        self.post(dataset_bigquery="raw_b", proyecto_bigquery="otro-proyecto-x")
        self.assertNotIn("proyecto_bigquery", self.created[0])

    def test_exito_se_audita_con_proyecto_dataset_y_tipo_y_la_respuesta_no_filtra_infraestructura(self):
        result = self.post(dataset_bigquery="raw_b")
        action, details = self.events[0]
        self.assertEqual(details["metadata"], {"tipo_catalogo": "normal", "modo_vigencia": None, "project": P, "dataset": "raw_b"})
        self.assertNotIn("proyecto_bigquery", result)
        self.assertNotIn("dataset_bigquery", result)

    def test_el_saneador_de_auditoria_conserva_proyecto_y_dataset(self):
        import json

        from app.services.audit_service import clean_metadata

        saved = json.loads(clean_metadata({"tipo_catalogo": "normal", "modo_vigencia": None, "project": P, "dataset": "raw_b"}))
        self.assertEqual(saved, {"tipo_catalogo": "normal", "modo_vigencia": None, "project": P, "dataset": "raw_b"})

    def test_rechazo_se_audita_rejected_con_codigo_estable_y_sin_evento_de_exito(self):
        for code in ("CATALOG_DATASET_INVALID", "CATALOG_DATASET_NOT_ALLOWED", "CATALOG_DATASET_NOT_FOUND"):
            self.reject_with = code
            self.events.clear()

            with self.assertRaises(CatalogDatasetRejection):
                self.post(dataset_bigquery="x")

            self.assertEqual(len(self.events), 1)
            action, details = self.events[0]
            self.assertEqual(str(action.value), "CREATE_CATALOG")
            self.assertEqual(details["outcome"], Outcome.REJECTED)
            self.assertEqual(details["status_code"], 400)
            self.assertEqual(details["metadata"]["code"], code)
            self.assertNotIn("catalog_id", details)


class ImportFile(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.calls = []
        self.reject_with = None

        async def read(upload):
            return b"A,B\n1,2\n"

        def imported(**kwargs):
            self.calls.append(kwargs)

            if self.reject_with:
                raise CatalogDatasetRejection(self.reject_with)

            return {"catalogo_id": "c9", "campos_creados": [], "registros_insertados": 0}

        for patcher in (
            mock.patch.object(catalogs_routes.catalog_import_service, "import_from_file", imported),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: self.events.append((a[1], kw))),
            mock.patch.object(catalogs_routes, "authorize_organization", lambda *a, **kw: None),
            mock.patch.object(catalogs_routes, "read_import_upload", read),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, **form):
        args = dict(organization_id=A, nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False, campo_nombre_imagen=None, carpeta_imagenes=None,
                    field_types=None, tipo_catalogo=None, dataset_bigquery=None, file=SimpleNamespace(filename="a.csv"), current_user=user("ADMIN"))
        args.update(form)

        return asyncio.run(catalogs_routes.import_catalog_from_file(**args))

    def test_sin_dataset_pasa_none_al_servicio_que_usa_el_default(self):
        self.post()
        self.assertIsNone(self.calls[0]["dataset_bigquery"])

    def test_dataset_vacio_del_formulario_es_el_default(self):
        self.post(dataset_bigquery="")
        self.assertIsNone(self.calls[0]["dataset_bigquery"])

    def test_dataset_explicito_llega_al_servicio(self):
        self.post(dataset_bigquery="raw_b")
        self.assertEqual(self.calls[0]["dataset_bigquery"], "raw_b")

    def test_rechazo_de_dataset_se_audita_con_codigo(self):
        for code in ("CATALOG_DATASET_NOT_ALLOWED", "CATALOG_DATASET_NOT_FOUND"):
            self.reject_with = code
            self.events.clear()

            with self.assertRaises(CatalogDatasetRejection):
                self.post(dataset_bigquery="x")

            action, details = self.events[0]
            self.assertEqual(details["outcome"], Outcome.REJECTED)
            self.assertEqual(details["metadata"]["code"], code)

    def test_objetivos_sigue_rechazado_en_importacion(self):
        with self.assertRaises(HTTPException) as ctx:
            self.post(tipo_catalogo="objetivos", dataset_bigquery="raw_b")

        self.assertEqual(ctx.exception.detail["code"], "CATALOG_TYPE_IMPORT_NOT_SUPPORTED")
        self.assertEqual(self.calls, [])

    def test_una_sola_validacion_el_servicio_de_importacion_delega_en_create_catalog(self):
        source = inspect.getsource(import_mod.CatalogImportService.import_from_file) if hasattr(import_mod, "CatalogImportService") else inspect.getsource(import_mod)
        self.assertIn("dataset_bigquery=dataset_bigquery", source)

        for forbidden in ("catalog_dataset_service", "catalog_dataset_policy", "get_dataset", "organization_catalog_datasets"):
            self.assertNotIn(forbidden, inspect.getsource(import_mod), f"import no debe duplicar la validacion ({forbidden})")


class ImportToCreateCatalog(unittest.TestCase):
    def test_import_from_file_pasa_el_dataset_a_create_catalog(self):
        seen = {}

        def create(**kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop")

        with mock.patch.object(import_mod.catalog_service, "create_catalog", create):
            with self.assertRaises(RuntimeError):
                import_mod.catalog_import_service.import_from_file(
                    organization_id=A, nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False, campo_nombre_imagen=None,
                    filename="a.csv", content=b"A,B\n1,2\n", user="u", dataset_bigquery="raw_b",
                )

        self.assertEqual(seen["dataset_bigquery"], "raw_b")
        self.assertEqual(seen["tipo_catalogo"], "normal")


# --- inmutabilidad ----------------------------------------------------------------------------------------------------------------------

class Immutable(unittest.TestCase):
    def test_no_existe_endpoint_para_cambiar_el_dataset_de_un_catalogo(self):
        for route, _ in api_routes():
            path = getattr(route, "path", "")
            methods = set(getattr(route, "methods", ()) or ()) & {"PUT", "PATCH", "POST"}

            if re.fullmatch(r"/catalogs/\{catalog_id\}", path):
                self.assertFalse(methods, "no hay PUT/PATCH/POST sobre /catalogs/{id}")

            self.assertNotIn("dataset", path.replace("catalog-datasets", ""), path)

    def test_solo_el_alta_y_la_importacion_aceptan_dataset(self):
        source = Path(catalogs_routes.__file__).read_text(encoding="utf8")
        handlers = re.split(r"\n(?=@router\.)", source)
        accepting = [h.split("\n", 2)[0] for h in handlers if "dataset_bigquery" in h]

        self.assertEqual(sorted(accepting), ['@router.post("")', '@router.post("/import-file")'])

    def test_los_servicios_de_edicion_no_escriben_dataset_bigquery(self):
        for name in ("update_catalog_field", "reorder_catalog_fields", "reactivate_catalog", "deactivate_catalog", "update_record"):
            function = getattr(catalog_service, name, None)

            if function is not None:
                self.assertNotIn("dataset_bigquery =", inspect.getsource(function).replace("  ", " "), name)

    def test_el_codigo_inmutable_esta_definido(self):
        error = CatalogDatasetRejection(svc_mod.CATALOG_DATASET_IMMUTABLE)
        self.assertEqual((error.status_code, error.detail["code"]), (409, "CATALOG_DATASET_IMMUTABLE"))


class ErrorContract(unittest.TestCase):
    def test_todos_los_codigos_tienen_mensaje_y_estado(self):
        for code in ("INVALID", "NOT_ALLOWED", "NOT_FOUND", "IMMUTABLE", "NOT_AVAILABLE"):
            error = CatalogDatasetRejection(f"CATALOG_DATASET_{code}")
            self.assertEqual(set(error.detail), {"code", "message"})
            self.assertTrue(error.detail["message"])

    def test_cada_motivo_de_la_politica_tiene_codigo(self):
        reasons = {v for k, v in vars(policy).items() if k.startswith("REASON_")}
        self.assertEqual(reasons, set(svc_mod.REASON_TO_CODE))

    def test_los_mensajes_no_filtran_infraestructura(self):
        for message in svc_mod.MESSAGES.values():
            for leak in ("base-maestra", "raw_", "catalog_manager", "bigquery"):
                self.assertNotIn(leak, message.lower())


if __name__ == "__main__":
    unittest.main()

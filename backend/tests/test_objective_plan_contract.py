"""CAT-OBJETIVOS V1: contrato interfaz <-> API. Reproduce contra las rutas reales las peticiones que envia frontend/src/lib/objectivePlanApi.ts
(fixtures/objective_plan_ui_requests.json, comprobado por frontend/tests/objectivePlanContract.test.mjs). Repositorio, llaves y catalogos ficticios; sin red.

    python -m unittest discover -s tests -p "test_objective_plan_contract.py" -v
"""

import asyncio
import json
import os
import pathlib
import re
import unittest
from datetime import date
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.config import settings
    from app.main import app
    from app.routes import catalogs as catalogs_routes
    from app.routes import objective_plans as routes
    from app.services import objective_plan as op
    from app.services import objective_plan_members as members_mod
    from app.services import objective_plan_service as service_mod
    from app.services.audit_service import audit_service
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user

from test_authorization import ORG_A, ORG_B, arequest, user
from test_objective_plan_security import DESTINATION, NOW, MemoryRepo, Provider

REQUESTS = json.loads((pathlib.Path(__file__).parent / "fixtures" / "objective_plan_ui_requests.json").read_text(encoding="utf-8"))
GRANTS = [(ORG_A, "c1")]

ADMIN = user("u-admin", [(ORG_A, "ADMIN")])
ACTORS = {
    "SUPER_ADMIN": user("u-super", super_admin=True),
    "ADMIN": ADMIN,
    "EDITOR_CON_PERMISOS": user("u-editor", [(ORG_A, "EDITOR")], grants=GRANTS),
    "EDITOR_CORRECTOR": user("u-corrector", [(ORG_A, "EDITOR")], grants=GRANTS),
    "EDITOR_APROBADOR": user("u-approver", [(ORG_A, "EDITOR")], grants=GRANTS),
    "EDITOR_SIN_PERMISOS": user("u-plain", [(ORG_A, "EDITOR")], grants=GRANTS),
    "VIEWER": user("u-viewer", [(ORG_A, "VIEWER")], grants=GRANTS),
    "OTRA_ORGANIZACION": user("u-admin-b", [(ORG_B, "ADMIN")]),
}

CATALOG = {"catalogo_id": "c1", "organizacion_id": ORG_A, "nombre": "Sucursales demo", "tabla_bigquery": "demo", "activo": True,
           "campo_nombre_imagen": None, "ruta_imagenes": None, "permite_imagenes": False}
FIELD = {"campo_id": "campo-nombre", "catalogo_id": "c1", "nombre_campo": "nombre", "etiqueta": "Nombre", "tipo_dato": "STRING", "orden": 1,
         "requerido": False, "activo": True, "es_llave": False, "visible": True, "editable": True}


class Repo(MemoryRepo):
    def __init__(self):
        super().__init__()
        self.control = {ORG_A: 0, ORG_B: 0}
        self.members = {(ORG_A, actor["usuario_id"]): {"super_admin": actor["is_super_admin"]} for actor in ACTORS.values() if actor["usuario_id"] != "u-admin-b"}
        self.members[(ORG_A, "u-admin2")] = {"super_admin": False}


    calendar = ""

    def calendar_table(self, organization_id):
        return True, self.calendar

    def save_calendar_table(self, organization_id, table, user_id):
        self.calendar = table

    def calendar_rows(self, table, sql, start, end, organization_id):
        return [{"mes": "2027-01", "periodo": "SEMANA 1", "desde": date(2027, 1, 1), "hasta": date(2027, 1, 3)},
                {"mes": "2027-02", "periodo": "SEMANA 1", "desde": date(2027, 2, 3), "hasta": date(2027, 2, 7)}]


class Catalogs:
    def get_catalogs(self, organization_id, activo=True):
        return [dict(CATALOG)] if organization_id == ORG_A else []

    def get_catalog(self, catalog_id):
        return dict(CATALOG)

    def get_catalog_fields(self, catalog_id):
        return [dict(FIELD)]


class Contract(unittest.TestCase):
    publication = False
    keys = True

    def setUp(self):
        self.repo = Repo()
        provider = Provider(available=self.keys)
        self.service = service_mod.ObjectivePlanService(self.repo, members_mod.Members(provider), lambda: NOW)

        for target, name, value in (
            (settings, "objective_plans_enabled", True), (settings, "objective_plans_publication_enabled", self.publication),
            (service_mod, "is_plan_destination", lambda s, project, dataset: (project, dataset) == DESTINATION),
            (service_mod.catalog_service, "get_catalog", Catalogs().get_catalog),
            (routes, "service", self.service),
            (catalogs_routes, "catalog_service", Catalogs()),
            (audit_service, "event", lambda *args, **kwargs: True),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.service.set_approvers(ADMIN, ORG_A, ["u-approver"])
        configuration = REQUESTS["create"]["body"]["configuracion"]
        self.plan = self.service.create(ADMIN, ORG_A, "Plan demo", op.PROPOSED_DATASET, configuration)["plan_id"]
        self.service.set_permissions(ADMIN, ORG_A, "u-editor", None, ["capturar", "publicar", "anular"])
        self.service.set_permissions(ADMIN, ORG_A, "u-approver", None, ["capturar"])          # agregado al plan: sin eso un editor no lo ve
        self.service.set_permissions(ADMIN, ORG_A, "u-corrector", None, ["capturar", "anular", "corregir_cerrado"])

    def send(self, name, actor="ADMIN", replace=(), headers=None, body=None):
        request = REQUESTS[name]
        app.dependency_overrides[get_current_user] = lambda: ACTORS[actor]
        rl.rate_limiter.reset()
        text = json.dumps(request["body"] if body is None else body)

        for old, new in (("PLAN", self.plan), *replace):
            text = text.replace(f'"{old}"', f'"{new}"')

        path = request["path"].replace("/PLAN", f"/{self.plan}")
        payload = b"" if request["body"] is None else text.encode()
        sent = list((request["headers"] if headers is None else headers).items())
        status, _, raw = asyncio.run(arequest(request["method"], path, headers=sent, body=payload))

        return status, json.loads(raw)

    def ok(self, name, actor="ADMIN", **kwargs):
        status, data = self.send(name, actor, **kwargs)
        self.assertIn(status, (200, 201), (name, actor, data))
        return data

    def capture(self):
        self.ok("saveDraft", "EDITOR_CON_PERMISOS")
        return self.ok("block", "EDITOR_APROBADOR")

    def approve(self, block):
        return self.ok("approve", "EDITOR_APROBADOR", replace=(("DIGEST".ljust(64, "0"), block["digest"]),))


class Requests(Contract):
    """V1.1: cada peticion del adaptador existe y su forma se acepta (ni 405 ni 422 ni ruta inexistente)."""

    def test_todas_las_peticiones_las_reconoce_una_ruta(self):
        for name in REQUESTS:
            with self.subTest(name):
                status, data = self.send(name)
                self.assertNotIn(status, (405, 422, 500), data)
                self.assertNotEqual(data, {"detail": "Not Found"}, name)

    def test_nombres_de_columna_de_catalogos_son_los_del_servicio(self):
        source = pathlib.Path(service_mod.catalog_service.__class__.__module__.replace(".", "/") + ".py")
        text = (pathlib.Path(__file__).parents[1] / source).read_text(encoding="utf-8")

        for column in ("catalogo_id", "nombre", "campo_id", "etiqueta", "nombre_campo"):
            self.assertRegex(text, rf"\b{re.escape(column)}\b")


class Shapes(Contract):
    """V1.2: la respuesta trae todos los campos que la interfaz usa."""

    publication = True

    def assertKeys(self, found, expected):
        self.assertEqual(set(expected) - set(found), set(), found)

    def test_configuracion_y_listas(self):
        self.assertKeys(self.ok("destinations")[0], ("proyecto", "dataset"))
        self.assertKeys(self.ok("catalogs")["data"][0], ("catalogo_id", "nombre"))
        self.assertKeys(self.ok("catalogFields")["fields"][0], ("campo_id", "etiqueta", "nombre_campo"))
        self.assertKeys(self.ok("people")[0], ("usuario_id", "nombre"))
        detail = self.ok("detail")
        self.assertKeys(detail, ("plan_id", "nombre", "organizacion_id", "destino", "configuracion", "aprobadores", "capacidades"))
        self.assertKeys(detail["destino"], ("proyecto", "dataset"))
        self.assertKeys(detail["configuracion"], ("version", "dimensions", "indicators", "blocks", "calendar_version", "calendar_timezone", "approvers",
                                                  "reconciliations", "variation_warning", "periods"))
        self.assertKeys(detail["configuracion"]["periods"][0], ("key", "start", "end", "calendar_version", "closed"))
        self.assertKeys(self.ok("create", body={**REQUESTS["create"]["body"], "dataset": op.PROPOSED_DATASET}), ("plan_id",))
        self.assertEqual(self.ok("reconfigure"), {"version": 2})
        self.ok("setPermissions")

    def test_tabla_de_dias_y_sus_periodos(self):
        self.assertEqual(self.ok("saveCalendarTable", "SUPER_ADMIN"), {"disponible": True, "tabla": "otro-proyecto.calendarios.dias"})
        self.assertEqual(self.ok("calendarTable"), {"disponible": True, "tabla": "otro-proyecto.calendarios.dias"})
        self.assertEqual(self.ok("calendarPeriods")[0], {"key": "2027-01 SEMANA 1", "start": "2027-01-01", "end": "2027-01-03"})

    def test_borrador_con_la_publicacion_apagada(self):
        with mock.patch.object(settings, "objective_plans_publication_enabled", False):
            block = self.capture()

        self.assertKeys(block, ("draft_version", "digest", "approved_by", "capturers", "correction_reason", "reasons", "values", "published"))
        self.assertKeys(block["values"][0], ("key", "value"))
        self.assertKeys(block["values"][0]["key"], ("period", "block", "members", "indicator"))
        self.assertIsInstance(self.ok("checks"), list)

    def test_guardar_publica_y_queda_en_el_historial(self):
        self.assertEqual(self.ok("saveDraft", "EDITOR_CON_PERMISOS"), {"draft_version": 1, "publicado": True, "celdas": 1})
        self.assertEqual(self.ok("planUsers")[0].keys(), {"usuario_id", "todos"})
        published = self.ok("block")["published"][0]
        self.assertKeys(published, ("key", "value", "version", "member_labels", "block_label", "indicator_label"))
        self.assertTrue(all(published["member_labels"]), published)
        self.assertTrue(published["indicator_label"], published)
        history = self.ok("history")
        self.assertKeys(history, ("total", "versiones"))
        self.assertKeys(history["versiones"][0], ("lote_id", "periodo", "bloque", "miembro_1", "miembro_2", "indicador", "version", "estado", "valor", "motivo",
                                                  "publicado_por", "publicado_por_nombre", "aprobado_por", "fecha_publicacion"))


class Roles(Contract):
    """V1.3: lo que la interfaz no ofrece, la API no lo concede; lo que ofrece, no responde 403."""

    CONFIGURE = ("destinations", "people", "create", "reconfigure", "setPermissions", "planUsers", "calendarTable", "calendarPeriods")

    def offered(self, actor):
        """Lo que la interfaz ofrece, calculado igual que ella: capacidades del detalle y rol para el historial."""

        status, data = self.send("detail", actor)

        if status != 200:
            return set()

        capabilities, role = set(data["capacidades"]), {"SUPER_ADMIN": "SUPER_ADMIN", "ADMIN": "ADMIN"}.get(actor)
        offered = {"detail", "block", "checks", "members", "history"}
        offered |= set(self.CONFIGURE) if "configurar" in capabilities else set()
        offered |= {"saveDraft"} if "capturar" in capabilities else set()
        offered |= {"publish"} if "publicar" in capabilities else set()
        offered |= {"voidCell"} if "anular" in capabilities else set()
        offered |= {"pending", "approve", "approveReopen", "approveVoid"} if "aprobar" in capabilities else set()
        offered |= {"reopen"} if "corregir_cerrado" in capabilities else set()
        offered |= {"saveCalendarTable"} if role == "SUPER_ADMIN" else set()          # la ruta de la tabla de dias exige superadministrador

        return offered

    def test_matriz_por_rol(self):
        names = [name for name in REQUESTS if name not in ("catalogs", "catalogFields")]          # rutas de catalogos: matriz propia en test_route_auth

        for actor in ACTORS:
            offered = self.offered(actor)

            for name in names:
                with self.subTest(actor=actor, operacion=name):
                    self.setUp()
                    status, data = self.send(name, actor, body={**REQUESTS[name]["body"], "dataset": op.PROPOSED_DATASET} if name == "create" else None)

                    if name in offered:
                        self.assertNotIn(status, (403, 404), (status, data))
                    elif actor == "OTRA_ORGANIZACION":
                        self.assertIn(status, (403, 404), (status, data))
                    else:
                        # Publicar y anular responden 409 antes de mirar permisos: la publicacion esta apagada.
                        self.assertIn(status, (403, 409) if name in ("publish", "voidCell") else (403,), (status, data))


class Errors(Contract):
    """V1.4: el codigo y el mensaje que la pantalla muestra."""

    def assertProblem(self, result, status, code):
        self.assertEqual(result[0], status, result)
        self.assertEqual(result[1]["detail"]["code"], code, result)
        self.assertTrue(result[1]["detail"]["message"])

    def test_funcion_apagada(self):
        with mock.patch.object(settings, "objective_plans_enabled", False):
            for name in ("detail", "block", "saveDraft", "history"):
                self.assertProblem(self.send(name), 404, "OBJECTIVE_PLANS_DISABLED")

    def test_borrador_en_conflicto_clave_ausente_y_publicacion_bloqueada(self):
        self.capture()
        self.assertProblem(self.send("saveDraft", "EDITOR_CON_PERMISOS"), 409, "PLAN_DRAFT_CONFLICT")
        self.assertProblem(self.send("publish", "EDITOR_CON_PERMISOS", headers={}), 428, "PLAN_IDEMPOTENCY_REQUIRED")
        self.assertProblem(self.send("publish", "EDITOR_CON_PERMISOS"), 409, "PLAN_PUBLICATION_BLOCKED")
        self.assertProblem(self.send("voidCell", "EDITOR_CON_PERMISOS"), 409, "PLAN_PUBLICATION_BLOCKED")


class Members(Contract):
    """F30: la pantalla recibe las llaves de la dimension con su presentacion, solo quien puede ver el plan."""

    def test_entrega_llaves_y_presentacion(self):
        self.assertEqual(self.ok("members"), [{"key": "centro", "label": "Nombre centro"}])

    def test_sin_acceso_al_plan_o_dimension_ajena_no_entrega_nada(self):
        status, data = self.send("members", "VIEWER")
        self.assertIn(status, (403, 404), data)
        status, data = self.send("members", "ADMIN", replace=())
        self.assertEqual(status, 200, data)
        app.dependency_overrides[get_current_user] = lambda: ACTORS["ADMIN"]
        rl.rate_limiter.reset()
        status, _, raw = asyncio.run(arequest("GET", f"/objective-plans/{self.plan}/dimensions/ajena/members", headers=[], body=b""))
        self.assertEqual((status, json.loads(raw)["detail"]["code"]), (404, "PLAN_DIMENSION_UNKNOWN"))


class WithoutKeys(Contract):
    """V1.5: sin proveedor de llaves no se captura ni se revisa nada."""

    keys = False

    def test_falla_cerrada(self):
        for name in ("saveDraft", "checks", "members"):
            status, data = self.send(name, "EDITOR_CON_PERMISOS")
            self.assertEqual((status, data["detail"]["code"]), (409, "PLAN_DIMENSIONS_UNAVAILABLE"), data)


if __name__ == "__main__":
    unittest.main()

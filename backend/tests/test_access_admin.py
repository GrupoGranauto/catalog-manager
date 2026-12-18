"""Administracion global de accesos (`/access`): alcance, concesion, cambio de rol, revocacion, catalogos, ultimo ADMIN, cache y auditoria.

El servicio se prueba contra un repositorio EN MEMORIA que refleja la semantica del SQL real (la forma del SQL se prueba aparte, con un
cliente de BigQuery que solo registra), y el gate de plataforma con la misma resolucion de identidad que usa la app. Sin red.

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_auth_security import AuthBase, FakeClient, FakeJob, make_token, mod
from test_authorization import arequest

from app.main import app
from app.routes import access as access_routes
from app.services import access_service as access_mod
from app.services.access_service import AccessRepository, AccessService, MSG_LAST_ADMIN
from app.services.audit_service import AuditAction, audit_service
from app.utils.auth import get_current_user

ROOT = Path(__file__).resolve().parents[2]
A, B, C = "orgA", "orgB", "orgC"


def person(uid, roles=(), super_admin=False):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles], "catalog_grants": []}


SUPER = person("sa", super_admin=True)
ADMIN_A = person("u-admin-a", [(A, "ADMIN")])
ADMIN_A2 = person("u-admin-a2", [(A, "ADMIN")])
ADMIN_B = person("u-admin-b", [(B, "ADMIN")])
VIEWER = person("u-viewer", [(A, "VIEWER")])
EDITOR = person("u-editor", [(A, "EDITOR")])


class MemoryRepo:
    """Misma semantica que AccessRepository, sobre listas."""

    def __init__(self):
        self.users = {}
        self.orgs = {A: {"organizacion_id": A, "nombre": "Huerpel", "codigo": "HUERPEL", "activo": True},
                     B: {"organizacion_id": B, "nombre": "Mena", "codigo": "MENA", "activo": True},
                     C: {"organizacion_id": C, "nombre": "Prueba", "codigo": "PRUEBA", "activo": True}}
        self.catalogs = {
            "c1": {"catalogo_id": "c1", "organizacion_id": A, "nombre": "Personal", "activo": True},
            "c3": {"catalogo_id": "c3", "organizacion_id": A, "nombre": "Objetivos", "activo": True},
            "c4": {"catalogo_id": "c4", "organizacion_id": A, "nombre": "Vacaciones", "activo": True},
            "cx": {"catalogo_id": "cx", "organizacion_id": A, "nombre": "Inactivo", "activo": False},
            "c9": {"catalogo_id": "c9", "organizacion_id": B, "nombre": "Inventario", "activo": True},
            "c10": {"catalogo_id": "c10", "organizacion_id": B, "nombre": "Personal B", "activo": True},
        }
        self.uo, self.uc, self.fail = [], [], {}
        self.counter = 0

        for uid, email in (("u-admin-a", "admin-a@x.mx"), ("u-admin-a2", "admin-a2@x.mx"), ("u-admin-b", "admin-b@x.mx"), ("u-ana", "ana@grupogranauto.mx"),
                           ("u-rh", "rh@x.mx"), ("u-nobody", "nobody@x.mx"), ("u-only-b", "onlyb@x.mx"), ("u-both", "both@x.mx")):
            self.add_user(uid, email)
        self.add_user("u-inactive", "off@x.mx", activo=False)
        self.users["u-rh"]["nombre"] = "Recursos Humanos"
        self.link("u-admin-a", A, "ADMIN")
        self.link("u-admin-b", B, "ADMIN")
        self.link("u-only-b", B, "VIEWER", ["c9"])
        self.link("u-both", A, "VIEWER", ["c1"])
        self.link("u-both", B, "EDITOR", ["c9"])

    # --- construccion ---
    def add_user(self, uid, email, activo=True):
        self.users[uid] = {"usuario_id": uid, "email": email, "nombre": email.split("@")[0], "activo": activo}

    def next(self, prefix):
        self.counter += 1

        return f"{prefix}-{self.counter}"

    def link(self, uid, org, rol, cats=()):
        uo_id = self.next("uo")
        self.uo.append({"usuario_organizacion_id": uo_id, "usuario_id": uid, "organizacion_id": org, "rol": rol, "activo": True})

        for cat in cats:
            self.uc.append({"usuario_catalogo_id": self.next("uc"), "usuario_id": uid, "organizacion_id": org, "catalogo_id": cat, "activo": True})

        return uo_id

    def maybe_fail(self, name):
        if name in self.fail:
            raise self.fail[name]

    # --- mismas operaciones que AccessRepository ---
    def get_user(self, usuario_id):
        return dict(self.users[usuario_id]) if usuario_id in self.users else None

    def find_user_by_email(self, email):
        return next((dict(u) for u in self.users.values() if u["email"].lower() == email), None)

    def list_users(self, like, limit):
        text = like[1:-1].replace("\\%", "%").replace("\\_", "_").replace("\\\\", "\\") if like else ""
        rows = [u for u in self.users.values() if text in u["email"].lower() or text in u["nombre"].lower()]

        return [dict(u) for u in sorted(rows, key=lambda u: u["email"].lower())][:limit]

    def list_organizations(self, ids):
        return [dict(o) for o in sorted(self.orgs.values(), key=lambda o: o["nombre"]) if o["activo"] and (ids is None or o["organizacion_id"] in ids)]

    def list_catalogs(self, org_ids):
        return [dict(c) for c in sorted(self.catalogs.values(), key=lambda c: c["nombre"]) if c["activo"] and c["organizacion_id"] in org_ids]

    def _active_org(self, org):
        return self.orgs[org]["activo"]

    def list_assignments(self, usuario_ids):
        return [{**a, "organizacion_nombre": self.orgs[a["organizacion_id"]]["nombre"], "organizacion_codigo": self.orgs[a["organizacion_id"]]["codigo"]}
                for a in self.uo if a["activo"] and a["usuario_id"] in usuario_ids and self._active_org(a["organizacion_id"])]

    def get_assignment(self, uo_id):
        return next((dict(a) for a in self.uo if a["usuario_organizacion_id"] == uo_id and a["activo"] and self._active_org(a["organizacion_id"])), None)

    def find_active_assignment(self, usuario_id, org):
        return next(({"usuario_organizacion_id": a["usuario_organizacion_id"], "rol": a["rol"]} for a in self.uo
                     if a["usuario_id"] == usuario_id and a["organizacion_id"] == org and a["activo"]), None)

    def count_active_admins(self, org):
        return len({a["usuario_id"] for a in self.uo if a["organizacion_id"] == org and a["activo"] and a["rol"] == "ADMIN"
                    and self.users[a["usuario_id"]]["activo"]})

    def insert_assignment(self, uo_id, usuario_id, org, rol):
        self.maybe_fail("insert_assignment")
        self.uo.append({"usuario_organizacion_id": uo_id, "usuario_id": usuario_id, "organizacion_id": org, "rol": rol, "activo": True})

    def update_roles(self, uo_ids, rol):
        self.maybe_fail("update_roles")
        rows = [a for a in self.uo if a["usuario_organizacion_id"] in uo_ids and a["activo"]]

        for a in rows:
            a["rol"] = rol

        return len(rows)

    def deactivate_assignment(self, uo_id):
        rows = [a for a in self.uo if a["usuario_organizacion_id"] == uo_id and a["activo"]]

        for a in rows:
            a["activo"] = False

        return len(rows)

    def list_catalog_assignments(self, usuario_ids):
        seen, out = set(), []

        for r in self.uc:
            cat = self.catalogs.get(r["catalogo_id"])

            if r["activo"] and r["usuario_id"] in usuario_ids and cat and cat["activo"] and cat["organizacion_id"] == r["organizacion_id"]:
                key = (r["usuario_id"], r["organizacion_id"], r["catalogo_id"])
                if key not in seen:
                    seen.add(key)
                    out.append({"usuario_id": r["usuario_id"], "organizacion_id": r["organizacion_id"], "catalogo_id": r["catalogo_id"],
                                "catalogo_nombre": cat["nombre"]})

        return sorted(out, key=lambda r: r["catalogo_nombre"])

    def active_catalog_ids(self, usuario_id, org):
        return {r["catalogo_id"] for r in self.uc if r["usuario_id"] == usuario_id and r["organizacion_id"] == org and r["activo"]}

    def insert_catalog_rows(self, row_ids, usuario_id, org, catalog_ids, actor_id):
        self.maybe_fail("insert_catalog_rows")

        for rid, cid in zip(row_ids, catalog_ids):
            self.uc.append({"usuario_catalogo_id": rid, "usuario_id": usuario_id, "organizacion_id": org, "catalogo_id": cid, "activo": True,
                            "creado_por": actor_id})

    def deactivate_catalog_rows(self, usuario_id, org, catalog_ids=None):
        self.maybe_fail("deactivate_catalog_rows")
        rows = [r for r in self.uc if r["usuario_id"] == usuario_id and r["organizacion_id"] == org and r["activo"]
                and (catalog_ids is None or r["catalogo_id"] in catalog_ids)]

        for r in rows:
            r["activo"] = False

        return len(rows)

    def deactivate_catalog_rows_by_id(self, row_ids):
        self.maybe_fail("deactivate_catalog_rows_by_id")
        rows = [r for r in self.uc if r["usuario_catalogo_id"] in row_ids and r["activo"]]

        for r in rows:
            r["activo"] = False

        return len(rows)

    # --- lo que resolveria AuthService (mismas condiciones que sus consultas) ---
    def roles_for(self, usuario_id):
        return [{"organizacion_id": a["organizacion_id"], "rol": a["rol"]} for a in self.uo
                if a["usuario_id"] == usuario_id and a["activo"] and self._active_org(a["organizacion_id"])]

    def grants_for(self, usuario_id):
        out = set()

        for r in self.uc:
            cat = self.catalogs.get(r["catalogo_id"])
            link = [a for a in self.uo if a["usuario_id"] == usuario_id and a["organizacion_id"] == r["organizacion_id"] and a["activo"]
                    and a["rol"] in ("VIEWER", "EDITOR")]

            if (r["usuario_id"] == usuario_id and r["activo"] and link and self._active_org(r["organizacion_id"]) and cat and cat["activo"]
                    and cat["organizacion_id"] == r["organizacion_id"]):
                out.add((r["organizacion_id"], r["catalogo_id"]))

        return [{"organizacion_id": o, "catalogo_id": c} for o, c in sorted(out)]

    def active_uc(self, usuario_id, org):
        return sorted(r["catalogo_id"] for r in self.uc if r["usuario_id"] == usuario_id and r["organizacion_id"] == org and r["activo"])

    def uo_for(self, usuario_id, org, active=True):
        return [a for a in self.uo if a["usuario_id"] == usuario_id and a["organizacion_id"] == org and a["activo"] == active]


class AccessCase(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryRepo()
        self.service = AccessService(self.repo)
        self.events = []
        patcher = mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((actor, action, kw)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def code(self, status, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            func(*args, **kwargs)

        self.assertEqual(caught.exception.status_code, status)

        return caught.exception.detail["code"] if isinstance(caught.exception.detail, dict) else caught.exception.detail

    def uo_id(self, usuario_id, org):
        return self.repo.uo_for(usuario_id, org)[0]["usuario_organizacion_id"]

    def actions(self):
        return [e[1] for e in self.events]

    def second_org(self, usuario_id, rol):
        """Cada persona conserva al menos una organizacion: para poder revocar una se le asigna otra."""

        self.repo.insert_assignment(f"extra-{usuario_id}", usuario_id, C, rol)


class Scope(AccessCase):
    def test_admin_administra_su_organizacion(self):
        result = self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])

        self.assertEqual(result["status"], "ok")

    def test_admin_no_administra_una_organizacion_ajena(self):
        self.assertEqual(self.code(403, self.service.grant_organization, ADMIN_A, usuario_id="u-ana", organizacion_id=B, rol="VIEWER",
                                   catalogo_ids=["c9"]), "ACCESS_SCOPE_DENIED")
        self.assertEqual(self.repo.uo_for("u-ana", B), [])
        self.assertEqual(self.repo.uc[-1]["usuario_id"], "u-both")                 # no se escribio nada

    def test_un_id_de_vinculo_ajeno_no_se_puede_tocar(self):
        foreign = self.uo_id("u-only-b", B)

        for call in (lambda: self.service.change_role(ADMIN_A, foreign, "EDITOR"), lambda: self.service.revoke_organization(ADMIN_A, foreign),
                     lambda: self.service.add_catalogs(ADMIN_A, foreign, ["c10"]), lambda: self.service.revoke_catalog(ADMIN_A, foreign, "c9")):
            self.assertEqual(self.code(403, call), "ACCESS_SCOPE_DENIED")

        self.assertEqual(self.repo.active_uc("u-only-b", B), ["c9"])
        self.assertEqual(self.repo.uo_for("u-only-b", B)[0]["rol"], "VIEWER")

    def test_super_admin_administra_todo(self):
        for org in (A, B, C):                                                      # el rol es unico por persona
            result = self.service.grant_organization(SUPER, usuario_id="u-rh", organizacion_id=org, rol="ADMIN")
            self.assertEqual(result["status"], "ok")

    def test_el_alcance_sale_del_backend_no_de_lo_que_diga_el_cliente(self):
        self.assertEqual(access_mod.administrable_organization_ids(ADMIN_A), {A})
        self.assertIsNone(access_mod.administrable_organization_ids(SUPER))
        self.assertEqual(access_mod.administrable_organization_ids(VIEWER), set())
        manipulado = {**VIEWER, "roles": [{"organizacion_id": A, "rol": "VIEWER"}], "is_super_admin": "true"}

        self.assertEqual(access_mod.administrable_organization_ids(manipulado), set())

    def test_nadie_puede_conceder_super_admin(self):
        for actor in (ADMIN_A, SUPER):
            for rol in ("SUPER_ADMIN", "super_admin", "OWNER", "", None):
                with self.subTest(actor=actor["usuario_id"], rol=rol):
                    self.assertEqual(self.code(400, self.service.grant_organization, actor, usuario_id="u-ana", organizacion_id=A, rol=rol,
                                               catalogo_ids=["c1"]), "INVALID_ROLE")
                    self.assertEqual(self.code(400, self.service.change_role, actor, self.uo_id("u-both", A), rol), "INVALID_ROLE")

        self.assertEqual(access_mod.ROLES, ("VIEWER", "EDITOR", "ADMIN"))

    def test_opciones_informan_si_hay_almacenamiento_de_perfiles(self):
        # Sin la tabla de perfiles (Usuarios sin migrar) la pantalla no debe pedir fotografias; con ella, todo sigue igual.
        for available in (True, False):
            with self.subTest(available=available), mock.patch.object(self.service.profiles, "available", return_value=available):
                self.assertIs(self.service.options(ADMIN_A)["profiles_available"], available)

    def test_opciones_solo_con_lo_administrable_y_sin_infraestructura(self):
        with mock.patch.object(self.service.profiles, "available", return_value=True):
            options = self.service.options(ADMIN_A)

        self.assertFalse(options["can_manage_all"])
        self.assertEqual([o["organizacion_id"] for o in options["organizations"]], [A])
        self.assertEqual(sorted(c["catalogo_id"] for c in options["organizations"][0]["catalogs"]), ["c1", "c3", "c4"])         # sin el inactivo
        text = json.dumps(options).lower()
        for word in ("dataset", "proyecto", "bigquery", "ftp", "ruta", "storage", "base-maestra"):
            self.assertNotIn(word, text)
        with mock.patch.object(self.service.profiles, "available", return_value=True):
            self.assertEqual({o["organizacion_id"] for o in self.service.options(SUPER)["organizations"]}, {A, B, C})
            self.assertTrue(self.service.options(SUPER)["can_manage_all"])


class Grant(AccessCase):
    def test_viewer_con_catalogo(self):
        result = self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1", "c3"])

        self.assertEqual((result["rol"], result["catalog_count"], result["effective"]), ("VIEWER", 2, True))
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1", "c3"])
        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "VIEWER")

    def test_editor_con_catalogo(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="editor", catalogo_ids=["c4"])

        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "EDITOR")
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c4"])

    def test_admin_no_necesita_catalogos_y_no_genera_filas(self):
        before = len(self.repo.uc)

        result = self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="ADMIN")

        self.assertEqual((result["catalog_count"], result["effective"]), (0, True))
        self.assertEqual(len(self.repo.uc), before)

    def test_admin_con_catalogos_se_rechaza(self):
        self.assertEqual(self.code(400, self.service.grant_organization, ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="ADMIN",
                                   catalogo_ids=["c1"]), "ADMIN_HAS_ALL_CATALOGS")

    def test_viewer_y_editor_sin_catalogos_se_rechazan_sin_dejar_nada(self):
        for rol in ("VIEWER", "EDITOR"):
            self.assertEqual(self.code(400, self.service.grant_organization, ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol=rol,
                                       catalogo_ids=[]), "CATALOGS_REQUIRED")

        self.assertEqual(self.repo.uo_for("u-ana", A), [])

    def test_catalogos_de_otra_organizacion_o_inactivos_o_inexistentes_se_rechazan(self):
        for catalogs in (["c9"], ["cx"], ["no-existe"], ["c1", "c9"]):
            with self.subTest(catalogs=catalogs):
                self.assertEqual(self.code(400, self.service.grant_organization, ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER",
                                           catalogo_ids=catalogs), "INVALID_CATALOG")

        self.assertEqual(self.repo.uo_for("u-ana", A), [])
        self.assertEqual(self.repo.active_uc("u-ana", A), [])

    def test_catalogos_repetidos_se_deduplican(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1", "c1", "c1"])

        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1"])

    def test_concesion_duplicada_es_409_y_no_duplica_filas(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        rows = (len(self.repo.uo), len(self.repo.uc))

        self.assertEqual(self.code(409, self.service.grant_organization, ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="EDITOR",
                                   catalogo_ids=["c1"]), "ASSIGNMENT_EXISTS")
        self.assertEqual((len(self.repo.uo), len(self.repo.uc)), rows)

    def test_usuario_inexistente_o_inactivo(self):
        self.assertEqual(self.code(404, self.service.grant_organization, ADMIN_A, usuario_id="nadie", organizacion_id=A, rol="ADMIN"), "USER_NOT_FOUND")
        self.assertEqual(self.code(409, self.service.grant_organization, ADMIN_A, usuario_id="u-inactive", organizacion_id=A, rol="ADMIN"), "USER_INACTIVE")

    def test_organizacion_inexistente_o_inactiva(self):
        self.repo.orgs[C]["activo"] = False
        self.assertEqual(self.code(404, self.service.grant_organization, SUPER, usuario_id="u-ana", organizacion_id=C, rol="ADMIN"), "ORGANIZATION_NOT_FOUND")
        self.assertEqual(self.code(404, self.service.grant_organization, SUPER, usuario_id="u-ana", organizacion_id="zzz", rol="ADMIN"), "ORGANIZATION_NOT_FOUND")

    def test_no_se_concede_una_asignacion_parcial_si_falla_el_vinculo(self):
        self.repo.fail["insert_assignment"] = RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1", "c3"])

        self.assertEqual(self.repo.active_uc("u-ana", A), [], "las filas de catalogo se compensan (se desactivan)")
        self.assertEqual(self.repo.uo_for("u-ana", A), [])
        self.assertEqual(self.repo.roles_for("u-ana"), [])
        self.assertEqual(self.repo.grants_for("u-ana"), [])
        self.assertNotIn(AuditAction.ORG_ROLE_GRANTED, self.actions())

    def test_si_falla_tambien_la_compensacion_queda_constancia_y_las_filas_son_inertes(self):
        self.repo.fail["insert_assignment"] = RuntimeError("boom")
        self.repo.fail["deactivate_catalog_rows_by_id"] = RuntimeError("tambien")

        with self.assertRaises(RuntimeError):
            self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])

        self.assertEqual(self.repo.grants_for("u-ana"), [], "sin vinculo, una fila de catalogo no autoriza nada")
        self.assertIn(AuditAction.CATALOG_ACCESS_REVOKED, self.actions())
        failure = [e for e in self.events if e[1] == AuditAction.CATALOG_ACCESS_REVOKED][0][2]
        self.assertEqual(failure["outcome"].value, "FAILURE")

    def test_el_vinculo_se_crea_despues_de_los_catalogos(self):
        order = []
        original_cat, original_uo = self.repo.insert_catalog_rows, self.repo.insert_assignment
        self.repo.insert_catalog_rows = lambda *a, **k: order.append("catalogos") or original_cat(*a, **k)
        self.repo.insert_assignment = lambda *a, **k: order.append("vinculo") or original_uo(*a, **k)

        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])

        self.assertEqual(order, ["catalogos", "vinculo"])


class Catalogs(AccessCase):
    def setUp(self):
        super().setUp()
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.uo = self.uo_id("u-ana", A)
        self.events.clear()

    def test_agregar_solo_crea_las_filas_que_faltan(self):
        result = self.service.add_catalogs(ADMIN_A, self.uo, ["c1", "c3", "c4"])

        self.assertEqual((result["added"], result["already_assigned"], result["catalog_count"]), (["c3", "c4"], ["c1"], 3))
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1", "c3", "c4"])

    def test_agregar_dos_veces_no_duplica_asignaciones_activas(self):
        self.service.add_catalogs(ADMIN_A, self.uo, ["c3"])
        rows = len(self.repo.uc)

        result = self.service.add_catalogs(ADMIN_A, self.uo, ["c3", "c1"])

        self.assertEqual(result["added"], [])
        self.assertEqual(len(self.repo.uc), rows)
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1", "c3"])

    def test_un_catalogo_revocado_se_puede_volver_a_conceder_sin_duplicar_activas(self):
        self.service.revoke_catalog(ADMIN_A, self.uo, "c1")
        self.service.add_catalogs(ADMIN_A, self.uo, ["c1"])

        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1"])

    def test_catalogos_invalidos_al_agregar(self):
        for catalogs in (["c9"], ["cx"], ["nope"]):
            self.assertEqual(self.code(400, self.service.add_catalogs, ADMIN_A, self.uo, catalogs), "INVALID_CATALOG")

    def test_revocar_un_catalogo_conserva_el_acceso(self):
        self.service.add_catalogs(ADMIN_A, self.uo, ["c3"])

        result = self.service.revoke_catalog(ADMIN_A, self.uo, "c3")

        self.assertEqual((result["catalog_count"], result["effective"]), (1, True))
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1"])

    def test_revocar_un_catalogo_no_asignado_es_404(self):
        self.assertEqual(self.code(404, self.service.revoke_catalog, ADMIN_A, self.uo, "c4"), "CATALOG_NOT_ASSIGNED")

    def test_revocar_el_ultimo_conserva_el_vinculo_pero_sin_acceso_efectivo(self):
        result = self.service.revoke_catalog(ADMIN_A, self.uo, "c1")

        self.assertEqual((result["catalog_count"], result["effective"]), (0, False))
        self.assertEqual(len(self.repo.uo_for("u-ana", A)), 1, "el vinculo de organizacion se conserva")
        self.assertEqual(self.repo.grants_for("u-ana"), [])
        revoked = [e for e in self.events if e[1] == AuditAction.CATALOG_ACCESS_REVOKED][0][2]
        self.assertTrue(revoked["metadata"]["ultimo_catalogo"])

    def test_admin_no_tiene_asignaciones_individuales(self):
        admin = self.uo_id("u-admin-a", A)

        self.assertEqual(self.code(400, self.service.add_catalogs, SUPER, admin, ["c1"]), "ADMIN_HAS_ALL_CATALOGS")
        self.assertEqual(self.code(400, self.service.revoke_catalog, SUPER, admin, "c1"), "ADMIN_HAS_ALL_CATALOGS")


class ChangeRole(AccessCase):
    def setUp(self):
        super().setUp()
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1", "c3"])
        self.uo = self.uo_id("u-ana", A)
        self.events.clear()

    def test_viewer_a_editor_conserva_los_catalogos(self):
        result = self.service.change_role(ADMIN_A, self.uo, "EDITOR")

        self.assertEqual(result["rol"], "EDITOR")
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1", "c3"])
        self.assertEqual(self.repo.grants_for("u-ana"), [{"organizacion_id": A, "catalogo_id": "c1"}, {"organizacion_id": A, "catalogo_id": "c3"}])

    def test_editor_a_viewer_conserva_los_catalogos(self):
        self.service.change_role(ADMIN_A, self.uo, "EDITOR")
        self.service.change_role(ADMIN_A, self.uo, "VIEWER")

        self.assertEqual(self.repo.active_uc("u-ana", A), ["c1", "c3"])

    def test_mismo_rol_es_un_no_op(self):
        result = self.service.change_role(ADMIN_A, self.uo, "VIEWER")

        self.assertTrue(result["unchanged"])
        self.assertEqual(self.events, [])

    def test_a_admin_desactiva_las_asignaciones_individuales_y_gana_todos_los_catalogos(self):
        self.service.change_role(ADMIN_A, self.uo, "ADMIN")

        self.assertEqual(self.repo.active_uc("u-ana", A), [], "se evita la ambiguedad: ADMIN ya tiene todos")
        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "ADMIN")
        self.assertEqual(self.repo.grants_for("u-ana"), [], "ADMIN no pasa por las asignaciones")
        self.assertEqual(self.repo.roles_for("u-ana"), [{"organizacion_id": A, "rol": "ADMIN"}])

    def test_admin_a_viewer_sin_catalogos_se_rechaza_y_no_cambia_nada(self):
        self.service.change_role(ADMIN_A, self.uo, "ADMIN")

        for rol in ("VIEWER", "EDITOR"):
            self.assertEqual(self.code(400, self.service.change_role, SUPER, self.uo, rol, []), "CATALOGS_REQUIRED")

        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "ADMIN")

    def test_admin_a_viewer_con_catalogo_elegido(self):
        self.service.change_role(ADMIN_A, self.uo, "ADMIN")

        result = self.service.change_role(SUPER, self.uo, "VIEWER", ["c4"])

        self.assertEqual(result["rol"], "VIEWER")
        self.assertEqual(self.repo.active_uc("u-ana", A), ["c4"], "no hereda todos los catalogos por haber sido ADMIN")

    def test_admin_a_viewer_con_catalogos_invalidos(self):
        self.service.change_role(ADMIN_A, self.uo, "ADMIN")

        self.assertEqual(self.code(400, self.service.change_role, SUPER, self.uo, "VIEWER", ["c9"]), "INVALID_CATALOG")
        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "ADMIN")

    def test_si_falla_el_cambio_de_rol_se_compensan_los_catalogos_nuevos(self):
        self.service.change_role(ADMIN_A, self.uo, "ADMIN")
        self.repo.fail["update_roles"] = RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.service.change_role(SUPER, self.uo, "EDITOR", ["c4"])

        self.assertEqual(self.repo.active_uc("u-ana", A), [])
        self.assertEqual(self.repo.uo_for("u-ana", A)[0]["rol"], "ADMIN")

    def test_los_catalogos_solo_se_piden_al_pasar_de_admin(self):
        self.assertEqual(self.code(400, self.service.change_role, ADMIN_A, self.uo, "EDITOR", ["c4"]), "CATALOGS_NOT_APPLICABLE")

    def test_un_vinculo_inactivo_o_inexistente_es_404(self):
        self.assertEqual(self.code(404, self.service.change_role, ADMIN_A, "no-existe", "EDITOR"), "ASSIGNMENT_NOT_FOUND")


class RevokeOrganization(AccessCase):
    def test_desactiva_el_vinculo_y_las_asignaciones_de_catalogo(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="EDITOR", catalogo_ids=["c1", "c3"])
        uo = self.uo_id("u-ana", A)

        self.second_org("u-ana", "EDITOR")

        result = self.service.revoke_organization(ADMIN_A, uo)

        self.assertEqual(result["catalogs_revoked"], 2)
        self.assertEqual(self.repo.uo_for("u-ana", A), [])
        self.assertEqual(len(self.repo.uo_for("u-ana", A, active=False)), 1, "baja logica, sin DELETE")
        self.assertEqual(self.repo.active_uc("u-ana", A), [])
        self.assertEqual(len([r for r in self.repo.uc if r["usuario_id"] == "u-ana"]), 2, "las filas siguen existiendo, inactivas")

    def test_solo_afecta_a_esa_organizacion(self):
        self.service.revoke_organization(SUPER, self.uo_id("u-both", A))

        self.assertEqual(self.repo.active_uc("u-both", B), ["c9"])
        self.assertEqual(self.repo.uo_for("u-both", B)[0]["rol"], "EDITOR")

    def test_revocar_dos_veces_es_404(self):
        uo = self.uo_id("u-both", A)
        self.service.revoke_organization(SUPER, uo)

        self.assertEqual(self.code(404, self.service.revoke_organization, SUPER, uo), "ASSIGNMENT_NOT_FOUND")


class LastAdmin(AccessCase):
    def test_un_admin_no_puede_revocarse_a_si_mismo_si_es_el_ultimo(self):
        uo = self.uo_id("u-admin-a", A)

        detail = self.code(409, self.service.revoke_organization, ADMIN_A, uo)

        self.assertEqual(detail, "LAST_ADMIN")
        self.assertEqual(len(self.repo.uo_for("u-admin-a", A)), 1)

    def test_ni_cambiarse_el_rol(self):
        self.assertEqual(self.code(403, self.service.change_role, ADMIN_A, self.uo_id("u-admin-a", A), "VIEWER", ["c1"]), "ADMIN_ROLE_PROTECTED")
        self.assertEqual(self.repo.uo_for("u-admin-a", A)[0]["rol"], "ADMIN")
        self.assertEqual(self.repo.active_uc("u-admin-a", A), [], "no se crearon asignaciones antes de rechazar")

    def test_ni_revocar_al_ultimo_admin_distinto_del_actor(self):
        self.service.grant_organization(SUPER, usuario_id="u-rh", organizacion_id=A, rol="ADMIN")
        self.second_org("u-rh", "ADMIN")
        self.service.revoke_organization(SUPER, self.uo_id("u-rh", A))                        # vuelve a haber un solo admin (u-admin-a)
        helper = person("u-helper", [(A, "ADMIN")])

        self.assertEqual(self.code(403, self.service.revoke_organization, helper, self.uo_id("u-admin-a", A)), "ADMIN_ROLE_PROTECTED")

    def test_con_otro_admin_activo_si_se_puede(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-rh", organizacion_id=A, rol="ADMIN")
        self.second_org("u-admin-a", "ADMIN")

        self.service.revoke_organization(ADMIN_A, self.uo_id("u-admin-a", A))

        self.assertEqual(self.repo.uo_for("u-admin-a", A), [])
        self.assertEqual(self.repo.count_active_admins(A), 1)

    def test_el_mensaje_funcional(self):
        with self.assertRaises(HTTPException) as caught:
            self.service.revoke_organization(ADMIN_A, self.uo_id("u-admin-a", A))

        self.assertEqual(caught.exception.detail["message"], "La organización debe conservar al menos un administrador.")
        self.assertEqual(MSG_LAST_ADMIN, caught.exception.detail["message"])
        self.assertFalse(caught.exception.detail["requires_confirmation"])

    def test_super_admin_exige_confirmacion_explicita(self):
        uo = self.uo_id("u-admin-a", A)

        with self.assertRaises(HTTPException) as caught:
            self.service.revoke_organization(SUPER, uo)

        self.assertEqual((caught.exception.status_code, caught.exception.detail["code"], caught.exception.detail["requires_confirmation"]),
                         (409, "LAST_ADMIN", True))
        self.assertEqual(len(self.repo.uo_for("u-admin-a", A)), 1)

        self.second_org("u-admin-a", "ADMIN")
        self.service.revoke_organization(SUPER, uo, confirm_last_admin=True)

        self.assertEqual(self.repo.uo_for("u-admin-a", A), [])
        self.assertTrue([e for e in self.events if e[1] == AuditAction.ORG_ROLE_REVOKED][0][2]["metadata"]["ultimo_admin_confirmado"])

    def test_un_admin_normal_no_puede_saltarse_la_proteccion_con_la_confirmacion(self):
        self.assertEqual(self.code(409, self.service.revoke_organization, ADMIN_A, self.uo_id("u-admin-a", A), confirm_last_admin=True), "LAST_ADMIN")

    def test_un_admin_inactivo_no_cuenta_como_administrador(self):
        self.service.grant_organization(SUPER, usuario_id="u-rh", organizacion_id=A, rol="ADMIN")
        self.repo.users["u-rh"]["activo"] = False

        self.assertEqual(self.code(409, self.service.revoke_organization, ADMIN_A, self.uo_id("u-admin-a", A)), "LAST_ADMIN")

    def test_degradar_a_un_no_admin_no_activa_la_proteccion(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])

        self.second_org("u-ana", "VIEWER")
        self.service.revoke_organization(ADMIN_A, self.uo_id("u-ana", A))

        self.assertEqual(self.repo.uo_for("u-ana", A), [])


class Listing(AccessCase):
    def names(self, result):
        return [u["usuario_id"] for u in result["data"]]

    def test_super_admin_ve_todo_incluidos_usuarios_sin_organizacion(self):
        result = self.service.list_users(SUPER)

        self.assertEqual(result["total"], 9)
        self.assertIn("u-nobody", self.names(result))
        self.assertTrue([u for u in result["data"] if u["usuario_id"] == "u-nobody"][0]["sin_organizacion"])

    def test_admin_solo_ve_lo_que_administra_mas_los_usuarios_sin_organizacion(self):
        result = self.service.list_users(ADMIN_A)

        self.assertEqual(set(self.names(result)), {"u-admin-a", "u-both", "u-ana", "u-rh", "u-nobody", "u-inactive", "u-admin-a2"})
        self.assertNotIn("u-only-b", self.names(result), "un usuario solo de Mena no es visible para el ADMIN de Huerpel")
        self.assertNotIn("u-admin-b", self.names(result))
        self.assertIn("u-nobody", self.names(result))
        self.assertIn("u-both", self.names(result))

    def test_admin_no_recibe_datos_de_otras_organizaciones_de_un_usuario_compartido(self):
        both = [u for u in self.service.list_users(ADMIN_A)["data"] if u["usuario_id"] == "u-both"][0]

        self.assertEqual([a["organizacion_id"] for a in both["assignments"]], [A])
        text = json.dumps(both)
        for leak in ("Mena", B, "c9", "Inventario"):
            self.assertNotIn(leak, text)

    def test_super_admin_ve_el_panorama_completo_de_un_usuario_compartido(self):
        both = [u for u in self.service.list_users(SUPER)["data"] if u["usuario_id"] == "u-both"][0]

        self.assertEqual({a["organizacion_id"] for a in both["assignments"]}, {A, B})

    def test_cada_asignacion_indica_catalogos_y_si_es_efectiva(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.service.revoke_catalog(ADMIN_A, self.uo_id("u-ana", A), "c1")

        ana = [u for u in self.service.list_users(ADMIN_A)["data"] if u["usuario_id"] == "u-ana"][0]
        admin = [u for u in self.service.list_users(ADMIN_A)["data"] if u["usuario_id"] == "u-admin-a"][0]

        self.assertEqual((ana["assignments"][0]["catalog_count"], ana["assignments"][0]["effective"]), (0, False))
        self.assertTrue(admin["assignments"][0]["all_catalogs"])
        self.assertTrue(admin["assignments"][0]["effective"])

    def test_busqueda_por_correo_y_nombre(self):
        self.assertEqual(self.names(self.service.list_users(SUPER, search="onlyb")), ["u-only-b"])
        self.assertEqual(self.names(self.service.list_users(SUPER, search="RECURSOS")), ["u-rh"])
        self.assertEqual(self.names(self.service.list_users(SUPER, search="%")), [])                 # el comodin se escapa

    def test_filtros_por_organizacion_rol_y_estado(self):
        self.assertEqual(set(self.names(self.service.list_users(SUPER, organization_id=B))), {"u-admin-b", "u-only-b", "u-both"})
        self.assertEqual(set(self.names(self.service.list_users(SUPER, rol="EDITOR"))), {"u-both"})
        self.assertEqual(set(self.names(self.service.list_users(SUPER, estado="inactivo"))), {"u-inactive"})
        self.assertEqual(set(self.names(self.service.list_users(SUPER, estado="sin_organizacion"))),
                         {"u-ana", "u-rh", "u-nobody", "u-inactive", "u-admin-a2"})
        self.assertNotIn("u-inactive", self.names(self.service.list_users(SUPER, estado="activo")))

    def test_filtro_por_organizacion_ajena_para_un_admin_es_403(self):
        self.assertEqual(self.code(403, self.service.list_users, ADMIN_A, organization_id=B), "ACCESS_SCOPE_DENIED")

    def test_filtros_invalidos(self):
        self.assertEqual(self.code(400, self.service.list_users, SUPER, rol="SUPER_ADMIN"), "INVALID_ROLE")
        self.assertEqual(self.code(400, self.service.list_users, SUPER, estado="otro"), "INVALID_FILTER")

    def test_paginacion(self):
        first = self.service.list_users(SUPER, page=1, page_size=4)
        last = self.service.list_users(SUPER, page=3, page_size=4)

        self.assertEqual((first["total"], first["total_pages"], len(first["data"]), len(last["data"])), (9, 3, 4, 1))
        self.assertEqual(self.service.list_users(SUPER, page=99)["data"], [])
        self.assertEqual(self.service.list_users(SUPER, page_size=100000)["page_size"], 100)

    def _con_organizaciones(self, uid, how_many):
        """Da a `uid` un ADMIN en `how_many` organizaciones activas (las del fixture mas las que haga falta)."""

        ids = []

        for n in range(how_many):
            org = f"org-extra-{n}"
            self.repo.orgs[org] = {"organizacion_id": org, "nombre": f"Extra {n:02d}", "codigo": f"X{n:02d}", "activo": True}
            self.repo.link(uid, org, "ADMIN")
            ids.append(org)

        return ids

    def test_un_usuario_con_muchas_organizaciones_es_una_sola_entrada(self):
        ids = self._con_organizaciones("u-nobody", 11)

        result = self.service.list_users(SUPER)
        entries = [u for u in result["data"] if u["usuario_id"] == "u-nobody"]

        self.assertEqual(len(entries), 1, "una entrada por usuario, sin importar cuantas organizaciones tenga")
        self.assertEqual({a["organizacion_id"] for a in entries[0]["assignments"]}, set(ids))
        self.assertEqual(len(entries[0]["assignments"]), 11)
        self.assertFalse(entries[0]["sin_organizacion"])
        self.assertEqual(result["total"], 9, "el total cuenta usuarios, no asignaciones")

    def test_la_paginacion_es_por_usuario_aunque_uno_tenga_muchas_organizaciones(self):
        self._con_organizaciones("u-admin-b", 10)

        first = self.service.list_users(SUPER, page=1, page_size=2)
        pages = [self.service.list_users(SUPER, page=n, page_size=2) for n in range(1, 6)]
        seen = [uid for page in pages for uid in self.names(page)]

        self.assertEqual((first["total"], first["total_pages"], len(first["data"])), (9, 5, 2), "2 usuarios por pagina: las 11 asignaciones de uno no ocupan la pagina")
        self.assertEqual(len(seen), 9)
        self.assertEqual(len(set(seen)), 9, "ningun usuario se repite entre paginas")

    def test_la_busqueda_devuelve_usuarios_unicos(self):
        self._con_organizaciones("u-both", 5)

        result = self.service.list_users(SUPER, search="both")

        self.assertEqual(self.names(result), ["u-both"])
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(result["data"][0]["assignments"]), 7)             # Huerpel + Mena + 5 extra

    def test_los_vinculos_revocados_o_de_organizaciones_inactivas_no_aparecen_ni_cuentan(self):
        self.service.revoke_organization(SUPER, self.uo_id("u-both", B))
        self.repo.orgs[A]["activo"] = False

        both = [u for u in self.service.list_users(SUPER)["data"] if u["usuario_id"] == "u-both"][0]

        self.assertEqual(both["assignments"], [], "Mena revocada y Huerpel inactiva: 0 organizaciones")
        self.assertTrue([u for u in self.service.list_users(SUPER)["data"] if u["usuario_id"] == "u-both"], "el usuario sigue en la lista")

    def test_no_expone_infraestructura(self):
        text = json.dumps(self.service.list_users(SUPER)).lower()

        for word in ("dataset", "proyecto", "bigquery", "ftp", "ruta", "storage"):
            self.assertNotIn(word, text)


class CreateUser(AccessCase):
    def setUp(self):
        super().setUp()
        self.created = []

        def create(email):
            self.repo.add_user(f"new-{len(self.created)}", email)
            self.created.append(email)

            return {"usuario_id": f"new-{len(self.created) - 1}", "email": email, "nombre": email, "activo": True}

        patcher = mock.patch.object(access_mod.auth_service, "create_pending_user", create)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Elegibilidad del dominio sin red: solo la lista global (los dominios de organizacion se prueban en test_email_domains.py).
        patcher = mock.patch.object(access_mod, "is_email_domain_allowed", lambda email: email.rpartition("@")[2] in access_mod.settings.allowed_email_domains_list)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_crea_un_usuario_activo_sin_acceso(self):
        result = self.service.create_user(ADMIN_A, "  Nueva@Grupogranauto.MX ")

        self.assertTrue(result["created"])
        self.assertEqual(self.created, ["nueva@grupogranauto.mx"])
        self.assertEqual(self.repo.roles_for(result["usuario_id"]), [], "crear un usuario no concede acceso")
        self.assertEqual(self.repo.grants_for(result["usuario_id"]), [])
        self.assertIn(AuditAction.USER_CREATED, self.actions())

    def test_un_usuario_existente_no_se_duplica_ni_se_revela(self):
        result = self.service.create_user(ADMIN_A, "ONLYB@x.mx")

        self.assertEqual((result["created"], self.created), (False, []))
        self.assertEqual(set(result), {"usuario_id", "email", "created", "domain_allowed"})

    def test_correo_invalido(self):
        for email in ("", "sin-arroba", "a@b", "a b@c.mx", None, "x" * 260 + "@a.mx"):
            self.assertEqual(self.code(400, self.service.create_user, ADMIN_A, email), "INVALID_EMAIL")

    def test_avisa_si_el_dominio_no_esta_permitido(self):
        with mock.patch.object(access_mod.settings, "allowed_email_domains", "grupogranauto.mx"):
            self.assertTrue(self.service.create_user(ADMIN_A, "a@grupogranauto.mx")["domain_allowed"])
            self.assertFalse(self.service.create_user(ADMIN_A, "a@otro.com")["domain_allowed"])


class Audit(AccessCase):
    def test_cada_operacion_deja_su_evento_con_actor_organizacion_roles_y_catalogo(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        uo = self.uo_id("u-ana", A)
        self.service.add_catalogs(ADMIN_A, uo, ["c3"])
        self.service.change_role(ADMIN_A, uo, "EDITOR")
        self.service.revoke_catalog(ADMIN_A, uo, "c3")
        self.second_org("u-ana", "EDITOR")
        self.service.revoke_organization(ADMIN_A, uo)

        self.assertEqual(self.actions(), [AuditAction.ORG_ROLE_GRANTED, AuditAction.CATALOG_ACCESS_GRANTED, AuditAction.ORG_ROLE_CHANGED,
                                          AuditAction.CATALOG_ACCESS_REVOKED, AuditAction.ORG_ROLE_REVOKED])

        for actor, action, details in self.events:
            self.assertEqual(actor["usuario_id"], "u-admin-a")
            self.assertEqual(details["organization_id"], A)
            self.assertEqual(details["field"], "an***@grupogranauto.mx")           # el usuario afectado va enmascarado
            self.assertNotIn("ana@grupogranauto.mx", json.dumps(details, default=str))

        granted, catalog, changed, revoked_catalog, revoked = (e[2] for e in self.events)
        self.assertEqual((granted["after"], granted["metadata"]["catalogos"]), ("VIEWER", ["c1"]))
        self.assertEqual((catalog["catalog_id"], catalog["metadata"]["catalogos"]), ("c3", ["c3"]))
        self.assertEqual((changed["before"], changed["after"]), ("VIEWER", "EDITOR"))
        self.assertEqual((revoked_catalog["catalog_id"], revoked_catalog["metadata"]["restantes"]), ("c3", 1))
        self.assertEqual(revoked["before"], "EDITOR")

    def test_el_evento_pasa_el_saneado_real_de_auditoria(self):
        self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1", "c3"])
        actor, action, details = self.events[0]

        row = audit_service.__class__().build_row(actor, action, **details)

        self.assertEqual(row["accion"], "ORG_ROLE_GRANTED")
        self.assertEqual(row["usuario_id"], "u-admin-a")
        self.assertEqual(row["organizacion_id"], A)
        self.assertEqual(row["valor_nuevo"], "VIEWER")
        self.assertEqual(json.loads(row["metadata"])["catalogos"], ["c1", "c3"])
        for secret in ("token", "password", "credential"):
            self.assertNotIn(secret, json.dumps(row).lower())

    def test_las_operaciones_rechazadas_no_registran_exito(self):
        with self.assertRaises(HTTPException):
            self.service.grant_organization(ADMIN_A, usuario_id="u-ana", organizacion_id=B, rol="ADMIN")

        self.assertEqual(self.events, [])

    def test_acciones_nuevas_registradas_en_el_enum(self):
        for name in ("ORG_ROLE_GRANTED", "ORG_ROLE_CHANGED", "ORG_ROLE_REVOKED", "CATALOG_ACCESS_GRANTED", "CATALOG_ACCESS_REVOKED", "USER_CREATED"):
            self.assertEqual(AuditAction[name].value, name)


class PlatformFlow(AuthBase):
    """Revocar el ultimo catalogo corta el acceso a la plataforma en el SIGUIENTE request; volver a conceder lo restaura; sin llamar a nada mas."""

    def setUp(self):
        super().setUp()
        self.repo = MemoryRepo()
        self.service = AccessService(self.repo)
        self.client.users = [self.repo.users["u-ana"] | {"usuario_id": "u-ana", "nombre": "Ana"}]
        patchers = [
            mock.patch.object(audit_service, "event", lambda *a, **k: True),
            mock.patch.object(mod.auth_service, "get_registered_user", lambda email: self.repo.find_user_by_email(email)),
            mock.patch.object(mod.auth_service, "get_user_roles", lambda uid: self.repo.roles_for(uid)),
            mock.patch.object(mod.auth_service, "get_user_catalog_grants", lambda uid: self.repo.grants_for(uid)),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.token = make_token()

    def entra(self):
        return len(self.resolve(self.token)["roles"]) > 0

    def denegado(self):
        self.assertEqual(self.assertStatus(403, token=self.token).detail, mod.FORBIDDEN_DETAIL)

    def test_usuario_creado_sin_organizacion_no_entra(self):
        self.denegado()

    def test_viewer_con_un_catalogo_entra_y_al_revocarlo_pierde_el_acceso_de_inmediato(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])

        self.assertTrue(self.entra())
        queries = len(self.client.queries)
        self.resolve(self.token)
        self.assertEqual(len(self.client.queries), queries, "cacheado: no consulta de nuevo")

        self.service.revoke_catalog(SUPER_ACTOR, self.uo_id(), "c1")           # @invalidates_users vacia la cache

        self.denegado()                                                          # siguiente request: ACCESS_NOT_AUTHORIZED

    def test_al_volver_a_conceder_el_primer_catalogo_recupera_el_acceso(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="EDITOR", catalogo_ids=["c1"])
        self.assertTrue(self.entra())
        self.service.revoke_catalog(SUPER_ACTOR, self.uo_id(), "c1")
        self.denegado()

        self.service.add_catalogs(SUPER_ACTOR, self.uo_id(), ["c3"])

        self.assertTrue(self.entra())
        self.assertEqual(self.resolve(self.token)["catalog_grants"], [{"organizacion_id": A, "catalogo_id": "c3"}])

    def test_revocar_la_organizacion_corta_el_acceso(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.assertTrue(self.entra())

        self.repo.insert_assignment("extra-ana", "u-ana", C, "VIEWER")          # sin catalogos: no concede acceso
        self.service.revoke_organization(SUPER_ACTOR, self.uo_id())

        self.denegado()

    def test_un_usuario_con_acceso_en_otra_organizacion_no_pierde_la_plataforma(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=B, rol="VIEWER", catalogo_ids=["c9"])
        self.assertTrue(self.entra())

        self.service.revoke_catalog(SUPER_ACTOR, self.uo_id(), "c1")

        self.assertTrue(self.entra())

    def test_pasar_a_admin_da_acceso_sin_catalogos(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.service.revoke_catalog(SUPER_ACTOR, self.uo_id(), "c1")
        self.denegado()

        self.service.change_role(SUPER_ACTOR, self.uo_id(), "ADMIN")

        self.assertTrue(self.entra())

    def test_pasar_de_admin_a_viewer_exige_elegir_catalogo_y_sin_el_no_cambia(self):
        self.service.grant_organization(SUPER_ACTOR, usuario_id="u-ana", organizacion_id=A, rol="ADMIN")
        self.assertTrue(self.entra())

        with self.assertRaises(HTTPException):
            self.service.change_role(SUPER_ACTOR, self.uo_id(), "VIEWER")

        self.assertTrue(self.entra())

    def uo_id(self):
        return self.repo.uo_for("u-ana", A)[0]["usuario_organizacion_id"]


SUPER_ACTOR = {"usuario_id": "sa", "email": "sa@grupogranauto.mx", "nombre": "sa", "is_super_admin": True, "roles": []}


class Http(unittest.TestCase):
    """La app ASGI real: el rol del actor decide ANTES de cualquier trabajo; VIEWER/EDITOR no entran a ninguna ruta de /access."""

    ROUTES = [
        ("GET", "/access/options", None), ("GET", "/access/users", None), ("POST", "/access/users", {"email": "a@b.co"}),
        ("POST", "/access/organizations", {"usuario_id": "u-ana", "organizacion_id": A, "rol": "ADMIN"}),
        ("PUT", "/access/organizations/uo-1", {"rol": "EDITOR"}), ("DELETE", "/access/organizations/uo-1", None),
        ("POST", "/access/organizations/uo-1/catalogs", {"catalogo_ids": ["c1"]}), ("DELETE", "/access/organizations/uo-1/catalogs/c1", None),
    ]

    def setUp(self):
        self.repo = MemoryRepo()
        self.service = AccessService(self.repo)
        self.actor = ADMIN_A
        app.dependency_overrides[get_current_user] = lambda: self.actor
        self.addCleanup(app.dependency_overrides.clear)

        for patcher in (mock.patch.object(access_routes, "access_service", self.service), mock.patch.object(audit_service, "event", lambda *a, **k: True)):
            patcher.start()
            self.addCleanup(patcher.stop)

        from app.utils import rate_limit as rl

        rl.rate_limiter.reset()
        self.addCleanup(rl.rate_limiter.reset)

    def call(self, method, path, body=None, actor=None):
        self.actor = actor or self.actor
        headers = [("content-type", "application/json")] if body is not None else []
        status, _, payload = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, json.loads(payload or b"null")

    def test_viewer_y_editor_reciben_403_en_todas_las_rutas(self):
        for actor in (VIEWER, EDITOR, person("u-sin", [])):
            for method, path, body in self.ROUTES:
                with self.subTest(actor=actor["usuario_id"], route=f"{method} {path}"):
                    status, payload = self.call(method, path, body, actor)

                    self.assertEqual(status, 403)
                    self.assertEqual(payload["detail"]["code"], "ACCESS_ADMIN_REQUIRED")

    def test_un_viewer_o_editor_no_toca_los_datos(self):
        before = (len(self.repo.uo), len(self.repo.uc), len(self.repo.users))

        for actor in (VIEWER, EDITOR):
            self.call("POST", "/access/organizations", {"usuario_id": "u-ana", "organizacion_id": A, "rol": "ADMIN"}, actor)
            self.call("POST", "/access/users", {"email": "x@y.co"}, actor)

        self.assertEqual((len(self.repo.uo), len(self.repo.uc), len(self.repo.users)), before)

    def test_admin_y_super_admin_pasan_la_puerta(self):
        for actor in (ADMIN_A, SUPER):
            status, payload = self.call("GET", "/access/options", actor=actor)

            self.assertEqual(status, 200)
            self.assertIn("roles", payload)

    def test_el_403_de_acceso_no_es_el_de_plataforma(self):
        _, payload = self.call("GET", "/access/options", actor=VIEWER)

        self.assertNotEqual(payload["detail"]["code"], "ACCESS_NOT_AUTHORIZED")

    def test_admin_con_organizacion_ajena_en_el_cuerpo_es_403_y_no_escribe(self):
        before = len(self.repo.uo)

        status, payload = self.call("POST", "/access/organizations", {"usuario_id": "u-ana", "organizacion_id": B, "rol": "ADMIN"}, ADMIN_A)

        self.assertEqual((status, payload["detail"]["code"]), (403, "ACCESS_SCOPE_DENIED"))
        self.assertEqual(len(self.repo.uo), before)

    def test_admin_no_puede_conceder_super_admin_por_http(self):
        for rol in ("SUPER_ADMIN", "super_admin"):
            status, payload = self.call("POST", "/access/organizations", {"usuario_id": "u-ana", "organizacion_id": A, "rol": rol}, ADMIN_A)

            self.assertEqual((status, payload["detail"]["code"]), (400, "INVALID_ROLE"))

        self.assertEqual(self.repo.roles_for("u-ana"), [])

    def test_campos_extra_o_de_privilegio_se_rechazan(self):
        for extra in ({"is_super_admin": True}, {"role": "SUPER_ADMIN"}, {"organizations": [B]}):
            status, _ = self.call("POST", "/access/organizations", {"usuario_id": "u-ana", "organizacion_id": A, "rol": "ADMIN", **extra}, ADMIN_A)

            self.assertEqual(status, 422)

    def test_el_filtro_de_organizacion_ajena_es_403(self):
        self.assertEqual(self.call("GET", f"/access/users?organization_id={B}", actor=ADMIN_A)[0], 403)
        self.assertEqual(self.call("GET", f"/access/users?organization_id={B}", actor=SUPER)[0], 200)

    def test_listado_http_de_un_admin_no_filtra_otras_organizaciones(self):
        _, payload = self.call("GET", "/access/users?page_size=100", actor=ADMIN_A)
        text = json.dumps(payload)

        for leak in ("Mena", "orgB", "c9", "Inventario", "u-admin-b"):
            self.assertNotIn(leak, text)

    def test_los_limites_de_los_parametros(self):
        self.assertEqual(self.call("GET", "/access/users?page=0")[0], 422)
        self.assertEqual(self.call("GET", "/access/users?page_size=1000")[0], 422)
        self.assertEqual(self.call("GET", "/access/users?search=" + "x" * 101)[0], 422)

    def test_auth_me_informa_si_puede_administrar_accesos(self):
        for actor, expected in ((VIEWER, False), (EDITOR, False), (ADMIN_A, True), (SUPER, True), (person("u-x", []), False)):
            with self.subTest(actor=actor["usuario_id"]):
                status, payload = self.call("GET", "/auth/me", actor=actor)

                self.assertEqual((status, payload["can_manage_access"]), (200, expected))


class SqlShape(unittest.TestCase):
    """La forma del SQL real: parametrizado, solo bajas logicas, filtros de actividad y coherencia."""

    def run_all(self):
        recorded = []

        class Recording:
            def query(inner, sql, job_config=None):             # noqa: N805
                recorded.append((" ".join(sql.split()), {p.name: getattr(p, "value", getattr(p, "values", None)) for p in job_config.query_parameters}))

                return SimpleNamespace(result=lambda: [{"n": 1, "catalogo_id": "x"}], num_dml_affected_rows=1)

        repo = AccessRepository()

        with mock.patch.object(access_mod.bigquery_service, "client", Recording()):
            repo.get_user("U-SECRET-1"); repo.find_user_by_email("a-secret@b.co"); repo.list_users("%x%", 10); repo.list_users(None, 10)
            repo.list_organizations(["org-secret-1"]); repo.list_organizations(None); repo.list_catalogs(["org-secret-1"])
            repo.list_assignments(["U-SECRET-1"]); repo.get_assignment("UO-SECRET-1"); repo.find_active_assignment("U-SECRET-1", "org-secret-1")
            repo.count_active_admins("org-secret-1")
            repo.insert_assignment("UO-SECRET-1", "U-SECRET-1", "org-secret-1", "VIEWER"); repo.update_roles(["UO-SECRET-1"], "ADMIN")
            repo.deactivate_assignment("UO-SECRET-1")
            repo.list_catalog_assignments(["U-SECRET-1"]); repo.active_catalog_ids("U-SECRET-1", "org-secret-1")
            repo.insert_catalog_rows(["row-secret-1"], "U-SECRET-1", "org-secret-1", ["cat-secret-1"], "actor-secret")
            repo.deactivate_catalog_rows("U-SECRET-1", "org-secret-1"); repo.deactivate_catalog_rows("U-SECRET-1", "org-secret-1", ["cat-secret-1"])
            repo.deactivate_catalog_rows_by_id(["row-secret-1"])

        return recorded

    def test_ninguna_sentencia_es_destructiva_ni_concatena_valores_del_cliente(self):
        for sql, params in self.run_all():
            upper = sql.upper()

            for forbidden in ("DELETE", "DROP", "TRUNCATE", "MERGE", "OR REPLACE", "ALTER"):
                self.assertNotIn(forbidden, upper, sql)
            for value in ("SECRET", "secret"):
                self.assertNotIn(value, sql, "el valor va como parametro, nunca en el texto")

    def test_las_bajas_son_logicas_y_solo_sobre_filas_activas(self):
        updates = [sql for sql, _ in self.run_all() if sql.startswith("UPDATE")]

        self.assertEqual(len(updates), 5)
        for sql in updates:
            self.assertIn("fecha_actualizacion = CURRENT_TIMESTAMP()", sql)
            self.assertIn("activo = TRUE", sql)
            if "SET activo = FALSE" not in sql:
                self.assertIn("SET rol = @rol", sql)

    def test_los_listados_solo_traen_filas_activas_de_organizaciones_y_catalogos_activos(self):
        statements = [sql for sql, _ in self.run_all()]
        assignments = next(s for s in statements if "AS organizacion_nombre" in s)
        catalogs = next(s for s in statements if "SELECT DISTINCT uc.usuario_id" in s)

        self.assertIn("uo.activo = TRUE", assignments)
        self.assertIn("o.activo = TRUE", assignments)
        for needle in ("uc.activo = TRUE", "c.activo = TRUE", "c.organizacion_id = uc.organizacion_id"):
            self.assertIn(needle, catalogs)

    def test_el_conteo_de_administradores_exige_usuario_y_vinculo_activos_y_distintos(self):
        sql = next(s for s, _ in self.run_all() if "COUNT(DISTINCT" in s)

        for needle in ("u.activo = TRUE", "uo.activo = TRUE", "UPPER(uo.rol) = 'ADMIN'", "COUNT(DISTINCT uo.usuario_id)"):
            self.assertIn(needle, sql)

    def test_la_insercion_de_catalogos_empareja_ids_y_catalogos(self):
        sql, params = next((s, p) for s, p in self.run_all() if s.startswith("INSERT") and "usuario_catalogo" in s)

        self.assertIn("UNNEST(@catalog_ids) AS cid WITH OFFSET AS i JOIN UNNEST(@row_ids) AS rid WITH OFFSET AS j ON i = j", sql)
        self.assertEqual((params["catalog_ids"], params["row_ids"]), (["cat-secret-1"], ["row-secret-1"]))

    def test_la_busqueda_usa_like_parametrizado(self):
        sql, params = next((s, p) for s, p in self.run_all() if "LIKE @like" in s)

        self.assertEqual(params["like"], "%x%")
        self.assertIn("LIMIT @limit", sql)


class Docs(unittest.TestCase):
    def test_la_documentacion_cubre_el_modulo(self):
        text = (ROOT / "docs" / "administracion-accesos.md").read_text(encoding="utf-8")

        for needle in ("/accesos", "/access", "ADMIN", "SUPER_ADMIN", "LAST_ADMIN", "ORG_ROLE_GRANTED", "CATALOG_ACCESS_REVOKED", "invalidates_users",
                       "réplica", "compensa", "Un ADMIN no puede conceder SUPER_ADMIN", "organizations/[organizationId]/roles"):
            self.assertIn(needle, text)

    def test_las_rutas_no_contienen_roles_sueltos_ni_sql(self):
        source = (ROOT / "backend" / "app" / "routes" / "access.py").read_text(encoding="utf-8")

        self.assertNotRegex(source, r"(SELECT|INSERT|UPDATE)\s")
        for role in ('"VIEWER"', '"EDITOR"', '"ADMIN"'):
            self.assertNotIn(role, source)


if __name__ == "__main__":
    unittest.main()

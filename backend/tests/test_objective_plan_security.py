"""CAT-OBJETIVOS: permisos, concurrencia, revocacion, auditoria, aislamiento, dimensiones y destino. Datos sinteticos y dobles; sin BigQuery ni red.

El repositorio en memoria reproduce la REGLA del control por organizacion (escribir solo si la revision sigue igual). NO acredita como resuelve BigQuery dos transacciones reales.

    python -m unittest discover -s tests -p "test_objective_plan_security.py" -v
"""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest

    from app import environments
    from app.config import settings
    from app.services import objective_plan as op
    from app.services import objective_plan_codec as codec
    from app.services import objective_plan_members as members_mod
    from app.services import objective_plan_codec as codec
    from app.services import objective_plan_consumer as consumer_mod
    from app.services import reference_control as rc
    from app.services import reference_dimensions
    from app.services import objective_plan_repository as repository
    from app.services import objective_plan_schema as schema
    from app.services import objective_plan_service as service_mod
    from app.services.audit_service import AuditAction, audit_service

ORG, OTHER = "org-a", "org-b"
DESTINATION = (op.DESTINATION_PROJECT, op.PROPOSED_DATASET)
NOW = datetime(2030, 1, 15, tzinfo=timezone(timedelta(hours=-7)))


def person(uid, role="EDITOR", organization=ORG, super_admin=False):
    return {"usuario_id": uid, "email": f"{uid}@demo.test", "is_super_admin": super_admin, "roles": [] if super_admin else [{"organizacion_id": organization, "rol": role}]}


ADMIN, ADMIN2 = person("admin", "ADMIN"), person("admin2", "ADMIN")
ANA, BETO, CARLA = person("ana"), person("beto"), person("carla")
OUTSIDER = person("otro", "ADMIN", OTHER)
ROOT = person("root", super_admin=True)


class MemoryRepo:
    """Mismo contrato que `objective_plan_repository`. `before_commit` permite intercalar otra operacion entre la lectura y la escritura."""

    def __init__(self):
        self.control = {ORG: 0, OTHER: 0}
        self.members = {(ORG, user["usuario_id"]): {"super_admin": False} for user in (ADMIN, ADMIN2, ANA, BETO, CARLA)}
        self.members[(ORG, "root")] = {"super_admin": True}
        self.members[(OTHER, "otro")] = {"super_admin": False}
        self.plans, self.names, self.org_approvers, self.permissions = {}, {}, {}, {}
        self.admins = {ORG: {"admin", "admin2", "root"}, OTHER: {"otro", "root"}}
        self.viewers = set()
        self.before_commit = None
        self.writes = 0

    def _interleave(self):
        hook, self.before_commit = self.before_commit, None

        if hook:
            hook()

    def _lock(self, organization, control):
        if self.control[organization] != control:
            raise repository.ConcurrentUpdate

        self.control[organization] += 1
        self.writes += 1

    def control_revision(self, organization):
        if organization not in self.control:
            raise op.PlanError("PLAN_CONTROL_MISSING", "sin control")

        return self.control[organization]

    def member(self, organization, user_id):
        found = self.members.get((organization, user_id))
        admin = user_id in self.admins.get(organization, ())
        return None if found is None else {**found, "admin": admin, "captures": admin or user_id not in self.viewers}

    def people(self, organization):
        return [{"usuario_id": user_id, "nombre": f"Nombre {user_id}", "email": f"{user_id}@demo.test",
                 "es_editor": user_id not in self.admins.get(organization, ()) and user_id not in self.viewers} for scope, user_id in self.members if scope == organization]

    def approvers(self, organization):
        return self.org_approvers.get(organization, frozenset())

    def grants_at(self, organization, plan_id, user_id):
        return self.permissions.get((organization, plan_id, user_id), frozenset())

    def grants(self, organization, plan_id, user_id):
        return self.grants_at(organization, None, user_id) | self.grants_at(organization, plan_id, user_id)

    def destinations(self, organization):
        return [DESTINATION]

    def granted_plans(self, organization, user_id):
        return frozenset(plan_id for (scope, plan_id, person_id), found in self.permissions.items() if (scope, person_id) == (organization, user_id) and found)

    def plan_users(self, organization, plan_id):
        found = {}

        for (scope, granted_plan, user_id), capabilities in self.permissions.items():
            if scope == organization and granted_plan in (None, plan_id) and capabilities:
                found[user_id] = found.get(user_id, False) or granted_plan is None

        return [{"usuario_id": user_id, "todos": everywhere} for user_id, everywhere in found.items()]

    def header(self, plan_id):
        found = self.plans.get(plan_id)
        return None if found is None else {**found["header"], "estado": found["state"]}

    def list_headers(self, organization):
        return [item["header"] for item in self.plans.values() if item["header"]["organizacion_id"] == organization]

    def load(self, header):
        found = self.plans[header["plan_id"]]
        return codec.plan_from(header, json.loads(found["state"]), found["cells"], self.approvers(header["organizacion_id"]))

    def create(self, plan, name, normalized, user_id, control):
        self._interleave()
        self._lock(plan.organization_id, control)

        if (plan.organization_id, normalized) in self.names:
            raise op.PlanError(repository.DUPLICATE, "duplicado")

        self.names[(plan.organization_id, normalized)] = plan.plan_id
        header = {"plan_id": plan.plan_id, "organizacion_id": plan.organization_id, "nombre": name, "proyecto": plan.project, "dataset": plan.dataset, "revision": 1}
        self.plans[plan.plan_id] = {"header": header, "state": json.dumps(codec.state_to(plan)), "cells": ()}

    def save(self, before, after, revision, user_id, control, approvers=None, publisher=None):
        if after == before:
            return

        self._interleave()
        found = self.plans[after.plan_id]

        if found["header"]["revision"] != revision or self.control[after.organization_id] != control:
            raise repository.ConcurrentUpdate

        if any(self.member(after.organization_id, approver) is None for approver in (approvers or {})):
            raise op.PlanError("PLAN_APPROVAL_STALE", "revocado al confirmar")

        if publisher is not None:
            organization, user_id = after.organization_id, publisher["usuario_id"]

            found_member = self.member(organization, user_id)
            allowed = found_member is not None and (found_member["admin"] if publisher["admin"] else found_member["captures"] and bool(self.grants(organization, after.plan_id, user_id)))

            if not allowed:
                raise op.PlanError(repository.PUBLISHER_REVOKED, "revocado al confirmar", 403)

        self._lock(after.organization_id, control)
        found["header"]["revision"] += 1
        found["state"], found["cells"] = json.dumps(codec.state_to(after)), after.cells

    def replace_approvers(self, organization, users, actor_id, control):
        self._interleave()
        self._lock(organization, control)
        self.org_approvers[organization] = users

    def replace_grants(self, organization, plan_id, user_id, capabilities, actor_id, control):
        self._interleave()
        self._lock(organization, control)
        self.permissions[(organization, plan_id, user_id)] = capabilities


CATALOG, KEY_FIELD, LABEL_FIELD = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333")


class Provider:
    def __init__(self, keys=("centro",), available=True, error=None):
        self._keys, self._available, self._error = list(keys), available, error

    def available(self):
        return self._available

    def options(self, dimension, organization_id):
        if self._error:
            raise self._error

        return [(key, f"Nombre {key}") for key in self._keys]

    def contract(self, dimension):
        return {"v": 1, "catalogo_id": CATALOG, "campo_llave_id": KEY_FIELD, "campo_presentacion_id": LABEL_FIELD}


def configuration(version=1, approvers=()):
    return {
        "version": version, "calendar_version": "natural-1", "approvers": list(approvers),
        "dimensions": [{"key": "sucursal", "label": "Sucursal demo", "catalog_id": "cat-demo", "label_field_id": "campo-nombre"}],
        "indicators": [{"key": "unidades", "label": "Unidades", "value_type": op.INTEGER}],
        "blocks": [{"key": "sucursal", "label": "Por sucursal", "indicators": ["unidades"]}],
        "periods": [{"key": "2030-01", "start": "2030-01-01", "end": "2030-01-31", "calendar_version": "natural-1"}],
    }


CHANGE = [{"members": ["centro"], "indicator": "unidades", "value": "10"}]
CELL = {"period": "2030-01", "block": "sucursal", "members": ["centro"], "indicator": "unidades"}


class Base(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryRepo()
        self.events = []
        self.service = service_mod.ObjectivePlanService(self.repo, members_mod.Members(Provider()), lambda: NOW)

        for target, name, value in (
            (settings, "objective_plans_enabled", True), (settings, "objective_plans_publication_enabled", True),
            (service_mod, "is_plan_destination", lambda s, project, dataset: (project, dataset) == DESTINATION),
            (service_mod.catalog_service, "get_catalog", lambda cid: {"organizacion_id": ORG}),
            (audit_service, "event", lambda actor, action, **details: self.events.append((actor["usuario_id"], action, details)) or True),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assertHttp(self, code, call, *args):
        with self.assertRaises(HTTPException) as caught:
            call(*args)

        self.assertEqual(caught.exception.detail["code"], code, caught.exception.detail)
        return caught.exception.status_code

    def new_plan(self, name="Plan demo", approvers=()):
        return self.service.create(ADMIN, ORG, name, op.PROPOSED_DATASET, configuration(approvers=approvers))["plan_id"]

    def approved_plan(self):
        """Capturado por ana, a quien un administrador agrego al plan. Publicar no pide aprobacion."""

        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "ana", None, ["capturar"])
        self.service.save_draft(ANA, plan_id, "2030-01", "sucursal", 0, CHANGE, None, None)
        return plan_id

    def publish(self, plan_id, key="k1"):
        return self.service.publish(ANA, plan_id, "2030-01", "sucursal", key)

    def cells(self, plan_id):
        return self.repo.plans[plan_id]["cells"]


class SelfGrant(Base):
    def test_las_personas_solo_para_quien_configura_y_sin_correo(self):
        people = self.service.people(ADMIN, ORG)

        self.assertIn({"usuario_id": "ana", "nombre": "Nombre ana", "editor": True}, people)
        self.assertIn({"usuario_id": "admin", "nombre": "Nombre admin", "editor": False}, people)
        self.assertEqual({key for item in people for key in item}, {"usuario_id", "nombre", "editor"})
        self.assertNotIn("otro", [item["usuario_id"] for item in people])
        self.assertEqual(self.assertHttp("PLAN_FORBIDDEN", self.service.people, ANA, ORG), 403)

    def test_no_se_agrega_como_aprobador_por_ninguna_de_las_tres_vias(self):
        self.assertHttp("PLAN_SELF_GRANT", self.service.set_approvers, ADMIN, ORG, ["admin", "beto"])
        self.assertHttp("PLAN_SELF_GRANT", self.service.create, ADMIN, ORG, "Otro", op.PROPOSED_DATASET, configuration(approvers=["admin"]))

        plan_id = self.new_plan()
        self.assertHttp("PLAN_SELF_GRANT", self.service.reconfigure, ADMIN, plan_id, configuration(2, ["admin"]))

    def test_quitar_la_lista_del_plan_no_devuelve_al_actor_a_la_aprobacion(self):
        self.service.set_approvers(ADMIN2, ORG, ["admin"])                             # otro administrador lo designa en la organizacion
        plan_id = self.service.create(ADMIN2, ORG, "Con lista propia", op.PROPOSED_DATASET, configuration(approvers=["beto"]))["plan_id"]

        self.assertHttp("PLAN_SELF_GRANT", self.service.reconfigure, ADMIN, plan_id, configuration(2))
        self.service.reconfigure(ADMIN2, plan_id, configuration(2))                    # ADMIN2 no gana nada: permitido

    def test_limites_de_organizacion_y_facultades(self):
        self.assertHttp("PLAN_PERMISSION_INVALID", self.service.set_permissions, ADMIN, ORG, "otro", None, ["capturar"])
        self.assertHttp("PLAN_PERMISSION_INVALID", self.service.set_approvers, ADMIN, ORG, ["otro"])
        self.assertEqual(self.assertHttp("PLAN_FORBIDDEN", self.service.set_permissions, ADMIN, ORG, "root", None, ["capturar"]), 403)
        self.assertEqual(self.assertHttp("PLAN_FORBIDDEN", self.service.set_permissions, ANA, ORG, "beto", None, ["capturar"]), 403)
        self.repo.viewers.add("carla")
        self.assertHttp("PLAN_PERMISSION_INVALID", self.service.set_permissions, ADMIN, ORG, "carla", None, ["capturar"])          # un viewer no se agrega
        self.assertEqual(self.assertHttp("PLAN_NOT_FOUND", self.service.set_permissions, OUTSIDER, ORG, "ana", None, ["capturar"]), 404)
        self.assertHttp("PLAN_PERMISSION_INVALID", self.service.set_permissions, ADMIN, ORG, "ana", None, ["aprobar"])
        self.assertEqual(self.repo.permissions, {})

    def test_un_administrador_concedido_a_media_operacion_no_se_cuela(self):
        """Entre leer y escribir cambian los aprobadores: se vuelve a comprobar contra el estado nuevo."""

        self.service.set_approvers(ADMIN2, ORG, ["admin"])
        self.repo.before_commit = lambda: self.repo.replace_approvers(ORG, frozenset(), "admin2", self.repo.control[ORG])

        self.assertHttp("PLAN_SELF_GRANT", self.service.set_approvers, ADMIN, ORG, ["admin", "beto"])
        self.assertEqual(self.repo.approvers(ORG), frozenset())


class AdminApproves(Base):
    def drafted_plan(self, capturer=ANA, grantor=ADMIN, approvers=()):
        plan_id = self.new_plan(approvers=approvers)
        self.service.set_permissions(grantor, ORG, capturer["usuario_id"], None, ["capturar", "publicar"])
        self.service.save_draft(capturer, plan_id, "2030-01", "sucursal", 0, CHANGE, None, None)
        return plan_id

    def approve(self, user, plan_id):
        digest = self.service.block(user, plan_id, "2030-01", "sucursal")["digest"]
        return self.service.approve(user, plan_id, "2030-01", "sucursal", 1, digest)

    def test_un_administrador_o_superadministrador_aprueba_sin_estar_designado(self):
        for user in (ADMIN, ROOT):
            with self.subTest(user=user["usuario_id"]):
                self.setUp()
                plan_id = self.drafted_plan(approvers=["beto"])          # ni siquiera una lista propia del plan los excluye

                self.assertTrue(self.approve(user, plan_id)["aprobado"])
                self.assertEqual(self.service.publish(ANA, plan_id, "2030-01", "sucursal", "k1")["celdas"], 1)

    def test_quien_captura_sigue_sin_poder_aprobar_lo_suyo(self):
        plan_id = self.drafted_plan(capturer=ADMIN, grantor=ADMIN2)

        self.assertHttp("PLAN_APPROVER_IS_CAPTURER", self.approve, ADMIN, plan_id)
        self.assertTrue(self.approve(ADMIN2, plan_id)["aprobado"])

    def test_la_confirmacion_exige_seguir_siendo_admin_solo_a_quien_no_fue_designado(self):
        for designated, super_admin, expected in ((False, False, True), (True, False, False), (False, True, False)):
            script, _ = repository._approver_guard(0, "x", super_admin, designated)
            self.assertEqual("UPPER(rol) = 'ADMIN'" in script, expected, (designated, super_admin))


class UniqueNames(Base):
    def test_normaliza_mayusculas_espacios_y_formas_unicode(self):
        self.new_plan("Plan  Uno")

        for other in ("plan uno", "  PLAN UNO ", "Plan\u00a0Uno", "Ｐlan Uno"):
            self.assertHttp("PLAN_NAME_DUPLICATE", self.new_plan, other)

        self.new_plan("Plan Unó")                                       # los acentos distinguen
        self.assertEqual(service_mod.clean_name(" A\tB  c "), ("A B c", "a b c"))

    def test_otra_organizacion_puede_usar_el_mismo_nombre(self):
        self.new_plan("Plan Uno")

        with mock.patch.object(service_mod.catalog_service, "get_catalog", lambda cid: {"organizacion_id": OTHER}):
            self.service.create(OUTSIDER, OTHER, "Plan Uno", op.PROPOSED_DATASET, configuration())

        self.assertEqual(len(self.repo.plans), 2)

    def test_dos_altas_simultaneas_dejan_un_solo_plan(self):
        self.repo.before_commit = lambda: self.service.create(ADMIN2, ORG, "PLAN UNO", op.PROPOSED_DATASET, configuration())

        self.assertEqual(self.assertHttp("PLAN_NAME_DUPLICATE", self.new_plan, "Plan Uno"), 409)
        self.assertEqual([item["header"]["nombre"] for item in self.repo.plans.values()], ["PLAN UNO"])


class Revocation(Base):
    def test_publica_y_repetir_la_clave_no_duplica(self):
        plan_id = self.approved_plan()
        first = self.publish(plan_id)

        self.assertEqual(self.publish(plan_id), first)
        self.assertEqual(len(self.cells(plan_id)), 1)

    def test_revocar_la_captura_a_media_publicacion(self):
        plan_id = self.approved_plan()
        self.repo.before_commit = lambda: self.service.set_permissions(ADMIN, ORG, "ana", None, [])

        self.assertHttp("PLAN_FORBIDDEN", self.publish, plan_id)
        self.assertEqual(self.cells(plan_id), ())

    def test_la_revocacion_posterior_no_altera_lo_publicado(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        before = self.cells(plan_id)
        self.service.set_approvers(ADMIN, ORG, [])

        self.assertEqual(self.cells(plan_id), before)
        self.assertIsNone(self.service.history(ADMIN, plan_id, None, None, None, 10, 0)["versiones"][0]["aprobado_por"])

    def test_publicar_y_anular_estan_bloqueados_por_omision(self):
        plan_id = self.approved_plan()
        writes = self.repo.writes
        self.assertFalse(type(settings).model_fields["objective_plans_publication_enabled"].default)

        with mock.patch.object(settings, "objective_plans_publication_enabled", False):
            self.assertHttp("PLAN_PUBLICATION_BLOCKED", self.publish, plan_id)
            self.assertHttp("PLAN_PUBLICATION_BLOCKED", self.service.void, ANA, plan_id, CELL, "motivo", "v1")

        self.assertEqual((self.repo.writes, self.cells(plan_id)), (writes, ()))

    def test_en_un_periodo_cerrado_anula_quien_administra_sin_aprobacion(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)

        with mock.patch.object(self.service, "_now", lambda: NOW + timedelta(days=40)):
            self.assertEqual(self.assertHttp("PLAN_FORBIDDEN", self.service.void, ANA, plan_id, CELL, "error de captura", "v1"), 403)
            self.assertTrue(self.service.void(ADMIN, plan_id, CELL, "error de captura", "v1")["anulada"])

        self.assertEqual(len(self.cells(plan_id)), 2)


class PublisherRevocation(Base):
    def assertRejected(self, plan_id):
        self.assertHttp("PLAN_PUBLISHER_REVOKED", self.publish, plan_id)
        self.assertEqual(self.cells(plan_id), ())

    def test_pierde_el_acceso_entre_la_lectura_y_la_confirmacion(self):
        plan_id = self.approved_plan()
        self.repo.before_commit = lambda: self.repo.members.pop((ORG, "ana"))

        self.assertRejected(plan_id)
        self.assertRejected(plan_id)                                        # y ya perdido antes de empezar

    def test_pierde_la_concesion_sin_pasar_por_el_control(self):
        plan_id = self.approved_plan()
        self.repo.before_commit = lambda: self.repo.permissions.clear()

        self.assertRejected(plan_id)

    def test_el_rechazo_se_audita_y_no_publica(self):
        plan_id = self.approved_plan()
        self.repo.before_commit = lambda: self.repo.members.pop((ORG, "ana"))

        with mock.patch.object(self.service, "_rejected") as rejected, mock.patch.object(self.service, "_audit") as audited:
            self.assertRejected(plan_id)

        self.assertEqual(rejected.call_args[0][3], "PLAN_PUBLISHER_REVOKED")
        audited.assert_not_called()

    def test_perder_el_acceso_despues_conserva_el_historial(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        before = self.cells(plan_id)
        self.repo.members.pop((ORG, "ana"))

        self.assertEqual(self.cells(plan_id), before)
        self.assertEqual(self.service.history(ADMIN, plan_id, None, None, None, 10, 0)["versiones"][0]["publicado_por"], "ana")

    def test_anular_exige_seguir_administrando_al_confirmar(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        self.repo.before_commit = lambda: self.repo.admins[ORG].discard("admin")

        self.assertHttp("PLAN_PUBLISHER_REVOKED", self.service.void, ADMIN, plan_id, CELL, "error de captura", "v1")
        self.assertEqual(len(self.cells(plan_id)), 1)

    def test_una_escritura_sin_lote_no_lleva_guarda_de_publicador(self):
        with mock.patch.object(self.repo, "save", wraps=self.repo.save) as save:
            plan_id = self.approved_plan()

        self.assertTrue(save.call_args_list)
        self.assertEqual({call[0][6] for call in save.call_args_list}, {None})
        self.assertEqual(self.cells(plan_id), ())


class OnePersonPublishes(Base):
    def test_una_persona_captura_y_publica_sin_aprobacion(self):
        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "ana", None, ["capturar", "publicar"])
        self.service.save_draft(ANA, plan_id, "2030-01", "sucursal", 0, CHANGE, None, None)
        digest = self.service.block(ANA, plan_id, "2030-01", "sucursal")["digest"]

        self.assertHttp("PLAN_DRAFT_CONFLICT", self.service.publish, ANA, plan_id, "2030-01", "sucursal", "k1", "0" * 64)
        self.assertEqual(self.service.publish(ANA, plan_id, "2030-01", "sucursal", "k1", digest)["celdas"], 1)
        self.assertEqual(self.service.publish(ANA, plan_id, "2030-01", "sucursal", "k1", digest)["celdas"], 1)          # reintento
        self.assertEqual(len(self.cells(plan_id)), 1)

    def test_un_periodo_cerrado_solo_lo_corrige_quien_administra(self):
        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "ana", None, ["capturar"])

        with mock.patch.object(self.service, "_now", lambda: NOW + timedelta(days=40)), mock.patch.object(self.repo, "save", wraps=self.repo.save) as save:
            self.assertHttp("PLAN_FORBIDDEN", self.service.save_draft, ANA, plan_id, "2030-01", "sucursal", 0, CHANGE, "correccion demo", None, "k0")
            self.assertTrue(self.service.save_draft(ADMIN, plan_id, "2030-01", "sucursal", 0, CHANGE, "correccion demo", None, "k1")["publicado"])

        self.assertTrue(save.call_args[0][6]["admin"])


class SavingPublishes(Base):
    def added(self):
        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "ana", None, ["capturar"])
        return plan_id

    def save(self, user, plan_id, version=0, key="g1", changes=CHANGE):
        return self.service.save_draft(user, plan_id, "2030-01", "sucursal", version, changes, None, None, key)

    def test_guardar_publica_y_reintentar_no_duplica(self):
        plan_id = self.added()

        self.assertEqual(self.save(ANA, plan_id), {"draft_version": 1, "publicado": True, "celdas": 1})
        self.assertEqual(self.save(ANA, plan_id), {"draft_version": 1, "publicado": True, "celdas": 1})
        self.assertEqual(len(self.cells(plan_id)), 1)
        self.assertEqual(self.service.block(ANA, plan_id, "2030-01", "sucursal")["values"], [])

    def test_quien_administra_no_necesita_agregarse(self):
        plan_id = self.new_plan()

        self.assertTrue(self.save(ADMIN, plan_id)["publicado"])

    def test_un_editor_no_agregado_no_ve_ni_captura_y_uno_agregado_no_configura(self):
        plan_id = self.added()

        self.assertHttp("PLAN_FORBIDDEN", self.service.detail, BETO, plan_id)
        self.assertHttp("PLAN_FORBIDDEN", self.save, BETO, plan_id)
        self.assertHttp("PLAN_FORBIDDEN", self.service.reconfigure, ANA, plan_id, configuration(2))
        self.assertHttp("PLAN_FORBIDDEN", self.service.plan_users, ANA, plan_id)
        self.assertEqual(self.service.plan_users(ADMIN, plan_id), [{"usuario_id": "ana", "todos": True}])

    def test_con_la_publicacion_apagada_solo_queda_el_borrador(self):
        plan_id = self.added()

        with mock.patch.object(settings, "objective_plans_publication_enabled", False):
            self.assertEqual(self.save(ANA, plan_id), {"draft_version": 1, "publicado": False, "celdas": 0})

        self.assertEqual(self.cells(plan_id), ())

    def test_quitar_del_plan_a_media_captura_no_publica(self):
        plan_id = self.added()
        self.repo.before_commit = lambda: self.service.set_permissions(ADMIN, ORG, "ana", None, [])

        self.assertHttp("PLAN_FORBIDDEN", self.save, ANA, plan_id)
        self.assertEqual(self.cells(plan_id), ())


class AuditAndIsolation(Base):
    def actions(self):
        return [action for _, action, _ in self.events]

    def test_eventos_y_rechazos_sin_valores_capturados(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        self.assertHttp("PLAN_FORBIDDEN", self.service.set_permissions, ANA, ORG, "beto", None, ["capturar"])

        for action in ("CREATED", "ACCESS_CHANGED", "DRAFT_SAVED", "PUBLISHED", "REJECTED"):
            self.assertIn(AuditAction[f"OBJECTIVE_PLAN_{action}"], self.actions())

        self.assertNotIn('"10"', json.dumps([details for _, _, details in self.events], default=str))

    def test_repetir_una_publicacion_no_vuelve_a_auditarla(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        self.publish(plan_id)

        self.assertEqual(self.actions().count(AuditAction.OBJECTIVE_PLAN_PUBLISHED), 1)

    def test_otra_organizacion_no_ve_ni_cambia_el_plan(self):
        plan_id = self.approved_plan()

        for call, args in ((self.service.detail, (plan_id,)), (self.service.publish, (plan_id, "2030-01", "sucursal", "x")),
                           (self.service.pending, (plan_id,)), (self.service.list_plans, (ORG,))):
            self.assertEqual(self.assertHttp("PLAN_NOT_FOUND", call, OUTSIDER, *args), 404)

        with mock.patch.object(service_mod.catalog_service, "get_catalog", lambda cid: {"organizacion_id": OTHER}):
            self.assertHttp("PLAN_CONFIGURATION_INVALID", self.service.create, ADMIN, ORG, "Ajeno", op.PROPOSED_DATASET, configuration())

    def test_el_listado_solo_muestra_lo_concedido(self):
        first, second = self.new_plan(), self.new_plan("Otro plan")
        listed = lambda: {item["plan_id"] for item in self.service.list_plans(CARLA, ORG)}

        self.assertEqual(listed(), set())
        self.service.set_permissions(ADMIN, ORG, "carla", second, ["capturar"])
        self.assertEqual(listed(), {second})
        self.service.set_permissions(ADMIN, ORG, "carla", None, ["ver"])
        self.assertEqual(listed(), {first, second})

    def test_quien_captura_no_aprueba(self):
        self.service.set_approvers(ADMIN, ORG, ["beto"])
        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "beto", None, ["capturar"])
        self.service.save_draft(BETO, plan_id, "2030-01", "sucursal", 0, CHANGE, None, None)
        digest = self.service.block(BETO, plan_id, "2030-01", "sucursal")["digest"]

        self.assertHttp("PLAN_APPROVER_IS_CAPTURER", self.service.approve, BETO, plan_id, "2030-01", "sucursal", 1, digest)

    def test_apagado_responde_404_sin_leer(self):
        with mock.patch.object(settings, "objective_plans_enabled", False):
            self.assertEqual(self.assertHttp("OBJECTIVE_PLANS_DISABLED", self.service.detail, ADMIN, "x"), 404)

    def test_el_estado_sobrevive_el_viaje_de_ida_y_vuelta(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        header = self.repo.header(plan_id)
        loaded = self.repo.load(header)

        self.assertEqual(codec.state_to(loaded), json.loads(header["estado"]))
        self.assertEqual(loaded.configuration.dimensions[0].label_field_id, "campo-nombre")
        row = codec.cell_to_row(loaded.cells[0], loaded.batches[0])
        row.update({name: datetime.fromisoformat(row[name]).date() for name in ("periodo_desde", "periodo_hasta")})
        self.assertEqual(codec.cell_from_row(row), loaded.cells[0])


class Dimensions(Base):
    def draft(self, provider):
        self.service.set_approvers(ADMIN, ORG, ["beto"])
        plan_id = self.new_plan()
        self.service.set_permissions(ADMIN, ORG, "ana", None, ["capturar"])
        self.service._members = members_mod.Members(provider)
        return self.service.save_draft(ANA, plan_id, "2030-01", "sucursal", 0, CHANGE, None, None)

    def test_acepta_solo_llaves_vigentes(self):
        self.assertEqual(self.draft(Provider(("centro", "norte"))), {"draft_version": 1, "publicado": False, "celdas": 0})

    def test_una_llave_no_vigente_se_rechaza(self):
        with self.assertRaises(HTTPException) as caught:
            self.draft(Provider(("norte",)))

        self.assertEqual(caught.exception.detail["code"], "PLAN_CELL_INVALID")

    def test_sin_proveedor_valido_o_sin_datos_completos_falla_cerrada(self):
        for provider in (None, Provider(available=False), Provider(()), Provider(error=RuntimeError("caido")),
                         Provider(tuple(str(i) for i in range(members_mod.MAX_MEMBERS + 1)))):
            with self.subTest(provider=provider):
                self.repo.__init__()

                with self.assertRaises(HTTPException) as caught:
                    self.draft(provider)

                self.assertEqual(caught.exception.detail["code"], "PLAN_DIMENSIONS_UNAVAILABLE")


class LookupCore(unittest.TestCase):
    """El adaptador real sobre el nucleo de CAT-LOOKUP, con sus lecturas sustituidas."""

    CATALOG, KEY_ID, LABEL_ID = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "33333333-3333-3333-3333-333333333333"

    def setUp(self):
        from app.services.catalog_dataset_service import catalog_dataset_service
        from app.services.catalog_service import catalog_service
        from app.services.reference_key_service import reference_key_service

        self.origin = {"catalogo_id": self.CATALOG, "organizacion_id": ORG, "activo": True, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "sucursales",
                       "borrado_estado": None}
        self.fields = [{"campo_id": self.KEY_ID, "nombre_campo": "CLAVE", "tipo": "STRING", "activo": True, "clave_referencia": True, "calculo": None},
                       {"campo_id": self.LABEL_ID, "nombre_campo": "NOMBRE", "tipo": "STRING", "activo": True, "clave_referencia": None, "calculo": None}]
        self.pages, self.queries = [], []

        def run(sql, job_config):
            self.queries.append((sql, {p.name: p.value for p in job_config.query_parameters}))
            return [SimpleNamespace(items=lambda row=row: row.items()) for row in self.pages.pop(0)]

        for target, name, value in (
            (members_mod.reference_read, "enabled", lambda: True),
            (catalog_service, "get_organization", lambda oid: {"organizacion_id": oid, "proyecto_bigquery": "p", "dataset_catalogos": "d"}),
            (reference_key_service, "_catalog_state", lambda cid: self.origin),
            (reference_key_service, "_fields", lambda cid: [dict(item) for item in self.fields]),
            (catalog_dataset_service, "load_allowlist", lambda oid: []),
            (catalog_service, "_table_ref", lambda row: "p.d.sucursales"),
            (catalog_service, "_fetch_table", lambda ref: object()),
            (catalog_service, "_physical_types", lambda table: {"CLAVE": "STRING", "NOMBRE": "STRING", "REGISTRO_ID": "STRING"}),
            (catalog_service, "_run_data_query", run),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.dimension = op.Dimension("sucursal", "Sucursal", self.CATALOG, self.LABEL_ID)

    def rows(self, *keys):
        return [{"llave": key, "presentacion": key, "llave_texto": key, "orden": key} for key in keys]

    def read(self):
        return members_mod.lookup_members(self.dimension, ORG)

    def assertUnavailable(self):
        with self.assertRaises(op.PlanError) as caught:
            self.read()

        self.assertEqual(caught.exception.code, "PLAN_DIMENSIONS_UNAVAILABLE")

    def test_usa_la_consulta_de_opciones_y_recorre_las_paginas(self):
        with mock.patch.object(members_mod, "PAGE_SIZE", 2):
            self.pages = [self.rows("a", "b"), self.rows("c")]
            self.assertEqual(self.read(), frozenset({"a", "b", "c"}))

        self.assertIn("COUNT(DISTINCT", self.queries[0][0])
        self.assertEqual(self.queries[1][1], {"page_limit": 2, "after_label": "b", "after_key": "b"})

    def test_origen_que_no_cumple_el_contrato_no_entrega_llaves(self):
        for change in ({"organizacion_id": OTHER}, {"activo": False}, {"proyecto_bigquery": "ajeno"}, {"dataset_bigquery": "ajeno"}):
            with self.subTest(change=change):
                original = dict(self.origin)
                self.origin.update(change)
                self.assertUnavailable()
                self.origin = original

        self.fields[0]["clave_referencia"] = False
        self.assertUnavailable()
        self.assertEqual(self.queries, [])

    def test_con_cat_lookup_apagado_no_consulta_nada(self):
        with mock.patch.object(members_mod.reference_read, "enabled", lambda: False), mock.patch.object(members_mod.catalog_service, "get_organization") as organization:
            self.assertUnavailable()
            organization.assert_not_called()


class RepositorySql(unittest.TestCase):
    """El SQL que ejecutaria BigQuery: orden del control, guarda del aprobador y traduccion de errores."""

    def setUp(self):
        self.calls, self.error = [], None

        def query(script, job_config=None, **kwargs):
            self.calls.append((script, job_config, kwargs))

            def result():
                if self.error:
                    raise self.error

                return []

            return SimpleNamespace(result=result)

        patcher = mock.patch.object(repository.bigquery_service, "client", SimpleNamespace(query=query))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = op.create_plan("p1", ORG, *DESTINATION, [DESTINATION], codec.configuration_from(configuration()), op.Actor("admin", frozenset({op.CONFIGURE})), {"beto"})

    def test_las_personas_son_las_activas_de_la_organizacion_con_cualquier_rol(self):
        repository.people(ORG)
        script = self.calls[-1][0]

        self.assertIn("SELECT u.usuario_id, u.nombre, EXISTS", script)
        self.assertIn("u.activo = TRUE", script)
        self.assertIn("o.organizacion_id = @organizacion AND o.activo = TRUE", script)
        self.assertNotIn("rol", script.rsplit("WHERE u.activo", 1)[1])          # se listan con cualquier rol
        self.assertNotIn("email", script)

    def assertLockFirst(self, script):
        body = script.split("BEGIN TRANSACTION;", 1)[1].lstrip()
        self.assertTrue(body.startswith("UPDATE `") and "objective_plan_control`" in body.split("\n")[0], body[:200])
        self.assertIn("revision = @control", body.split("\n")[0])

    def test_alta_bloquea_el_control_antes_de_mirar_el_nombre(self):
        repository.create(self.plan, "Plan", "plan", "admin", 3)
        script, _, kwargs = self.calls[0]

        self.assertLockFirst(script)
        self.assertLess(script.index("objective_plan_control"), script.index("nombre_normalizado = @normalizado"))
        self.assertIsNone(kwargs["job_retry"])

    def test_permisos_y_aprobadores_tambien_pasan_por_el_control(self):
        repository.replace_approvers(ORG, frozenset({"beto"}), "admin", 1)
        repository.replace_grants(ORG, None, "ana", frozenset({"capturar"}), "admin", 2)

        for script, _, _ in self.calls:
            self.assertLockFirst(script)

    def test_la_escritura_vuelve_a_exigir_al_aprobador_activo(self):
        changed = op.set_organization_approvers(self.plan, {"carla"}, op.Actor("admin", frozenset({op.CONFIGURE})))
        repository.save(self.plan, changed, 1, "admin", 1, {"beto": False})
        script = self.calls[0][0]

        self.assertLockFirst(script)
        self.assertIn(".usuarios` SET activo = activo WHERE usuario_id = @aprobador_0 AND activo = TRUE", script)
        self.assertIn(".usuario_organizacion` SET activo = activo WHERE usuario_id = @aprobador_0 AND activo = TRUE AND organizacion_id = @organizacion", script)
        self.assertLess(script.index("@aprobador_0"), script.index("COMMIT TRANSACTION"))

        repository.save(self.plan, changed, 1, "admin", 1, {"root": True})
        self.assertNotIn("usuario_organizacion`", self.calls[1][0])

    def test_la_escritura_vuelve_a_exigir_al_publicador(self):
        changed = op.set_organization_approvers(self.plan, {"carla"}, op.Actor("admin", frozenset({op.CONFIGURE})))
        repository.save(self.plan, changed, 1, "admin", 1, {"beto": False}, {"usuario_id": "ana", "super_admin": False, "admin": False})
        script, config, _ = self.calls[0]

        self.assertLockFirst(script)
        self.assertIn(".usuarios` SET activo = activo WHERE usuario_id = @publicador AND activo = TRUE;", script)
        self.assertIn("usuario_id = @publicador AND activo = TRUE AND organizacion_id = @organizacion AND UPPER(rol) IN ('EDITOR', 'ADMIN')", script)
        self.assertIn("objective_plan_permissions`", script)
        self.assertIn("@aprobador_0", script)
        self.assertLess(script.index("objective_plan_permissions`"), script.index("COMMIT TRANSACTION"))

        repository.save(self.plan, changed, 1, "admin", 1, {}, {"usuario_id": "ana", "super_admin": False, "admin": True})
        self.assertIn("UPPER(rol) IN ('ADMIN')", self.calls[1][0])
        self.assertNotIn("objective_plan_permissions`", self.calls[1][0])

        repository.save(self.plan, changed, 1, "admin", 1, {}, {"usuario_id": "root", "super_admin": True, "admin": True})
        self.assertNotIn("usuario_organizacion`", self.calls[2][0])

    def test_publicador_revocado_en_la_transaccion(self):
        self.error = BadRequest("PLAN_PUBLISHER_REVOKED")

        with self.assertRaises(op.PlanError) as caught:
            repository.create(self.plan, "Plan", "plan", "admin", 1)

        self.assertEqual((caught.exception.code, caught.exception.status), ("PLAN_PUBLISHER_REVOKED", 403))

    def test_errores_de_la_transaccion(self):
        for text, expected in (("PLAN_APPROVER_REVOKED", "PLAN_APPROVAL_STALE"), ("PLAN_NAME_DUPLICATE", "PLAN_NAME_DUPLICATE")):
            self.error = BadRequest(text)

            with self.assertRaises(op.PlanError) as caught:
                repository.create(self.plan, "Plan", "plan", "admin", 1)

            self.assertEqual(caught.exception.code, expected)

        for text in ("PLAN_CONCURRENT_UPDATE", "Transaction is aborted due to concurrent update against table x"):
            self.error = BadRequest(text)

            with self.assertRaises(repository.ConcurrentUpdate):
                repository.create(self.plan, "Plan", "plan", "admin", 1)

    def test_sin_fila_de_control_no_se_escribe(self):
        with self.assertRaises(op.PlanError) as caught:
            repository.control_revision(ORG)

        self.assertEqual(caught.exception.code, "PLAN_CONTROL_MISSING")

    def test_esquema(self):
        metadata = schema.metadata_statements("catalog_manager")

        self.assertTrue(any("objective_plan_control`" in item for item in metadata))
        self.assertTrue(any("nombre_normalizado STRING NOT NULL" in item for item in metadata))
        self.assertTrue(all(item.startswith("CREATE TABLE IF NOT EXISTS") for item in metadata))


class Routes(unittest.TestCase):
    def test_un_plan_de_otra_organizacion_es_403_en_la_capa_central(self):
        from app.routes import objective_plans as routes
        from app.utils import authorization

        with mock.patch.object(routes.service, "organization_of", lambda plan_id: ORG), mock.patch.object(routes.service, "detail") as detail, \
                mock.patch.object(authorization.audit_service, "event") as event:
            with self.assertRaises(HTTPException) as caught:
                routes.plan_detail("p1", OUTSIDER)

            self.assertEqual(caught.exception.status_code, 403)
            detail.assert_not_called()
            event.assert_called()

    def test_publicar_y_anular_exigen_clave_de_idempotencia(self):
        from app.routes.objective_plans import idempotency_key

        for value in (None, "", "x" * 201):
            with self.assertRaises(HTTPException) as caught:
                idempotency_key(value)

            self.assertEqual(caught.exception.status_code, 428)

        self.assertEqual(idempotency_key("k1"), "k1")


class Destinations(unittest.TestCase):
    def test_solo_el_destino_de_planes_y_nunca_como_catalogo(self):
        production = SimpleNamespace(app_environment="production")

        with mock.patch.object(environments, "_env", lambda s: environments.Environment.PRODUCTION):
            self.assertTrue(environments.is_plan_destination(production, *DESTINATION))
            self.assertFalse(environments.is_catalog_destination(production, *DESTINATION))
            self.assertFalse(environments.is_plan_destination(production, "base-maestra-gn", "catalog_manager"))

        with mock.patch.object(environments, "_env", lambda s: environments.Environment.DEVELOPMENT):
            dev = ("base-maestra-gn", "int_objetivos_dev")
            self.assertFalse(environments.is_plan_destination(production, *DESTINATION))
            self.assertTrue(environments.is_plan_destination(production, *dev))
            self.assertFalse(environments.is_catalog_destination(production, *dev))
            self.assertEqual(environments.PROFILES[environments.Environment.DEVELOPMENT].plan_destinations, {dev})

        with mock.patch.object(environments, "_env", lambda s: environments.Environment.PRODUCTION):
            self.assertFalse(environments.is_plan_destination(production, "base-maestra-gn", "int_objetivos_dev"))


class Snapshots(Base):
    """CL-15 / CL-F5 (F37): lo publicado congela la dimension y protege a su catalogo origen."""

    def test_publicar_congela_la_dimension_y_un_cambio_posterior_no_la_altera(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        cell = self.cells(plan_id)[0]

        self.assertEqual(json.loads(cell.snapshots[0]), {"v": 1, "catalogo_id": CATALOG, "campo_llave_id": KEY_FIELD, "campo_presentacion_id": LABEL_FIELD,
                                                         "llave": "centro", "presentacion": "Nombre centro"})

        with mock.patch.object(Provider, "options", lambda self, dimension, organization_id: [("centro", "Renombrado")]):
            row = self.service.history(ADMIN, plan_id, None, None, None, 10, 0)["versiones"][0]

        self.assertEqual(json.loads(row["instantanea_1"])["presentacion"], "Nombre centro")
        self.assertIsNone(row["instantanea_2"])
        self.assertEqual(codec.cell_from_row(row).snapshots, cell.snapshots)

    def test_anular_conserva_la_instantanea(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        self.service.void(ADMIN, plan_id, CELL, "error de captura", "k2")
        first, voided = self.cells(plan_id)

        self.assertEqual(voided.snapshots, first.snapshots)

    def test_una_llave_que_ya_no_esta_vigente_no_se_congela(self):
        plan_id = self.approved_plan()
        plan = self.repo.load(self.repo.header(plan_id))
        snapshot = self.service._snapshots(plan)

        with self.assertRaises(op.PlanError) as caught:
            snapshot(op.CellKey("2030-01", "sucursal", ("norte",), "unidades"))

        self.assertEqual(caught.exception.code, "PLAN_CELL_INVALID")

    def test_una_bitacora_sin_instantaneas_se_sigue_leyendo(self):
        plan_id = self.approved_plan()
        self.publish(plan_id)
        row = self.service.history(ADMIN, plan_id, None, None, None, 10, 0)["versiones"][0]

        del row["instantanea_1"], row["instantanea_2"]
        self.assertEqual(codec.cell_from_row(row).snapshots, ())


class SourceRace(unittest.TestCase):
    """F33: publicar y retirar la llave del origen no pueden confirmar las dos."""

    ORGANIZATION = "11111111-1111-4111-8111-111111111111"
    SOURCE = "22222222-2222-4222-8222-222222222222"

    def cell(self, status):
        snapshot = json.dumps({"catalogo_id": self.SOURCE, "campo_llave_id": "campo-llave"})
        return SimpleNamespace(status=status, snapshots=(snapshot, snapshot))

    def test_solo_lo_que_se_publica_exige_la_llave(self):
        self.assertEqual(repository._published_sources((self.cell(op.PUBLISHED),)), [(self.SOURCE, "campo-llave")])
        self.assertEqual(repository._published_sources((self.cell(op.VOIDED),)), [])

    def test_toma_los_controles_del_retiro_y_exige_la_llave_declarada(self):
        script, parameters = repository._source_guard(self.ORGANIZATION, [(self.SOURCE, "campo-llave")])

        for scope, identifier in ((rc.SCOPE_ORGANIZATION, self.ORGANIZATION), (rc.SCOPE_CATALOG, self.SOURCE)):
            self.assertIn(rc.lock_step(rc.control_for(scope, identifier)), script)

        self.assertIn("clave_referencia = TRUE", script)
        self.assertIn(repository.SOURCE_CHANGED, script)
        self.assertEqual([item.value for item in parameters], [self.SOURCE, "campo-llave"])

    def test_la_llave_retirada_al_confirmar_no_publica(self):
        client = mock.MagicMock()
        client.query.side_effect = BadRequest(f"Query error: {repository.SOURCE_CHANGED}")

        with mock.patch.object(repository, "bigquery_service", mock.MagicMock(client=client)), self.assertRaises(op.PlanError) as caught:
            repository._write("SELECT 1", [], self.ORGANIZATION)

        self.assertEqual(caught.exception.code, "PLAN_DIMENSIONS_UNAVAILABLE")


class SameFieldAsLabel(Base):
    def test_el_campo_llave_no_sirve_de_presentacion(self):
        plan = self.repo.load(self.repo.header(self.approved_plan()))
        contract = {"campo_llave_id": KEY_FIELD, "campo_presentacion_id": KEY_FIELD}

        with mock.patch.object(Provider, "contract", lambda self, dimension: contract), self.assertRaises(op.PlanError) as caught:
            self.service._check_labels(plan.configuration)

        self.assertEqual(caught.exception.code, "PLAN_CONFIGURATION_INVALID")

    def test_sin_llave_declarada_la_configuracion_se_guarda(self):
        plan = self.repo.load(self.repo.header(self.approved_plan()))

        def missing(self, dimension):
            raise op.PlanError("PLAN_DIMENSIONS_UNAVAILABLE", "sin llave")

        with mock.patch.object(Provider, "contract", missing):
            self.service._check_labels(plan.configuration)


class PublicationSwitch(Base):
    def test_la_pantalla_lee_el_interruptor_del_servidor(self):
        plan_id = self.approved_plan()

        for value in (False, True):
            with mock.patch.object(settings, "objective_plans_publication_enabled", value):
                self.assertIs(self.service.detail(ADMIN, plan_id)["publicacion_habilitada"], value)


class Consumer(unittest.TestCase):
    def setUp(self):
        self.addCleanup(reference_dimensions.unregister_consumer, consumer_mod.NAME)

    def register(self, enabled, environment):
        with mock.patch.object(settings, "objective_plans_enabled", enabled), mock.patch.object(settings, "environment", environment):
            return consumer_mod.register()

    def test_con_los_planes_apagados_no_se_registra_nada(self):
        self.assertFalse(self.register(False, "production"))
        self.assertNotIn(consumer_mod.NAME, reference_dimensions.consumers())

    def test_encendido_cuenta_dentro_de_la_transaccion_sobre_la_bitacora_del_entorno(self):
        for environment, dataset in (("production", "int_objetivos"), ("development", "int_objetivos_dev")):
            self.assertTrue(self.register(True, environment))
            sql = reference_dimensions.consumers()[consumer_mod.NAME].sql

            self.assertIn(f"`base-maestra-gn.{dataset}.objetivos_plan_bitacora`", sql)
            self.assertIn(sql, reference_dimensions.sql_terms())

    def test_el_conteo_protege_y_un_fallo_bloquea(self):
        self.register(True, "production")
        client = mock.MagicMock()

        with mock.patch.object(consumer_mod, "bigquery_service", mock.MagicMock(client=client)):
            client.query.return_value.result.return_value = [{"n": 3}]
            self.assertEqual(reference_dimensions.consumer_counts(CATALOG), {consumer_mod.NAME: 3})

            client.query.side_effect = RuntimeError("sin tabla")

            with self.assertRaises(reference_dimensions.rk.ReferenceKeyRejection):
                reference_dimensions.consumer_counts(CATALOG)


if __name__ == "__main__":
    unittest.main()

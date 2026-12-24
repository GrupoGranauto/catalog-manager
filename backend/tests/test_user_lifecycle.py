"""Desactivacion global, eliminacion con aprobacion, jerarquia entre personas, ultimo filtro entre dispositivos y exportacion rapida. Todo en memoria."""

import unittest
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound

from test_access_admin import A, ADMIN_A, ADMIN_B, B, C, EDITOR, SUPER, MemoryRepo, PlatformFlow, person
from test_user_profile import FakeRepo, FakeStorage, FakeTitles, data_url

from app.config import settings
from app.services import saved_filters
from app.services.access_service import AccessService
from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.identity_gateway import IdentityGateway
from app.services.user_lifecycle import UserLifecycleService
from app.services.user_profile import UserProfileService
from app.utils.cache import TTLCache, user_cache


class Repo(MemoryRepo):
    def purge_assignments(self, usuario_id):
        self.uo = [row for row in self.uo if row["usuario_id"] != usuario_id]
        self.uc = [row for row in self.uc if row["usuario_id"] != usuario_id]


class LifecycleRepo:
    def __init__(self, users, profiles, order):
        self.users, self.profiles, self.order = users, profiles, order

    def set_inactive(self, usuario_id):
        self.users.users[usuario_id]["activo"] = False

    def set_active(self, usuario_id):
        self.users.users[usuario_id]["activo"] = True

    def pending(self):
        return [{"usuario_id": i, "email": self.users.users[i]["email"], "nombre": self.users.users[i]["nombre"],
                 "solicitado_en": row["borrado_solicitado_en"], "solicitado_por": row["borrado_solicitado_por"]}
                for i, row in self.profiles.rows.items() if row.get("borrado_solicitado_por")]

    def purge_preferences(self, usuario_id):
        self.order.append("preferencias")

    def delete_identity_rows(self, usuario_id):
        self.order.append("usuario")
        self.profiles.rows.pop(usuario_id, None)
        self.users.users.pop(usuario_id)


def code(case, status, func, *args, **kwargs):
    with case.assertRaises(HTTPException) as caught:
        func(*args, **kwargs)

    case.assertEqual(caught.exception.status_code, status, caught.exception.detail)
    detail = caught.exception.detail

    return detail["code"] if isinstance(detail, dict) else detail


class Base(unittest.TestCase):
    def setUp(self):
        self.users = Repo()
        self.users.insert_assignment("l-ana", "u-ana", A, "EDITOR")
        self.users.insert_assignment("l-ana-b", "u-ana", B, "EDITOR")
        self.profiles = UserProfileService(FakeRepo(), FakeStorage(), FakeTitles())
        self.profiles.repo.organizations = {}
        self.identities, self.order, self.account_emails = mock.Mock(), [], None
        self.identities.delete_account.side_effect = self.delete_account
        self.identities.account_ids.return_value = ["uid-ana"]
        self.access = AccessService(self.users, self.profiles, FakeTitles(), self.identities)
        self.service = UserLifecycleService(LifecycleRepo(self.users, self.profiles.repo, self.order), self.access)
        patcher = mock.patch.object(audit_service, "event")
        self.events = patcher.start()
        self.addCleanup(patcher.stop)

    def delete_account(self, email, before_delete=None, uids=()):
        self.searched = (email, list(uids))
        before_delete(self.account_emails or [email])
        self.order.append("identidad")

    def audited(self):
        return [call.args[1] for call in self.events.call_args_list]

    def active(self, usuario_id):
        return self.users.users[usuario_id]["activo"]

    def settings(self, **values):
        for name, value in values.items():
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class Hierarchy(Base):
    def test_admin_desactiva_a_un_editor_compartido_y_es_global(self):
        for actor in (ADMIN_A, ADMIN_B):
            self.users.users["u-ana"]["activo"] = True
            self.assertEqual(self.service.deactivate(actor, "u-ana")["organizaciones"], 2)
            self.assertFalse(self.active("u-ana"))

        self.assertIn(AuditAction.USER_DEACTIVATED, self.audited())

    def test_admin_no_actua_sobre_admins_super_admins_ni_si_mismo_ni_ajenos(self):
        self.users.users["u-rh"]["email"] = "jefa@grupogranauto.mx"
        self.users.insert_assignment("l-rh", "u-rh", A, "VIEWER")
        self.settings(super_admin_emails="jefa@grupogranauto.mx")
        self.users.insert_assignment("l-admin2", "u-admin-a2", A, "ADMIN")

        for action in (self.service.deactivate, self.service.request_deletion):
            for target in ("u-rh", "u-admin-a2", "u-only-b"):
                with self.subTest(target=target, action=action.__name__):
                    code(self, 403, action, ADMIN_A, target)

            self.assertEqual(code(self, 403, action, ADMIN_A, "u-admin-a"), "SELF_ACTION")
            code(self, 403, action, EDITOR, "u-ana")

        self.assertTrue(all(self.active(uid) for uid in ("u-rh", "u-only-b", "u-admin-a")))

    def test_super_admin_desactiva_admins_pero_no_a_si_mismo_ni_al_ultimo(self):
        self.users.insert_assignment("l-admin2", "u-admin-a2", A, "ADMIN")
        self.service.deactivate(SUPER, "u-admin-a2", True)
        self.assertFalse(self.active("u-admin-a2"))

        self.users.users["u-ana"]["email"] = "jefa@grupogranauto.mx"
        self.users.users["u-rh"]["email"] = "otro@grupogranauto.mx"
        self.users.users["u-rh"]["activo"] = False
        self.settings(super_admin_emails="jefa@grupogranauto.mx,otro@grupogranauto.mx")
        self.assertEqual(code(self, 409, self.service.deactivate, SUPER, "u-ana"), "LAST_SUPER_ADMIN")
        self.assertEqual(code(self, 403, self.service.deactivate, {**SUPER, "usuario_id": "u-ana"}, "u-ana"), "SELF_ACTION")

    def test_admin_no_cambia_el_rol_de_un_admin_con_organizaciones_ajenas(self):
        self.users.insert_assignment("l-rh-a", "u-rh", A, "ADMIN")
        self.users.insert_assignment("l-rh-c", "u-rh", C, "ADMIN")

        self.assertEqual(code(self, 403, self.access.change_role, ADMIN_A, "l-rh-a", "EDITOR", ["c1"]), "ADMIN_ROLE_PROTECTED")
        self.assertEqual({row["rol"] for row in self.users.uo if row["usuario_id"] == "u-rh"}, {"ADMIN"})
        # Los datos globales si: la persona comparte una de sus organizaciones.
        self.assertEqual(self.access.update_user(ADMIN_A, "u-rh", nombre="Nombre nuevo")["changed"], ["nombre"])

    def test_admin_cambia_el_rol_de_un_compartido_en_todas_sus_organizaciones(self):
        self.access.change_role(ADMIN_A, "l-ana", "VIEWER")

        self.assertEqual({row["rol"] for row in self.users.uo if row["usuario_id"] == "u-ana" and row["activo"]}, {"VIEWER"})

    def test_cada_persona_conserva_una_organizacion(self):
        self.access.revoke_organization(SUPER, "l-ana-b")

        self.assertEqual(code(self, 409, self.access.revoke_organization, SUPER, "l-ana"), "LAST_ORGANIZATION")

    def test_la_fotografia_ajena_solo_la_ve_quien_administra_a_la_persona(self):
        self.profiles.repo.rows["u-ana"] = {"foto": "Granauto/Usuarios/u-ana/" + "a" * 32 + ".png"}

        for actor in (SUPER, ADMIN_A, ADMIN_B):
            self.assertIsNotNone(self.access.photo_of(actor, "u-ana"))

        code(self, 403, self.access.photo_of, person("u-admin-c", [(C, "ADMIN")]), "u-ana")

    def test_los_permisos_de_la_lista_siguen_las_mismas_reglas(self):
        rows = {row["usuario_id"]: row for row in self.access.list_users(ADMIN_A)["data"]}

        self.assertEqual((rows["u-ana"]["puede_desactivar"], rows["u-ana"]["organizaciones_total"]), (True, 2))
        self.assertEqual((rows["u-admin-a"]["puede_desactivar"], rows["u-admin-a"]["puede_eliminar"]), (False, False))


class AdminRoleProtection(Base):
    """Solo SUPER_ADMIN degrada a un ADMIN: sin esa via no se puede desactivarlo ni eliminarlo despues."""

    def setUp(self):
        super().setUp()
        self.users.insert_assignment("l-admin2", "u-admin-a2", A, "ADMIN")

    def untouched(self):
        self.assertEqual([(row["rol"], row["activo"]) for row in self.users.uo if row["usuario_id"] == "u-admin-a2"], [("ADMIN", True)])
        self.assertTrue(self.active("u-admin-a2"))

    def test_admin_no_degrada_ni_a_otro_admin_de_su_misma_organizacion(self):
        for rol in ("EDITOR", "VIEWER"):
            self.assertEqual(code(self, 403, self.access.change_role, ADMIN_A, "l-admin2", rol, ["c1"]), "ADMIN_ROLE_PROTECTED")

        self.assertEqual(code(self, 403, self.access.revoke_organization, ADMIN_A, "l-admin2"), "ADMIN_ROLE_PROTECTED")

        for action in (self.service.deactivate, self.service.request_deletion):
            code(self, 403, action, ADMIN_A, "u-admin-a2")

        self.untouched()

    def test_tampoco_por_un_vinculo_antiguo_con_roles_mezclados(self):
        self.users.insert_assignment("l-admin2-b", "u-admin-a2", B, "EDITOR")

        for link in ("l-admin2", "l-admin2-b"):
            self.assertEqual(code(self, 403, self.access.revoke_organization, ADMIN_A if link == "l-admin2" else ADMIN_B, link),
                             "ADMIN_ROLE_PROTECTED")

        self.assertEqual(code(self, 403, self.access.change_role, ADMIN_B, "l-admin2-b", "VIEWER"), "ADMIN_ROLE_PROTECTED")

    def test_los_permisos_de_la_lista_lo_anuncian_y_super_admin_si_puede(self):
        row = {item["usuario_id"]: item for item in self.access.list_users(ADMIN_A)["data"]}["u-admin-a2"]
        self.assertEqual((row["editable"], row["revocable"], row["datos_editables"]), (False, False, True))

        self.access.change_role(SUPER, "l-admin2", "EDITOR", ["c1"])
        self.assertEqual({r["rol"] for r in self.users.uo if r["usuario_id"] == "u-admin-a2" and r["activo"]}, {"EDITOR"})


class Reactivation(Base):
    def grants(self, usuario_id="u-ana"):
        return ([(r["organizacion_id"], r["rol"], r["activo"]) for r in self.users.uo if r["usuario_id"] == usuario_id],
                [(r["organizacion_id"], r["catalogo_id"], r["activo"]) for r in self.users.uc if r["usuario_id"] == usuario_id])

    def test_reactivar_es_global_conserva_los_accesos_y_se_audita(self):
        self.users.insert_catalog_rows(["g1"], "u-ana", A, ["c1"], "sa")
        before = self.grants()
        self.service.deactivate(ADMIN_A, "u-ana")

        row = {item["usuario_id"]: item for item in self.access.list_users(ADMIN_B)["data"]}["u-ana"]
        self.assertEqual((row["puede_reactivar"], row["puede_desactivar"]), (True, False))
        self.assertEqual(self.service.reactivate(ADMIN_B, "u-ana")["organizaciones"], 2)

        self.assertTrue(self.active("u-ana"))
        self.assertEqual(self.grants(), before)
        self.assertEqual(self.audited()[-1], AuditAction.USER_REACTIVATED)
        self.assertEqual(code(self, 409, self.service.reactivate, ADMIN_A, "u-ana"), "ALREADY_ACTIVE")

    def test_la_jerarquia_tambien_rige_al_reactivar(self):
        self.users.insert_assignment("l-admin2", "u-admin-a2", A, "ADMIN")
        for uid in ("u-admin-a2", "u-only-b", "u-admin-a"):
            self.users.users[uid]["activo"] = False

        for uid in ("u-admin-a2", "u-only-b"):
            code(self, 403, self.service.reactivate, ADMIN_A, uid)

        self.assertEqual(code(self, 403, self.service.reactivate, ADMIN_A, "u-admin-a"), "SELF_ACTION")
        code(self, 403, self.service.reactivate, EDITOR, "u-ana")
        self.service.reactivate(SUPER, "u-admin-a2")
        self.assertTrue(self.active("u-admin-a2"))

    def test_con_eliminacion_pendiente_primero_la_resuelve_un_super_admin(self):
        self.service.request_deletion(ADMIN_A, "u-ana")

        for actor in (ADMIN_A, SUPER):
            self.assertEqual(code(self, 409, self.service.reactivate, actor, "u-ana"), "DELETION_PENDING")

        row = {item["usuario_id"]: item for item in self.access.list_users(SUPER)["data"]}["u-ana"]
        self.assertFalse(row["puede_reactivar"])
        code(self, 403, self.service.reject_deletion, ADMIN_A, "u-ana")
        self.service.reject_deletion(SUPER, "u-ana")
        self.service.reactivate(ADMIN_A, "u-ana")
        self.assertTrue(self.active("u-ana"))

    def test_sin_la_tabla_del_perfil_se_puede_reactivar(self):
        self.service.deactivate(ADMIN_A, "u-ana")
        self.profiles.repo.missing = True
        self.service.reactivate(ADMIN_A, "u-ana")
        self.assertTrue(self.active("u-ana"))
        self.assertEqual(self.audited()[-1], AuditAction.USER_REACTIVATED)


SECOND = {**SUPER, "usuario_id": "u-super-2", "email": "segunda@grupogranauto.mx"}
PHOTO = "Granauto/Usuarios/u-ana/" + "a" * 32 + ".png"


class Deletion(Base):
    def setUp(self):
        super().setUp()
        self.both = f"{SUPER['email']},{SECOND['email']}"
        self.settings(super_admin_emails=self.both)
        for who in (SUPER, SECOND):
            self.users.users[who["usuario_id"]] = {"usuario_id": who["usuario_id"], "email": who["email"], "nombre": who["usuario_id"], "activo": True}
        self.order_of(self.profiles, "erase_photos", "fotografias")
        self.order_of(self.users, "purge_assignments", "accesos")

    def order_of(self, target, name, label):
        real = getattr(target, name)

        def wrapped(*args):
            self.order.append(label)

            return real(*args)

        setattr(target, name, wrapped)

    def requested(self, by=SUPER):
        self.service.request_deletion(by, "u-ana")
        self.profiles.repo.rows["u-ana"]["foto"] = PHOTO
        self.profiles.storage.files[PHOTO] = b"x"
        self.events.reset_mock()

    def failures(self):
        return [(c.kwargs["outcome"], c.kwargs["metadata"]["etapa"], c.kwargs["metadata"]["tipo_error"])
                for c in self.events.call_args_list if c.args[1] is AuditAction.USER_DELETION_FAILED]

    def stage(self):
        return self.profiles.repo.rows.get("u-ana", {}).get("borrado_etapa")

    def approve_ok(self):
        self.service.approve_deletion(SECOND, "u-ana")
        self.assertNotIn("u-ana", self.users.users)
        self.assertEqual(self.profiles.storage.files, {})
        self.assertIs(self.audited()[-1], AuditAction.USER_DELETED)

    def test_solicitar_desactiva_y_solo_un_super_admin_aprueba(self):
        self.service.request_deletion(ADMIN_A, "u-ana")

        row = {item["usuario_id"]: item for item in self.access.list_users(SUPER)["data"]}["u-ana"]
        self.assertEqual((row["eliminacion_pendiente"], row["puede_eliminar"], row["puede_desactivar"]), (True, False, False))
        self.assertFalse(self.active("u-ana"))
        self.assertEqual(self.service.list_requests()["total"], 1)
        self.assertEqual(code(self, 409, self.service.request_deletion, SUPER, "u-ana"), "DELETION_ALREADY_PENDING")

        for action in (self.service.approve_deletion, self.service.reject_deletion):
            self.assertEqual(code(self, 403, action, ADMIN_A, "u-ana"), "SUPER_ADMIN_REQUIRED")

    def test_identidad_antes_que_fotografias_y_el_resto_en_orden(self):
        self.requested()
        self.approve_ok()
        self.assertEqual(self.order, ["identidad", "fotografias", "accesos", "preferencias", "usuario"])
        self.assertEqual([row for row in self.users.uo if row["usuario_id"] == "u-ana"], [])

    def test_quien_solicita_no_aprueba_aunque_el_interruptor_de_catalogos_este_apagado(self):
        for flag in (False, True):
            self.settings(super_admin_emails=self.both, four_eyes_delete_approval_enabled=flag)
            if not self.profiles.repo.rows.get("u-ana", {}).get("borrado_solicitado_por"):
                self.requested()
            self.assertEqual(code(self, 403, self.service.approve_deletion, SUPER, "u-ana"), "SELF_APPROVAL")

        self.assertEqual(self.failures()[0], (Outcome.REJECTED, "autorizacion", "SELF_APPROVAL"))
        self.assertEqual((self.order, self.profiles.storage.files), ([], {PHOTO: b"x"}))

    def test_con_un_solo_super_admin_no_hay_excepcion(self):
        self.settings(super_admin_emails=SUPER["email"])
        self.requested()
        self.assertEqual(code(self, 403, self.service.approve_deletion, SUPER, "u-ana"), "SELF_APPROVAL")
        self.assertIn("u-ana", self.users.users)

    def test_quien_aprueba_debe_conservar_sus_permisos(self):
        self.requested()

        # La identidad de la peticion aun dice SUPER_ADMIN; la cuenta o la lista ya no.
        self.users.users["u-super-2"]["activo"] = False
        self.assertEqual(code(self, 403, self.service.approve_deletion, SECOND, "u-ana"), "SUPER_ADMIN_REQUIRED")
        self.users.users["u-super-2"]["activo"] = True
        self.settings(super_admin_emails=SUPER["email"])
        self.assertEqual(code(self, 403, self.service.approve_deletion, SECOND, "u-ana"), "SUPER_ADMIN_REQUIRED")
        self.assertEqual(self.order, [])

    def test_permiso_revocado_entre_la_aprobacion_y_el_borrado_de_la_identidad(self):
        self.requested()
        real = self.service.repo.set_inactive

        def revoke(usuario_id):
            real(usuario_id)
            self.users.users["u-super-2"]["activo"] = False

        self.service.repo.set_inactive = revoke
        self.assertEqual(code(self, 403, self.service.approve_deletion, SECOND, "u-ana"), "SUPER_ADMIN_REQUIRED")
        self.assertEqual((self.order, self.stage()), ([], None))
        self.assertEqual(self.failures(), [(Outcome.REJECTED, "identidad", "SUPER_ADMIN_REQUIRED")])

    def test_correo_configurado_como_super_admin(self):
        self.requested()
        self.users.users["u-ana"]["email"] = "jefa@grupogranauto.mx"
        self.settings(super_admin_emails=self.both + ",jefa@grupogranauto.mx")
        self.assertEqual(code(self, 409, self.service.approve_deletion, SECOND, "u-ana"), "SUPER_ADMIN_CONFIGURED")

    def test_un_fallo_en_cada_etapa_se_audita_y_se_reintenta(self):
        cases = (
            ("desactivar", lambda: self.service.repo, "set_inactive", False),
            ("fotografias", lambda: self.profiles, "erase_photos", True),
            ("accesos", lambda: self.users, "purge_assignments", True),
            ("preferencias", lambda: self.service.repo, "purge_preferences", True),
            ("datos", lambda: self.service.repo, "delete_identity_rows", True),
        )

        for stage, target, name, started in cases:
            with self.subTest(stage):
                self.setUp()
                self.requested()

                with mock.patch.object(target(), name, side_effect=RuntimeError("secreto de proveedor")):
                    with self.assertRaises(RuntimeError):
                        self.service.approve_deletion(SECOND, "u-ana")

                self.assertFalse(self.active("u-ana"))
                self.assertEqual(self.service.list_requests()["total"], 1)
                self.assertEqual(self.failures(), [(Outcome.FAILURE, stage, "RuntimeError")])
                self.assertNotIn("secreto", str(self.events.call_args_list))

                if started:
                    self.assertEqual(code(self, 409, self.service.reject_deletion, SECOND, "u-ana"), "DELETION_IN_PROGRESS")

                self.approve_ok()

    def test_si_no_se_pudo_consultar_la_cuenta_aun_se_puede_rechazar(self):
        self.requested()
        self.identities.delete_account.side_effect = HTTPException(status_code=503, detail="sin permiso")
        code(self, 503, self.service.approve_deletion, SECOND, "u-ana")
        self.assertEqual((self.stage(), self.order), (None, []))
        self.assertEqual(self.failures(), [(Outcome.FAILURE, "identidad", "HTTP_503")])
        self.service.reject_deletion(SECOND, "u-ana")
        self.assertEqual(self.service.list_requests()["total"], 0)

    def test_fallo_al_borrar_la_identidad_ya_no_se_puede_rechazar(self):
        self.requested()

        def partial(email, before_delete=None, uids=()):
            before_delete([email])
            raise HTTPException(status_code=503, detail="fallo al borrar")

        self.identities.delete_account.side_effect = partial
        code(self, 503, self.service.approve_deletion, SECOND, "u-ana")
        self.assertEqual(self.stage(), "identidad")
        self.assertEqual(self.profiles.storage.files, {PHOTO: b"x"})
        self.assertEqual(code(self, 409, self.service.reject_deletion, SECOND, "u-ana"), "DELETION_IN_PROGRESS")
        self.identities.delete_account.side_effect = self.delete_account
        self.approve_ok()

    def test_la_identidad_se_busca_por_correo_y_por_los_identificadores_anotados(self):
        self.requested()
        self.assertEqual(self.profiles.repo.rows["u-ana"]["borrado_uid"], "uid-ana")
        self.profiles.repo.rows["u-ana"]["cambio_correo_uid"] = "uid-previo"
        self.approve_ok()
        self.assertEqual(self.searched[1], ["uid-ana", "uid-previo"])

    def test_sin_poder_consultar_al_solicitar_la_solicitud_sigue(self):
        self.identities.account_ids.side_effect = HTTPException(status_code=503, detail="x")
        self.requested()
        self.assertEqual(self.service.list_requests()["total"], 1)
        self.approve_ok()
        self.assertEqual(self.searched[1], [])

    def test_una_cuenta_con_el_correo_de_otra_persona_no_se_borra(self):
        self.requested()
        self.account_emails = [self.users.users["u-super-2"]["email"]]
        self.assertEqual(code(self, 409, self.service.approve_deletion, SECOND, "u-ana"), "IDENTITY_CONFLICT")
        self.assertEqual((self.stage(), self.order, self.profiles.storage.files), (None, [], {PHOTO: b"x"}))
        self.assertEqual(self.failures(), [(Outcome.REJECTED, "identidad", "IDENTITY_CONFLICT")])
        self.service.reject_deletion(SECOND, "u-ana")
        self.assertIsNone(self.profiles.repo.rows["u-ana"]["borrado_uid"])

    def test_la_segunda_aprobacion_de_algo_ya_eliminado_no_repite_nada(self):
        self.requested()
        self.approve_ok()
        done = list(self.order)
        self.assertEqual(code(self, 404, self.service.approve_deletion, SECOND, "u-ana"), "DELETION_NOT_PENDING")
        self.assertEqual(self.order, done)

    def test_rechazar_conserva_a_la_persona_desactivada(self):
        self.service.request_deletion(SUPER, "u-ana")
        self.service.reject_deletion(SUPER, "u-ana")
        self.assertFalse(self.active("u-ana"))
        self.assertEqual(self.service.list_requests()["total"], 0)
        self.assertEqual(code(self, 404, self.service.approve_deletion, SECOND, "u-ana"), "DELETION_NOT_PENDING")

    def test_sin_la_tabla_del_perfil_no_se_toca_nada(self):
        self.profiles.repo.missing = True
        self.assertEqual(code(self, 503, self.service.request_deletion, SUPER, "u-ana"), "PROFILE_UNAVAILABLE")
        self.assertTrue(self.active("u-ana"))


class Gateway(unittest.TestCase):
    """`before_delete`: despues de saber que cuentas hay y antes de borrar la primera."""

    def run_delete(self, *responses):
        calls = []
        gateway = IdentityGateway()
        gateway._service_token = lambda: "t"
        answers = iter(responses)

        def post(url, **kwargs):
            calls.append(url.rsplit(":", 1)[1])
            status, body = next(answers)

            return mock.Mock(status_code=status, json=lambda: body)

        gateway._post = post

        try:
            gateway.delete_account("a@qa.invalid", before_delete=lambda emails: calls.append("marca"))
        except HTTPException:
            calls.append("503")

        return calls

    def test_orden_y_casos(self):
        found = (200, {"users": [{"localId": "1"}]})
        self.assertEqual(self.run_delete(found, (200, {})), ["lookup", "marca", "delete"])
        self.assertEqual(self.run_delete(found, (500, {})), ["lookup", "marca", "delete", "503"])
        self.assertEqual(self.run_delete((200, {})), ["lookup", "marca"])
        self.assertEqual(self.run_delete((403, {})), ["lookup", "503"])

    def test_cuentas_por_correo_y_por_identificador_sin_repetir(self):
        one, two = {"localId": "1"}, {"localId": "2", "email": "Nuevo@QA.invalid"}
        calls, seen = [], []
        gateway = IdentityGateway()
        gateway._service_token = lambda: "t"
        answers = iter([(200, {"users": [one]}), (200, {"users": [one, two]}), (200, {}), (200, {})])

        def post(url, **kwargs):
            calls.append((url.rsplit(":", 1)[1], kwargs["json"]))
            status, body = next(answers)

            return mock.Mock(status_code=status, json=lambda: body)

        gateway._post = post
        gateway.delete_account("a@qa.invalid", before_delete=seen.extend, uids=["1", "2"])
        self.assertEqual(seen, ["", "nuevo@qa.invalid"])
        self.assertEqual(calls, [("lookup", {"email": ["a@qa.invalid"]}), ("lookup", {"localId": ["1", "2"]}),
                                 ("delete", {"localId": "1"}), ("delete", {"localId": "2"})])


class Sessions(PlatformFlow):
    """Una sesion ya iniciada (identidad en cache) queda bloqueada en la siguiente peticion."""

    def test_reactivar_recupera_el_acceso_en_la_siguiente_peticion(self):
        self.service.grant_organization({**SUPER, "usuario_id": "sa"}, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        lifecycle = UserLifecycleService(mock.Mock(set_inactive=lambda uid: self.repo.users[uid].update(activo=False),
                                                   set_active=lambda uid: self.repo.users[uid].update(activo=True)), self.service)

        with mock.patch.object(audit_service, "event"), mock.patch.object(self.service.profiles.repo, "get", return_value={}):
            lifecycle.deactivate(SUPER, "u-ana")
            self.denegado()
            lifecycle.reactivate(SUPER, "u-ana")

        self.assertTrue(self.entra())
        self.assertEqual(self.resolve(self.token)["catalog_grants"], [{"organizacion_id": A, "catalogo_id": "c1"}])

    def test_la_sesion_previa_queda_bloqueada_al_desactivar(self):
        self.service.grant_organization({**SUPER, "usuario_id": "sa"}, usuario_id="u-ana", organizacion_id=A, rol="VIEWER", catalogo_ids=["c1"])
        self.assertTrue(self.entra())
        lifecycle = UserLifecycleService(mock.Mock(set_inactive=lambda uid: self.repo.users[uid].update(activo=False)), self.service)

        with mock.patch.object(audit_service, "event"):
            lifecycle.deactivate(SUPER, "u-ana")

        self.denegado()

    def test_una_identidad_leida_antes_de_la_invalidacion_no_se_vuelve_a_cachear(self):
        cache = TTLCache(default_ttl=60)
        generation = cache.generation
        cache.clear()

        self.assertFalse(cache.set_if_current("k", {"a": 1}, generation, ttl=30))
        self.assertFalse(cache.get("k")[0])


# Solo se ejecutan las dos pruebas propias, no las heredadas de PlatformFlow.
for _name in [name for name in dir(PlatformFlow) if name.startswith("test_")]:
    setattr(Sessions, _name, None)


class LastView(unittest.TestCase):
    def read(self, rows):
        with mock.patch.object(saved_filters, "_run", return_value=rows):
            return saved_filters.get_last_view("o", "c", "u")

    def test_vigente_vencido_y_sin_dato(self):
        row = {"definicion": '{"search": "x", "filters": []}', "edad": 3599}

        self.assertEqual(self.read([row])["state"], "fresh")
        self.assertEqual(self.read([{**row, "edad": 3601}])["state"], "expired")
        self.assertIsNone(self.read([{**row, "edad": 3601}])["definition"])
        self.assertEqual(self.read([])["state"], "none")

    def test_sin_la_tabla_se_anuncia_no_disponible(self):
        with mock.patch.object(saved_filters.bigquery_service.client, "query", side_effect=NotFound("usuario_vista"), create=True):
            self.assertFalse(saved_filters.get_last_view("o", "c", "u")["available"])

    def test_la_consulta_es_solo_de_la_propia_persona_organizacion_y_catalogo(self):
        with mock.patch.object(saved_filters, "_run", return_value=[]) as run:
            saved_filters.get_last_view("o", "c", "u")

        sql, params = run.call_args.args
        self.assertEqual(params, {"usuario_id": "u", "organizacion_id": "o", "catalogo_id": "c"})
        self.assertIn("usuario_id = @usuario_id AND organizacion_id = @organizacion_id AND catalogo_id = @catalogo_id", sql)


class QuickExport(unittest.TestCase):
    def export(self, default, **query):
        from app.routes import catalogs as routes

        catalog = {"organizacion_id": A, "conserva_bajas": False}
        service = mock.Mock()
        service.get_catalog_fields.return_value = [{"nombre_campo": "NOMBRE", "tipo": "STRING"}]
        service.export_records.return_value = [{"NOMBRE": "x"}]
        filters = mock.Mock()
        filters.list_sets.return_value = {"catalog_default": default and {"definition": default}, "sets": [{"definition": {"search": "personal"}}]}
        writer = mock.Mock()
        writer.build_xlsx.return_value = b"xlsx"

        with mock.patch.object(routes, "authorize_catalog", return_value=mock.Mock(catalog=catalog)), \
                mock.patch.object(routes, "catalog_service", service), mock.patch.object(routes, "saved_filters", filters), \
                mock.patch.object(routes, "catalog_export_service", writer), mock.patch.object(routes.catalog_vigencia, "is_historic", return_value=False), \
                mock.patch.object(routes.reference_read, "export_fields", side_effect=lambda catalog, fields: fields), \
                mock.patch.object(routes.audit_service, "event"):
            routes.export_catalog_records("c1", preset="default", current_user={"usuario_id": "u"}, **query)

        return service.export_records.call_args.kwargs

    def test_aplica_solo_el_predeterminado_del_catalogo(self):
        used = self.export({"search": "admin", "filters": [{"field": "NOMBRE", "operator": "contains", "value": "a"}, {"field": "BORRADO"}]},
                           filters='[{"field":"NOMBRE","operator":"equals","value":"mio"}]', search="mio", columns="NOMBRE")

        self.assertEqual((used["search"], [item["field"] for item in used["filters"]]), ("admin", ["NOMBRE"]))

    def test_sin_predeterminado_exporta_sin_filtros_e_ignora_los_personales(self):
        used = self.export(None, search="mio")

        self.assertEqual((used["search"], used["filters"]), ("", []))


if __name__ == "__main__":
    unittest.main()

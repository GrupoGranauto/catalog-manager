"""Alta de usuarios pendientes desde Accesos (POST /access/users y la ruta legacy de roles): dos administradores que agregan el mismo correo a la vez no crean dos filas.
Usa la misma alta atomica que el SUPER_ADMIN (BEGIN TRANSACTION; DELETE ... WHERE FALSE; MERGE; COMMIT) y el mismo modelo de bloqueo de tabla de
test_super_admin_autoprovision.py (UsuariosClient). No prueba a BigQuery: modela su contrato de bloqueo y comprueba que el codigo lo respeta y se recupera sin reescribir.

    python -m unittest tests.test_pending_user_concurrency -v
"""

import threading
import unittest
from unittest import mock

from test_super_admin_autoprovision import CONFLICT, EMAIL, REAL_SLEEP, Base, UsuariosClient, row

from fastapi import HTTPException

from app.services import access_service as access_mod
from app.services import auth_service as mod
from app.services.access_service import AccessService
from app.services.audit_service import AuditAction
from app.services.auth_service import auth_service

ADMIN = {"usuario_id": "admin", "email": "admin@grupo.mx", "is_super_admin": True, "roles": []}


class FindRepo:
    """Repositorio minimo de Accesos: la busqueda por correo es la REAL (auth_service.find_user_by_email) sobre el cliente en memoria."""

    def find_user_by_email(self, email):
        return auth_service.find_user_by_email(email)


class PendingBase(Base):
    def start(self, client, **kwargs):
        super().start(client, **kwargs)
        self.audits = []
        self.service = AccessService(FindRepo())
        for patcher in (
            mock.patch.object(AccessService, "_audit", lambda _self, actor, action, **details: self.audits.append((action, details))),
            mock.patch.object(access_mod, "is_email_domain_allowed", lambda _email: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def created_events(self):
        return [a for a, _ in self.audits if a == AuditAction.USER_CREATED]


class NormalCreate(PendingBase):
    def test_creacion_normal_de_usuario_pendiente(self):
        self.start(UsuariosClient())

        result = self.service.create_user(ADMIN, "nueva@grupo.mx")

        self.assertTrue(result["created"])
        self.assertEqual(self.client.count("nueva@grupo.mx"), 1)
        self.assertEqual(self.client.users[0]["nombre"], "nueva@grupo.mx", "el nombre es el correo hasta el primer inicio de sesion")
        self.assertEqual(result["usuario_id"], self.client.users[0]["usuario_id"])
        self.assertEqual(set(result), {"usuario_id", "email", "created", "domain_allowed"})
        self.assertEqual(len(self.created_events()), 1)
        self.assertEqual(self.sleeps, [])

    def test_el_alta_es_la_transaccion_con_bloqueo(self):
        self.start(UsuariosClient())

        auth_service.create_pending_user("nueva@grupo.mx")

        script = " ".join(self.client.scripts[0].split())
        positions = [script.index(f) for f in ("BEGIN TRANSACTION;", "DELETE FROM", "WHERE FALSE;", "MERGE", "COMMIT TRANSACTION;", "ROLLBACK TRANSACTION; RAISE;")]

        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("INSERT INTO", script.upper(), "ya no hay un INSERT suelto")

    def test_correo_con_espacios_y_mayusculas_es_una_sola_identidad(self):
        self.start(UsuariosClient())

        first = self.service.create_user(ADMIN, "  Nueva@Grupo.MX ")
        second = self.service.create_user(ADMIN, "nueva@grupo.mx")
        third = auth_service.create_pending_user("NUEVA@grupo.mx  ")

        self.assertEqual((first["created"], second["created"], third["created"]), (True, False, False))
        self.assertEqual(self.client.count("nueva@grupo.mx"), 1)
        self.assertEqual(self.client.users[0]["email"], "nueva@grupo.mx", "se guarda normalizado")
        self.assertEqual({first["usuario_id"], second["usuario_id"], third["usuario_id"]}, {self.client.users[0]["usuario_id"]})

    def test_fila_existente_guardada_con_espacios_o_mayusculas_no_se_duplica(self):
        self.start(UsuariosClient([row("u1", email="  Nueva@GRUPO.mx ")]))

        self.assertFalse(self.service.create_user(ADMIN, "nueva@grupo.mx")["created"])
        self.assertFalse(auth_service.create_pending_user("nueva@grupo.mx")["created"])
        self.assertEqual(len(self.client.users), 1)


class ExistingUser(PendingBase):
    def test_usuario_activo_existente_no_se_escribe_y_conserva_la_respuesta(self):
        self.start(UsuariosClient([row("u1", email="ana@grupo.mx")]))

        result = self.service.create_user(ADMIN, "ana@grupo.mx")

        self.assertEqual((result["created"], result["usuario_id"]), (False, "u1"))
        self.assertEqual(self.client.scripts, [], "ni siquiera se abre la transaccion")
        self.assertEqual(self.created_events(), [])

    def test_usuario_inactivo_existente_no_se_reactiva_ni_se_duplica(self):
        self.start(UsuariosClient([row("u1", email="ana@grupo.mx", activo=False)]))

        result = self.service.create_user(ADMIN, "ana@grupo.mx")

        self.assertEqual((result["created"], result["usuario_id"]), (False, "u1"))
        self.assertFalse(self.client.users[0]["activo"])
        self.assertEqual(self.client.scripts, [])
        self.assertEqual(self.created_events(), [])

    def test_el_alta_directa_sobre_un_usuario_existente_no_escribe_filas(self):
        self.start(UsuariosClient([row("u1", email="ana@grupo.mx", activo=False)]))

        user = auth_service.create_pending_user("ana@grupo.mx")

        self.assertEqual((user["usuario_id"], user["created"], user["activo"]), ("u1", False, False))
        self.assertEqual(len(self.client.users), 1)

    def test_duplicado_preexistente_devuelve_la_mas_antigua_y_registra_la_anomalia(self):
        self.start(UsuariosClient([row("nuevo", email="ana@grupo.mx", minutes=9), row("antiguo", email="ana@grupo.mx", minutes=1)]))

        with self.assertLogs(mod.logger, level="WARNING") as logs:
            result = self.service.create_user(ADMIN, "ana@grupo.mx")

        self.assertEqual((result["created"], result["usuario_id"]), (False, "antiguo"))
        self.assertTrue(all("ana@grupo.mx" not in line for line in logs.output))
        self.assertEqual(len(self.client.users), 2, "no se borra nada")
        self.assertEqual(self.client.scripts, [])


class Concurrency(PendingBase):
    def interleave(self, count, sleep):
        self.start(UsuariosClient(), sleep=sleep)
        gate = threading.Barrier(count, timeout=5)
        seen = set()

        def hold_first_lookup(_email, snapshot):
            if not snapshot and threading.get_ident() not in seen:
                seen.add(threading.get_ident())
                gate.wait()

        self.client.after_select = hold_first_lookup

        return self.run_threads(count, lambda n: self.service.create_user(ADMIN, "  Nuevo@Grupo.mx "))

    def test_dos_administradores_a_la_vez_find_find_lock_conflicto_commit_relectura(self):
        committed, conflicted = threading.Event(), threading.Event()
        original = None

        results, errors = None, None
        self.start(UsuariosClient(), sleep=lambda _n: committed.wait(2))
        self.client.on_conflict = conflicted.set
        self.client.before_commit = lambda: conflicted.wait(5)      # A no confirma hasta que B ha chocado
        original = self.client.run_script

        def run_script(sql, params):
            try:
                return original(sql, params)
            finally:
                if self.client.outcomes and self.client.outcomes[-1] == "committed":
                    committed.set()

        self.client.run_script = run_script
        gate = threading.Barrier(2, timeout=5)
        seen = set()

        def hold_first_lookup(_email, snapshot):
            if not snapshot and threading.get_ident() not in seen:
                seen.add(threading.get_ident())
                gate.wait()

        self.client.after_select = hold_first_lookup

        results, errors = self.run_threads(2, lambda n: self.service.create_user(ADMIN, "nuevo@grupo.mx"))

        self.assertEqual(errors, [])
        self.assertEqual(self.client.count("nuevo@grupo.mx"), 1)
        self.assertEqual(sorted(r["created"] for r in results), [False, True], "uno crea, el otro recibe «ya existia»")
        self.assertEqual({r["usuario_id"] for r in results}, {self.client.users[0]["usuario_id"]})
        self.assertEqual(sorted(self.client.outcomes), ["committed", "conflict"])
        self.assertEqual(len(self.client.scripts), 2, "el perdedor no reintenta la escritura")
        self.assertEqual(len(self.created_events()), 1, "un solo evento USER_CREATED")

    def test_ocho_administradores_a_la_vez_dejan_una_sola_fila(self):
        results, errors = self.interleave(8, sleep=lambda _n: REAL_SLEEP(0.02))

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        self.assertEqual(self.client.count("nuevo@grupo.mx"), 1)
        self.assertEqual(len({r["usuario_id"] for r in results}), 1)
        self.assertEqual([r["created"] for r in results].count(True), 1, "exactamente una respuesta «creado»")
        self.assertEqual(len(self.created_events()), 1)

    def test_ganador_lento_el_perdedor_espera_y_relee_sin_escribir(self):
        client = UsuariosClient()
        client.table_lock.acquire()      # A tiene el bloqueo y aun no confirma

        def winner_commits_after_second_wait(n):
            if n == 2:
                client.users.append(row("creado-por-A", email="nuevo@grupo.mx"))
                client.table_lock.release()

        self.start(client, sleep=winner_commits_after_second_wait)

        result = self.service.create_user(ADMIN, "nuevo@grupo.mx")

        self.assertEqual((result["created"], result["usuario_id"]), (False, "creado-por-A"))
        self.assertEqual(self.sleeps, list(mod.CONFLICT_REREAD_DELAYS[:2]))
        self.assertEqual(len(client.scripts), 1)
        self.assertEqual(client.outcomes, ["conflict"])
        self.assertEqual(client.count("nuevo@grupo.mx"), 1)
        self.assertEqual(self.created_events(), [])

    def test_ganador_que_falla_el_perdedor_no_inserta_y_responde_503(self):
        client = UsuariosClient()
        client.table_lock.acquire()      # A tiene el bloqueo y nunca confirma
        self.start(client)

        with self.assertRaises(HTTPException) as caught:
            self.service.create_user(ADMIN, "nuevo@grupo.mx")

        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(client.users, [])
        self.assertEqual(len(client.scripts), 1, "ningun segundo intento de escritura")
        self.assertEqual(self.sleeps, list(mod.CONFLICT_REREAD_DELAYS))
        self.assertEqual(self.created_events(), [])

    def test_errores_que_no_son_conflicto_se_propagan_sin_evento_de_creacion(self):
        for message in ("403 Access Denied: Permission denied", "Quota exceeded: Your project exceeded quota", "Unrecognized name: x", "Syntax error: Unexpected end of script"):
            with self.subTest(message=message):
                client = UsuariosClient()
                client.script_error = RuntimeError(message)
                self.start(client)

                with self.assertRaises(RuntimeError) as caught:
                    self.service.create_user(ADMIN, "nuevo@grupo.mx")

                self.assertIn(message, str(caught.exception))
                self.assertEqual(self.sleeps, [])
                self.assertEqual(client.users, [])
                self.assertEqual(self.created_events(), [])

    def test_un_conflicto_se_distingue_de_un_error_real(self):
        client = UsuariosClient()
        client.script_error = RuntimeError(CONFLICT)       # el propio script informa del conflicto sin que otra transaccion tenga el bloqueo
        self.start(client)

        with self.assertRaises(HTTPException) as caught:
            self.service.create_user(ADMIN, "nuevo@grupo.mx")

        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(client.users, [])


class LegacyRoute(PendingBase):
    def test_la_ruta_legacy_comparte_el_alta_y_solo_audita_al_creador(self):
        self.start(UsuariosClient())
        repo = FindRepo()
        repo.find_active_assignment = lambda usuario_id, organizacion_id: {"rol": "ADMIN", "usuario_organizacion_id": "uo1"}
        service = AccessService(repo)
        service.require_org = lambda actor, organization_id: None

        # El correo lo registra otra peticion entre la consulta de esta y su alta.
        real_find = repo.find_user_by_email
        calls = []

        def find(email):
            calls.append(email)
            result = real_find(email)

            if len(calls) == 1:
                self.client.users.append(row("de-otro", email="nuevo@grupo.mx"))

            return result

        repo.find_user_by_email = find

        with mock.patch.object(service.profiles, "available", return_value=False):
            result = service.assign_admin_by_email(ADMIN, "org1", "Nuevo@Grupo.mx", "ADMIN")

        self.assertTrue(result["rol_existente"])
        self.assertEqual(self.client.count("nuevo@grupo.mx"), 1)
        self.assertEqual(self.created_events(), [], "no se audita una creacion que hizo otra peticion")


if __name__ == "__main__":
    unittest.main()

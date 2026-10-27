"""Autoaprovisionamiento del SUPER_ADMIN: una sola fila por correo aunque lleguen peticiones concurrentes, y lectura determinista si hay duplicados historicos.

Por que NO basta un MERGE que solo inserta: BigQuery permite que dos de ellos corran a la vez sin conflicto (como dos INSERT) y ambos insertarian. La proteccion es una
transaccion `BEGIN TRANSACTION; DELETE ... WHERE FALSE; MERGE ...; COMMIT`: el DELETE no borra nada, pero dentro de una transaccion toma el bloqueo de escritura de la tabla, y
la transaccion concurrente aborta con «concurrent update against table». Estas pruebas NO prueban a BigQuery: modelan ese contrato (el bloqueo lo toma el DELETE; quien llega
con el bloqueo ocupado recibe el error de conflicto; un MERGE sin transaccion NO excluye a nadie) y comprueban que el codigo lo usa y se recupera sin insertar de nuevo.

    python -m unittest tests.test_super_admin_autoprovision -v
"""

import os
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.services import auth_service as mod
    from app.services.auth_service import auth_service
    from app.utils import cache

EMAIL = "root@grupo.mx"
BASE = datetime(2026, 10, 22, tzinfo=timezone.utc)
CONFLICT = "Transaction is aborted due to concurrent update against table base-maestra-gn:catalog_manager.usuarios"
REAL_SLEEP = time.sleep


def row(usuario_id, email=EMAIL, activo=True, minutes=0, nombre="Root"):
    return {"usuario_id": usuario_id, "email": email, "nombre": nombre, "activo": activo, "fecha_creacion": BASE + timedelta(minutes=minutes)}


class Row(dict):
    def items(self):
        return super().items()


class Job:
    def __init__(self, rows=None):
        self._rows = rows or []

    def result(self):
        return self._rows


class UsuariosClient:
    """`usuarios` en memoria con el contrato de bloqueo de BigQuery.

    * SELECT: no se bloquea nunca (lee lo confirmado).
    * Script de creacion: la transaccion toma el bloqueo de la tabla (`table_lock`) al ejecutar el DELETE WHERE FALSE. Si otra lo tiene, esta aborta con CONFLICT.
      Con el bloqueo tomado ejecuta el MERGE (inserta solo si el correo no existe) y hace COMMIT, que libera el bloqueo.
    * `before_commit`: gancho que corre con el bloqueo tomado y antes del COMMIT (ganador lento). `script_error`: el script falla (ROLLBACK) con ese error.
    """

    def __init__(self, users=None):
        self.users = list(users or [])
        self.selects = 0
        self.scripts = []          # un elemento por script ejecutado
        self.outcomes = []         # "committed" | "conflict" | "error"
        self.table_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.after_select = None
        self.before_commit = None
        self.on_conflict = None
        self.script_error = None

    def query(self, sql, job_config=None):
        params = {p.name: p.value for p in job_config.query_parameters} if job_config is not None else {}
        head = sql.strip().upper()

        if head.startswith("SELECT"):
            if "USUARIO_ORGANIZACION`" in sql.upper() or "USUARIO_CATALOGO`" in sql.upper():
                return Job([])

            with self.state_lock:
                self.selects += 1
                found = sorted(
                    (u for u in self.users if u["email"].strip().lower() == params["email"]),
                    key=lambda u: (u["fecha_creacion"], u["usuario_id"]),
                )
                snapshot = [Row({k: v for k, v in u.items() if k != "fecha_creacion"}) for u in found]

            if self.after_select:
                self.after_select(params["email"], snapshot)

            return Job(snapshot[:2])

        if head.startswith("BEGIN"):
            return self.run_script(sql, params)

        raise AssertionError(f"sentencia inesperada fuera de la transaccion: {head[:40]}")

    def run_script(self, sql, params):
        with self.state_lock:
            self.scripts.append(sql)

        # DELETE ... WHERE FALSE: toma el bloqueo de escritura de la tabla o aborta si otra transaccion lo tiene.
        if not self.table_lock.acquire(blocking=False):
            with self.state_lock:
                self.outcomes.append("conflict")

            if self.on_conflict:
                self.on_conflict()

            raise RuntimeError(CONFLICT)

        try:
            if self.script_error:
                raise self.script_error  # ROLLBACK: no queda nada

            with self.state_lock:
                exists = any(u["email"].strip().lower() == params["email"] for u in self.users)

            if self.before_commit:
                self.before_commit()

            with self.state_lock:
                if not exists and not any(u["email"].strip().lower() == params["email"] for u in self.users):
                    self.users.append(row(params["usuario_id"], params["email"], minutes=len(self.users) + 1, nombre=params["nombre"]))

                self.outcomes.append("committed")
        except BaseException:
            with self.state_lock:
                self.outcomes.append("error")

            raise
        finally:
            self.table_lock.release()

        return Job()

    def count(self, email=EMAIL):
        return sum(1 for u in self.users if u["email"].strip().lower() == email)


class Base(unittest.TestCase):
    def start(self, client, super_admins=EMAIL, sleep=None):
        self.client = client
        self.sleeps = []

        def fake_sleep(seconds):
            self.sleeps.append(seconds)

            if sleep:
                sleep(len(self.sleeps))

        # Los parches se aplican UNA vez, antes de lanzar hilos: parchear dentro de cada peticion concurrente puede dejar un mock instalado para siempre.
        for patcher in (
            mock.patch.object(mod.bigquery_service, "client", client),
            mock.patch.object(mod.settings, "super_admin_emails", super_admins),
            mock.patch.object(mod.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(auth_service, "verify_token", side_effect=lambda token: {"email": EMAIL, "name": "Root", "exp": 4102444800}),
            mock.patch.object(auth_service, "validate_identity", side_effect=lambda claims: claims["email"]),
            mock.patch.object(auth_service, "check_revocation"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        cache.user_cache.clear()

    def resolve(self, email=None, token="t"):
        if email is not None:
            auth_service.verify_token.side_effect = lambda _token: {"email": email, "name": "Root", "exp": 4102444800}

        return auth_service.resolve_current_user(token)

    def run_threads(self, count, target):
        results, errors = [], []

        def request(n):
            try:
                results.append(target(n))
            except BaseException as error:  # noqa: BLE001 - se informan todas
                errors.append(error)

        threads = [threading.Thread(target=request, args=(n,)) for n in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)

        return results, errors


class ExistingUser(Base):
    def test_usuario_existente_se_devuelve_sin_escribir(self):
        self.start(UsuariosClient([row("u1")]))

        user = self.resolve()

        self.assertEqual(user["usuario_id"], "u1")
        self.assertEqual(self.client.scripts, [])

    def test_busqueda_normaliza_espacios_y_mayusculas(self):
        self.start(UsuariosClient([row("u1", email=f"  {EMAIL.upper()} ")]))

        self.assertEqual(auth_service.find_user_by_email(EMAIL)["usuario_id"], "u1")

    def test_consulta_es_determinista(self):
        sql = []
        self.start(UsuariosClient([row("u1")]))
        original = self.client.query
        self.client.query = lambda s, job_config=None: (sql.append(s), original(s, job_config=job_config))[1]

        auth_service.find_user_by_email(EMAIL)

        self.assertIn("ORDER BY fecha_creacion ASC NULLS LAST, usuario_id ASC", sql[0])
        self.assertIn("LOWER(TRIM(email))", sql[0])
        self.assertIn("LIMIT 2", sql[0])


class NewSuperAdmin(Base):
    def test_se_crea_una_sola_vez_y_se_devuelve(self):
        self.start(UsuariosClient())

        user = self.resolve()

        self.assertEqual(self.client.count(), 1)
        self.assertEqual(len(self.client.scripts), 1)
        self.assertEqual(user["usuario_id"], self.client.users[0]["usuario_id"])
        self.assertTrue(user["is_super_admin"])
        self.assertEqual(self.sleeps, [])

    def test_el_script_es_una_transaccion_con_bloqueo_antes_del_merge(self):
        self.start(UsuariosClient())

        self.resolve()

        script = " ".join(self.client.scripts[0].split())
        positions = [script.index(fragment) for fragment in (
            "BEGIN TRANSACTION;", "DELETE FROM", "WHERE FALSE;", "MERGE", "COMMIT TRANSACTION;", "EXCEPTION WHEN ERROR THEN ROLLBACK TRANSACTION; RAISE;",
        )]

        self.assertEqual(positions, sorted(positions), "BEGIN, DELETE WHERE FALSE, MERGE, COMMIT y ROLLBACK, en ese orden")
        self.assertIn("ON LOWER(TRIM(target.email)) = source.email", script)
        self.assertIn("WHEN NOT MATCHED THEN INSERT", script)
        self.assertIn("usuarios` WHERE FALSE", script, "el bloqueo se toma sobre la tabla usuarios")

    def test_el_bloqueo_no_cambia_datos_y_no_hay_insert_suelto(self):
        self.start(UsuariosClient([row("u1", email="otro@grupo.mx")]), super_admins=EMAIL)

        self.resolve()

        script = self.client.scripts[0]

        self.assertEqual(script.upper().count("DELETE FROM"), 1)
        self.assertEqual(script.upper().count("WHERE FALSE"), 1)
        self.assertNotIn("INSERT INTO", script.upper())
        self.assertEqual(self.client.count("otro@grupo.mx"), 1)

    def test_correo_no_super_admin_sigue_siendo_403_y_no_crea(self):
        self.start(UsuariosClient(), super_admins="otro@grupo.mx")

        with self.assertRaises(HTTPException) as caught:
            self.resolve()

        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(self.client.users, [])
        self.assertEqual(self.client.scripts, [])


class ConflictClassification(unittest.TestCase):
    def test_solo_el_conflicto_de_transaccion_es_recuperable(self):
        self.assertTrue(mod.is_transaction_conflict(RuntimeError(CONFLICT)))
        self.assertTrue(mod.is_transaction_conflict(RuntimeError("409 TRANSACTION IS ABORTED due to concurrent update against table x")))

        for message in ("403 Access Denied: Permission bigquery.tables.updateData denied", "Syntax error: Unexpected keyword", "Unrecognized name: foo",
                        "Quota exceeded: Your project exceeded quota for concurrent queries", "Resources exceeded", ""):
            with self.subTest(message=message):
                self.assertFalse(mod.is_transaction_conflict(RuntimeError(message)))


class Concurrency(Base):
    def test_dos_peticiones_find_find_lock_conflicto_commit_relectura(self):
        """A: find -> falta. B: find -> falta. A toma el bloqueo. B conflicto. A MERGE + COMMIT. B relee y obtiene la fila de A."""

        committed, conflicted = threading.Event(), threading.Event()
        both_missing = threading.Barrier(2, timeout=5)
        seen = set()

        def hold_first_lookup(_email, snapshot):
            me = threading.get_ident()

            if not snapshot and me not in seen:
                seen.add(me)
                both_missing.wait()

        self.start(UsuariosClient(), sleep=lambda _n: committed.wait(2))
        self.client.after_select = hold_first_lookup
        self.client.on_conflict = conflicted.set
        # El ganador no confirma hasta que el perdedor ha chocado: es el entrelazado de la carrera.
        self.client.before_commit = lambda: conflicted.wait(5)
        original = self.client.run_script

        def run_script(sql, params):
            try:
                return original(sql, params)
            finally:
                if self.client.outcomes and self.client.outcomes[-1] == "committed":
                    committed.set()

        self.client.run_script = run_script

        results, errors = self.run_threads(2, lambda n: self.resolve(token=f"token-{n}"))

        self.assertEqual(errors, [])
        self.assertEqual(self.client.count(), 1)
        self.assertEqual({r["usuario_id"] for r in results}, {self.client.users[0]["usuario_id"]})
        self.assertEqual(sorted(self.client.outcomes), ["committed", "conflict"])
        self.assertEqual(len(self.client.scripts), 2, "el perdedor no reintenta el script: solo relee")

    def test_ocho_peticiones_simultaneas_dejan_un_solo_usuario(self):
        gate = threading.Barrier(8, timeout=5)
        seen = set()

        def hold_first_lookup(_email, snapshot):
            if not snapshot and threading.get_ident() not in seen:
                seen.add(threading.get_ident())
                gate.wait()

        self.start(UsuariosClient(), sleep=lambda _n: REAL_SLEEP(0.02))
        self.client.after_select = hold_first_lookup
        self.client.before_commit = lambda: REAL_SLEEP(0.05)

        results, errors = self.run_threads(8, lambda n: self.resolve(token=f"t{n}"))

        self.assertEqual(errors, [])
        self.assertEqual(self.client.count(), 1)
        self.assertEqual(len(results), 8)
        self.assertEqual(len({r["usuario_id"] for r in results}), 1)
        self.assertEqual(self.client.outcomes.count("committed") + self.client.outcomes.count("conflict"), len(self.client.outcomes))

    def test_un_merge_sin_transaccion_no_excluiria_a_nadie(self):
        """Documenta la premisa: el fake solo excluye a traves del bloqueo de la transaccion. Sin bloqueo, dos creadores que ven «no existe» insertan los dos."""

        self.start(UsuariosClient())
        unlocked = self.client
        both_checked = threading.Barrier(2, timeout=5)
        inserted = []

        def merge_only(n):
            exists = unlocked.count() > 0   # el MERGE evalua NOT MATCHED sobre su snapshot
            both_checked.wait()

            if not exists:
                with unlocked.state_lock:
                    inserted.append(n)
                    unlocked.users.append(row(f"id-{n}", minutes=n))

        _, errors = self.run_threads(2, merge_only)

        self.assertEqual(errors, [])
        self.assertEqual(unlocked.count(), 2)


class SlowWinner(Base):
    def test_ganador_lento_el_perdedor_espera_y_relee_sin_volver_a_escribir(self):
        client = UsuariosClient()
        client.table_lock.acquire()          # A ya tiene el bloqueo y todavia no hace COMMIT

        def winner_commits_after_second_wait(n):
            if n == 2:                       # tras la segunda espera A confirma
                client.users.append(row("creado-por-A"))
                client.table_lock.release()

        self.start(client, sleep=winner_commits_after_second_wait)

        user = auth_service.create_super_admin_user(EMAIL, "Root")

        self.assertEqual(user["usuario_id"], "creado-por-A")
        self.assertEqual(self.sleeps, list(mod.CONFLICT_REREAD_DELAYS[:2]))
        self.assertEqual(client.selects, 2, "la primera relectura devolvio «falta» y la segunda la fila de A")
        self.assertEqual(len(client.scripts), 1, "B solo intento una transaccion (el conflicto) y no escribio nada")
        self.assertEqual(client.outcomes, ["conflict"])
        self.assertEqual(client.count(), 1)

    def test_las_esperas_estan_acotadas(self):
        self.assertLessEqual(len(mod.CONFLICT_REREAD_DELAYS), 6)
        self.assertLessEqual(sum(mod.CONFLICT_REREAD_DELAYS), 5)


class WinnerFails(Base):
    def test_si_el_ganador_no_crea_nada_el_perdedor_no_inserta_y_responde_503(self):
        client = UsuariosClient()
        client.table_lock.acquire()          # A tiene el bloqueo y nunca confirma (fallo)
        self.start(client)

        with self.assertRaises(HTTPException) as caught:
            self.resolve()

        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(client.users, [], "ningun duplicado ni usuario silencioso")
        self.assertEqual(len(client.scripts), 1, "ningun segundo intento de escritura")
        self.assertEqual(self.sleeps, list(mod.CONFLICT_REREAD_DELAYS))
        self.assertEqual(client.selects, 1 + len(mod.CONFLICT_REREAD_DELAYS), "1 lectura inicial + las relecturas acotadas")


class NonConcurrencyErrors(Base):
    def test_errores_que_no_son_conflicto_se_propagan_sin_relecturas(self):
        for message in ("403 Access Denied: Permission denied on table", "Syntax error: Unexpected end of script", "Unrecognized name: borrado_estado",
                        "Quota exceeded: Your project exceeded quota"):
            with self.subTest(message=message):
                client = UsuariosClient()
                client.script_error = RuntimeError(message)
                self.start(client)

                with self.assertRaises(RuntimeError) as caught:
                    self.resolve()

                self.assertIn(message, str(caught.exception))
                self.assertEqual(self.sleeps, [], "no se espera ni se relee")
                self.assertEqual(client.selects, 1, "solo la lectura inicial")
                self.assertEqual(client.users, [])
                cache.user_cache.clear()

    def test_un_error_real_no_se_toma_por_otro_proceso_aunque_la_fila_exista(self):
        client = UsuariosClient([row("u1", email="x@grupo.mx")])
        client.script_error = RuntimeError("403 Access Denied")
        self.start(client)

        with self.assertRaises(RuntimeError):
            auth_service.create_super_admin_user(EMAIL, "Root")

        self.assertEqual(client.count(), 0)


class PreexistingDuplicates(Base):
    def test_gana_siempre_la_fila_mas_antigua_y_se_registra_la_anomalia(self):
        self.start(UsuariosClient([row("b-nuevo", minutes=5), row("a-antiguo", minutes=0)]))

        with self.assertLogs(mod.logger, level="WARNING") as logs:
            first = auth_service.find_user_by_email(EMAIL)
            second = auth_service.find_user_by_email(EMAIL)

        self.assertEqual(first["usuario_id"], "a-antiguo")
        self.assertEqual(second["usuario_id"], "a-antiguo")
        self.assertTrue(all(EMAIL not in line for line in logs.output))
        self.assertEqual(len(self.client.users), 2)  # no se borra nada

    def test_empate_de_fecha_se_resuelve_por_usuario_id(self):
        self.start(UsuariosClient([row("z", minutes=0), row("m", minutes=0)]))

        with self.assertLogs(mod.logger, level="WARNING"):
            self.assertEqual(auth_service.find_user_by_email(EMAIL)["usuario_id"], "m")

    def test_sin_duplicados_no_hay_anomalia(self):
        self.start(UsuariosClient([row("u1")]))

        with self.assertNoLogs(mod.logger, level="WARNING"):
            auth_service.find_user_by_email(EMAIL)


class InactiveUser(Base):
    def test_cuenta_inactiva_sigue_rechazada_y_no_se_reactiva_ni_duplica(self):
        self.start(UsuariosClient([row("u1", activo=False)]))

        with self.assertRaises(HTTPException) as caught:
            self.resolve()

        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(self.client.count(), 1)
        self.assertEqual(self.client.scripts, [])

    def test_fila_creada_por_otro_y_desactivada_sigue_rechazada(self):
        client = UsuariosClient()
        client.table_lock.acquire()

        def other_creates_inactive(n):
            if n == 1:
                client.users.append(row("creado-por-A", activo=False))
                client.table_lock.release()

        self.start(client, sleep=other_creates_inactive)

        with self.assertRaises(HTTPException) as caught:
            self.resolve()

        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()

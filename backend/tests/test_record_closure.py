"""PHASE-4A / E2-5: cierre seguro de altas idempotentes. App ASGI y rutas reales, cliente gobernado real y BigQuery SIMULADO (idempotency_world). Sin red ni credenciales.

La simulacion toma como cierta la regla documentada de jobs.insert: un `job_id` ya usado se rechaza (409 duplicate). Contra BigQuery real: pendiente de validacion DEV.

    python -m unittest discover -s tests -p "test_record_closure.py" -v
"""

import random
import threading
import unittest
from unittest import mock

import idempotency_world as world
import test_record_idempotency as base
from test_record_idempotency import Base, new_key

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import ServiceUnavailable

    from app.config import settings
    from app.services import record_idempotency as idem
    from app.services.audit_service import AuditAction, audit_service
    from app.services.bigquery_service import bigquery_service
    from app.utils import rate_limit as rl

A, B = {"NOMBRE": "A"}, {"NOMBRE": "B"}
DAY = 24 * 60 * 60


class Closure(Base):
    def close(self, key, catalog="c1"):
        rl.rate_limiter.reset()

        return self.send("POST", f"/catalogs/{catalog}/record-operations/{key}/close")

    def op(self, key, user="u-editor", catalog="c1"):
        return idem.Operation(catalog, user if user != "u-editor" else self.actor["usuario_id"], key)

    def job(self, key, attempt=1):
        return self.bq.jobs.get(("US", self.op(key).job_id(attempt)))

    def code(self, response):
        status, body, _ = response

        return status, body.get("detail", {}).get("code") if isinstance(body.get("detail"), dict) else body.get("operation", {}).get("state")

    def assert_closed_forever(self, key):
        """`closed` es definitivo: ni envios posteriores (mismo u otro contenido), ni reenvios, ni reinicios escriben."""

        rows = len(self.bq.rows)

        for body in (A, B, A):
            self.assertIn(self.code(self.post(key, body))[0], (422, 503))

        self.restart()
        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(self.status_of(key)[1]["operation"]["state"], "closed")
        self.assertEqual(len(self.bq.rows), rows)

    def restart(self):
        """Como un reinicio del proceso: no queda nada en memoria."""

        idem._dataset_locations.clear()
        idem._verified_identity.clear()
        idem._mismatched_identity.clear()
        base.audit_module._control_locations.clear()

    def once(self, calls):
        """Ejecuta el primer gancho que coincida UNA vez, justo antes de un jobs.insert (fuerza el orden de la carrera)."""

        pending = list(calls)

        def hook(kind, job_id):
            for index, (wanted, suffix, action) in enumerate(pending):
                if kind == wanted and job_id.endswith(suffix):
                    pending.pop(index)
                    action()
                    return

        self.bq.before_submit = hook


# ---------------------------------------------------------------------------
# 1) Carreras entre sello y escritor, en ambos ordenes
# ---------------------------------------------------------------------------
class Races(Closure):
    def test_cierre_primero_la_peticion_demorada_no_escribe(self):
        key = new_key()

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
        self.assertEqual((self.bq.rows, self.bq.writers()), ([], {}))
        self.assert_closed_forever(key)

    def test_el_sello_usa_el_mismo_id_region_y_proyecto_que_el_escritor_y_solo_escribe_su_evento(self):
        key = new_key()
        self.close(key)
        (seal,) = self.bq.seals()

        self.assertEqual((seal["job_id"], seal["location"], seal["project"]), (self.op(key).job_id(1), "US", settings.google_cloud_project))
        self.assertIsNone(seal["job_retry"])
        self.assertTrue(seal["sql"].startswith(f"INSERT INTO `{idem.audit_table()}` ("), seal["sql"])
        self.assertEqual(seal["sql"].count("`"), 2)                                    # ninguna otra tabla
        (event,) = self.bq.audit_rows
        self.assertEqual((event["auditoria_id"], event["accion"], event["resultado"], event["usuario_id"], event["registro_id"], event["catalogo_id"]),
                         (self.op(key).seal_event_id, "RECORD_OPERATION_CLOSED", "SUCCESS", "u-editor", self.op(key).registro_id, "c1"))
        self.assertEqual((self.bq.rows, len(self.audit_jobs_of("audit"))), ([], 0))     # ningun otro job escribe el cierre
        self.assertEqual({k: seal["config"].labels[k] for k in ("cm_seal", "cm_fp", "operation", "catalog")}, {"cm_seal": "1", "cm_fp": "sealed", "operation": "record-op-seal", "catalog": "c1"})
        self.assertEqual(seal["config"].maximum_bytes_billed, idem.SEAL_MAX_BYTES)

    def test_el_escritor_gana_justo_antes_del_sello_y_el_cierre_responde_exito(self):
        key = new_key()
        self.once([("seal", "_a1", lambda: self.post(key, A))])

        status, body, _ = self.close(key)

        self.assertEqual((status, body["operation"]["state"], body["registro_id"]), (200, "succeeded", self.op(key).registro_id))
        self.assertEqual((len(self.bq.rows), self.bq.sealed_ids()), (1, []))

    def test_el_cierre_gana_justo_antes_del_escritor(self):
        key = new_key()
        closes = []
        self.once([("insert", "_a1", lambda: closes.append(self.close(key)))])

        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
        self.assertEqual(self.code(closes[0]), (200, "closed"))
        self.assertEqual(self.bq.rows, [])

    def test_escritor_en_curso_no_se_salta_ni_se_cancela(self):
        key = new_key()
        self.bq.plan = ["running"]
        self.post(key, A)

        for _ in range(3):
            status, body, headers = self.close(key)
            self.assertEqual((status, body["operation"]["state"], headers.get("retry-after")), (202, "in_progress", "3"))

        self.assertEqual((self.bq.sealed_ids(), len(self.bq.writers())), ([], 1))
        self.job(key).finish()
        self.assertEqual(self.code(self.close(key)), (200, "succeeded"))
        self.assertEqual((len(self.bq.rows), self.bq.sealed_ids()), (1, []))

    def test_escritor_que_avanza_a_a2_contra_el_sello_de_a2_en_ambos_ordenes(self):
        for first in ("escritor", "sello"):
            with self.subTest(first):
                self.bq.jobs.clear()
                self.bq.rows.clear()
                key = new_key()
                self.bq.plan = ["fail:invalidQuery"]
                self.post(key, A)
                seen = []

                if first == "escritor":
                    self.once([("seal", "_a2", lambda: seen.append(self.post(key, A)))])
                    self.assertEqual(self.code(self.close(key)), (200, "succeeded"))
                    self.assertEqual((seen[0][0], len(self.bq.rows), self.bq.sealed_ids()), (200, 1, []))
                else:
                    self.once([("insert", "_a2", lambda: seen.append(self.close(key)))])
                    self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
                    self.assertEqual((self.code(seen[0]), self.bq.rows), ((200, "closed"), []))
                    self.assert_closed_forever(key)

    def test_dos_cierres_a_la_vez_dejan_un_solo_sello_y_ambos_responden_cerrado(self):
        key = new_key()
        other = []
        self.once([("seal", "_a1", lambda: other.append(self.close(key)))])

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(self.code(other[0]), (200, "closed"))
        self.assertEqual(len(self.bq.sealed_ids()), 1)
        self.assertEqual(len(self.audit(AuditAction.RECORD_OPERATION_CLOSED)), 1)

    def test_con_hilos_closed_nunca_convive_con_una_fila_ni_hay_duplicados(self):
        outcomes = set()
        rng = random.Random(20261130)

        for round_ in range(60):
            self.bq.jobs.clear()
            self.bq.rows.clear()
            self.bq.audit_rows.clear()
            self.bq.plan = [rng.choice(["ok", "ok", "fail:invalidQuery"]) for _ in range(2)]
            key = new_key()
            calls = [lambda: self.raw_post(key, A), lambda: self.raw_post(key, A), lambda: self.raw_close(key), lambda: self.raw_close(key)]
            rng.shuffle(calls)
            results = self.threads(calls)
            closed = any(body.get("operation", {}).get("state") == "closed" for _, body in results if isinstance(body, dict))

            self.assertLessEqual(len(self.bq.rows), 1, round_)

            if closed:
                self.assertEqual(self.bq.rows, [], f"ronda {round_}: closed con fila")
                self.assertFalse(any(status == 200 and "registro_id" in body for status, body in results), round_)

            # Despues de la carrera, todo lo demorado que llegue no cambia lo que `closed` prometio.
            rows = len(self.bq.rows)
            self.close(key)
            self.post(key, A)

            if closed:
                self.assertEqual(len(self.bq.rows), rows, round_)

            self.assertLessEqual(len(self.bq.rows), 1, round_)
            self.assertLessEqual(len(self.audit_rows_of(AuditAction.CREATE_RECORD)), 1, round_)
            outcomes.add("closed" if closed else "written")

        self.assertEqual(outcomes, {"closed", "written"})                # la prueba ejercito ambos desenlaces

    def audit_jobs_of(self, kind):
        return [job_id for (_, job_id), job in self.bq.jobs.items() if job.kind == kind]

    def audit_rows_of(self, action):
        return [row for row in self.bq.audit_rows if row["accion"] == action.value]

    def raw_post(self, key, body):
        import asyncio
        import json

        status, _, raw = asyncio.run(base.arequest("POST", "/catalogs/c1/records", headers=[("content-type", "application/json"), ("idempotency-key", key)], body=json.dumps(body).encode()))

        return status, json.loads(raw)

    def raw_close(self, key):
        import asyncio
        import json

        status, _, raw = asyncio.run(base.arequest("POST", f"/catalogs/c1/record-operations/{key}/close", headers=[("content-type", "application/json")], body=b""))

        return status, json.loads(raw)

    def threads(self, calls):
        results, errors = [None] * len(calls), []
        barrier = threading.Barrier(len(calls))

        def run(index, call):
            try:
                barrier.wait(timeout=20)
                results[index] = call()
            except Exception as error:  # noqa: BLE001
                errors.append(repr(error))

        rl.rate_limiter.reset()
        workers = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        [w.start() for w in workers]
        [w.join(timeout=60) for w in workers]
        self.assertEqual(errors, [])

        return results


# ---------------------------------------------------------------------------
# 2) Fallos ambiguos del sello, de la lectura y de escritores terminados
# ---------------------------------------------------------------------------
class AmbiguousFailures(Closure):
    def test_respuesta_del_sello_perdida_se_resuelve_releyendo(self):
        key = new_key()
        self.bq.seal_plan = ["lost_response"]

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assert_closed_forever(key)

    def test_sello_que_nunca_llego_es_503_y_repetir_es_seguro(self):
        key = new_key()
        self.bq.seal_plan = ["not_created"]

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.bq.jobs, {})
        self.assertEqual(self.code(self.close(key)), (200, "closed"))

    def closed_events(self):
        return [row for row in self.bq.audit_rows if row["accion"] == AuditAction.RECORD_OPERATION_CLOSED.value]

    def test_un_sello_con_fallo_confirmado_no_cierra_nada(self):
        key = new_key()
        self.bq.seal_plan = ["fail:invalidQuery"]

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual((self.closed_events(), len(self.bq.seals())), ([], 1))         # un solo sello por cierre
        self.assertEqual(self.status_of(key)[1]["operation"]["state"], "not_found")     # nunca "closed"
        self.assertEqual(self.post(key, A)[0], 200)                                     # la misma clave aun puede escribir (una vez)
        self.assertEqual(self.code(self.close(key)), (200, "succeeded"))
        self.assertEqual((len(self.bq.rows), self.closed_events()), (1, []))

    def test_un_sello_ambiguo_sin_su_evento_no_cierra_y_el_siguiente_cierre_si(self):
        key = new_key()
        self.bq.seal_plan = ["fail:internalError"]

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.status_of(key)[0], 503)
        self.assertEqual((self.bq.rows, self.closed_events()), ([], []))
        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(len(self.closed_events()), 1)
        self.assert_closed_forever(key)
        self.assertEqual(len(self.closed_events()), 1)

    def test_un_sello_en_curso_es_in_progress_y_no_se_declara_cerrado(self):
        key = new_key()
        self.bq.seal_plan = ["running"]

        self.assertEqual(self.code(self.close(key)), (202, "in_progress"))
        self.assertEqual(self.post(key, A)[0], 202)
        self.assertEqual(self.status_of(key)[1]["operation"]["state"], "in_progress")

        with mock.patch.object(settings, "idempotent_create", "drain"):
            self.assertEqual(self.post(key, A)[0], 202)

        self.assertEqual((self.bq.rows, self.closed_events(), len(self.bq.seals())), ([], [], 1))
        self.job(key).finish()
        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(len(self.closed_events()), 1)

    def test_un_sello_cancelado_que_si_escribio_su_evento_cierra_sin_repetirlo(self):
        key = new_key()
        self.bq.seal_plan = ["stopped_committed"]

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual((len(self.closed_events()), len(self.bq.seals()), self.bq.rows), (1, 1, []))

    def test_auditoria_caida_no_cierra_ni_al_agotar_los_intentos(self):
        key = new_key()
        self.bq.seal_plan = ["fail:invalidQuery"] * 5
        self.bq.audit_plan = ["fail:invalidQuery"] * 2

        for _ in range(5):
            self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))

        self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))     # no "intentos agotados": no autoriza otra clave
        self.assertEqual(self.status_of(key)[1]["operation"]["state"], "failed")

        with self.assertLogs("app.services.audit_service", "ERROR"):
            for _ in range(2):
                self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))

        self.assertEqual((self.closed_events(), self.bq.rows), ([], []))
        self.assertEqual(self.code(self.close(key)), (200, "closed"))                          # la auditoria volvio: ahora el evento consta
        self.assertEqual((len(self.closed_events()), len(self.bq.seals()), self.bq.rows), (1, 5, []))

    def test_auditoria_en_otra_region_no_sella(self):
        self.bq.dataset_locations[f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"] = "EU"

        self.assertEqual(self.code(self.close(new_key())), (503, "IDEMPOTENCY_REGION_MISMATCH"))
        self.assertEqual((self.bq.queries, self.bq.jobs, self.bq.session_user_calls), ([], {}, 0))

    def test_escritor_ambiguo_de_un_registro_ya_eliminado_no_se_cierra_como_no_creado(self):
        key = new_key()
        self.bq.plan = ["fail:stopped"]
        self.post(key, A)
        self.bq.audit_rows.append({"auditoria_id": "x", "catalogo_id": "c1", "registro_id": self.op(key).registro_id, "accion": "CREATE_RECORD", "resultado": "SUCCESS"})

        self.assertEqual(self.code(self.close(key)), (200, "succeeded"))               # la fila no esta, pero consta que se creo
        self.assertEqual((self.bq.sealed_ids(), self.closed_events()), ([], []))

    def test_lectura_de_jobs_caida_nunca_cierra(self):
        key = new_key()
        self.bq.get_job_errors = [ServiceUnavailable("caida")]

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.bq.seals(), [])

        self.bq.get_job_errors = [base.NotFound("a1"), ServiceUnavailable("caida")]
        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))

    def test_job_que_existe_pero_aun_no_se_lee_no_permite_cerrar_ni_saltarlo(self):
        key = new_key()
        self.bq.plan = ["running"]
        self.post(key, A)
        self.bq.get_job_errors = [base.NotFound("a1")] * 10

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual((self.bq.sealed_ids(), len(self.bq.writers())), ([], 1))

    def test_escritor_cancelado_o_ambiguo_sin_fila_se_verifica_en_la_tabla_de_su_job_y_se_cierra(self):
        for reason in ("stopped", "internalError", "backendError", "algoNuevo"):
            with self.subTest(reason):
                self.bq.row_checks.clear()
                key = new_key()
                self.bq.plan = [f"fail:{reason}"]
                self.post(key, A)
                self.catalog["tabla_bigquery"] = "otra_tabla"                 # el catalogo cambio: se mira la tabla DEL JOB

                self.assertEqual(self.code(self.close(key)), (200, "closed"))
                self.assertEqual(self.bq.row_checks, ["p.d.t"])
                self.assertIn(self.op(key).job_id(2), self.bq.sealed_ids())
                self.assertEqual(self.status_of(key)[1]["operation"]["state"], "closed")
                self.catalog["tabla_bigquery"] = "t"
                self.assert_closed_forever(key)

    def test_error_con_la_fila_presente_nunca_se_declara_cerrado(self):
        key = new_key()
        self.bq.plan = ["fail:stopped"]
        self.post(key, A)
        self.bq.rows.append(self.job(key).row)                                 # hipotesis contraria a la atomicidad

        self.assertEqual(self.code(self.close(key)), (200, "succeeded"))
        self.assertEqual(self.bq.sealed_ids(), [])

    def test_sin_poder_comprobar_la_fila_no_se_cierra(self):
        key = new_key()
        self.bq.plan = ["fail:stopped"]
        self.post(key, A)
        self.bq.row_check_error = ServiceUnavailable("caida")

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.bq.sealed_ids(), [])

    def test_terminal_sin_error_pero_sin_una_fila_o_sin_consulta_reconocible_no_se_cierra(self):
        for damage in (lambda j: setattr(j, "num_dml_affected_rows", 0), lambda j: (j.fail("stopped"), setattr(j, "query", "MERGE `p.d.t`")),
                       lambda j: (j.fail("stopped"), setattr(j, "num_dml_affected_rows", 1))):
            key = new_key()
            self.post(key, A)
            damage(self.job(key))

            self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
            self.assertNotIn(self.op(key).job_id(2), self.bq.sealed_ids())

    def test_cinco_fallos_confirmados_es_cerrado_sin_sexto_id(self):
        key = new_key()
        self.bq.plan = ["fail:invalidQuery"] * 5

        for _ in range(5):
            self.post(key, A)

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual((self.bq.seals(), self.status_of(key)[1]["operation"]["state"]), ([], "closed"))


# ---------------------------------------------------------------------------
# 3) Verificacion del ganador de cada id e identidad fija
# ---------------------------------------------------------------------------
class WinnerAndIdentity(Closure):
    def test_un_ganador_que_no_se_puede_verificar_nunca_cierra_ni_avanza(self):
        changes = {
            "otra identidad": lambda j: setattr(j, "user_email", "otra@proj-jobs.test"),
            "otro proyecto": lambda j: setattr(j, "project", "otro-proyecto"),
            "otra region": lambda j: setattr(j, "location", "EU"),
            "no es consulta": lambda j: setattr(j, "job_type", "load"),
            "no es INSERT": lambda j: setattr(j, "statement_type", "SELECT"),
            "otro catalogo": lambda j: j.labels.update(catalog="c2"),
            "sin huella": lambda j: j.labels.pop("cm_fp"),
            "otra operacion": lambda j: j.labels.update(operation="record-update"),
            "sello a medias": lambda j: j.labels.update(cm_seal="1"),
        }

        for name, change in changes.items():
            with self.subTest(name):
                key = new_key()
                self.bq.plan = ["fail:invalidQuery"]
                self.post(key, A)
                change(self.job(key))
                inserts, seals = len(self.bq.inserts()), len(self.bq.seals())

                self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
                self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
                self.assertEqual((len(self.bq.inserts()), len(self.bq.seals()), len(self.bq.writers())), (inserts + 1, seals, len(self.bq.writers())))
                self.assertIsNone(self.job(key, 2))

    def test_un_sello_ajeno_no_prueba_el_cierre(self):
        key = new_key()
        self.close(key)
        self.job(key).user_email = "otra@proj-jobs.test"

        self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.status_of(key)[0], 503)

    def test_sin_identidad_configurada_o_distinta_no_se_escribe_ni_se_cierra(self):
        for configured, actual in (("", world.IDENTITY), (world.IDENTITY, "otra@proj-jobs.test")):
            with self.subTest(configured=bool(configured)), mock.patch.object(settings, "idempotent_create_identity", configured):
                self.bq.identity = actual
                idem._verified_identity.clear()
                key = new_key()

                self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_IDENTITY_MISMATCH"))
                self.assertEqual(self.code(self.close(key)), (503, "IDEMPOTENCY_IDENTITY_MISMATCH"))
                self.assertEqual((self.bq.jobs, self.bq.rows), ({}, []))

    def test_la_identidad_se_comprueba_una_vez_por_proceso_y_su_fallo_cierra_en_seguro(self):
        for _ in range(3):
            self.post(new_key(), A)

        self.close(new_key())
        self.assertEqual(self.bq.session_user_calls, 1)

        self.restart()
        self.bq.session_error = ServiceUnavailable("caida")
        self.assertEqual(self.code(self.post(new_key(), A))[1], "IDEMPOTENCY_STATE_UNKNOWN")


# ---------------------------------------------------------------------------
# 4) Vigencia de escritura (24 h) separada de la recuperacion, y reinicios
# ---------------------------------------------------------------------------
class ExpiryAndRestart(Closure):
    def test_a_las_25_horas_no_se_escribe_pero_se_consulta_y_se_cierra(self):
        key = new_key()
        self.bq.plan = ["fail:stopped"]
        self.post(key, A)
        self.clock.now += DAY + 3600

        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_EXPIRED"))
        self.assertEqual(self.status_of(key)[0], 503)
        self.assertEqual(self.code(self.close(key)), (200, "closed"))

    def test_hasta_150_dias_se_recupera_y_despues_queda_sin_verificar(self):
        key = new_key()
        self.post(key, A)
        never = new_key()
        self.clock.now += 149 * DAY

        self.assertEqual(self.code(self.close(key)), (200, "succeeded"))
        self.assertEqual(self.code(self.close(never)), (200, "closed"))

        self.clock.now += 2 * DAY
        self.bq.jobs.clear()                                                   # como si el historial ya hubiera caducado
        jobs, calls = len(self.bq.queries), len(self.bq.get_job_calls)

        self.assertEqual(self.code(self.close(key)), (422, "IDEMPOTENCY_KEY_UNVERIFIABLE"))
        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "unverifiable"}})
        self.assertEqual((len(self.bq.queries), len(self.bq.get_job_calls)), (jobs, calls))

    def test_clave_del_futuro_se_puede_sellar_y_ya_no_valdra_cuando_llegue_su_ventana(self):
        key = new_key(offset_ms=60 * 60 * 1000)

        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_EXPIRED"))
        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.clock.now += 55 * 60
        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
        self.assertEqual(self.bq.rows, [])

    def test_una_peticion_lenta_que_cruza_la_vigencia_no_envia(self):
        key = new_key()

        def slow(*args, **kwargs):
            self.clock.now += DAY + 60

        with mock.patch.object(base.catalog_service, "assert_physical_columns", slow):
            self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_EXPIRED"))

        self.assertEqual((self.bq.inserts(), self.bq.rows), ([], []))

    def test_tras_reiniciar_el_resultado_es_el_mismo(self):
        key = new_key()
        self.close(key)
        done = new_key()
        self.post(done, A)
        self.restart()

        self.assertEqual(self.code(self.close(key)), (200, "closed"))
        self.assertEqual(self.code(self.close(done)), (200, "succeeded"))
        self.assertEqual((len(self.bq.sealed_ids()), len(self.audit(AuditAction.RECORD_OPERATION_CLOSED)), len(self.created_events())), (1, 1, 1))


# ---------------------------------------------------------------------------
# 5) Modos off / drain / on
# ---------------------------------------------------------------------------
class DrainMode(Closure):
    def mode(self, value):
        return mock.patch.object(settings, "idempotent_create", value)

    def test_drain_no_admite_envios_nuevos_ni_los_degrada_al_camino_sin_clave(self):
        key = new_key()

        with self.mode("drain"):
            self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_DRAINING"))
            self.assertEqual((self.bq.jobs, self.bq.rows, self.bq.queries), ({}, [], []))
            self.assertNotIn("capabilities", self.send("GET", "/catalogs/c1/schema")[1])

    def test_drain_responde_lo_que_existe_sin_crear_escritores(self):
        done, running, failed, closed = new_key(), new_key(), new_key(), new_key()
        self.post(done, A)
        self.bq.plan = ["running"]
        self.post(running, A)
        self.bq.plan = ["fail:invalidQuery"]
        self.post(failed, A)
        self.close(closed)
        writers = len(self.bq.writers())

        with self.mode("drain"):
            self.assertEqual(self.post(done, A)[0], 200)
            self.assertEqual(self.post(running, A)[0], 202)
            self.assertEqual(self.code(self.post(failed, A)), (503, "IDEMPOTENCY_DRAINING"))
            self.assertEqual(self.code(self.post(closed, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
            self.assertEqual(self.code(self.post(done, B)), (422, "IDEMPOTENCY_KEY_REUSED"))
            self.assertEqual(self.status_of(failed)[1]["operation"]["state"], "failed")
            self.assertEqual(self.code(self.close(failed)), (200, "closed"))

        self.assertEqual((len(self.bq.writers()), len(self.bq.rows)), (writers, 1))

    def test_drain_sin_cabecera_es_el_alta_de_siempre(self):
        with self.mode("drain"):
            self.assertEqual(self.post(None, A)[0], 200)

        self.assertEqual((len(self.bq.rows), [q["job_id"] for q in self.bq.inserts()]), (1, [None]))

    def test_off_con_identidad_consulta_y_cierra_como_drain(self):
        done, failed, pending = new_key(), new_key(), new_key()
        self.post(done, A)
        self.bq.plan = ["fail:invalidQuery"]
        self.post(failed, A)
        writers = len(self.bq.writers())

        with self.mode("off"):
            self.assertEqual(self.post(done, A)[0], 200)
            self.assertEqual(self.code(self.post(failed, A)), (503, "IDEMPOTENCY_DRAINING"))
            self.assertEqual(self.status_of(failed)[1]["operation"]["state"], "failed")
            self.assertEqual(self.code(self.close(pending)), (200, "closed"))
            self.assertEqual(self.code(self.post(pending, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))
            self.assertNotIn("capabilities", self.send("GET", "/catalogs/c1/schema")[1])

        self.assertEqual((len(self.bq.writers()), len(self.bq.rows)), (writers, 1))

    def test_una_clave_cerrada_no_se_escribe_en_ningun_modo(self):
        key = new_key()
        self.close(key)

        for value in ("on", "drain", "off", "DRENAR"):
            for identity in (world.IDENTITY, ""):
                with self.subTest(value=value, identity=bool(identity)), self.mode(value), mock.patch.dict(idem._warned, {"invalid_mode": True}), \
                        mock.patch.object(settings, "idempotent_create_identity", identity):
                    self.assertIn(self.post(key, A)[0], (422, 503))

        self.assertEqual(self.bq.rows, [])

    def test_transicion_on_drain_off_y_rollback(self):
        key = new_key()
        self.bq.plan = ["fail:invalidQuery"]
        self.post(key, A)

        with self.mode("drain"):
            self.assertEqual(self.code(self.close(key)), (200, "closed"))

        with self.mode("off"), mock.patch.object(settings, "idempotent_create_identity", ""):
            self.assertEqual((self.close(key)[0], self.status_of(key)[0]), (404, 404))
            self.assertEqual(self.code(self.post(key, A)), (503, "IDEMPOTENCY_DRAINING"))

        # Vuelta atras a on: el sello sigue vigente.
        self.assertEqual(self.code(self.post(key, A)), (422, "IDEMPOTENCY_KEY_CLOSED"))

    def test_off_y_valores_invalidos_no_exponen_el_cierre(self):
        for value in ("off", "", "DRENAR", None):
            with self.subTest(value=value), self.mode(value), mock.patch.dict(idem._warned, {"invalid_mode": True}), mock.patch.object(settings, "idempotent_create_identity", ""):
                self.assertEqual((self.close(new_key())[0], idem.honors(), idem.draining()), (404, False, False))

        self.assertEqual(self.bq.queries, [])

    def test_modos_reconocidos(self):
        for value, expected in ((" Drain ", "drain"), ("ON", "on"), ("off", "off")):
            with self.mode(value):
                self.assertEqual(idem.mode(), expected)


# ---------------------------------------------------------------------------
# 6) Permisos y aislamiento
# ---------------------------------------------------------------------------
class ClosePermissions(Closure):
    def test_sin_permiso_no_se_toca_bigquery(self):
        for name in ("VIEWER", "SIN_ROL", "ADMIN_OTRA_ORG", "ROL_DESCONOCIDO"):
            with self.subTest(name):
                self.actor = base.ACTORS[name]
                self.assertEqual(self.close(new_key())[0], 403)

        self.assertEqual((self.bq.queries, self.bq.get_job_calls, self.bq.dataset_calls), ([], [], []))

    def test_otro_usuario_no_puede_cerrar_la_operacion_ajena(self):
        owner = self.actor
        key = new_key()
        self.actor = base.OTHER_EDITOR
        self.assertEqual(self.code(self.close(key)), (200, "closed"))       # cierra SU espacio de nombres
        self.actor = owner

        self.assertEqual(self.post(key, A)[0], 200)
        self.assertEqual(len(self.bq.rows), 1)

    def test_catalogo_historico_y_region_distinta_no_sellan(self):
        self.catalog["modo_vigencia"] = "historico"
        self.assertEqual(self.close(new_key())[0], 404)
        self.catalog["modo_vigencia"] = "actual"
        self.bq.dataset_location = "EU"
        idem._dataset_locations.clear()

        self.assertEqual(self.code(self.close(new_key())), (503, "IDEMPOTENCY_REGION_MISMATCH"))
        self.assertEqual(self.bq.queries, [])

    def test_clave_invalida_y_limite_de_frecuencia_de_escritura(self):
        self.assertEqual(self.code(self.close("no-es-clave")), (400, "IDEMPOTENCY_KEY_INVALID"))
        self.assertEqual(rl.categorize("POST", "/catalogs/{catalog_id}/record-operations/{operation_key}/close"), rl.Category.WRITE)

    def test_el_log_de_acceso_no_registra_la_clave_del_cierre(self):
        key = new_key()
        record = base.logging.LogRecord("uvicorn.access", 20, __file__, 1, '%s - "%s %s HTTP/%s" %d', ("c", "POST", f"/catalogs/c1/record-operations/{key}/close", "1.1", 200), None)
        base.QueryStringRedactionFilter().filter(record)

        self.assertNotIn(key, record.getMessage())


# ---------------------------------------------------------------------------
# 7) Auditoria: exitos recuperados sin duplicados; GET no muta
# ---------------------------------------------------------------------------
class RecoveryAudit(Closure):
    def audit_jobs(self):
        return {job_id: job for (_, job_id), job in self.bq.jobs.items() if job.kind == "audit"}

    def running_then_done(self):
        key = new_key()
        self.bq.plan = ["running"]
        self.assertEqual(self.post(key, A)[0], 202)
        self.job(key).finish()

        return key

    def test_exito_confirmado_solo_por_consulta_no_audita_en_el_get_y_se_audita_al_cerrar(self):
        key = self.running_then_done()
        queries = len(self.bq.queries)

        for _ in range(3):
            self.assertEqual(self.status_of(key)[1]["operation"]["state"], "succeeded")

        self.assertEqual((self.created_events(), len(self.bq.queries), self.audit_jobs()), ([], queries, {}))      # GET: ni jobs ni auditoria

        for _ in range(3):
            self.close(key)

        self.post(key, A)
        (event,) = self.created_events()
        self.assertEqual((event[0], event[2]["record_id"], event[2]["metadata"]), ("u-editor", self.op(key).registro_id, {"idempotent_via": "close"}))

    def test_post_replays_y_cierres_dejan_un_solo_evento_y_la_misma_identidad_de_fila(self):
        key = new_key()
        self.post(key, A)
        self.post(key, A)
        self.restart()
        self.close(key)

        self.assertEqual(len(self.created_events()), 1)
        self.assertEqual(len(self.audit_jobs()), 1)
        (job_id,) = self.audit_jobs()
        self.assertRegex(job_id, r"^cm_aud_v1_[0-9a-f]{40}_a1$")

    def test_observadores_simultaneos_registran_una_sola_vez(self):
        for _ in range(15):
            self.bq.jobs.clear()
            self.bq.audit_rows.clear()
            key = self.running_then_done()
            races = Races()
            races.assertEqual = self.assertEqual
            results = races.threads([lambda: races.raw_close(key)] * 4 + [lambda: races.raw_post(key, A)] * 4)

            self.assertEqual({status for status, _ in results}, {200})
            self.assertEqual(len(self.bq.audit_rows), 1)

    def test_insert_de_auditoria_fallido_confirmado_usa_el_siguiente_id_y_queda_una_fila(self):
        self.bq.audit_plan = ["fail:invalidQuery"]

        with self.assertLogs("app.services.audit_service", "ERROR"):
            key = new_key()
            self.assertEqual(self.post(key, A)[0], 200)                        # fail-open: el alta no se rompe

        self.assertEqual(self.bq.audit_rows, [])
        self.close(key)
        self.close(key)

        self.assertEqual((len(self.bq.audit_rows), sorted(j.rsplit("_", 1)[1] for j in self.audit_jobs())), (1, ["a1", "a2"]))

    def test_respuesta_de_auditoria_perdida_o_insert_que_no_llego(self):
        self.bq.audit_plan = ["lost_response"]
        key = new_key()
        self.post(key, A)
        self.close(key)
        self.assertEqual(len(self.bq.audit_rows), 1)

        self.bq.audit_rows.clear()
        self.bq.audit_plan = ["not_created"]
        other = new_key()

        with self.assertLogs("app.services.audit_service", "ERROR"):
            self.assertEqual(self.post(other, A)[0], 200)

        self.assertEqual(self.bq.audit_rows, [])
        self.close(other)
        self.close(other)
        self.assertEqual(len(self.bq.audit_rows), 1)

    def test_auditoria_cancelada_sin_fila_avanza_al_siguiente_id_y_queda_una(self):
        self.bq.audit_plan = ["fail:stopped"]

        with self.assertLogs("app.services.audit_service", "ERROR"):
            key = new_key()
            self.post(key, A)

        self.close(key)
        self.close(key)

        self.assertEqual((len(self.bq.audit_rows), sorted(j.rsplit("_", 1)[1] for j in self.audit_jobs())), (1, ["a1", "a2"]))

    def test_auditoria_cancelada_que_si_escribio_no_se_repite(self):
        self.bq.audit_plan = ["stopped_committed"]

        with self.assertLogs("app.services.audit_service", "ERROR"):
            key = new_key()
            self.post(key, A)

        self.close(key)
        self.close(key)

        self.assertEqual((len(self.bq.audit_rows), sorted(j.rsplit("_", 1)[1] for j in self.audit_jobs())), (1, ["a1"]))

    def test_sin_poder_comprobar_la_fila_de_auditoria_no_se_avanza(self):
        self.bq.audit_plan = ["fail:stopped"]

        with self.assertLogs("app.services.audit_service", "ERROR"):
            key = new_key()
            self.post(key, A)
            self.bq.audit_read_error = ServiceUnavailable("caida")
            self.close(key)

        self.assertEqual((self.bq.audit_rows, sorted(j.rsplit("_", 1)[1] for j in self.audit_jobs())), ([], ["a1"]))

    def test_un_job_ajeno_en_el_id_del_evento_no_cuenta_como_auditado(self):
        changes = {
            "otra identidad": lambda j: setattr(j, "user_email", "otra@proj-jobs.test"),
            "otra tabla": lambda j: setattr(j, "query", "INSERT INTO `p.d.t` (x) VALUES (1)"),
            "otro evento": lambda j: setattr(j, "query_parameters", []),
        }

        for name, change in changes.items():
            with self.subTest(name):
                self.bq.jobs.clear()
                key = new_key()
                self.post(key, A)
                (job_id,) = self.audit_jobs()
                change(self.audit_jobs()[job_id])

                with self.assertLogs("app.services.audit_service", "ERROR"):
                    self.assertFalse(audit_service.event_once(
                        audit_service.keyed_dedupe("c1", self.op(key).registro_id), self.actor, AuditAction.CREATE_RECORD, catalog_id="c1", record_id=self.op(key).registro_id,
                    ))

    def test_la_copia_independiente_sale_una_vez_por_evento_creado(self):
        with mock.patch.object(base.audit_module, "emit_archive") as archive:
            key = new_key()
            self.post(key, A)
            self.post(key, A)
            self.close(key)

        self.assertEqual(archive.call_count, 1)

    def test_el_evento_no_lleva_clave_ni_huella_ni_valores(self):
        key = new_key()
        self.post(key, {"NOMBRE": base.VALUE})
        self.close(new_key())

        text = repr(self.bq.audit_rows)

        for secret in (key, base.VALUE, idem.content_digest(key, {"NOMBRE": base.VALUE}), self.op(key).digest):
            self.assertNotIn(secret, text)


class JobGuard(unittest.TestCase):
    def test_get_job_admite_solo_los_ids_propios_de_alta_y_auditoria(self):
        from app.services.bq_policy import _OWN_JOB_ID

        self.assertTrue(_OWN_JOB_ID.fullmatch("cm_ins_v1_" + "a" * 40 + "_a1"))
        self.assertTrue(_OWN_JOB_ID.fullmatch("cm_aud_v1_" + "a" * 40 + "_a2"))

        for bad in ("cm_x_v1_" + "a" * 40 + "_a1", "cm_aud_v1_" + "a" * 39 + "_a1", "bquxjob_1", "cm_aud_v1_" + "a" * 40 + "_a0"):
            self.assertIsNone(_OWN_JOB_ID.fullmatch(bad), bad)


if __name__ == "__main__":
    unittest.main()

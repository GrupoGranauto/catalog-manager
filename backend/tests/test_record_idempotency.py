"""PHASE-4A / E2-1: idempotencia del alta normal. App ASGI y rutas reales, cliente gobernado real y BigQuery SIMULADO (idempotency_world). Sin red ni credenciales.

    python -m unittest discover -s tests -p "test_record_idempotency.py" -v
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
import warnings
from unittest import mock

import idempotency_world as world

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import Conflict, Forbidden, NotFound, ServiceUnavailable
    from google.cloud.bigquery import _job_helpers
    from google.cloud.bigquery import client as bigquery_client_module
    from google.cloud.bigquery.retry import DEFAULT_JOB_RETRY

    from app.config import Settings, settings
    from app.environments import RealResourceInTest, check_dataset_ref
    from app.main import app
    from app.routes import catalogs as routes
    from app.services import record_idempotency as idem
    from app.services import audit_service as audit_module
    from app.services.audit_service import AuditAction, audit_service
    from app.services.bigquery_service import bigquery_service
    from app.services.bq_policy import GovernedClient, QueryBudgetExceeded
    from app.services.catalog_service import catalog_service
    from app.utils import rate_limit as rl
    from app.utils.access_log import QueryStringRedactionFilter
    from app.utils.auth import get_current_user
    from app.utils.cache import user_cache

from test_authorization import ACTORS, arequest, user
from test_required_observation import _ISOLATED_BOOT, BACKEND

VALUE = "VALOR-SENSIBLE-QZ7"
CATALOG = {"catalogo_id": "c1", "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
           "nombre": "Catalogo", "permite_imagenes": False, "campo_nombre_imagen": None, "activo": True}
FIELDS = [
    {"campo_id": "f1", "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING", "obligatorio": True, "orden": 1, "activo": True},
    {"campo_id": "f2", "nombre_campo": "NOTA", "etiqueta": "Nota", "tipo": "STRING", "obligatorio": False, "orden": 2, "activo": True},
]
OTHER_EDITOR = user("u-editor-2", [("orgA", "EDITOR")], grants=[("orgA", "c1")])


def new_key(offset_ms: int = 0) -> str:
    return f"{int(idem._now() * 1000) + offset_ms}.{uuid.uuid4()}"


class FakeTime:
    """Reloj sustituible: `sleep` avanza el reloj sin esperar y puede ejecutar un gancho."""

    def __init__(self):
        self.now, self.mono, self.sleeps, self.on_sleep = 1_796_000_000.0, 0.0, [], None

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.mono += seconds

        if self.on_sleep is not None:
            self.on_sleep()


class Base(unittest.TestCase):
    MODE = "on"

    def setUp(self):
        self.bq = world.FakeBigQuery()
        # Mismas guardias de entorno que el cliente real (bigquery_service).
        self.client = GovernedClient(self.bq, metadata_dataset="catalog_manager", jobs_project=settings.google_cloud_project,
                                     dataset_guard=lambda ref: check_dataset_ref(settings, *ref.split(".", 1)))
        self.clock = FakeTime()
        self.actor = ACTORS["EDITOR"]
        self.catalog, self.fields, self.events = dict(CATALOG), [dict(f) for f in FIELDS], []
        self.preflight_error = None

        def preflight(*args, **kwargs):
            if self.preflight_error is not None:
                raise self.preflight_error

        for patcher in (
            mock.patch.object(bigquery_service, "client", self.client),
            mock.patch.object(settings, "idempotent_create", self.MODE),
            mock.patch.object(settings, "idempotent_create_location", "US"),
            mock.patch.object(settings, "idempotent_create_identity", world.IDENTITY),
            mock.patch.object(idem, "_verified_identity", set()),
            mock.patch.dict(idem._mismatched_identity, {}, clear=True),
            mock.patch.dict(audit_module._control_locations, {}, clear=True),
            mock.patch.object(idem, "_now", lambda: self.clock.now),
            mock.patch.object(idem, "_monotonic", lambda: self.clock.mono),
            mock.patch.object(idem, "_sleep", self.clock.sleep),
            mock.patch.dict(idem._dataset_locations, {}, clear=True),
            mock.patch.object(catalog_service, "get_catalog", lambda catalog_id: {**self.catalog, "catalogo_id": catalog_id, "organizacion_id": "orgB" if catalog_id == "c2" else "orgA"}),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda catalog_id: "orgB" if catalog_id == "c2" else "orgA"),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda catalog_id: [dict(f) for f in self.fields]),
            mock.patch.object(catalog_service, "assert_managed_table", preflight),
            mock.patch.object(catalog_service, "assert_physical_columns", preflight),
            mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((actor["usuario_id"], action, kw))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        app.dependency_overrides[get_current_user] = lambda: self.actor
        self.addCleanup(app.dependency_overrides.clear)
        rl.rate_limiter.reset()
        user_cache.clear()
        self.addCleanup(rl.rate_limiter.reset)

    # --- ayudas ----------------------------------------------------------------------------------
    def send(self, method, path, key=None, body=None, extra=()):
        headers = [("content-type", "application/json"), *extra]

        if key is not None:
            headers.append(("idempotency-key", key))

        status, response_headers, raw = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, (json.loads(raw) if raw.startswith(b"{") else raw), response_headers

    def post(self, key=None, body=None, catalog="c1"):
        rl.rate_limiter.reset()

        return self.send("POST", f"/catalogs/{catalog}/records", key=key, body={"NOMBRE": VALUE} if body is None else body)

    def status_of(self, key, catalog="c1"):
        rl.rate_limiter.reset()

        return self.send("GET", f"/catalogs/{catalog}/record-operations/{key}")

    def job_ids(self):
        """Ids de escritura ENVIADOS (con repeticiones)."""

        return [q["job_id"] for q in self.bq.inserts()]

    def attempts_sent(self):
        return sorted({job_id.rsplit("_", 1)[1] for job_id in self.job_ids()})

    def audit(self, action):
        """Eventos guardados de una accion: los del camino de siempre (`event`) y las filas de la auditoria unica (`event_once`)."""

        once = [
            (row["usuario_id"], AuditAction(row["accion"]), {"record_id": row["registro_id"], "catalog_id": row["catalogo_id"], "organization_id": row["organizacion_id"],
                                                          **({"metadata": json.loads(row["metadata"])} if row["metadata"] else {})})
            for row in self.bq.audit_rows
        ]

        return [e for e in [*self.events, *once] if e[1] == action]

    def created_events(self):
        return self.audit(AuditAction.CREATE_RECORD)

    def parallel(self, calls):
        results, errors = [None] * len(calls), []
        barrier = threading.Barrier(len(calls))

        def run(index, call):
            try:
                barrier.wait(timeout=20)
                headers = [("content-type", "application/json"), ("idempotency-key", call[0])]
                status, _, raw = asyncio.run(arequest("POST", "/catalogs/c1/records", headers=headers, body=json.dumps(call[1]).encode()))
                results[index] = (status, json.loads(raw))
            except Exception as error:  # noqa: BLE001
                errors.append(repr(error))

        rl.rate_limiter.reset()

        threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        [t.start() for t in threads]
        [t.join(timeout=60) for t in threads]

        self.assertEqual(errors, [])

        return results


# ---------------------------------------------------------------------------
# 1) Riesgos reproducidos en c4ddde3 (reenvio: 2 filas; 6 simultaneas: 6 filas)
# ---------------------------------------------------------------------------
class NoDuplicates(Base):
    def test_reenvio_de_la_misma_peticion_da_un_solo_registro(self):
        key = new_key()
        first, second = self.post(key), self.post(key)

        self.assertEqual((first[0], second[0], len(self.bq.rows)), (200, 200, 1))
        self.assertEqual(first[1]["registro_id"], second[1]["registro_id"])
        self.assertEqual((first[1]["operation"], second[1]["operation"]), ({"state": "succeeded", "replayed": False}, {"state": "succeeded", "replayed": True}))
        self.assertEqual(self.bq.rows[0]["registro_id"], first[1]["registro_id"])
        self.assertEqual(self.attempts_sent(), ["a1"])

    def test_peticiones_simultaneas_con_la_misma_clave_crean_una_fila(self):
        key = new_key()

        for _ in range(3):
            self.bq.jobs.clear()
            self.bq.rows.clear()
            results = self.parallel([(key, {"NOMBRE": VALUE})] * 6)

            self.assertEqual(len(self.bq.rows), 1)
            self.assertEqual({status for status, _ in results}, {200})
            self.assertEqual(len({body["registro_id"] for _, body in results}), 1)
            self.assertEqual(sum(not body["operation"]["replayed"] for _, body in results), 1)

    def test_simultaneas_con_la_misma_clave_y_contenido_distinto(self):
        key = new_key()
        results = self.parallel([(key, {"NOMBRE": "A"}), (key, {"NOMBRE": "B"})] * 4)

        self.assertEqual(len(self.bq.rows), 1)
        self.assertEqual(sorted({status for status, _ in results}), [200, 422])
        winner = self.bq.rows[0]
        self.assertEqual(sum(status == 200 for status, _ in results), 4)
        self.assertTrue(all(body["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED" for status, body in results if status == 422))
        self.assertIn(winner["field_2"], ("A", "B"))

    def test_contenido_distinto_despues_del_exito_se_rechaza_sin_escribir(self):
        key = new_key()
        self.post(key, {"NOMBRE": "A"})
        status, body, _ = self.post(key, {"NOMBRE": "B"})

        self.assertEqual((status, body["detail"]["code"], body["detail"]["retryable"], len(self.bq.rows)), (422, "IDEMPOTENCY_KEY_REUSED", False, 1))
        self.assertEqual(len(self.created_events()), 1)

    def test_orden_de_las_claves_del_cuerpo_no_cambia_la_huella(self):
        key = new_key()
        self.post(key, {"NOMBRE": "A", "NOTA": "x"})
        status, body, _ = self.post(key, {"NOTA": "x", "NOMBRE": "A"})

        self.assertEqual((status, body["operation"]["replayed"], len(self.bq.rows)), (200, True, 1))

    def test_claves_distintas_crean_registros_distintos(self):
        ids = {self.post(new_key())[1]["registro_id"] for _ in range(3)}

        self.assertEqual((len(ids), len(self.bq.rows)), (3, 3))


# ---------------------------------------------------------------------------
# 2) Recuperacion y estados ambiguos: NUNCA otro job sin fallo confirmado
# ---------------------------------------------------------------------------
class Recovery(Base):
    def test_respuesta_perdida_o_reintento_http_de_la_libreria_se_recuperan_con_un_solo_job(self):
        for behaviour in ("lost_response", "result_lost", "accepted_then_conflict"):
            with self.subTest(behaviour=behaviour):
                self.bq.rows.clear()
                self.bq.queries.clear()
                self.bq.plan = [behaviour]
                status, body, _ = self.post(new_key())

                self.assertEqual((status, body["operation"]["state"], len(self.bq.rows), self.attempts_sent(), len(self.job_ids())), (200, "succeeded", 1, ["a1"], 1))

    def test_corte_sin_job_creado_es_503_y_solo_reintenta_el_mismo_id(self):
        key = new_key()
        self.bq.plan = ["not_created"]
        status, body, headers = self.post(key)

        self.assertEqual((status, body["detail"]["code"], body["detail"]["retryable"], len(self.bq.rows)), (503, "IDEMPOTENCY_STATE_UNKNOWN", True, 0))
        self.assertEqual(headers["retry-after"], "3")
        self.assertEqual(self.attempts_sent(), ["a1"])
        self.assertEqual(self.created_events(), [])

        status, body, _ = self.post(key)

        self.assertEqual((status, len(self.bq.rows), self.attempts_sent()), (200, 1, ["a1"]))

    def test_job_ilegible_tras_conflicto_no_crea_otro_job(self):
        for errors in ([Forbidden("sin permiso")], [ServiceUnavailable("caido")], [NotFound("x")] * (idem.NOT_FOUND_RETRIES + 1), [RuntimeError("raro")]):
            with self.subTest(error=type(errors[0]).__name__):
                key = new_key()
                self.bq.rows.clear()
                self.assertEqual(self.post(key)[0], 200)
                self.bq.queries.clear()
                self.bq.get_job_errors = list(errors)
                status, body, _ = self.post(key)

                self.assertEqual((status, body["detail"]["code"], len(self.bq.rows), self.attempts_sent()), (503, "IDEMPOTENCY_STATE_UNKNOWN", 1, ["a1"]))

    def test_estado_no_confirmado_nunca_avanza_de_intento(self):
        def job_of_last():
            return list(self.bq.writers().values())[-1]

        mutations = {
            "cancelado": lambda j: setattr(j, "error_result", {"reason": "stopped"}),
            "error interno": lambda j: setattr(j, "error_result", {"reason": "internalError"}),
            "error del backend": lambda j: setattr(j, "error_result", {"reason": "backendError"}),
            "razon vacia": lambda j: setattr(j, "error_result", {"reason": ""}),
            "razon nueva": lambda j: setattr(j, "error_result", {"reason": "algoNuevo"}),
            "fallo con filas": lambda j: (setattr(j, "error_result", {"reason": "invalidQuery"}), setattr(j, "num_dml_affected_rows", 1)),
            "exito sin filas": lambda j: (setattr(j, "error_result", None), setattr(j, "num_dml_affected_rows", 0)),
            "exito sin dato de filas": lambda j: (setattr(j, "error_result", None), setattr(j, "num_dml_affected_rows", None)),
            "sin huella": lambda j: j.labels.clear(),
            "estado desconocido": lambda j: setattr(j, "state", "RARO"),
        }

        for name, mutate in mutations.items():
            with self.subTest(name):
                key = new_key()
                self.bq.rows.clear()
                self.bq.queries.clear()
                self.bq.plan = ["fail:invalidQuery"]
                self.post(key)
                mutate(job_of_last())

                for _ in range(2):
                    status, body, _ = self.post(key)
                    self.assertEqual((status, body["detail"]["code"]), (503, "IDEMPOTENCY_STATE_UNKNOWN"), name)

                self.assertEqual((len(self.bq.rows), self.attempts_sent()), (0, ["a1"]), name)

    def test_el_fallo_propio_no_se_reintenta_en_la_misma_peticion(self):
        key = new_key()
        self.bq.plan = ["fail:invalidQuery"]
        status, body, _ = self.post(key)

        self.assertEqual((status, body["detail"]["code"], body["detail"]["retryable"], len(self.bq.rows), self.attempts_sent()), (503, "IDEMPOTENCY_WRITE_FAILED", True, 0, ["a1"]))

        status, body, _ = self.post(key)

        self.assertEqual((status, body["operation"], len(self.bq.rows), self.attempts_sent()), (200, {"state": "succeeded", "replayed": False}, 1, ["a1", "a2"]))

    def test_reintentos_simultaneos_tras_un_fallo_confirmado_crean_una_sola_fila(self):
        for _ in range(3):
            key = new_key()
            self.bq.jobs.clear()
            self.bq.rows.clear()
            self.bq.queries.clear()
            self.bq.plan = ["fail:bytesBilledLimitExceeded"]
            self.post(key)
            results = self.parallel([(key, {"NOMBRE": VALUE})] * 6)

            self.assertEqual(({status for status, _ in results}, len(self.bq.rows), self.attempts_sent()), ({200}, 1, ["a1", "a2"]))

    def test_cinco_fallos_agotan_y_no_hay_sexto_intento(self):
        key = new_key()
        self.bq.plan = ["fail:invalidQuery"] * 5
        codes = [self.post(key)[1]["detail"]["code"] for _ in range(7)]

        self.assertEqual(codes[:4], ["IDEMPOTENCY_WRITE_FAILED"] * 4)
        self.assertEqual(codes[4:], ["IDEMPOTENCY_ATTEMPTS_EXHAUSTED"] * 3)
        self.assertEqual((len(self.bq.rows), self.attempts_sent()), (0, ["a1", "a2", "a3", "a4", "a5"]))
        self.assertFalse(self.post(key)[1]["detail"]["retryable"])

    def test_presupuesto_excedido_responde_igual_que_sin_clave(self):
        self.bq.plan = ["fail:bytesBilledLimitExceeded"]

        def over_budget(job, *args, **kwargs):
            raise QueryBudgetExceeded()

        idem._verified_identity.add(world.IDENTITY)        # la comprobacion de identidad ya hecha: el presupuesto solo falla en el alta

        original = world.FakeJob.result

        with mock.patch.object(world.FakeJob, "result", lambda job, *a, **k: over_budget(job) if job.kind == "insert" else original(job, *a, **k)):
            status, _, _ = self.post(new_key())

        self.assertEqual((status, len(self.bq.rows)), (422, 0))

    def test_job_en_curso_responde_202_y_despues_se_recupera(self):
        key = new_key()
        self.bq.plan = ["running"]
        status, body, headers = self.post(key)

        self.assertEqual((status, body, headers["retry-after"], len(self.bq.rows), self.created_events()), (202, {"operation": {"state": "in_progress"}}, "3", 0, []))

        status, body, _ = self.post(key)                          # sigue en curso: espera acotada y 202

        self.assertEqual((status, self.attempts_sent()), (202, ["a1"]))
        self.assertLessEqual(self.clock.mono, idem.RUNNING_WAIT_SECONDS + 2)
        self.assertEqual(self.post(key, {"NOMBRE": "otro"})[1]["detail"]["code"], "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "in_progress"}})

        list(self.bq.writers().values())[0].finish()
        status, body, _ = self.post(key)

        self.assertEqual((status, body["operation"], len(self.bq.rows), self.attempts_sent()), (200, {"state": "succeeded", "replayed": True}, 1, ["a1"]))

    def test_job_que_termina_durante_la_espera_responde_200(self):
        key = new_key()
        self.bq.plan = ["running"]
        self.post(key)
        self.clock.on_sleep = lambda: list(self.bq.writers().values())[0].finish()

        status, body, _ = self.post(key)

        self.assertEqual((status, body["operation"]["replayed"], len(self.bq.rows)), (200, True, 1))

    def test_proceso_nuevo_recupera_sin_memoria_previa(self):
        key = new_key()
        first = self.post(key)[1]["registro_id"]
        idem._dataset_locations.clear()                           # como un reinicio: no queda estado en el proceso
        status, body, _ = self.post(key)

        self.assertEqual((status, body["registro_id"], len(self.bq.rows)), (200, first, 1))
        self.assertEqual([kw.get("metadata") for _, _, kw in self.created_events()], [{"idempotent_via": "create"}])           # un solo CREATE_RECORD


# ---------------------------------------------------------------------------
# 2b) Vinculacion clave-contenido: con la clave YA vinculada a un job, otro contenido es SIEMPRE 422
# ---------------------------------------------------------------------------
class KeyContentBinding(Base):
    A, B = {"NOMBRE": "A"}, {"NOMBRE": "B"}

    def last_job(self):
        return list(self.bq.writers().values())[-1]

    def assert_rejected(self, key, body=None, msg=None):
        """422 sin crear ningun job ni fila."""

        jobs, rows = len(self.bq.writers()), len(self.bq.rows)
        status, response, _ = self.post(key, self.B if body is None else body)

        self.assertEqual((status, response["detail"]["code"] if status != 200 else response, response["detail"].get("retryable") if status != 200 else None),
                         (422, "IDEMPOTENCY_KEY_REUSED", False), msg)
        self.assertEqual((len(self.bq.writers()), len(self.bq.rows)), (jobs, rows), msg)

    def prepare_state(self, name):
        """Deja la clave vinculada a A en el estado pedido."""

        key = new_key()
        plans = {"exito": ["ok"], "en curso": ["running"], "fallo confirmado": ["fail:invalidQuery"], "cancelado": ["fail:stopped"],
                 "error interno": ["fail:internalError"], "razon desconocida": ["fail:algoNuevo"]}

        if name == "agotada":
            self.bq.plan = ["fail:invalidQuery"] * 5

            for _ in range(5):
                self.post(key, self.A)
        else:
            self.bq.plan = list(plans.get(name, ["ok"]))
            self.post(key, self.A)

        if name == "estado ambiguo":
            self.last_job().num_dml_affected_rows = None

        return key

    def test_otro_contenido_es_422_en_todos_los_estados(self):
        for name in ("exito", "en curso", "fallo confirmado", "cancelado", "error interno", "razon desconocida", "estado ambiguo", "agotada"):
            with self.subTest(name):
                self.bq.jobs.clear()
                self.bq.rows.clear()
                key = self.prepare_state(name)
                self.assert_rejected(key, msg=name)
                self.assert_rejected(key, msg=name + " (repetido)")

    def test_el_mismo_contenido_recupera_o_reintenta_y_el_otro_sigue_rechazado(self):
        key = self.prepare_state("fallo confirmado")
        self.assert_rejected(key)
        status, body, _ = self.post(key, self.A)

        self.assertEqual((status, body["operation"], [r["field_2"] for r in self.bq.rows], self.attempts_sent()), (200, {"state": "succeeded", "replayed": False}, ["A"], ["a1", "a2"]))
        self.assert_rejected(key)
        self.assertEqual(self.post(key, self.A)[1]["operation"]["replayed"], True)

    def test_tras_fallo_confirmado_con_concurrencia_mixta_solo_avanza_el_contenido_original(self):
        for _ in range(4):
            self.bq.jobs.clear()
            self.bq.rows.clear()
            key = self.prepare_state("fallo confirmado")
            results = self.parallel([(key, self.A), (key, self.B)] * 4)

            self.assertEqual([r["field_2"] for r in self.bq.rows], ["A"])
            self.assertEqual(len(self.bq.writers()), 2)
            self.assertEqual({job.labels["cm_fp"] for job in self.bq.writers().values()}, {idem.content_digest(key, self.A)})
            self.assertEqual(sorted(status for status, _ in results), [200] * 4 + [422] * 4)

    def test_error_de_envio_con_job_previo_de_otro_contenido_es_422(self):
        for name in ("exito", "en curso", "fallo confirmado", "cancelado"):
            with self.subTest(name):
                self.bq.jobs.clear()
                self.bq.rows.clear()
                key = self.prepare_state(name)
                self.bq.submit_errors = [ConnectionError("corte")]
                self.assert_rejected(key, msg=name)

    def test_validacion_fallida_con_clave_vinculada_y_otro_contenido_es_422(self):
        invalid = {"NOTA": "sin obligatorio"}

        for name in ("exito", "en curso", "fallo confirmado", "cancelado", "estado ambiguo", "agotada"):
            with self.subTest(name):
                self.bq.jobs.clear()
                self.bq.rows.clear()
                key = self.prepare_state(name)

                if name == "agotada":                       # la clave ya no puede escribir: se informa como cerrada (sin comparar contenido)
                    status, response, _ = self.post(key, invalid)
                    self.assertEqual((status, response["detail"]["code"], len(self.bq.writers()), len(self.bq.rows)), (422, "IDEMPOTENCY_KEY_CLOSED", 5, 0))
                else:
                    self.assert_rejected(key, invalid, msg=name)

    def test_validacion_fallida_con_el_mismo_contenido_conserva_su_respuesta(self):
        for name, expected in (("fallo confirmado", (409, "table_out_of_sync")), ("cancelado", (503, "IDEMPOTENCY_STATE_UNKNOWN"))):
            with self.subTest(name):
                self.preflight_error = None
                key = self.prepare_state(name)
                self.preflight_error = routes.HTTPException(status_code=409, detail="table_out_of_sync")
                sent = len(self.bq.queries)
                status, body, _ = self.post(key, self.A)
                detail = body["detail"]

                self.assertEqual((status, detail if isinstance(detail, str) else detail["code"], len(self.bq.queries)), (*expected, sent))

    def test_job_sin_huella_no_se_atribuye_a_nadie(self):
        key = self.prepare_state("exito")
        self.last_job().labels.clear()

        for body in (self.A, self.B):
            status, response, _ = self.post(key, body)
            self.assertEqual((status, response["detail"]["code"], len(self.bq.writers())), (503, "IDEMPOTENCY_STATE_UNKNOWN", 1))

    def test_sin_job_la_clave_no_queda_vinculada_y_el_primer_job_la_fija(self):
        for first in ("corte antes de crear el job", "rechazo de validacion"):
            with self.subTest(first):
                self.bq.jobs.clear()
                self.bq.rows.clear()
                key = new_key()

                if first == "rechazo de validacion":
                    self.assertEqual(self.post(key, {"NOTA": "x"})[0], 400)
                else:
                    self.bq.plan = ["not_created"]
                    self.assertEqual(self.post(key, self.A)[0], 503)

                self.assertEqual(self.post(key, self.B)[0], 200)
                self.assert_rejected(key, self.A)


# ---------------------------------------------------------------------------
# 2c) Reenvios internos de la libreria: mismas garantias
# ---------------------------------------------------------------------------
class InternalResend(Base):
    def test_reenvio_sobre_un_fallo_confirmado_avanza_una_vez_y_con_el_mismo_contenido(self):
        key = new_key()
        self.bq.plan = ["resent_after_fail:invalidQuery"]
        status, _, _ = self.post(key, {"NOMBRE": "A"})

        self.assertEqual((status, [r["field_2"] for r in self.bq.rows], self.attempts_sent()), (200, ["A"], ["a1", "a2"]))
        self.assertEqual({job.labels["cm_fp"] for job in self.bq.writers().values()}, {idem.content_digest(key, {"NOMBRE": "A"})})
        self.assertEqual(self.post(key, {"NOMBRE": "B"})[1]["detail"]["code"], "IDEMPOTENCY_KEY_REUSED")

    def test_reenvio_sobre_cancelado_o_desconocido_no_crea_otro_job(self):
        for reason in ("stopped", "internalError", "backendError", "algoNuevo"):
            with self.subTest(reason):
                self.bq.jobs.clear()
                self.bq.queries.clear()
                key = new_key()
                self.bq.plan = [f"resent_after_fail:{reason}"]
                status, body, _ = self.post(key)

                self.assertEqual((status, body["detail"]["code"], len(self.bq.writers()), self.bq.rows, self.attempts_sent()), (503, "IDEMPOTENCY_STATE_UNKNOWN", 1, [], ["a1"]))

    def test_reenvios_con_peticiones_simultaneas_mixtas(self):
        for _ in range(4):
            self.bq.jobs.clear()
            self.bq.rows.clear()
            key = new_key()
            self.bq.plan = ["resent_after_fail:invalidQuery"]
            self.parallel([(key, {"NOMBRE": "A"}), (key, {"NOMBRE": "B"})] * 4)
            digests = {job.labels["cm_fp"] for job in self.bq.writers().values()}

            self.assertLessEqual(len(self.bq.rows), 1)
            self.assertEqual(len(digests), 1)                   # todos los intentos de la clave llevan el mismo contenido
            self.assertLessEqual(len(self.bq.writers()), 2)


# ---------------------------------------------------------------------------
# 3) El esquema o el preflight cambian despues de un alta correcta
# ---------------------------------------------------------------------------
class ValidationAfterSuccess(Base):
    NEW_REQUIRED = {"campo_id": "f3", "nombre_campo": "NUEVO", "etiqueta": "Nuevo", "tipo": "STRING", "obligatorio": True, "orden": 3, "activo": True}

    def test_un_alta_creada_responde_exito_aunque_ahora_no_valide(self):
        key = new_key()
        first = self.post(key)[1]["registro_id"]
        self.fields.append(dict(self.NEW_REQUIRED))
        status, body, _ = self.post(key)

        self.assertEqual((status, body["registro_id"], body["operation"]["replayed"], len(self.bq.rows)), (200, first, True, 1))
        self.assertEqual(self.post(key, {"NOMBRE": "otro"})[1]["detail"]["code"], "IDEMPOTENCY_KEY_REUSED")

    def test_preflight_fallido_despues_del_exito(self):
        key = new_key()
        self.post(key)
        self.preflight_error = routes.HTTPException(status_code=409, detail="table_out_of_sync")

        self.assertEqual((self.post(key)[0], len(self.bq.rows)), (200, 1))
        self.assertEqual((self.post(new_key())[0], len(self.bq.rows)), (409, 1))

    def test_validacion_sin_operacion_previa_conserva_el_error_original(self):
        status, body, _ = self.post(new_key(), {"NOTA": "x"})

        self.assertEqual((status, body["detail"], self.bq.queries), (400, "Campo obligatorio faltante: Nombre", []))          # EDITOR: la etiqueta, no la columna

    def test_validacion_con_estado_ilegible_es_503_y_no_un_400_enganoso(self):
        self.bq.get_job_errors = [ServiceUnavailable("caido")]
        status, body, _ = self.post(new_key(), {"NOTA": "x"})

        self.assertEqual((status, body["detail"]["code"], self.bq.queries), (503, "IDEMPOTENCY_STATE_UNKNOWN", []))


# ---------------------------------------------------------------------------
# 4) Vigencia, formato y region
# ---------------------------------------------------------------------------
class KeyAndRegion(Base):
    def test_vigencia_de_24_horas_y_desfase_de_10_minutos(self):
        for offset, expected in ((-idem.TTL_MS, 200), (-idem.TTL_MS - 1, 422), (idem.MAX_SKEW_MS, 200), (idem.MAX_SKEW_MS + 1, 422), (-3_600_000, 200)):
            with self.subTest(offset=offset):
                before = len(self.bq.queries)
                status, body, _ = self.post(new_key(offset))

                self.assertEqual(status, expected)

                if expected == 422:
                    self.assertEqual((body["detail"]["code"], body["detail"]["server_time_ms"], len(self.bq.queries)),
                                     ("IDEMPOTENCY_KEY_EXPIRED", int(self.clock.now * 1000), before))

    def test_una_clave_que_vence_ya_no_escribe_ni_consulta(self):
        key = new_key()
        self.post(key)
        self.clock.now += idem.TTL_MS / 1000 + 1
        calls, queries = len(self.bq.get_job_calls), len(self.bq.queries)

        self.assertEqual(self.post(key)[1]["detail"]["code"], "IDEMPOTENCY_KEY_EXPIRED")
        self.assertEqual((len(self.bq.get_job_calls), len(self.bq.queries), len(self.bq.rows)), (calls, queries, 1))
        # E2-5: la vigencia de 24 h es de ESCRITURA; la consulta sigue diciendo el resultado real dentro del horizonte.
        self.assertEqual(self.status_of(key)[1]["operation"], {"state": "succeeded"})

    def test_formatos_invalidos(self):
        good = new_key()
        bad = ["", "abc", good.upper(), good.split(".")[1], good.split(".")[0], good + "x", " " + good, f"{good.split('.')[0]}.{uuid.uuid1()}", "1" * 14 + "." + str(uuid.uuid4()), good.replace(".", "_")]

        for key in bad:
            with self.subTest(key=key[:20]):
                status, body, _ = self.post(key)
                self.assertEqual((status, body["detail"]["code"]), (400, "IDEMPOTENCY_KEY_INVALID"))

        self.assertEqual((self.bq.queries, self.bq.get_job_calls, self.bq.rows), ([], [], []))

    def test_envio_con_job_id_determinista_region_fija_y_sin_reintento_de_job(self):
        key = new_key()
        body = self.post(key)[1]
        sent = self.bq.inserts()[0]
        operation = idem.Operation("c1", "u-editor", key)

        self.assertEqual((sent["job_id"], sent["location"], sent["project"], sent["job_retry"]), (operation.job_id(1), "US", settings.google_cloud_project, None))
        self.assertRegex(sent["job_id"], r"^cm_ins_v1_[0-9a-f]{40}_a1$")
        self.assertEqual(body["registro_id"], operation.registro_id)
        self.assertEqual(str(uuid.UUID(operation.registro_id).version), "5")
        self.assertEqual(self.bq.result_calls[0][1:], (idem.RUNNING_WAIT_SECONDS, None))
        self.assertGreater(sent["config"].maximum_bytes_billed, 0)
        self.assertEqual({"app", "operation", "cm_fp"} - set(sent["config"].labels), set())
        self.assertTrue(all(len(v) <= 63 for v in sent["config"].labels.values()))

    def test_el_ambito_separa_catalogo_usuario_entorno_y_clave(self):
        key = new_key()
        base = idem.Operation("c1", "u1", key)
        others = [idem.Operation("c2", "u1", key), idem.Operation("c1", "u2", key), idem.Operation("c1", "u1", new_key())]

        with mock.patch.object(settings, "environment", "otro-entorno"):
            others_env = idem.Operation("c1", "u1", key).digest

        self.assertEqual(len({base.digest, others_env, *(o.digest for o in others)}), 5)

    def test_la_huella_esta_salada_y_no_expone_datos_en_etiquetas_ni_logs(self):
        first_key, second_key = new_key(), new_key()
        capture = []

        class Collect(logging.Handler):
            def emit(self, record):
                capture.append(record.getMessage())

        handler = Collect()
        logging.getLogger("app").addHandler(handler)
        self.addCleanup(logging.getLogger("app").removeHandler, handler)
        self.post(first_key)
        self.post(second_key)
        self.post(first_key, {"NOMBRE": VALUE + "-otro"})
        self.bq.plan = ["fail:internalError"]
        self.post(new_key())
        labels = [q["config"].labels["cm_fp"] for q in self.bq.inserts()]

        self.assertNotEqual(labels[0], labels[1])                    # mismo cuerpo, otra clave
        self.assertRegex(labels[0], r"^[0-9a-f]{60}$")

        everything = json.dumps([dict(q["config"].labels) for q in self.bq.inserts()]) + " ".join(q["job_id"] for q in self.bq.inserts()) + " ".join(capture)

        for secret in (VALUE, first_key, first_key.split(".")[1], second_key):
            self.assertNotIn(secret, everything)

        for fp in labels:
            self.assertNotIn(fp, " ".join(capture))

    def test_region_distinta_o_ilegible_falla_cerrado_sin_escribir(self):
        for location, error, code, retryable in (("EU", None, "IDEMPOTENCY_REGION_MISMATCH", False), ("us-central1", None, "IDEMPOTENCY_REGION_MISMATCH", False),
                                                 ("", None, "IDEMPOTENCY_REGION_MISMATCH", False), ("US", Forbidden("x"), "IDEMPOTENCY_STATE_UNKNOWN", True)):
            with self.subTest(location=location, error=type(error).__name__):
                idem._dataset_locations.clear()
                self.bq.dataset_location, self.bq.dataset_error = location, error
                status, body, _ = self.post(new_key())

                self.assertEqual((status, body["detail"]["code"], body["detail"]["retryable"], self.bq.queries, self.bq.rows), (503, code, retryable, [], []))

    def test_la_region_se_lee_una_vez_por_dataset(self):
        self.post(new_key())
        self.post(new_key())

        # La del catalogo y, aparte, la del dataset de control (region del job de auditoria).
        self.assertEqual(self.bq.dataset_calls, ["p.d", f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"])


# ---------------------------------------------------------------------------
# 5) Identidad, organizacion y permisos en CADA peticion y recuperacion
# ---------------------------------------------------------------------------
class Permissions(Base):
    def test_sin_permiso_no_se_toca_bigquery(self):
        for name in ("VIEWER", "SIN_ROL", "ADMIN_OTRA_ORG", "ROL_DESCONOCIDO"):
            with self.subTest(name):
                self.actor = ACTORS[name]
                key = new_key()

                self.assertEqual((self.post(key)[0], self.status_of(key)[0]), (403, 403))

        self.assertEqual((self.bq.queries, self.bq.get_job_calls, self.bq.dataset_calls), ([], [], []))

    def test_permiso_revocado_despues_del_alta_bloquea_repeticion_y_consulta(self):
        key = new_key()
        self.post(key)

        for revoked in (user("u-editor"), user("u-editor", [("orgA", "VIEWER")], grants=[("orgA", "c1")]), user("u-editor", [("orgA", "EDITOR")])):
            with self.subTest(revoked=revoked["roles"]):
                self.actor = revoked
                user_cache.clear()
                calls = len(self.bq.get_job_calls)

                self.assertEqual((self.post(key)[0], self.status_of(key)[0], len(self.bq.get_job_calls)), (403, 403, calls))

        self.assertEqual(len(self.bq.rows), 1)

    def test_otro_usuario_no_consulta_ni_reutiliza_la_operacion(self):
        key = new_key()
        mine = self.post(key)[1]["registro_id"]
        self.actor = OTHER_EDITOR

        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "not_found"}})

        other = self.post(key)[1]

        self.assertEqual(other["operation"]["replayed"], False)               # ambito propio: es OTRA operacion
        self.assertNotEqual(other["registro_id"], mine)

    def test_otra_organizacion(self):
        key = new_key()
        self.post(key)

        self.assertEqual((self.post(key, catalog="c2")[0], self.status_of(key, catalog="c2")[0], len(self.bq.rows)), (403, 403, 1))

    def test_el_actor_sale_del_usuario_autenticado_no_del_cuerpo(self):
        status, _, _ = self.post(new_key(), {"NOMBRE": "A", "creado_por": "otro"})

        self.assertEqual((status, self.bq.rows), (400, []))


# ---------------------------------------------------------------------------
# 6) Consulta de estado (solo lectura)
# ---------------------------------------------------------------------------
class StatusEndpoint(Base):
    def test_estados_y_nunca_envia_nada(self):
        key = new_key()

        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "not_found"}})
        self.assertEqual(self.bq.queries, [])

        self.bq.plan = ["fail:invalidQuery"]
        self.post(key)
        sent = len(self.bq.queries)

        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "failed"}})
        self.assertEqual(len(self.bq.queries), sent)

        created = self.post(key)[1]["registro_id"]
        sent = len(self.bq.queries)

        self.assertEqual(self.status_of(key)[1], {"operation": {"state": "succeeded"}, "registro_id": created})
        self.assertEqual(len(self.bq.queries), sent)

    def test_desconocido_e_invalido(self):
        key = new_key()
        self.post(key)
        self.bq.get_job_errors = [Forbidden("x")]
        status, body, _ = self.status_of(key)

        self.assertEqual((status, body["detail"]["code"]), (503, "IDEMPOTENCY_STATE_UNKNOWN"))
        self.assertEqual(self.status_of("no-es-clave")[1]["detail"]["code"], "IDEMPOTENCY_KEY_INVALID")


# ---------------------------------------------------------------------------
# 7) Guardas de get_job
# ---------------------------------------------------------------------------
class GetJobGuards(unittest.TestCase):
    OWN = "cm_ins_v1_" + "a" * 40 + "_a1"

    def test_solo_jobs_propios_en_el_proyecto_de_jobs_y_con_region(self):
        raw = mock.Mock()
        client = GovernedClient(raw, metadata_dataset="m", jobs_project="proj")

        for job_id, project, location in ((self.OWN, "otro", "US"), (self.OWN, None, "US"), (self.OWN, "proj", None), (self.OWN, "proj", ""),
                                          ("job-ajeno", "proj", "US"), (self.OWN + "0", "proj", "US"), (None, "proj", "US")):
            with self.subTest(job_id=job_id, project=project, location=location), self.assertRaises(PermissionError):
                client.get_job(job_id, project=project, location=location)

        raw.get_job.assert_not_called()
        client.get_job(self.OWN, project="proj", location="US")
        raw.get_job.assert_called_once_with(self.OWN, project="proj", location="US")

    def test_sin_proyecto_configurado_falla_cerrado(self):
        raw = mock.Mock()

        with self.assertRaises(PermissionError):
            GovernedClient(raw, metadata_dataset="m").get_job(self.OWN, project=None, location="US")

        raw.get_job.assert_not_called()

    def test_la_suite_bloquea_el_get_job_real(self):
        with self.assertRaises(RealResourceInTest):
            bigquery_client_module.Client.get_job(None, self.OWN)


# ---------------------------------------------------------------------------
# 8) Paridad: apagado, sin cabecera e historico
# ---------------------------------------------------------------------------
class FlagOffParity(Base):
    MODE = "off"

    def test_apagado_sin_clave_o_con_otra_cabecera_es_lo_de_siempre(self):
        results = [self.post("no-es-clave"), self.post("no-es-clave"), self.post(None), self.post(None)]

        self.assertEqual([r[0] for r in results], [200] * 4)
        self.assertEqual([sorted(r[1]) for r in results], [["message", "registro_id", "status"]] * 4)
        self.assertEqual(len(self.bq.rows), 4)
        self.assertTrue(all(q["job_id"] is None and q["location"] is None and q["job_retry"] is world.NOT_GIVEN and q["project"] is None and not q["extra"] for q in self.bq.queries))
        self.assertTrue(all("cm_fp" not in q["config"].labels for q in self.bq.queries))
        self.assertEqual((self.bq.get_job_calls, self.bq.dataset_calls), ([], []))
        self.assertEqual([kw.get("metadata") for _, _, kw in self.created_events()], [None] * 4)

    def test_apagado_sin_identidad_una_clave_nunca_se_escribe_ni_toca_bigquery(self):
        with mock.patch.object(settings, "idempotent_create_identity", ""):
            for _ in range(2):
                status, body, headers = self.post(new_key())

                self.assertEqual((status, body["detail"]["code"]), (503, "IDEMPOTENCY_DRAINING"))

        self.assertEqual((self.bq.rows, self.bq.queries, self.bq.jobs, self.bq.get_job_calls, self.bq.dataset_calls, self.bq.session_user_calls), ([], [], {}, [], [], 0))

    def test_apagado_con_identidad_resuelve_pero_nunca_escribe(self):
        status, body, _ = self.post(new_key())

        self.assertEqual((status, body["detail"]["code"]), (503, "IDEMPOTENCY_DRAINING"))
        self.assertEqual((self.bq.rows, self.bq.queries, self.bq.jobs, self.bq.session_user_calls), ([], [], {}, 0))
        self.assertEqual(self.status_of(new_key())[1]["operation"]["state"], "not_found")

    def test_apagado_sin_identidad_no_hay_consulta_de_estado_ni_capacidad(self):
        with mock.patch.object(settings, "idempotent_create_identity", ""):
            self.assertEqual((self.status_of(new_key())[0], self.bq.get_job_calls), (404, []))

        self.assertNotIn("capabilities", self.send("GET", "/catalogs/c1/schema")[1])

    def test_valor_por_omision_e_invalidos_equivalen_a_off(self):
        self.assertEqual((Settings.model_fields["idempotent_create"].default, Settings.model_fields["idempotent_create_location"].default), ("off", "US"))

        for value in ("", None, "enforce", "true", "1", "observe", "SECRETO-XY", 5):
            with self.subTest(value=value), mock.patch.object(settings, "idempotent_create", value), mock.patch.dict(idem._warned, {"invalid_mode": False}):
                if value in ("", None):
                    with self.assertNoLogs(idem.logger):
                        self.assertFalse(idem.enabled())
                else:
                    with self.assertLogs(idem.logger, "WARNING") as logs:
                        self.assertFalse(idem.enabled())
                        self.assertFalse(idem.enabled())

                    self.assertEqual(len(logs.output), 1)
                    self.assertNotIn("SECRETO-XY", logs.output[0])


class FlagOnCompatibility(Base):
    def test_sin_cabecera_en_on_es_428_y_no_escribe_ni_consulta(self):
        for _ in range(2):
            status, body, _ = self.post(None)

            self.assertEqual((status, body["detail"]["code"], body["detail"]["retryable"]), (428, "IDEMPOTENCY_KEY_REQUIRED", False))

        self.assertEqual((self.bq.rows, self.bq.queries, self.bq.get_job_calls, self.bq.dataset_calls, self.created_events()), ([], [], [], [], []))

    def test_sin_cabecera_sin_permiso_sigue_siendo_403(self):
        self.actor = ACTORS["VIEWER"]

        self.assertEqual(self.post(None)[0], 403)

    def test_el_sql_y_los_parametros_son_los_mismos_con_y_sin_clave(self):
        with mock.patch.object(settings, "idempotent_create", "off"):
            self.post(None)

        self.post(new_key())
        plain, keyed = self.bq.inserts()
        names = lambda q: [(p.name, p.type_) for p in q["config"].query_parameters]

        self.assertEqual((plain["sql"], names(plain)), (keyed["sql"], names(keyed)))
        self.assertEqual(plain["config"].maximum_bytes_billed, keyed["config"].maximum_bytes_billed)
        self.assertEqual({k: v for k, v in keyed["config"].labels.items() if k != "cm_fp"}, plain["config"].labels)

    def test_capacidad_solo_en_catalogos_normales(self):
        self.assertEqual(self.send("GET", "/catalogs/c1/schema")[1]["capabilities"], {"idempotent_create": True})

        with mock.patch.object(routes.catalog_vigencia, "is_historic", return_value=True):
            self.assertNotIn("capabilities", self.send("GET", "/catalogs/c1/schema")[1])

    def test_historico_ignora_la_cabecera(self):
        temporal = mock.Mock()
        temporal.create_entity.return_value = {"status": "ok", "entidad_id": "e1", "registro_id": "r1", "version": 1}

        with mock.patch.object(routes.catalog_vigencia, "is_historic", return_value=True), mock.patch.object(routes, "temporal_service", temporal), \
                mock.patch.object(routes, "audit_temporal_success"):
            for key in (new_key(), "no-es-clave", None):
                status, body, _ = self.post(key)
                self.assertEqual((status, body), (200, temporal.create_entity.return_value))

            self.assertEqual(self.status_of(new_key())[0], 404)

        self.assertEqual(temporal.create_entity.call_count, 3)
        self.assertEqual((self.bq.queries, self.bq.get_job_calls), ([], []))


# ---------------------------------------------------------------------------
# 9) CORS, logs de acceso, arranque y contrato de la libreria
# ---------------------------------------------------------------------------
class Edges(Base):
    def test_preflight_admite_la_cabecera_y_expone_retry_after(self):
        origin = settings.cors_origins_list[0]
        status, _, headers = self.send("OPTIONS", "/catalogs/c1/records", extra=[("origin", origin), ("access-control-request-method", "POST"),
                                                                                 ("access-control-request-headers", "authorization,content-type,idempotency-key")])

        self.assertEqual(status, 200)
        self.assertIn("idempotency-key", headers["access-control-allow-headers"].lower())
        self.bq.plan = ["running"]
        status, _, headers = self.send("POST", "/catalogs/c1/records", key=new_key(), body={"NOMBRE": "a"}, extra=[("origin", origin)])

        self.assertEqual(status, 202)
        self.assertIn("retry-after", headers["access-control-expose-headers"].lower())

    def test_el_log_de_acceso_no_registra_la_clave(self):
        key = new_key()
        path = f"/catalogs/c1/record-operations/{key}"

        for query in ("", "?search=x"):
            record = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:1", "GET", path + query, "1.1", 200), None)
            self.assertTrue(QueryStringRedactionFilter().filter(record))
            self.assertNotIn(key, record.getMessage())
            self.assertIn("/record-operations/<clave>", record.getMessage())

        odd = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, f'"GET {path} HTTP/1.1" 200', None, None)
        QueryStringRedactionFilter().filter(odd)

        self.assertNotIn(key, odd.getMessage())


class LibraryContract(unittest.TestCase):
    """La libreria REAL instalada (sin red): lo que el diseno da por hecho."""

    def test_con_job_id_propio_el_conflicto_se_propaga_sin_recuperar_el_job(self):
        client = mock.Mock(project="proj", default_query_job_config=None)
        client._call_api.side_effect = Conflict("Already Exists")

        with self.assertRaises(Conflict):
            _job_helpers.query_jobs_insert(client, "INSERT INTO t VALUES (1)", None, "cm_ins_v1_x_a1", None, "US", "proj", None, None, None)

        client.get_job.assert_not_called()
        sent = client._call_api.call_args.kwargs["data"]["jobReference"]

        self.assertEqual((sent["jobId"], sent["location"], client._call_api.call_count), ("cm_ins_v1_x_a1", "US", 1))

    def test_job_retry_none_no_avisa_y_el_valor_por_omision_si(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _job_helpers.validate_job_retry("job", None)

            with self.assertRaises(FutureWarning):
                _job_helpers.validate_job_retry("job", DEFAULT_JOB_RETRY)


class StartupModeLog(unittest.TestCase):
    LINE = "idempotent_create_startup mode="

    def boot(self, value):
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("IDEMPOTENT_CREATE", "AUDIT_RECONCILE", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_SERVICE_ACCOUNT_JSON")}
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(BACKEND), env.get("PYTHONPATH"))))

        if value is not None:
            env["IDEMPOTENT_CREATE"] = value

        if value and value.strip().lower() == "on":
            env["AUDIT_RECONCILE"] = "hourly"                # "on" no arranca sin conciliacion

        with tempfile.TemporaryDirectory() as no_credentials:
            env.update({"CLOUDSDK_CONFIG": no_credentials, "NO_GCE_CHECK": "true"})
            result = subprocess.run([sys.executable, "-W", "ignore", "-c", _ISOLATED_BOOT], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)

        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("ISOLATION client_built=1 client_calls=0 credentials=0 network=0", result.stdout.splitlines())

        return result.stdout + result.stderr

    def test_modo_efectivo_una_vez_por_arranque(self):
        for value, mode in ((None, "off"), ("off", "off"), (" ON ", "on"), ("SECRETO-XY", "off")):
            with self.subTest(value=value):
                output = self.boot(value)
                lines = [line for line in output.splitlines() if self.LINE in line]

                self.assertEqual(len(lines), 1, output)
                self.assertTrue(lines[0].endswith(self.LINE + mode), lines[0])
                self.assertNotIn("SECRETO-XY", output)
                self.assertEqual(output.count("idempotent_create_invalid_mode"), 1 if value == "SECRETO-XY" else 0)


if __name__ == "__main__":
    unittest.main()

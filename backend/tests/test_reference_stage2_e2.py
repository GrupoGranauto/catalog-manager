"""CAT-LOOKUP etapa 2 + E2: el alta protegida es UN script transaccional enviado con el job_id determinista (CL-19 simulado). Sin red.

Cubre: reconocimiento del escritor SCRIPT, clasificacion (exito / rollback confirmado / desconocido), perdida de respuesta, rechazo estable sin crear otro job, intento n+1 solo tras
fallo confirmado, destino del sello/cierre leido de la estructura del script, y que E2 apagado/drain/encendido conservan la misma guarda.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from reference_stage2_world import StageTwoBase, cid

from app.config import settings
from app.services import record_idempotency as ri
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.bq_policy import OP_RECORD_INSERT, safe_label_value
from app.services.catalog_service import catalog_service

IDENTITY = "app-sa@proj.test"
O = cid(1)
FP = "a" * 60
TARGET = "proj-sim.ds_sim.t_1"


def script_text(op="insert", target=TARGET):
    return f'{rg.PLAN_MARK}{{"v":1,"op":"{op}","catalog":"{O}","target":"{target}","steps":[]}}\nBEGIN TRANSACTION;\nCOMMIT TRANSACTION;\n'


def job(operation, attempt=1, *, error=None, state="DONE", statement="SCRIPT", txn=True, affected=None, query=None):
    labels = {"operation": OP_RECORD_INSERT, ri.FINGERPRINT_LABEL: FP, "catalog": safe_label_value(operation.catalog_id)}

    if txn:
        labels[rg.TXN_LABEL] = "1"

    return SimpleNamespace(
        job_id=operation.job_id(attempt), project=settings.google_cloud_project, location="US", job_type="query", user_email=IDENTITY, labels=labels,
        statement_type=statement, state=state, error_result=error, num_dml_affected_rows=affected, query=query or script_text(),
    )


class E2Base(unittest.TestCase):
    def setUp(self):
        self.operation = ri.Operation(O, "u-1", "1733300000000.4f1c2a0e-5b7d-4c39-9a4e-2d8f1b6c7e90")
        for patcher in (
            mock.patch.object(ri, "job_identity", lambda: IDENTITY),
            mock.patch.object(ri, "job_location", lambda: "US"),
            mock.patch.object(ri, "_sleep", lambda *_: None),
            mock.patch.object(ri, "parse_key", lambda *a, **k: (self.operation.key, False)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


class Classification(E2Base):
    def test_exito_rollback_y_desconocido(self):
        self.assertEqual(ri.job_outcome(job(self.operation, affected=3)), "succeeded")          # filas de controles y reservas no cuentan
        self.assertEqual(ri.job_outcome(job(self.operation, error={"reason": "invalidQuery", "message": rk.REFERENCE_KEY_NOT_FOUND})), "failed")
        self.assertEqual(ri.job_outcome(job(self.operation, error={"reason": "backendError", "message": "Transaction is aborted due to concurrent update"})), "failed")
        self.assertEqual(ri.job_outcome(job(self.operation, error={"reason": "stopped", "message": "Job cancelled"})), "unknown")
        self.assertEqual(ri.job_outcome(job(self.operation, state="RUNNING")), "running")

    def test_escritor_script_solo_con_la_etiqueta_de_transaccion(self):
        self.assertEqual(ri.inspect_job(job(self.operation), self.operation, self.operation.job_id(1)), "writer")
        self.assertIsNone(ri.inspect_job(job(self.operation, txn=False), self.operation, self.operation.job_id(1)))

    def test_destino_del_alta_desde_la_estructura_y_terminal_sin_mirar_filas(self):
        self.assertEqual(ri._insert_target(job(self.operation)), TARGET)
        self.assertIsNone(ri._insert_target(job(self.operation, query=script_text(op="update"))))
        self.assertIsNone(ri._insert_target(job(self.operation, query=script_text(target="x`; DROP"))))
        self.assertTrue(ri._terminal_with_error(job(self.operation, error={"reason": "stopped"}, affected=2)))


class Execution(E2Base):
    def run_execute(self, submit, fetched):
        with mock.patch.object(ri, "_fetch", lambda job_id, retries=0: fetched.get(job_id)):
            return ri.execute(self.operation, FP, submit)

    def test_perdida_de_respuesta_con_alta_confirmada_no_crea_otro_job(self):
        sent = []

        def submit(job_id, location):
            sent.append(job_id)
            raise ConnectionError("respuesta perdida")

        outcome = self.run_execute(submit, {self.operation.job_id(1): job(self.operation)})

        self.assertEqual((outcome.state, sent), ("succeeded", [self.operation.job_id(1)]))

    def test_rechazo_de_referencias_se_informa_con_su_codigo_sin_reintentar(self):
        sent = []
        failed = job(self.operation, error={"reason": "invalidQuery", "message": f"Error: {rk.REFERENCE_KEY_INACTIVE}"})

        def submit(job_id, location):
            sent.append(job_id)
            raise RuntimeError("job fallido")

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_execute(submit, {self.operation.job_id(1): failed})

        self.assertEqual((caught.exception.code, sent), (rk.REFERENCE_KEY_INACTIVE, [self.operation.job_id(1)]))

    def test_aborto_es_409_y_la_repeticion_usa_el_intento_siguiente(self):
        aborted = job(self.operation, error={"reason": "invalidQuery", "message": "could not serialize access to table"})
        sent = []

        def first(job_id, location):
            sent.append(job_id)
            raise RuntimeError("abortado")

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.run_execute(first, {self.operation.job_id(1): aborted})

        self.assertEqual(caught.exception.code, rk.CATALOG_BUSY)

        # El cliente repite con la MISMA clave: a1 ya existe (Conflict) y esta confirmado sin escritura -> solo entonces se envia a2.
        from google.api_core.exceptions import Conflict

        def second(job_id, location):
            sent.append(job_id)

            if job_id == self.operation.job_id(1):
                raise Conflict("ya existe")

            return SimpleNamespace(result=lambda **k: None, **vars(job(self.operation, 2)))

        outcome = self.run_execute(second, {self.operation.job_id(1): aborted, self.operation.job_id(2): job(self.operation, 2)})

        self.assertEqual(outcome.state, "succeeded")
        self.assertEqual(sent, [self.operation.job_id(1), self.operation.job_id(1), self.operation.job_id(2)])

    def test_error_ambiguo_no_avanza_de_intento(self):
        ambiguous = job(self.operation, error={"reason": "stopped", "message": "cancelado"})

        def submit(job_id, location):
            raise RuntimeError("?")

        with self.assertRaises(ri.IdempotencyRejection) as caught:
            self.run_execute(submit, {self.operation.job_id(1): ambiguous})

        self.assertEqual(caught.exception.status_code, 503)


class PreparedScript(StageTwoBase):
    """El alta preparada para E2 es el script completo con su configuracion de job (parametros + etiqueta de transaccion); la misma guarda con E2 off/drain/on."""

    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave")

    def test_preparacion_para_el_envio_con_clave(self):
        insert = catalog_service.prepare_record_insert(O, {"clave": "Z1"}, "u-1", "r-keyed")
        config = insert["job_config"]()

        self.assertEqual(rg.plan_comment(insert["query"])["op"], "insert")
        self.assertEqual(config.labels.get(rg.TXN_LABEL), "1")
        self.assertTrue({"registro_id", "ref_key", "ref_fp"} <= {p.name for p in config.query_parameters})

    def test_misma_guarda_en_todos_los_modos_e2(self):
        for mode in ("off", "drain", "on"):
            with self.subTest(mode), mock.patch.object(settings, "idempotent_create", mode):
                self.assertEqual(ri.mode(), mode)
                insert = catalog_service.prepare_record_insert(O, {"clave": "Z1"}, "u-1", f"r-{mode}")
                self.assertIsNotNone(insert.get("guarded"))


if __name__ == "__main__":
    unittest.main()

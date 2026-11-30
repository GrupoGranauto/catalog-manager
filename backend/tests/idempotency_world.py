"""Ayuda de pruebas: BigQuery simulado, CON ESTADO, para el alta idempotente. Sin red ni credenciales.

ES UNA SIMULACION: no ejecuta SQL. Modela solo lo que E0 midio en DEV y lo que dice la documentacion de jobs:
  * un `job_id` no se repite DENTRO de una region (Conflict); el mismo id en otra region SI se acepta (por eso la region es fija);
  * un job fallido consume su `job_id` y no deja filas (una sola sentencia DML es atomica);
  * la fila existe solo cuando el job termina sin error.
Los comportamientos se programan en orden de CREACION de jobs (`plan`); sin programar, el job termina bien.
"""

import os
import threading
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import Conflict, NotFound

NOT_GIVEN = object()
JOBS_PROJECT = "proj-jobs"


class FakeJob:
    def __init__(self, world, job_id, location, labels, row):
        self.world, self.job_id, self.location, self.labels, self.row = world, job_id, location, dict(labels or {}), row
        self.state, self.error_result, self.num_dml_affected_rows = "RUNNING", None, None
        self.raise_on_result = None

    def finish(self):
        if self.state != "DONE":
            self.world.rows.append(self.row)
            self.state, self.num_dml_affected_rows = "DONE", 1

    def fail(self, reason):
        self.state, self.error_result = "DONE", {"reason": reason, "message": "fallo simulado"}

    def result(self, timeout=None, job_retry=NOT_GIVEN, **kwargs):
        self.world.result_calls.append((self.job_id, timeout, job_retry))

        if self.raise_on_result is not None:
            raise self.raise_on_result

        if self.state != "DONE":
            raise TimeoutError("el job sigue en curso")

        if self.error_result:
            raise RuntimeError("job fallido: " + self.error_result["reason"])

        return []


class FakeBigQuery:
    """Doble del `bigquery.Client` crudo (va ENVUELTO por el GovernedClient real)."""

    def __init__(self, dataset_location="US"):
        self.project = JOBS_PROJECT
        self.jobs, self.rows, self.plan = {}, [], []
        self.queries, self.get_job_calls, self.result_calls, self.dataset_calls = [], [], [], []
        self.dataset_location = dataset_location
        self.get_job_errors, self.dataset_error = [], None
        self.submit_errors = []                                  # el envio lanza esto SIN llegar a BigQuery (haya o no un job previo)
        self.lock = threading.RLock()

    def query(self, sql, job_config=None, job_id=None, location=None, project=None, job_retry=NOT_GIVEN, **kwargs):
        with self.lock:
            self.queries.append({"sql": sql, "config": job_config, "job_id": job_id, "location": location, "project": project, "job_retry": job_retry, "extra": kwargs})
            params = {p.name: p.value for p in job_config.query_parameters}

            if job_id is None:                                   # camino sin clave (cliente actual)
                self.rows.append(params)
                job = FakeJob(self, None, location, job_config.labels, params)
                job.state, job.num_dml_affected_rows = "DONE", 1
                return job

            if self.submit_errors:
                raise self.submit_errors.pop(0)

            if (location, job_id) in self.jobs:
                raise Conflict("Already Exists: Job " + job_id)

            behaviour = self.plan.pop(0) if self.plan else "ok"

            if behaviour == "not_created":                        # corte antes de que BigQuery reciba el job
                raise ConnectionError("sin conexion")

            job = self.jobs[(location, job_id)] = FakeJob(self, job_id, location, job_config.labels, params)

            if behaviour == "ok":
                job.finish()
            elif behaviour.startswith("fail:"):
                job.fail(behaviour.split(":", 1)[1])
            elif behaviour == "lost_response":                    # se creo y escribio, pero la respuesta se perdio
                job.finish()
                raise ConnectionError("respuesta perdida")
            elif behaviour == "result_lost":                      # el envio responde; esperar el resultado falla
                job.finish()
                job.raise_on_result = ConnectionError("respuesta perdida")
            elif behaviour == "accepted_then_conflict":           # reintento HTTP de la libreria: jobs.insert llega dos veces
                job.finish()
                raise Conflict("Already Exists: Job " + job_id)
            elif behaviour.startswith("resent_after_fail:"):      # reintento HTTP de la libreria: el job se creo y fallo; el reenvio recibe Conflict
                job.fail(behaviour.split(":", 1)[1])
                raise Conflict("Already Exists: Job " + job_id)
            elif behaviour != "running":
                raise AssertionError(behaviour)

            return job

    def get_job(self, job_id, project=None, location=None, **kwargs):
        with self.lock:
            self.get_job_calls.append((job_id, project, location))

            if self.get_job_errors:
                error = self.get_job_errors.pop(0)

                if error is not None:
                    raise error

            job = self.jobs.get((location, job_id))

            if job is None:
                raise NotFound("Not found: Job " + job_id)

            return job

    def get_dataset(self, ref, *args, **kwargs):
        self.dataset_calls.append(ref)

        if self.dataset_error is not None:
            raise self.dataset_error

        return SimpleNamespace(location=self.dataset_location)

    def inserts(self):
        return [q for q in self.queries if q["sql"].strip().startswith("INSERT")]

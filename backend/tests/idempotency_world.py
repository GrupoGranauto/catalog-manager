"""Ayuda de pruebas: BigQuery simulado, CON ESTADO, para el alta idempotente. Sin red ni credenciales.

ES UNA SIMULACION: no ejecuta SQL. Distingue por su texto y etiquetas las consultas de la app (alta, sello, identidad, comprobacion de fila, auditoria, lecturas de la conciliacion y turno).
Modela solo lo que E0/E2-2 midieron en DEV y lo que dice la documentacion de jobs:
  * un `job_id` no se repite DENTRO de una region (Conflict); el mismo id en otra region SI se acepta (por eso la region es fija);
  * un job fallido consume su `job_id` y no deja filas (una sola sentencia DML es atomica);
  * la fila existe solo cuando el job termina sin error.
Los comportamientos se programan en orden de CREACION de jobs (`plan`); sin programar, el job termina bien.
"""

import os
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import Conflict, NotFound

NOT_GIVEN = object()
JOBS_PROJECT = "proj-jobs"
IDENTITY = "app-sa@proj-jobs.test"


class FakeJob:
    def __init__(self, world, job_id, location, labels, row):
        self.world, self.job_id, self.location, self.labels, self.row = world, job_id, location, dict(labels or {}), row
        self.state, self.error_result, self.num_dml_affected_rows = "RUNNING", None, None
        self.raise_on_result = None
        self.project, self.job_type, self.user_email, self.query, self.statement_type = JOBS_PROJECT, "query", world.identity, "", "INSERT"
        self.kind, self.result_rows = "insert", []            # insert | seal | audit | read
        self.query_parameters = []

    def finish(self):
        if self.state != "DONE":
            if self.kind == "insert":
                self.world.add_row(self.row, self.query)
            elif self.kind in ("audit", "seal"):              # el sello ES el INSERT de su evento de auditoria
                self.world.audit_rows.append(self.row)

            self.state = "DONE"
            self.num_dml_affected_rows = 1 if self.kind in ("insert", "audit", "seal") else None

    def fail(self, reason):
        self.state, self.error_result = "DONE", {"reason": reason, "message": "fallo simulado"}

    def result(self, timeout=None, job_retry=NOT_GIVEN, **kwargs):
        if self.kind == "insert":
            self.world.result_calls.append((self.job_id, timeout, job_retry))

        if self.raise_on_result is not None:
            raise self.raise_on_result

        if self.state != "DONE":
            raise TimeoutError("el job sigue en curso")

        if self.error_result:
            raise RuntimeError("job fallido: " + self.error_result["reason"])

        return self.result_rows


class FakeBigQuery:
    def get_table(self, ref, *args, **kwargs):
        # CAT-LOOKUP etapa 2: cada escritura comprueba si la metadata de llaves esta migrada; este doble representa metadata SIN migrar.
        from google.api_core.exceptions import NotFound

        raise NotFound(ref)

    """Doble del `bigquery.Client` crudo (va ENVUELTO por el GovernedClient real)."""

    def __init__(self, dataset_location="US"):
        self.project = JOBS_PROJECT
        self.jobs, self.rows, self.plan = {}, [], []
        self.queries, self.get_job_calls, self.result_calls, self.dataset_calls = [], [], [], []
        self.dataset_location = dataset_location
        self.get_job_errors, self.dataset_error = [], None
        self.submit_errors = []                                  # el envio lanza esto SIN llegar a BigQuery (haya o no un job previo)
        self.lock = threading.RLock()
        self.identity = IDENTITY
        self.job_project = None
        self.audit_rows, self.audit_plan, self.seal_plan = [], [], []
        self.row_checks, self.row_check_error, self.session_user_calls, self.session_error = [], None, 0, None
        self.before_submit = None                              # gancho(clase, job_id): permite forzar el ORDEN de una carrera justo antes de jobs.insert
        self.dataset_locations = {}                            # region por referencia 'proyecto.dataset' (si no, dataset_location)
        self.catalog_rows, self.claims = [], []
        self.row_tables, self.row_times = {}, {}               # registro_id -> tabla y fecha_creacion (no son parametros del INSERT)
        self.audit_read_error, self.table_errors, self.reads = None, set(), []
        self.deletes = []
        self.read_billed = {}                                   # clase de lectura -> bytes que informa el job (si no, no se mide)
        self.created_ago = timedelta(0)                        # antiguedad que tendran las filas que se escriban

    def add_row(self, row, sql):
        self.rows.append(row)

        if "registro_id" in row:
            parts = sql.split("`")
            self.row_tables[row["registro_id"]] = parts[1] if len(parts) > 1 else None
            self.row_times[row["registro_id"]] = datetime.now(timezone.utc) - self.created_ago

    @staticmethod
    def kind_of(sql, labels=None):
        text = sql.strip()

        if "SESSION_USER()" in text:
            return "identity"

        if text.startswith("SELECT 'cm_reconcile'"):
            return "claim"

        if text.startswith("SELECT COUNT(*) AS total FROM"):
            return "auditverify" if "= @auditoria_id" in text else "rowcheck"

        if text.startswith("SELECT catalogo_id, registro_id FROM") and ".auditoria`" in text:
            return "created"

        if text.startswith("SELECT * FROM") and ".catalogos`" in text:
            return "catalogs"

        if text.startswith("SELECT registro_id"):
            return "keyedrows"

        if text.startswith("DELETE FROM"):
            return "delete"

        if text.startswith("INSERT INTO") and ".auditoria`" in text:
            return "seal" if (labels or {}).get("cm_seal") else "audit"

        return "insert"

    @staticmethod
    def params_of(job_config):
        return {p.name: (p.values if hasattr(p, "values") else p.value) for p in job_config.query_parameters}

    def _lecture(self, kind, sql, job_config):
        """Lecturas de auditoria, de la conciliacion y del borrado protegido."""

        params = self.params_of(job_config)
        self.reads.append({"kind": kind, "sql": sql, "config": job_config, "params": params})

        if kind == "catalogs":
            return self._read([dict(row) for row in self.catalog_rows])

        if kind in ("auditverify", "created"):
            if self.audit_read_error is not None:
                raise self.audit_read_error

            if kind == "auditverify":
                return self._read([{"total": sum(row["auditoria_id"] == params["auditoria_id"] for row in self.audit_rows)}])

            return self._read([
                {"catalogo_id": row["catalogo_id"], "registro_id": row["registro_id"]} for row in self.audit_rows
                if row["accion"] == params["accion"] and row["resultado"] == params["resultado"] and row["registro_id"] in params["registro_ids"]
            ])

        table = sql.split("`")[1]

        if table in self.table_errors:
            raise RuntimeError("tabla ilegible")

        found = []

        for row in self.rows:
            registro_id = row.get("registro_id")

            if registro_id is None or self.row_tables.get(registro_id) not in (None, table):
                continue

            created = self.row_times.get(registro_id)

            if "registro_id" in params and registro_id != params["registro_id"]:
                continue

            if "SUBSTR(registro_id, 15, 1) = '5'" in sql and registro_id[14:15] != "5":
                continue

            if "desde" in params and not (params["desde"] <= created <= params["hasta"]):
                continue

            found.append({"registro_id": registro_id, "creado_por": row.get("creado_por"), "fecha_creacion": created})

        self._billed_kind = kind

        return self._read(found)

    def _read(self, rows):
        job = FakeJob(self, None, None, {}, None)
        job.kind, job.state, job.result_rows = "read", "DONE", rows
        job.total_bytes_billed = self.read_billed.get(getattr(self, "_billed_kind", None))
        self._billed_kind = None

        return job

    def _create(self, kind, sql, job_config, job_id, location, plan):
        """jobs.insert de un sello o de un evento de auditoria. Un id repetido no consume el comportamiento programado."""

        if (location, job_id) in self.jobs:
            raise Conflict("Already Exists: Job " + job_id)

        behaviour = plan.pop(0) if plan else "ok"

        if behaviour == "not_created":
            raise ConnectionError("sin conexion")

        params = self.params_of(job_config)
        job = self.jobs[(location, job_id)] = FakeJob(self, job_id, location, job_config.labels, params)
        job.kind, job.query, job.statement_type = kind, sql, "INSERT"
        job.query_parameters = list(job_config.query_parameters)
        job.project = self.job_project or JOBS_PROJECT

        if behaviour in ("ok", "lost_response"):
            job.finish()
        elif behaviour.startswith("fail:"):
            job.fail(behaviour.split(":", 1)[1])
        elif behaviour == "stopped_committed":                # termino con error ambiguo pero la fila SI quedo
            job.finish()
            job.error_result, job.num_dml_affected_rows = {"reason": "stopped", "message": "fallo simulado"}, None
        elif behaviour != "running":
            raise AssertionError(behaviour)

        if behaviour == "lost_response":
            raise ConnectionError("respuesta perdida")

        return job

    def query(self, sql, job_config=None, job_id=None, location=None, project=None, job_retry=NOT_GIVEN, **kwargs):
        kind = self.kind_of(sql, getattr(job_config, "labels", None))

        if self.before_submit is not None and job_id is not None:
            self.before_submit(kind, job_id)                   # fuera del candado

        with self.lock:
            if kind == "identity":
                self.session_user_calls += 1

                if self.session_error is not None:
                    raise self.session_error

                return self._read([{"who": self.identity}])

            if kind == "rowcheck":
                target, column = sql.split("`")[1], sql.split("`")[3]
                params = self.params_of(job_config)
                self.row_checks.append(target)

                if self.row_check_error is not None:
                    raise self.row_check_error

                stored = self.audit_rows if target.endswith(".auditoria") else self.rows

                return self._read([{"total": sum(row.get(column) == params["id"] for row in stored)}])

            if kind in ("auditverify", "created", "catalogs", "keyedrows"):
                return self._lecture(kind, sql, job_config)

            if kind == "delete":
                target = self.params_of(job_config)["registro_id"]
                self.deletes.append(target)
                before = len(self.rows)
                self.rows[:] = [row for row in self.rows if row.get("registro_id") != target]
                job = self._read([])
                job.num_dml_affected_rows = before - len(self.rows)
                return job

            if kind == "claim":
                if job_id in self.claims:
                    raise Conflict("Already Exists: Job " + job_id)

                self.claims.append(job_id)
                return self._read([{"cm_reconcile": "cm_reconcile"}])

            if kind in ("seal", "audit"):
                entry = {"kind": kind, "sql": sql, "config": job_config, "job_id": job_id, "location": location, "project": project, "job_retry": job_retry, "extra": kwargs}
                self.queries.append(entry)
                plan = self.seal_plan if kind == "seal" else self.audit_plan

                self.job_project = project
                return self._create(kind, sql, job_config, job_id, location, plan)

            self.queries.append({"kind": kind, "sql": sql, "config": job_config, "job_id": job_id, "location": location, "project": project, "job_retry": job_retry, "extra": kwargs})
            params = self.params_of(job_config)

            if job_id is None:                                   # camino sin clave (cliente actual)
                self.add_row(params, sql)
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
            job.query = sql
            job.project = project or JOBS_PROJECT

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

        return SimpleNamespace(location=self.dataset_locations.get(ref, self.dataset_location))

    def writers(self):
        """Jobs de ALTA existentes (no sellos ni auditoria)."""

        return {key: job for key, job in self.jobs.items() if job.kind == "insert"}

    def inserts(self):
        """Envios de ALTAS (no sellos ni auditoria)."""

        return [q for q in self.queries if q["kind"] == "insert" and q["sql"].strip().startswith("INSERT")]

    def seals(self):
        return [q for q in self.queries if q["kind"] == "seal"]

    def sealed_ids(self):
        return sorted(job_id for (_, job_id), job in self.jobs.items() if job.kind == "seal")

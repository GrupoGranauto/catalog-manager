"""CAT-OBJETIVOS: autopruebas de la ventana DEV con clientes FICTICIOS. No abre conexiones ni ejecuta nada en BigQuery."""

import json
import re
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from google.api_core.exceptions import NotFound  # noqa: E402
from google.cloud import bigquery  # noqa: E402

import dev_objective_plans_guard as guard_mod  # noqa: E402
import dev_objective_plans_run as run_mod  # noqa: E402
import migrate_objective_plans as migration  # noqa: E402
from app.config import settings  # noqa: E402
from app.services import objective_plan_repository as repository  # noqa: E402
from app.services import objective_plan_service as service_mod  # noqa: E402
from test_objective_plan_security import MemoryRepo  # noqa: E402

PREFIX = "base-maestra-gn.catalog_manager_dev"
USER = run_mod.PEOPLE["ana"]


class BytesRejected(Exception):
    errors = [{"reason": "bytesBilledLimitExceeded"}]


class FakeClient:
    """Cliente ficticio: anota lo enviado y factura el minimo (10 MiB por tabla y sentencia; DDL, nada).

    Las horas son inventadas: la publicacion confirma a +publish_after y lo demas a +20 s. `serial=True` hace que cada trabajo empiece cuando termino el anterior.
    """

    def __init__(self, enforce=True, serial=False, publish_after=10):
        self.tables, self.datasets, self.lose = {}, {}, []      # lo que existe; `lose` = borrados cuya respuesta se pierde (se aplican igual)
        self.sent, self.calls, self.jobs, self.kwargs = [], [], {}, []
        self.enforce, self.serial, self.publish_after = enforce, serial, publish_after
        self.failing, self._clock, self._lock = None, datetime(2030, 1, 1, tzinfo=timezone.utc), threading.Lock()

    def query(self, sql, job_config=None, **kwargs):
        with self._lock:
            self.sent.append((sql, job_config, kwargs.get("job_retry", "por defecto")))
            self.kwargs.append(kwargs)

            if self.failing and self.failing(sql, job_config):
                raise RuntimeError("fallo ficticio")

            options = job_config.script_options
            rejected = self.enforce and options is not None and int(options.statement_byte_budget) < guard_mod.TABLE_MINIMUM
            start = datetime.now(timezone.utc) if not self.serial else self._clock
            end = start + timedelta(seconds=self.publish_after if "@publicador" in sql else 20)

            if self.serial:
                self._clock = end + timedelta(seconds=1)

            created = re.match(r"CREATE\s+(?:TABLE|VIEW)\s+(?:IF NOT EXISTS\s+)?`([^`]+)`", sql.lstrip())

            if created:
                self.tables.setdefault(created.group(1), datetime.now(timezone.utc))

            billed = 0 if rejected or sql.lstrip().startswith("CREATE") else sum(guard_mod.billable(sql)) * guard_mod.TABLE_MINIMUM
            rows = [{"total": 0}] if "COUNT(*) AS total" in sql else []

            def result(*args, **kw):
                if rejected:
                    raise BytesRejected("Query exceeded limit for bytes billed")

                return rows

            job = SimpleNamespace(result=result, done=lambda **kw: True, total_bytes_billed=billed, job_id=f"job-{len(self.sent)}", started=start, ended=end,
                                  num_dml_affected_rows=1, state="DONE", error_result={"reason": "bytes"} if rejected else None)
            self.jobs[job.job_id] = job

            return job

    def _read(self, store, reference):
        if reference.split(".")[-1] in ("usuarios", "usuario_organizacion", "organizaciones", "catalog_manager_dev"):
            return SimpleNamespace(num_bytes=1000, created=datetime(2020, 1, 1, tzinfo=timezone.utc), location="US")

        if reference not in store:
            raise NotFound("no existe")

        return SimpleNamespace(num_bytes=0, created=store[reference], location="US")

    def _delete(self, store, name, reference):
        self.calls.append((name, (reference,)))
        store.pop(reference, None)

        if reference in self.lose:
            self.lose.remove(reference)
            raise TimeoutError("respuesta perdida")

    def get_table(self, reference, **kwargs):
        return self._read(self.tables, reference)

    def get_dataset(self, reference, **kwargs):
        return self._read(self.datasets, reference)

    def create_dataset(self, dataset, **kwargs):
        reference = f"{dataset.project}.{dataset.dataset_id}"
        self.calls.append(("create_dataset", (reference,)))
        self.datasets[reference] = datetime.now(timezone.utc)
        return SimpleNamespace(created=self.datasets[reference])

    def delete_table(self, reference, **kwargs):
        self._delete(self.tables, "delete_table", reference)

    def delete_dataset(self, reference, **kwargs):
        self._delete(self.datasets, "delete_dataset", reference)

    def list_jobs(self, parent_job=None, **kwargs):
        parent = self.jobs[parent_job]
        return [SimpleNamespace(statement_type="COMMIT_TRANSACTION", started=parent.started, ended=parent.ended, error_result=parent.error_result)]

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args))
            return []

        return call


class Base(unittest.TestCase):
    client_options = {}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "libro.json"
        self.ledger = guard_mod.Ledger(self.path)
        self.addCleanup(self.ledger.close)
        self.client = FakeClient(**self.client_options)
        self.guard = self.make_guard()
        self.guard.use("R")

    def make_guard(self, **kwargs):
        return guard_mod.GuardedClient(self.client, self.ledger, guard_mod.ACCOUNT, bigquery.QueryJobConfig, script_options=bigquery.ScriptOptions,
                                       pause=lambda seconds: None, **kwargs)

    def config(self, **parameters):
        return bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter(k, "STRING", v) for k, v in parameters.items()])

    def assertStops(self, sql, **parameters):
        sent = len(self.client.sent)

        with self.assertRaises(guard_mod.Stop, msg=sql):
            self.guard.query(sql, job_config=self.config(**parameters))

        self.assertEqual(len(self.client.sent), sent, "no debe enviarse")


HEADERS, EVENTS, USERS = (f"`{PREFIX}.{name}`" for name in ("objective_plan_headers", "objective_plan_events", "usuarios"))
SELECT = f"SELECT 1 FROM {HEADERS}"
SCRIPT = f"BEGIN TRANSACTION; UPDATE {HEADERS} SET a = 1 WHERE TRUE; INSERT INTO {EVENTS} (a) VALUES (1); COMMIT TRANSACTION;"


class Guards(Base):
    def test_solo_la_identidad_autorizada_y_sin_otros_metodos(self):
        with self.assertRaises(guard_mod.Stop):
            guard_mod.GuardedClient(self.client, self.ledger, "otra@grupogranauto.mx", bigquery.QueryJobConfig)

        for name in ("insert_rows_json", "load_table_from_json", "update_dataset", "copy_table", "set_iam_policy", "list_datasets", "get_job", "cancel_job"):
            with self.assertRaises(guard_mod.Stop):
                getattr(self.guard, name)

        self.assertEqual(self.client.calls, [])

    def test_fuera_de_los_destinos_autorizados(self):
        for ref in ("base-maestra-gn.catalog_manager.usuarios", "base-maestra-gn.int_objetivos.t", "base-maestra-gn.raw_catalogos_dev.t",
                    "gasme-bi.catalog_manager_dev.usuarios", f"{PREFIX}.catalogos", f"{PREFIX}.objective_plan_otra", "catalog_manager_dev.usuarios"):
            self.assertStops(f"SELECT 1 FROM `{ref}`")

    def test_sentencias_no_permitidas_o_no_verificables(self):
        for sql in (f"DROP TABLE {HEADERS}", f"ALTER TABLE {HEADERS} ADD COLUMN x STRING", f"TRUNCATE TABLE {HEADERS}", "GRANT `roles/x` ON SCHEMA y TO 'z'",
                    f"MERGE {HEADERS} USING {HEADERS} ON TRUE WHEN MATCHED THEN DELETE", "SELECT 1 FROM catalog_manager.usuarios",
                    f"SELECT 1 FROM {HEADERS} JOIN otra ON TRUE", "SELECT 1", f"{SELECT}; SELECT 1 FROM base-maestra-gn.catalog_manager.x"):
            self.assertStops(sql)

    def test_tablas_compartidas_solo_filas_sinteticas(self):
        self.guard.script_limit_accredited = True
        ok = f"UPDATE {USERS} SET activo = FALSE WHERE usuario_id = @usuario_id"

        self.assertStops(ok, usuario_id="persona-real")
        self.assertStops(ok)                                                          # sin parametro de identidad
        self.assertStops(f"UPDATE {USERS} SET activo = FALSE WHERE TRUE", usuario_id=USER)
        self.assertStops(f"DELETE FROM {USERS} WHERE activo = TRUE", usuario_id=USER)
        self.assertStops(f"BEGIN TRANSACTION; {ok}; DELETE FROM {USERS} WHERE usuario_id = @id; COMMIT TRANSACTION;", usuario_id=USER, id="real")
        self.assertStops(f"DELETE FROM `{PREFIX}.auditoria` WHERE usuario_id = @usuario_id", usuario_id=USER)
        self.assertStops(f"INSERT INTO `{PREFIX}.auditoria` (usuario_id) VALUES (@usuario_id)", usuario_id="persona-real")
        self.assertStops(f"CREATE TABLE IF NOT EXISTS {USERS} (a STRING)")
        self.guard.query(ok, job_config=self.config(usuario_id=USER))

    def test_cada_fila_de_auditoria_queda_contada(self):
        sql = f"INSERT INTO `{PREFIX}.auditoria` (auditoria_id, usuario_id, organizacion_id) VALUES (@auditoria_id, @usuario_id, @organizacion_id)"
        self.guard.query(sql, job_config=self.config(auditoria_id="a-1", usuario_id=USER, organizacion_id=run_mod.ORGANIZATION)).result()
        self.client.failing = lambda *a: True

        with self.assertRaises(RuntimeError):
            self.guard.query(sql, job_config=self.config(auditoria_id="a-2", usuario_id=USER, organizacion_id=run_mod.ORGANIZATION))

        self.assertEqual([(row["auditoria_id"], row["estado"]) for row in self.ledger.data["auditoria_residual"]], [("a-1", "escrita"), ("a-2", "incierto")])

    def test_crear_y_borrar_solo_lo_propio(self):
        plans = bigquery.Dataset("base-maestra-gn.int_objetivos_dev")

        with self.assertRaises(guard_mod.Stop):
            self.guard.create_dataset(plans)                                           # fuera del bloque M

        self.guard.use("M")

        for other in ("base-maestra-gn.int_objetivos", "base-maestra-gn.catalog_manager_dev"):
            with self.assertRaises(guard_mod.Stop):
                self.guard.create_dataset(bigquery.Dataset(other))

        self.guard.create_dataset(plans)
        self.guard.query(f"CREATE TABLE IF NOT EXISTS {HEADERS} (a STRING)").result()
        self.guard.use("G")

        for reference in (f"{PREFIX}.usuarios", f"{PREFIX}.objective_plan_events"):
            with self.assertRaises(guard_mod.Stop):
                self.guard.delete_table(reference)

        with self.assertRaises(guard_mod.Stop):
            self.guard.delete_dataset("base-maestra-gn.catalog_manager_dev")

        self.guard.delete_table(f"{PREFIX}.objective_plan_headers")
        self.guard.delete_dataset("base-maestra-gn.int_objetivos_dev")
        self.assertEqual([name for name, _ in self.client.calls], ["create_dataset", "delete_table", "delete_dataset"])

    def test_una_creacion_de_dataset_cortada_queda_en_duda(self):
        self.guard.use("M")

        def cut(*a, **k):
            raise TimeoutError

        self.client.create_dataset = cut

        with self.assertRaises(TimeoutError):
            self.guard.create_dataset(bigquery.Dataset("base-maestra-gn.int_objetivos_dev"))

        self.assertEqual((self.ledger.data["datasets"], self.ledger.data["datasets_en_duda"]), ([], ["int_objetivos_dev"]))

    def test_un_solo_proceso_por_libro(self):
        with self.assertRaises(guard_mod.Stop):
            guard_mod.Ledger(self.path)


class Budget(Base):
    def test_limites_efectivos(self):
        self.addCleanup(guard_mod.use_phase, 1)

        for phase in guard_mod.CEILINGS:
            guard_mod.use_phase(phase)
            self.assertEqual(guard_mod.GLOBAL_CEILING, (1290, 15600, 135))
            self.assertEqual(tuple(guard_mod.limit(None, i) for i in range(3)), (1032, 12480, 95))
            self.assertEqual(guard_mod.CEILING["G"], (60, 600, 40))

            for i in range(3):                                                         # lo normal nunca llega a la reserva
                self.assertLessEqual(guard_mod.limit(None, i), guard_mod.GLOBAL_CEILING[i] - guard_mod.CEILING["G"][i])

    def test_la_reserva_de_limpieza_sobrevive_al_agotamiento_en_las_tres_dimensiones(self):
        def fill():                                                                    # los demas bloques, al limite global efectivo
            self.ledger.data["bloques"] = {"N": {"sentencias": guard_mod.limit(None, 0), "metadatos": guard_mod.limit(None, 2), "detenido": None}}
            self.ledger.data["trabajos"] = [{"bloque": "N", "mib": guard_mod.limit(None, 1)}]
            self.ledger.data["parada"] = None

        for attempt in (lambda: self.guard.query(SELECT), lambda: self.guard.get_table(f"{PREFIX}.usuarios")):
            fill()
            self.guard.use("A")

            with self.assertRaises(guard_mod.Stop):
                attempt()

        sentences, mib, metadata = guard_mod.CEILING["G"]
        self.guard.use("G")

        for index, extra in enumerate((sentences, mib, metadata)):
            self.guard.admit("limpieza entera", tuple(extra if i == index else 0 for i in range(3)))

        self.guard.query(SELECT).result()

    def test_un_caso_que_no_cabe_entero_no_se_inicia(self):
        for cost in ((guard_mod.limit("R", 0) + 1, 0, 0), (0, guard_mod.limit("R", 1) + 1, 0), (0, 0, guard_mod.limit("R", 2) + 1),
                     (0, 0, 0, guard_mod.POLL_CEILING)):
            self.ledger.data["bloques"], self.ledger.data["parada"] = {}, None

            with self.assertRaises(guard_mod.Stop, msg=cost):
                self.guard.admit("caso", cost)

        self.assertEqual(self.client.sent, [])

    def test_cada_envio_intento_sondeo_y_metadato_se_cuenta(self):
        self.guard.query(SELECT).result()
        self.client.failing = lambda *a: True

        with self.assertRaises(RuntimeError):
            self.guard.query(SELECT)

        self.guard.get_table(f"{PREFIX}.usuarios")
        block = self.ledger.block("R")
        self.assertEqual((block["sentencias"], block["metadatos"], self.ledger.data["sondeos"]), (2, 1, 2))
        self.assertEqual(self.ledger.used(1, "R"), 10 + 64)                            # el intento fallido conserva su reserva
        self.assertEqual([(k["retry"], k["job_retry"]) for k in self.client.kwargs], [(None, None)] * 2)

    def test_sondeos_agotados_y_trabajo_que_no_termina(self):
        job = self.guard.query(SELECT)
        job._job.done = lambda **k: False

        with self.assertRaises(guard_mod.Stop):
            job.result()

        self.assertEqual(self.ledger.data["sondeos"], guard_mod.POLLS_PER_JOB)
        self.ledger.data["sondeos"] = guard_mod.POLL_CEILING - guard_mod.POLL_RESERVE

        with self.assertRaises(guard_mod.Stop):
            self.guard._poll()

        self.guard.use("G")
        self.guard._poll()

    def test_parada_al_80_por_ciento_del_bloque_y_la_limpieza_sigue(self):
        self.ledger.block("R")["sentencias"] = guard_mod.limit("R", 0)

        self.assertStops(SELECT)
        self.assertStops(SELECT)
        self.guard.use("G")
        self.guard.query(SELECT).result()

    def test_parada_de_ventana(self):
        late = self.make_guard(clock=lambda: datetime.now() + timedelta(hours=3))
        late.use("I")

        with self.assertRaises(guard_mod.Stop):
            late.query(SELECT)

        late.use("G")
        late.query(SELECT).result()


class Bytes(Base):
    def probes(self):
        return [(f"{SELECT}; {SELECT};", self.config()), (SCRIPT, self.config())]

    def test_sin_sonda_no_sale_ninguna_transaccion(self):
        self.assertStops(SCRIPT)
        self.guard.query(SELECT).result()
        self.assertEqual(self.client.sent[0][1].maximum_bytes_billed, guard_mod.QUERY_CAP)

    def test_con_la_sonda_rechazada_por_bigquery_se_habilitan_con_presupuesto_por_sentencia(self):
        self.guard.accredit_script_limit(self.probes())
        self.guard.query(SCRIPT).result()
        config = self.client.sent[-1][1]

        self.assertEqual(int(self.client.sent[0][1].script_options.statement_byte_budget), guard_mod.MIB)
        self.assertIs(self.client.sent[0][1].use_query_cache, False)
        self.assertEqual((int(config.script_options.statement_byte_budget), config.maximum_bytes_billed), (10 * guard_mod.MIB, 20 * guard_mod.MIB))

    def test_si_el_limite_no_se_aplica_se_bloquea_todo(self):
        self.client.enforce = False

        with self.assertRaises(guard_mod.Stop):
            self.guard.accredit_script_limit(self.probes())

        self.assertFalse(self.guard.script_limit_accredited)
        self.assertEqual(len(self.client.sent), 1)
        self.assertStops(SCRIPT)
        self.assertStops(SELECT)
        self.guard.use("G")
        self.guard.query(SELECT).result()

    def test_un_fallo_distinto_no_acredita(self):
        self.client.failing = lambda *a: True

        with self.assertRaises(guard_mod.Stop):
            self.guard.accredit_script_limit(self.probes())

        self.assertFalse(self.guard.script_limit_accredited)


class Concurrency(Base):
    def writer(self, table="objective_plan_headers"):
        def call():
            self.guard.query(f"UPDATE `{PREFIX}.{table}` SET a = 1 WHERE TRUE").result()
            return "OK"

        return call

    def test_solape_demostrado_con_las_horas_del_servidor(self):
        results, evidence = self.guard.race(self.writer(), self.writer("objective_plan_events"))

        self.assertEqual((results, evidence["solape"]), (["OK", "OK"], True))
        self.assertTrue(all(evidence["commit"]))

    def test_trabajos_en_serie_no_son_solape(self):
        self.client.serial = True

        self.assertIs(self.guard.race(self.writer(), self.writer())[1]["solape"], False)

    def test_si_un_lado_no_escribe_no_hay_evidencia(self):
        results, evidence = self.guard.race(self.writer(), lambda: "PLAN_FORBIDDEN")

        self.assertEqual((results[1], evidence["solape"]), ("PLAN_FORBIDDEN", None))

    def test_sin_solape_un_resultado_correcto_es_inconcluso_y_una_violacion_sigue_siendo_fallo(self):
        scenarios = run_mod.Scenarios(None, None)

        for overlap, ok, verdict in ((True, True, "OK"), (False, True, "INCONCLUSA"), (None, True, "INCONCLUSA"), (None, False, "FALLO")):
            scenarios.check("c", "e", "x", ok, {"solape": overlap})
            self.assertEqual(scenarios.results[-1]["veredicto"], verdict)

        self.assertEqual(run_mod.exit_code(scenarios.results[:1], []), 0)
        self.assertEqual(run_mod.exit_code(scenarios.results[:2], []), 2)
        self.assertEqual(run_mod.exit_code(scenarios.results, []), 1)
        self.assertEqual(run_mod.exit_code(scenarios.results[:1], ["algo"]), 1)


class Migration(Base):
    def test_cada_entorno_solo_toca_su_pareja(self):
        for environment, (control, plans) in migration.TARGETS.items():
            statements = migration.plan(environment) + migration.seeds(environment)
            migration.check_references(statements, environment)
            used = {ref.split(".")[1] for statement in statements for ref in migration._REFERENCE.findall(statement)}
            self.assertEqual(used, {control, plans})

        with self.assertRaises(SystemExit):
            migration.check_references(migration.plan("production"), "development")

        with self.assertRaises(SystemExit):
            migration.check_references(["SELECT 1 FROM `gasme-bi.catalog_manager_dev.t`"], "development")

    def test_entorno_explicito_para_escribir(self):
        self.assertEqual(migration.environment_for(["x"], False), "production")
        self.assertEqual(migration.environment_for(["x", "--environment", "development"], True), "development")

        for argv, apply in ((["x"], True), (["x", "--environment", "staging"], False)):
            with self.assertRaises(SystemExit):
                migration.environment_for(argv, apply)

    def test_la_migracion_dev_pasa_la_guarda(self):
        self.guard.use("M")
        self.client.datasets["base-maestra-gn.int_objetivos_dev"] = datetime.now(timezone.utc)
        migration.apply_plan(self.guard, "development", run_mod.ORGANIZATION)

        self.assertEqual(len(self.client.sent), 14)
        self.assertEqual(len(self.ledger.data["creados"]), 12)
        self.assertEqual(self.ledger.used(1, "M"), 40)


class Recorder:
    """Comportamiento de `MemoryRepo` y, a la vez, el SQL real del repositorio enviado a la guarda (para comprobarlo y contarlo)."""

    def __init__(self):
        self.mem, self.lock = MemoryRepo(), threading.RLock()

    def __getattr__(self, name):
        def call(*args):
            try:
                getattr(repository, name)(*args)          # fuera del candado: la cita de la guarda espera a la otra operacion
            except Exception:                             # el cliente ficticio no devuelve filas; una detencion (BaseException) si sale
                pass

            with self.lock:
                return getattr(self.mem, name)(*args)

        return call


class SimAccounts(run_mod.DevAccounts):
    def __init__(self, guard, service, repo):
        super().__init__(guard, service, bigquery.ScalarQueryParameter, bigquery.QueryJobConfig)
        self.repo = repo

    def _set(self, who, how, present):
        if how in ("baja", "sin_organizacion", "borrado"):
            key = (run_mod.ORGANIZATION, run_mod.PEOPLE[who])

            if present:
                self.repo.mem.members[key] = {"super_admin": False}
            else:
                self.repo.mem.members.pop(key, None)

    def revoke(self, who, how):
        super().revoke(who, how)
        self._set(who, how, False)

    def restore(self, who, how):
        super().restore(who, how)
        self._set(who, how, True)


class Sim(Base):
    """El guion entero contra dobles, con la guarda, el SQL real y la migracion real."""

    def setUp(self):
        super().setUp()
        self.repo = Recorder()
        self.repo.mem.control = {run_mod.ORGANIZATION: 0, run_mod.OTHER_ORGANIZATION: 0}
        self.repo.mem.members = {(run_mod.ORGANIZATION, run_mod.PEOPLE[name]): {"super_admin": False} for name in ("admin", "admin2", "ana", "beto", "carla")}
        self.repo.mem.admins = {run_mod.ORGANIZATION: {run_mod.PEOPLE["admin"], run_mod.PEOPLE["admin2"]}}
        dev = ("base-maestra-gn", "int_objetivos_dev")
        self.repo.mem.destinations = lambda organization: [dev]

        for target, name, value in (
            (settings, "objective_plans_enabled", True), (settings, "objective_plans_publication_enabled", True),
            (settings, "catalog_manager_dataset", "catalog_manager_dev"), (service_mod, "is_plan_destination", lambda s, p, d: (p, d) == dev),
            (repository.bigquery_service, "client", self.guard),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.service = run_mod.build_service(repo=self.repo)
        self.accounts = SimAccounts(self.guard, self.service, self.repo)
        self.measured = []                                  # (caso, sentencias, MiB, metadatos, sondeos)
        self._mark = None

    def usage(self):
        return [self.ledger.used(0), self.ledger.used(1), self.ledger.used(2), self.ledger.data["sondeos"]]

    def measure(self, kind=None):
        now = self.usage()

        if self._mark:
            self.measured.append((self._mark[0], *[round(b - a) for a, b in zip(self._mark[1], now)]))

        self._mark = (kind, now) if kind else None

    def admit(self, kind, cost):
        self.measure(kind)
        self.guard.admit(kind, cost)

    def prepare_window(self):
        self.guard.use("M")
        self.admit("migracion", run_mod.CASE_COST["migracion"])
        self.guard.create_dataset(bigquery.Dataset("base-maestra-gn.int_objetivos_dev"))
        self.ledger.data["filas_sembradas"] = True
        self.accounts.fixtures()
        migration.apply_plan(self.guard, "development", run_mod.ORGANIZATION)
        migration.apply_plan(self.guard, "development", run_mod.ORGANIZATION)
        self.ledger.data["migracion_completa"] = True
        self.guard.accredit_script_limit(self.accounts.probes())
        return run_mod.Scenarios(self.service, self.accounts, self.guard.use, self.admit)

    def close_window(self):
        self.measure()
        return run_mod.cleanup(self.guard, self.accounts, self.ledger, NotFound)


class Script(Sim):
    def test_fase_1_completa_cabe_en_el_presupuesto(self):
        self.full_phase(1, cases=3 + 8, concurrent=3 + 4)

    def test_fase_2_completa_cabe_en_el_presupuesto(self):
        self.full_phase(2, cases=2 + 5 + 4, concurrent=2 + 3)

    def full_phase(self, phase, cases, concurrent):
        guard_mod.use_phase(phase)
        self.addCleanup(guard_mod.use_phase, 1)
        scenarios = self.prepare_window()
        results = scenarios.run(phase)
        pending = self.close_window()

        self.assertEqual([(i["caso"], i["veredicto"], i["obtenido"]) for i in results if i["veredicto"] != "OK"], [])
        self.assertEqual(pending, [])
        self.assertEqual(len(results), cases)
        self.assertEqual(sum(i["evidencia"] is not None for i in results), concurrent)
        usage = {n: (self.ledger.used(0, n), round(self.ledger.used(1, n)), self.ledger.used(2, n)) for n in self.ledger.data["bloques"]}
        total = [round(v) for v in self.usage()]
        print(f"\nFASE {phase} CONSUMO SIMULADO (sentencias, MiB, metadatos):", usage, "| total con sondeos:", total)
        print("AUDITORIA RESIDUAL:", len(self.ledger.data["auditoria_residual"]), "| MAXIMO POR SCRIPT (MiB reservados):",
              max(sum(guard_mod.billable(s)) and len(guard_mod.billable(s)) * max(guard_mod.billable(s)) * 10 for s, _, _ in self.client.sent if len(guard_mod.segments(s)) > 1))
        worst = {}

        for kind, *cost in self.measured:
            worst[kind] = [max(a, b) for a, b in zip(worst.get(kind, [0] * 4), cost)]

        print("COSTE MAXIMO POR CASO:", worst)

        for kind, cost in worst.items():
            self.assertTrue(all(used <= declared for used, declared in zip(cost, run_mod.CASE_COST[kind])), f"{kind}: {cost} > {run_mod.CASE_COST[kind]}")

        for name, used in usage.items():
            for index in range(3):
                self.assertLessEqual(used[index], guard_mod.limit(name, index), f"{name} {guard_mod.NAMES[index]}")

        for index in range(3):                              # lo anterior a la limpieza no paso del limite efectivo
            self.assertLessEqual(total[index] - self.ledger.used(index, "G"), guard_mod.limit(None, index))

    def test_el_presupuesto_agotado_no_inicia_el_caso_y_deja_limpiar(self):
        scenarios = self.prepare_window()
        self.guard.use("M")
        scenarios.prepare()
        self.guard.use("R")
        self.ledger.block("R")["sentencias"] = guard_mod.limit("R", 0) - 5
        sent = len(self.client.sent)

        with self.assertRaises(guard_mod.Stop):
            scenarios.revocations()

        self.assertEqual(len(self.client.sent), sent)
        self.assertEqual(self.close_window(), [])



class Recovery(Sim):
    """Limpieza reanudable: cortes, respuestas ambiguas, segunda pasada y reserva agotada. Todo con el cliente ficticio."""

    def setUp(self):
        super().setUp()
        self.prepare_window()
        self.measure()

    def deletes(self, since=0):
        return [sql for sql, _, _ in self.client.sent[since:] if sql.startswith("DELETE FROM")]

    def dropped(self):
        return [args[0] for name, args in self.client.calls if name.startswith("delete_")]

    def resume(self, rows_left=None):
        """Otro proceso: libro releido de disco, guarda nueva, sin contadores a cero."""

        self.ledger.close()
        self.ledger = guard_mod.Ledger(self.path)
        self.addCleanup(self.ledger.close)
        self.guard = self.make_guard()
        self.accounts = SimAccounts(self.guard, self.service, self.repo)

        if rows_left:                                   # el cliente ficticio no guarda filas: se simulan las que siguen hasta que llega su DELETE
            sent, count = len(self.client.sent), self.accounts.synthetic_rows
            self.accounts.synthetic_rows = lambda table, column: (6 if table == rows_left and not any(f".{table}`" in sql for sql in self.deletes(sent))
                                                                  else count(table, column))

        return self.close_window()

    def spent(self):
        return [self.ledger.used(0, "G"), self.ledger.used(1, "G"), self.ledger.used(2, "G"), self.ledger.data["sondeos"]]

    def test_una_limpieza_completa_y_la_segunda_no_hace_nada(self):
        self.assertEqual(self.close_window(), [])
        self.assertEqual((len(self.deletes()), len(self.dropped())), (14, 13))
        before, sent, calls = self.spent(), len(self.client.sent), len(self.client.calls)

        self.assertEqual(self.resume(), [])
        self.assertEqual((self.spent(), len(self.client.sent), len(self.client.calls)), (before, sent, calls))

    def test_un_corte_a_medias_se_reanuda_sin_repetir_lo_acreditado(self):
        def cut(sql, config):
            if sql.startswith(f"DELETE FROM `{PREFIX}.usuarios`"):
                raise KeyboardInterrupt
            return False

        self.client.failing = cut

        with self.assertRaises(KeyboardInterrupt):
            self.close_window()

        self.client.failing = None
        before, sent = self.spent(), len(self.client.sent)
        self.assertEqual(self.resume(rows_left="usuarios"), [])
        repeated = self.deletes(sent)

        self.assertFalse([sql for sql in repeated if "usuario_organizacion" in sql])      # ya acreditado: no se repite
        self.assertEqual(len(repeated), 8)                                                # 6 usuarios que seguian y 2 organizaciones
        self.assertTrue(all(now >= then for now, then in zip(self.spent(), before)))        # el consumo se acumula
        self.assertEqual(self.ledger.data["limpieza"]["verificar:usuarios"]["estado"], "hecho")

    def test_si_el_recuento_ya_da_cero_no_se_vuelve_a_borrar(self):
        def cut(sql, config):
            if sql.startswith(f"DELETE FROM `{PREFIX}.usuarios`"):
                raise KeyboardInterrupt
            return False

        self.client.failing = cut

        with self.assertRaises(KeyboardInterrupt):
            self.close_window()

        self.client.failing = None
        sent = len(self.client.sent)

        self.assertEqual(self.resume(), [])                  # el DELETE cortado si se aplico: solo faltan las organizaciones
        self.assertEqual(len(self.deletes(sent)), 2)

    def test_respuestas_perdidas_se_reconcilian_leyendo_antes_de_borrar(self):
        lost = [f"{PREFIX}.objective_plan_headers", "base-maestra-gn.int_objetivos_dev"]
        self.client.lose = list(lost)

        self.assertEqual(self.close_window(), [])
        self.assertEqual([self.dropped().count(ref) for ref in lost], [1, 1])               # no hubo segundo borrado
        self.assertEqual(self.ledger.data["limpieza"][f"tabla:{lost[0]}"]["intentos"], 2)

    def test_una_dml_de_respuesta_perdida_queda_acreditada_por_el_recuento(self):
        lost = []

        def once(sql, config):
            if sql.startswith(f"DELETE FROM `{PREFIX}.usuarios`") and not lost:
                lost.append(sql)
                return True
            return False

        self.client.failing = once

        self.assertEqual(self.close_window(), [])
        self.assertEqual(len(self.deletes()), 14)             # no se repitio

    def test_un_dataset_recreado_no_se_borra(self):
        reference = "base-maestra-gn.int_objetivos_dev"
        self.client.datasets[reference] += timedelta(seconds=1)

        self.assertEqual(self.close_window(), [f"dataset:{reference}: ajeno"])
        self.assertNotIn(reference, self.dropped())

    def test_un_borrado_que_nunca_funciona_queda_declarado_y_no_frena_al_resto(self):
        self.client.failing = lambda sql, config: sql.startswith(f"DELETE FROM `{PREFIX}.usuarios`")
        recount = self.accounts.synthetic_rows
        self.accounts.synthetic_rows = lambda table, column: 6 if table == "usuarios" else recount(table, column)
        pending = self.close_window()

        self.assertEqual(len([item for item in pending if ":usuarios" in item]), 7)          # seis filas y su recuento
        self.assertEqual(len(pending), 7)
        self.assertEqual(len(self.dropped()), 13)
        self.assertEqual(len(self.ledger.data["recuperacion_manual"]), 7)

    def test_con_la_reserva_agotada_no_se_envia_nada_y_queda_la_receta_manual(self):
        self.ledger.block("G")["sentencias"] = guard_mod.limit("G", 0)
        self.ledger.block("G")["metadatos"] = guard_mod.limit("G", 2) - 3
        sent = len(self.client.sent)
        pending = self.close_window()

        self.assertEqual(len(self.client.sent), sent)                                        # ni un DELETE
        self.assertEqual(len(self.dropped()), 1)                                             # solo lo que cabia
        self.assertTrue(all("manual" in item for item in pending))
        self.assertEqual(len(pending), len(self.ledger.data["recuperacion_manual"]))
        self.assertIsNone(self.ledger.block("G")["detenido"])
        self.assertTrue(self.resume())                                                       # reanudar no devuelve saldo

        self.assertEqual(len(self.client.sent), sent)

    def test_lo_creado_por_otro_no_se_borra(self):
        ref = f"{PREFIX}.objective_plan_events"
        self.client.tables[ref] = datetime.now(timezone.utc) + timedelta(hours=1)            # recreada despues de la ventana
        pending = self.close_window()

        self.assertEqual(pending, [f"tabla:{ref}: ajeno"])
        self.assertIn(ref, self.client.tables)
        self.assertNotIn(ref, self.dropped())

    def test_un_dataset_en_duda_solo_se_cierra_si_no_existe(self):
        reference = "base-maestra-gn.int_objetivos_dev"
        self.ledger.data["datasets"], self.ledger.data["datasets_en_duda"] = [], ["int_objetivos_dev"]

        self.assertEqual(self.close_window(), [f"dataset_en_duda:{reference}: ajeno"])
        self.assertNotIn(reference, self.dropped())
        self.client.datasets.clear()
        self.assertEqual(self.resume(), [])

    def test_la_auditoria_no_forma_parte_de_la_limpieza(self):
        self.close_window()

        self.assertFalse([sql for sql, _, _ in self.client.sent if "auditoria" in sql and not sql.lstrip().startswith("INSERT")])


class RevocationWins(Sim):
    client_options = {"publish_after": 30}                             # segun el servidor, la revocacion confirmo antes que la publicacion

    def test_detecta_una_guarda_que_no_protege(self):
        # Ademas es el PEOR consumo de la fase 1: cada carrera publica y obliga a crear otro plan, y aun asi cabe con los topes reales.
        original = self.repo.mem.save
        self.repo.mem.save = lambda before, after, revision, user, control, approvers=None, publisher=None: original(before, after, revision, user, control)
        scenarios = self.prepare_window()
        self.guard.use("M")
        scenarios.prepare()
        self.guard.use("N")
        scenarios.names()
        self.guard.use("R")
        scenarios.revocations()
        self.measure()
        print("\nPEOR FASE 1:", {n: (self.ledger.used(0, n), round(self.ledger.used(1, n)), self.ledger.used(2, n)) for n in self.ledger.data["bloques"]})
        failed = {item["caso"] for item in scenarios.results if item["veredicto"] == "FALLO"}

        self.assertIn("ana baja durante publicar", failed)
        self.assertIn("ana sin_organizacion durante publicar", failed)


class Execution(Base):
    """`execute` entero con cliente y credencial ficticios: si algo falla a media ventana, la limpieza corre igual."""

    def run_execute(self, existing=frozenset(), recover=False, client=None):
        import migrate_catalog_access_schema as identity

        client = client or FakeClient()

        for name in existing:
            client.tables[f"{PREFIX}.{name}"] = datetime.now(timezone.utc)

        path = self.path.with_name("ventana.json")
        code = None

        with mock.patch.object(bigquery, "Client", lambda **k: client), mock.patch.object(identity, "token", lambda: "ficticio"), \
                mock.patch.object(repository.bigquery_service, "client", None), mock.patch.dict("os.environ"), \
                mock.patch.object(settings, "environment", type(settings.environment).DEVELOPMENT), \
                mock.patch.object(settings, "catalog_manager_dataset", "catalog_manager_dev"), \
                mock.patch.object(settings, "objective_plans_enabled", True), mock.patch.object(settings, "objective_plans_publication_enabled", False), \
                mock.patch("builtins.print"):
            try:
                code = run_mod.execute(str(path), 1, recover)
            except BaseException as error:                 # noqa: BLE001
                return client, self.dropped(client), path, error

        return client, self.dropped(client), path, code

    def dropped(self, client):
        return [args[0] for name, args in client.calls if name.startswith("delete_")]

    def deletes(self, client):
        return sum(sql.startswith("DELETE FROM") for sql, _, _ in client.sent)

    def test_un_fallo_a_media_ventana_limpia_lo_creado(self):
        client, deleted, path, error = self.run_execute()

        self.assertIsInstance(error, Exception)             # el cliente ficticio no devuelve filas: los escenarios no pueden avanzar
        self.assertEqual(len(deleted), 13)                  # 12 objetos y el dataset
        self.assertEqual(self.deletes(client), 14)
        self.assertIsNone(json.loads(path.read_text(encoding="utf-8"))["cierre"])         # un corte no habilita la ventana 2
        self.assertFalse(run_mod.closed_well(str(path)))
        self.assertFalse(path.with_suffix(".lock").exists())

    def test_sin_limite_acreditado_no_hay_transacciones_y_se_limpia(self):
        client, deleted, path, error = self.run_execute(client=FakeClient(enforce=False))

        self.assertIsInstance(error, guard_mod.Stop)
        self.assertEqual(sum(len(guard_mod.segments(sql)) > 1 for sql, _, _ in client.sent), 1)      # solo la primera sonda
        self.assertEqual((len(deleted), self.deletes(client)), (13, 14))

    def test_recuperacion_tras_un_corte_limpia_solo_lo_anotado(self):
        path = self.path.with_name("ventana.json")
        ledger = guard_mod.Ledger(path)
        ledger.data["creados"] = [["catalog_manager_dev", "objective_plan_headers"]]
        ledger.data["datasets"], ledger.data["fase"], ledger.data["filas_sembradas"] = ["int_objetivos_dev"], 1, True
        ledger.data["resultados"] = ["previos"]
        ledger.save()
        ledger.close()
        client = FakeClient()
        client.tables[f"{PREFIX}.objective_plan_headers"] = datetime.now(timezone.utc)
        client.datasets["base-maestra-gn.int_objetivos_dev"] = datetime.now(timezone.utc)
        client, deleted, path, code = self.run_execute(recover=True, client=client)

        self.assertEqual(deleted, [f"{PREFIX}.objective_plan_headers", "base-maestra-gn.int_objetivos_dev"])
        self.assertEqual((code, self.deletes(client), len(client.sent)), (0, 14, 17))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["resultados"], ["previos"])

    def test_la_ventana_2_exige_una_ventana_1_cerrada_sin_fallos(self):
        previous = self.path.with_name("v1.json")
        good = {"fase": 1, "cierre": {"codigo": 0}, "pendiente_limpieza": [], "resultados": [1]}

        for change in ({}, {"fase": 2}, {"cierre": None}, {"cierre": {"codigo": 2}}, {"pendiente_limpieza": ["x"]}, {"resultados": []}):
            previous.write_text(json.dumps({**good, **change}), encoding="utf-8")
            self.assertEqual(run_mod.closed_well(str(previous)), not change, change)

        with self.assertRaises(SystemExit):
            run_mod.execute(str(self.path.with_name("v2.json")), 2, False, None)

        self.assertFalse(self.path.with_name("v2.json").exists())

    def test_recuperar_sin_libro_no_hace_nada(self):
        client, deleted, _, error = self.run_execute(recover=True)

        self.assertIsInstance(error, SystemExit)
        self.assertEqual((client.sent, deleted), ([], []))

    def test_un_entorno_con_restos_no_se_toca(self):
        client, deleted, path, error = self.run_execute(existing={"objective_plan_headers"})

        self.assertIsInstance(error, SystemExit)
        self.assertEqual((client.sent, deleted), ([], []))
        self.assertFalse(path.with_suffix(".lock").exists())


class Entry(unittest.TestCase):
    def test_sin_autorizacion_no_ejecuta(self):
        ran = []
        today = datetime(2030, 1, 2).date()
        base = ["--execute", "--environment", "development", "--window-authorized", "2030-01-02", "--ledger", "l.json", "--phase", "2", "--previous", "v1.json"]

        with mock.patch("builtins.print"):
            self.assertEqual(run_mod.main([], today, ran.append), 0)

        for argv in (["--execute"], [*base[:2], "production", *base[3:]], [*base[:4], "2030-01-01", *base[5:]], base[:7], [*base[:8], "3"], base[:9]):
            with self.assertRaises(SystemExit):
                run_mod.main(argv, today, ran.append)

        self.assertEqual(ran, [])
        run_mod.main(base, today, lambda *args: ran.append(args) or 0)
        self.assertEqual(ran, [("l.json", 2, False, "v1.json")])


if __name__ == "__main__":
    unittest.main()

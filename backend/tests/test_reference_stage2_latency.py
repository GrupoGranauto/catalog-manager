"""CAT-LOOKUP etapa 2, latencia: menos sentencias y menos lecturas, MISMAS decisiones. Sin red.

  * Equivalencia SQL: las lecturas consolidadas se ejecutan en SQLite (traduccion minima del dialecto) sobre datos sinteticos aleatorios y se comparan con las comprobaciones anteriores, una
    consulta por comprobacion y en su orden. No sustituye la validacion en BigQuery real (sintaxis de script, tipos y costos).
  * Forma del script: una sola sentencia de lectura por grupo y los rechazos en el orden de siempre.
  * Lecturas previas: un solo `get_table` de la tabla propia por peticion protegida; en paralelo, mismo plan y mismo primer error que en serie.
  * E2: un alta protegida que supera la espera de 10 s responde «en curso» y la repeticion no crea otro job.
"""

import random
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from google.api_core.exceptions import Conflict

from reference_stage2_world import StageTwoBase, cid
from test_reference_stage2_e2 import FP, E2Base, job

from app.config import settings
from app.services import record_idempotency as ri
from app.services import reference_guard as rg
from app.services import reference_import as ri_import
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service

REAL_ASSERTS = {name: getattr(catalog_service, name) for name in ("assert_managed_table", "assert_physical_columns")}
CATALOG = {"catalogo_id": cid(1), "proyecto_bigquery": "proj-sim", "dataset_bigquery": "ds_sim", "tabla_bigquery": "t_1"}
TARGET = "proj-sim.ds_sim.t_1"
STAGING = "proj-sim.ds_sim.stg"
VALUES = ("A", "B", "C", " a ", None)
INSERT = f"INSERT INTO `{TARGET}` (`registro_id`) VALUES (@registro_id)"


class CountIf:
    def __init__(self):
        self.n = 0

    def step(self, value):
        self.n += 1 if value else 0

    def finalize(self):
        return self.n


class LogicalOr(CountIf):
    def finalize(self):
        return self.n > 0


TODAY = "2026-12-08"          # fecha de negocio fija: sustituye a CURRENT_DATE al ejecutar en SQLite


def database(test: unittest.TestCase) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    test.addCleanup(db.close)
    db.create_function("NORMALIZE", 1, lambda value: value)
    db.create_aggregate("COUNTIF", 1, CountIf)
    db.create_aggregate("LOGICAL_OR", 1, LogicalOr)

    return db


def run(db, sql: str, params: dict):
    """Ejecuta la expresion de un `SET ref_n = (...);` o una consulta suelta."""

    text = sql.strip()

    if text.startswith("SET ref_n = ("):
        text = text[len("SET ref_n = ("):-len(");")]

    text = text.replace(", NFC)", ")").replace("AS STRING)", "AS TEXT)").replace("CURRENT_DATE('America/Hermosillo')", f"'{TODAY}'")
    found = db.execute(text, params).fetchone()

    return found[0] if found else None


def origin(n: int, *, tipo="STRING", historic=False, column=True) -> rg.Origin:
    return rg.Origin(cid(n), f"proj-sim.ds_sim.t_{n}", f"campo-{n}", "`clave`", tipo, historic, column and not historic)


def fill(db, source: rg.Origin, rng) -> None:
    db.execute(f"CREATE TABLE `{source.table}` (registro_id TEXT, clave, _activo, _entidad_id TEXT, _vigencia_desde TEXT, _vigencia_hasta TEXT)")

    for number in range(rng.randint(0, 5)):
        value = rng.choice((1, 2, 3, None)) if source.key_tipo == "INT64" else rng.choice(VALUES)
        db.execute(f"INSERT INTO `{source.table}` VALUES (?, ?, ?, ?, ?, ?)",
                   (f"r{number}", value, rng.choice((True, False, None)), f"e{rng.randint(0, 3)}", rng.choice(("2000-01-01", TODAY, "2999-01-01")),
                    rng.choice((None, "2000-01-01", TODAY, "2999-01-01"))))


def plan(*, key=None, refs=(), has_active=False) -> rg.Plan:
    return rg.Plan(CATALOG, key, list(refs), [], "fp", False, has_active, {"proteccion_estado": rg.PROTECTED})


def steps(script, kind):
    return [(sql, spec) for sql, spec in script.steps if spec["kind"] == kind]


class DestinationEquivalence(unittest.TestCase):
    SHAPES = (
        [dict(n=2)],
        [dict(n=2), dict(n=3)],
        [dict(n=2, column=False), dict(n=3, historic=True), dict(n=4, tipo="INT64")],
    )

    @staticmethod
    def previous(db, refs, params):
        """Las comprobaciones anteriores: por referencia, conteo, existencia, unicidad y activo; la primera que falla."""

        for index, ref in enumerate(refs):
            source = ref.origin
            value = params[f"ref_v{index}"]
            found = run(db, f"SELECT COUNT(DISTINCT {source.entity('o')}) FROM `{source.table}` o WHERE {source.key('o')} = @v", {"v": value})

            if found == 0:
                return rk.REFERENCE_KEY_NOT_FOUND, index

            if found > 1:
                return rk.REFERENCE_KEY_CONFLICT, index

            if not run(db, f"SELECT EXISTS (SELECT 1 FROM `{source.table}` o WHERE {source.key('o')} = @v AND {source.active('o')})", {"v": value}):
                return rk.REFERENCE_KEY_INACTIVE, index

        return None

    def test_mismo_rechazo_en_datos_aleatorios(self):
        rng = random.Random(7)
        seen = set()

        for case in range(600):
            shape = self.SHAPES[case % len(self.SHAPES)]
            refs = [rg.RefField(f"f{i}", f"ref{i}", spec.get("tipo", "STRING"), origin(**spec)) for i, spec in enumerate(shape)]
            db = database(self)

            for ref in refs:
                fill(db, ref.origin, rng)

            normalized = {ref.campo_id: rng.choice(("1", "2") if ref.tipo == "INT64" else ("A", "B")) for ref in refs}
            script = rg.insert_script(plan(refs=refs), normalized, "@registro_id", INSERT)
            params = {parameter.name: parameter.value for parameter in script.params}
            (read, spec), = steps(script, "ref_read")
            number = run(db, read, params)
            raised = {item["check"]: {"ref_found": rk.REFERENCE_KEY_NOT_FOUND, "ref_unique": rk.REFERENCE_KEY_CONFLICT, "ref_active": rk.REFERENCE_KEY_INACTIVE}[item["kind"]]
                      for _, item in script.steps if item["kind"] in ("ref_found", "ref_unique", "ref_active")}
            new = None if number is None else (raised[number], (number - 1) // 3)

            with self.subTest(case=case):
                self.assertEqual(new, self.previous(db, refs, params))

            seen.add(new and new[0])

        self.assertEqual(seen, {None, rk.REFERENCE_KEY_NOT_FOUND, rk.REFERENCE_KEY_CONFLICT, rk.REFERENCE_KEY_INACTIVE})

    def test_una_sentencia_para_todas_las_referencias_y_rechazos_en_orden(self):
        refs = [rg.RefField(f"f{i}", f"ref{i}", "STRING", origin(i + 2)) for i in range(3)]
        script = rg.insert_script(plan(refs=refs), {"f0": "A", "f2": "B"}, "@registro_id", INSERT)
        kinds = [spec["kind"] for _, spec in script.steps]
        (read, spec), = steps(script, "ref_read")

        self.assertEqual(kinds[kinds.index("ref_read"):], ["ref_read", "ref_found", "ref_unique", "ref_active", "ref_found", "ref_unique", "ref_active", "write", "row_count"])
        self.assertEqual([item["value"] for item in spec["items"]], ["ref_v0", "ref_v2"])          # solo las referencias escritas, con su parametro de siempre
        self.assertEqual((read.count("proj-sim.ds_sim.t_2`"), read.count("proj-sim.ds_sim.t_3`"), read.count("proj-sim.ds_sim.t_4`")), (1, 0, 1))
        self.assertFalse([sql for sql, item in script.steps if item["kind"].startswith("ref_") and item["kind"] != "ref_read" and "SELECT" in sql])

    def test_sin_referencias_escritas_no_hay_lectura(self):
        script = rg.insert_script(plan(refs=[rg.RefField("f0", "ref0", "STRING", origin(2))]), {}, "@registro_id", INSERT)

        self.assertEqual(steps(script, "ref_read"), [])


class OriginEquivalence(unittest.TestCase):
    CODES = (rk.REFERENCE_KEY_NOT_UNIQUE, rk.REFERENCE_KEY_RESERVED, rk.REFERENCE_ORIGIN_TOO_LARGE)

    def test_mismo_rechazo_en_datos_aleatorios(self):
        rng = random.Random(11)
        seen = set()
        reservations = f"{rg._base()}.{rg.RESERVATIONS_TABLE}"

        with mock.patch.object(rk, "MAX_ORIGIN_ROWS", 3):
            for case in range(600):
                creating = case % 2 == 0
                keyed = plan(key=rg.KeyField("campo-1", "clave", "STRING", True), has_active=True)
                source = keyed.as_origin()
                db = database(self)
                fill(db, source, rng)
                db.execute(f"CREATE TABLE `{reservations}` (catalogo_id TEXT, llave_normalizada TEXT, entidad TEXT)")

                for _ in range(rng.randint(0, 3)):
                    db.execute(f"INSERT INTO `{reservations}` VALUES (?, ?, ?)", (rng.choice((cid(1), cid(9))), rng.choice(("A", "B")), rng.choice(("r0", "nuevo"))))

                build = rg.insert_script if creating else rg.update_script
                script = build(keyed, {"campo-1": "A"}, "@registro_id", INSERT)
                params = {parameter.name: parameter.value for parameter in script.params} | {"registro_id": rng.choice(("r0", "nuevo"))}
                (read, spec), = steps(script, "origin_read")
                number = run(db, read, params)

                previous = None

                if run(db, f"SELECT COUNT(*) FROM `{source.table}` t WHERE {source.key('t')} = @ref_key AND t.registro_id != @registro_id", params) > 0:
                    previous = 1
                elif run(db, f"SELECT EXISTS (SELECT 1 FROM `{reservations}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = @ref_key AND r.entidad != @registro_id)", params):
                    previous = 2
                elif creating and run(db, f"SELECT COUNT(DISTINCT t.registro_id) FROM `{source.table}` t WHERE {source.active('t')}", params) >= 3:
                    previous = 3

                with self.subTest(case=case):
                    self.assertEqual(number, previous)
                    self.assertEqual(spec["sized"], creating)
                    self.assertEqual([s["check"] for _, s in script.steps if s["kind"] in ("origin_unique", "origin_reserved", "origin_size")], [1, 2, 3] if creating else [1, 2])

                seen.add(previous)

        self.assertEqual(seen, {None, 1, 2, 3})


class StagingEquivalence(unittest.TestCase):
    def test_gana_la_primera_condicion_como_en_las_consultas_separadas(self):
        rng = random.Random(23)
        seen = set()
        reservations = f"{rg._base()}.{rg.RESERVATIONS_TABLE}"
        refs = [rg.RefField("f0", "ref0", "STRING", origin(2)), rg.RefField("f1", "ref1", "STRING", origin(3, column=False))]
        keyed = plan(key=rg.KeyField("campo-1", "clave", "STRING", True), refs=refs, has_active=True)
        conditions = ri_import._conditions(keyed, STAGING)
        script = ri_import.script_for(keyed, STAGING, field_names=["clave"], present=[0], inserts=1, updates=1)
        (read, spec), = steps(script, "staging_read")

        self.assertEqual([item["check"] for item in spec["checks"]], [name for name, _, _, _ in conditions])
        self.assertEqual([(item["number"], item["code"]) for _, item in steps(script, "staging_check")], [(n, code) for n, (_, code, _, _) in enumerate(conditions)])

        for case in range(600):
            db = database(self)
            fill(db, keyed.as_origin(), rng)

            for ref in refs:
                fill(db, ref.origin, rng)

            db.execute(f"CREATE TABLE `{reservations}` (catalogo_id TEXT, llave_normalizada TEXT, entidad TEXT)")
            db.execute(f"INSERT INTO `{reservations}` VALUES (?, ?, ?)", (cid(1), rng.choice(("A", "Z")), rng.choice(("r0", "nuevo"))))
            db.execute(f"CREATE TABLE `{STAGING}` (_fila INT, _op TEXT, registro_id TEXT, _llave TEXT, _ref0 TEXT, _ref1 TEXT)")

            for number in range(rng.randint(1, 2)):
                db.execute(f"INSERT INTO `{STAGING}` VALUES (?, ?, ?, ?, ?, ?)", (
                    number + 2, rng.choice(("I", "U")), rng.choice(("r0", "r1", "nuevo", "otro")), rng.choice(("A", "C", "Z", None)),
                    rng.choice(("A", "B", None)), rng.choice(("A", "B", None)),
                ))

            params = {"ref_catalogo_id": cid(1)}
            previous = next((n for n, (_, _, sql, _) in enumerate(conditions) if run(db, f"SELECT EXISTS ({sql})", params)), None)

            with self.subTest(case=case):
                self.assertEqual(run(db, read, params), previous)

            seen.add(previous)

        self.assertGreater(len(seen), 6)


class PreReads(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.k = self.w.catalog(2, key="clave", extra=(("nombre", "STRING"),), protected=True)
        self.p = self.w.catalog(3, key="clave", extra=(("nombre", "STRING"),), protected=True)
        self.d = self.w.catalog(4, extra=(("texto", "STRING"),), protected=True)
        self.plain = self.w.catalog(5, extra=(("texto", "STRING"),))
        self.w.reference(self.d, self.k, "marca")
        self.w.reference(self.d, self.p, "linea")
        self.w.add(self.k, "k1", clave="A", nombre="a")
        self.w.add(self.p, "p1", clave="B", nombre="b")
        self.reads = []

        def fetch(ref):
            self.reads.append(ref.split(".")[-1])
            table = ref.split(".")[-1]
            catalog_id = next(c["catalogo_id"] for c in self.w.catalogs.values() if c["tabla_bigquery"] == table)
            names = ["registro_id", "_activo", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]
            names += [f["nombre_campo"] for f in self.w.fields if f["catalogo_id"] == catalog_id]

            return SimpleNamespace(labels={"managed_by": "catalog-manager", "catalogo_id": catalog_id},
                                   schema=[SimpleNamespace(name=name, field_type="STRING", mode="NULLABLE") for name in names])

        for patcher in [mock.patch.object(catalog_service, "_fetch_table", fetch)] + [mock.patch.object(catalog_service, name, value) for name, value in REAL_ASSERTS.items()]:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.fetch = fetch

    def test_alta_protegida_lee_una_vez_cada_tabla(self):
        catalog_service.create_record(self.d, {"texto": "x", "marca": "A", "linea": "B"}, "u-1")

        self.assertEqual(sorted(self.reads), ["t_2", "t_3", "t_4"])

    def test_edicion_protegida_lee_una_vez_la_tabla_propia(self):
        self.w.add(self.d, "d1", texto="x")

        with mock.patch.object(catalog_service, "get_record", lambda *a, **k: {"registro_id": "d1", "texto": "x"}):
            catalog_service.update_record(self.d, "d1", {"marca": "A"}, "u-1")

        self.assertEqual(self.reads.count("t_4"), 1)

    def test_sin_proteccion_las_comprobaciones_siguen_igual(self):
        catalog_service.create_record(self.plain, {"texto": "x"}, "u-1")

        self.assertEqual(self.reads, ["t_5", "t_5"])

    def test_en_paralelo_y_en_serie_el_mismo_plan(self):
        plans = []

        for parallel_reads in (True, False):
            with mock.patch.object(settings, "perf_parallel_reads", parallel_reads):
                plans.append(rg.plan_for(catalog_service.get_catalog(self.d)))

        self.assertEqual(plans[0], plans[1])
        self.assertEqual([ref.nombre_campo for ref in plans[0].refs], ["marca", "linea"])
        self.assertTrue(plans[0].has_active_column)

    def test_el_primer_error_en_orden_es_el_mismo(self):
        def failing(table):
            def fetch(ref):
                if ref.endswith(table):
                    raise RuntimeError("sin respuesta")

                return self.fetch(ref)

            return fetch

        for parallel_reads in (True, False):
            with self.subTest(parallel=parallel_reads), mock.patch.object(settings, "perf_parallel_reads", parallel_reads):
                # primer origen ilegible y segundo desactivado: gana el primero
                self.w.catalogs[self.p]["activo"] = False

                with mock.patch.object(catalog_service, "_fetch_table", failing("t_2")):
                    self.assertRejected(rk.REFERENCE_STATE_UNAVAILABLE, lambda: rg.plan_for(catalog_service.get_catalog(self.d)))

                # primer origen desactivado y tabla propia ilegible: gana el primero
                self.w.catalogs[self.p]["activo"], self.w.catalogs[self.k]["activo"] = True, False

                with mock.patch.object(catalog_service, "_fetch_table", failing("t_4")):
                    self.assertRejected("Catalogo no encontrado", lambda: rg.plan_for(catalog_service.get_catalog(self.d)))

                self.w.catalogs[self.k]["activo"] = True

    def test_una_lectura_fallida_no_se_anota(self):
        with mock.patch.object(catalog_service, "_fetch_table", side_effect=RuntimeError("sin respuesta")), rg.record_tables() as seen:
            self.assertRejected(rk.REFERENCE_STATE_UNAVAILABLE, lambda: rg._has_column(catalog_service.get_catalog(self.d), "_activo"))

        self.assertEqual(seen, {})


class WaitExceeded(E2Base):
    """La transaccion protegida tarda mas que la espera de la peticion (10 s)."""

    def test_en_curso_sin_segundo_job_y_la_repeticion_responde_el_resultado(self):
        sent, running = [], job(self.operation, state="RUNNING")

        def timeout(**kwargs):
            raise TimeoutError()

        def first(job_id, location):
            sent.append(job_id)

            return SimpleNamespace(result=timeout, **vars(running))

        with mock.patch.object(ri, "_fetch", lambda job_id, retries=0: running):
            outcome = ri.execute(self.operation, FP, first)

        self.assertEqual((outcome.state, outcome.replayed, sent), ("in_progress", False, [self.operation.job_id(1)]))

        def again(job_id, location):
            sent.append(job_id)
            raise Conflict("ya existe")

        states = iter([running, job(self.operation)])

        with mock.patch.object(ri, "_fetch", lambda job_id, retries=0: next(states)):
            outcome = ri.execute(self.operation, FP, again)

        self.assertEqual((outcome.state, outcome.replayed), ("succeeded", True))
        self.assertEqual(sent, [self.operation.job_id(1), self.operation.job_id(1)])                  # nunca se envia el intento 2


if __name__ == "__main__":
    unittest.main()

"""PHASE-4A / E2-7: auditoria recuperable de las altas con clave (marcador, conciliacion, borrado protegido), alta sin clave, region antes que identidad y configuracion. App ASGI y rutas reales,
cliente gobernado real y BigQuery SIMULADO (idempotency_world). Sin red ni credenciales. La conciliacion NUNCA se programa de verdad: se llama a la funcion o a un ciclo con reloj falso.

    python -m unittest discover -s tests -p "test_keyed_audit.py" -v
"""

import random
import threading
import unittest
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import idempotency_world as world
import test_catalog_deletion as deletion
import test_record_idempotency as base
from test_record_closure import A, Closure
from test_record_idempotency import new_key

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import ServiceUnavailable

    from app.config import Settings, settings
    from app.services import keyed_audit, record_idempotency as idem
    from app.services.audit_service import AuditAction
    from app.services.bq_policy import QueryBudgetExceeded, limits
    from app.services.catalog_service import catalog_service
    from app.services.image_cleanup_service import image_cleanup_service
    from app.utils import rate_limit as rl

MANAGED = {"managed_by": "catalog-manager", "catalogo_id": "c1"}
SCHEMA = [SimpleNamespace(name=name) for name in ("registro_id", "NOMBRE", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")]
OLD_ENOUGH = timedelta(minutes=30)


class KeyedAudit(Closure):
    def setUp(self):
        super().setUp()
        self.bq.created_ago = OLD_ENOUGH                        # las filas que se escriban ya pasaron el periodo de gracia
        self.table = SimpleNamespace(labels=dict(MANAGED), schema=SCHEMA)
        self.bq.catalog_rows = [self.catalog_row("c1")]
        patcher = mock.patch.object(catalog_service, "_fetch_table", lambda ref: self.table)
        patcher.start()
        self.addCleanup(patcher.stop)

    def catalog_row(self, catalog_id, **extra):
        return {**base.CATALOG, "catalogo_id": catalog_id, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", **extra}

    def lost_event(self, body=A):
        """Un alta escrita que NADIE observo: sin evento y sin job de auditoria (el navegador se fue antes del exito)."""

        key = new_key()
        self.bq.plan = ["running"]
        self.assertEqual(self.post(key, body)[0], 202)
        self.job(key).finish()

        return key, self.op(key).registro_id

    def created_rows(self):
        return [row for row in self.bq.audit_rows if row["accion"] == AuditAction.CREATE_RECORD.value]

    def reconcile(self, **kwargs):
        return keyed_audit.reconcile_once(**{"claim": False, **kwargs})

    def insert_raw_row(self, registro_id, creado_por="u-externo"):
        self.bq.add_row({"registro_id": registro_id, "creado_por": creado_por}, "INSERT INTO `p.d.t` (registro_id)")


# ---------------------------------------------------------------------------
# 1) Marcador: la version 5 sola no prueba el origen
# ---------------------------------------------------------------------------
class Marker(KeyedAudit):
    def test_solo_el_alta_con_clave_de_ese_catalogo_lleva_el_comprobante(self):
        registro_id = self.op(new_key()).registro_id

        self.assertEqual(uuid.UUID(registro_id).version, 5)
        self.assertEqual(uuid.UUID(registro_id).variant, uuid.RFC_4122)
        self.assertTrue(idem.is_keyed_registro_id("c1", registro_id))
        self.assertFalse(idem.is_keyed_registro_id("c2", registro_id))                    # copiado a otro catalogo

        for foreign in (str(uuid.uuid4()), str(uuid.uuid5(uuid.NAMESPACE_URL, "externo")), registro_id.upper(), registro_id.replace("-", ""),
                        registro_id[:-1] + ("0" if registro_id[-1] != "0" else "1"), "", "no-es-uuid", None):
            with self.subTest(foreign=foreign):
                self.assertFalse(idem.is_keyed_registro_id("c1", foreign))

    def test_el_alta_sin_clave_no_lleva_el_comprobante(self):
        with mock.patch.object(settings, "idempotent_create", "off"):
            registro_id = self.post(None, A)[1]["registro_id"]

        self.assertFalse(idem.is_keyed_registro_id("c1", registro_id))


# ---------------------------------------------------------------------------
# 2) Conciliacion
# ---------------------------------------------------------------------------
class Reconcile(KeyedAudit):
    def test_recupera_el_evento_que_nadie_observo_una_sola_vez_y_sin_valores(self):
        key, registro_id = self.lost_event({"NOMBRE": base.VALUE})
        self.assertEqual(self.created_rows(), [])

        report = self.reconcile()

        self.assertEqual((report["keyed"], report["missing"], report["ensured"], report["pending"]), (1, 1, 1, 0))
        (event,) = self.created_rows()
        self.assertEqual((event["usuario_id"], event["organizacion_id"], event["catalogo_id"], event["registro_id"], event["resultado"]), ("u-editor", "orgA", "c1", registro_id, "SUCCESS"))
        self.assertIn('"idempotent_via":"reconcile"', event["metadata"])
        self.assertNotIn(base.VALUE, repr(event))
        self.assertNotIn(key, repr(event))

        for _ in range(3):
            self.assertEqual(self.reconcile()["missing"], 0)

        self.close(key)                                                                   # el cierre posterior tampoco lo repite
        self.assertEqual(len(self.created_rows()), 1)

    def test_con_historial_de_jobs_caducado_no_duplica(self):
        self.post(new_key(), A)
        self.bq.jobs.clear()

        self.assertEqual(self.reconcile()["missing"], 0)
        self.assertEqual(len(self.created_rows()), 1)

    def test_no_inventa_eventos_para_filas_ajenas(self):
        self.insert_raw_row(str(uuid.uuid4()))
        self.insert_raw_row(str(uuid.uuid5(uuid.NAMESPACE_DNS, "carga-externa")))          # version 5 sin comprobante
        self.insert_raw_row(idem.Operation("c2", "u-editor", new_key()).registro_id)       # de otro catalogo

        report = self.reconcile()

        self.assertEqual((report["keyed"], report["missing"], self.created_rows()), (0, 0, []))

    def test_una_fila_sin_autor_se_cuenta_y_no_recibe_evento(self):
        self.insert_raw_row(self.op(new_key()).registro_id, creado_por=None)

        report = self.reconcile()

        self.assertEqual((report["missing"], report["without_author"], report["ensured"], report["pending"], self.created_rows()), (1, 1, 0, 1, []))

    def test_ventana_gracia_y_horizonte(self):
        for ago, expected in ((timedelta(seconds=30), 0), (timedelta(minutes=6), 1), (timedelta(days=149), 1), (timedelta(days=151), 0)):
            with self.subTest(ago=ago):
                self.bq.rows.clear()
                self.bq.audit_rows.clear()
                self.bq.created_ago = ago
                self.lost_event()

                self.assertEqual(self.reconcile()["ensured"], expected)

    def test_dry_run_no_escribe(self):
        self.lost_event()
        jobs = len(self.bq.jobs)

        report = self.reconcile(dry_run=True)

        self.assertEqual((report["missing"], report["ensured"], self.created_rows(), len(self.bq.jobs)), (1, 0, [], jobs))

    def test_tope_por_corrida_lo_mas_antiguo_primero(self):
        ids = []

        for days in (1, 3, 2):
            self.bq.created_ago = timedelta(days=days)
            ids.append(self.lost_event()[1])

        with mock.patch.object(keyed_audit, "MAX_EVENTS_PER_RUN", 2):
            report = self.reconcile()

        self.assertEqual((report["ensured"], report["pending"]), (2, 1))
        self.assertEqual({row["registro_id"] for row in self.created_rows()}, {ids[1], ids[2]})
        self.assertEqual(self.reconcile()["ensured"], 1)

    def test_el_plazo_de_la_corrida_detiene_las_escrituras(self):
        self.lost_event()
        ticks = iter([0.0, keyed_audit.MAX_RUN_SECONDS + 1])

        with mock.patch.object(keyed_audit, "_monotonic", lambda: next(ticks)):
            report = self.reconcile()

        self.assertEqual((report["missing"], report["ensured"], report["pending"], self.created_rows()), (1, 0, 1, []))

    def test_una_tabla_que_falla_no_bloquea_las_demas_y_se_omiten_historicos_y_ajenas(self):
        self.lost_event()
        self.bq.catalog_rows = [
            self.catalog_row("c9", tabla_bigquery="rota"), self.catalog_row("c1"), self.catalog_row("c8", modo_vigencia="historico", tabla_bigquery="h"),
            self.catalog_row("c7", tabla_bigquery="ajena"),
        ]
        self.bq.table_errors = {"p.d.rota"}
        tables = {"p.d.t": self.table, "p.d.rota": SimpleNamespace(labels={"managed_by": "catalog-manager", "catalogo_id": "c9"}, schema=SCHEMA),
                  "p.d.ajena": SimpleNamespace(labels={}, schema=SCHEMA)}

        with mock.patch.object(catalog_service, "_fetch_table", tables.get), self.assertLogs("app.audit_reconcile", "ERROR"):
            report = self.reconcile()

        self.assertEqual((report["catalogs"], report["skipped_catalogs"], report["errors"], report["ensured"]), (1, 1, 1, 1))
        self.assertNotIn("p.d.h", " ".join(read["sql"] for read in self.bq.reads))

    def test_sin_poder_leer_la_auditoria_no_escribe(self):
        self.lost_event()
        self.bq.audit_read_error = ServiceUnavailable("caida")

        with self.assertRaises(ServiceUnavailable):
            self.reconcile()

        self.assertEqual(self.created_rows(), [])

    def test_un_evento_en_curso_no_cuenta_como_asegurado(self):
        self.lost_event()
        self.bq.audit_plan = ["running"]

        with self.assertLogs("app.services.audit_service", "ERROR"):
            report = self.reconcile()

        self.assertEqual((report["ensured"], report["pending"], self.created_rows()), (0, 1, []))
        again = self.reconcile()                                                          # mismo job_id: no se crea otro mientras siga en curso
        self.assertEqual((again["ensured"], sum(job.kind == "audit" for job in self.bq.jobs.values())), (0, 1))

    def test_cada_lectura_lleva_presupuesto_y_etiquetas_y_los_registros_solo_dos_columnas_de_sistema(self):
        self.lost_event()
        self.bq.reads.clear()
        self.reconcile()

        self.assertTrue(self.bq.reads)

        for read in self.bq.reads:
            self.assertLessEqual(read["config"].maximum_bytes_billed, limits.bq_duplicate_max_bytes)
            self.assertIn(read["config"].labels["operation"], ("audit-reconcile", "audit-verify"))

        (rows_read,) = [read for read in self.bq.reads if read["kind"] == "keyedrows"]
        self.assertEqual(rows_read["sql"].split(" FROM ")[0], "SELECT registro_id, creado_por, fecha_creacion")
        self.assertIn("fecha_creacion >= @desde AND fecha_creacion <= @hasta", rows_read["sql"])

    def test_un_turno_por_hora_entre_instancias(self):
        self.lost_event()
        now = keyed_audit._utcnow()
        results = []

        with mock.patch.object(keyed_audit, "_utcnow", lambda: now):
            results = [keyed_audit.reconcile_once()["status"] for _ in range(3)]

        with mock.patch.object(keyed_audit, "_utcnow", lambda: now + timedelta(hours=1)):
            results.append(keyed_audit.reconcile_once()["status"])

        self.assertEqual(results, ["done", "not_my_turn", "not_my_turn", "done"])
        self.assertEqual((len(self.bq.claims), len(self.created_rows())), (2, 1))
        self.assertTrue(all(claim.startswith("cm_rec_v1_") for claim in self.bq.claims))

    def test_sin_poder_tomar_el_turno_no_corre(self):
        self.lost_event()

        with mock.patch.object(keyed_audit.audit_service, "_control_location", side_effect=ServiceUnavailable("caida")):
            report = keyed_audit.reconcile_once()

        self.assertEqual((report["status"], self.bq.reads, self.created_rows()), ("not_my_turn", [], []))

    def test_conciliaciones_y_alta_en_linea_simultaneas_dejan_un_solo_evento(self):
        rng = random.Random(20261201)

        for round_ in range(25):
            self.bq.jobs.clear()
            self.bq.rows.clear()
            self.bq.audit_rows.clear()
            key, _ = self.lost_event()
            calls = [self.reconcile, self.reconcile, self.reconcile, lambda: self.raw_close(key), lambda: self.raw_post(key, A)]
            rng.shuffle(calls)
            errors = []

            def run(call):
                try:
                    call()
                except Exception as error:  # noqa: BLE001
                    errors.append(error)

            threads = [threading.Thread(target=run, args=(call,)) for call in calls]
            rl.rate_limiter.reset()
            [thread.start() for thread in threads]
            [thread.join(30) for thread in threads]

            self.assertEqual(errors, [], round_)
            self.assertEqual(len(self.created_rows()), 1, round_)

    def raw_post(self, key, body):
        return self.send("POST", "/catalogs/c1/records", key=key, body=body)

    def raw_close(self, key):
        return self.send("POST", f"/catalogs/c1/record-operations/{key}/close")


# ---------------------------------------------------------------------------
# 3) Borrado fisico de un registro
# ---------------------------------------------------------------------------
class ProtectedDelete(KeyedAudit):
    def setUp(self):
        super().setUp()
        self.intents, self.cancelled = [], []

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda organization_id: {"organizacion_id": organization_id}),
            mock.patch.object(image_cleanup_service, "collect", lambda catalog, organization, registro_id: (list(self.intents), [])),
            mock.patch.object(image_cleanup_service, "register_intent", lambda refs: None),
            mock.patch.object(image_cleanup_service, "cancel", lambda refs: self.cancelled.extend(refs)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def delete(self, registro_id):
        rl.rate_limiter.reset()

        return self.send("DELETE", f"/catalogs/c1/records/{registro_id}")

    def test_con_su_evento_se_borra_sin_escribir_auditoria_de_alta(self):
        key = new_key()
        registro_id = self.post(key, A)[1]["registro_id"]
        jobs = len(self.bq.jobs)

        self.assertEqual(self.delete(registro_id)[0], 200)
        self.assertEqual((self.bq.deletes, self.bq.rows, len(self.bq.jobs), len(self.created_rows())), ([registro_id], [], jobs, 1))
        self.assertEqual(self.reconcile()["missing"], 0)

    def test_sin_evento_lo_asegura_antes_de_borrar_con_el_autor_de_la_fila(self):
        _, registro_id = self.lost_event()
        self.actor = base.ACTORS["ADMIN"]                                                 # quien borra no es quien creo

        self.assertEqual(self.delete(registro_id)[0], 200)
        (event,) = self.created_rows()
        self.assertEqual((event["usuario_id"], event["registro_id"], self.bq.rows), ("u-editor", registro_id, []))
        self.assertIn('"idempotent_via":"delete"', event["metadata"])

    def test_si_no_se_puede_asegurar_no_se_emite_el_delete(self):
        cases = {
            "insert fallido": lambda: setattr(self.bq, "audit_plan", ["fail:invalidQuery"]),
            "insert en curso": lambda: setattr(self.bq, "audit_plan", ["running"]),
            "auditoria ilegible": lambda: setattr(self.bq, "audit_read_error", ServiceUnavailable("caida")),
            "tabla ilegible": lambda: setattr(self.bq, "table_errors", {"p.d.t"}),
        }

        for name, damage in cases.items():
            with self.subTest(name):
                self.bq.audit_read_error, self.bq.table_errors, self.bq.audit_plan = None, set(), []
                self.bq.rows.clear()
                _, registro_id = self.lost_event()
                damage()
                self.intents, self.cancelled = [{"cleanup_id": "x", "archivo": "f.jpg"}], []

                with self.assertLogs("app.audit_reconcile", "ERROR"):
                    status, body, _ = self.delete(registro_id)

                self.assertEqual((status, body["detail"]["code"]), (503, "RECORD_AUDIT_NOT_ASSURED"))
                self.assertEqual((self.bq.deletes, [row["registro_id"] for row in self.bq.rows]), ([], [registro_id]))
                self.assertEqual(len(self.cancelled), 1)                                  # la imagen queda donde estaba

    def test_fila_sin_autor_no_se_borra(self):
        registro_id = self.op(new_key()).registro_id
        self.insert_raw_row(registro_id, creado_por=None)

        with self.assertLogs("app.audit_reconcile", "ERROR"):
            self.assertEqual(self.delete(registro_id)[0], 503)

        self.assertEqual((self.bq.deletes, len(self.bq.rows), self.created_rows()), ([], 1, []))

    def test_registro_con_comprobante_que_no_se_ve_es_404_sin_delete_ni_evento(self):
        self.assertEqual(self.delete(self.op(new_key()).registro_id)[0], 404)
        self.assertEqual((self.bq.deletes, self.created_rows()), ([], []))

    def test_registro_sin_comprobante_no_cuesta_ninguna_consulta_de_auditoria(self):
        for registro_id in (str(uuid.uuid4()), str(uuid.uuid5(uuid.NAMESPACE_DNS, "externo"))):
            self.insert_raw_row(registro_id)
            self.bq.reads.clear()

            self.assertEqual(self.delete(registro_id)[0], 200)
            self.assertEqual(self.bq.reads, [])

    def test_sin_permiso_no_se_toca_la_auditoria(self):
        _, registro_id = self.lost_event()
        self.actor = base.ACTORS["VIEWER"]
        self.bq.reads.clear()

        self.assertEqual(self.delete(registro_id)[0], 403)
        self.assertEqual((self.bq.reads, self.bq.deletes, self.created_rows()), ([], [], []))

    def test_tambien_protege_en_off_sin_identidad(self):
        _, registro_id = self.lost_event()
        self.bq.audit_read_error = ServiceUnavailable("caida")

        with mock.patch.object(settings, "idempotent_create", "off"), mock.patch.object(settings, "idempotent_create_identity", ""), \
                self.assertLogs("app.audit_reconcile", "ERROR"):
            self.assertEqual(self.delete(registro_id)[0], 503)

        self.assertEqual(self.bq.deletes, [])

    def test_conciliacion_con_lectura_anterior_al_borrado_no_repite_ni_inventa(self):
        _, registro_id = self.lost_event()
        original = keyed_audit._created_set
        done = []

        def delete_between(items):
            known = original(items)                                                       # la conciliacion ya leyo la fila y aun no ve el evento

            if not done:
                done.append(True)
                self.assertEqual(self.delete(registro_id)[0], 200)

            return known

        with mock.patch.object(keyed_audit, "_created_set", delete_between):
            self.reconcile()

        self.assertEqual((len(self.created_rows()), self.bq.rows), (1, []))


# ---------------------------------------------------------------------------
# 4) Borrado fisico de la tabla
# ---------------------------------------------------------------------------
class ProtectedDrop(KeyedAudit):
    CATALOG_ROW = property(lambda self: self.catalog_row("c1"))

    def assure(self, table=None, seen=None):
        keyed_audit.assure_before_drop(self.CATALOG_ROW, "p.d.t", table or self.table, on_keyed=(lambda: seen.append(True)) if seen is not None else None)

    def test_asegura_todos_sin_limite_de_antiguedad_antes_de_permitir_el_drop(self):
        for days in (1, 400):
            self.bq.created_ago = timedelta(days=days)
            self.lost_event()

        seen = []
        self.assure(seen=seen)

        self.assertEqual((len(self.created_rows()), seen), (2, [True]))
        self.assure()
        self.assertEqual(len(self.created_rows()), 2)

    def test_si_falta_alguno_no_se_permite_y_lo_escrito_se_conserva(self):
        self.lost_event()
        self.lost_event()

        with mock.patch.object(keyed_audit, "MAX_EVENTS_PER_DROP", 1), self.assertLogs("app.audit_reconcile", "ERROR"), self.assertRaises(keyed_audit.AuditNotAssured):
            self.assure()

        self.assertEqual(len(self.created_rows()), 1)
        self.assure()
        self.assertEqual(len(self.created_rows()), 2)

    def test_auditoria_ilegible_no_permite_el_drop(self):
        self.lost_event()
        self.bq.audit_read_error = ServiceUnavailable("caida")

        with self.assertLogs("app.audit_reconcile", "ERROR"), self.assertRaises(keyed_audit.AuditNotAssured):
            self.assure()

    def test_sin_registros_con_clave_o_historico_no_cambia_nada(self):
        seen = []
        self.insert_raw_row(str(uuid.uuid4()))
        self.assure(seen=seen)
        self.assure(table=SimpleNamespace(labels=MANAGED, schema=[SimpleNamespace(name="id")]), seen=seen)
        keyed_audit.assure_before_drop(self.catalog_row("c1", modo_vigencia="historico"), "p.d.t", self.table)

        self.assertEqual((seen, self.created_rows()), ([], []))
        self.assertEqual([read["kind"] for read in self.bq.reads], ["keyedrows"])


# ---------------------------------------------------------------------------
# 4b) F1: la comprobacion previa a eliminar una tabla cuesta una sonda de UNA columna
# ---------------------------------------------------------------------------
class DropProbe(KeyedAudit):
    GIB = 1024 ** 3

    def assure(self, seen=None):
        keyed_audit.assure_before_drop(self.catalog_row("c1"), "p.d.t", self.table, on_keyed=(lambda: seen.append(True)) if seen is not None else None)

    def table_reads(self):
        return [read for read in self.bq.reads if read["kind"] == "keyedrows"]

    @staticmethod
    def columns(read):
        return read["sql"].split(" FROM ")[0].replace("SELECT ", "")

    def test_tabla_vacia_una_sola_lectura_de_registro_id_con_tope_de_1_gib_y_nada_mas(self):
        seen = []
        self.assure(seen)

        self.assertEqual([read["kind"] for read in self.bq.reads], ["keyedrows"])
        (read,) = self.bq.reads
        self.assertEqual(self.columns(read), "registro_id")
        self.assertIn("SUBSTR(registro_id, 15, 1) = '5'", read["sql"])
        self.assertEqual(read["config"].maximum_bytes_billed, limits.bq_count_max_bytes)
        self.assertLessEqual(read["config"].maximum_bytes_billed, self.GIB)
        self.assertEqual((seen, self.bq.jobs, self.bq.audit_rows), ([], {}, []))               # ni auditoria ni jobs

    def test_registros_v4_y_v5_sin_comprobante_no_provocan_segunda_lectura_ni_auditoria(self):
        for registro_id in (str(uuid.uuid4()), str(uuid.uuid5(uuid.NAMESPACE_DNS, "externo")), idem.Operation("c2", "u-editor", new_key()).registro_id):
            self.insert_raw_row(registro_id)

        seen = []
        self.assure(seen)

        self.assertEqual(([read["kind"] for read in self.bq.reads], seen, self.bq.jobs), (["keyedrows"], [], {}))

    def test_tabla_mixta_lee_autor_y_fecha_solo_despues_de_la_sonda_y_solo_para_la_auditoria_que_falta(self):
        self.post(new_key(), A)                                                               # con su evento
        _, lost = self.lost_event()                                                           # sin evento
        self.insert_raw_row(str(uuid.uuid4()))
        self.insert_raw_row(str(uuid.uuid5(uuid.NAMESPACE_DNS, "externo")))
        self.bq.reads.clear()
        seen = []
        self.assure(seen)

        probe, detail = self.table_reads()
        self.assertEqual((self.columns(probe), self.columns(detail)), ("registro_id", "registro_id, creado_por, fecha_creacion"))
        self.assertEqual([read["kind"] for read in self.bq.reads][:3], ["keyedrows", "keyedrows", "created"])
        self.assertEqual((seen, len(self.created_rows())), ([True], 2))
        self.assertEqual(sum(row["registro_id"] == lost for row in self.created_rows()), 1)
        self.assertFalse(any(not idem.is_keyed_registro_id("c1", row["registro_id"]) for row in self.created_rows()))

    def test_el_tope_que_queda_para_la_segunda_lectura_descuenta_lo_medido_en_la_sonda(self):
        self.lost_event()
        self.bq.reads.clear()
        self.bq.read_billed = {"keyedrows": 600 * 1024 ** 2}

        with self.assertLogs("app.audit_reconcile", "INFO") as logs:
            self.assure()

        probe, detail = self.table_reads()
        self.assertEqual((probe["config"].maximum_bytes_billed, detail["config"].maximum_bytes_billed), (self.GIB, self.GIB - 600 * 1024 ** 2))
        self.assertTrue(any("audit_assurance_cost phase=table probe_bytes=629145600 detail_bytes=629145600 keyed=1" in line for line in logs.output), logs.output)

    def test_sonda_que_agota_el_tope_no_lee_mas_y_no_se_purga(self):
        self.lost_event()
        self.bq.reads.clear()
        self.bq.read_billed = {"keyedrows": self.GIB}

        with self.assertLogs("app.audit_reconcile", "ERROR"), self.assertRaises(keyed_audit.AuditNotAssured):
            self.assure()

        self.assertEqual(([read["kind"] for read in self.bq.reads], self.created_rows()), (["keyedrows"], []))

    def test_costo_no_medible_se_declara_y_cada_consulta_sigue_acotada(self):
        self.lost_event()
        self.bq.reads.clear()

        with self.assertLogs("app.audit_reconcile", "INFO") as logs:
            self.assure()

        probe, detail = self.table_reads()
        self.assertEqual((probe["config"].maximum_bytes_billed, detail["config"].maximum_bytes_billed), (self.GIB, self.GIB))
        self.assertTrue(any("audit_assurance_cost phase=table probe_bytes=unmeasured detail_bytes=unmeasured keyed=1" in line for line in logs.output), logs.output)

    def test_fallo_o_tope_excedido_de_la_sonda_nunca_autoriza_el_drop(self):
        self.lost_event()
        failures = (("tabla ilegible", {"side_effect": None}), ("tope excedido", {"side_effect": QueryBudgetExceeded()}), ("error de red", {"side_effect": ServiceUnavailable("caida")}))

        for name, options in failures:
            with self.subTest(name), self.assertLogs("app.audit_reconcile", "ERROR"), self.assertRaises(keyed_audit.AuditNotAssured):
                if name == "tabla ilegible":
                    self.bq.table_errors = {"p.d.t"}
                    self.assure()
                else:
                    with mock.patch.object(keyed_audit, "_scan", **options):
                        self.assure()

            self.assertEqual(self.created_rows(), [])
            self.bq.table_errors = set()

    def test_auditoria_pendiente_no_cuenta_como_asegurada_y_despues_si(self):
        self.lost_event()
        self.bq.audit_plan = ["running"]

        with self.assertLogs("app.audit_reconcile", "ERROR"), self.assertLogs("app.services.audit_service", "ERROR"), self.assertRaises(keyed_audit.AuditNotAssured):
            self.assure()

        for job in self.bq.jobs.values():
            job.finish()

        self.assure()
        self.assertEqual(len(self.created_rows()), 1)

    def test_mismo_comportamiento_en_off_drain_on_con_y_sin_identidad(self):
        combos = [(mode, identity) for mode in ("off", "drain", "on") for identity in (world.IDENTITY, "")]

        for mode, identity in combos:                                                         # tabla sin registros con clave: una sonda y nada mas, en todas las combinaciones
            with self.subTest(mode=mode, identity=bool(identity)), mock.patch.object(settings, "idempotent_create", mode), mock.patch.object(settings, "idempotent_create_identity", identity):
                self.bq.reads.clear()
                self.assure()

                self.assertEqual([read["kind"] for read in self.bq.reads], ["keyedrows"])

        _, lost = self.lost_event()

        for mode, identity in combos:                                                         # con un registro con clave sin evento: se asegura una vez, igual en todas
            with self.subTest(mode=mode, identity=bool(identity), fase="con clave"), mock.patch.object(settings, "idempotent_create", mode), \
                    mock.patch.object(settings, "idempotent_create_identity", identity):
                self.assure()
                self.assertEqual(sum(row["registro_id"] == lost for row in self.created_rows()), 1)

    def test_una_tabla_sin_columna_registro_id_o_historica_no_se_lee(self):
        keyed_audit.assure_before_drop(self.catalog_row("c1"), "p.d.t", SimpleNamespace(labels=MANAGED, schema=[SimpleNamespace(name="id")]))
        keyed_audit.assure_before_drop(self.catalog_row("c1", modo_vigencia="historico"), "p.d.t", self.table)

        self.assertEqual(self.bq.reads, [])


class PurgeFlow(deletion.Base):
    def test_si_la_auditoria_no_se_asegura_la_solicitud_queda_igual_y_no_se_borra_nada(self):
        before = dict(self.w.row)

        with mock.patch.object(keyed_audit, "assure_before_drop", side_effect=keyed_audit.AuditNotAssured()), self.assertRaises(keyed_audit.AuditNotAssured):
            self.approve()

        self.assertEqual((self.w.calls, self.w.row), (["get_table", "get_table"], before))  # 2.º get_table: esquema de metadata (CAT-LOOKUP, protecciones activas con metadata migrada)
        self.assertIn(deletion.REF, self.w.tables)

    def test_se_asegura_despues_de_validar_la_propiedad_y_antes_de_marcar_y_borrar(self):
        seen = []

        with mock.patch.object(keyed_audit, "assure_before_drop", lambda *args, **kwargs: seen.append(list(self.w.calls))):
            self.approve()

        self.assertEqual(seen, [["get_table", "get_table"]])  # 2.º get_table: esquema de metadata (CAT-LOOKUP, protecciones activas con metadata migrada)

    def test_cuatro_ojos_se_comprueba_antes_que_la_auditoria(self):
        with mock.patch.object(settings, "four_eyes_delete_approval_enabled", True), mock.patch.object(catalog_service, "_is_self_approval", return_value=True), \
                mock.patch.object(keyed_audit, "assure_before_drop") as assure, self.assertRaises(Exception) as raised:
            self.approve(approver_usuario_id="u1", approver_email="a@b.test")

        self.assertEqual((raised.exception.status_code, assure.call_count, self.w.calls), (409, 0, []))

    def test_conservar_la_tabla_no_exige_la_comprobacion(self):
        with mock.patch.object(keyed_audit, "assure_before_drop") as assure:
            self.approve(physical=False)

        assure.assert_not_called()


# ---------------------------------------------------------------------------
# 5) Alta sin clave, region antes que identidad e identidad erronea
# ---------------------------------------------------------------------------
class OrderAndModes(KeyedAudit):
    def test_con_region_erronea_no_sale_ninguna_consulta(self):
        self.bq.dataset_location = "EU"

        status, body, _ = self.post(new_key(), A)

        self.assertEqual((status, body["detail"]["code"]), (503, "IDEMPOTENCY_REGION_MISMATCH"))
        self.assertEqual((self.bq.session_user_calls, self.bq.queries, self.bq.rows), (0, [], []))

    def test_identidad_erronea_no_repite_la_consulta_en_cada_peticion(self):
        self.bq.identity = "otra@proj-jobs.test"

        for _ in range(4):
            self.assertEqual(self.code(self.post(new_key(), A)), (503, "IDEMPOTENCY_IDENTITY_MISMATCH"))

        self.assertEqual(self.bq.session_user_calls, 1)
        self.clock.mono += idem.IDENTITY_MISMATCH_SECONDS + 1
        self.bq.identity = world.IDENTITY
        self.assertEqual(self.post(new_key(), A)[0], 200)
        self.assertEqual(self.bq.session_user_calls, 2)

    def test_se_observan_las_altas_sin_clave_solo_donde_on_las_rechazaria_despues(self):
        for mode, identity, expected in (("drain", world.IDENTITY, 1), ("off", world.IDENTITY, 1), ("off", "", 0)):
            with self.subTest(mode=mode, identity=bool(identity)), mock.patch.object(settings, "idempotent_create", mode), \
                    mock.patch.object(settings, "idempotent_create_identity", identity), mock.patch.object(base.routes.logger, "info") as log:
                self.assertEqual(self.post(None, {"NOMBRE": base.VALUE})[0], 200)
                lines = [call for call in log.call_args_list if "idempotency_keyless_create" in call.args[0]]

                self.assertEqual(len(lines), expected)
                self.assertNotIn(base.VALUE, repr(lines))

    def test_edicion_no_exige_clave_en_on(self):
        with mock.patch.object(catalog_service, "get_organization", return_value={"organizacion_id": "orgA", "ruta_ftp_base": None}),                 mock.patch.object(catalog_service, "get_record", return_value={"registro_id": "r1", "NOMBRE": "antes"}),                 mock.patch.object(catalog_service, "update_record", return_value={"status": "ok", "registro_id": "r1"}) as update:
            rl.rate_limiter.reset()
            self.assertNotEqual(self.send("PUT", "/catalogs/c1/records/r1", body=A)[0], 428)

        self.assertEqual(update.call_count, 1)


# ---------------------------------------------------------------------------
# 6) Configuracion y programacion (nunca se programa nada real)
# ---------------------------------------------------------------------------
class ConfigAndSchedule(unittest.TestCase):
    def build(self, **values):
        return Settings(_env_file=None, environment="development", catalog_manager_dataset="catalog_manager_dev", ftp_host="localhost", ftp_user="u", ftp_password="p", **values)

    def test_on_exige_conciliacion_y_los_demas_modos_no(self):
        self.assertEqual(Settings.model_fields["audit_reconcile"].default, "off")

        for mode in ("on", " ON "):
            for reconcile in ("off", "", "si"):
                with self.subTest(mode=mode, reconcile=reconcile), self.assertRaises(ValueError):
                    self.build(idempotent_create=mode, audit_reconcile=reconcile)

        self.build(idempotent_create="on", audit_reconcile="hourly")

        for mode in ("off", "drain", "otro"):
            self.build(idempotent_create=mode, audit_reconcile="off")

    def test_apagado_no_crea_ningun_hilo(self):
        for value in ("off", "", "daily", None):
            with self.subTest(value=value), mock.patch.object(settings, "audit_reconcile", value):
                scheduler = keyed_audit.ReconcileScheduler(run=mock.Mock())

                self.assertFalse(scheduler.start())
                self.assertIsNone(scheduler.thread)

    def test_ciclo_primera_corrida_a_los_minutos_luego_cada_hora_y_un_fallo_no_lo_detiene(self):
        waits = []

        class FakeStop:
            def wait(self, seconds):
                waits.append(seconds)
                return len(waits) > 3

        run = mock.Mock(side_effect=[RuntimeError("caida"), None, None])

        with self.assertLogs("app.audit_reconcile", "ERROR") as logs:
            keyed_audit.ReconcileScheduler(run=run, stop=FakeStop()).loop()

        self.assertEqual((waits, run.call_count), ([300, 3600, 3600, 3600], 3))
        self.assertNotIn("caida", " ".join(logs.output))

    def test_el_ciclo_de_vida_de_la_app_arranca_y_detiene_el_programador(self):
        import asyncio

        from app.main import app, lifespan

        scheduler = mock.Mock()

        async def run():
            async with lifespan(app):
                scheduler.start.assert_called_once_with()
                scheduler.stop.assert_not_called()

        with mock.patch("app.main.ReconcileScheduler", return_value=scheduler):
            asyncio.run(run())

        scheduler.stop.assert_called_once_with()


del Closure

if __name__ == "__main__":
    unittest.main()

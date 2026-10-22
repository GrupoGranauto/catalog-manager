"""A-32: copia append-only de la auditoria (app/utils/audit_archive.py) y scripts/configure_audit_archive.py.

Sin Cloud Logging ni BigQuery reales: el logger y el INSERT se sustituyen por dobles. Los valores sensibles de prueba se arman por
concatenacion (el escaner de secretos de A-22 no se debilita).

    python -m unittest discover -s tests -v
"""

import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import audit_service as audit_mod
    from app.services.audit_service import AuditAction, Outcome, audit_service
    from app.utils import audit_archive as archive

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND.parent / "scripts" / "configure_audit_archive.py"
spec = importlib.util.spec_from_file_location("configure_audit_archive", SCRIPT)
cfg = importlib.util.module_from_spec(spec)
sys.modules["configure_audit_archive"] = cfg
spec.loader.exec_module(cfg)

REQUEST_ID = "11111111-2222-4333-8444-555555555555"
ACTOR = {"usuario_id": "00000000-0000-4000-8000-000000000001", "email": "ana@example.test"}
BEARER = "Bearer " + "eyJ" + "hbGciOiJSUzI1NiJ9" + "." + "eyJ" + "zdWIiOiJ1aWQifQ" + "." + "c2lnbmF0dXJl"
FTP_SECRET = "pass" + "word=" + "Sup3r" + "Valor"
EMAIL = "cliente" + "@" + "example.test"
PHONE = "+52 55 1234 5678"
SQL = "SELECT * FROM `p.d.clientes` WHERE telefono='" + PHONE + "'"
VALUE = "Cliente Confidencial 123"


class Capture:
    """Sustituye el logger de la copia append-only y registra los registros emitidos."""

    def __init__(self):
        self.records = []
        self.logger = mock.Mock()
        self.logger.handlers = [mock.Mock(_a32=True)]            # configure_archive_logging() no agrega handlers reales
        self.logger.info.side_effect = lambda message, extra=None: self.records.append(extra["audit_archive"])


class Base(unittest.TestCase):
    def setUp(self):
        self.capture = Capture()
        self.written = []
        patchers = [
            mock.patch.object(archive, "logger", self.capture.logger),
            mock.patch.object(audit_mod, "current_request_id", lambda: REQUEST_ID),
            mock.patch.object(audit_service, "_write", lambda row: self.written.append(dict(row))),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def event(self, **details):
        return audit_service.event(ACTOR, AuditAction.UPDATE_RECORD, status_code=200, organization_id="orgA",
                                   catalog_id="cat1", record_id="rec1", **details)


class Record(Base):
    def test_mismo_event_id_y_request_id_que_la_fila_de_bigquery(self):
        self.assertTrue(self.event())
        (row,), (record,) = self.written, self.capture.records
        self.assertEqual(record["event_id"], row["auditoria_id"])
        self.assertEqual(record["request_id"], row["request_id"])
        self.assertEqual(record["request_id"], REQUEST_ID)
        self.assertEqual((record["action"], record["outcome"], record["status_code"]), ("UPDATE_RECORD", "SUCCESS", 200))
        self.assertEqual((record["organization_id"], record["catalog_id"], record["record_id"]), ("orgA", "cat1", "rec1"))
        self.assertEqual(record["actor_id"], ACTOR["usuario_id"])

    def test_campos_de_enrutamiento_del_sink(self):
        self.event()
        record = self.capture.records[0]
        self.assertEqual(record["application"], "catalog-manager")
        self.assertIs(record["audit_append_only"], True)
        self.assertIn(record["environment"], {"test", "development", "production"})
        self.assertEqual(record["schema_version"], 1)
        self.assertEqual(record["severity"], "NOTICE")
        self.assertRegex(record["event_time_utc"], r"^\d{4}-\d{2}-\d{2}T")

    def test_el_filtro_del_sink_es_exacto_y_solo_produccion(self):
        for clause in ('resource.type="cloud_run_revision"', 'resource.labels.service_name="catalog-manager-api-prod"',
                       'jsonPayload.application="catalog-manager"', "jsonPayload.audit_append_only=true",
                       'jsonPayload.environment="production"'):
            self.assertIn(clause, archive.SINK_FILTER)
        self.assertNotIn("severity", archive.SINK_FILTER)
        self.assertNotIn(" OR ", archive.SINK_FILTER)

    def test_un_evento_de_pruebas_nunca_cumple_el_filtro_de_produccion(self):
        self.event()
        self.assertNotEqual(self.capture.records[0]["environment"], "production")      # la suite corre con ENVIRONMENT=test
        self.assertEqual(archive.build_archive_record(self.written[0], environment="development")["environment"], "development")
        self.assertEqual(archive.build_archive_record(self.written[0], environment="production")["environment"], "production")

    def test_los_valores_antes_y_despues_no_se_archivan(self):
        self.event(before=VALUE + "-antes", after=VALUE + "-despues")
        text = json.dumps(self.capture.records[0])
        self.assertNotIn(VALUE, text)
        self.assertNotIn("valor_anterior", text)
        self.assertNotIn("valor_nuevo", text)
        self.assertIs(self.capture.records[0]["has_before_after"], True)
        self.assertTrue(set(archive.EXCLUDED_FIELDS) & set(self.written[0]))                 # sigue en la tabla mutable

    def test_solo_se_archivan_campos_permitidos(self):
        self.event(metadata={"row_count": 3}, field="NOMBRE")
        allowed = set(archive.ARCHIVED_FIELDS.values()) | {
            "severity", "message", "application", "audit_append_only", "schema_version", "environment",
            "event_time_utc", "has_before_after", "audit_record_hash"}
        self.assertTrue(set(self.capture.records[0]) <= allowed, set(self.capture.records[0]) - allowed)

    def test_datos_sensibles_inyectados_no_llegan_al_archivo(self):
        self.event(
            metadata={"authorization": BEARER, "ftp_password": FTP_SECRET, "email": EMAIL, "phone": PHONE, "sql": SQL,
                      "row_count": 2, "note": BEARER, "detail": SQL, "values": [EMAIL, VALUE]},
            before=BEARER, after=SQL, field=FTP_SECRET,
        )
        text = json.dumps(self.capture.records[0])
        for secret in (BEARER, "eyJ", FTP_SECRET, "Sup3r", EMAIL, PHONE, "SELECT", "clientes", VALUE, "/public_html"):
            self.assertNotIn(secret, text)
        self.assertEqual(json.loads(self.capture.records[0]["metadata"])["row_count"], 2)

    def test_un_reintento_repite_el_event_id_es_el_mismo_evento_logico(self):
        self.event()
        archive.emit_archive(self.written[0])
        first, second = self.capture.records
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["audit_record_hash"], second["audit_record_hash"])


class Hash(Base):
    def test_hash_determinista_y_sensible_a_cualquier_cambio(self):
        self.event(before="a", after="b", metadata={"row_count": 1})
        row = self.written[0]
        self.assertEqual(archive.record_hash(row), archive.record_hash(dict(row)))
        self.assertEqual(self.capture.records[0]["audit_record_hash"], archive.record_hash(row))
        self.assertRegex(archive.record_hash(row), r"^sha256:v1:[0-9a-f]{64}$")

        for column in ("resultado", "accion", "valor_anterior", "valor_nuevo", "metadata", "usuario_id", "codigo_estado"):
            tampered = dict(row)
            tampered[column] = "manipulado" if column != "codigo_estado" else 500
            self.assertNotEqual(archive.record_hash(tampered), archive.record_hash(row), column)

    def test_modificar_la_fila_mutable_no_cambia_el_evento_ya_archivado(self):
        self.event(before="a", after="b")
        archived = json.dumps(self.capture.records[0], sort_keys=True)
        row = self.written[0]
        row["resultado"] = "REJECTED"                  # alguien edita la fila de BigQuery despues
        row["valor_nuevo"] = "otro"
        self.assertEqual(json.dumps(self.capture.records[0], sort_keys=True), archived)
        self.assertNotEqual(archive.record_hash(row), self.capture.records[0]["audit_record_hash"])    # la reconciliacion lo detecta
        self.assertEqual(self.capture.records[0]["outcome"], "SUCCESS")

    def test_el_hash_no_incluye_la_fecha_mutable_ni_secretos_extra(self):
        self.event()
        self.assertNotIn("fecha_evento", self.written[0])
        self.assertNotIn("secret", archive.record_hash(self.written[0]).lower())


class Failures(Base):
    def test_si_falla_el_insert_de_bigquery_la_copia_append_only_ya_salio(self):
        with mock.patch.object(audit_service, "_write", side_effect=RuntimeError("bq caido " + FTP_SECRET)), \
                mock.patch.object(audit_mod, "emit") as ops_emit:
            self.assertFalse(self.event())

        self.assertEqual(len(self.capture.records), 1)
        self.assertEqual(self.capture.records[0]["action"], "UPDATE_RECORD")
        self.assertEqual(ops_emit.call_args.args[0].value, "AUDIT_WRITE_FAILED")        # A-24 sigue avisando
        self.assertNotIn("bq caido", json.dumps(self.capture.records[0]))

    def test_si_falla_la_copia_la_operacion_continua_y_se_registra_sin_recursion(self):
        self.capture.logger.info.side_effect = RuntimeError("logging caido " + BEARER)
        built = []
        original = audit_service.build_row

        def counting(*args, **kwargs):
            built.append(1)
            return original(*args, **kwargs)

        with mock.patch.object(audit_service, "build_row", counting), \
                mock.patch.object(archive, "_failure_logger") as failure, \
                mock.patch.object(audit_mod, "emit") as ops_emit:
            self.assertTrue(self.event())                    # fail-open: A-16 sigue guardando en BigQuery

        self.assertEqual(len(self.written), 1)
        self.assertEqual(len(built), 1, "no se genera otro evento de auditoria para el fallo del archivo")
        ops_emit.assert_not_called()
        self.assertEqual(failure.error.call_count, 1)
        logged = repr(failure.error.call_args)
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("logging caido", logged)
        self.assertNotIn("eyJ", logged)

    def test_emit_archive_nunca_lanza(self):
        for bad in (None, {"accion": object()}, "texto"):
            self.assertIn(archive.emit_archive(bad), (True, False))
        self.capture.logger.info.side_effect = OSError("x")
        self.assertFalse(archive.emit_archive({"auditoria_id": "x"}))

    def test_no_hay_llamadas_a_cloud_logging_reales_en_las_pruebas(self):
        source = Path(archive.__file__).read_text(encoding="utf-8")
        for forbidden in ("google.cloud.logging", "CloudLoggingHandler", "logging_v2", "credentials"):
            self.assertNotIn(forbidden, source)

    def test_el_archivo_no_depende_de_las_credenciales_ni_de_roles_de_la_aplicacion(self):
        source = Path(archive.__file__).read_text(encoding="utf-8")
        for forbidden in ("service_account", "GOOGLE_APPLICATION_CREDENTIALS", "roles/logging"):
            self.assertNotIn(forbidden, source)


class FakeApi:
    def __init__(self, bucket=None, sink=None):
        self.bucket, self.sink, self.calls = bucket, sink, []

    def get_bucket(self):
        self.calls.append("get_bucket")
        return self.bucket

    def get_sink(self):
        self.calls.append("get_sink")
        return self.sink

    def create_bucket(self, body):
        self.calls.append(("create_bucket", body))

    def create_sink(self, body):
        self.calls.append(("create_sink", body))
        return {"writerIdentity": "serviceAccount:writer@example.test"}


def run_script(argv, api):
    from argparse import Namespace

    out = []
    options = {"service_name": cfg.SERVICE, "retention_days": None, "environment": None, "apply": False}
    items = iter(argv)

    for item in items:
        if item == "--apply":
            options["apply"] = True
        elif item == "--environment":
            options["environment"] = next(items)
        elif item == "--retention-days":
            options["retention_days"] = int(next(items))
        elif item == "--service-name":
            options["service_name"] = next(items)

    return cfg.run(Namespace(**options), api, log=out.append), out

class Script(unittest.TestCase):
    def test_alcance_fijo(self):
        self.assertEqual((cfg.ACCOUNT, cfg.PROJECT, cfg.SERVICE), ("bdccenter@grupogranauto.mx", "base-maestra-gn", "catalog-manager-api-prod"))
        self.assertEqual(cfg.BUCKET_ID, "catalog-manager-audit")
        self.assertIs(cfg.SINK_FILTER, archive.SINK_FILTER)
        self.assertEqual(cfg.build_sink()["filter"], archive.SINK_FILTER)
        self.assertTrue(cfg.build_sink()["destination"].endswith("/projects/base-maestra-gn/locations/global/buckets/catalog-manager-audit"))

    def test_dry_run_no_crea_nada(self):
        api = FakeApi()
        actions, out = run_script([], api)
        self.assertEqual([c for c in api.calls if isinstance(c, tuple)], [])
        self.assertEqual([a[2] for a in actions], ["CREAR", "CREAR"])
        self.assertTrue(any("PENDIENTE" in line for line in out))
        self.assertTrue(any("Dry-run" in line for line in out))

    def test_dry_run_sin_sesion_no_inventaria(self):
        actions, _ = run_script([], None)
        self.assertTrue(all("desconocido" in a[2] for a in actions))

    def test_apply_exige_production_y_retencion_explicita_y_sesion(self):
        for argv, api in ((["--apply"], FakeApi()), (["--apply", "--environment", "development", "--retention-days", "30"], FakeApi()),
                          (["--apply", "--environment", "production"], FakeApi()),
                          (["--apply", "--environment", "production", "--retention-days", "30"], None)):
            with self.subTest(argv=argv):
                with self.assertRaises(cfg.Abort):
                    run_script(argv, api)
        for api in (FakeApi(),):
            self.assertEqual([c for c in api.calls if isinstance(c, tuple)], [])

    def test_retencion_invalida_se_rechaza(self):
        for value in (0, -1, cfg.MAX_RETENTION_DAYS + 1):
            with self.assertRaises(cfg.Abort):
                cfg.validate_retention(value)

    def test_apply_crea_bucket_y_sink_con_la_retencion_indicada(self):
        api = FakeApi()
        actions, out = run_script(["--apply", "--environment", "production", "--retention-days", "45"], api)
        created = [c for c in api.calls if isinstance(c, tuple)]
        self.assertEqual([c[0] for c in created], ["create_bucket", "create_sink"])
        self.assertEqual(created[0][1]["retentionDays"], 45)
        self.assertNotIn("locked", json.dumps(created))
        self.assertTrue(any("writer@example.test" in line for line in out))

    def test_no_hay_retencion_por_defecto(self):
        self.assertNotIn("retentionDays", cfg.build_bucket(None))

    def test_servicio_ajeno_se_rechaza(self):
        for service in ("catalog-manager-api", "otro-servicio", "inventario-api", "*"):
            with self.assertRaises(cfg.Abort):
                run_script(["--service-name", service], FakeApi())

    def test_solo_crea_lo_que_no_existe_y_nunca_sobrescribe(self):
        api = FakeApi(bucket={"retentionDays": 10},
                      sink={"destination": cfg.DESTINATION, "filter": archive.SINK_FILTER})
        actions, _ = run_script(["--apply", "--environment", "production", "--retention-days", "45"], api)
        self.assertEqual([c for c in api.calls if isinstance(c, tuple)], [])
        self.assertTrue(actions[0][2].startswith("DIFIERE"))
        self.assertEqual(actions[1][2], "SKIPPED_EXISTS")

    def test_sink_existente_con_otro_filtro_se_reporta_y_no_se_modifica(self):
        api = FakeApi(bucket={"retentionDays": 45}, sink={"destination": cfg.DESTINATION, "filter": "severity>=INFO"})
        actions, _ = run_script(["--apply", "--environment", "production", "--retention-days", "45"], api)
        self.assertEqual([c for c in api.calls if isinstance(c, tuple)], [])
        self.assertEqual(actions[0][2], "SKIPPED_EXISTS")
        self.assertTrue(actions[1][2].startswith("DIFIERE"))

    def test_el_script_no_borra_no_bloquea_ni_cambia_iam(self):
        source = SCRIPT.read_text(encoding="utf-8")
        executable = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith(("#", '"', "-")))
        for forbidden in ('"DELETE"', "setIamPolicy", "add-iam", "roles/", "lock", "PATCH", "PUT", "purge"):
            self.assertNotIn(forbidden, executable.replace("bloqu", ""), forbidden)

    def test_identidad_distinta_de_bdccenter_aborta(self):
        run = mock.Mock(return_value=mock.Mock(stdout="otra@example.test\n", returncode=0))
        with self.assertRaises(cfg.Abort):
            cfg.check_identity(run=run, which=lambda name: "gcloud")
        self.assertEqual(run.call_count, 1, "no pide token de otra cuenta")


class RuntimeIsolation(unittest.TestCase):
    def test_ningun_script_ni_doc_concede_roles_de_logging_a_la_cuenta_de_runtime(self):
        root = BACKEND.parent
        for path in list((root / "scripts").glob("*.py")):
            if path.name == "quarterly_iam_review.py":
                continue         # A-36: auditoria de SOLO LECTURA; nombra esos roles para DETECTARLOS (su test prueba que no concede nada)
            text = path.read_text(encoding="utf-8")
            if "catalog-manager-api@" in text:
                for role in ("logging.admin", "logging.configWriter", "logging.bucketWriter", "bigquery.admin", "roles/owner", "roles/editor"):
                    self.assertNotIn(role, text, path.name)


if __name__ == "__main__":
    unittest.main()

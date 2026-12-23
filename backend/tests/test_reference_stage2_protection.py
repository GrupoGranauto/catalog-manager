"""CAT-LOOKUP, ADR-LK-002: modo protegido (CL-20 a CL-22, CL-24 simulados), bajas y reactivacion (solo guardas) y barrera de activacion. Sin red; datos sinteticos.

Los controles NEGATIVOS demuestran que la proteccion es la que evita la escritura: sin ella (catalogo no protegido, o guarda retirada) la misma secuencia SI escribe.
"""

import contextlib
import datetime
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from google.cloud import bigquery

from reference_stage2_world import ORG, Job, Row, StageTwoBase, cid, fid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import activate_reference_protection as barrier  # noqa: E402

from app.services import bq_policy  # noqa: E402
from app.services import reference_control as rc  # noqa: E402
from app.services import reference_guard as rg  # noqa: E402
from app.services import reference_keys as rk  # noqa: E402
from app.services.catalog_service import catalog_service  # noqa: E402

USER = "u-1"
P, D = cid(1), cid(2)


class ProtectedBase(StageTwoBase):
    """P: Normal PROTEGIDO con «conservar bajas» y columna `_activo`, todavia SIN llave."""

    def setUp(self):
        super().setUp()
        self.w.catalog(1, protected=True, conserva_bajas=True, extra=[("clave", "STRING"), ("nombre", "STRING"), ("foto", "IMAGEN")])
        self.w.add(P, "r-a", clave="A1", nombre="Uno")
        self.control = rc.control_for(rc.SCOPE_CATALOG, P).name
        patcher = mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo" and catalog.get("conserva_bajas") is True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def declare(self):
        """Lo que hace la declaracion: marca la llave (bajo el mismo control que toman las escrituras)."""

        self.w.fields[0]["clave_referencia"] = True
        self.w.reserve(P, "A1", "r-a")

    def declare_before_write(self):
        """La declaracion ocurre DESPUES de planificar la escritura y ANTES de que su transaccion compruebe la configuracion."""

        real = rg._new_script

        def hooked(*args, **kwargs):
            script = real(*args, **kwargs)
            self.declare()

            return script

        return mock.patch.object(rg, "_new_script", hooked)


class FirstDeclaration(ProtectedBase):
    """CL-20: ninguna escritura planificada antes de declarar confirma sin guarda."""

    def test_toda_escritura_de_un_protegido_sin_llave_toma_su_control(self):
        catalog_service.create_record(P, {"clave": "B1"}, USER)
        catalog_service.update_record(P, "r-a", {"nombre": "Dos"}, USER)
        catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER)

        self.assertEqual(self.w.lock_log, [self.control] * 3)
        self.assertEqual(self.w.commits, 3)
        self.assertIs(self.w.rows(P)[1]["_activo"], True)                  # alta con `_activo` explicito

    def test_escritura_planificada_antes_de_la_llave_no_confirma(self):
        writes = {
            "alta": lambda: catalog_service.create_record(P, {"clave": "a1"}, USER),
            "edicion": lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER),
            "imagen": lambda: catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER),
            "borrado": lambda: catalog_service.delete_record(P, "r-a"),
        }

        for name, write in writes.items():
            with self.subTest(name):
                self.w.catalogs[P]["conserva_bajas"] = name != "borrado"          # el borrado solo existe sin conservacion
                self.w.fields[0]["clave_referencia"], self.w.reservations = None, []
                before = [dict(r) for r in self.w.rows(P)]

                with self.declare_before_write():
                    self.assertRejected(rk.REFERENCE_CONFIG_CHANGED, write)

                self.assertEqual(self.w.rows(P), before)

    def test_negativo_sin_modo_protegido_la_misma_secuencia_escribe_sin_control(self):
        self.w.catalogs[P].update(proteccion_estado=None, conserva_bajas=False)
        real = rg.involved_plan

        def then_declare(catalog):
            plan = real(catalog)
            self.declare()

            return plan

        with mock.patch.object(rg, "involved_plan", then_declare), mock.patch.object(self.client, "query", wraps=self.client.query) as query:
            with contextlib.suppress(Exception):
                catalog_service.create_record(P, {"clave": "a1"}, USER)

        self.assertTrue(any(str(c.args[0]).lstrip().startswith("INSERT INTO") for c in query.call_args_list))     # INSERT suelto: es la ventana B1
        self.assertEqual(self.w.lock_log, [])

    def test_cambio_de_estado_del_catalogo_entre_plan_y_transaccion(self):
        real = rg._new_script

        def then_deleting(*args, **kwargs):
            script = real(*args, **kwargs)
            self.w.catalogs[P]["borrado_estado"] = "DELETING"

            return script

        with mock.patch.object(rg, "_new_script", then_deleting):
            self.assertRejected(rk.REFERENCE_CONFIG_CHANGED, lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER))

        self.assertEqual(self.w.rows(P)[0]["nombre"], "Uno")

    def test_estado_fresco_inactivo_responde_404_aunque_la_cache_diga_activo(self):
        real = rg.plan_for

        def stale(catalog):
            self.w.catalogs[P]["activo"] = False

            return real(catalog)

        with mock.patch.object(rg, "plan_for", stale):
            self.assertRejected("Catalogo no encontrado", lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER))

    def test_desactivar_y_campos_de_un_protegido_van_bajo_el_control(self):
        with mock.patch.object(catalog_service, "_sync_view_after_normal_field_change", lambda *a, **k: None):
            catalog_service.deactivate_catalog_field(P, fid(102))

        catalog_service.deactivate_catalog(P)

        self.assertEqual([name for name in self.w.lock_log if name == self.control], [self.control] * 2)
        self.assertFalse(self.w.catalogs[P]["activo"])


class MissingControlAndTransition(ProtectedBase):
    def test_protegido_sin_control_no_escribe(self):
        """CL-21."""

        self.w.controls.discard(self.control)

        for write in (
            lambda: catalog_service.create_record(P, {"clave": "B1"}, USER),
            lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER),
            lambda: catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER),
        ):
            self.assertRejected(rk.REFERENCE_CONTROL_MISSING, write)

        self.assertEqual((len(self.w.rows(P)), self.w.rows(P)[0]["nombre"], self.w.commits), (1, "Uno", 0))

    def test_en_transicion_toda_escritura_se_rechaza(self):
        """CL-22 (parte de aplicacion): ACTIVANDO no admite escrituras, ni sueltas ni protegidas."""

        self.w.catalogs[P]["proteccion_estado"] = rg.ACTIVATING

        for write in (
            lambda: catalog_service.create_record(P, {"clave": "B1"}, USER),
            lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER),
            lambda: catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER),
            lambda: catalog_service.delete_record(P, "r-a"),
            lambda: catalog_service.deactivate_catalog(P),
            lambda: catalog_service.deactivate_catalog_field(P, fid(102)),
        ):
            self.assertRejected(rk.REFERENCE_PROTECTION_PENDING, write)

        self.assertEqual((len(self.w.rows(P)), self.w.commits, self.w.catalogs[P]["activo"]), (1, 0, True))

    def test_negativo_sin_marca_ni_llave_el_catalogo_conserva_su_camino(self):
        self.w.catalogs[P].update(proteccion_estado=None, conserva_bajas=False)

        self.assertIsNone(rg.involved_plan(catalog_service.get_catalog(P)))


class Vigencia(StageTwoBase):
    H = cid(5)

    def setUp(self):
        super().setUp()
        self.w.catalog(5, historic=True, protected=True, extra=[("codigo", "STRING"), ("nombre", "STRING")])
        self.control = rc.control_for(rc.SCOPE_CATALOG, self.H).name

    def configure(self):
        return catalog_service.set_vigencia_config(self.H, ["codigo"], ["nombre"])

    def test_la_configuracion_va_bajo_el_control(self):
        self.configure()

        self.assertEqual(self.w.lock_log, [self.control])
        self.assertEqual([f["clave_negocio"] for f in self.w.fields], [True, False])

    def test_con_llave_declarada_o_sin_control_no_cambia(self):
        before = [dict(f) for f in self.w.fields]
        self.w.controls.discard(self.control)
        self.assertRejected(rk.REFERENCE_CONTROL_MISSING, self.configure)

        self.w.controls.add(self.control)
        self.w.fields[0]["clave_referencia"] = False                          # reservada
        before[0]["clave_referencia"] = False
        self.assertRejected(rk.REFERENCE_KEY_RESERVED, self.configure)

        self.assertEqual(self.w.fields, before)


class InactiveRecords(ProtectedBase):
    def setUp(self):
        super().setUp()
        self.w.rows(P)[0]["_activo"] = False

    def test_un_inactivo_no_se_edita_ni_su_imagen(self):
        self.assertRejected(rk.REFERENCE_RECORD_INACTIVE, lambda: catalog_service.update_record(P, "r-a", {"nombre": "Z"}, USER))
        self.assertRejected(rk.REFERENCE_RECORD_INACTIVE, lambda: catalog_service.update_image_field(P, "r-a", "foto", "x.jpg", USER))
        self.assertRejected(rk.REFERENCE_RECORD_INACTIVE, lambda: rg.assert_record_active(catalog_service.get_catalog(P), "r-a"))
        self.assertEqual(self.w.rows(P)[0]["nombre"], "Uno")

    def test_con_conservacion_no_hay_borrado_fisico(self):
        self.assertRejected(rk.REFERENCE_DELETE_FORBIDDEN, lambda: catalog_service.delete_record(P, "r-a"))
        self.assertEqual(len(self.w.rows(P)), 1)

    def test_la_importacion_no_lo_modifica(self):
        from app.services import reference_import

        rows = [{"row": 2, "op": "U", "registro_id": "r-a", "key": None, "refs": {}, "values": ["Z"]}]
        plan = rg.involved_plan(catalog_service.get_catalog(P))

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_import.protected_import(plan, rows, field_names=["nombre"], types=["STRING"], present=[0], user=USER, config_factory=lambda: None)

        self.assertIn("inactivo", caught.exception.detail["errors"][0])
        self.assertEqual((self.w.rows(P)[0]["nombre"], self.w.commits), ("Uno", 0))


class StatusGuards(ProtectedBase):
    """Guardas que Gestion de registros debera invocar: no hay rutas ni interfaz."""

    def setUp(self):
        super().setUp()
        self.declare()
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.field = self.w.reference(D, P, "marca", presentation=fid(102))

    def run_script(self, script):
        parameters = [rg._p("actualizado_por", USER)]
        rg.execute(script, lambda: bigquery.QueryJobConfig(query_parameters=list(parameters)))

    def catalog(self, catalog_id=P):
        return catalog_service.get_catalog(catalog_id)

    def test_baja_de_un_referenciado_es_409_y_de_uno_libre_conserva_la_reserva(self):
        self.w.add(D, "d-1", marca="a1")
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: self.run_script(rg.record_deactivation_script(self.catalog(), "r-a")))

        self.w.rows(D)[0]["marca"] = None                      # el rollback simulado reemplaza el estado completo
        self.run_script(rg.record_deactivation_script(self.catalog(), "r-a"))

        self.assertIs(self.w.rows(P)[0]["_activo"], False)
        self.assertEqual(len(self.w.reservations), 1)
        self.assertRejected(rk.REFERENCE_RECORD_NOT_FOUND, lambda: self.run_script(rg.record_deactivation_script(self.catalog(), "r-a")))

    def test_reactivar_exige_referencias_salientes_activas(self):
        self.w.catalogs[D].update(proteccion_estado=rg.PROTECTED, conserva_bajas=True)
        self.w.add(D, "d-1", marca="a1", _activo=False)
        self.w.rows(P)[0]["_activo"] = False

        with mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo"):
            self.assertRejected(rk.REFERENCE_KEY_INACTIVE, lambda: self.run_script(rg.record_reactivation_script(self.catalog(D), "d-1")))
            self.w.rows(P)[0]["_activo"] = True
            self.run_script(rg.record_reactivation_script(self.catalog(D), "d-1"))

        self.assertIs(self.w.rows(D)[0]["_activo"], True)

    def test_escribir_despues_de_reactivar_conserva_la_llave_y_sus_guardas(self):
        """CL-M4: tras baja y reactivacion, el registro se edita con normalidad y la llave sigue reservada y protegida."""
        self.run_script(rg.record_deactivation_script(self.catalog(), "r-a"))
        self.run_script(rg.record_reactivation_script(self.catalog(), "r-a"))
        clave = self.w.rows(P)[0]["clave"]

        catalog_service.update_record(P, "r-a", {"clave": clave, "nombre": "Despues"}, USER)

        self.assertEqual((self.w.rows(P)[0]["nombre"], self.w.rows(P)[0]["_activo"]), ("Despues", True))
        self.assertEqual(len(self.w.reservations), 1)
        self.assertRejected(rk.REFERENCE_KEY_NOT_UNIQUE, lambda: catalog_service.create_record(P, {"clave": clave, "nombre": "Otro"}, USER))

    def test_sin_modo_protegido_o_sin_conservacion_no_hay_script(self):
        self.assertRejected(rk.REFERENCE_PROTECTION_REQUIRED, lambda: rg.record_deactivation_script(self.catalog(D), "d-1"))
        self.w.catalogs[P]["conserva_bajas"] = False
        self.assertRejected(rk.REFERENCE_KEY_REQUIRES_RETENTION, lambda: rg.record_reactivation_script(self.catalog(), "r-a"))

    def test_reactivacion_solo_admin_y_super_admin(self):
        def user(rol=None, org=ORG, super_admin=False):
            return {"is_super_admin": super_admin, "roles": [{"organizacion_id": org, "rol": rol}] if rol else []}

        for allowed in (user("ADMIN"), user(super_admin=True)):
            rg.assert_reactivation_allowed(allowed, ORG)

        for denied in (user("EDITOR"), user("VIEWER"), user(), user("ADMIN", org="otra"), user("OWNER")):
            with self.assertRaises(Exception) as caught:
                rg.assert_reactivation_allowed(denied, ORG)

            self.assertEqual(caught.exception.status_code, 403)


class ReferenceFieldNames(StageTwoBase):
    """CL-24: un campo REFERENCIA nunca reutiliza un nombre ni una columna."""

    switch = True

    def setUp(self):
        super().setUp()
        self.w.catalog(1, protected=True, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("vieja", "STRING")])
        self.w.fields[-1]["activo"] = False
        self.contract = {"v": 1, "catalogo_id": P, "campo_llave_id": fid(101), "campo_presentacion_id": fid(102)}

    def create(self, name):
        return catalog_service.create_catalog_field(D, name, name, None, False, 50, referencia=self.contract, actor={"usuario_id": "admin"})

    def test_nombre_de_un_campo_desactivado_se_rechaza(self):
        for name in ("vieja", "VIEJA"):
            with self.subTest(name):
                self.assertRejected(rk.REFERENCE_FIELD_NAME_USED, lambda: self.create(name))

        self.create("nueva")

    def test_la_transaccion_lo_vuelve_a_comprobar(self):
        with mock.patch.object(rg, "assert_name_never_used", lambda *a: None):
            self.assertRejected(rk.REFERENCE_FIELD_NAME_USED, lambda: self.create("vieja"))


APP_ACCOUNT = "app@proj.iam.gserviceaccount.com"


def ago(**delta):
    return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**delta)


def app_job(job_id="nuevo", state="done", user=APP_ACCOUNT, label="lk2", **extra):
    return SimpleNamespace(job_id=job_id, state=state, user_email=user, labels={"cm_protocol": label} if label else {}, **extra)


class JobsClient:
    """BigQuery simulado del script de barrera."""

    def __init__(self, jobs=(), **catalog):
        self.row = {"fecha_actualizacion": ago(hours=2), "organizacion_id": ORG, "activo": True, "tipo_catalogo": "normal", "modo_vigencia": "historico", "conserva_bajas": None,
                    "borrado_solicitado": False, "borrado_estado": None, "proteccion_estado": None, **catalog}
        self.jobs, self.executed = list(jobs), []

    def query(self, sql, job_config=None):
        if sql.startswith("SELECT organizacion_id"):
            return Job([Row(self.row)])

        self.executed.append(sql)

        return Job([], affected=1)

    def list_jobs(self, **kwargs):
        state = kwargs.get("state_filter")

        if state is not None:
            return [job for job in self.jobs if job.state == state]

        return [job for job in self.jobs if getattr(job, "created", ago(minutes=30)) >= kwargs["min_creation_time"]]


class Barrier(unittest.TestCase):
    """CL-22: marca -> reinicio atestiguado -> sin jobs pendientes -> controles -> PROTEGIDO. Todo simulado; nada se ejecuto contra BigQuery."""

    APP = APP_ACCOUNT

    def run_step(self, client, step, *extra, environment="development"):
        with contextlib.redirect_stdout(io.StringIO()):
            return barrier.main(["x", "--environment", environment, "--catalog", P, "--step", step, *extra], client_factory=lambda: client)

    def activate(self, client, *extra):
        return self.run_step(client, "activate", "--app-identity", self.APP, "--restarted-at", ago(hours=1).isoformat(), "--attest-only-new-version", *extra)

    def test_dry_run_por_defecto_y_marca(self):
        client = JobsClient()
        self.run_step(client, "mark")
        self.assertEqual(client.executed, [])
        self.run_step(client, "mark", "--apply")
        self.assertIn("'ACTIVANDO'", client.executed[0])

    def test_activar_exige_atestacion_y_estado(self):
        for client, args in ((JobsClient(proteccion_estado="ACTIVANDO"), ("--app-identity", self.APP)), (JobsClient(), ("--app-identity", self.APP, "--attest-only-new-version"))):
            with self.assertRaises(SystemExit):
                self.run_step(client, "activate", "--apply", *args)

            self.assertEqual(client.executed, [])

    def test_un_job_pendiente_de_la_app_detiene_la_activacion(self):
        for state in ("pending", "running"):
            client = JobsClient([app_job(), app_job("j", state)], proteccion_estado="ACTIVANDO")

            with self.subTest(state), self.assertRaises(SystemExit):
                self.activate(client, "--apply")

            self.assertEqual(client.executed, [])

    def test_sin_pendientes_crea_controles_y_protege(self):
        client = JobsClient([app_job(), app_job("ajeno", "running", user="otra@proj.iam.gserviceaccount.com", label=None)], proteccion_estado="ACTIVANDO")
        self.activate(client, "--apply")

        self.assertEqual(len(client.executed), 3)
        self.assertIn("SET proteccion_estado = 'PROTEGIDO'", client.executed[2])
        self.assertLess(client.executed[2].index("ref_ctl_o_"), client.executed[2].index("ref_ctl_c_"))

    def test_elegibilidad_y_produccion(self):
        for overrides in ({"modo_vigencia": "actual"}, {"activo": False}, {"borrado_estado": "DELETING"}, {"tipo_catalogo": "objetivos"}, {"proteccion_estado": "PROTEGIDO"}):
            with self.subTest(overrides), self.assertRaises(SystemExit):
                self.run_step(JobsClient(**overrides), "mark", "--apply")

        with self.assertRaises(SystemExit):
            self.run_step(JobsClient(), "mark", environment="production")

    def test_el_ddl_de_controles_no_diverge_del_servicio(self):
        control = rc.control_for(rc.SCOPE_CATALOG, P)

        self.assertEqual(barrier.control_statement(rc.metadata_base(), rc.SCOPE_CATALOG, P), rc.create_statement(control))


class BarrierEvidence(Barrier):
    """§36 R2: identidad validada, control positivo de visibilidad y evidencia de version; todo lo dudoso detiene sin escribir."""

    def assertStops(self, jobs, *args, **catalog):
        client = JobsClient(jobs, proteccion_estado="ACTIVANDO", **catalog)

        with self.assertRaises(SystemExit) as stopped:
            self.run_step(client, "activate", "--apply", "--attest-only-new-version", *(args or ("--app-identity", self.APP, "--restarted-at", ago(hours=1).isoformat())))

        self.assertEqual(client.executed, [])

        return str(stopped.exception)

    def test_identidad_que_no_es_cuenta_de_servicio(self):
        for identity in ("app@proj.test", "persona@grupo.example", "app", "x@y.gserviceaccount.com.evil.test"):
            with self.subTest(identity):
                self.assertIn("cuenta de servicio", self.assertStops([app_job(user=identity)], "--app-identity", identity, "--restarted-at", ago(hours=1).isoformat()))

    def test_identidad_mal_escrita_no_pasa_por_ausencia_de_jobs(self):
        self.assertIn("no se ve ningun job", self.assertStops([app_job()], "--app-identity", "apq@proj.iam.gserviceaccount.com", "--restarted-at", ago(hours=1).isoformat()))

    def test_sin_actividad_posterior_al_reinicio_o_solo_hijos(self):
        for jobs in ([], [app_job(created=ago(hours=3))], [app_job(parent_job_id="padre")]):
            self.assertIn("no se ve ningun job", self.assertStops(jobs))

    def test_instancia_anterior_activa(self):
        for label in (None, "lk1"):
            self.assertIn("instancia anterior", self.assertStops([app_job(), app_job("viejo", label=label)]))

    def test_reinicio_ausente_sin_zona_anterior_a_la_marca_futuro_o_viejo(self):
        for value in ("ayer", "2026-01-31T10:00:00", ago(hours=3).isoformat(), ago(hours=-1).isoformat()):
            with self.subTest(value):
                self.assertStops([app_job()], "--app-identity", self.APP, "--restarted-at", value)

        self.assertStops([app_job()], "--app-identity", self.APP)
        self.assertIn("24 h", self.assertStops([app_job()], "--app-identity", self.APP, "--restarted-at", ago(hours=30).isoformat(), fecha_actualizacion=ago(hours=40)))
        self.assertIn("cuando se marco", self.assertStops([app_job()], fecha_actualizacion=None))

    def test_la_marca_registra_su_momento(self):
        self.assertIn("fecha_actualizacion = CURRENT_TIMESTAMP()", barrier.mark_statement("p.d"))

    def test_cancelar_solo_desde_activando(self):
        client = JobsClient(proteccion_estado="ACTIVANDO")
        self.run_step(client, "cancel", "--apply")
        self.assertIn("SET proteccion_estado = NULL", client.executed[0])

        for state in (None, "PROTEGIDO"):
            client = JobsClient(proteccion_estado=state)

            with self.subTest(state), self.assertRaises(SystemExit):
                self.run_step(client, "cancel", "--apply")

            self.assertEqual(client.executed, [])

    def test_la_etiqueta_de_version_no_diverge_del_cliente(self):
        self.assertEqual((barrier.PROTOCOL_LABEL, barrier.PROTOCOL_VALUE), (bq_policy.PROTOCOL_LABEL, bq_policy.PROTOCOL_VALUE))


class HistoricWithoutKey(StageTwoBase):
    """Un Historico protegido toma su control en cada escritura aunque aun no tenga llave."""

    def test_alta_historica_bajo_el_control(self):
        from app.services.temporal_service import temporal_service

        catalog_id = cid(5)
        self.w.catalog(5, historic=True, protected=True, extra=[("codigo", "STRING"), ("nombre", "STRING")])
        self.w.fields[0]["clave_negocio"] = True
        self.w.fields[1]["versionado"] = True

        temporal_service.create_entity(catalog_id, {"codigo": "S1", "nombre": "Sur"}, USER, "2026-02-01")

        self.assertEqual(self.w.lock_log, [rc.control_for(rc.SCOPE_CATALOG, catalog_id).name])


class BornProtected(StageTwoBase):
    """El alta de un catalogo: con la metadata migrada, un Historico nace PROTEGIDO y sus controles existen antes de su fila."""

    def create(self, mode):
        sent = {}

        def identity(script, parameters, **kwargs):
            sent["script"], sent["controls"] = script, set(self.w.controls)

        organization = {"organizacion_id": ORG, "proyecto_bigquery": "proj-sim", "dataset_bigquery": "ds_sim"}

        with mock.patch.object(catalog_service, "get_organization", lambda *_: organization),                 mock.patch("app.services.catalog_dataset_service.catalog_dataset_service.resolve", lambda *a: ("proj-sim", "ds_sim")),                 mock.patch.object(catalog_service, "assert_table_name_free", lambda *a: None),                 mock.patch.object(catalog_service, "_run_identity_transaction", identity):
            result = catalog_service.create_catalog(ORG, "Nuevo", "d", "t_nuevo", user=USER, modo_vigencia=mode)

        return result["catalogo_id"], sent

    def test_historico_nace_protegido(self):
        catalog_id, sent = self.create("historico")

        self.assertIn("proteccion_estado", sent["script"])
        self.assertIn("'PROTEGIDO'", sent["script"])
        self.assertIn(rc.control_for(rc.SCOPE_CATALOG, catalog_id).name, sent["controls"])
        self.assertIn(rc.control_for(rc.SCOPE_ORGANIZATION, ORG).name, sent["controls"])

    def test_normal_o_metadata_sin_migrar_conservan_el_alta_de_siempre(self):
        for mode, migrated in (("actual", True), ("historico", False)):
            with self.subTest(mode=mode, migrated=migrated), mock.patch.object(rg, "guards_active", lambda: migrated):
                catalog_id, sent = self.create(mode)

                self.assertNotIn("proteccion_estado", sent["script"])
                self.assertNotIn(rc.control_for(rc.SCOPE_CATALOG, catalog_id).name, sent["controls"])


if __name__ == "__main__":
    unittest.main()

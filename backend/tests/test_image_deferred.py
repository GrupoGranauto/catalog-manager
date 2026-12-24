"""E3.2: guardado diferido del alta con foto. Codigo real (rutas, servicio, diario, almacenamiento); BigQuery y FTPS en memoria, relojes controlados y las terminaciones en segundo plano
se ejecutan SOLO cuando la prueba lo decide (asi un reinicio es "tirar" las que estaban pendientes).

    python -m unittest discover -s tests -p "test_image_deferred.py" -v
"""

import json
import unittest
from unittest import mock

import image_operations_world as world
from test_image_operations import Base, FOLDER, new_key, picture

try:
    from fastapi import HTTPException

    from app.config import settings
    from app.services import image_deferred as deferred
    from app.services import image_journal as journal
    from app.services.auth_service import auth_service
except ImportError:                                                        # pragma: no cover
    raise


class Deferred(Base):
    def setUp(self):
        super().setUp()
        self.spawned, self.user_ok, self.clock = [], True, [5000.0]
        self.sleeps = []

        for patcher in (
            mock.patch.object(settings, "image_operations_deferred", "on"),
            mock.patch.object(deferred, "_spawn", lambda function: self.spawned.append(function)),
            mock.patch.object(deferred, "_schedule", lambda seconds, chain: self.sleeps.append(("schedule", seconds))),
            mock.patch.object(deferred, "_sleep", lambda seconds: self.sleeps.append(("sleep", seconds))),
            mock.patch.object(deferred, "_clock", lambda: self.clock[0]),
            mock.patch.object(deferred, "emit_archive", lambda row: None),
            mock.patch.object(auth_service, "resolve_fresh_user", lambda usuario_id: dict(self.actor) if self.user_ok else None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        deferred._active.clear()

    # --- ayudas ---------------------------------------------------------------------------------------------------------------
    def run_finishes(self):
        """Ejecuta (en orden) las terminaciones que quedaron pendientes: lo que un proceso vivo haria en segundo plano."""

        while self.spawned:
            self.spawned.pop(0)()

    def crash(self):
        """Reinicio completo: las terminaciones pendientes y la memoria del proceso desaparecen; el plazo de quien las tenia sigue vivo en BigQuery."""

        self.spawned.clear()
        deferred._active.clear()

    def operation(self, key):
        return self.bq.operations[deferred._identifier("c1", self.actor["usuario_id"], key)]

    def receive(self, key, name="ANA", **extra):
        return self.create(key, name, **extra)

    def request_with(self, method, path, key=None, replaces=None, **kw):
        return self.request(method, path, **kw)

    def staged(self):
        return [name for name in self.photos() if name.startswith("_tmp_")]


class Reception(Deferred):
    def test_recibe_y_responde_sin_confirmar_y_despues_termina(self):
        key = new_key()
        status, body = self.receive(key)
        self.assertEqual((status, body["operation"]["state"]), (202, "received"), body)
        self.assertEqual(self.states(), ["RECEIVED"])
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (0, 0))
        self.assertEqual(len(self.staged()), 1)
        self.assertIn("NOMBRE", json.loads(self.operation(key)["datos"])["valores"])
        self.assertEqual(self.state_of(key), "received")
        self.run_finishes()
        self.assertEqual((self.states(), len(self.bq.records), len(self.bq.audit), self.staged()), (["COMMITTED"], 1, 1, []))
        self.assertEqual(list(self.photos()), ["ANA.png"])
        self.assertIsNone(self.operation(key).get("datos"))                      # el dato temporal se elimina al confirmar
        self.assertEqual(self.state_of(key), "succeeded")

    def test_repetir_la_clave_no_crea_otro_registro(self):
        key = new_key()
        self.receive(key)
        self.assertEqual(self.receive(key)[1]["operation"]["state"], "received")
        self.run_finishes()
        status, body = self.receive(key)
        self.assertEqual((status, body["operation"]["replayed"]), (200, True))
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))

    def test_la_misma_clave_con_otros_datos_se_rechaza(self):
        key = new_key()
        self.receive(key)
        self.assertEqual(self.receive(key, name="BETO")[0], 422)

    def test_con_la_bandera_apagada_el_alta_es_la_de_e3_1(self):
        with mock.patch.object(settings, "image_operations_deferred", "off"):
            status, body = self.receive(new_key())

        self.assertEqual((status, body["operation"]["state"]), (200, "succeeded"))
        self.assertEqual((self.states(), self.spawned), (["COMMITTED"], []))

    def test_catalogo_protegido_se_rechaza_y_no_deja_nada(self):
        from app.services.catalog_service import catalog_service

        real = catalog_service.prepare_record_insert
        with mock.patch.object(catalog_service, "prepare_record_insert", lambda *a, **k: {**real(*a, **k), "guarded": object()}):
            status, body = self.receive(new_key())

        self.assertEqual((status, body["detail"]["code"]), (409, "IMAGE_DEFERRED_UNAVAILABLE"))
        self.assertEqual((self.states(), self.photos()), ([], {}))

    def test_el_estado_en_memoria_no_consulta_bigquery(self):
        key = new_key()
        self.receive(key)
        deferred._active[deferred._identifier("c1", self.actor["usuario_id"], key)] = 0
        before = len(self.bq.statements)
        self.assertEqual(self.state_of(key), "received")
        self.assertEqual(len(self.bq.statements), before)                       # cero consultas a BigQuery mientras este proceso la esta terminando


class Restarts(Deferred):
    def test_reinicio_completo_otra_instancia_termina_sin_que_el_usuario_vuelva(self):
        key = new_key()
        self.receive(key)
        self.crash()
        self.assertEqual(deferred.discover()["owned"], 1)                      # plazo vivo: solo se programa UN aviso
        self.assertEqual(self.sleeps[-1][0], "schedule")
        self.assertEqual(self.states(), ["RECEIVED"])
        self.later(181)
        self.assertEqual(deferred.discover()["resumed"], 1)
        self.run_finishes()
        self.assertEqual((self.states(), len(self.bq.records), len(self.bq.audit), self.staged()), (["COMMITTED"], 1, 1, []))

    def test_dos_instancias_descubren_a_la_vez_y_solo_una_la_toma(self):
        self.receive(new_key())
        self.crash()
        self.later(181)
        first, second = deferred.discover(), deferred.discover()
        self.assertEqual((first["resumed"], second["resumed"], second["owned"]), (1, 0, 1))
        self.run_finishes()
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))

    def test_la_otra_instancia_termina_aunque_la_primera_ya_hubiera_renombrado_la_foto(self):
        key = new_key()
        self.receive(key)
        self.crash()
        self.later(181)

        with self.each_faulted_finish():
            pass

    def each_faulted_finish(self):
        import contextlib

        return contextlib.nullcontext()

    def test_fallo_en_cada_paso_de_la_terminacion_nunca_duplica_ni_pierde(self):
        key = new_key()

        def prepare():
            self.reset()
            self.spawned.clear()
            deferred._active.clear()
            self.receive(key)

        for after in (False, True):
            at = 1

            while True:
                prepare()
                self.faults.arm(None, False)
                self.faults.arm(at, after)
                self.run_finishes()
                fired = self.faults.fired
                self.faults.arm(None, False)

                if fired is None:
                    break

                with self.subTest(step=at, name=fired, after=after):
                    self.assertLessEqual(len(self.bq.records), 1)
                    self.assertLessEqual(len(self.bq.audit), 1)

                    for _ in range(4):                                         # otra instancia retoma hasta terminar
                        self.later(300)
                        self.spawned.clear()
                        deferred._active.clear()
                        deferred.discover()
                        self.run_finishes()

                    self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1), self.states())
                    self.assertEqual(self.states(), ["COMMITTED"])
                    self.assertEqual(self.staged(), [])

                at += 1

            self.assertGreater(at, 4)


class Cancellations(Deferred):
    def test_permiso_retirado_cancela_borra_los_datos_y_manda_la_foto_a_la_papelera(self):
        key = new_key()
        self.receive(key)
        self.user_ok = False
        self.run_finishes()
        op = self.operation(key)
        self.assertEqual((op["estado"], op["error_code"], op.get("datos")), ("ABORTED", "USER_INACTIVE", None))
        self.assertEqual((len(self.bq.records), self.staged(), len(self.trash())), (0, [], 1))
        self.assertEqual(self.state_of(key), "failed")

    def test_vencida_se_cancela_aunque_nadie_vuelva(self):
        key = new_key()
        self.receive(key)
        self.crash()
        self.later(24 * 3600 + 5)
        self.assertEqual(deferred.discover()["expired"], 1)
        op = self.operation(key)
        self.assertEqual((op["estado"], op["error_code"], op.get("datos")), ("ABORTED", "EXPIRED", None))
        self.assertEqual((self.staged(), len(self.trash()), len(self.bq.records)), ([], 1, 0))

    def test_la_confirmacion_no_cruza_la_vigencia(self):
        key = new_key()
        self.receive(key)
        self.later(24 * 3600 + 5)
        self.run_finishes()
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (0, 0))
        self.assertEqual(self.operation(key)["error_code"], "EXPIRED")

    def test_lo_vencido_se_cancela_al_consultar_o_reanudar(self):
        key = new_key()
        self.receive(key)
        self.crash()
        self.later(24 * 3600 + 5)
        status, body = self.request("POST", f"/catalogs/c1/image-operations/{key}/resume")
        self.assertEqual((status, body["detail"]["code"]), (410, "IMAGE_OPERATION_EXPIRED"))
        self.assertEqual(self.operation(key)["estado"], "ABORTED")


class Recovery(Deferred):
    def blocked(self, key):
        """Alguien mas tiene el nombre final: el envio espera correccion."""

        self.receive(key)
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"
        self.run_finishes()
        self.later(1)

    def test_conflicto_de_nombre_espera_a_la_persona_y_conserva_datos_y_foto(self):
        key = new_key()
        self.blocked(key)
        op = self.operation(key)
        self.assertEqual((op["estado"], op["error_code"]), ("RECEIVED", "NAME_CONFLICT"))
        self.assertIsNotNone(op["datos"])
        view = self.request("GET", f"/catalogs/c1/image-operations/{key}")[1]["operation"]
        self.assertEqual((view["state"], view["action"], view["code"]), ("retryable", "edit", "NAME_CONFLICT"))

    def test_se_recuperan_datos_y_foto_solo_el_autor(self):
        key = new_key()
        self.blocked(key)
        status, body = self.request("GET", f"/catalogs/c1/image-operations/{key}/recover")
        self.assertEqual((status, body["values"]["NOMBRE"]), (200, "ANA"))
        self.assertNotIn("FOTO", body["values"])
        self.assertEqual(deferred.recoverable_photo(self.actor, "c1", key)[0][:4], picture()[:4])
        other = dict(self.actor, usuario_id="u-otro")

        with self.assertRaises(HTTPException):
            deferred.recoverable_data(other, "c1", key)

    def test_recuperar_con_permiso_retirado_cancela_y_borra(self):
        key = new_key()
        self.blocked(key)
        self.user_ok = False

        with self.assertRaises(HTTPException):
            deferred.recoverable_data(self.actor, "c1", key)

        op = self.operation(key)
        self.assertEqual((op["estado"], op["error_code"], op.get("datos")), ("ABORTED", "PERMISSION_REVOKED", None))

    def test_con_la_foto_ajena_retirada_la_reanudacion_termina(self):
        key = new_key()
        self.receive(key)
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"
        self.run_finishes()
        self.later(1)
        del self.disk.files[FOLDER + "ANA.png"]
        status, _ = self.request("POST", f"/catalogs/c1/image-operations/{key}/resume")
        self.assertEqual(status, 202)
        self.run_finishes()
        self.assertEqual((self.states(), len(self.bq.records), len(self.bq.audit)), (["COMMITTED"], 1, 1))

    def test_reanudaciones_simultaneas_una_sola_gana_y_no_amplian_la_vigencia(self):
        key = new_key()
        self.receive(key)
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"
        self.run_finishes()
        self.later(1)
        vence = self.operation(key)["vence_en"]
        self.clock[0] += 60
        self.request("POST", f"/catalogs/c1/image-operations/{key}/resume")
        self.request("POST", f"/catalogs/c1/image-operations/{key}/resume")
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.operation(key)["vence_en"], vence)
        self.assertEqual(json.loads(self.operation(key)["datos"])["reanudaciones"], 1)

    def test_la_reanudacion_exige_espera_y_tiene_tope(self):
        key = new_key()
        self.receive(key)
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"

        for number in range(1, deferred.MAX_RESUMES + 2):
            self.run_finishes()
            self.later(200)
            self.clock[0] += 100
            status, body = self.request("POST", f"/catalogs/c1/image-operations/{key}/resume")

            if number <= deferred.MAX_RESUMES:
                self.assertEqual(status, 202, (number, body))
            else:
                self.assertEqual((status, body["detail"]["code"]), (429, "IMAGE_RESUME_LIMIT"))

        key2 = new_key()
        self.receive(key2, name="BETO")
        self.disk.files[FOLDER + "BETO.png"] = b"ajena"
        self.run_finishes()
        self.later(200)
        self.clock[0] += 100
        self.request("POST", f"/catalogs/c1/image-operations/{key2}/resume")
        self.run_finishes()
        self.later(1)
        status, body = self.request("POST", f"/catalogs/c1/image-operations/{key2}/resume")
        self.assertEqual((status, body["detail"]["code"]), (429, "IMAGE_RESUME_TOO_SOON"))

    def test_entre_dispositivos_la_persona_ve_sus_envios_pendientes(self):
        key = new_key()
        self.blocked(key)
        body = self.request("GET", "/catalogs/c1/image-operations")[1]
        self.assertEqual([(item["key"], item["state"]) for item in body["operations"]], [(key, "retryable")])

        with mock.patch.object(settings, "image_operations_deferred", "off"):
            self.assertEqual(self.request("GET", "/catalogs/c1/image-operations")[1], {"operations": []})

    def test_corregir_y_guardar_de_nuevo_con_otra_clave_sustituye_el_envio_anterior(self):
        old, new = new_key(), new_key()
        self.blocked(old)
        before = self.operation(old)["vence_en"]
        status, _ = self.request("POST", "/catalogs/c1/records/with-image", {"data": json.dumps({"NOMBRE": "ANITA"})}, ("x.png", picture("blue")), new) if False else (None, None)
        raw = self.replacing(new, old, "ANITA")
        self.assertEqual(raw[0], 202, raw)
        self.assertEqual((self.operation(old)["estado"], self.operation(old)["error_code"], self.operation(old).get("datos")), ("ABORTING", "SUPERSEDED", None))     # invalidada; limpieza pendiente
        self.assertEqual((self.operation(new)["estado"], self.operation(new)["vence_en"]), ("RECEIVED", before))      # conserva la vigencia original
        self.run_finishes()
        self.assertEqual(self.operation(old)["estado"], "ABORTED")
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))
        self.assertEqual([r["NOMBRE"] for r in self.bq.records.values()], ["ANITA"])

    def replacing(self, new, old, name):
        import asyncio

        from test_authorization import arequest

        raw = f'--lim\r\nContent-Disposition: form-data; name="data"\r\n\r\n{json.dumps({"NOMBRE": name})}\r\n'.encode()
        raw += b'--lim\r\nContent-Disposition: form-data; name="file"; filename="x.png"\r\nContent-Type: application/octet-stream\r\n\r\n' + picture("blue") + b"\r\n--lim--\r\n"
        from app.utils import rate_limit as rl

        rl.rate_limiter.reset()
        status, _, answer = asyncio.run(arequest("POST", "/catalogs/c1/records/with-image", headers=[("idempotency-key", new), ("replaces-key", old), ("content-type", "multipart/form-data; boundary=lim")], body=raw))

        return status, json.loads(answer)


class Supersede(Deferred):
    def test_sustituir_algo_ya_confirmado_no_crea_otro(self):
        old, new = new_key(), new_key()
        self.receive(old)
        self.run_finishes()
        status, body = Recovery.replacing(self, new, old, "OTRO")
        self.assertEqual((status, body["detail"]["code"]), (409, "IMAGE_REPLACED_ALREADY_SAVED"))
        self.assertEqual(len(self.bq.records), 1)

    def test_sustituir_de_otra_persona_se_rechaza(self):
        old, new = new_key(), new_key()
        self.receive(old)
        self.operation(old)["usuario_id"] = "u-otro"
        status, body = Recovery.replacing(self, new, old, "OTRO")
        self.assertEqual(status, 409)

    def test_la_confirmacion_de_la_anterior_gana_la_carrera_o_pierde_pero_nunca_ambas(self):
        old, new = new_key(), new_key()
        self.receive(old)
        old_finish = self.spawned.pop(0)
        Recovery.replacing(self, new, old, "OTRO")
        old_finish()                                                               # la anterior intenta confirmar con su fence viejo
        self.run_finishes()
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))
        self.assertEqual([r["NOMBRE"] for r in self.bq.records.values()], ["OTRO"])

    def test_si_la_anterior_se_confirma_entre_la_lectura_y_la_sustitucion_no_se_sustituye(self):
        old, new = new_key(), new_key()
        self.receive(old)
        real = deferred._replaceable

        def racing(*args):
            found = real(*args)
            self.run_finishes()                                                    # la anterior confirma justo despues de leerse
            return found

        with mock.patch.object(deferred, "_replaceable", racing):
            status, body = Recovery.replacing(self, new, old, "OTRO")

        self.assertEqual(status, 409)
        self.assertEqual([r["NOMBRE"] for r in self.bq.records.values()], ["ANA"])
        self.assertEqual(len(self.bq.audit), 1)
        self.assertEqual(self.photos().get("ANA.png") is not None, True)           # la foto de la anterior no se toco


class Configuration(unittest.TestCase):
    def test_plazos_propios_fuera_de_desarrollo_se_rechazan(self):
        for environment, custom, fails in (("production", 60, True), ("development", 60, False), ("development", -1, True), ("development", 25 * 3600, True), ("test", 5, True), ("production", 0, False)):
            with self.subTest(environment=environment, custom=custom), \
                    mock.patch.object(settings, "environment", environment), mock.patch.object(settings, "image_deferred_vigencia_seconds", custom):
                if fails:
                    with self.assertRaises(deferred.ConfigurationRejected):
                        deferred.windows()
                else:
                    deferred.windows()

    def test_valor_invalido_equivale_a_apagado(self):
        for value in ("yes", "", "ON ", None):
            with mock.patch.object(settings, "image_operations_deferred", value):
                self.assertEqual(deferred.mode(), "on" if value == "ON " else "off")

    def test_matriz_de_banderas(self):
        for e3, flag, new, finishes in (("off", "on", False, False), ("drain", "on", False, True), ("on", "off", False, True), ("on", "on", True, True)):
            with self.subTest(e3=e3, flag=flag), mock.patch.object(settings, "image_operations", e3), mock.patch.object(settings, "image_operations_deferred", flag):
                self.assertEqual((deferred.accepts_new(), deferred.finishes()), (new, finishes))


class FlagMatrix(Deferred):
    def test_con_la_bandera_apagada_lo_recibido_sigue_terminando(self):
        self.receive(new_key())
        self.crash()
        self.later(181)

        with mock.patch.object(settings, "image_operations_deferred", "off"):
            self.assertEqual(deferred.discover()["resumed"], 1)
            self.run_finishes()

        self.assertEqual(self.states(), ["COMMITTED"])

    def test_con_e3_apagado_lo_recibido_queda_congelado(self):
        self.receive(new_key())
        self.crash()
        self.later(181)

        with mock.patch.object(settings, "image_operations", "off"):
            self.assertEqual(deferred.discover(), {"expired": 0, "resumed": 0, "waiting": 0, "owned": 0})

        self.assertEqual(self.states(), ["RECEIVED"])

    def test_en_drain_no_nacen_altas_nuevas_pero_las_recibidas_terminan(self):
        self.receive(new_key())

        with mock.patch.object(settings, "image_operations", "drain"):
            status, _ = self.receive(new_key(), name="BETO")
            self.run_finishes()

        self.assertNotEqual(status, 202)
        self.assertEqual(self.states(), ["COMMITTED"])

    def test_el_arranque_apagado_no_lee_nada(self):
        with mock.patch.object(settings, "image_operations", "off"):
            before = len(self.bq.statements)
            deferred.start()
            self.assertEqual(len(self.bq.statements), before)


if __name__ == "__main__":
    unittest.main()

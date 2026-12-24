"""F16-OPT-01: la limpieza del envio sustituido va despues de aceptar el nuevo. Caidas, reintentos, vencimiento y terminaciones simultaneas sin duplicar registros, fotos ni auditorias.
Mismo mundo simulado que test_image_deferred.py: nada sale del proceso.

    python -m unittest discover -s tests -p "test_image_deferred_supersede.py" -v
"""

import unittest
from unittest import mock

import test_image_deferred as base
from test_image_operations import FOLDER, new_key, picture

from app.services import image_deferred as deferred
from app.services import image_journal as journal
from app.services import image_operations as ops


class ProcessDied(BaseException):
    """El proceso muere a media limpieza: nadie la captura."""


class Superseding(base.Deferred):
    def replacing(self, new, old, name="ANA"):
        return base.Recovery.replacing(self, new, old, name)

    def waiting(self, **extra):
        """Un envio recibido que espera a la persona (otro tenia el nombre final, que despues queda libre)."""

        key = new_key()
        self.receive(key, **extra)
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"
        self.run_finishes()
        self.later(1)
        del self.disk.files[FOLDER + "ANA.png"]

        return key

    def outcome(self):
        return len(self.bq.records), len(self.bq.audit), sorted(self.photos())

    def superseded(self, key):
        op = self.operation(key)

        return op["estado"], op["error_code"], op.get("datos")


class Deferral(Superseding):
    def test_acepta_sin_limpiar_y_la_limpieza_va_despues(self):
        old, new = self.waiting(), new_key()
        before = len(self.bq.statements)
        status, body = self.replacing(new, old)

        self.assertEqual((status, body["operation"]["state"]), (202, "received"), body)
        self.assertEqual(self.bq.statements[before:], ["select", "select", "reserve", "supersede"])      # dos lecturas y dos escrituras: nada de la limpieza
        self.assertEqual(self.superseded(old), ("ABORTING", "SUPERSEDED", None))                          # ya invalidado, pendiente de retirar
        self.assertEqual(len(self.staged()), 2)
        self.run_finishes()
        self.assertEqual(self.superseded(old), ("ABORTED", "SUPERSEDED", None))
        self.assertEqual((self.staged(), self.outcome()), ([], (1, 1, ["ANA.png"])))

    def test_el_anterior_invalidado_no_se_puede_reanudar(self):
        old, new = self.waiting(), new_key()
        self.replacing(new, old)
        status, _ = self.request("POST", f"/catalogs/c1/image-operations/{old}/resume")
        self.assertEqual(status, 409)
        self.assertEqual(self.state_of(old), "failed")


class Crashes(Superseding):
    def test_caida_antes_de_limpiar_otra_instancia_la_completa(self):
        old, new = self.waiting(), new_key()
        self.replacing(new, old)
        self.crash()
        self.later(181)
        deferred.discover()
        self.run_finishes()

        self.assertEqual(self.superseded(old), ("ABORTED", "SUPERSEDED", None))
        self.assertEqual((self.staged(), self.outcome()), ([], (1, 1, ["ANA.png"])))

    def test_caida_durante_la_limpieza_se_retoma_cuando_vence_el_plazo(self):
        old, new = self.waiting(), new_key()
        self.replacing(new, old)

        with mock.patch.object(ops.storage, "undo", side_effect=ProcessDied()):
            with self.assertRaises(ProcessDied):
                self.run_finishes()

        self.crash()
        self.assertEqual(self.operation(old)["estado"], "ABORTING")
        deferred.discover()                                        # otra instancia, con el plazo aun vivo: no lo toca
        self.assertEqual((self.spawned, self.operation(old)["estado"]), ([], "ABORTING"))
        self.later(181)
        deferred.discover()
        self.run_finishes()
        self.assertEqual(self.superseded(old), ("ABORTED", "SUPERSEDED", None))
        self.assertEqual((self.staged(), self.outcome()), ([], (1, 1, ["ANA.png"])))

    def test_dos_instancias_limpian_a_la_vez_y_solo_una_retira(self):
        old, new = self.waiting(), new_key()
        self.replacing(new, old)
        real = ops.storage.undo

        with mock.patch.object(ops.storage, "undo", side_effect=real) as undo:
            deferred.discover()                                    # una segunda instancia la ve antes de que la primera la tome
            self.run_finishes()

        self.assertEqual(undo.call_count, 1)
        self.assertEqual((self.superseded(old)[0], self.operation(old)["intentos"]), ("ABORTED", 1))
        self.assertEqual(self.outcome(), (1, 1, ["ANA.png"]))

    def test_una_limpieza_que_falla_conserva_la_marca_y_se_reintenta(self):
        old, new = self.waiting(), new_key()

        with mock.patch.object(ops.storage, "undo", side_effect=ConnectionError()):
            self.assertEqual(self.replacing(new, old)[0], 202)
            self.run_finishes()

        self.assertEqual(self.superseded(old), ("ABORTING", "SUPERSEDED", None))
        self.later(181)
        ops.sweep()
        self.assertEqual(self.superseded(old), ("ABORTED", "SUPERSEDED", None))
        self.assertEqual((self.staged(), self.outcome()), ([], (1, 1, ["ANA.png"])))

    def test_la_limpieza_recuperada_nunca_toca_la_foto_final(self):
        """Mismo nombre y misma foto: la nueva ya le dio el nombre final y aun no confirma. La limpieza de la anterior no puede llevarsela."""

        old, new = self.waiting(content=picture("blue")), new_key()

        with mock.patch.object(ops.storage, "undo", side_effect=ConnectionError()):
            self.replacing(new, old)
            self.spawned.pop()                                     # la limpieza (ultima en lanzarse) no llega a ejecutarse

        self.crash()
        staged = next(name for name in self.staged() if self.operation(new)["operacion_id"].replace("-", "") in name)
        self.disk.files[FOLDER + "ANA.png"] = self.disk.files.pop(FOLDER + staged)
        self.later(181)
        ops.sweep()

        self.assertIn("ANA.png", self.photos())
        deferred.discover()
        self.run_finishes()
        self.assertEqual(self.outcome(), (1, 1, ["ANA.png"]))


class Simultaneous(Superseding):
    def superseding_during(self, target, new, old, name):
        """La sustitucion llega justo antes de que la terminacion de la anterior llame a `target`."""

        owner, attribute = target
        real = getattr(owner, attribute)
        answers = []

        def racing(*args, **kwargs):
            if not answers:
                answers.append(self.replacing(new, old, name))

            return real(*args, **kwargs)

        with mock.patch.object(owner, attribute, racing):
            self.spawned.pop(0)()

        return answers[0]

    def test_sustituida_antes_de_renombrar_la_anterior_retira_su_propia_foto(self):
        old, new = new_key(), new_key()
        self.receive(old)
        status, _ = self.superseding_during((ops.storage, "finalize"), new, old, "ANA")

        self.assertEqual(status, 202)
        self.run_finishes()
        self.assertEqual(self.outcome(), (1, 1, ["ANA.png"]))
        self.assertEqual(self.operation(new)["estado"], "COMMITTED")
        self.assertEqual(ops.storage.digest(self.photos()["ANA.png"]), self.operation(new)["sha256"])

    def test_sustituida_entre_renombrar_y_confirmar_no_queda_una_foto_suelta(self):
        old, new = new_key(), new_key()
        self.receive(old)
        status, _ = self.superseding_during((journal, "confirm"), new, old, "OTRO")

        self.assertEqual(status, 202)
        self.run_finishes()
        self.assertEqual(self.outcome(), (1, 1, ["OTRO.png"]))

    def test_dos_sustituciones_del_mismo_envio_solo_una_gana(self):
        old, first, second = self.waiting(), new_key(), new_key()
        real = deferred._replaceable
        answers = []

        def racing(*args):
            found = real(*args)

            if not answers:
                answers.append(None)
                answers[0] = self.replacing(second, old, "BETO")

            return found

        with mock.patch.object(deferred, "_replaceable", racing):
            status, body = self.replacing(first, old, "CARLA")

        self.assertEqual((status, body["detail"]["code"], answers[0][0]), (409, "IMAGE_REPLACE_UNAVAILABLE", 202))
        self.run_finishes()
        self.assertEqual((self.outcome(), [r["NOMBRE"] for r in self.bq.records.values()]), ((1, 1, ["BETO.png"]), ["BETO"]))
        self.assertEqual(self.staged(), [])

    def test_sustituir_la_sustituta_antes_de_limpiar_la_primera(self):
        old, second, third = self.waiting(), new_key(), new_key()
        self.replacing(second, old)
        self.later(1)                                              # en BigQuery el reloj avanza entre dos peticiones
        self.assertEqual(self.replacing(third, second)[0], 202)
        self.run_finishes()

        self.assertEqual(self.outcome(), (1, 1, ["ANA.png"]))
        self.assertEqual(self.states(), ["ABORTED", "ABORTED", "COMMITTED"])


class Retries(Superseding):
    def test_repetir_la_sustitucion_aceptada_devuelve_su_estado(self):
        old, new = self.waiting(), new_key()
        self.replacing(new, old)
        status, body = self.replacing(new, old)                    # se perdio la respuesta y el formulario reenvia igual

        self.assertEqual((status, body["operation"]["state"]), (202, "received"), body)
        self.run_finishes()
        status, body = self.replacing(new, old)
        self.assertEqual((status, body["operation"]["replayed"]), (200, True), body)
        self.assertEqual(self.outcome(), (1, 1, ["ANA.png"]))

    def test_reintento_de_una_sustitucion_a_medias_tambien_invalida_la_anterior(self):
        old, new = self.waiting(), new_key()

        with mock.patch.object(journal, "receive_superseding", side_effect=journal.Unconfirmed()):
            self.assertEqual(self.replacing(new, old, "OTRO")[0], 503)

        self.later(1)
        status, body = self.replacing(new, old, "OTRO")
        self.assertEqual((status, body["operation"]["state"]), (202, "received"), body)
        self.assertEqual(self.superseded(old), ("ABORTING", "SUPERSEDED", None))
        self.run_finishes()
        self.assertEqual((self.states(), self.outcome()), (["ABORTED", "COMMITTED"], (1, 1, ["OTRO.png"])))


class Refused(Superseding):
    def test_vencida_o_ya_guardada_no_se_sustituye_ni_se_limpia_nada(self):
        saved = new_key()
        self.receive(saved, name="SARA")
        self.run_finishes()
        status, body = self.replacing(new_key(), saved, "OTRO")
        self.assertEqual((status, body["detail"]["code"], self.spawned), (409, "IMAGE_REPLACED_ALREADY_SAVED", []))

        expired = self.waiting()
        self.later(90000)
        status, body = self.replacing(new_key(), expired, "OTRO")
        self.assertEqual((status, body["detail"]["code"], self.spawned), (409, "IMAGE_REPLACE_UNAVAILABLE", []))
        self.assertEqual((self.states(), len(self.bq.records), len(self.bq.audit)), (["COMMITTED", "RECEIVED"], 1, 1))


class Timing(Superseding):
    def test_la_recepcion_registra_sus_tramos_sin_datos_personales(self):
        old, new = self.waiting(), new_key()

        with self.assertLogs("app.image_deferred", level="INFO") as logs:
            self.replacing(new, old, "NOMBRESECRETO")

        line = next(text for text in logs.output if "image_deferred_reception" in text)

        for part in ("outcome=received", "replacement=1", "first=", "uptime_s=", "total_ms=", "authorize_ms=", "image_ms=", "reads_ms=", "reserve_ms=", "stage_ms=", "mark_ms="):
            self.assertIn(part, line)

        for private in ("NOMBRESECRETO", new, old, self.actor["usuario_id"], self.actor["email"], "c1", "orgA", "Fotos"):
            self.assertNotIn(private, line)


if __name__ == "__main__":
    unittest.main()

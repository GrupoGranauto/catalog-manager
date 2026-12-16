"""CAT-LOOKUP etapa 2: altas, ediciones y bajas Normales protegidas (CL-02, CL-04, CL-06, CL-12, CL-19 simulados). Sin red; datos sinteticos.

Escenario: ORIGEN (catalogo 1, llave STRING `clave` declarada + `nombre`) y DESTINO (catalogo 2, `descripcion` + campo REFERENCIA `marca` -> origen).
"""

import unittest
from unittest import mock

from reference_stage2_world import ABORT_MESSAGE, ORG, StageTwoBase, cid

from app.services import reference_control as rc
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service

USER = "u-1"
O, D = cid(1), cid(2)


class Scenario(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, O, "marca")
        self.w.add(O, "r-a", clave="A1", nombre="Uno")
        self.w.reserve(O, "A1", "r-a")

    def origin_keys(self):
        return sorted(row["clave"] for row in self.w.rows(O))


class OriginWrites(Scenario):
    def test_alta_normaliza_guarda_y_reserva_en_la_misma_transaccion(self):
        result = catalog_service.create_record(O, {"clave": "  b2 ", "nombre": "Dos"}, USER)

        self.assertEqual(self.origin_keys(), ["A1", "b2"])                                   # se guarda limpia (NFC/trim), no en mayusculas
        reservation = [r for r in self.w.reservations if r["entidad"] == result["registro_id"]]
        self.assertEqual([r["llave_normalizada"] for r in reservation], ["B2"])
        self.assertEqual(self.w.lock_log, [rc.control_for(rc.SCOPE_CATALOG, O).name])        # solo su control (una escritura no toma el de la organizacion)

    def test_llave_repetida_con_otra_capitalizacion_se_rechaza_sin_escribir(self):
        self.assertRejected(rk.REFERENCE_KEY_NOT_UNIQUE, lambda: catalog_service.create_record(O, {"clave": "a1"}, USER))
        self.assertEqual(self.origin_keys(), ["A1"])
        self.assertEqual(len(self.w.reservations), 1)

    def test_valor_reservado_por_otra_entidad_no_se_reutiliza(self):
        self.w.reserve(O, "OLD", "r-borrado")                                               # su registro ya no existe: la reserva es permanente (P3)

        self.assertRejected(rk.REFERENCE_KEY_RESERVED, lambda: catalog_service.create_record(O, {"clave": "old"}, USER))
        self.assertEqual(self.origin_keys(), ["A1"])

    def test_llave_declarada_es_obligatoria_y_no_se_sanea_en_silencio(self):
        self.assertRejected(rk.REFERENCE_KEY_REQUIRED, lambda: catalog_service.create_record(O, {"nombre": "sin llave"}, USER))
        self.assertRejected(rk.REFERENCE_KEY_REQUIRED, lambda: catalog_service.create_record(O, {"clave": "   "}, USER))
        self.assertRejected(rk.REFERENCE_VALUE_INVALID, lambda: catalog_service.create_record(O, {"clave": "x\u0007y"}, USER))
        self.assertEqual(self.w.commits, 0)

    def test_maximo_de_registros_activos_del_origen(self):
        with mock.patch.object(rk, "MAX_ORIGIN_ROWS", 1):
            self.assertRejected(rk.REFERENCE_ORIGIN_TOO_LARGE, lambda: catalog_service.create_record(O, {"clave": "Z9"}, USER))

    def test_cambiar_una_llave_referenciada_es_409_y_no_escribe(self):
        self.w.add(D, "d-1", marca="A1")

        self.assertRejected(rk.REFERENCE_IN_USE, lambda: catalog_service.update_record(O, "r-a", {"clave": "A2"}, USER))
        self.assertEqual(self.origin_keys(), ["A1"])

    def test_cambiar_una_llave_libre_reserva_la_nueva_y_conserva_la_anterior(self):
        catalog_service.update_record(O, "r-a", {"clave": "A2"}, USER)

        self.assertEqual(self.origin_keys(), ["A2"])
        self.assertEqual(sorted(r["llave_normalizada"] for r in self.w.reservations), ["A1", "A2"])
        # La anterior sigue atada a r-a: otro registro no puede tomarla (sin reutilizacion).
        self.assertRejected(rk.REFERENCE_KEY_RESERVED, lambda: catalog_service.create_record(O, {"clave": "A1"}, USER))

    def test_editar_otro_campo_no_exige_la_llave_y_un_registro_inexistente_es_404(self):
        catalog_service.update_record(O, "r-a", {"nombre": "Otro"}, USER)
        self.assertEqual(self.w.rows(O)[0]["nombre"], "Otro")

        self.assertRejected("Registro no encontrado", lambda: catalog_service.update_record(O, "no-existe", {"nombre": "x"}, USER))

    def test_sin_borrado_fisico_con_llave_declarada(self):
        self.assertRejected(rk.REFERENCE_DELETE_FORBIDDEN, lambda: catalog_service.delete_record(O, "r-a"))
        self.assertEqual(self.origin_keys(), ["A1"])
        self.assertEqual(self.client.queries[-1][0].lstrip()[:30].startswith("SELECT CONCAT((SELECT"), True)   # solo se leyo el plan


class DestinationWrites(Scenario):
    def test_alta_con_referencia_existente_y_activa(self):
        catalog_service.create_record(D, {"descripcion": "ok", "marca": " a1"}, USER)

        self.assertEqual([row["marca"] for row in self.w.rows(D)], ["a1"])
        # Destino + origen bloqueados en orden ascendente (CL-F1).
        self.assertEqual(self.w.lock_log, [rc.control_for(rc.SCOPE_CATALOG, O).name, rc.control_for(rc.SCOPE_CATALOG, D).name])   # O < D: orden ascendente

    def test_referencia_inexistente_inactiva_o_en_conflicto_se_rechaza_sin_escribir(self):
        self.assertRejected(rk.REFERENCE_KEY_NOT_FOUND, lambda: catalog_service.create_record(D, {"marca": "NOPE"}, USER))

        self.w.add(O, "r-b", clave="B1", _activo=False)
        self.assertRejected(rk.REFERENCE_KEY_INACTIVE, lambda: catalog_service.create_record(D, {"marca": "B1"}, USER))

        self.w.add(O, "r-c", clave="c1")
        self.w.add(O, "r-d", clave="C1 ")                                                   # conflicto anterior a la declaracion: explicito, sin reparacion automatica
        self.assertRejected(rk.REFERENCE_KEY_CONFLICT, lambda: catalog_service.create_record(D, {"marca": "C1"}, USER))

        self.assertEqual(self.w.rows(D), [])

    def test_edicion_valida_la_referencia_escrita(self):
        self.w.add(D, "d-1", marca="A1")

        self.assertRejected(rk.REFERENCE_KEY_NOT_FOUND, lambda: catalog_service.update_record(D, "d-1", {"marca": "ZZ"}, USER))
        self.assertEqual(self.w.rows(D)[0]["marca"], "A1")

    def test_baja_del_destino_bajo_controles_y_404_si_no_existe(self):
        self.w.add(D, "d-1", marca="A1")

        catalog_service.delete_record(D, "d-1")
        self.assertEqual(self.w.rows(D), [])
        self.assertRejected("Registro no encontrado", lambda: catalog_service.delete_record(D, "d-1"))

    def test_origen_sin_llave_declarada_rechaza_valores_nuevos(self):
        self.w.key_field(O)["clave_referencia"] = False                                     # retirada (reservada)

        self.assertRejected(rk.REFERENCE_KEY_NOT_DECLARED, lambda: catalog_service.create_record(D, {"marca": "A1"}, USER))
        catalog_service.create_record(D, {"descripcion": "sin referencia"}, USER)           # sin valor de referencia sigue permitido


class ConcurrencyAndAborts(Scenario):
    def test_altas_concurrentes_con_la_misma_llave_solo_una_confirma(self):
        """CL-02 (simulado): B toma el control mientras A lo tiene -> aborta; agota 3 reintentos -> 409 CATALOG_BUSY. Solo A escribe."""

        outcome = {}

        def concurrent():
            try:
                catalog_service.create_record(O, {"clave": "N1"}, USER)
            except Exception as error:                                                       # noqa: BLE001
                outcome["b"] = error

        self.w.during_write = concurrent
        catalog_service.create_record(O, {"clave": "n1 "}, USER)

        self.assertEqual(outcome["b"].detail["code"], rk.CATALOG_BUSY)
        self.assertEqual(self.pauses, [1, 2, 3])                                             # maximo 3 reintentos con espera aleatoria
        self.assertEqual(self.origin_keys(), ["A1", "n1"])

    def test_misma_llave_planificada_antes_y_ejecutada_despues_se_rechaza(self):
        """B leyo el plan antes de que A confirmara; al tomar el control ve la fila de A: NOT_UNIQUE, nada escrito."""

        late = catalog_service.prepare_record_insert(O, {"clave": "M1"}, USER, "r-late")
        catalog_service.create_record(O, {"clave": "m1"}, USER)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.execute(late["guarded"], late["plain_config"])

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_NOT_UNIQUE)
        self.assertEqual(self.origin_keys(), ["A1", "m1"])

    def test_llaves_distintas_con_abortos_transitorios_reintentan_y_escriben_una_vez(self):
        self.w.aborts = 2

        catalog_service.create_record(O, {"clave": "K1"}, USER)
        catalog_service.create_record(O, {"clave": "K2"}, USER)

        self.assertEqual(self.pauses, [1, 2])
        self.assertEqual(self.origin_keys(), ["A1", "K1", "K2"])

    def test_alta_en_destino_contra_cambio_de_llave_en_origen(self):
        """El destino planifica con A1; el origen cambia A1 -> A9 (libre) antes de que el destino tome los controles: la referencia ya no existe -> 409, nada escrito."""

        late = catalog_service.prepare_record_insert(D, {"marca": "A1"}, USER, "d-late")
        catalog_service.update_record(O, "r-a", {"clave": "A9"}, USER)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.execute(late["guarded"], late["plain_config"])

        self.assertEqual(caught.exception.code, rk.REFERENCE_KEY_NOT_FOUND)
        self.assertEqual(self.w.rows(D), [])

    def test_configuracion_cambiada_entre_el_plan_y_la_transaccion(self):
        late = catalog_service.prepare_record_insert(D, {"marca": "A1"}, USER, "d-late")
        self.w.reference(D, O, "otra_marca")                                                 # nueva configuracion confirmada entretanto

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.execute(late["guarded"], late["plain_config"])

        self.assertEqual(caught.exception.code, rk.REFERENCE_CONFIG_CHANGED)
        self.assertEqual(self.w.rows(D), [])

    def test_retiro_de_la_declaracion_con_un_alta_en_vuelo(self):
        """El alta planifico con la llave declarada; el retiro confirma antes de que tome los controles: 409 por configuracion cambiada, nada escrito."""

        self.w.fields = [f for f in self.w.fields if not (f["catalogo_id"] == D and f["referencia"])]        # el retiro exige no tener referencias entrantes
        late = catalog_service.prepare_record_insert(O, {"clave": "R1"}, USER, "r-late")
        self.w.key_field(O)["clave_referencia"] = False

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.execute(late["guarded"], late["plain_config"])

        self.assertEqual(caught.exception.code, rk.REFERENCE_CONFIG_CHANGED)
        self.assertEqual(self.origin_keys(), ["A1"])

    def test_la_libreria_no_reenvia_el_script_por_su_cuenta(self):
        real, sent = self.client.query, []

        def spy(sql, *args, **kwargs):
            if str(sql).startswith(rg.PLAN_MARK):
                sent.append(kwargs.get("job_retry", "por omision"))

            return real(sql, *args, **kwargs)

        with mock.patch.object(self.client, "query", spy):
            catalog_service.create_record(O, {"clave": "J1"}, USER)

        self.assertEqual(sent, [None])

    def test_abortos_persistentes_terminan_en_409_sin_escritura(self):
        self.w.aborts = 10

        self.assertRejected(rk.CATALOG_BUSY, lambda: catalog_service.create_record(O, {"clave": "Q1"}, USER))
        self.assertEqual(self.origin_keys(), ["A1"])
        self.assertEqual(self.pauses, [1, 2, 3])

    def test_control_ausente_rechaza_sin_escribir(self):
        self.w.controls.discard(rc.control_for(rc.SCOPE_CATALOG, O).name)

        self.assertRejected(rk.REFERENCE_CONTROL_MISSING, lambda: catalog_service.create_record(D, {"marca": "A1"}, USER))
        self.assertEqual(self.w.rows(D), [])


class SwitchAndScope(StageTwoBase):
    def test_protecciones_activas_con_el_interruptor_apagado(self):
        self.w.catalog(1, key="clave")
        self.w.add(cid(1), "r-a", clave="A1")

        self.assertFalse(rg.rk and __import__("app.config", fromlist=["settings"]).settings.reference_keys_enabled)
        self.assertRejected(rk.REFERENCE_KEY_NOT_UNIQUE, lambda: catalog_service.create_record(cid(1), {"clave": "a1"}, USER))

    def test_catalogo_no_involucrado_conserva_una_sola_sentencia(self):
        self.w.catalog(3, extra=[("texto", "STRING")])

        catalog_service.create_record(cid(3), {"texto": "x"}, USER)

        writes = [sql for sql, _, _ in self.client.queries if "INSERT" in sql]
        self.assertEqual(len(writes), 1)
        self.assertNotIn("BEGIN TRANSACTION", writes[0])

    def test_metadata_sin_migrar_no_lee_plan(self):
        self.w.catalog(3, extra=[("texto", "STRING")])

        with mock.patch("app.services.reference_key_service.schema_present", return_value=False):
            catalog_service.create_record(cid(3), {"texto": "x"}, USER)

        self.assertFalse(any("cm_ref_plan" in sql or "IFNULL(TO_JSON_STRING" in sql for sql, _, _ in self.client.queries))


if __name__ == "__main__":
    unittest.main()

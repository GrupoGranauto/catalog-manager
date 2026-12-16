"""CAT-LOOKUP etapa 1: declaracion y retiro de la llave de referencia con BigQuery SIMULADO (tests/reference_world.py). Sin red ni BigQuery real.

Cubre: declaracion valida e idempotente, controles negativos (campo, tipo, catalogo, «conservar bajas», tabla, duplicados, nulos, invalidos, 50 000), reserva permanente (no reutilizar llaves
mediante retiro y nueva declaracion), retiro protegido, concurrencia (gana el primero que confirma, reintento acotado, CATALOG_BUSY), ciclo de vida de los controles (creacion idempotente,
faltante = falla cerrado, reparacion auditada, eliminacion solo en el plan de eliminacion), integridad igual en E2 off/drain/on, auditoria y funcion apagada.

    python -m unittest tests.test_reference_key_service -v          (desde backend/, con PYTHONPATH=tests)
"""

import unittest
from unittest import mock

import reference_world as rw
from reference_world import CAT, F_CALC, F_CODE, F_DATE, F_NAME, F_NUM, F_OLD, ORG, OTHER_CAT

with mock.patch("google.cloud.bigquery.Client"):
    from app.config import settings
    from app.services import catalog_service as catalog_mod
    from app.services import reference_control as rc
    from app.services import reference_key_service as service_mod
    from app.services import reference_keys as rk
    from app.services.catalog_service import UnmanagedTableError, catalog_service
    from app.services.reference_key_service import reference_key_service

ADMIN = {"usuario_id": "u-admin", "email": "admin@example.invalid", "roles": []}
CAT_CONTROL = rw.control_name("catalog", CAT)
ORG_CONTROL = rw.control_name("organization", ORG)
OTHER_CONTROL = rw.control_name("catalog", OTHER_CAT)


class PhysicalTable:
    def __init__(self, columns):
        self.schema = [mock.Mock(field_type=kind) for kind in columns.values()]

        for item, name in zip(self.schema, columns):
            item.name = name


PHYSICAL = {"registro_id": "STRING", "CODIGO": "STRING", "NUMERO": "INTEGER", "NOMBRE": "STRING", "FECHA": "DATE", "CLAVE": "STRING"}


class Base(unittest.TestCase):
    world_options: dict = {}

    def setUp(self):
        self.w = rw.ReferenceWorld(**self.world_options)
        self.audit = []
        self.sleeps = []
        self.physical = dict(PHYSICAL)
        self.managed = True
        self.table_present = True

        def assert_managed_table(catalog, fresh=False, fetches=None):
            self.assertTrue(fresh, "la decision de integridad exige una lectura fresca de la tabla")

            if not self.table_present:
                from fastapi import HTTPException

                raise HTTPException(status_code=404, detail="La tabla fisica de este catalogo aun no ha sido creada")

            if not self.managed:
                raise UnmanagedTableError()

            return PhysicalTable(self.physical)

        patchers = [
            mock.patch.object(service_mod.bigquery_service, "client", self.w),
            mock.patch.object(rc.bigquery_service, "client", self.w),
            mock.patch.object(settings, "reference_keys_enabled", True),
            mock.patch.object(catalog_service, "assert_managed_table", assert_managed_table),
            mock.patch.object(catalog_service, "_has_calculo_column", lambda: True),
            mock.patch.object(service_mod.audit_service, "event", lambda actor, action, **kw: self.audit.append({"accion": getattr(action, "value", action), **kw}) or True),
            mock.patch.object(rc, "pause_before_retry", lambda attempt: self.sleeps.append(attempt)),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, campo_id, catalog_id=CAT):
        return reference_key_service.set_reference_key(catalog_id, {"campo_id": campo_id}, ADMIN)

    def rejected(self, code, campo_id=F_CODE, catalog_id=CAT, status=None):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.put(campo_id, catalog_id)

        self.assertEqual(caught.exception.detail["code"], code)

        if status is not None:
            self.assertEqual(caught.exception.status_code, status)

        return caught.exception

    def field(self, campo_id, catalog_id=CAT):
        return next(f for f in self.w.fields[catalog_id] if f["campo_id"] == campo_id)

    def actions(self):
        return [event["accion"] for event in self.audit]


# ---------------------------------------------------------------------------
# 1) Declaracion valida
# ---------------------------------------------------------------------------
class Declaration(Base):
    def test_declarar_una_llave_string_valida(self):
        result = self.put(F_CODE)

        self.assertEqual(result, {"status": "ok", "catalogo_id": CAT, "campo_id": F_CODE, "declarada": True, "redeclaracion": False})
        self.assertIs(self.field(F_CODE)["clave_referencia"], True)
        self.assertEqual(self.w.commits, 1)
        self.assertEqual({r["llave_normalizada"] for r in self.w.reservations}, {"A-01", "A-02", "B-03"})       # foto de reservas con la forma normalizada
        self.assertEqual(self.actions(), ["REFERENCE_CONTROL_CREATED", "REFERENCE_CONTROL_CREATED", "REFERENCE_KEY_DECLARED"])
        declared = self.audit[-1]
        self.assertEqual(declared["metadata"], {"campo_id": F_CODE, "tipo": "STRING", "redeclaracion": False, "registros": 3})
        self.assertEqual(declared["field"], "CODIGO")

    def test_declarar_una_llave_int64(self):
        self.put(F_NUM)

        self.assertIs(self.field(F_NUM)["clave_referencia"], True)
        self.assertEqual({r["llave_normalizada"] for r in self.w.reservations}, {"1", "2", "3"})

    def test_declarar_la_misma_llave_otra_vez_no_cambia_nada(self):
        self.put(F_CODE)
        calls = len(self.w.calls)
        result = self.put(F_CODE)

        self.assertTrue(result["sin_cambios"])
        self.assertEqual(self.w.commits, 1)
        self.assertEqual([c[0] for c in self.w.calls[calls:]], ["catalog_state", "fields"])          # sin controles ni transaccion

    def test_orden_del_script_transaccional(self):
        self.put(F_CODE)
        script = " ".join(self.w.scripts[-1].split())
        order = ("BEGIN TRANSACTION", ORG_CONTROL, CAT_CONTROL, ".catalogos` c", "REFERENCE_KEY_REQUIRES_RETENTION", ".catalogos_campos` f", "REFERENCE_KEY_RESERVED",
                 "SET (n_rows, n_null, n_invalid, n_dup, n_reserved)", "SET clave_referencia = TRUE", "@@row_count != 1", "INSERT INTO", "COMMIT TRANSACTION")
        position = -1

        for marker in order:                                                            # cada marca aparece DESPUES de la anterior
            position = script.index(marker, position + 1)
        self.assertEqual(self.w.lock_orders[-1], [ORG_CONTROL, CAT_CONTROL])
        self.assertNotIn("DELETE", script.upper().replace("DELETE_", ""))
        self.assertNotIn("DROP", script.upper())

    def test_el_script_no_concatena_valores_del_cliente(self):
        self.put(F_CODE)
        script = self.w.scripts[-1]

        self.assertIn("@campo_id", script)
        self.assertNotIn(F_CODE, script)                                              # el id del campo va como parametro

    def test_historico_usa_su_clave_de_negocio_sin_exigir_conservar_bajas(self):
        self.w.catalogs[CAT].update(modo_vigencia="historico", conserva_bajas=False)
        self.field(F_CODE)["clave_negocio"] = True
        self.w.origin[CAT].append({"registro_id": "r1b", "CODIGO": "A-01", "NUMERO": 1, "NOMBRE": "Uno v2"})      # otra version de la MISMA entidad

        self.put(F_CODE)

        self.assertIs(self.field(F_CODE)["clave_referencia"], True)
        self.assertIn("COALESCE(f.clave_negocio, FALSE) = TRUE", self.w.scripts[-1])

    def test_historico_rechaza_un_campo_que_no_es_su_clave(self):
        self.w.catalogs[CAT].update(modo_vigencia="historico")
        self.field(F_CODE)["clave_negocio"] = True

        self.rejected(rk.REFERENCE_KEY_FIELD_INVALID, F_NAME)

    def test_historico_dos_valores_que_solo_difieren_en_mayusculas_son_duplicados(self):
        self.w.catalogs[CAT].update(modo_vigencia="historico")
        self.field(F_CODE)["clave_negocio"] = True
        self.w.origin[CAT].append({"registro_id": "r9", "CODIGO": "a-01", "NUMERO": 9, "NOMBRE": "Otra entidad"})

        self.rejected(rk.REFERENCE_KEY_NOT_UNIQUE)


# ---------------------------------------------------------------------------
# 2) Controles negativos
# ---------------------------------------------------------------------------
class Negative(Base):
    def assert_nothing_written(self):
        self.assertEqual(self.w.commits, 0)
        self.assertTrue(all(f["clave_referencia"] is None for f in self.w.fields[CAT]))
        self.assertEqual(self.w.reservations, [])

    def test_campo_inexistente_inactivo_calculado_o_de_otro_catalogo(self):
        for campo_id in ("f0000000-0000-4000-8000-00000000dead", F_OLD, F_CALC, "f9000000-0000-4000-8000-000000000009"):
            with self.subTest(campo_id=campo_id):
                self.rejected(rk.REFERENCE_KEY_FIELD_INVALID, campo_id, status=400)

        self.assert_nothing_written()

    def test_tipo_no_soportado(self):
        self.rejected(rk.REFERENCE_KEY_TYPE_UNSUPPORTED, F_DATE, status=400)
        self.assert_nothing_written()

    def test_catalogo_inactivo_con_borrado_pendiente_o_de_objetivos(self):
        for change in ({"activo": False}, {"borrado_solicitado": True}, {"tipo_catalogo": "objetivos"}):
            with self.subTest(change=change):
                original = dict(self.w.catalogs[CAT])
                self.w.catalogs[CAT].update(change)
                self.rejected(rk.REFERENCE_KEY_CATALOG_UNSUPPORTED, status=409)
                self.w.catalogs[CAT] = original

        self.assert_nothing_written()

    def test_normal_sin_conservar_bajas_no_puede_declarar(self):
        self.w.catalogs[CAT]["conserva_bajas"] = False

        self.rejected(rk.REFERENCE_KEY_REQUIRES_RETENTION, status=409)
        self.assert_nothing_written()
        self.assertEqual(self.w.controls, {})                                         # ni siquiera crea controles

    def test_tabla_fisica_ausente_ajena_o_sin_la_columna(self):
        self.table_present = False
        self.rejected(rk.REFERENCE_KEY_TABLE_MISSING)
        self.table_present = True

        del self.physical["CODIGO"]
        self.rejected(rk.REFERENCE_KEY_TABLE_MISSING)
        self.physical["CODIGO"] = "INTEGER"                                            # columna con otro tipo
        self.rejected(rk.REFERENCE_KEY_TABLE_MISSING)
        self.physical["CODIGO"] = "STRING"

        self.managed = False

        with self.assertRaises(UnmanagedTableError):
            self.put(F_CODE)

        self.assert_nothing_written()

    def test_duplicados_por_forma_normalizada_con_ejemplos_acotados(self):
        self.w.origin[CAT] += [{"registro_id": "r4", "CODIGO": "a-01 ", "NUMERO": 4}, {"registro_id": "r5", "CODIGO": "B-03", "NUMERO": 5}]
        error = self.rejected(rk.REFERENCE_KEY_NOT_UNIQUE, status=409)

        self.assertEqual(error.detail["count"], 2)
        self.assertLessEqual(len(error.detail["examples"]), rk.MAX_EXAMPLES)
        self.assert_nothing_written()

    def test_duplicado_en_un_registro_inactivo_tambien_cuenta(self):
        # P3: la unicidad abarca activos e inactivos (la tabla fisica conserva las bajas).
        self.w.origin[CAT].append({"registro_id": "r-baja", "CODIGO": "A-01", "NUMERO": 7, "_activo": False})

        self.rejected(rk.REFERENCE_KEY_NOT_UNIQUE)

    def test_nulos_y_vacios(self):
        self.w.origin[CAT] += [{"registro_id": "r4", "CODIGO": None}, {"registro_id": "r5", "CODIGO": "   "}]
        error = self.rejected(rk.REFERENCE_KEY_NULL)

        self.assertEqual(error.detail["count"], 2)
        self.assertNotIn("examples", error.detail)

    def test_valores_invalidos(self):
        self.w.origin[CAT].append({"registro_id": "r4", "CODIGO": "C\t04"})

        self.assertEqual(self.rejected(rk.REFERENCE_KEY_VALUE_INVALID).detail["count"], 1)

    def test_mas_de_50000_registros(self):
        self.w.origin[CAT] = [{"registro_id": f"r{n}", "CODIGO": f"K{n}"} for n in range(rk.MAX_ORIGIN_ROWS + 1)]
        error = self.rejected(rk.REFERENCE_ORIGIN_TOO_LARGE)

        self.assertEqual((error.detail["count"], error.detail["limit"]), (rk.MAX_ORIGIN_ROWS + 1, rk.MAX_ORIGIN_ROWS))

    def test_exactamente_50000_registros_se_acepta(self):
        self.w.origin[CAT] = [{"registro_id": f"r{n}", "CODIGO": f"K{n}"} for n in range(rk.MAX_ORIGIN_ROWS)]

        self.assertTrue(self.put(F_CODE)["declarada"])

    def test_cuerpo_invalido(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.set_reference_key(CAT, {"campo_id": F_CODE, "presentacion": F_NAME}, ADMIN)

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.w.calls, [])

    def test_cada_rechazo_queda_auditado_sin_valores(self):
        self.w.origin[CAT].append({"registro_id": "r4", "CODIGO": "A-01"})
        self.rejected(rk.REFERENCE_KEY_NOT_UNIQUE)
        event = self.audit[-1]

        self.assertEqual((event["accion"], event["outcome"], event["status_code"]), ("REFERENCE_KEY_DECLARED", service_mod.Outcome.REJECTED, 409))
        self.assertEqual(event["metadata"], {"code": rk.REFERENCE_KEY_NOT_UNIQUE, "campo_id": F_CODE, "count": 1})
        self.assertNotIn("A-01", repr(event))

    def test_la_transaccion_es_autoritativa_aunque_la_precomprobacion_pase(self):
        # Un duplicado que aparece despues de la precomprobacion lo detecta la transaccion (RAISE) y no se escribe nada.
        original = reference_key_service._precheck

        def precheck_then_insert(catalog, origin):
            stats = original(catalog, origin)
            self.w.origin[CAT].append({"registro_id": "r4", "CODIGO": "a-01"})
            return stats

        with mock.patch.object(reference_key_service, "_precheck", precheck_then_insert):
            self.rejected(rk.REFERENCE_KEY_NOT_UNIQUE)

        self.assertEqual(self.w.commits, 0)
        self.assertIsNone(self.field(F_CODE)["clave_referencia"])


# ---------------------------------------------------------------------------
# 3) Reserva permanente: no reutilizar llaves mediante retiro y nueva declaracion
# ---------------------------------------------------------------------------
class Reservation(Base):
    def setUp(self):
        super().setUp()
        self.put(F_CODE)
        self.put(None)
        self.audit.clear()

    def test_retirar_deja_la_llave_reservada_no_libre(self):
        self.assertIs(self.field(F_CODE)["clave_referencia"], False)                  # FALSE = reservada; nunca vuelve a NULL

    def test_no_se_puede_declarar_otro_campo_despues_de_retirar(self):
        self.rejected(rk.REFERENCE_KEY_RESERVED, F_NUM, status=409)
        self.assertIsNone(self.field(F_NUM)["clave_referencia"])

    def test_reutilizar_un_valor_reservado_bloquea_la_nueva_declaracion(self):
        # Mientras estaba retirada: se borra fisicamente el registro con A-01 y se crea OTRO registro con la misma llave.
        self.w.origin[CAT] = [row for row in self.w.origin[CAT] if row["registro_id"] != "r1"]
        self.w.origin[CAT].append({"registro_id": "r-nuevo", "CODIGO": "a-01", "NUMERO": 10})
        error = self.rejected(rk.REFERENCE_KEY_RESERVED)

        self.assertEqual(error.detail["count"], 1)
        self.assertIs(self.field(F_CODE)["clave_referencia"], False)

    def test_cambiar_el_valor_de_un_registro_a_una_llave_reservada_tambien_se_detecta(self):
        # r2 tenia A-02; r1 cambia su llave a A-02 tras borrar r2 -> A-02 queda atada a otra entidad.
        self.w.origin[CAT] = [row for row in self.w.origin[CAT] if row["registro_id"] != "r2"]
        self.w.origin[CAT][0]["CODIGO"] = "A-02"

        self.rejected(rk.REFERENCE_KEY_RESERVED)

    def test_volver_a_declarar_el_mismo_campo_sin_reutilizar_valores(self):
        self.w.origin[CAT].append({"registro_id": "r4", "CODIGO": "C-04", "NUMERO": 4})          # un valor NUEVO no reutiliza nada
        result = self.put(F_CODE)

        self.assertEqual((result["declarada"], result["redeclaracion"]), (True, True))
        self.assertEqual(self.audit[-1]["metadata"]["redeclaracion"], True)

    def test_la_reserva_tambien_se_valida_dentro_de_la_transaccion(self):
        original = reference_key_service._precheck

        def precheck_then_reuse(catalog, origin):
            stats = original(catalog, origin)
            self.w.origin[CAT] = [row for row in self.w.origin[CAT] if row["registro_id"] != "r1"] + [{"registro_id": "r-x", "CODIGO": "A-01"}]
            return stats

        with mock.patch.object(reference_key_service, "_precheck", precheck_then_reuse):
            self.rejected(rk.REFERENCE_KEY_RESERVED)

    def test_el_campo_reservado_no_se_desactiva_ni_cambia_de_tipo(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.assert_field_change_allowed(CAT, F_CODE)

        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_KEY_RESERVED)
        reference_key_service.assert_field_change_allowed(CAT, F_NAME)                # otro campo: sin cambios


# ---------------------------------------------------------------------------
# 4) Retiro protegido
# ---------------------------------------------------------------------------
class Withdrawal(Base):
    def setUp(self):
        super().setUp()
        self.put(F_CODE)
        self.audit.clear()

    def test_retiro_valido_auditado(self):
        result = self.put(None)

        self.assertEqual(result, {"status": "ok", "catalogo_id": CAT, "campo_id": F_CODE, "declarada": False, "reservada": True})
        self.assertEqual(self.actions(), ["REFERENCE_KEY_WITHDRAWN"])
        self.assertEqual(self.w.lock_orders[-1], [ORG_CONTROL, CAT_CONTROL])

    def test_retirar_sin_llave_declarada(self):
        self.put(None)
        self.rejected(rk.REFERENCE_KEY_NOT_DECLARED, None, status=409)

    def test_llave_en_uso_no_se_retira_y_solo_informa_un_conteo(self):
        self.w.references = [{"v": 1, "catalogo_id": CAT, "campo_llave_id": F_CODE, "campo_presentacion_id": F_NAME}] * 2
        error = self.rejected(rk.REFERENCE_IN_USE, None, status=409)

        self.assertEqual(error.detail["count"], 2)
        self.assertEqual(set(error.detail), {"code", "message", "count"})               # sin datos de los destinos
        self.assertIs(self.field(F_CODE)["clave_referencia"], True)

    def test_referencia_que_aparece_durante_el_retiro_aborta_la_transaccion(self):
        original = reference_key_service.incoming_reference_count

        def count_then_reference(catalog_id):
            value = original(catalog_id)
            self.w.references.append({"v": 1, "catalogo_id": CAT, "campo_llave_id": F_CODE, "campo_presentacion_id": F_NAME})
            return value

        with mock.patch.object(reference_key_service, "incoming_reference_count", count_then_reference):
            self.rejected(rk.REFERENCE_IN_USE, None)

        self.assertIs(self.field(F_CODE)["clave_referencia"], True)

    def test_retiro_con_control_faltante_falla_cerrado_sin_recrearlo(self):
        del self.w.controls[CAT_CONTROL]
        self.rejected(rk.REFERENCE_CONTROL_MISSING, None, status=409)

        self.assertNotIn(("create_control", CAT_CONTROL), self.w.calls[-5:])
        self.assertNotIn(CAT_CONTROL, self.w.controls)
        self.assertIn("REFERENCE_CONTROL_MISSING", self.actions())
        self.assertIs(self.field(F_CODE)["clave_referencia"], True)

    def test_otro_catalogo_no_puede_retirar_ni_declarar_la_llave_ajena(self):
        self.rejected(rk.REFERENCE_KEY_FIELD_INVALID, F_CODE, catalog_id=OTHER_CAT)
        self.rejected(rk.REFERENCE_KEY_NOT_DECLARED, None, catalog_id=OTHER_CAT)


# ---------------------------------------------------------------------------
# 5) Concurrencia
# ---------------------------------------------------------------------------
class Concurrency(Base):
    def test_dos_declaraciones_del_mismo_campo_gana_la_primera_y_la_otra_es_idempotente(self):
        def other_declares(world):
            reference_key_service.set_reference_key(CAT, {"campo_id": F_CODE}, ADMIN)    # confirma ANTES que la primera

        self.w.hooks["before_commit"] = other_declares
        self.put(F_CODE)

        self.assertIs(self.field(F_CODE)["clave_referencia"], True)
        self.assertEqual(self.w.commits, 2)                                             # la perdedora aborto, reintento y confirmo sobre el estado nuevo
        self.assertEqual(self.sleeps, [1])                                              # un reintento con espera
        self.assertEqual(len({(r["llave_normalizada"], r["entidad"]) for r in self.w.reservations}), len(self.w.reservations))     # sin reservas duplicadas

    def test_dos_declaraciones_de_campos_distintos_solo_una_gana(self):
        def other_declares(world):
            reference_key_service.set_reference_key(CAT, {"campo_id": F_NUM}, ADMIN)

        self.w.hooks["before_commit"] = other_declares
        self.rejected(rk.REFERENCE_KEY_RESERVED, F_CODE)

        self.assertIs(self.field(F_NUM)["clave_referencia"], True)
        self.assertIsNone(self.field(F_CODE)["clave_referencia"])
        self.assertEqual(sum(1 for f in self.w.fields[CAT] if f["clave_referencia"] is not None), 1)

    def test_retiro_contra_declaracion_concurrente(self):
        self.put(F_CODE)

        def other_withdraws(world):
            reference_key_service.set_reference_key(CAT, {"campo_id": None}, ADMIN)

        self.w.hooks["before_commit"] = other_withdraws
        self.rejected(rk.REFERENCE_KEY_NOT_DECLARED, None)                              # el segundo retiro reintenta y ve que ya no esta declarada

        self.assertIs(self.field(F_CODE)["clave_referencia"], False)

    def test_reintento_acotado_y_despues_catalog_busy(self):
        self.w.abort_next = rc.MAX_ATTEMPTS
        error = self.rejected(rk.CATALOG_BUSY, status=409)

        self.assertEqual(self.sleeps, [1, 2, 3])                                        # maximo 3 reintentos con espera
        self.assertEqual(len(self.w.scripts), rc.MAX_ATTEMPTS)
        self.assertEqual(self.w.commits, 0)
        self.assertEqual(error.detail["message"], rk.MESSAGES[rk.CATALOG_BUSY])

    def test_un_aborto_transitorio_se_recupera(self):
        self.w.abort_next = 2
        self.put(F_CODE)

        self.assertEqual(self.sleeps, [1, 2])
        self.assertEqual(self.w.commits, 1)

    def test_la_espera_es_aleatoria(self):
        # Base sustituye pause_before_retry; aqui se prueba la funcion original (guardada al definir la clase).
        with mock.patch.object(rc.random, "uniform", return_value=0.5) as uniform, mock.patch.object(rc.time, "sleep") as sleep:
            type(self).original_pause(2)

        uniform.assert_called_once_with(0, 0.8)
        sleep.assert_called_once_with(0.4 * 2 + 0.5)

    original_pause = staticmethod(rc.pause_before_retry)

    def test_catalogos_no_relacionados_usan_controles_distintos(self):
        self.put(F_CODE)
        reference_key_service.set_reference_key(OTHER_CAT, {"campo_id": "f9000000-0000-4000-8000-000000000009"}, ADMIN)

        self.assertEqual(self.w.lock_orders[0], [ORG_CONTROL, CAT_CONTROL])
        self.assertEqual(self.w.lock_orders[1], [ORG_CONTROL, OTHER_CONTROL])
        self.assertNotIn(CAT_CONTROL, self.w.lock_orders[1])                            # solo comparten el control de configuracion de la organizacion (LK-F7)

    def test_error_ajeno_a_la_concurrencia_se_propaga_sin_reintentar(self):
        from google.api_core.exceptions import Forbidden

        def boom(*args, **kwargs):
            raise Forbidden("Access Denied")

        with mock.patch.object(self.w, "transaction", boom), self.assertRaises(Forbidden):
            self.put(F_CODE)

        self.assertEqual(self.sleeps, [])


# ---------------------------------------------------------------------------
# 6) Ciclo de vida de los controles
# ---------------------------------------------------------------------------
class ControlLifecycle(Base):
    def test_primera_declaracion_crea_ambos_controles_una_vez(self):
        self.put(F_CODE)

        self.assertEqual(self.w.controls[CAT_CONTROL]["rows"], 1)
        self.assertEqual(self.w.controls[ORG_CONTROL]["rows"], 1)
        self.assertEqual([c for c in self.w.calls if c[0] == "create_control"], [("create_control", ORG_CONTROL), ("create_control", CAT_CONTROL)])

    def test_creacion_concurrente_solo_audita_quien_creo(self):
        self.w.skip_create = {ORG_CONTROL, CAT_CONTROL}                                 # otro proceso los creo primero (CREATE ... IF NOT EXISTS informa SKIP)
        self.put(F_CODE)

        self.assertEqual(self.actions(), ["REFERENCE_KEY_DECLARED"])
        self.assertEqual(self.w.controls[CAT_CONTROL]["rows"], 1)

    def test_control_huerfano_se_reutiliza(self):
        # Una declaracion fallida deja el control creado: inocuo y reutilizado en el siguiente intento.
        self.w.origin[CAT].append({"registro_id": "r4", "CODIGO": None})
        self.w.hooks = {}
        original = reference_key_service._precheck

        with mock.patch.object(reference_key_service, "_precheck", side_effect=lambda c, o: (reference_key_service._ensure_controls(ADMIN, c, self.w.fields[CAT]), original(c, o))[1]):
            self.rejected(rk.REFERENCE_KEY_NULL)

        self.assertIn(CAT_CONTROL, self.w.controls)
        self.w.origin[CAT].pop()
        self.put(F_CODE)

        self.assertEqual(self.w.controls[CAT_CONTROL]["rows"], 1)

    def test_control_de_catalogo_faltante_tras_una_llave_falla_cerrado(self):
        self.put(F_CODE)
        self.put(None)
        del self.w.controls[CAT_CONTROL]
        creates = sum(1 for c in self.w.calls if c[0] == "create_control")
        self.rejected(rk.REFERENCE_CONTROL_MISSING, F_CODE)

        self.assertEqual(sum(1 for c in self.w.calls if c[0] == "create_control"), creates)            # NUNCA se recrea en silencio
        self.assertEqual(self.audit[-2]["accion"], "REFERENCE_CONTROL_MISSING")

    def test_control_de_organizacion_faltante_con_llaves_en_la_organizacion_falla_cerrado(self):
        self.put(F_CODE)
        del self.w.controls[ORG_CONTROL]

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.set_reference_key(OTHER_CAT, {"campo_id": "f9000000-0000-4000-8000-000000000009"}, ADMIN)

        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_CONTROL_MISSING)
        self.assertNotIn(ORG_CONTROL, self.w.controls)

    def test_fila_de_control_ausente_dentro_de_la_transaccion(self):
        self.put(F_CODE)
        self.w.controls[CAT_CONTROL]["rows"] = 0

        self.rejected(rk.REFERENCE_CONTROL_MISSING, None)

    def test_tabla_de_control_borrada_entre_la_comprobacion_y_la_transaccion(self):
        self.put(F_CODE)
        original = rc.exists

        def exists_then_drop(control):
            present = original(control)
            self.w.controls.pop(CAT_CONTROL, None)
            return present

        with mock.patch.object(rc, "exists", exists_then_drop):
            self.rejected(rk.REFERENCE_CONTROL_MISSING, None)

    def test_reparacion_auditada_recrea_lo_que_falta(self):
        self.put(F_CODE)
        del self.w.controls[CAT_CONTROL]
        self.w.controls[ORG_CONTROL]["rows"] = 0
        self.audit.clear()

        result = reference_key_service.repair_controls(CAT, ADMIN)

        self.assertEqual(result, {"status": "ok", "catalogo_id": CAT, "reparados": ["organization", "catalog"], "intactos": []})
        self.assertEqual(self.actions(), ["REFERENCE_CONTROL_REPAIRED", "REFERENCE_CONTROL_REPAIRED"])
        self.assertEqual((self.w.controls[CAT_CONTROL]["rows"], self.w.controls[ORG_CONTROL]["rows"]), (1, 1))
        self.put(None)                                                                  # vuelve a operar

    def test_reparacion_idempotente(self):
        self.put(F_CODE)
        result = reference_key_service.repair_controls(CAT, ADMIN)

        self.assertEqual((result["reparados"], result["intactos"]), ([], ["organization", "catalog"]))

    def test_reparacion_no_toca_un_control_con_filas_de_mas(self):
        self.put(F_CODE)
        self.w.controls[CAT_CONTROL]["rows"] = 2

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.repair_controls(CAT, ADMIN)

        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_CONTROL_MISSING)
        self.assertEqual(self.w.controls[CAT_CONTROL]["rows"], 2)

    def test_eliminacion_definitiva_borra_el_control_del_catalogo_y_sus_reservas(self):
        self.put(F_CODE)
        emitted = []
        existed = reference_key_service.delete_catalog_controls(CAT, ORG, lambda action, **kw: emitted.append((action, kw)))

        self.assertTrue(existed)
        self.assertNotIn(CAT_CONTROL, self.w.controls)
        self.assertIn(ORG_CONTROL, self.w.controls)                                     # el de la organizacion se conserva
        self.assertEqual([r for r in self.w.reservations if r["catalogo_id"] == CAT], [])
        self.assertEqual(emitted[0][0], "REFERENCE_CONTROL_DELETED")
        self.assertFalse(reference_key_service.delete_catalog_controls(CAT, ORG, None))  # reintento idempotente

    def test_eliminacion_bloqueada_con_referencias_entrantes(self):
        self.w.references = [{"v": 1, "catalogo_id": CAT}]

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.assert_catalog_deletable(CAT)

        self.assertEqual((caught.exception.detail["code"], caught.exception.detail["count"]), (rk.REFERENCE_IN_USE, 1))


class ReservationCost(Base):
    """Costo y crecimiento: toda lectura de reservas se acota al catalogo antes del JOIN (tabla agrupada por catalogo_id)."""

    def test_lecturas_de_reservas_filtradas_por_catalogo(self):
        import re

        origin = {"table": "p.d.t", "key": "k", "reservation_key": "rk", "invalid": "FALSE", "entity": "registro_id", "display": "k"}
        reserved = re.compile(r"FROM `[^`]+\.catalog_reference_reservations`(\s+\w+)?\s+WHERE catalogo_id = @catalogo_id")

        for sql in (reference_key_service._stats_sql(origin), reference_key_service._reservation_insert(origin)):
            joined = " ".join(sql.split())
            reads = joined.count("catalog_reference_reservations`") - joined.count("INSERT INTO `base-maestra-gn.catalog_manager.catalog_reference_reservations`")
            self.assertEqual(reads, len(reserved.findall(joined)), joined)
            self.assertGreater(reads, 0)


class GuardsWithSwitchOff(Base):
    """Revision de integridad: REFERENCE_KEYS_ENABLED=off NO omite las protecciones de llaves ya declaradas o reservadas mientras la metadata este migrada."""

    def setUp(self):
        super().setUp()
        self.put(F_CODE)                    # declarada y retirada con la funcion encendida: queda reservada
        self.put(None)
        from app.utils.cache import metadata_cache

        migrated = mock.Mock()
        migrated.schema = [mock.Mock(), mock.Mock()]
        migrated.schema[0].name, migrated.schema[1].name = "campo_id", "clave_referencia"
        self.w.get_table = lambda ref: migrated if ref.endswith(".catalogos_campos") else self.fail(f"get_table inesperado: {ref}")
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

        patcher = mock.patch.object(settings, "reference_keys_enabled", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_el_campo_reservado_sigue_protegido(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.assert_field_change_allowed(CAT, F_CODE)

        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_KEY_RESERVED)

    def test_la_eliminacion_con_referencias_entrantes_sigue_bloqueada(self):
        self.w.references = [{"v": 1, "catalogo_id": CAT}]

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.assert_catalog_deletable(CAT)

        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_IN_USE)

    def test_la_eliminacion_limpia_control_y_reservas(self):
        self.assertTrue(reference_key_service.delete_catalog_controls(CAT, ORG, None))
        self.assertNotIn(CAT_CONTROL, self.w.controls)
        self.assertEqual([r for r in self.w.reservations if r["catalogo_id"] == CAT], [])

    def test_declarar_retirar_y_reparar_siguen_apagados(self):
        for action in (lambda: self.put(F_CODE), lambda: reference_key_service.repair_controls(CAT, ADMIN)):
            with self.assertRaises(rk.ReferenceKeyRejection) as caught:
                action()

            self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_KEYS_DISABLED)


# ---------------------------------------------------------------------------
# 7) Integridad independiente de E2 y funcion apagada
# ---------------------------------------------------------------------------
class E2Independence(Base):
    def test_off_drain_y_on_ejecutan_la_misma_transaccion(self):
        scripts = {}

        for mode in ("off", "drain", "on"):
            with self.subTest(mode=mode), mock.patch.object(settings, "idempotent_create", mode):
                self.w = rw.ReferenceWorld()

                with mock.patch.object(service_mod.bigquery_service, "client", self.w), mock.patch.object(rc.bigquery_service, "client", self.w):
                    self.put(F_CODE)
                    self.put(None)
                    self.w.origin[CAT] = [row for row in self.w.origin[CAT] if row["registro_id"] != "r1"] + [{"registro_id": "r4", "CODIGO": "a-01"}]
                    self.rejected(rk.REFERENCE_KEY_RESERVED)

                scripts[mode] = list(self.w.scripts)
                self.assertIs(self.field(F_CODE)["clave_referencia"], False)

        self.assertEqual(scripts["off"], scripts["drain"])
        self.assertEqual(scripts["off"], scripts["on"])

    def test_la_transaccion_no_usa_job_id_de_e2(self):
        seen = []
        original = self.w.query

        def spy(sql, job_config=None, **kwargs):
            seen.append(kwargs)
            return original(sql, job_config=job_config, **kwargs)

        with mock.patch.object(self.w, "query", spy):
            self.put(F_CODE)

        self.assertTrue(all("job_id" not in kwargs for kwargs in seen))


class Unmigrated:
    """`catalogos_campos` sin la columna `clave_referencia`: metadata sin migrar."""

    schema = [mock.Mock(field_type="STRING")]

    def __init__(self):
        self.schema[0].name = "campo_id"


class Disabled(unittest.TestCase):
    def setUp(self):
        from app.utils.cache import metadata_cache

        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def test_apagada_sin_metadata_migrada_no_consulta_datos_ni_escribe(self):
        client = mock.Mock()
        client.get_table.return_value = Unmigrated()

        with mock.patch.object(settings, "reference_keys_enabled", False), mock.patch.object(service_mod.bigquery_service, "client", client):
            with self.assertRaises(rk.ReferenceKeyRejection) as caught:
                reference_key_service.set_reference_key(CAT, {"campo_id": F_CODE}, ADMIN)

            self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (404, rk.REFERENCE_KEYS_DISABLED))

            with self.assertRaises(rk.ReferenceKeyRejection):
                reference_key_service.repair_controls(CAT, ADMIN)

            reference_key_service.assert_field_change_allowed(CAT, F_CODE)
            reference_key_service.assert_catalog_deletable(CAT)
            self.assertFalse(reference_key_service.delete_catalog_controls(CAT, ORG, None))

        client.query.assert_not_called()
        self.assertEqual(client.get_table.call_count, 1, "solo una lectura del esquema de metadata, en cache")

    def test_por_defecto_esta_apagada(self):
        from app.config import Settings

        self.assertFalse(Settings.model_fields["reference_keys_enabled"].default)

    def test_plan_de_eliminacion_sin_la_funcion_no_cambia(self):
        self.assertEqual(catalog_mod.deletion_plan(True, None), [
            "resolver_catalogo", "validar_solicitud", "validar_propiedad", "marcar_eliminando", "revalidar_propiedad", "eliminar_tabla", "marcar_tabla_eliminada",
            "eliminar_campos", "eliminar_catalogo",
        ])
        plan = catalog_mod.deletion_plan(True, None, reference_keys=True)
        self.assertEqual(plan[2], "validar_referencias_entrantes")
        self.assertLess(plan.index("eliminar_tabla"), plan.index("eliminar_control_referencia"))
        self.assertEqual(plan[-2:], ["eliminar_control_referencia", "eliminar_catalogo"])


if __name__ == "__main__":
    unittest.main()

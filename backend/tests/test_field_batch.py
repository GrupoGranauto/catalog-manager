"""Fase 2, Paso D: creacion de campos por lote (`POST /catalogs/{id}/fields/batch`). Sin red: BigQuery simulado con estado (ver fields_world.py).

Se prueba la validacion completa previa (con todos los errores y codigos estables), las referencias tipadas de los campos calculados, la escritura atomica (una sentencia con guarda),
las carreras simuladas, la vista `__calc`, la auditoria y los permisos.

    python -m unittest discover -s tests -p "test_field_batch.py" -v
"""

import json
import os
import unittest
import uuid
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

import fields_world  # noqa: E402
from fields_world import CAT, CONCURRENT_UPDATE, OTHER_CAT, field_row, install, mod, routes, struct_values  # noqa: E402

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest, Forbidden
    from starlette.routing import Match

    from app.services import field_structure as fs
    from app.services.audit_service import AuditAction, Outcome
    from app.services.catalog_service import catalog_service
    from app.utils.authorization import Permission

USER = {"usuario_id": "u-admin", "email": "admin@example.invalid", "is_super_admin": False, "roles": []}


def normal(client_id, nombre, tipo="STRING", **extra):
    return {"client_id": client_id, "nombre_campo": nombre, "etiqueta": str(nombre).title() or "x", "tipo": tipo, **extra}


def calculated(client_id, nombre, formula, **extra):
    return {"client_id": client_id, "nombre_campo": nombre, "etiqueta": str(nombre).title(), "calculo": formula, **extra}


def age_of_client(client_ref):
    return {"v": 1, "op": "AGE", "args": [{"field": {"kind": "client", "id": client_ref}}], "timezone": "America/Hermosillo"}


class Base(unittest.TestCase):
    def setUp(self):
        self.client = install(self)

    def batch(self, *fields):
        return catalog_service.create_catalog_fields_batch(CAT, {"fields": list(fields)})

    def rejected(self, *fields, body=None):
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            catalog_service.create_catalog_fields_batch(CAT, body if body is not None else {"fields": list(fields)})

        self.assertEqual(self.client.snapshot(), before, "un lote rechazado no escribe NADA")
        self.assertEqual(self.client.writes(), [], "ni siquiera se envia la sentencia de escritura")

        return caught.exception

    def codes(self, rejection):
        return [issue.code for issue in rejection.issues]


# --- 1) lotes validos ----------------------------------------------------------------------------------------------------

class ValidBatches(Base):
    def test_un_lote_normal_valido_se_crea_con_una_sola_sentencia(self):
        result = self.batch(normal("c1", "APV"), normal("c2", "AGENCIA", "INT64", obligatorio=True))

        self.assertEqual(result["status"], "created")
        self.assertEqual(result["count"], 2)
        self.assertEqual([f["client_id"] for f in result["fields"]], ["c1", "c2"])
        self.assertTrue(all(f["status"] == "created" for f in result["fields"]))
        self.assertEqual(len(self.client.writes()), 1, "una sola operacion de escritura para todo el lote")
        self.assertEqual({r["nombre_campo"] for r in self.client.active()}, {"FECHA_NACIMIENTO", "NOMBRE", "CANTIDAD", "APV", "AGENCIA"})
        self.assertEqual(result["view"], {"status": "not_required"})

    def test_cada_campo_recibe_un_uuid_real_y_el_client_id_no_se_persiste(self):
        result = self.batch(normal("c1", "APV"), normal("c2", "AGENCIA"))
        ids = [f["campo_id"] for f in result["fields"]]

        self.assertEqual(len(set(ids)), 2)

        for campo_id in ids:
            self.assertEqual(str(uuid.UUID(campo_id)), campo_id)

        for row in self.client.rows:
            self.assertNotIn("client_id", row)

        self.assertEqual({r["campo_id"] for r in self.client.active()} & set(ids), set(ids))

    def test_el_orden_se_asigna_despues_del_mayor_o_se_respeta_el_explicito(self):
        result = self.batch(normal("c1", "A"), normal("c2", "B", orden=10), normal("c3", "C"))

        self.assertEqual([f["orden"] for f in result["fields"]], [11, 10, 12])        # el que no trae orden va despues del mayor (existentes y explicitos)

        auto = self.batch(normal("d1", "D"), normal("d2", "E"))

        self.assertEqual([f["orden"] for f in auto["fields"]], [13, 14])

    def test_un_lote_de_exactamente_100_campos_se_acepta(self):
        result = self.batch(*[normal(f"c{i}", f"CAMPO_{i}") for i in range(100)])

        self.assertEqual(result["count"], 100)
        self.assertEqual(len(self.client.writes()), 1)

    def test_normal_mas_calculado_con_referencia_del_mismo_lote(self):
        result = self.batch(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha")))
        by_client = {f["client_id"]: f for f in result["fields"]}
        stored = {r["campo_id"]: r for r in self.client.active()}
        formula = json.loads(stored[by_client["edad"]["campo_id"]]["calculo"])

        # La formula guardada lleva el campo_id REAL del campo del lote: nunca una referencia temporal del cliente.
        self.assertEqual(formula["args"], [{"field": by_client["fecha"]["campo_id"]}])
        self.assertNotIn("client", json.dumps(formula))
        self.assertTrue(by_client["edad"]["calculado"])
        self.assertEqual(by_client["edad"]["tipo"], "INT64")
        self.assertIsNone(stored[by_client["fecha"]["campo_id"]]["calculo"])
        self.assertEqual(len(self.client.writes()), 1)

    def test_referencia_valida_a_un_campo_existente(self):
        result = self.batch(calculated("edad", "EDAD", {"v": 1, "op": "AGE", "args": [{"field": {"kind": "field", "id": "f-nac"}}], "timezone": "America/Hermosillo"}))
        stored = {r["campo_id"]: r for r in self.client.active()}

        self.assertEqual(json.loads(stored[result["fields"][0]["campo_id"]]["calculo"])["args"], [{"field": "f-nac"}])

    def test_un_calculado_puede_mezclar_campos_del_lote_y_existentes(self):
        formula = {"v": 1, "op": "CONCAT", "args": [{"field": {"kind": "field", "id": "f-nom"}}, {"sep": " "}, {"field": {"kind": "client", "id": "ap"}}], "null_as_empty": True}
        result = self.batch(normal("ap", "APELLIDO"), calculated("completo", "NOMBRE_COMPLETO", formula))
        stored = {r["campo_id"]: r for r in self.client.active()}
        args = json.loads(stored[result["fields"][1]["campo_id"]]["calculo"])["args"]

        self.assertEqual(args[0], {"field": "f-nom"})
        self.assertEqual(args[2], {"field": result["fields"][0]["campo_id"]})

    def test_un_calculado_no_es_obligatorio_aunque_se_pida(self):
        result = self.batch(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha"), obligatorio=True))
        stored = {r["campo_id"]: r for r in self.client.active()}

        self.assertFalse(stored[result["fields"][1]["campo_id"]]["obligatorio"])

    def test_un_nombre_de_un_campo_desactivado_se_puede_reutilizar(self):
        self.assertEqual(self.batch(normal("c1", "viejo"))["count"], 1)


# --- 2) validacion completa previa: codigos estables -------------------------------------------------------------------------

class Validation(Base):
    def test_mas_de_100_campos_se_rechaza_completo(self):
        rejection = self.rejected(*[normal(f"c{i}", f"CAMPO_{i}") for i in range(101)])

        self.assertEqual(rejection.code, fs.FIELD_BATCH_LIMIT_EXCEEDED)
        self.assertEqual(rejection.status_code, 400)
        self.assertEqual(rejection.detail["code"], "FIELD_BATCH_LIMIT_EXCEEDED")

    def test_el_limite_es_del_endpoint_no_del_catalogo(self):
        self.assertEqual(fs.MAX_BATCH_FIELDS, 100)
        # Un catalogo con mas de 100 campos activos sigue aceptando lotes nuevos.
        for i in range(120):
            self.client.rows.append(field_row(f"m{i}", f"MASIVO_{i}", "STRING", 100 + i))

        self.assertEqual(self.batch(normal("c1", "NUEVO"))["count"], 1)

    def test_client_id_duplicado_o_invalido(self):
        rejection = self.rejected(normal("c1", "A"), normal("c1", "B"), normal("con espacio", "C"), {"nombre_campo": "D", "etiqueta": "d", "tipo": "STRING"})

        self.assertEqual(set(self.codes(rejection)), {fs.FIELD_CLIENT_ID_INVALID})
        self.assertGreaterEqual(len(rejection.issues), 3)
        self.assertIn("c1", [issue.client_id for issue in rejection.issues])

    def test_nombre_invalido(self):
        for value in ("APV ID", "1ABC", "APV-ID", "ñandu", "X" * 65, "", 123, None):
            with self.subTest(nombre=value):
                rejection = self.rejected(normal("c1", value))

                self.assertEqual(rejection.code, fs.FIELD_NAME_INVALID)
                self.assertEqual(rejection.issues[0].client_id, "c1")
                self.assertEqual(rejection.issues[0].field, "nombre_campo")

    def test_nombre_reservado_sin_distinguir_mayusculas(self):
        for value in ("registro_id", "FECHA_CREACION", "Creado_Por"):
            with self.subTest(nombre=value):
                self.assertEqual(self.rejected(normal("c1", value)).code, fs.FIELD_NAME_RESERVED)

    def test_duplicado_interno_marca_a_todos_los_repetidos(self):
        rejection = self.rejected(normal("c1", "APV"), normal("c2", "AGENCIA"), normal("c3", "apv"))
        duplicates = [issue for issue in rejection.issues if issue.code == fs.FIELD_NAME_DUPLICATE]

        self.assertEqual(sorted(issue.client_id for issue in duplicates), ["c1", "c3"])
        self.assertEqual(rejection.status_code, 400)

    def test_duplicado_contra_un_campo_activo_existente(self):
        rejection = self.rejected(normal("c1", "nombre"))

        self.assertEqual(rejection.code, fs.FIELD_NAME_DUPLICATE)
        self.assertEqual(rejection.status_code, 409)
        self.assertIn("Ya existe un campo con el nombre 'nombre'", rejection.detail["message"])

    def test_tipo_no_soportado_o_ausente(self):
        for value in ("FLOAT64", "RARO", 5):
            with self.subTest(tipo=value):
                self.assertEqual(self.rejected(normal("c1", "X", value)).code, fs.FIELD_TYPE_UNSUPPORTED)

        self.assertEqual(self.rejected({"client_id": "c1", "nombre_campo": "X", "etiqueta": "x"}).code, fs.FIELD_TYPE_UNSUPPORTED)

    def test_etiqueta_obligatoria_y_orden_y_obligatorio_validos(self):
        self.assertEqual(self.rejected({**normal("c1", "X"), "etiqueta": "  "}).code, fs.FIELD_LABEL_INVALID)

        for orden in (0, -1, True, 1.5, "2"):
            with self.subTest(orden=orden):
                self.assertEqual(self.rejected(normal("c1", "X", orden=orden)).code, fs.FIELD_ORDER_INVALID)

        self.assertEqual(self.rejected(normal("c1", "X", obligatorio="si")).code, fs.FIELD_BATCH_INVALID)

    def test_orden_repetido_en_el_lote_o_contra_un_campo_existente(self):
        inner = self.rejected(normal("c1", "A", orden=9), normal("c2", "B", orden=9))

        self.assertEqual({issue.client_id for issue in inner.issues}, {"c1", "c2"})
        self.assertEqual(inner.code, fs.FIELD_ORDER_INVALID)

        existing = self.rejected(normal("c1", "A", orden=2))

        self.assertEqual((existing.code, existing.status_code), (fs.FIELD_ORDER_INVALID, 409))

    def test_cuerpo_con_forma_invalida(self):
        for body in (None, [], {"fields": []}, {"fields": "x"}, {"fields": [1]}, {"fields": [normal("c1", "A")], "extra": 1}, {"otra": []}):
            with self.subTest(body=body):
                self.assertEqual(self.rejected(body=body).code, fs.FIELD_BATCH_INVALID)

        self.assertEqual(self.rejected({**normal("c1", "A"), "rol": "SUPER_ADMIN"}).code, fs.FIELD_BATCH_INVALID, "una propiedad desconocida se rechaza")

    def test_se_devuelven_todos_los_errores_y_el_primero_va_en_detail(self):
        rejection = self.rejected(normal("c1", "APV ID"), normal("c2", "registro_id"), normal("c3", "OK", "RARO"), normal("c4", "nombre"))
        detail = rejection.detail

        self.assertEqual(
            [error["code"] for error in detail["errors"]],
            [fs.FIELD_NAME_INVALID, fs.FIELD_NAME_RESERVED, fs.FIELD_TYPE_UNSUPPORTED, fs.FIELD_NAME_DUPLICATE],
        )
        self.assertEqual({k: detail[k] for k in ("code", "message", "client_id", "field")}, {k: detail["errors"][0][k] for k in ("code", "message", "client_id", "field")})
        self.assertEqual(rejection.status_code, 400, "400 si algun problema es 400")

    def test_el_error_es_estable_y_no_expone_internos(self):
        rejection = self.rejected(normal("c1", "APV ID"))
        text = json.dumps(rejection.detail)

        for forbidden in ("SELECT", "INSERT", "catalogos_campos", "Traceback", "base-maestra"):
            self.assertNotIn(forbidden, text)

        self.assertEqual(set(rejection.detail) - {"errors"}, {"code", "message", "client_id", "field"})


# --- 3) campos calculados y referencias tipadas ------------------------------------------------------------------------------

class CalculatedFields(Base):
    def reject_formula(self, formula, code=fs.FIELD_REFERENCE_INVALID, *extra):
        rejection = self.rejected(*extra, calculated("edad", "EDAD", formula))

        self.assertEqual(rejection.code, code)

        return rejection

    def test_referencia_a_un_client_id_inexistente(self):
        self.reject_formula(age_of_client("no-existe"), fs.FIELD_REFERENCE_INVALID, normal("fecha", "FECHA_ALTA", "DATE"))

    def test_referencia_a_un_campo_existente_inexistente_o_inactivo(self):
        for target in ("uuid-que-no-existe", "f-viejo", "x-ajeno"):
            with self.subTest(id=target):
                self.reject_formula({"v": 1, "op": "AGE", "args": [{"field": {"kind": "field", "id": target}}]})

    def test_la_referencia_ambigua_se_rechaza(self):
        for reference in ("f-nac", "FECHA_NACIMIENTO", {"kind": "name", "id": "FECHA_NACIMIENTO"}, {"id": "f-nac"}, {"kind": "field"}, {"kind": "field", "id": "f-nac", "x": 1}, {"kind": "field", "id": 5}, None):
            with self.subTest(reference=reference):
                self.reject_formula({"v": 1, "op": "AGE", "args": [{"field": reference}]})

    def test_un_client_id_no_se_confunde_con_un_uuid_real(self):
        # Un client_id que coincide con el campo_id de un campo existente sigue siendo una referencia al LOTE (kind lo distingue).
        self.reject_formula(age_of_client("f-nac"))

    def test_un_calculado_no_puede_depender_de_otro_calculado_del_lote(self):
        rejection = self.rejected(
            normal("fecha", "FECHA_ALTA", "DATE"),
            calculated("edad", "ANTIGUEDAD", age_of_client("fecha")),
            calculated("doble", "DOBLE", {"v": 1, "op": "MULTIPLY", "args": [{"field": {"kind": "client", "id": "edad"}}, {"number": "2"}]}),
        )

        self.assertIn(fs.FIELD_REFERENCE_INVALID, self.codes(rejection))
        self.assertEqual([i.client_id for i in rejection.issues if i.code == fs.FIELD_REFERENCE_INVALID], ["doble"])

    def test_formula_invalida(self):
        cases = {
            "tipo incompatible": {"v": 1, "op": "AGE", "args": [{"field": {"kind": "field", "id": "f-nom"}}]},
            "operacion desconocida": {"v": 1, "op": "BORRAR", "args": []},
            "aridad": {"v": 1, "op": "AGE", "args": []},
            "version": {"v": 9, "op": "AGE", "args": [{"field": {"kind": "field", "id": "f-nac"}}]},
        }

        for name, formula in cases.items():
            with self.subTest(caso=name):
                rejection = self.rejected(calculated("edad", "EDAD", formula))

                self.assertEqual(rejection.code, fs.FIELD_CALCULATION_INVALID)
                self.assertEqual(rejection.issues[0].client_id, "edad")
                self.assertEqual(rejection.issues[0].field, "calculo")

    def test_una_formula_que_no_es_objeto(self):
        self.assertEqual(self.rejected(calculated("edad", "EDAD", "AGE(f-nac)")).code, fs.FIELD_CALCULATION_INVALID)

    def test_el_tipo_declarado_debe_coincidir_con_la_formula(self):
        rejection = self.rejected(calculated("edad", "EDAD", age_of_client("fecha"), tipo="STRING"), normal("fecha", "FECHA_ALTA", "DATE"))

        self.assertEqual(rejection.code, fs.FIELD_CALCULATION_INVALID)
        self.assertEqual(rejection.issues[0].field, "tipo")
        self.assertEqual(self.batch(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "EDAD", age_of_client("fecha"), tipo="int64"))["count"], 2)

    def test_con_la_bandera_apagada_no_se_crean_calculados(self):
        client = install(self, calculated=False)
        before = client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            catalog_service.create_catalog_fields_batch(CAT, {"fields": [normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "EDAD", age_of_client("fecha"))]})

        self.assertEqual(caught.exception.code, fs.FIELD_CALCULATION_DISABLED)
        self.assertEqual(client.snapshot(), before)

    def test_tope_de_campos_calculados_por_catalogo(self):
        with mock.patch.object(mod, "MAX_CALCULATED_FIELDS", 1):
            rejection = self.rejected(
                normal("fecha", "FECHA_ALTA", "DATE"),
                calculated("a", "EDAD_A", age_of_client("fecha")),
                calculated("b", "EDAD_B", age_of_client("fecha")),
            )

        self.assertEqual(rejection.code, fs.FIELD_CALCULATION_LIMIT)

    def test_choques_con_la_tabla_fisica(self):
        table = object()

        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: table), \
             mock.patch.object(catalog_service, "_is_managed", lambda t, c: True), \
             mock.patch.object(catalog_service, "_physical_types", lambda t: {"APV": "INT64", "EDAD_FISICA": "INT64", "MISMO": "STRING"}):
            clash = self.rejected(normal("c1", "APV", "STRING"))

            self.assertEqual((clash.code, clash.status_code), (fs.FIELD_COLUMN_CONFLICT, 409))

            calc = self.rejected(normal("fecha", "FECHA_ALTA", "DATE"), calculated("e", "EDAD_FISICA", age_of_client("fecha")))

            self.assertEqual(calc.code, fs.FIELD_COLUMN_CONFLICT)
            self.assertEqual(calc.issues[0].client_id, "e")

            # Mismo tipo que la columna existente: se reutiliza (como el alta individual).
            self.assertEqual(self.batch(normal("m", "MISMO", "STRING"))["count"], 1)


# --- 4) atomicidad y concurrencia: transaccion con FILA DE CONTROL -------------------------------------------------------------

OTHER = "cccccccc-3333-4333-8333-cccccccccccc"


class Atomicity(Base):
    """Toda alta de campos (lote o individual) es una TRANSACCION: CONTROL -> COMPROBACION -> INSERCION -> COMMIT. El doble (fields_world.py) es una simulacion que verifica ese orden y modela
    lo MEDIDO en DEV: el UPDATE de control aborta si otra transaccion confirmo cambios de control despues de la instantanea, o si otra abierta lo esta modificando."""

    def competing(self, *fields):
        """Otro LOTE que llega mientras esta: devuelve su resultado o la excepcion que provoco."""

        try:
            return catalog_service.create_catalog_fields_batch(CAT, {"fields": list(fields)})
        except fs.FieldStructureRejection as rejection:
            return rejection

    def single(self, nombre, orden=70, catalog=CAT):
        return catalog_service.create_catalog_field(catalog, nombre, nombre.title(), "STRING", False, orden, "u")

    def competing_single(self, nombre, orden=70):
        """Otra ALTA INDIVIDUAL que llega mientras esta."""

        try:
            return self.single(nombre, orden)
        except fs.FieldStructureRejection as rejection:
            return rejection

    def names(self, name):
        return [r for r in self.client.rows if r["catalogo_id"] == CAT and r["activo"] and r["nombre_campo"].upper() == name]

    def assert_conflict(self, rejection):
        self.assertIsInstance(rejection, fs.FieldStructureRejection)
        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_STRUCTURE_CONFLICT, 409))
        self.assertEqual(rejection.detail["message"], fs.MSG_STRUCTURE_CONFLICT)

    def test_la_validacion_falla_y_no_hay_ninguna_escritura(self):
        rejection = self.rejected(normal("c1", "VALIDO_1"), normal("c2", "APV ID"), normal("c3", "VALIDO_2"))

        self.assertEqual(rejection.code, fs.FIELD_NAME_INVALID)
        self.assertNotIn("VALIDO_1", {r["nombre_campo"] for r in self.client.rows})

    def test_la_transaccion_sigue_el_orden_control_comprobacion_insercion_commit(self):
        self.batch(normal("c1", "APV"))

        self.assertEqual(self.client.log, ["begin", "control", "check", "insert", "commit"])
        self.assertIsNone(self.client.control_holder, "el control se libera")
        self.assertEqual(self.client.controls[CAT], 1, "la version de control sube con cada alta confirmada")
        self.assertEqual(self.client.controls[OTHER_CAT], 0, "la fila de otro catalogo no cambia")

    def test_el_alta_individual_sigue_el_mismo_orden(self):
        self.single("CAMPO_X")

        self.assertEqual(self.client.log, ["begin", "control", "check", "insert", "commit"])
        self.assertEqual(self.client.controls[CAT], 1)

    # -- batch vs batch --
    def test_batch_vs_batch_mismo_nombre_solo_uno_completa(self):
        # B llega mientras A ya tiene el control: B falla de inmediato (sin cola); A termina.
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", self.competing(normal("b1", "CAMPO_X")))
        result = self.batch(normal("a1", "CAMPO_X"))

        self.assertEqual(result["count"], 1)
        self.assert_conflict(outcome["b"])
        self.assertEqual(len(self.names("CAMPO_X")), 1, "solo existe un CAMPO_X")
        self.assertEqual(self.client.log, ["begin", "control", "begin", "rollback", "check", "insert", "commit"])

    # -- batch vs individual y al reves --
    def test_batch_vs_individual_mismo_nombre_nunca_quedan_dos(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", self.competing_single("CAMPO_X"))
        result = self.batch(normal("a1", "CAMPO_X", orden=70))

        self.assertEqual(result["count"], 1)
        self.assert_conflict(outcome["b"])
        self.assertEqual(len(self.names("CAMPO_X")), 1)

    def test_individual_vs_batch_mismo_nombre_nunca_quedan_dos(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", self.competing(normal("b1", "CAMPO_X", orden=70)))
        self.single("CAMPO_X")

        self.assert_conflict(outcome["b"])
        self.assertEqual(len(self.names("CAMPO_X")), 1)

    def test_individual_vs_individual_mismo_nombre_nunca_quedan_dos(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", self.competing_single("CAMPO_X"))
        self.single("CAMPO_X")

        self.assert_conflict(outcome["b"])
        self.assertEqual(len(self.names("CAMPO_X")), 1)

    def test_el_alta_individual_ya_no_es_un_insert_directo(self):
        # Regresion del hallazgo de la prueba DEV: un INSERT sin transaccion atravesaba el bloqueo del lote y dejaba dos activos.
        self.single("CAMPO_X")

        self.assertEqual([call[0] for call in self.client.writes()], ["script"])
        self.assertNotIn("insert", [call[0] for call in self.client.calls])

    def test_la_carrera_ocurre_tras_la_comprobacion_previa_del_servicio(self):
        # La comprobacion previa (get_catalog_fields) ve el estado ANTERIOR: otro lote confirma CAMPO_X justo antes del BEGIN. La comprobacion DENTRO de la transaccion lo detecta.
        outcome = {}

        self.client.hooks["before_begin"] = lambda client: outcome.setdefault("b", self.competing(normal("b1", "CAMPO_X", orden=70)))

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.single("CAMPO_X")

        self.assertEqual(outcome["b"]["count"], 1)
        self.assert_conflict(caught.exception)
        self.assertEqual(len(self.names("CAMPO_X")), 1)

    def test_el_otro_lote_termino_justo_antes_de_empezar_la_transaccion_la_comprobacion_lo_ve(self):
        outcome = {}

        self.client.hooks["before_begin"] = lambda client: outcome.setdefault("b", self.competing(normal("b1", "CAMPO_X")))

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("a1", "CAMPO_X"))

        self.assertEqual(outcome["b"]["count"], 1)
        self.assert_conflict(caught.exception)
        self.assertEqual(len(self.names("CAMPO_X")), 1)
        self.assertEqual(self.client.log[-4:], ["begin", "control", "check", "rollback"])

    # -- SNAPSHOT ANTIGUO (el caso critico medido en DEV) --
    def test_snapshot_antiguo_b_empieza_a_confirma_b_intenta_tomar_el_control(self):
        # T0 B BEGIN; T1..T4 A (BEGIN, control, INSERT, COMMIT); T5 B intenta el control. Con el bloqueo viejo (DELETE WHERE FALSE) B continuaba con la instantanea anterior y duplicaba.
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", self.competing(normal("a1", "CAMPO_X")))

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("b1", "CAMPO_X"))

        self.assertEqual(outcome["a"]["count"], 1, "A confirmo")
        self.assert_conflict(caught.exception)
        self.assertEqual(len(self.names("CAMPO_X")), 1)
        self.assertEqual(self.client.log, ["begin", "begin", "control", "check", "insert", "commit", "rollback"])
        self.assertNotIn("check", self.client.log[self.client.log.index("commit") + 1:], "B nunca llego a comprobar con la instantanea vieja")

    def test_snapshot_antiguo_tambien_aborta_aunque_los_nombres_sean_distintos(self):
        # B no tiene conflicto logico, pero su instantanea es anterior al cambio de A: no puede confiar en ella (p. ej. el ORDEN que va a usar). Aborta; el cliente recarga y reintenta.
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", self.competing(normal("a1", "CAMPO_A", orden=70)))

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("b1", "CAMPO_B", orden=71))

        self.assert_conflict(caught.exception)
        self.assertEqual(self.names("CAMPO_B"), [])
        self.assertEqual(self.batch(normal("b1", "CAMPO_B", orden=71))["count"], 1, "reintentado con estado nuevo, funciona")

    def test_snapshot_antiguo_con_alta_individual(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", self.competing(normal("a1", "CAMPO_X", orden=70)))

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.single("CAMPO_X", orden=71)

        self.assert_conflict(caught.exception)
        self.assertEqual(len(self.names("CAMPO_X")), 1)

    def test_un_cambio_de_control_confirmado_antes_del_commit_aborta_el_commit(self):
        # Gana el primero que confirma: si la tabla de control cambio desde la instantanea, el COMMIT se aborta y nada de lo preparado se aplica.
        self.client.hooks["before_commit"] = lambda client: setattr(client, "control_version", client.control_version + 1)
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("c1", "APV"))

        self.assert_conflict(caught.exception)
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.controls[CAT], 0, "la version de control tambien se revierte")

    # -- fila de control faltante --
    def test_sin_fila_de_control_el_lote_no_inserta_nada(self):
        del self.client.controls[CAT]
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("c1", "APV"))

        self.assertEqual((caught.exception.code, caught.exception.status_code), (fs.FIELD_STRUCTURE_CONTROL_MISSING, 500))
        self.assertEqual(caught.exception.detail["message"], fs.MSG_STRUCTURE_CONTROL_MISSING)
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.log, ["begin", "control", "rollback"], "nunca llega a comprobar ni insertar")
        self.assertIsNone(self.client.control_holder)

    def test_sin_fila_de_control_el_alta_individual_tampoco_inserta(self):
        del self.client.controls[CAT]
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.single("CAMPO_X")

        self.assertEqual(caught.exception.code, fs.FIELD_STRUCTURE_CONTROL_MISSING)
        self.assertEqual(self.client.snapshot(), before)

    def test_la_fila_de_control_no_se_crea_de_forma_perezosa(self):
        del self.client.controls[CAT]

        with self.assertRaises(fs.FieldStructureRejection):
            self.batch(normal("c1", "APV"))

        self.assertNotIn(CAT, self.client.controls, "reparar el control es una operacion explicita, no un efecto del alta")

    # -- dos lotes distintos / dos catalogos --
    def test_dos_lotes_distintos_a_la_vez_el_segundo_falla_con_409_y_se_puede_reintentar(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", self.competing(normal("b1", "CAMPO_B")))

        self.assertEqual(self.batch(normal("a1", "CAMPO_A"))["count"], 1)
        # B falla aunque no haya conflicto logico (el cliente vuelve a cargar y reintenta).
        self.assert_conflict(outcome["b"])
        self.assertEqual(self.names("CAMPO_B"), [])
        self.assertEqual(self.batch(normal("b1", "CAMPO_B"))["count"], 1, "reintentado en solitario, funciona")
        self.assertEqual(len(self.names("CAMPO_A")) + len(self.names("CAMPO_B")), 2)

    def test_altas_secuenciales_distintas_no_interfieren(self):
        self.assertEqual(self.batch(normal("a1", "CAMPO_A"))["count"], 1)
        self.assertEqual(self.batch(normal("b1", "CAMPO_B"))["count"], 1)
        self.single("CAMPO_C", orden=90)
        self.assertEqual(self.client.log.count("commit"), 3)
        self.assertEqual(self.client.controls[CAT], 3)

    # -- conflicto al tomar el control --
    def test_conflicto_al_tomar_el_control_rollback_cero_estado_parcial_y_error_estable(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("c1", "APV"), normal("c2", "AGENCIA"))

        self.assert_conflict(caught.exception)
        self.assertEqual(self.client.snapshot(), before)
        self.assertIsNone(self.client.control_holder)
        self.assertEqual(self.client.log[-1], "rollback")

    def test_la_cola_de_dml_saturada_tambien_es_un_conflicto_409(self):
        self.client.fail_at["control"] = BadRequest("Resources exceeded: Too many DML statements outstanding against table catalog_field_structure_control, limit is 20")

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.batch(normal("c1", "APV"))

        self.assert_conflict(caught.exception)

    def test_otros_errores_de_bigquery_no_se_disfrazan_de_conflicto(self):
        for error in (Forbidden("permiso insuficiente"), BadRequest("Syntax error: Unexpected keyword"), RuntimeError("boom")):
            for operation in ("lote", "individual"):
                with self.subTest(error=type(error).__name__, operacion=operation):
                    client = install(self)
                    client.fail_at["control"] = error

                    with self.assertRaises(type(error)):
                        if operation == "lote":
                            catalog_service.create_catalog_fields_batch(CAT, {"fields": [normal("c1", "APV")]})
                        else:
                            self.single("APV")

                    self.assertEqual([r for r in client.rows if r["nombre_campo"] == "APV"], [])

    # -- rollback --
    def test_error_despues_del_control_y_antes_del_insert_revierte_control_y_metadata(self):
        self.client.fail_at["after_control"] = RuntimeError("fallo interno secreto")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            self.batch(normal("c1", "APV"), normal("c2", "AGENCIA"))

        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.controls[CAT], 0, "la version de control se revierte")
        self.assertIsNone(self.client.control_holder, "el control se libera tras el rollback")
        self.assertEqual(self.client.log, ["begin", "control", "rollback"])
        self.assertEqual(self.batch(normal("c1", "APV"))["count"], 1, "una solicitud posterior no queda bloqueada")

    def test_error_durante_el_insert_revierte_todo(self):
        self.client.fail_at["insert"] = RuntimeError("fallo a mitad del insert")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            self.batch(normal("c1", "APV"), normal("c2", "AGENCIA"), normal("c3", "ZONA"))

        self.assertEqual(self.client.snapshot(), before, "ni la primera fila preparada queda")
        self.assertEqual(self.client.controls[CAT], 0)
        self.assertEqual(self.client.log, ["begin", "control", "check", "insert", "rollback"])

    def test_error_tras_modificar_el_control_en_el_alta_individual_revierte_todo(self):
        self.client.fail_at["after_control"] = RuntimeError("x")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            self.single("CAMPO_X")

        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.controls[CAT], 0)
        self.assertEqual(self.single("CAMPO_X")["status"], "ok", "el control quedo libre")

    def test_filas_insertadas_inesperadas_revierten_todo_y_se_registra(self):
        for inserted in (0, 1, 3):
            with self.subTest(filas=inserted):
                client = install(self)
                client.rows_override = inserted
                before = client.snapshot()

                with self.assertLogs(level="ERROR") as logs:
                    with self.assertRaises(fs.FieldStructureRejection) as caught:
                        catalog_service.create_catalog_fields_batch(CAT, {"fields": [normal("c1", "APV"), normal("c2", "AGENCIA")]})

                self.assertEqual(caught.exception.code, fs.FIELD_STRUCTURE_CONFLICT)
                self.assertIn("numero de filas inesperado", logs.output[0])
                self.assertEqual(client.snapshot(), before)

    def test_un_nombre_repetido_en_otro_catalogo_no_es_conflicto(self):
        self.client.hooks["before_begin"] = lambda client: client.committed_mutation(lambda rows: rows.append(field_row("otro", "APV", "STRING", 1, catalogo_id=OTHER)))

        self.assertEqual(self.batch(normal("c1", "APV"))["count"], 1)

    # -- altas internas de un catalogo recien creado --
    def test_el_alta_interna_de_un_catalogo_recien_creado_no_usa_transaccion(self):
        # Documentado: su catalogo_id aun no es conocido por nadie mas (sin escritor concurrente posible) y una transaccion por campo costaria ~5 s cada una al crear/importar.
        catalog_service.create_catalog_field(CAT, "CAMPO_NUEVO", "Campo", "STRING", False, 70, "u", check_physical=False, fresh_catalog=True)

        self.assertEqual([call[0] for call in self.client.writes()], ["insert"])
        self.assertEqual(self.client.controls[CAT], 0, "no toca la tabla de control")
        self.assertEqual(len(self.names("CAMPO_NUEVO")), 1)

    def test_solo_hay_una_operacion_de_escritura_aunque_el_lote_sea_grande(self):
        self.batch(*[normal(f"c{i}", f"CAMPO_{i}") for i in range(40)])

        self.assertEqual([call[0] for call in self.client.writes()], ["script"])


# --- 5) vista __calc ---------------------------------------------------------------------------------------------------------

class CalculatedView(Base):
    def lote(self):
        return self.batch(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha")))

    def test_sin_tabla_fisica_la_vista_queda_pendiente_y_la_metadata_se_guarda(self):
        result = self.lote()

        self.assertEqual(result["view"], {"status": "pending", "reason": "table_missing"})
        self.assertIn("ANTIGUEDAD", {r["nombre_campo"] for r in self.client.active()})

    def test_si_falla_reconstruir_la_vista_la_metadata_NO_se_borra(self):
        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()), \
             mock.patch.object(catalog_service, "sync_calculated_view", mock.Mock(side_effect=RuntimeError("DDL fallo"))):
            with self.assertLogs(level="ERROR"):
                result = self.lote()

        self.assertEqual(result["status"], "created")
        self.assertEqual(result["view"], {"status": "pending", "reason": "sync_failed"})
        self.assertEqual({"FECHA_ALTA", "ANTIGUEDAD"} - {r["nombre_campo"] for r in self.client.active()}, set(), "no se borra nada")

    def test_una_sincronizacion_exitosa_se_informa_como_ready(self):
        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()), \
             mock.patch.object(catalog_service, "sync_calculated_view", mock.Mock(return_value={"action": "created", "view": "v"})) as sync:
            result = self.lote()

        self.assertEqual(result["view"], {"status": "ready"})
        sync.assert_called_once()

    def test_la_vista_se_regenera_una_sola_vez_por_lote(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock(return_value={"action": "created"})) as sync:
            self.batch(normal("fecha", "FECHA_ALTA", "DATE"), calculated("a", "A_ANT", age_of_client("fecha")), calculated("b", "B_ANT", age_of_client("fecha")))

        self.assertEqual(sync.call_count, 1)

    def test_sin_calculados_no_se_toca_la_vista(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock()) as sync:
            result = self.batch(normal("c1", "APV"))

        sync.assert_not_called()
        self.assertEqual(result["view"], {"status": "not_required"})


# --- 6) SQL: estructura y parametros -----------------------------------------------------------------------------------------

class SqlShape(Base):
    def script(self, *fields):
        self.batch(*fields)

        kind, sql, params = self.client.writes()[0]

        self.assertEqual(kind, "script")

        return " ".join(sql.split()), params

    def test_el_script_es_una_transaccion_con_control_comprobacion_insercion_y_commit(self):
        sql, params = self.script(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha")))

        order = []

        for marker in fields_world.SCRIPT_ORDER:
            order.append(sql.index(marker, order[-1] if order else 0))           # cada marcador aparece DESPUES del anterior

        self.assertEqual(order, sorted(order), "BEGIN -> control -> exigir 1 fila -> comprobacion -> insercion -> verificacion de filas -> COMMIT")
        self.assertEqual(sql.count("BEGIN TRANSACTION"), 1)
        self.assertEqual(sql.count("COMMIT TRANSACTION"), 1)
        self.assertEqual(sql.count("INSERT INTO"), 1)
        self.assertTrue(sql.startswith("BEGIN TRANSACTION;"))
        self.assertTrue(sql.endswith("COMMIT TRANSACTION;"))

    def test_el_control_es_un_update_de_una_fila_real_y_no_queda_el_bloqueo_viejo(self):
        sql, params = self.script(normal("c1", "APV"))

        self.assertRegex(sql, r"UPDATE `[^`]+\.catalog_field_structure_control` SET version = version \+ 1, updated_at = CURRENT_TIMESTAMP\(\) WHERE catalogo_id = @catalogo_id;")
        self.assertIn("IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_CONTROL_MISSING'; END IF;", sql)
        self.assertNotIn("DELETE FROM", sql, "`DELETE ... WHERE FALSE` no protege (prueba DEV): no debe volver")
        self.assertNotIn("WHERE FALSE", sql)
        self.assertEqual(params["catalogo_id"].value, CAT)

    def test_la_comprobacion_va_despues_del_control_y_usa_los_campos_activos(self):
        sql, _ = self.script(normal("c1", "APV"))

        self.assertGreater(sql.index("SELECT COUNT(*)"), sql.index("FIELD_CONTROL_MISSING"))
        self.assertIn("c.catalogo_id = @catalogo_id AND c.activo = TRUE", sql)
        self.assertIn("UPPER(c.nombre_campo) = UPPER(x.nombre_campo) OR c.orden = x.orden", sql)
        self.assertIn("UNNEST(@rows) AS x", sql)
        self.assertIn("RAISE USING MESSAGE = 'FIELD_STRUCTURE_CONFLICT'", sql)

    def test_el_alta_individual_usa_el_mismo_control_y_parametros_escalares(self):
        catalog_service.create_catalog_field(CAT, "CAMPO_X", "Campo X", "STRING", False, 70, "u")

        kind, sql, params = self.client.writes()[0]
        sql = " ".join(sql.split())

        self.assertEqual(kind, "script")
        self.assertRegex(sql, r"UPDATE `[^`]+\.catalog_field_structure_control` SET version = version \+ 1")
        self.assertIn("UPPER(c.nombre_campo) = UPPER(@nombre_campo) OR c.orden = @orden", sql)
        self.assertIn("RAISE USING MESSAGE = 'FIELD_STRUCTURE_CONFLICT'", sql)
        self.assertIn("IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_BATCH_ROWS'; END IF;", sql)
        self.assertEqual(sql.count("INSERT INTO"), 1)
        self.assertNotIn("CAMPO_X", sql, "el nombre viaja como parametro")
        self.assertEqual(params["nombre_campo"].value, "CAMPO_X")

    def test_se_verifica_el_numero_de_filas_y_no_hay_manejador_que_enmascare_errores(self):
        sql, _ = self.script(normal("c1", "APV"))

        self.assertIn("IF @@row_count != @total THEN RAISE USING MESSAGE = 'FIELD_BATCH_ROWS'; END IF;", sql)
        self.assertNotIn("EXCEPTION", sql)
        self.assertNotIn("MERGE", sql)

    def test_la_insercion_usa_parametros_y_nada_se_concatena(self):
        sql, params = self.script(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha")))

        self.assertIn("FROM UNNEST(@rows) AS r", sql)
        self.assertIn("IF(r.calculo IS NULL, NULL, PARSE_JSON(r.calculo))", sql)

        for value in ("FECHA_ALTA", "ANTIGUEDAD", "America/Hermosillo"):
            self.assertNotIn(value, sql)

        self.assertEqual(params["rows"].array_type, "STRUCT")
        self.assertEqual(set(params["rows"].values[0].struct_values), {"campo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "calculo"})
        self.assertEqual(params["catalogo_id"].value, CAT)
        self.assertEqual((params["total"].type_, params["total"].value), ("INT64", 2))

    def test_sin_calculados_la_columna_calculo_no_se_menciona(self):
        sql, params = self.script(normal("c1", "APV"))

        self.assertNotIn("calculo", sql.lower())
        self.assertNotIn("calculo", params["rows"].values[0].struct_values)
        self.assertEqual(struct_values(params["rows"])[0]["nombre_campo"], "APV")

    def test_el_trabajo_va_etiquetado_con_su_operacion_y_presupuesto_de_dml(self):
        captured = {}
        original = self.client.query

        def spy(sql, job_config=None):
            captured["config"] = job_config

            return original(sql, job_config=job_config)

        with mock.patch.object(self.client, "query", spy):
            self.batch(normal("c1", "APV"))

        config = captured["config"]

        self.assertEqual(config.labels["operation"], "field-batch-create")
        self.assertEqual(config.labels["catalog"], CAT)
        self.assertEqual(config.maximum_bytes_billed, mod.limits.bq_dml_max_bytes)


# --- 7) ruta: estado, errores, auditoria y permisos --------------------------------------------------------------------------

class Route(unittest.TestCase):
    def setUp(self):
        self.client = install(self)
        self.audit = []
        self.authorized = []

        def authorize(user, catalog_id, permission, **kw):
            self.authorized.append((catalog_id, permission))

            return mock.Mock(organization_id="orgA")

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", authorize),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: self.audit.append({"accion": action.value, "actor": actor, **kw})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, *fields, body=None):
        return routes.create_catalog_fields_batch(catalog_id=CAT, data=body if body is not None else {"fields": list(fields)}, current_user=USER)

    def test_el_exito_es_201_y_la_ruta_existe_antes_que_la_de_un_campo(self):
        route = next(r for r in routes.router.routes if r.path == "/catalogs/{catalog_id}/fields/batch" and "POST" in r.methods)

        self.assertEqual(route.status_code, 201)

    def test_la_ruta_se_resuelve_a_la_funcion_correcta_en_la_aplicacion(self):
        scope = {"type": "http", "method": "POST", "path": f"/catalogs/{CAT}/fields/batch", "root_path": "", "query_string": b"", "headers": []}
        first = next(r for r in routes.router.routes if r.matches(scope)[0] == Match.FULL)

        self.assertIs(first.endpoint, routes.create_catalog_fields_batch)

    def test_requiere_manage_fields_sobre_el_catalogo_real(self):
        self.call(normal("c1", "APV"))

        self.assertEqual(self.authorized, [(CAT, Permission.MANAGE_FIELDS)])

    def test_sin_permiso_no_se_valida_ni_se_escribe_ni_se_audita(self):
        def deny(user, catalog_id, permission, **kw):
            raise HTTPException(status_code=403, detail="sin permiso")

        before = self.client.snapshot()

        with mock.patch.object(routes, "authorize_catalog", deny), mock.patch.object(catalog_service, "create_catalog_fields_batch", mock.Mock()) as service:
            with self.assertRaises(HTTPException) as caught:
                self.call(normal("c1", "APV"))

        self.assertEqual(caught.exception.status_code, 403)
        service.assert_not_called()
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.audit, [])

    def test_auditoria_de_un_lote_creado(self):
        result = self.call(normal("fecha", "FECHA_ALTA", "DATE"), calculated("edad", "ANTIGUEDAD", age_of_client("fecha")))

        self.assertEqual([a["accion"] for a in self.audit], [AuditAction.CREATE_CATALOG_FIELDS_BATCH.value])

        event = self.audit[0]

        self.assertEqual(event["actor"]["usuario_id"], "u-admin")
        self.assertEqual((event["organization_id"], event["catalog_id"]), ("orgA", CAT))
        self.assertNotIn("outcome", event, "exito")
        self.assertEqual(event["metadata"]["count"], 2)
        self.assertEqual(event["metadata"]["calculated_count"], 1)
        self.assertEqual(event["metadata"]["field_ids"], [f["campo_id"] for f in result["fields"]])
        self.assertEqual(event["metadata"]["view_status"], "pending")
        self.assertEqual(event["metadata"]["batch_id"], result["batch_id"])
        self.assertFalse(event["metadata"]["field_ids_truncated"])

        text = json.dumps(event["metadata"])

        for forbidden in ("FECHA_ALTA", "ANTIGUEDAD", "AGE", "calculo"):
            self.assertNotIn(forbidden, text, "la auditoria no guarda nombres, formulas ni valores")

    def test_la_auditoria_acota_la_lista_de_ids_de_un_lote_grande(self):
        self.call(*[normal(f"c{i}", f"CAMPO_{i}") for i in range(60)])
        metadata = self.audit[0]["metadata"]

        self.assertEqual(metadata["count"], 60)
        self.assertEqual(len(metadata["field_ids"]), routes.AUDIT_LIST_LIMIT)
        self.assertTrue(metadata["field_ids_truncated"])

    def test_un_rechazo_se_audita_como_rejected_sin_evento_de_exito(self):
        with self.assertRaises(fs.FieldStructureRejection):
            self.call(normal("c1", "APV ID"), normal("c2", "registro_id"))

        self.assertEqual(len(self.audit), 1)

        event = self.audit[0]

        self.assertEqual(event["accion"], "CREATE_CATALOG_FIELDS_BATCH")
        self.assertEqual(event["outcome"], Outcome.REJECTED)
        self.assertEqual(event["status_code"], 400)
        self.assertEqual(event["metadata"], {"reason": fs.FIELD_NAME_INVALID, "error_count": 2, "error_codes": [fs.FIELD_NAME_INVALID, fs.FIELD_NAME_RESERVED]})
        self.assertNotIn("APV", json.dumps(event["metadata"]))
        self.assertEqual(self.client.writes(), [])

    def test_un_conflicto_concurrente_se_audita_como_rechazo(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)

        with self.assertRaises(fs.FieldStructureRejection):
            self.call(normal("c1", "APV"))

        self.assertEqual((self.audit[0]["outcome"], self.audit[0]["status_code"]), (Outcome.REJECTED, 409))
        self.assertEqual(self.audit[0]["metadata"]["reason"], fs.FIELD_STRUCTURE_CONFLICT)

    def test_una_transaccion_abortada_nunca_se_audita_como_creacion_exitosa(self):
        # Todas las formas en que la transaccion termina SIN crear nada: un solo evento REJECTED/FAILURE y ningun evento de exito.
        scenarios = {
            "aborto por actualizacion concurrente": lambda c: c.fail_at.__setitem__("control", BadRequest(CONCURRENT_UPDATE)),
            "conflicto detectado despues del bloqueo": lambda c: c.hooks.__setitem__("before_begin", lambda cl: cl.committed_mutation(lambda rows: rows.append(field_row("otro", "APV", "STRING", 50)))),
            "filas inesperadas": lambda c: setattr(c, "rows_override", 0),
            "fallo inesperado despues del bloqueo": lambda c: c.fail_at.__setitem__("after_control", RuntimeError("x")),
            "fallo durante el insert": lambda c: c.fail_at.__setitem__("insert", RuntimeError("x")),
        }

        for name, arrange in scenarios.items():
            with self.subTest(escenario=name):
                self.audit.clear()
                self.client = install(self)
                arrange(self.client)

                with self.assertRaises((fs.FieldStructureRejection, RuntimeError)):
                    self.call(normal("c1", "APV"))

                self.assertEqual(len(self.audit), 1)
                self.assertIn(self.audit[0]["outcome"], (Outcome.REJECTED, Outcome.FAILURE))
                self.assertNotIn("batch_id", self.audit[0].get("metadata") or {}, "no hay metadata de un lote creado")
                self.assertEqual([r for r in self.client.rows if r["nombre_campo"] == "APV" and r["campo_id"] != "otro"], [])

    def test_un_fallo_inesperado_se_audita_como_failure_sin_el_mensaje(self):
        self.client.fail_at["after_control"] = RuntimeError("detalle interno secreto")

        with self.assertRaises(RuntimeError):
            self.call(normal("c1", "APV"))

        event = self.audit[0]

        self.assertEqual((event["outcome"], event["status_code"]), (Outcome.FAILURE, 500))
        self.assertNotIn("secreto", json.dumps(event, default=str))
        self.assertEqual([a["accion"] for a in self.audit], ["CREATE_CATALOG_FIELDS_BATCH"])

    def test_un_catalogo_inexistente_es_404_y_no_escribe(self):
        with mock.patch.object(catalog_service, "get_catalog", mock.Mock(side_effect=HTTPException(status_code=404, detail="Catalogo no encontrado"))):
            with self.assertRaises(HTTPException) as caught:
                self.call(normal("c1", "APV"))

        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self.client.writes(), [])

    def test_el_endpoint_individual_sigue_igual(self):
        # Compatibilidad: el alta individual conserva su firma y su ruta.
        route = next(r for r in routes.router.routes if r.path == "/catalogs/{catalog_id}/fields" and "POST" in r.methods)

        self.assertEqual(route.endpoint.__name__, "create_catalog_field")
        self.assertIn(None, (route.status_code,))


if __name__ == "__main__":
    unittest.main()

"""Limites de entrada de los campos de un catalogo: STRING 120 caracteres, INT64 y NUMERIC 15 digitos. Una sola funcion (app/services/field_limits.py) para alta, edicion,
API directa e importacion; sin tocar BigQuery cuando se rechaza.

    python -m unittest discover -s tests -v
"""

import asyncio
import decimal
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_authorization import arequest
from test_import_records import HEADERS, ImportBase, make_csv

from app.main import app
from app.services import catalog_import_service as import_mod
from app.services import catalog_service as cs_mod
from app.services import field_limits as limits
from app.services.audit_service import audit_service
from app.services.catalog_service import catalog_service
from app.utils import rate_limit as rl
from app.utils.auth import get_current_user

ROOT = Path(__file__).resolve().parents[2]
SUPER = {"usuario_id": "sa", "email": "sa@grupogranauto.mx", "nombre": "sa", "is_super_admin": True, "roles": [], "catalog_grants": []}

# Mismos casos que tests/fieldLimits.test.mjs: el frontend y el backend cuentan igual.
DIGIT_VECTORS = [
    ("0", 0), ("-1", 1), ("1", 1), ("123.45", 5), ("-123.45", 5), ("123456789012", 12), ("-123456789012", 12), ("1234567890123", 13),
    ("1234567890.12", 12), ("-1234567890.12", 12), ("12345678901.12", 13), ("123456789012.34", 14), ("000000000001", 1),
    ("0.05", 2), ("1.50", 3), (".5", 1), ("5.", 1), ("0.0", 1), ("00012", 2), ("+5", 1), ("-0", 0), ("0.000000000001", 12),
]


def field(name, tipo, obligatorio=False):
    return {"campo_id": name, "nombre_campo": name, "etiqueta": name.title(), "tipo": tipo, "obligatorio": obligatorio, "orden": 1, "activo": True}


FIELDS = [field("NOMBRE", "STRING", True), field("DESCRIPCION", "STRING"), field("EDAD", "INT64"), field("SUELDO", "NUMERIC"), field("ACTIVO", "BOOL"),
          field("ALTA", "DATE"), field("FOTO", "IMAGEN")]
CATALOG = {"catalogo_id": "c1", "organizacion_id": "orgA", "nombre": "Personal", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
           "campo_nombre_imagen": None, "ruta_imagenes": None, "permite_imagenes": False, "activo": True}


class Digits(unittest.TestCase):
    def test_conteo_de_digitos_de_la_representacion_canonica(self):
        for text, expected in DIGIT_VECTORS:
            with self.subTest(text=text):
                self.assertEqual(limits.count_digits(decimal.Decimal(text)), expected)

    def test_la_notacion_cientifica_no_evade_el_conteo_ni_se_expande_en_memoria(self):
        self.assertEqual(limits.count_digits(decimal.Decimal("1e3")), 4)
        self.assertEqual(limits.count_digits(decimal.Decimal("1E+3")), 4)
        self.assertEqual(limits.count_digits(decimal.Decimal("1e999")), 1000)
        self.assertEqual(limits.count_digits(decimal.Decimal("1e999999999")), 1_000_000_000)      # sin crear un texto de mil millones de digitos
        self.assertEqual(limits.count_digits(decimal.Decimal("0e1000")), 0)
        self.assertEqual(limits.count_digits(decimal.Decimal("1e-999")), 999)

    def test_no_finitos_no_se_miden(self):
        for text in ("NaN", "Infinity", "-Infinity"):
            self.assertIsNone(limits.count_digits(decimal.Decimal(text)))
            self.assertIsNone(limits.measure("NUMERIC", text))


class MeasureString(unittest.TestCase):
    def test_60_si_61_no(self):
        self.assertIsNone(limits.measure("STRING", "a" * 120))
        self.assertEqual(limits.measure("STRING", "a" * 121), (limits.LENGTH, 121))

    def test_unicode_cuenta_caracteres_no_bytes(self):
        accents = "é" * 120                                    # 240 bytes en UTF-8, 120 caracteres
        self.assertEqual(len(accents.encode("utf-8")), 240)
        self.assertIsNone(limits.measure("STRING", accents))
        self.assertEqual(limits.measure("STRING", "é" * 121), (limits.LENGTH, 121))
        self.assertIsNone(limits.measure("STRING", "ñ" * 30 + "José Pérez".ljust(30, "x")))
        self.assertIsNone(limits.measure("STRING", "😀" * 120))                   # 120 puntos de codigo (480 bytes)
        self.assertEqual(limits.measure("STRING", "😀" * 121), (limits.LENGTH, 121))
        self.assertIsNone(limits.measure("STRING", "日本語" * 40))
        self.assertEqual(limits.measure("STRING", "日本語" * 40 + "x"), (limits.LENGTH, 121))

    def test_no_se_recorta_ni_se_normaliza(self):
        value = "  " + "a" * 119                                # 121 con los espacios: la medida es la del valor tal como se almacenara (sin trim nuevo)
        self.assertEqual(limits.measure("STRING", value), (limits.LENGTH, 121))
        self.assertIsNone(limits.measure("STRING", " " * 120))

    def test_nulo_vacio_y_bool(self):
        for value in (None, "", True, False):
            self.assertIsNone(limits.measure("STRING", value))

    def test_un_numero_en_un_campo_de_texto_se_mide_como_texto(self):
        self.assertEqual(limits.measure("STRING", 10 ** 130), (limits.LENGTH, 131))
        self.assertIsNone(limits.measure("STRING", 12345))

    def test_el_tipo_se_compara_sin_distinguir_mayusculas(self):
        self.assertEqual(limits.measure("string", "a" * 121), (limits.LENGTH, 121))


class MeasureNumeric(unittest.TestCase):
    CASES = [(0, True), (-1, True), (123456789012, True), (-123456789012, True), (1234567890123, False), (-1234567890123, False)]

    def test_enteros_12_si_13_no_el_signo_no_cuenta(self):
        for value, valid in self.CASES:
            for field_type in ("INT64", "NUMERIC"):
                for shape in (value, str(value)):
                    with self.subTest(value=value, type=field_type, shape=type(shape).__name__):
                        self.assertEqual(limits.measure(field_type, shape) is None, valid)

    def test_decimales_por_digitos_totales(self):
        for text, digits in DIGIT_VECTORS:
            for shape in (text, decimal.Decimal(text)):
                with self.subTest(text=text, shape=type(shape).__name__):
                    self.assertEqual(limits.measure("NUMERIC", shape) is None, digits <= 12)

    def test_el_float_de_un_json_se_mide_como_lo_escribio_el_usuario(self):
        self.assertIsNone(limits.measure("NUMERIC", 1234567890.12))
        self.assertEqual(limits.measure("NUMERIC", 12345678901.12), (limits.DIGITS, 13))
        self.assertIsNone(limits.measure("NUMERIC", 123.45))
        self.assertIsNone(limits.measure("NUMERIC", -123.45))
        self.assertEqual(limits.measure("NUMERIC", 1e20)[0], limits.DIGITS)

    def test_enteros_gigantes_se_rechazan_sin_convertirlos_a_texto(self):
        self.assertEqual(limits.measure("INT64", 10 ** 5000)[0], limits.DIGITS)
        self.assertEqual(limits.measure("NUMERIC", -(10 ** 5000))[0], limits.DIGITS)

    def test_ceros_y_notacion_cientifica_en_texto(self):
        self.assertIsNone(limits.measure("INT64", "000000000000001"))
        self.assertEqual(limits.measure("INT64", "1e999")[0], limits.DIGITS)
        self.assertEqual(limits.measure("NUMERIC", "1E999")[0], limits.DIGITS)
        self.assertIsNone(limits.measure("INT64", "1e3"))

    def test_lo_que_no_es_numero_no_es_asunto_de_este_limite(self):
        for value in ("abc", "", "  ", [], {}, "12 34"):
            self.assertIsNone(limits.measure("INT64", value))

    def test_booleanos_y_nulos_no_se_miden(self):
        for value in (None, True, False):
            self.assertIsNone(limits.measure("INT64", value))


class OtherTypesAreUntouched(unittest.TestCase):
    def test_bool_date_datetime_timestamp_imagen_conservan_sus_validaciones(self):
        for field_type in ("BOOL", "DATE", "DATETIME", "TIMESTAMP", "IMAGEN"):
            for value in ("x" * 500, "9" * 100, 10 ** 100):
                self.assertIsNone(limits.measure(field_type, value), field_type)

    def test_los_alias_no_soportados_no_se_inventan(self):
        for field_type in ("INTEGER", "DECIMAL", "FLOAT64", "VARCHAR", None, ""):
            self.assertIsNone(limits.measure(field_type, "9" * 50))

    def test_las_constantes_son_globales(self):
        self.assertEqual((limits.STRING_MAX_LENGTH, limits.NUMERIC_MAX_DIGITS), (120, 12))
        sources = [p for p in (ROOT / "backend" / "app").rglob("*.py") if p.name != "field_limits.py"]

        for path in sources:
            text = path.read_text(encoding="utf-8")
            for forbidden in ("[:120]", "> 120", "< 120", "== 120", "> 12)", "len(text) > 12"):
                self.assertNotIn(forbidden, text, f"{path.name}: {forbidden}")


class Messages(unittest.TestCase):
    def test_mensaje_de_texto(self):
        self.assertEqual(limits.limit_message("DESCRIPCION", limits.LENGTH), 'El campo "DESCRIPCION" permite un máximo de 120 caracteres.')

    def test_mensaje_numerico_habla_de_digitos_no_de_caracteres(self):
        message = limits.limit_message("EDAD", limits.DIGITS)

        self.assertEqual(message, 'El campo "EDAD" permite un máximo de 12 dígitos.')
        self.assertNotIn("caracteres", message)

    def test_validate_field_value_lanza_400_funcional(self):
        with self.assertRaises(HTTPException) as caught:
            limits.validate_field_value(field("NOMBRE", "STRING"), "x" * 121)

        self.assertEqual((caught.exception.status_code, caught.exception.detail), (400, 'El campo "NOMBRE" permite un máximo de 120 caracteres.'))
        limits.validate_field_value(field("NOMBRE", "STRING"), "x" * 120)
        limits.validate_field_value(field("NOMBRE", "STRING"), None)

    def test_ni_el_mensaje_ni_el_log_llevan_el_valor_ni_el_esquema(self):
        secret = "SECRETO-" + "z" * 130

        with self.assertLogs("app.services.field_limits", level="INFO") as logs:
            with self.assertRaises(HTTPException) as caught:
                limits.validate_field_value(field("NOMBRE", "STRING"), secret)

        text = str(caught.exception.detail) + " ".join(r.getMessage() for r in logs.records)

        self.assertNotIn("SECRETO", text)
        self.assertNotIn("zzz", text)
        for word in ("base-maestra", "dataset", "SELECT", "tabla", "project"):
            self.assertNotIn(word.lower(), text.lower())
        self.assertIn("campo=NOMBRE", text)
        self.assertIn("medida=138", text)                      # solo campo y medida

    def test_el_motivo_corto_de_las_filas_de_importacion(self):
        self.assertEqual(limits.limit_reason(limits.LENGTH), "máximo 120 caracteres")
        self.assertEqual(limits.limit_reason(limits.DIGITS), "máximo 12 dígitos")


class RecordingClient:
    def get_table(self, ref, *args, **kwargs):
        # CAT-LOOKUP etapa 2: cada escritura comprueba si la metadata de llaves esta migrada; este doble representa metadata SIN migrar.
        from google.api_core.exceptions import NotFound

        raise NotFound(ref)

    def __init__(self):
        self.statements = []

    def query(self, sql, job_config=None):
        self.statements.append(" ".join(sql.split()))

        return SimpleNamespace(result=lambda: [], num_dml_affected_rows=1)

    def writes(self):
        return [s for s in self.statements if s.startswith(("INSERT", "UPDATE", "DELETE", "MERGE"))]


class ServiceCase(unittest.TestCase):
    """create_record / update_record reales con un cliente de BigQuery que solo registra."""

    def setUp(self):
        self.client = RecordingClient()
        self.current = {"registro_id": "r1", "NOMBRE": "Ana", "DESCRIPCION": "d" * 150, "EDAD": 30, "SUELDO": decimal.Decimal("1500.50")}

        for patcher in (
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in FIELDS]),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: "orgA"),
            mock.patch.object(catalog_service, "get_record", lambda **kw: dict(self.current)),
            mock.patch.object(catalog_service, "get_organization", lambda org: {"ruta_ftp_base": None}),
            mock.patch.object(catalog_service, "assert_managed_table", lambda *a, **k: None),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),     # el preflight de columnas se prueba en test_image_integrity
            mock.patch.object(cs_mod.bigquery_service, "client", self.client),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, **data):
        return catalog_service.create_record(catalog_id="c1", data={"NOMBRE": "Ana", **data}, user="u")

    def update(self, current_record=None, **data):
        return catalog_service.update_record(catalog_id="c1", registro_id="r1", data=data, user="u", current_record=current_record)

    def assertRejected(self, call, message):
        with self.assertRaises(HTTPException) as caught:
            call()

        self.assertEqual((caught.exception.status_code, caught.exception.detail), (400, message))
        self.assertEqual(self.client.writes(), [], "una validacion fallida no debe escribir en BigQuery")


class Create(ServiceCase):
    def test_string_60_ok_61_no(self):
        self.create(DESCRIPCION="a" * 120)
        self.assertEqual(len(self.client.writes()), 1)

        self.client.statements.clear()
        self.assertRejected(lambda: self.create(DESCRIPCION="a" * 121), 'El campo "DESCRIPCION" permite un máximo de 120 caracteres.')

    def test_el_nombre_tambien_se_valida_aunque_sea_obligatorio(self):
        self.assertRejected(lambda: catalog_service.create_record("c1", {"NOMBRE": "n" * 121}, user="u"), 'El campo "NOMBRE" permite un máximo de 120 caracteres.')

    def test_int_12_ok_13_no(self):
        for value in (123456789012, -123456789012, 0, -1):
            self.client.statements.clear()
            self.create(EDAD=value)
            self.assertEqual(len(self.client.writes()), 1, value)

        self.client.statements.clear()
        for value in (1234567890123, -1234567890123, "1234567890123"):
            self.assertRejected(lambda v=value: self.create(EDAD=v), 'El campo "EDAD" permite un máximo de 12 dígitos.')

    def test_numeric_12_ok_13_no(self):
        for value in (0, -1, 123.45, -123.45, 1234567890.12, "1234567890.12", decimal.Decimal("-1234567890.12")):
            self.client.statements.clear()
            self.create(SUELDO=value)
            self.assertEqual(len(self.client.writes()), 1, value)

        self.client.statements.clear()
        for value in (12345678901.12, "12345678901.12", 123456789012.34, 1e20, "1e999"):
            self.assertRejected(lambda v=value: self.create(SUELDO=v), 'El campo "SUELDO" permite un máximo de 12 dígitos.')

    def test_nulo_y_vacio_siguen_como_antes(self):
        self.create(DESCRIPCION=None, EDAD=None, SUELDO=None)
        self.assertEqual(len(self.client.writes()), 1)

    def test_la_obligatoriedad_se_comprueba_aparte_y_antes(self):
        with self.assertRaises(HTTPException) as caught:
            catalog_service.create_record("c1", {"DESCRIPCION": "x" * 500}, user="u")

        self.assertEqual(caught.exception.detail, "Campo obligatorio faltante: NOMBRE")

    def test_otros_tipos_no_se_limitan(self):
        self.create(ACTIVO=True, ALTA="2026-01-31", FOTO=None)
        self.assertEqual(len(self.client.writes()), 1)

    def test_la_validacion_ocurre_antes_de_cualquier_escritura_aunque_otro_campo_sea_valido(self):
        self.assertRejected(lambda: self.create(DESCRIPCION="a" * 10, EDAD=10 ** 13), 'El campo "EDAD" permite un máximo de 12 dígitos.')


class Update(ServiceCase):
    def test_no_se_puede_crear_valido_y_editar_a_61_ni_a_13_digitos(self):
        self.create(NOMBRE="Ana")
        self.client.statements.clear()

        self.assertRejected(lambda: self.update(DESCRIPCION="x" * 121), 'El campo "DESCRIPCION" permite un máximo de 120 caracteres.')
        self.assertRejected(lambda: self.update(EDAD=1234567890123), 'El campo "EDAD" permite un máximo de 12 dígitos.')
        self.assertRejected(lambda: self.update(SUELDO=12345678901.12), 'El campo "SUELDO" permite un máximo de 12 dígitos.')

    def test_el_limite_exacto_si_se_puede_guardar(self):
        self.update(DESCRIPCION="x" * 120, EDAD=123456789012, SUELDO=1234567890.12)

        self.assertEqual(len(self.client.writes()), 1)

    def test_un_valor_anterior_al_limite_que_se_reenvia_igual_no_obliga_a_corregirlo(self):
        self.update(current_record=self.current, NOMBRE="Ana Maria", DESCRIPCION="d" * 150)

        self.assertEqual(len(self.client.writes()), 1)

    def test_pero_cambiarlo_a_otro_valor_largo_si_se_rechaza(self):
        self.assertRejected(lambda: self.update(current_record=self.current, DESCRIPCION="e" * 150), 'El campo "DESCRIPCION" permite un máximo de 120 caracteres.')

    def test_sin_el_registro_actual_se_valida_todo_lo_enviado(self):
        self.assertRejected(lambda: self.update(DESCRIPCION="d" * 150), 'El campo "DESCRIPCION" permite un máximo de 120 caracteres.')

    def test_solo_se_validan_los_campos_enviados(self):
        self.update(current_record=self.current, NOMBRE="Otra")                 # DESCRIPCION legacy (150) no se envia: no se toca ni se valida

        self.assertEqual(len(self.client.writes()), 1)
        self.assertNotIn("DESCRIPCION", self.client.writes()[0])


class DirectApi(ServiceCase):
    """curl / peticion directa: el frontend nunca pudo producir ese payload, el backend lo rechaza igual."""

    def setUp(self):
        super().setUp()
        app.dependency_overrides[get_current_user] = lambda: SUPER
        rl.rate_limiter.reset()

        for patcher in (mock.patch.object(audit_service, "event", lambda *a, **k: True),):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def call(self, method, path, body):
        status, _, payload = asyncio.run(arequest(method, path, headers=[("content-type", "application/json")], body=json.dumps(body).encode()))

        return status, json.loads(payload)

    def test_post_rechaza_61_caracteres_y_13_digitos_sin_escribir(self):
        for body, field_name, tail in (({"NOMBRE": "a" * 121}, "NOMBRE", "120 caracteres"), ({"NOMBRE": "Ana", "EDAD": 1234567890123}, "EDAD", "12 dígitos"),
                                       ({"NOMBRE": "Ana", "SUELDO": "12345678901.12"}, "SUELDO", "12 dígitos")):
            status, payload = self.call("POST", "/catalogs/c1/records", body)

            self.assertEqual(status, 400)
            self.assertEqual(payload["detail"], f'El campo "{field_name}" permite un máximo de {tail}.')

        self.assertEqual(self.client.writes(), [])

    def test_post_acepta_los_limites_exactos(self):
        status, _ = self.call("POST", "/catalogs/c1/records", {"NOMBRE": "a" * 120, "EDAD": 123456789012, "SUELDO": 1234567890.12})

        self.assertEqual(status, 200)
        self.assertEqual(len(self.client.writes()), 1)

    def test_put_rechaza_y_no_escribe(self):
        for body, field_name, tail in (({"DESCRIPCION": "a" * 121}, "DESCRIPCION", "120 caracteres"), ({"EDAD": 10 ** 13}, "EDAD", "12 dígitos")):
            status, payload = self.call("PUT", "/catalogs/c1/records/r1", body)

            self.assertEqual(status, 400)
            self.assertEqual(payload["detail"], f'El campo "{field_name}" permite un máximo de {tail}.')

        self.assertEqual(self.client.writes(), [])

    def test_post_y_put_con_texto_o_decimales_en_un_entero_responden_400_y_no_500(self):
        # Hallazgo de la etapa 27 (DEV): un valor no numerico en un campo entero llegaba a BigQuery ("Bad int64 value") y respondia 500.
        cases = (
            ({"NOMBRE": "Ana", "EDAD": "abc"}, 'El campo "EDAD" debe ser un número entero.'),
            ({"NOMBRE": "Ana", "EDAD": "1.5"}, 'El campo "EDAD" debe ser un número entero.'),
            ({"NOMBRE": "Ana", "EDAD": True}, 'El campo "EDAD" debe ser un número entero.'),
            ({"NOMBRE": "Ana", "SUELDO": "doce"}, 'El campo "SUELDO" debe ser un número.'),
        )

        for method, path in (("POST", "/catalogs/c1/records"), ("PUT", "/catalogs/c1/records/r1")):
            for body, detail in cases:
                with self.subTest(method=method, body=body):
                    status, payload = self.call(method, path, body)

                    self.assertEqual(status, 400)
                    self.assertEqual(payload["detail"], detail)

        self.assertEqual(self.client.writes(), [])

    def test_un_entero_escrito_como_texto_sigue_aceptandose(self):
        status, _ = self.call("POST", "/catalogs/c1/records", {"NOMBRE": "Ana", "EDAD": "30", "SUELDO": "1500.50"})

        self.assertEqual(status, 200)
        self.assertEqual(len(self.client.writes()), 1)

    def test_put_no_obliga_a_corregir_el_dato_anterior_que_se_reenvia(self):
        status, _ = self.call("PUT", "/catalogs/c1/records/r1", {"NOMBRE": "Ana B", "DESCRIPCION": "d" * 150})

        self.assertEqual(status, 200)
        self.assertEqual(len(self.client.writes()), 1)

    def test_la_respuesta_no_revela_el_valor_ni_el_esquema(self):
        _, payload = self.call("POST", "/catalogs/c1/records", {"NOMBRE": "SECRETO" + "z" * 130})
        text = json.dumps(payload).lower()

        for word in ("secreto", "zzz", "base-maestra", "dataset", "select", "tabla"):
            self.assertNotIn(word, text)

    def test_la_lectura_de_datos_anteriores_al_limite_sigue_permitida(self):
        # La lectura (GET records, filtros y exportacion) no pasa por validate_field_value: un registro anterior al limite se sigue viendo y exportando.
        for name in ("catalog_export_service.py", "record_filters.py"):
            self.assertNotIn("field_limits", (ROOT / "backend" / "app" / "services" / name).read_text(encoding="utf-8"))
        routes = (ROOT / "backend" / "app" / "routes" / "catalogs.py").read_text(encoding="utf-8")
        self.assertNotIn("field_limits", routes)


class ImportToExistingCatalog(ImportBase):
    def row(self, **cells):
        base = {"ID": "1", "NOMBRE": "Ana", "EDAD": "30", "SUELDO": "1500.50", "ACTIVO": "Si", "ALTA": "2026-01-31"}
        base.update(cells)

        return [base[h] for h in HEADERS]

    def test_string_60_ok_61_no(self):
        r = self.run_import([self.row(NOMBRE="n" * 120), self.row(ID="2", NOMBRE="n" * 121)])

        self.assertEqual((r["registros_insertados"], r["filas_omitidas"]), (1, 1))
        self.assertEqual(r["errores"], ["Fila 3: NOMBRE: máximo 120 caracteres"])

    def test_int_12_ok_13_no(self):
        r = self.run_import([self.row(EDAD="123456789012"), self.row(ID="2", EDAD="1234567890123")])

        self.assertEqual((r["registros_insertados"], r["errores"]), (1, ["Fila 3: EDAD: máximo 12 dígitos"]))

    def test_numeric_12_digitos_ok_13_no(self):
        r = self.run_import([self.row(SUELDO="1234567890.12"), self.row(ID="2", SUELDO="12345678901.12"), self.row(ID="3", SUELDO="-123.45")])

        self.assertEqual(r["registros_insertados"], 2)
        self.assertEqual(r["errores"], ["Fila 3: SUELDO: máximo 12 dígitos"])

    def test_notacion_cientifica_no_evade_el_limite(self):
        r = self.run_import([self.row(SUELDO="1e999"), self.row(ID="2", EDAD="1E+20")])

        self.assertEqual(r["registros_insertados"], 0)
        self.assertEqual(r["errores"], ["Fila 2: SUELDO: máximo 12 dígitos", "Fila 3: EDAD: máximo 12 dígitos"])

    def test_varias_filas_invalidas_se_acumulan_con_fila_campo_y_motivo(self):
        r = self.run_import([
            self.row(NOMBRE="n" * 121),
            self.row(ID="2"),
            self.row(ID="3", EDAD="1234567890123", SUELDO="12345678901.12"),
            self.row(ID="4", NOMBRE="n" * 130),
        ])

        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["filas_omitidas"], 3)
        self.assertEqual(r["errores"], ["Fila 2: NOMBRE: máximo 120 caracteres", "Fila 4: EDAD: máximo 12 dígitos; SUELDO: máximo 12 dígitos",
                                        "Fila 5: NOMBRE: máximo 120 caracteres"])

    def test_la_semantica_existente_se_conserva_las_filas_validas_se_importan_y_las_invalidas_no_se_escriben(self):
        r = self.run_import([self.row(NOMBRE="n" * 121), self.row(ID="2", NOMBRE="Beto")])

        rows = self.inserted_params()

        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "Beto")
        self.assertNotIn("n" * 121, json.dumps(rows, default=str))

    def test_si_todas_son_invalidas_no_hay_ningun_insert(self):
        r = self.run_import([self.row(NOMBRE="n" * 121), self.row(ID="2", EDAD="9" * 13)])

        self.assertEqual(r["registros_insertados"], 0)
        self.assertEqual(self.client.statements("INSERT INTO"), [])

    def test_el_modo_actualizar_aplica_las_mismas_reglas(self):
        existing = [{"registro_id": "r1", "ID": "1"}]

        r = self.run_import([self.row(NOMBRE="n" * 121)], key_fields=["ID"], on_duplicate="update", existing=existing)

        self.assertEqual(r["registros_actualizados"], 0)
        self.assertEqual(r["errores"], ["Fila 2: NOMBRE: máximo 120 caracteres"])
        self.assertEqual(self.client.statements("UPDATE `"), [])

    def test_unicode_se_cuenta_por_caracteres(self):
        r = self.run_import([self.row(NOMBRE="é" * 120), self.row(ID="2", NOMBRE="é" * 121)])

        self.assertEqual((r["registros_insertados"], len(r["errores"])), (1, 1))

    def test_el_mensaje_no_incluye_el_valor(self):
        r = self.run_import([self.row(NOMBRE="SECRETO" + "z" * 130)])

        self.assertNotIn("SECRETO", json.dumps(r))

    def test_la_validacion_estricta_y_la_manual_comparten_la_misma_funcion(self):
        source = (ROOT / "backend" / "app" / "services" / "catalog_import_service.py").read_text(encoding="utf-8")

        self.assertIn("from app.services.field_limits import measure as exceeded_limit", source)
        self.assertEqual(source.count("exceeded_limit("), 4)                    # STRING, INT64, NUMERIC (estricta) e import_from_file


class ImportCreatingACatalog(unittest.TestCase):
    """import_from_file: crea el catalogo desde un archivo; las filas fuera de limite se omiten y se informan."""

    def setUp(self):
        self.client = RecordingClient()
        self.created = []

        for patcher in (
            mock.patch.object(catalog_service, "create_catalog", lambda **kw: {"catalogo_id": "c1"}),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: []),
            mock.patch.object(catalog_service, "create_catalog_field", lambda **kw: self.created.append(kw) or {"status": "ok"}),
            mock.patch.object(catalog_service, "create_physical_table", lambda cid: {"status": "ok"}),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)),
            mock.patch.object(import_mod.bigquery_service, "client", self.client),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_import(self, rows):
        content = make_csv(["NOMBRE", "EDAD", "SUELDO"], rows)

        return import_mod.catalog_import_service.import_from_file(
            organization_id="o1", nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False, campo_nombre_imagen=None,
            filename="d.csv", content=content, user="u", field_types={"NOMBRE": "STRING", "EDAD": "INT64", "SUELDO": "NUMERIC"})

    def test_filas_validas_se_insertan_y_las_invalidas_se_informan(self):
        result = self.run_import([["Ana", "30", "1500.50"], ["n" * 121, "1", "1"], ["Beto", "1234567890123", "1"], ["Cris", "1", "12345678901.12"],
                                  ["é" * 120, "123456789012", "1234567890.12"]])

        self.assertEqual(result["registros_insertados"], 2)
        self.assertEqual(result["filas_omitidas"], 3)
        self.assertEqual(result["errores"], ["Fila 3: NOMBRE: máximo 120 caracteres", "Fila 4: EDAD: máximo 12 dígitos", "Fila 5: SUELDO: máximo 12 dígitos"])
        self.assertEqual(len(self.client.writes()), 1)

    def test_nada_se_trunca(self):
        self.run_import([["n" * 121, "1", "1"]])

        self.assertEqual(self.client.writes(), [])

    def test_sin_filas_fuera_de_limite_todo_sigue_igual(self):
        result = self.run_import([["Ana", "30", "1500.50"], ["Beto", "31", "2000"]])

        self.assertEqual((result["registros_insertados"], result["filas_omitidas"], result["errores"]), (2, 0, []))


class Docs(unittest.TestCase):
    def test_la_documentacion_cubre_la_regla(self):
        text = (ROOT / "docs" / "validacion-campos.md").read_text(encoding="utf-8")

        for needle in ("120 caracteres", "12 dígitos", "INT64", "NUMERIC", "alta", "edición", "importación", "API", "legacy", "no se trunca", "STRING_MAX_LENGTH",
                       "NUMERIC_MAX_DIGITS", "El campo", "notación científica", "ceros"):
            self.assertIn(needle, text)


class NumericValues(unittest.TestCase):
    """Un valor que no es numerico nunca llega a BigQuery: 400 amable en lugar del 500 por "Bad int64 value" (DEV 11/12/2026)."""

    def test_texto_o_decimales_en_un_campo_entero_se_rechazan(self):
        for value in ("abc", "12abc", "", " ", "1,5", "12.5", 12.5, True, "NaN", "Infinity", decimal.Decimal("3.1")):
            with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
                limits.validate_field_value({"nombre_campo": "MONTO", "tipo": "INT64"}, value)

            self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(caught.exception.detail, 'El campo "MONTO" debe ser un número entero.')

    def test_enteros_validos_pasan_con_o_sin_signo_y_como_texto(self):
        for value in (0, 7, -3, "42", " 42 ", "-5", "+8", "12.0", 3.0, decimal.Decimal("4")):
            with self.subTest(value=value):
                limits.validate_field_value({"nombre_campo": "MONTO", "tipo": "INT64"}, value)

    def test_texto_en_un_campo_numerico_o_decimal_se_rechaza_y_los_decimales_validos_pasan(self):
        for kind in ("NUMERIC", "FLOAT64"):
            for value in ("abc", "1,5", "NaN"):
                with self.subTest(kind=kind, value=value), self.assertRaises(HTTPException) as caught:
                    limits.validate_field_value({"nombre_campo": "IMPORTE", "tipo": kind}, value)

                self.assertEqual(caught.exception.detail, 'El campo "IMPORTE" debe ser un número.')

            for value in (12.5, "12.50", 3, "-0.25"):
                with self.subTest(kind=kind, ok=value):
                    limits.validate_field_value({"nombre_campo": "IMPORTE", "tipo": kind}, value)

    def test_nulo_y_otros_tipos_no_se_tocan(self):
        limits.validate_field_value({"nombre_campo": "A", "tipo": "INT64"}, None)
        limits.validate_field_value({"nombre_campo": "B", "tipo": "STRING"}, "abc")
        limits.validate_field_value({"nombre_campo": "C", "tipo": "DATE"}, "no es fecha")             # sus propias validaciones, fuera de esta regla

    def test_el_alta_responde_400_y_no_llama_a_bigquery(self):
        with mock.patch.object(cs_mod, "bigquery_service") as bq:
            with self.assertRaises(HTTPException) as caught:
                limits.validate_field_value({"nombre_campo": "MONTO", "tipo": "INT64"}, "abc")

        self.assertEqual(caught.exception.status_code, 400)
        bq.client.query.assert_not_called()


class NonFiniteImportValues(unittest.TestCase):
    """Importacion: «inf», «Infinity» o «NaN» en campos numericos nunca llegan a BigQuery (antes OverflowError o rechazo de BigQuery = 500)."""

    def test_la_importacion_tolerante_los_deja_vacios(self):
        for text, kind in (("inf", "INT64"), ("Infinity", "INT64"), ("-inf", "INT64"), ("NaN", "INT64"), ("NaN", "NUMERIC"), ("Infinity", "NUMERIC"), ("-Infinity", "NUMERIC")):
            with self.subTest(text=text, kind=kind):
                self.assertEqual(import_mod.cast_value(text, kind)[0], None)

    def test_la_importacion_estricta_los_reporta_como_error_de_fila(self):
        for text, kind in (("inf", "INT64"), ("NaN", "INT64"), ("NaN", "NUMERIC"), ("Infinity", "NUMERIC")):
            with self.subTest(text=text, kind=kind):
                with self.assertRaises(ValueError):
                    import_mod.parse_value_strict(text, kind)

    def test_los_numeros_normales_no_cambian(self):
        self.assertEqual(import_mod.cast_value("30", "INT64")[0], 30)
        self.assertEqual(import_mod.cast_value("2.9", "INT64")[0], 2)                 # comportamiento previo: se trunca
        self.assertEqual(import_mod.cast_value("1500.50", "NUMERIC")[0], decimal.Decimal("1500.50"))
        self.assertEqual(import_mod.parse_value_strict("1500.50", "NUMERIC")[0], decimal.Decimal("1500.50"))


if __name__ == "__main__":
    unittest.main()

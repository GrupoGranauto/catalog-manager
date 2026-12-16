"""CAT-LOOKUP etapa 1: logica PURA de llaves de referencia (contrato v1, normalizacion unica, expresiones SQL, nombres de control, orden de bloqueo). Sin red.

    python -m unittest tests.test_reference_keys -v          (desde backend/, con PYTHONPATH=tests)
"""

import os
import re
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import reference_control as rc
    from app.services import reference_keys as rk
    from app.utils import sql_identifiers as ids

ROOT = Path(__file__).resolve().parents[2]
UUID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
UUID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
UUID_C = "cccccccc-3333-4333-8333-cccccccccccc"

# Bateria de CL-11 (la equivalencia real backend/SQL se mide en DEV con autorizacion separada): (entrada, forma guardada, forma de comparacion | "invalid").
CL11_CASES = [
    ("abc", "abc", "ABC"),
    ("  abc  ", "abc", "ABC"),                         # espacios U+0020 al inicio y final
    ("a b", "a b", "A B"),                             # espacio interior se conserva
    ("Árbol", "Árbol", "ÁRBOL"),
    ("A\u0301rbol", "Árbol", "ÁRBOL"),                 # NFD -> NFC
    ("ñandú", "ñandú", "ÑANDÚ"),
    ("", None, None),                                  # vacio = sin valor
    ("   ", None, None),
    (None, None, None),
    ("a\tb", "invalid", "invalid"),                    # control
    ("a\nb", "invalid", "invalid"),
    ("\tabc", "invalid", "invalid"),                   # TRIM solo quita U+0020: el tabulador queda y se rechaza
    ("a\u200bb", "invalid", "invalid"),                # formato (zero width space)
    ("a\u00a0b", "invalid", "invalid"),                # otro espacio Unicode
    ("a\u2028b", "invalid", "invalid"),                # separador de linea
    ("x" * 256, "x" * 256, "X" * 256),
    ("x" * 257, "invalid", "invalid"),
    (" " + "x" * 256 + " ", "x" * 256, "X" * 256),     # la longitud se mide tras limpiar
]


class Normalization(unittest.TestCase):
    def test_bateria_cl11_backend(self):
        for raw, stored, compared in CL11_CASES:
            with self.subTest(raw=raw):
                if stored == "invalid":
                    with self.assertRaises(ValueError):
                        rk.clean_string_key(raw)
                    with self.assertRaises(ValueError):
                        rk.normalize_key(raw, "STRING")
                else:
                    self.assertEqual(rk.clean_string_key(raw), stored)
                    self.assertEqual(rk.normalize_key(raw, "STRING"), compared)

    def test_mayusculas_y_nfc_hacen_equivalentes_las_formas(self):
        self.assertEqual(rk.normalize_key(" a-01", "STRING"), rk.normalize_key("A-01 ", "STRING"))
        self.assertEqual(rk.normalize_key("e\u0301", "STRING"), rk.normalize_key("\u00e9", "STRING"))

    def test_int64_sin_transformacion(self):
        self.assertEqual(rk.normalize_key(42, "INT64"), 42)
        self.assertIsNone(rk.normalize_key(None, "INT64"))

        for bad in ("42", 4.2, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rk.normalize_key(bad, "INT64")

    def test_tipo_no_soportado(self):
        with self.assertRaises(ValueError):
            rk.normalize_key("x", "DATE")

    def test_expresion_sql_es_la_misma_definicion(self):
        column = ids.quote_column("CODIGO")
        key = rk.sql_comparison_key(column, "STRING")

        self.assertEqual(key, "NULLIF(UPPER(TRIM(NORMALIZE(`CODIGO`, NFC), ' ')), '')")
        self.assertEqual(rk.sql_comparison_key(column, "INT64"), "`CODIGO`")
        self.assertEqual(rk.sql_reservation_key(column, "INT64"), "CAST(`CODIGO` AS STRING)")
        invalid = rk.sql_invalid_predicate(column, "STRING")
        self.assertIn(r"[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Zs}]", invalid)         # mismas categorias que el backend; el espacio U+0020 se quita antes con REPLACE
        self.assertIn("CHAR_LENGTH(TRIM(NORMALIZE(`CODIGO`, NFC), ' ')) > 256", invalid)
        self.assertEqual(rk.sql_invalid_predicate(column, "INT64"), "FALSE")

    def test_categorias_del_backend_coinciden_con_las_del_sql(self):
        # Equivalencia de DEFINICION: el backend rechaza Cc, Cf, Zl, Zp y todo Zs salvo U+0020; el SQL busca exactamente esas clases tras quitar U+0020.
        sql_classes = set(re.findall(r"\\p\{(\w+)\}", rk._SQL_FORBIDDEN))
        self.assertEqual(sql_classes, set(rk._FORBIDDEN_CATEGORIES) | {"Zs"})

        for char in ("\u00a0", "\u2003", "\u3000"):
            self.assertEqual(unicodedata.category(char), "Zs")
            self.assertTrue(rk._forbidden(char))

        self.assertFalse(rk._forbidden(" "))

    def test_ejemplos_acotados_y_sin_controles(self):
        examples = rk.safe_examples(["a\tb", "x" * 200] + [str(n) for n in range(10)])

        self.assertEqual(len(examples), rk.MAX_EXAMPLES)
        self.assertEqual(examples[0], "ab")
        self.assertEqual(len(examples[1]), rk.MAX_EXAMPLE_LENGTH)


class Contract(unittest.TestCase):
    def good(self, **overrides):
        contract = {"v": 1, "catalogo_id": UUID_A, "campo_llave_id": UUID_B, "campo_presentacion_id": UUID_C}
        contract.update(overrides)
        return contract

    def test_contrato_valido_y_canonico(self):
        self.assertEqual(rk.validate_contract(self.good()), self.good())
        text = rk.serialize_contract(self.good())
        self.assertEqual(rk.validate_contract(text), self.good())
        self.assertEqual(text, '{"campo_llave_id":"%s","campo_presentacion_id":"%s","catalogo_id":"%s","v":1}' % (UUID_B, UUID_C, UUID_A))

    def test_rechazos_estrictos(self):
        cases = {
            "clave desconocida": dict(self.good(), extra=1),
            "falta clave": {k: v for k, v in self.good().items() if k != "campo_presentacion_id"},
            "version 2": self.good(v=2),
            "version booleana": self.good(v=True),
            "nombre en vez de id": self.good(campo_llave_id="CODIGO"),
            "uuid sin guiones": self.good(catalogo_id=UUID_A.replace("-", "")),
            "llave = presentacion": self.good(campo_presentacion_id=UUID_B),
            "no es objeto": [1, 2],
            "json roto": "{",
        }

        for label, raw in cases.items():
            with self.subTest(label), self.assertRaises(rk.ReferenceKeyRejection) as caught:
                rk.validate_contract(raw)

            self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_CONTRACT_INVALID)
            self.assertEqual(caught.exception.status_code, 400)


class Request(unittest.TestCase):
    def test_cuerpo_estricto(self):
        self.assertEqual(rk.parse_request({"campo_id": UUID_A}), UUID_A)
        self.assertIsNone(rk.parse_request({"campo_id": None}))

        for body in ({}, {"campo_id": UUID_A, "x": 1}, {"campo": UUID_A}, {"campo_id": 5}, {"campo_id": "a b"}, {"campo_id": "x" * 65}, None, [UUID_A]):
            with self.subTest(body=body), self.assertRaises(rk.ReferenceKeyRejection) as caught:
                rk.parse_request(body)

            self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_KEY_REQUEST_INVALID)

    def test_elegibilidad_del_campo(self):
        string = {"campo_id": "k", "tipo": "STRING", "activo": True}

        self.assertIsNone(rk.field_problem(string, historic=False, fields=[string]))
        self.assertIsNone(rk.field_problem(dict(string, tipo="INT64"), historic=False, fields=[]))
        self.assertEqual(rk.field_problem(None, historic=False, fields=[]), rk.REFERENCE_KEY_FIELD_INVALID)
        self.assertEqual(rk.field_problem(dict(string, activo=False), historic=False, fields=[]), rk.REFERENCE_KEY_FIELD_INVALID)
        self.assertEqual(rk.field_problem(dict(string, calculo={"op": "x"}), historic=False, fields=[]), rk.REFERENCE_KEY_FIELD_INVALID)
        self.assertEqual(rk.field_problem(dict(string, tipo="DATE"), historic=False, fields=[]), rk.REFERENCE_KEY_TYPE_UNSUPPORTED)

        key = dict(string, clave_negocio=True)
        other_key = {"campo_id": "z", "tipo": "STRING", "activo": True, "clave_negocio": True}
        self.assertIsNone(rk.field_problem(key, historic=True, fields=[key]))
        self.assertEqual(rk.field_problem(string, historic=True, fields=[string, other_key]), rk.REFERENCE_KEY_FIELD_INVALID)    # no es la clave de negocio
        self.assertEqual(rk.field_problem(key, historic=True, fields=[key, other_key]), rk.REFERENCE_KEY_FIELD_INVALID)          # clave compuesta: fuera de V1

    def test_codigos_desde_errores_de_bigquery(self):
        self.assertEqual(rk.code_from_error(Exception("Query error: REFERENCE_KEY_NOT_UNIQUE at [12:5]")), rk.REFERENCE_KEY_NOT_UNIQUE)
        self.assertEqual(rk.code_from_error(Exception("REFERENCE_CONTROL_MISSING")), rk.REFERENCE_CONTROL_MISSING)
        self.assertIsNone(rk.code_from_error(Exception("Transaction is aborted due to concurrent update")))

    def test_todo_codigo_tiene_mensaje_y_estado(self):
        codes = [value for name, value in vars(rk).items() if name.isupper() and isinstance(value, str) and (name.startswith("REFERENCE_") or name == "CATALOG_BUSY")]

        for code in codes:
            with self.subTest(code=code):
                self.assertIn(code, rk.MESSAGES)
                self.assertIn(code, rk.STATUS)


class ControlNames(unittest.TestCase):
    def test_nombre_seguro_desde_uuid(self):
        self.assertEqual(ids.reference_control_name("catalog", UUID_A), "ref_ctl_c_aaaaaaaa111141118111aaaaaaaaaaaa")
        self.assertEqual(ids.reference_control_name("organization", UUID_B), "ref_ctl_o_bbbbbbbb222242228222bbbbbbbbbbbb")

    def test_rechaza_todo_lo_que_no_es_uuid_canonico(self):
        for scope, identifier in (("catalog", "Ventas 2026"), ("catalog", "orgA"), ("catalog", "x`; DROP TABLE t; --"), ("catalog", UUID_A.replace("-", "")),
                                  ("catalog", "{" + UUID_A + "}"), ("table", UUID_A), ("catalog", None)):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                ids.reference_control_name(scope, identifier)

    def test_patron_estricto(self):
        for bad in ("ref_ctl_c_ABC", "ref_ctl_x_" + "a" * 32, "ref_ctl_c_" + "a" * 31, "ref_ctl_c_" + "a" * 33, "ref_ctl_c_" + "a" * 32 + "`", "catalogos"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ids.validate_reference_control_name(bad)

    def test_control_for_responde_422_estable(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rc.control_for(rc.SCOPE_CATALOG, "no-uuid")

        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.detail["code"], rk.REFERENCE_CONTROL_NAME_INVALID)

    def test_ddl_de_creacion_idempotente_de_una_fila_y_protegido(self):
        statement = rc.create_statement(rc.control_for(rc.SCOPE_CATALOG, UUID_A))

        self.assertTrue(statement.startswith("CREATE TABLE IF NOT EXISTS `base-maestra-gn.catalog_manager.ref_ctl_c_aaaaaaaa111141118111aaaaaaaaaaaa`"))
        self.assertIn("AS SELECT 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa' AS scope_id, 0 AS version, CURRENT_TIMESTAMP() AS updated_at", statement)
        self.assertIn("('purpose', 'cat-lookup-control')", statement)
        self.assertIn("No eliminar: control de integridad de Catalog Manager", statement)
        self.assertNotIn("expiration", statement.lower())

    def test_ubicacion_solo_en_el_dataset_de_metadata(self):
        with mock.patch.object(rc.settings, "catalog_manager_dataset", "catalog_manager_dev"):
            self.assertEqual(rc.table_path(rc.control_for(rc.SCOPE_ORGANIZATION, UUID_B)), "base-maestra-gn.catalog_manager_dev.ref_ctl_o_bbbbbbbb222242228222bbbbbbbbbbbb")


class LockOrder(unittest.TestCase):
    def test_organizacion_primero_y_catalogos_ascendentes_sin_repetir(self):
        organization = rc.control_for(rc.SCOPE_ORGANIZATION, UUID_C)
        catalogs = [rc.control_for(rc.SCOPE_CATALOG, cid) for cid in (UUID_B, UUID_A, UUID_B)]
        ordered = rc.ordered(organization, catalogs)

        self.assertEqual([c.identifier for c in ordered], [UUID_C, UUID_A, UUID_B])

        # El orden de entrada no cambia el resultado (CL-12: sin bloqueo mutuo por orden).
        self.assertEqual(rc.ordered(organization, list(reversed(catalogs))), ordered)

    def test_cada_paso_exige_una_fila(self):
        steps = rc.lock_steps(rc.control_for(rc.SCOPE_ORGANIZATION, UUID_C), [rc.control_for(rc.SCOPE_CATALOG, UUID_A)])

        self.assertEqual(steps.count("@@row_count != 1"), 2)
        self.assertEqual(steps.count(rk.REFERENCE_CONTROL_MISSING), 2)
        self.assertLess(steps.index("ref_ctl_o_"), steps.index("ref_ctl_c_"))
        self.assertNotIn("DELETE", steps.upper())
        self.assertNotIn("INSERT", steps.upper())

    def test_ambitos_incorrectos(self):
        with self.assertRaises(ValueError):
            rc.ordered(rc.control_for(rc.SCOPE_CATALOG, UUID_A), [])


class DropProtection(unittest.TestCase):
    def test_solo_el_control_de_un_catalogo_se_puede_eliminar(self):
        self.assertEqual(rc.drop_statement(rc.control_for(rc.SCOPE_CATALOG, UUID_A)), "DROP TABLE IF EXISTS `base-maestra-gn.catalog_manager.ref_ctl_c_aaaaaaaa111141118111aaaaaaaaaaaa`")

        with self.assertRaises(ValueError):
            rc.drop_statement(rc.control_for(rc.SCOPE_ORGANIZATION, UUID_A))

    def test_ningun_otro_flujo_compone_el_drop_de_controles(self):
        # El unico lugar que compone el DROP es reference_control.drop_statement y solo lo llama delete_catalog_controls (plan de eliminacion definitiva).
        sources = list((ROOT / "backend" / "app").rglob("*.py")) + list((ROOT / "scripts").glob("*.py"))
        composers, callers = [], []

        for path in sources:
            text = path.read_text(encoding="utf-8")

            if re.search(r"DROP\s+(TABLE|SCHEMA)[^\n]*(ref_ctl|table_path)", text, re.IGNORECASE):
                composers.append(path.name)

            if "drop_statement(" in text:
                callers.append(path.name)

        self.assertEqual(composers, ["reference_control.py"])
        self.assertEqual(sorted(set(callers)), ["reference_control.py", "reference_key_service.py"])

        service = (ROOT / "backend" / "app" / "services" / "reference_key_service.py").read_text(encoding="utf-8")
        self.assertEqual(service.count("drop_statement("), 1)
        self.assertLess(service.index("def delete_catalog_controls"), service.index("drop_statement("))

    def test_la_migracion_no_crea_ni_borra_controles(self):
        text = (ROOT / "scripts" / "migrate_reference_key_schema.py").read_text(encoding="utf-8")

        self.assertNotIn("ref_ctl_", text.replace("`ref_ctl_*`", ""))
        self.assertNotRegex(text.upper(), r"\bDROP\b|\bDELETE FROM\b|\bUPDATE `")


if __name__ == "__main__":
    unittest.main()

"""Matriz de pruebas de la importacion de registros a un catalogo existente.

No toca BigQuery: se sustituye el cliente por uno falso que registra las
consultas (INSERT / UPDATE) y devuelve los registros "existentes" que cada
prueba indique. Ejecutar desde `backend/`:

    python -m unittest discover -s tests -v
"""

import csv
import datetime
import decimal
import io
import os
import unittest
from unittest import mock

# Configuracion minima para poder importar la app sin un .env real.
os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

# bigquery_service crea un cliente al importarse: aqui se evita tocar la red.
with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from openpyxl import Workbook

    from app.services import catalog_import_service as mod
    from app.services.catalog_import_service import (
        cell_to_text,
        catalog_import_service,
        parse_file,
        parse_exact_int,
        parse_value_strict,
    )


class FakeJob:
    def __init__(self, rows):
        self._rows = rows
        self.num_dml_affected_rows = 0

    def result(self):
        return self._rows


class FakeClient:
    def get_table(self, ref, *args, **kwargs):
        # CAT-LOOKUP etapa 2: cada escritura comprueba si la metadata de llaves esta migrada; este doble representa metadata SIN migrar.
        from google.api_core.exceptions import NotFound

        raise NotFound(ref)

    def __init__(self, existing=None):
        self.existing = existing or []
        self.calls = []

    def query(self, sql, job_config=None):
        params = {}

        if job_config is not None:
            try:
                # A-09: la busqueda de duplicados envia parametros de ARREGLO (.values).
                params = {
                    p.name: p.values if hasattr(p, "values") else p.value
                    for p in job_config.query_parameters
                }
            except ValueError:
                # Leer los parametros ya tipados reconvierte DATETIME con un
                # formato estricto que el servicio real no aplica; en ese caso
                # se toman los valores tal como se enviarian (texto).
                params = {
                    p["name"]: (
                        [v["value"] for v in p["parameterValue"]["arrayValues"]]
                        if "arrayValues" in p["parameterValue"]
                        else p["parameterValue"]["value"]
                    )
                    for p in job_config.to_api_repr()["query"]["queryParameters"]
                }

        self.calls.append((sql, params))

        if sql.strip().startswith("SELECT registro_id"):
            return FakeJob(self.existing)

        return FakeJob([])

    def statements(self, kind):
        return [c for c in self.calls if kind in c[0]]


def field(name, tipo="STRING", obligatorio=False, etiqueta=None):
    return {
        "campo_id": name,
        "nombre_campo": name,
        "etiqueta": etiqueta or name,
        "tipo": tipo,
        "obligatorio": obligatorio,
        "orden": 1,
        "activo": True,
    }


FIELDS = [
    field("ID", "STRING", True),
    field("NOMBRE", "STRING", True, "Nombre completo"),
    field("EDAD", "INT64"),
    field("SUELDO", "NUMERIC"),
    field("ACTIVO", "BOOL"),
    field("ALTA", "DATE"),
    field("FOTO", "IMAGEN"),
    field("FOTO_NOMBRE", "STRING"),
]

HEADERS = ["ID", "NOMBRE", "EDAD", "SUELDO", "ACTIVO", "ALTA"]


def make_csv(headers, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)

    return ("﻿" + buffer.getvalue()).encode("utf-8")


class ImportBase(unittest.TestCase):
    def setUp(self):
        self.catalog = {
            "proyecto_bigquery": "p",
            "dataset_bigquery": "d",
            "tabla_bigquery": "t",
            "campo_nombre_imagen": "FOTO_NOMBRE",
        }
        self.fields = list(FIELDS)
        self.client = FakeClient()

        cs = mod.catalog_service
        patches = [
            mock.patch.object(cs, "get_catalog", lambda cid: self.catalog),
            mock.patch.object(cs, "table_exists", lambda cid: True),
            mock.patch.object(cs, "assert_physical_columns", lambda *a, **k: None),     # el preflight de columnas se prueba en test_image_integrity
            mock.patch.object(cs, "get_catalog_fields", lambda cid: self.fields),
            mock.patch.object(mod.bigquery_service, "client", self.client),
        ]

        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_import(
        self,
        rows,
        headers=None,
        key_fields=None,
        on_duplicate="skip",
        existing=None,
        filename="datos.csv",
        content=None,
    ):
        if existing is not None:
            self.client.existing = existing

        if content is None:
            content = make_csv(headers or HEADERS, rows)

        return catalog_import_service.import_records_into_catalog(
            catalog_id="c1",
            filename=filename,
            content=content,
            user="tester@test.mx",
            key_fields=key_fields,
            on_duplicate=on_duplicate,
        )

    def inserted_params(self):
        """Parametros rN_fI de todos los INSERT, agrupados por fila."""
        rows = {}

        for sql, params in self.client.statements("INSERT INTO"):
            for name, value in params.items():
                if name.startswith("r") and "_f" in name:
                    r, f = name[1:].split("_f")
                    rows.setdefault(int(r), {})[int(f)] = value

        return rows

    def assertRejected(self, expected_text, **kwargs):
        with self.assertRaises(HTTPException) as ctx:
            self.run_import(**kwargs)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn(expected_text, ctx.exception.detail)
        self.assertEqual(self.client.calls, [], "no debe tocar BigQuery")


class HeaderRules(ImportBase):
    def test_cabeceras_exactas_importan(self):
        r = self.run_import([["1", "Ana", "30", "1500.50", "Si", "2026-01-31"]])
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["filas_omitidas"], 0)

    def test_acepta_la_etiqueta_en_lugar_del_nombre(self):
        headers = ["id", "Nombre completo", "edad", "sueldo", "activo", "alta"]
        r = self.run_import([["1", "Ana", "", "", "", ""]], headers=headers)
        self.assertEqual(r["registros_insertados"], 1)

    def test_normaliza_mayusculas_espacios_y_simbolos(self):
        headers = [" ID ", "Nombre-Completo", "Edad", "SUELDO", "Activo", "Alta"]
        r = self.run_import([["1", "Ana", "", "", "", ""]], headers=headers)
        self.assertEqual(r["registros_insertados"], 1)

    def test_columnas_desordenadas_se_rechazan(self):
        self.assertRejected(
            "Columna 1: se esperaba 'ID'",
            headers=["NOMBRE", "ID", "EDAD", "SUELDO", "ACTIVO", "ALTA"],
            rows=[["Ana", "1", "", "", "", ""]],
        )

    def test_falta_una_columna_obligatoria_de_en_medio(self):
        self.assertRejected(
            "Columna 2: se esperaba 'NOMBRE'",
            headers=["ID", "EDAD", "SUELDO", "ACTIVO", "ALTA"],
            rows=[["1", "", "", "", ""]],
        )

    def test_faltan_columnas_al_final(self):
        self.assertRejected(
            "faltan columnas",
            headers=["ID", "NOMBRE", "EDAD"],
            rows=[["1", "Ana", "3"]],
        )

    def test_columnas_de_mas_se_rechazan(self):
        self.assertRejected(
            "columnas de mas",
            headers=HEADERS + ["EXTRA"],
            rows=[["1", "Ana", "", "", "", "", "x"]],
        )

    def test_los_campos_de_imagen_pueden_venir_o_no(self):
        headers = HEADERS + ["FOTO", "FOTO_NOMBRE"]
        r = self.run_import(
            [["1", "Ana", "", "", "", "", "a.png", "ana"]], headers=headers
        )
        self.assertEqual(r["registros_insertados"], 1)

    def test_el_mensaje_lista_las_columnas_esperadas_sin_las_de_imagen(self):
        with self.assertRaises(HTTPException) as ctx:
            self.run_import([["x"]], headers=["MAL"])

        self.assertIn("Columnas esperadas: ID, NOMBRE, EDAD", ctx.exception.detail)
        self.assertNotIn("FOTO", ctx.exception.detail)

    def test_tabla_fisica_inexistente(self):
        with mock.patch.object(mod.catalog_service, "table_exists", lambda c: False):
            with self.assertRaises(HTTPException) as ctx:
                self.run_import([["1", "Ana", "", "", "", ""]])

        self.assertIn("tabla fisica", ctx.exception.detail)

    def test_formato_no_soportado_y_archivo_vacio(self):
        with self.assertRaises(HTTPException):
            self.run_import([], filename="datos.txt", content=b"x")

        with self.assertRaises(HTTPException):
            self.run_import([], filename="datos.csv", content=b"")


class ValueRules(ImportBase):
    def test_obligatorio_vacio_omite_solo_esa_fila(self):
        r = self.run_import(
            [["1", "", "", "", "", ""], ["2", "Beto", "", "", "", ""]]
        )
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["filas_omitidas"], 1)
        self.assertIn("Fila 2", r["errores"][0])
        self.assertIn("NOMBRE: es obligatorio", r["errores"][0])

    def test_tipos_invalidos_se_reportan_por_fila_y_columna(self):
        r = self.run_import(
            [
                ["1", "Ana", "1.5", "", "", ""],       # entero con decimales
                ["2", "Beto", "abc", "", "", ""],      # no numerico
                ["3", "Cris", "", "x", "", ""],        # numeric invalido
                ["4", "Dani", "", "", "quizas", ""],   # bool invalido
                ["5", "Eli", "", "", "", "31/01/2026"],  # fecha en otro formato
                ["6", "Fer", "7", "10.25", "no", "2026-02-01"],  # valida
            ]
        )
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["filas_omitidas"], 5)
        joined = " ".join(r["errores"])
        for expected in ("EDAD", "SUELDO", "ACTIVO", "ALTA"):
            self.assertIn(expected, joined)

    def test_valores_convertidos_correctamente(self):
        self.run_import([["1", "Ana", "30", "1500.50", "Sí", "2026-01-31"]])
        row = self.inserted_params()[0]
        self.assertEqual(row[2], 30)
        self.assertEqual(row[3], decimal.Decimal("1500.50"))
        self.assertIs(row[4], True)
        self.assertEqual(str(row[5]), "2026-01-31")

    def test_bool_acepta_variantes(self):
        for text, expected in [("TRUE", True), ("1", True), ("si", True),
                               ("Sí", True), ("yes", True), ("false", False),
                               ("0", False), ("No", False)]:
            self.assertIs(parse_value_strict(text, "BOOL")[0], expected, text)

    def test_filas_totalmente_vacias_se_ignoran(self):
        r = self.run_import(
            [["1", "Ana", "", "", "", ""], ["", "", "", "", "", ""],
             [" ", "", "", "", "", ""]]
        )
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["filas_omitidas"], 0)

    def test_los_campos_de_imagen_omitidos_quedan_en_null_sin_exigirse(self):
        self.fields = [f if f["nombre_campo"] != "FOTO_NOMBRE"
                       else field("FOTO_NOMBRE", "STRING", True) for f in self.fields]
        r = self.run_import([["1", "Ana", "", "", "", ""]])
        self.assertEqual(r["registros_insertados"], 1)
        row = self.inserted_params()[0]
        self.assertIsNone(row[6])
        self.assertIsNone(row[7])

    def test_texto_que_parece_formula_se_guarda_como_texto(self):
        self.run_import([["=1+1", "+cmd", "", "", "", ""]])
        row = self.inserted_params()[0]
        self.assertEqual(row[0], "=1+1")
        self.assertEqual(row[1], "+cmd")

    def test_inserta_por_lotes_de_200(self):
        rows = [[str(i), f"N{i}", "", "", "", ""] for i in range(450)]
        r = self.run_import(rows)
        self.assertEqual(r["registros_insertados"], 450)
        self.assertEqual(len(self.client.statements("INSERT INTO")), 3)

    def test_xlsx_numeros_fechas_y_ceros_a_la_izquierda(self):
        wb = Workbook()
        ws = wb.active
        ws.append(HEADERS)
        ws.append(["00123", "Ana", 30.0, 1500.5, True, datetime.date(2026, 1, 31)])
        buffer = io.BytesIO()
        wb.save(buffer)

        r = self.run_import(
            None, filename="datos.xlsx", content=buffer.getvalue()
        )
        self.assertEqual(r["registros_insertados"], 1)
        row = self.inserted_params()[0]
        self.assertEqual(row[0], "00123")
        self.assertEqual(row[2], 30)
        self.assertIs(row[4], True)
        self.assertEqual(str(row[5]), "2026-01-31")


class DuplicateRules(ImportBase):
    EXISTING = [{"registro_id": "rid-1", "ID": "100"}]

    def test_sin_clave_agrega_todo_aunque_haya_repetidos(self):
        r = self.run_import(
            [["1", "Ana", "", "", "", ""], ["1", "Ana", "", "", "", ""]]
        )
        self.assertEqual(r["registros_insertados"], 2)
        self.assertEqual(r["duplicados_omitidos"], 0)

    def test_omitir_reporta_el_que_ya_existe_y_el_repetido_en_el_archivo(self):
        r = self.run_import(
            [["100", "Ya existe", "", "", "", ""],
             ["200", "Nuevo", "", "", "", ""],
             ["200", "Nuevo repetido", "", "", "", ""]],
            key_fields=["ID"], existing=self.EXISTING,
        )
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(r["registros_actualizados"], 0)
        self.assertEqual(r["duplicados_omitidos"], 2)
        self.assertIn("ya existe", r["duplicados"][0])
        self.assertIn("repetida dentro del archivo", r["duplicados"][1])
        self.assertEqual(self.client.statements("UPDATE `"), [])

    def test_la_clave_ignora_mayusculas_y_espacios(self):
        existing = [{"registro_id": "rid-9", "ID": "ABC-1"}]
        r = self.run_import(
            [["  abc-1 ", "X", "", "", "", ""]],
            key_fields=["ID"], existing=existing,
        )
        self.assertEqual(r["registros_insertados"], 0)
        self.assertEqual(r["duplicados_omitidos"], 1)

    def test_clave_vacia_es_error_y_no_inserta(self):
        r = self.run_import(
            [["1", "Ana", "", "", "", ""]], key_fields=["EDAD"], existing=[],
        )
        self.assertEqual(r["registros_insertados"], 0)
        self.assertEqual(r["filas_omitidas"], 1)
        self.assertIn("campo clave esta vacio", r["errores"][0])

    def test_clave_de_varios_campos_exige_que_coincidan_todos(self):
        existing = [{"registro_id": "r1", "ID": "1", "NOMBRE": "Ana"}]
        r = self.run_import(
            [["1", "Ana", "", "", "", ""],      # ambos coinciden -> duplicado
             ["1", "Beto", "", "", "", ""],     # solo ID -> nuevo
             ["2", "Ana", "", "", "", ""]],     # solo NOMBRE -> nuevo
            key_fields=["ID", "NOMBRE"], existing=existing,
        )
        self.assertEqual(r["registros_insertados"], 2)
        self.assertEqual(r["duplicados_omitidos"], 1)

    def test_clave_inexistente_en_el_catalogo(self):
        self.assertRejected(
            "no existe en el catalogo",
            rows=[["1", "Ana", "", "", "", ""]], key_fields=["NOPE"],
        )

    def test_clave_que_no_viene_en_el_archivo(self):
        self.assertRejected(
            "debe venir en el archivo",
            rows=[["1", "Ana", "", "", "", ""]], key_fields=["FOTO"],
        )

    def test_actualizar_solo_toca_celdas_con_valor(self):
        r = self.run_import(
            [["100", "Nombre nuevo", "", "", "", ""]],
            key_fields=["ID"], on_duplicate="update", existing=self.EXISTING,
        )
        self.assertEqual(r["registros_actualizados"], 1)
        self.assertEqual(r["registros_insertados"], 0)

        sql, params = self.client.statements("UPDATE `")[0]
        self.assertIn("`NOMBRE` = @u0_f1", sql)
        self.assertNotIn("`EDAD` =", sql, "una celda vacia no debe borrar datos")
        self.assertNotIn("FOTO", sql, "las imagenes omitidas no se tocan")
        self.assertIn("WHERE registro_id = @u0_id", sql)
        self.assertEqual(params["u0_id"], "rid-1")
        self.assertEqual(params["user"], "tester@test.mx")

    def test_actualizar_mezcla_nuevos_y_existentes(self):
        r = self.run_import(
            [["100", "Cambia", "", "", "", ""], ["300", "Nuevo", "", "", "", ""]],
            key_fields=["ID"], on_duplicate="update", existing=self.EXISTING,
        )
        self.assertEqual(r["registros_actualizados"], 1)
        self.assertEqual(r["registros_insertados"], 1)

    def test_actualizar_agrupa_en_scripts_de_50(self):
        existing = [{"registro_id": f"r{i}", "ID": str(i)} for i in range(120)]
        rows = [[str(i), f"N{i}", "", "", "", ""] for i in range(120)]
        r = self.run_import(
            rows, key_fields=["ID"], on_duplicate="update", existing=existing
        )
        self.assertEqual(r["registros_actualizados"], 120)
        self.assertEqual(len(self.client.statements("UPDATE `")), 3)

    def test_actualizar_con_clave_repetida_en_el_archivo(self):
        r = self.run_import(
            [["100", "Primera", "", "", "", ""], ["100", "Segunda", "", "", "", ""]],
            key_fields=["ID"], on_duplicate="update", existing=self.EXISTING,
        )
        self.assertEqual(r["registros_actualizados"], 1)
        self.assertEqual(r["duplicados_omitidos"], 1)

    def test_on_duplicate_invalido(self):
        with self.assertRaises(HTTPException):
            self.run_import([["1", "Ana", "", "", "", ""]], on_duplicate="borrar")

    def test_registros_existentes_con_clave_nula_se_ignoran(self):
        r = self.run_import(
            [["1", "Ana", "", "", "", ""]], key_fields=["ID"],
            existing=[{"registro_id": "r", "ID": None}],
        )
        self.assertEqual(r["registros_insertados"], 1)

    def test_la_consulta_de_claves_existentes_usa_la_tabla_del_catalogo(self):
        self.run_import(
            [["1", "Ana", "", "", "", ""]], key_fields=["ID"], existing=[]
        )
        sql, _ = self.client.calls[0]
        self.assertIn("SELECT registro_id, `ID` FROM `p.d.t`", sql)


class PrecisionRules(ImportBase):
    """Precision de enteros, hora de Excel y comparacion numerica de claves."""

    def test_entero_grande_no_pierde_precision(self):
        # 9007199254740993 = 2**53 + 1 no cabe exacto en un float: el parseo exacto no pasa por float (parse_exact_int no aplica limites).
        self.assertEqual(parse_exact_int("9007199254740993"), 9007199254740993)
        # Con el limite de 12 digitos, el valor mas grande permitido es exacto incluso como float, y el de 13 digitos se rechaza (no se trunca).
        self.assertEqual(parse_value_strict("999999999999", "INT64")[0], 999999999999)
        with self.assertRaises(ValueError) as caught:
            parse_value_strict("1000000000000", "INT64")
        self.assertEqual(str(caught.exception), "máximo 12 dígitos")
        with self.assertRaises(ValueError) as caught:
            parse_value_strict("9007199254740993", "INT64")
        self.assertEqual(str(caught.exception), "máximo 12 dígitos")

    def test_fecha_y_hora_de_excel_conserva_la_hora(self):
        text = cell_to_text(datetime.datetime(2026, 1, 31, 14, 30, 5))
        self.assertEqual(text, "2026-01-31 14:30:05")

    def test_clave_numeric_se_compara_por_valor_no_por_texto(self):
        self.fields = [field("PRECIO", "NUMERIC", True)] + [
            f for f in FIELDS if f["nombre_campo"] != "ID"
        ]
        existing = [{"registro_id": "r1", "PRECIO": decimal.Decimal("1.5")}]
        r = self.run_import(
            [["1.50", "Ana", "", "", "", ""]],
            headers=["PRECIO", "NOMBRE", "EDAD", "SUELDO", "ACTIVO", "ALTA"],
            key_fields=["PRECIO"], existing=existing,
        )
        self.assertEqual(r["duplicados_omitidos"], 1)


    def test_enteros_en_distintas_notaciones(self):
        for text, expected in [("123", 123), ("-5", -5), ("123.0", 123),
                               ("1e3", 1000), ("  42 ".strip(), 42)]:
            self.assertEqual(parse_value_strict(text, "INT64")[0], expected, text)

        for bad in ("1.5", "abc", "", "1e-1", "NaN"):
            with self.assertRaises(ValueError, msg=bad):
                parse_value_strict(bad, "INT64")

    def test_celda_de_excel_a_medianoche_sigue_siendo_solo_el_dia(self):
        self.assertEqual(cell_to_text(datetime.datetime(2026, 1, 31)), "2026-01-31")
        self.assertEqual(cell_to_text(datetime.date(2026, 1, 31)), "2026-01-31")

    def test_datetime_conserva_la_hora_al_importar(self):
        self.fields = [field("ID", "STRING", True), field("CUANDO", "DATETIME")]
        self.run_import(
            [["1", "2026-01-31 14:30:05"]], headers=["ID", "CUANDO"]
        )
        self.assertEqual(
            str(self.inserted_params()[0][1]), "2026-01-31 14:30:05"
        )

    def test_date_con_hora_conserva_solo_el_dia(self):
        value, bq_type = parse_value_strict("2026-01-31 14:30:05", "DATE")
        self.assertEqual((value, bq_type), ("2026-01-31", "DATE"))
        value, _ = parse_value_strict("2026-01-31T08:00:00", "DATE")
        self.assertEqual(value, "2026-01-31")

        with self.assertRaises(ValueError):
            parse_value_strict("31/01/2026", "DATE")

    def test_xlsx_con_fecha_y_hora_llega_completa_a_datetime(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["ID", "CUANDO"])
        ws.append(["1", datetime.datetime(2026, 1, 31, 14, 30, 5)])
        buffer = io.BytesIO()
        wb.save(buffer)

        self.fields = [field("ID", "STRING", True), field("CUANDO", "DATETIME")]
        r = self.run_import(None, filename="d.xlsx", content=buffer.getvalue())
        self.assertEqual(r["registros_insertados"], 1)
        self.assertEqual(
            str(self.inserted_params()[0][1]), "2026-01-31 14:30:05"
        )

    def test_clave_entera_se_compara_por_valor(self):
        self.fields = [field("FOLIO", "INT64", True), field("NOMBRE", "STRING", True)]
        existing = [{"registro_id": "r1", "FOLIO": 7}]
        r = self.run_import(
            [["007", "Ana"], ["8", "Beto"]],
            headers=["FOLIO", "NOMBRE"], key_fields=["FOLIO"], existing=existing,
        )
        self.assertEqual(r["duplicados_omitidos"], 1)
        self.assertEqual(r["registros_insertados"], 1)

    def test_creacion_de_catalogo_tambien_conserva_enteros_grandes(self):
        value, _ = mod.cast_value("9007199254740993", "INT64")
        self.assertEqual(value, 9007199254740993)
        self.assertEqual(mod.cast_value("42.0", "INT64")[0], 42)
        self.assertEqual(mod.cast_value("abc", "INT64")[0], None)


if __name__ == "__main__":
    unittest.main()

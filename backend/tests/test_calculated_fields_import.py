"""Campos calculados, fase 4: importacion, plantilla y exportacion. Un campo calculado NO es de entrada: la plantilla no lo trae, el archivo se compara solo contra los
campos normales y un archivo con una columna calculada (o un calculado como clave de duplicados) se rechaza con 400 `calculated_field_not_importable`. BigQuery simulado.

    python -m unittest discover -s tests -p "test_calculated_fields_import.py" -v
"""

import asyncio
import csv
import io
import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from openpyxl import load_workbook

    from app.routes import catalogs as routes
    from app.services import catalog_import_service as mod
    from app.services import tabular_file_service as tabular
    from app.services.audit_service import AuditAction, Outcome
    from app.services.catalog_export_service import catalog_export_service
    from app.services.catalog_import_service import catalog_import_service
    from app.services.catalog_service import CalculatedFieldNotImportable, catalog_service

AGE = {"v": 1, "op": "AGE", "args": [{"field": "FECHA_NACIMIENTO"}], "timezone": "America/Hermosillo"}
TOTAL = {"v": 1, "op": "MULTIPLY", "args": [{"field": "PRECIO"}, {"field": "CANTIDAD"}]}


def field(name, tipo="STRING", obligatorio=False, etiqueta=None, calculo=None, orden=1):
    return {
        "campo_id": name, "nombre_campo": name, "etiqueta": etiqueta or name.title(), "tipo": tipo, "obligatorio": obligatorio, "orden": orden,
        "activo": True, "calculo": calculo, "calculado": isinstance(calculo, dict),
    }


FIELDS = [
    field("ID", "STRING", True, "Identificador"),
    field("NOMBRE", "STRING"),
    field("FECHA_NACIMIENTO", "DATE"),
    field("EDAD", "INT64", calculo=AGE, etiqueta="Edad"),
    field("PRECIO", "NUMERIC"),
    field("CANTIDAD", "INT64"),
    field("TOTAL", "NUMERIC", calculo=TOTAL, etiqueta="Total"),
    field("FOTO", "IMAGEN"),
    field("FOTO_NOMBRE", "STRING"),
]
NORMAL_HEADERS = ["ID", "NOMBRE", "FECHA_NACIMIENTO", "PRECIO", "CANTIDAD"]
ROW = ["1", "Ana", "1995-12-31", "10.5", "3"]


def make_csv(headers, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)

    return ("﻿" + buffer.getvalue()).encode("utf-8")


class FakeJob:
    num_dml_affected_rows = 0

    def __init__(self, rows=None):
        self.rows = rows or []

    def result(self):
        return self.rows


class FakeClient:
    def get_table(self, ref, *args, **kwargs):
        # CAT-LOOKUP etapa 2: cada escritura comprueba si la metadata de llaves esta migrada; este doble representa metadata SIN migrar.
        from google.api_core.exceptions import NotFound

        raise NotFound(ref)

    def __init__(self):
        self.calls = []

    def query(self, sql, job_config=None):
        self.calls.append(sql)

        return FakeJob()


class Base(unittest.TestCase):
    def setUp(self):
        self.catalog = {"proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "campo_nombre_imagen": "FOTO_NOMBRE", "catalogo_id": "c1"}
        self.fields = [dict(f) for f in FIELDS]
        self.client = FakeClient()

        for patcher in (
            mock.patch.object(catalog_service, "get_catalog", lambda cid: self.catalog),
            mock.patch.object(catalog_service, "table_exists", lambda cid: True),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),     # el preflight de columnas se prueba en test_image_integrity
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: self.fields),
            mock.patch.object(mod.bigquery_service, "client", self.client),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_import(self, headers=None, rows=None, key_fields=None, content=None, filename="d.csv"):
        content = content if content is not None else make_csv(headers or NORMAL_HEADERS, rows if rows is not None else [ROW])

        return catalog_import_service.import_records_into_catalog("c1", filename, content, "t@test.mx", key_fields=key_fields)

    def assertNotImportable(self, call, *needles):
        with self.assertRaises(CalculatedFieldNotImportable) as caught:
            call()

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.code, "calculated_field_not_importable")

        for needle in needles:
            self.assertIn(needle, caught.exception.detail)

        self.assertEqual(self.client.calls, [], "no debe tocar BigQuery")

        return caught.exception


class CalculatedColumns(Base):
    def test_un_archivo_solo_con_campos_normales_se_importa(self):
        result = self.run_import()

        self.assertEqual(result["registros_insertados"], 1)
        self.assertEqual(result["filas_omitidas"], 0)

    def test_el_insert_solo_escribe_columnas_normales(self):
        self.run_import()
        insert = next(sql for sql in self.client.calls if "INSERT INTO" in sql)

        for name in ("ID", "NOMBRE", "FECHA_NACIMIENTO", "PRECIO", "CANTIDAD"):
            self.assertIn(f"`{name}`", insert)

        self.assertNotIn("`EDAD`", insert)
        self.assertNotIn("`TOTAL`", insert)
        self.assertIn("`registro_id`", insert)

    def test_calculado_extra_al_final_es_400(self):
        error = self.assertNotImportable(lambda: self.run_import(NORMAL_HEADERS + ["EDAD"], [ROW + ["30"]]), "EDAD")

        self.assertIn("plantilla de importacion", error.detail)
        self.assertIn("no deben incluirse", error.detail)
        self.assertIn("se generan automaticamente", error.detail)

    def test_calculado_en_su_posicion_logica_es_400(self):
        headers = ["ID", "NOMBRE", "FECHA_NACIMIENTO", "EDAD", "PRECIO", "CANTIDAD"]

        self.assertNotImportable(lambda: self.run_import(headers, [["1", "Ana", "1995-12-31", "30", "10.5", "3"]]), "EDAD")

    def test_calculado_al_final_del_catalogo_es_400(self):
        self.assertNotImportable(lambda: self.run_import(NORMAL_HEADERS + ["TOTAL"], [ROW + ["31.5"]]), "TOTAL")

    def test_varios_calculados_se_listan_todos_una_vez(self):
        error = self.assertNotImportable(lambda: self.run_import(NORMAL_HEADERS + ["EDAD", "TOTAL", "EDAD"], [ROW + ["30", "31.5", "30"]]), "EDAD", "TOTAL")

        self.assertEqual(error.detail.count("EDAD"), 1)

    def test_la_etiqueta_de_un_calculado_tambien_se_reconoce(self):
        self.assertNotImportable(lambda: self.run_import(NORMAL_HEADERS + ["Edad"], [ROW + ["30"]]), "EDAD")

    def test_no_distingue_mayusculas(self):
        self.assertNotImportable(lambda: self.run_import(NORMAL_HEADERS + ["edad"], [ROW + ["30"]]), "EDAD")

    def test_tambien_se_rechaza_en_xlsx(self):
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.append(NORMAL_HEADERS + ["EDAD"])
        sheet.append(ROW + [30])
        buffer = io.BytesIO()
        book.save(buffer)

        self.assertNotImportable(lambda: self.run_import(content=buffer.getvalue(), filename="d.xlsx"), "EDAD")

    def test_nunca_se_ignora_en_silencio(self):
        with self.assertRaises(HTTPException):
            self.run_import(NORMAL_HEADERS + ["EDAD"], [ROW + ["30"]])

        self.assertEqual([sql for sql in self.client.calls if "INSERT" in sql], [])

    def test_el_mensaje_de_cabeceras_no_pide_columnas_calculadas(self):
        with self.assertRaises(HTTPException) as caught:
            self.run_import(["ID", "NOMBRE", "FECHA_NACIMIENTO", "PRECIO"], [["1", "Ana", "1995-12-31", "10.5"]])

        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("Columnas esperadas: ID, NOMBRE, FECHA_NACIMIENTO, PRECIO, CANTIDAD", caught.exception.detail)
        self.assertNotIn("EDAD", caught.exception.detail)
        self.assertNotIn("TOTAL", caught.exception.detail)

    def test_columnas_de_mas_que_no_son_calculados_siguen_con_el_mensaje_de_siempre(self):
        with self.assertRaises(HTTPException) as caught:
            self.run_import(NORMAL_HEADERS + ["OTRA"], [ROW + ["x"]])

        self.assertIn("columnas de mas", caught.exception.detail)
        self.assertNotIsInstance(caught.exception, CalculatedFieldNotImportable)

    def test_el_orden_posicional_de_los_normales_sigue_siendo_estricto(self):
        with self.assertRaises(HTTPException) as caught:
            self.run_import(["NOMBRE", "ID", "FECHA_NACIMIENTO", "PRECIO", "CANTIDAD"], [["Ana", "1", "1995-12-31", "10.5", "3"]])

        self.assertIn("Las cabeceras no coinciden", caught.exception.detail)

    def test_las_excepciones_de_imagen_siguen_igual(self):
        # FOTO (IMAGEN) y el campo que nombra la imagen son opcionales, tambien con calculados en el catalogo.
        self.run_import(NORMAL_HEADERS + ["FOTO_NOMBRE"], [ROW + ["foto1"]])

        self.assertEqual(len([sql for sql in self.client.calls if "INSERT INTO" in sql]), 1)


class KeyFields(Base):
    def test_un_calculado_como_clave_es_400_antes_de_leer_el_archivo(self):
        self.assertNotImportable(lambda: self.run_import(key_fields=["EDAD"], content=b"esto no es un archivo"), "EDAD", "duplicados")

    def test_tambien_por_etiqueta_o_en_minusculas(self):
        for key in ("Total", "total", "TOTAL"):
            self.assertNotImportable(lambda key=key: self.run_import(key_fields=[key]), "TOTAL")

    def test_un_calculado_entre_otras_claves_valida(self):
        self.assertNotImportable(lambda: self.run_import(key_fields=["ID", "EDAD"]), "EDAD")

    def test_una_clave_normal_sigue_funcionando(self):
        result = self.run_import(key_fields=["ID"])

        self.assertEqual(result["registros_insertados"], 1)

    def test_una_clave_inexistente_sigue_con_su_mensaje(self):
        with self.assertRaises(HTTPException) as caught:
            self.run_import(key_fields=["NO_EXISTE"])

        self.assertIn("no existe en el catalogo", caught.exception.detail)


class Template(Base):
    def sheets(self, fields):
        content = catalog_import_service.build_template(self.catalog, fields)
        book = load_workbook(io.BytesIO(content))
        header = [cell.value for cell in book["Plantilla"][1] if cell.value is not None]
        guide = [[cell.value for cell in row] for row in book["Guía"].iter_rows()]

        return header, guide

    def test_la_plantilla_no_trae_columnas_calculadas(self):
        header, guide = self.sheets(self.fields)

        self.assertEqual(header, NORMAL_HEADERS)
        self.assertNotIn("EDAD", header)
        self.assertNotIn("TOTAL", header)
        self.assertEqual([row[0] for row in guide[1:6]], NORMAL_HEADERS)

    def test_las_excepciones_de_imagen_siguen_fuera_de_la_plantilla(self):
        header, guide = self.sheets(self.fields)
        text = " ".join(str(cell) for row in guide for cell in row if cell)

        self.assertNotIn("FOTO", header)
        self.assertNotIn("FOTO_NOMBRE", header)
        self.assertIn("Columnas de imagen que NO van en la plantilla", text)
        self.assertIn("FOTO, FOTO_NOMBRE", text)

    def test_la_guia_avisa_de_los_campos_calculados(self):
        _, guide = self.sheets(self.fields)
        text = " ".join(str(cell) for row in guide for cell in row if cell)

        self.assertIn("Campos calculados", text)
        self.assertIn("EDAD, TOTAL", text)
        self.assertIn("NO los incluyas", text)

    def test_sin_calculados_la_plantilla_es_la_de_siempre(self):
        plain = [dict(f, calculo=None, calculado=False) for f in FIELDS if f["nombre_campo"] not in ("EDAD", "TOTAL")]
        legacy = [{k: v for k, v in f.items() if k not in ("calculo", "calculado")} for f in plain]
        header_new, guide_new = self.sheets(plain)
        header_old, guide_old = self.sheets(legacy)

        self.assertEqual(header_new, header_old)
        self.assertEqual(guide_new, guide_old)
        self.assertNotIn("Campos calculados", " ".join(str(c) for row in guide_new for c in row if c))

    def test_la_plantilla_es_importable_tal_cual(self):
        header, _ = self.sheets(self.fields)
        result = self.run_import(header, [ROW])

        self.assertEqual(result["registros_insertados"], 1)

    def test_la_ruta_de_la_plantilla_usa_los_campos_del_catalogo(self):
        with mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="o", catalog=self.catalog)):
            response = routes.download_import_template("c1", {"usuario_id": "u", "roles": []})

        book = load_workbook(io.BytesIO(response.body))

        self.assertEqual([cell.value for cell in book["Plantilla"][1] if cell.value], NORMAL_HEADERS)


class ExportVsImport(Base):
    """Son dos contratos distintos: el export de datos lleva los valores calculados; la plantilla es la fuente de un archivo de importacion."""

    def test_el_export_incluye_los_valores_calculados(self):
        shown = [f for f in self.fields if f["tipo"] != "IMAGEN"]
        csv_text = catalog_export_service.build_csv(shown, [{"ID": "1", "NOMBRE": "Ana", "EDAD": 30, "TOTAL": 31.5}]).decode("utf-8-sig")
        header = next(csv.reader(io.StringIO(csv_text)))

        self.assertIn("EDAD", header)
        self.assertIn("TOTAL", header)
        self.assertIn("30", csv_text)

    def test_un_export_completo_no_es_reimportable_directamente(self):
        headers = [f["nombre_campo"] for f in self.fields if f["tipo"] != "IMAGEN" and f["nombre_campo"] != "FOTO_NOMBRE"]

        self.assertNotImportable(lambda: self.run_import(headers, [["1", "Ana", "1995-12-31", "30", "10.5", "3", "31.5"]]), "EDAD", "TOTAL")

    def test_la_ruta_de_exportacion_no_filtra_calculados(self):
        with open(routes.__file__, encoding="utf-8") as handle:
            source = handle.read()

        start = source.index("def export_catalog_records(")
        block = source[start:start + 2600]

        self.assertNotIn("calculado", block)                       # el export no distingue: los calculados salen como cualquier columna


class Limits(unittest.TestCase):
    def test_los_limites_de_importacion_no_se_relajaron(self):
        self.assertEqual(tabular.MAX_IMPORT_FILE_SIZE, 10 * 1024 * 1024)
        self.assertEqual(tabular.MAX_IMPORT_ROWS, 50_000)
        self.assertEqual(tabular.MAX_IMPORT_COLUMNS, 200)
        self.assertEqual(tabular.MAX_IMPORT_CELLS, 1_000_000)
        self.assertEqual(tabular.MAX_SHEETS, 20)
        self.assertEqual(tabular.MAX_XLSX_COMPRESSION_RATIO, 100)

    def test_el_archivo_se_lee_con_parse_file_antes_de_buscar_columnas_calculadas(self):
        # La lectura segura (tamano, filas, columnas, ZIP) ocurre en parse_file; solo las claves calculadas se revisan antes porque no necesitan el contenido.
        with open(mod.__file__, encoding="utf-8") as handle:
            source = handle.read()

        self.assertIn("headers, data_rows = parse_file(filename, content)", source)
        self.assertLess(source.index("headers, data_rows = parse_file(filename, content)"), source.index("included = list("))


class RouteAudit(Base):
    USER = {"usuario_id": "u", "email": "t@test.mx", "is_super_admin": False, "roles": []}

    def test_el_rechazo_queda_auditado_como_rejected_400(self):
        events = []
        upload = SimpleNamespace(filename="d.csv")

        async def run():
            return await routes.import_records_into_catalog("c1", upload, None, "skip", self.USER)

        async def read(file):
            return make_csv(NORMAL_HEADERS + ["EDAD"], [ROW + ["30"]])

        with mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="o")), \
                mock.patch.object(routes, "read_import_upload", read), \
                mock.patch.object(routes.audit_service, "event", lambda actor, action, **d: events.append((action, d)) or True):
            with self.assertRaises(CalculatedFieldNotImportable):
                asyncio.run(run())

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], AuditAction.IMPORT_RECORDS)
        self.assertEqual(events[0][1]["outcome"], Outcome.REJECTED)
        self.assertEqual(events[0][1]["status_code"], 400)
        self.assertNotIn("EDAD", str(events[0][1]))              # solo el estado: nunca el mensaje ni el contenido


class NormalCatalogUnchanged(Base):
    def test_un_catalogo_sin_calculados_se_importa_igual(self):
        self.fields = [{k: v for k, v in f.items() if k not in ("calculo", "calculado")} for f in FIELDS if f["nombre_campo"] not in ("EDAD", "TOTAL")]
        result = self.run_import()

        self.assertEqual(result["registros_insertados"], 1)

    def test_un_catalogo_con_un_campo_normal_llamado_edad_sigue_igual(self):
        self.fields = [dict(f, calculo=None, calculado=False) if f["nombre_campo"] == "EDAD" else f for f in FIELDS if f["nombre_campo"] != "TOTAL"]
        result = self.run_import(["ID", "NOMBRE", "FECHA_NACIMIENTO", "EDAD", "PRECIO", "CANTIDAD"], [["1", "Ana", "1995-12-31", "30", "10.5", "3"]])

        self.assertEqual(result["registros_insertados"], 1)

    def test_filas_invalidas_se_reportan_como_siempre(self):
        result = self.run_import(rows=[["1", "Ana", "no-es-fecha", "10.5", "3"]])

        self.assertEqual(result["registros_insertados"], 0)
        self.assertEqual(result["filas_omitidas"], 1)


if __name__ == "__main__":
    unittest.main()

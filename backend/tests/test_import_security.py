"""A-08: endurecimiento de preview-file, import-file e import-records (CSV / XLSX).

Cubre (1) el parser unico (bytes, filas, columnas, celdas, binarios), (2) XLSX como ZIP
(bombas, Zip Slip, macros, cifrado, corrupcion, hojas, bombas de entidades XML),
(3) autorizacion de las tres rutas (preview-file ya no es libre), (4) el limite del cuerpo
durante la recepcion contra la app real y (5) que preview e import compartan la misma
politica y vuelvan a validar. Sin red ni BigQuery: dobles.

    python -m unittest discover -s tests -v
"""

import asyncio
import io
import os
import struct
import tempfile
import time
import unittest
import warnings
import zipfile
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from openpyxl import Workbook
from openpyxl.xml import DEFUSEDXML

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import catalogs as catalogs_routes
    from app.services import catalog_import_service as import_mod
    from app.services import image_service
    from app.services import tabular_file_service as tab
    from app.services.catalog_import_service import catalog_import_service, parse_file
    from app.services.catalog_service import catalog_service

from test_image_security import MULTIPART, BytesUpload, StreamUpload, big_stream, call_asgi

MB = 1024 * 1024


# --- Archivos de prueba (todo en memoria) ----------------------------------------------


def csv_bytes(rows, bom=False) -> bytes:
    text = "\r\n".join(",".join(str(c) for c in row) for row in rows) + "\r\n"
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def xlsx_bytes(rows, sheets=1) -> bytes:
    wb = Workbook()
    ws = wb.active

    for row in rows:
        ws.append(list(row))

    for n in range(2, sheets + 1):
        wb.create_sheet(f"Hoja{n}").append(["x"])

    buffer = io.BytesIO()
    wb.save(buffer)

    return buffer.getvalue()


def make_zip(entries, compression=zipfile.ZIP_DEFLATED, flag_bits=0) -> bytes:
    """ZIP con las entradas dadas: {nombre: bytes} (o lista de pares para repetir nombres)."""

    items = entries.items() if isinstance(entries, dict) else entries
    buffer = io.BytesIO()

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")

        with zipfile.ZipFile(buffer, "w", compression) as archive:
            for name, data in items:
                info = zipfile.ZipInfo(name)
                info.compress_type = compression
                info.flag_bits |= flag_bits
                archive.writestr(info, data)

    return buffer.getvalue()


XLSX_SKELETON = {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}


def skeleton(**extra) -> dict:
    return {**XLSX_SKELETON, **{k.replace("__", "/"): v for k, v in extra.items()}}


def replace_in_xlsx(xlsx: bytes, name: str, new_data: bytes) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(xlsx))
    entries = {i.filename: (new_data if i.filename == name else source.read(i)) for i in source.infolist()}

    return make_zip(entries)


def set_zip_flags(zip_bytes: bytes, flags: int) -> bytes:
    """Fija los bits de proposito general (p. ej. 0x1 = cifrado) en las cabeceras central y local.
    (zipfile reinicia ese campo al escribir, asi que se parchea el ZIP ya generado.)"""

    data = bytearray(zip_bytes)

    for signature, offset in ((b"PK\x01\x02", 8), (b"PK\x03\x04", 6)):
        index = data.find(signature)

        while index != -1:
            struct.pack_into("<H", data, index + offset, flags)
            index = data.find(signature, index + 4)

    return bytes(data)


def forge_uncompressed_size(zip_bytes: bytes, size: int) -> bytes:
    """Cambia el tamano DESCOMPRIMIDO declarado en la cabecera central (mentira del ZIP)."""

    data = bytearray(zip_bytes)
    index = data.find(b"PK\x01\x02")

    while index != -1:
        struct.pack_into("<I", data, index + 24, size)
        index = data.find(b"PK\x01\x02", index + 4)

    return bytes(data)


def user(role=None, org="orgA", super_admin=False):
    return {
        "usuario_id": "u1", "email": "x@grupogranauto.mx", "is_super_admin": super_admin,
        "roles": [{"organizacion_id": org, "rol": role}] if role else [],
        # VIEWER/EDITOR solo llegan a catalogos asignados (segundo nivel de A-17): se les asigna el catalogo que estas pruebas usan.
        "catalog_grants": [{"organizacion_id": org, "catalogo_id": cat} for cat in ("c", "c1")] if role in ("VIEWER", "EDITOR") else [],
    }


class ImportCase(unittest.TestCase):
    def assertRejected(self, status, detail, filename, content):
        with self.assertRaises(HTTPException, msg=(filename, content[:20])) as ctx:
            parse_file(filename, content)

        self.assertEqual(ctx.exception.status_code, status)
        if detail is not None:
            self.assertEqual(ctx.exception.detail, detail)
        for leak in ("Traceback", "openpyxl", "zipfile", "BadZipFile", "/", "pandas"):
            self.assertNotIn(leak, str(ctx.exception.detail))

        return ctx.exception


# ---------------------------------------------------------------------------
# 1) Constantes y lectura limitada
# ---------------------------------------------------------------------------
class Limits(unittest.TestCase):
    def test_valores_documentados(self):
        self.assertEqual(tab.MAX_IMPORT_FILE_SIZE, 10 * MB)
        self.assertEqual(tab.MAX_IMPORT_ROWS, 50_000)
        self.assertEqual(tab.MAX_IMPORT_COLUMNS, 200)
        self.assertEqual(tab.MAX_IMPORT_CELLS, 1_000_000)
        self.assertEqual(tab.MAX_XLSX_UNCOMPRESSED_SIZE, 200 * MB)
        self.assertEqual(tab.MAX_XLSX_ENTRIES, 500)
        self.assertEqual(tab.MAX_SHEETS, 20)
        self.assertEqual(tab.MAX_XLSX_COMPRESSION_RATIO, 100)
        self.assertEqual(tab.ALLOWED_EXTENSIONS, (".csv", ".xlsx"))

    def test_el_limite_de_imagenes_no_cambia_y_el_de_importacion_es_distinto(self):
        self.assertEqual(image_service.MAX_FILE_SIZE, 5 * MB)
        self.assertGreater(tab.MAX_IMPORT_REQUEST_SIZE, image_service.MAX_UPLOAD_REQUEST_SIZE)

    def test_openpyxl_tiene_defusedxml_activo(self):
        # Sin defusedxml, openpyxl no se protege de bombas de entidades XML.
        self.assertTrue(DEFUSEDXML)


class ReadImportUpload(unittest.TestCase):
    def test_un_archivo_enorme_no_se_lee_completo(self):
        upload = StreamUpload(60 * MB)

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(tab.read_import_upload(upload))

        self.assertEqual((ctx.exception.status_code, ctx.exception.detail), (413, tab.MSG_TOO_LARGE))
        self.assertLessEqual(upload.sent, tab.MAX_IMPORT_FILE_SIZE + tab.CHUNK_SIZE)
        self.assertLess(upload.sent, 11 * MB)

    def test_el_tamano_declarado_rechaza_sin_leer(self):
        upload = StreamUpload(10, size_attr=tab.MAX_IMPORT_FILE_SIZE + 1)

        with self.assertRaises(HTTPException):
            asyncio.run(tab.read_import_upload(upload))

        self.assertEqual(upload.reads, 0)

    def test_exactamente_el_limite_si_y_un_byte_mas_no(self):
        self.assertEqual(len(asyncio.run(tab.read_import_upload(StreamUpload(tab.MAX_IMPORT_FILE_SIZE)))), 10 * MB)

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(tab.read_import_upload(StreamUpload(tab.MAX_IMPORT_FILE_SIZE + 1)))

        self.assertEqual(ctx.exception.status_code, 413)

    def test_parse_file_tambien_rechaza_mas_de_10_mb_sin_parsear(self):
        with mock.patch.object(tab.csv, "reader", side_effect=AssertionError("no debe parsearse")):
            self.assertRejected_413(b"a,b\r\n" + b"x" * tab.MAX_IMPORT_FILE_SIZE)

    def assertRejected_413(self, content):
        with self.assertRaises(HTTPException) as ctx:
            parse_file("grande.csv", content)

        self.assertEqual(ctx.exception.status_code, 413)


# ---------------------------------------------------------------------------
# 2) CSV
# ---------------------------------------------------------------------------
class Csv(ImportCase):
    def test_csv_normal(self):
        headers, rows = parse_file("a.csv", csv_bytes([["ID", "NOMBRE"], [1, "Ana"], [2, "Beto"]]))

        self.assertEqual(headers, ["ID", "NOMBRE"])
        self.assertEqual(rows, [["1", "Ana"], ["2", "Beto"]])

    def test_bom_extension_mayuscula_comillas_y_filas_vacias(self):
        content = b'\xef\xbb\xbfID,TEXTO\r\n\r\n1,"linea 1\nlinea 2"\r\n,,\r\n2,x\r\n'

        headers, rows = parse_file("A.CSV", content)

        self.assertEqual(headers, ["ID", "TEXTO"])
        self.assertEqual(rows, [["1", "linea 1\nlinea 2"], ["2", "x"]])

    def test_columnas_vacias_al_final_se_recortan(self):
        headers, rows = parse_file("a.csv", b"A,B,,,,\r\n1,2,,,,\r\n")

        self.assertEqual((headers, rows), (["A", "B"], [["1", "2"]]))

    def test_filas_limite(self):
        with mock.patch.object(tab, "MAX_IMPORT_ROWS", 5):
            for data_rows, ok in ((4, True), (5, True), (6, False)):
                content = csv_bytes([["A"]] + [[i] for i in range(data_rows)])

                with self.subTest(filas=data_rows):
                    if ok:
                        self.assertEqual(len(parse_file("a.csv", content)[1]), data_rows)
                    else:
                        self.assertRejected(400, tab.MSG_TOO_MANY_ROWS, "a.csv", content)

    def test_columnas_limite(self):
        with mock.patch.object(tab, "MAX_IMPORT_COLUMNS", 5):
            for cols, ok in ((4, True), (5, True), (6, False)):
                content = csv_bytes([[f"c{i}" for i in range(cols)], [1] * cols])

                with self.subTest(columnas=cols):
                    if ok:
                        self.assertEqual(len(parse_file("a.csv", content)[0]), cols)
                    else:
                        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.csv", content)

    def test_diez_mil_columnas_aunque_tenga_una_sola_fila(self):
        content = csv_bytes([[f"c{i}" for i in range(10_000)]])

        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.csv", content)

    def test_una_fila_de_datos_mas_ancha_que_el_limite(self):
        with mock.patch.object(tab, "MAX_IMPORT_COLUMNS", 5):
            self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.csv", csv_bytes([["A", "B"], [1, 2, 3, 4, 5, 6]]))

    def test_limite_de_celdas_totales(self):
        with mock.patch.object(tab, "MAX_IMPORT_CELLS", 20):
            self.assertEqual(len(parse_file("a.csv", csv_bytes([["A", "B"]] + [[1, 2]] * 9))[1]), 9)    # 20 celdas
            self.assertRejected(400, tab.MSG_TOO_MUCH_DATA, "a.csv", csv_bytes([["A", "B"]] + [[1, 2]] * 10))

    def test_filas_vacias_sobrantes_se_toleran_hasta_un_limite(self):
        with mock.patch.object(tab, "MAX_EMPTY_ROWS", 3):
            self.assertEqual(len(parse_file("a.csv", b"A\r\n1\r\n\r\n\r\n\r\n")[1]), 1)
            self.assertRejected(400, tab.MSG_TOO_MANY_ROWS, "a.csv", b"A\r\n1\r\n" + b"\r\n" * 4)

    def test_una_fila_gigante_de_varios_mb_falla_controlada(self):
        giant = b"ID\r\n" + b"x" * (3 * MB) + b"\r\n"                  # un solo campo de 3 MB
        self.assertRejected(400, tab.MSG_TOO_MUCH_DATA, "a.csv", giant)

        wide = b"ID\r\n" + b",".join([b"a"] * 400_000) + b"\r\n"       # 400 000 columnas en una fila
        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.csv", wide)

    def test_binarios_renombrados_como_csv(self):
        fakes = {
            "bytes NUL": b"A,B\r\n1,\x002\r\n",
            "zip": b"PK\x03\x04" + b"\x00" * 50,
            "zip sin NUL": b"PK\x03\x04abc,def\r\n1,2\r\n",
            "png": b"\x89PNG\r\n\x1a\n" + b"IHDR" * 10,
            "jpeg": b"\xff\xd8\xff\xe0" + b"abc" * 30,
            "pdf": b"%PDF-1.7\n1 0 obj\n",
            "xlsx real": xlsx_bytes([["A"], [1]]),
            "encoding invalido masivo": b"\xff\xfe" * 200,
            "utf-16": "A,B\r\n1,2\r\n".encode("utf-16"),
        }

        for name, content in fakes.items():
            with self.subTest(case=name):
                self.assertRejected(400, tab.MSG_INVALID, "a.csv", content)

    def test_politica_de_codificacion_sin_cambios_bytes_invalidos_se_reemplazan(self):
        headers, rows = parse_file("a.csv", b"NOMBRE\r\nP\xe9rez\r\n")      # latin-1 en un CSV normal

        self.assertEqual(headers, ["NOMBRE"])
        self.assertIn("\ufffd", rows[0][0])

    def test_vacio(self):
        for content in (b"", b"\r\n\r\n", b",,,\r\n"):
            self.assertRejected(400, tab.MSG_EMPTY, "a.csv", content)

    def test_tipos_de_archivo_no_permitidos(self):
        content = csv_bytes([["A"], [1]])

        for filename in ("a.xls", "a.xlsm", "a.xlsb", "a.txt", "a.tsv", "a.csv.exe", "a", "", "a.xlsx.php", "a.ods", "a.json"):
            self.assertRejected(400, tab.MSG_UNSUPPORTED, filename, content)

    def test_el_content_type_no_decide(self):
        # parse_file solo recibe nombre y bytes: un .txt "text/csv" no pasa y un .csv con
        # cualquier Content-Type se juzga por su contenido.
        self.assertRejected(400, tab.MSG_UNSUPPORTED, "datos.txt", csv_bytes([["A"], [1]]))
        self.assertEqual(parse_file("a.csv", csv_bytes([["A"], [1]]))[0], ["A"])


# ---------------------------------------------------------------------------
# 3) XLSX
# ---------------------------------------------------------------------------
class Xlsx(ImportCase):
    def test_xlsx_normal(self):
        headers, rows = parse_file("a.xlsx", xlsx_bytes([["ID", "NOMBRE"], [1, "Ana"], [2, "Beto"]]))

        self.assertEqual(headers, ["ID", "NOMBRE"])
        self.assertEqual(rows, [[1, "Ana"], [2, "Beto"]])

    def test_filas_limite(self):
        with mock.patch.object(tab, "MAX_IMPORT_ROWS", 5):
            for data_rows, ok in ((4, True), (5, True), (6, False)):
                content = xlsx_bytes([["A"]] + [[i + 1] for i in range(data_rows)])

                with self.subTest(filas=data_rows):
                    if ok:
                        self.assertEqual(len(parse_file("a.xlsx", content)[1]), data_rows)
                    else:
                        self.assertRejected(400, tab.MSG_TOO_MANY_ROWS, "a.xlsx", content)

    def test_columnas_limite(self):
        with mock.patch.object(tab, "MAX_IMPORT_COLUMNS", 5):
            for cols, ok in ((4, True), (5, True), (6, False)):
                content = xlsx_bytes([[f"c{i}" for i in range(cols)], [1] * cols])

                with self.subTest(columnas=cols):
                    if ok:
                        self.assertEqual(len(parse_file("a.xlsx", content)[0]), cols)
                    else:
                        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.xlsx", content)

    def test_mas_columnas_que_el_limite_real_y_celdas_lejanas(self):
        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.xlsx",
                            xlsx_bytes([[f"c{i}" for i in range(201)], [1] * 201]))

        far = Workbook()
        far.active.cell(row=1, column=1, value="A")
        far.active.cell(row=1, column=16_384, value="dato lejano")     # XFD1
        buffer = io.BytesIO()
        far.save(buffer)
        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.xlsx", buffer.getvalue())

    def test_un_rango_usado_de_mas_de_200_columnas_se_rechaza_aunque_este_vacio(self):
        # Decision documentada: no se puede saber sin recorrer cada fila si hay datos mas alla
        # de la columna 200, asi que el ancho DECLARADO por la hoja tambien cuenta.
        wb = Workbook()
        ws = wb.active
        ws.append(["A", "B"])
        ws.append([1, 2])
        ws.cell(row=1, column=1_000).number_format = "0.00"            # formato sin datos
        buffer = io.BytesIO()
        wb.save(buffer)

        self.assertRejected(400, tab.MSG_TOO_MANY_COLUMNS, "a.xlsx", buffer.getvalue())

    def test_dimension_mentirosa_no_provoca_trabajo_extra(self):
        # La hoja DECLARA 3 columnas pero trae celdas hasta la 5000: solo se lee el ancho permitido.
        wb = Workbook()
        ws = wb.active
        ws.append(["A", "B", "C"])
        ws.append([1, 2, 3])
        ws.cell(row=2, column=5_000, value="lejos")
        buffer = io.BytesIO()
        wb.save(buffer)
        from openpyxl.utils import get_column_letter

        real_ref = f"A1:{get_column_letter(5_000)}2".encode()
        sheet_xml = zipfile.ZipFile(io.BytesIO(buffer.getvalue())).read("xl/worksheets/sheet1.xml")
        self.assertIn(b'ref="' + real_ref + b'"', sheet_xml)             # la dimension verdadera

        liar = replace_in_xlsx(buffer.getvalue(), "xl/worksheets/sheet1.xml",
                               sheet_xml.replace(b'ref="' + real_ref + b'"', b'ref="A1:C2"'))

        started = time.monotonic()
        headers, rows = parse_file("a.xlsx", liar)

        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(headers, ["A", "B", "C"])
        self.assertLessEqual(max(len(r) for r in rows), tab.MAX_IMPORT_COLUMNS)

    def test_filas_dispersas_con_indice_enorme_no_cuelgan_el_servidor(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["A"])
        ws.cell(row=1_048_576, column=1, value="x")                     # ~1 M de filas "vacias" implicitas (maximo de Excel)
        buffer = io.BytesIO()
        wb.save(buffer)

        started = time.monotonic()
        self.assertRejected(400, tab.MSG_TOO_MANY_ROWS, "a.xlsx", buffer.getvalue())

        self.assertLess(time.monotonic() - started, 5, "se corta de inmediato, no recorre el millon de filas")

    def test_limite_de_celdas(self):
        with mock.patch.object(tab, "MAX_IMPORT_CELLS", 20):
            self.assertEqual(len(parse_file("a.xlsx", xlsx_bytes([["A", "B"]] + [[1, 2]] * 9))[1]), 9)
            self.assertRejected(400, tab.MSG_TOO_MUCH_DATA, "a.xlsx", xlsx_bytes([["A", "B"]] + [[1, 2]] * 10))

    def test_hojas_limite(self):
        with mock.patch.object(tab, "MAX_SHEETS", 3):
            self.assertEqual(parse_file("a.xlsx", xlsx_bytes([["A"], [1]], sheets=3))[0], ["A"])
            self.assertRejected(400, tab.MSG_TOO_MANY_SHEETS, "a.xlsx", xlsx_bytes([["A"], [1]], sheets=4))

        self.assertRejected(400, tab.MSG_TOO_MANY_SHEETS, "a.xlsx", xlsx_bytes([["A"], [1]], sheets=21))

    def test_las_formulas_no_se_evaluan(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["A", "B"])
        ws.append([1, "=1+1"])                                          # sin valor en cache
        buffer = io.BytesIO()
        wb.save(buffer)

        headers, rows = parse_file("a.xlsx", buffer.getvalue())

        self.assertEqual(rows, [[1]])    # la formula llega como celda vacia (nunca "2")

    def test_se_abre_en_modo_seguro(self):
        with mock.patch.object(tab, "load_workbook", wraps=tab.load_workbook) as spy:
            parse_file("a.xlsx", xlsx_bytes([["A"], [1]]))

        _, kwargs = spy.call_args
        self.assertTrue(kwargs["read_only"])
        self.assertTrue(kwargs["data_only"])

    def test_el_primer_libro_normal_no_se_rechaza_por_enlaces_externos(self):
        content = replace_in_xlsx(xlsx_bytes([["A"], [1]]), "[Content_Types].xml", b"<Types/>")
        archive = zipfile.ZipFile(io.BytesIO(xlsx_bytes([["A"], [1]])))
        entries = {i.filename: archive.read(i) for i in archive.infolist()}
        entries["xl/externalLinks/externalLink1.xml"] = b"<externalLink/>"

        # Inertes para openpyxl: no se siguen. Se admiten (documentado).
        self.assertEqual(parse_file("a.xlsx", make_zip(entries))[0], ["A"])


# ---------------------------------------------------------------------------
# 4) XLSX como ZIP: bombas, Zip Slip, contenido activo, corrupcion
# ---------------------------------------------------------------------------
class XlsxArchive(ImportCase):
    def no_openpyxl(self):
        return mock.patch.object(tab, "load_workbook", side_effect=AssertionError("openpyxl no debe tocar este archivo"))

    def test_bomba_por_ratio_de_compresion(self):
        # ~3 MB de ceros comprimen a unos KB: ratio muy por encima de 100.
        bomb = make_zip(skeleton(xl__worksheets__sheet1_xml=b"\x00" * (3 * MB)))

        self.assertLess(len(bomb), 20_000)

        with self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", bomb)

    def test_bomba_por_tamano_descomprimido_declarado(self):
        # 5 MB comprimidos "declarando" 1 GB: se rechaza antes de abrirlo con openpyxl.
        forged = forge_uncompressed_size(make_zip(skeleton(xl__worksheets__sheet1_xml=b"hola" * 100)), 1024 * MB)

        with self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", forged)

    def test_tamano_total_descomprimido_con_limite_bajo(self):
        content = xlsx_bytes([["A"], [1]])

        with mock.patch.object(tab, "MAX_XLSX_UNCOMPRESSED_SIZE", 500), self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", content)

    def test_demasiadas_entradas(self):
        many = skeleton()
        many.update({f"xl/media/f{i}.bin": b"x" for i in range(tab.MAX_XLSX_ENTRIES)})   # 502 en total

        with self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", make_zip(many))

        with mock.patch.object(tab, "MAX_XLSX_ENTRIES", 3), self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", xlsx_bytes([["A"], [1]]))

    def test_zip_slip_se_rechaza_sin_escribir_nada(self):
        # Nombres que Python acepta al CREAR el ZIP. (En Windows, ZipInfo convierte "\" en "/" y
        # corta en NUL al crearlas; esos casos se prueban abajo sobre la funcion de comprobacion.)
        names = ["../../evil.txt", "/etc/passwd", "C:\\Windows\\evil.dll", "a/../../b", "xl/../../c", "../evil"]

        with tempfile.TemporaryDirectory() as tmp:
            before_cwd, before_tmp = sorted(os.listdir(".")), sorted(os.listdir(tmp))

            for name in names:
                with self.subTest(entry=name):
                    zip_bytes = make_zip({**XLSX_SKELETON, name: b"EVIL"})

                    with self.no_openpyxl(), \
                         mock.patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError), \
                         mock.patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError):
                        self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", zip_bytes)

            self.assertEqual(sorted(os.listdir(".")), before_cwd)
            self.assertEqual(sorted(os.listdir(tmp)), before_tmp)
            self.assertFalse(os.path.exists(os.path.join(tmp, "..", "evil.txt")))

    def test_funcion_de_nombres_inseguros(self):
        unsafe = ["../x", "..\\x", "/abs", "\\abs", "C:/x", "c:\\x", "a/../b", "a\\b", "evil\x00.xml", "", "xl/../../x"]
        safe = ["xl/workbook.xml", "[Content_Types].xml", "xl/worksheets/sheet1.xml", "docProps/core.xml", "a..b/c.xml"]

        for name in unsafe:
            self.assertTrue(tab._unsafe_entry_name(name), repr(name))

        for name in safe:
            self.assertFalse(tab._unsafe_entry_name(name), repr(name))

    def test_contenido_activo_o_embebido(self):
        for name in ("xl/vbaProject.bin", "xl/embeddings/oleObject1.bin", "xl/activeX/activeX1.xml",
                     "xl/macrosheets/sheet1.xml", "xl/dialogsheets/sheet1.xml"):
            with self.subTest(entry=name), self.no_openpyxl():
                self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", make_zip({**XLSX_SKELETON, name: b"x"}))

    def test_cifrado_y_compresiones_raras(self):
        with self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", set_zip_flags(make_zip(skeleton()), 0x1))
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", make_zip(skeleton(), compression=zipfile.ZIP_BZIP2))
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx", make_zip(skeleton(), compression=zipfile.ZIP_LZMA))

    def test_entradas_duplicadas(self):
        with self.no_openpyxl():
            self.assertRejected(400, tab.MSG_UNSAFE_XLSX, "a.xlsx",
                                make_zip(list(XLSX_SKELETON.items()) + [("xl/workbook.xml", b"<otro/>")]))

    def test_archivos_corruptos_o_que_no_son_xlsx(self):
        good = xlsx_bytes([["A"], [1]])
        cases = {
            "vacio": b"",
            "texto": b"A,B\r\n1,2\r\n",
            "firma zip con basura": b"PK\x03\x04" + os.urandom(200),
            "zip valido que no es xlsx": make_zip({"a.txt": b"hola", "b.txt": b"mundo"}),
            "zip sin workbook": make_zip({"[Content_Types].xml": b"<Types/>"}),
            "xlsx truncado (mitad)": good[: len(good) // 2],
            "xlsx truncado (casi todo)": good[:-30],
            "zip vacio": make_zip({}),
            "ceros": b"\x00" * 100,
        }

        for name, content in cases.items():
            with self.subTest(case=name):
                self.assertRejected(400, None, "a.xlsx", content)

    def test_xml_de_hoja_roto_se_rechaza_limpio(self):
        broken = replace_in_xlsx(xlsx_bytes([["A"], [1]]), "xl/worksheets/sheet1.xml", b"<worksheet><sheetData><row")

        self.assertRejected(400, None, "a.xlsx", broken)

    def test_bomba_de_entidades_xml_billion_laughs(self):
        bomb_xml = (
            b'<?xml version="1.0"?><!DOCTYPE lolz ['
            b'<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
            b'<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
            b'<!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">]>'
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            b'<row r="1"><c r="A1" t="inlineStr"><is><t>&lol4;</t></is></c></row></sheetData></worksheet>'
        )
        evil = replace_in_xlsx(xlsx_bytes([["A"], [1]]), "xl/worksheets/sheet1.xml", bomb_xml)

        self.assertRejected(400, None, "a.xlsx", evil)


# ---------------------------------------------------------------------------
# 5) Preview, import-file e import-records: misma politica
# ---------------------------------------------------------------------------
class ExplodingBigQuery:
    def __getattr__(self, name):
        raise AssertionError("un archivo rechazado no debe llegar a BigQuery")


class SharedPolicy(ImportCase):
    def setUp(self):
        cs = import_mod.catalog_service
        patches = [
            mock.patch.object(cs, "get_catalog", lambda cid: {"proyecto_bigquery": "p", "dataset_bigquery": "d",
                                                              "tabla_bigquery": "t", "campo_nombre_imagen": None}),
            mock.patch.object(cs, "table_exists", lambda cid: True),
            mock.patch.object(cs, "get_catalog_fields", lambda cid: []),
            mock.patch.object(import_mod.bigquery_service, "client", ExplodingBigQuery()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def entry_points(self):
        svc = catalog_import_service

        return {
            "preview-file": lambda name, content: svc.preview_file(filename=name, content=content),
            "import-file": lambda name, content: svc.import_from_file(
                organization_id="o", nombre="n", descripcion="", tabla_bigquery="t", permite_imagenes=False,
                campo_nombre_imagen=None, filename=name, content=content, user="u"),
            "import-records": lambda name, content: svc.import_records_into_catalog(
                catalog_id="c", filename=name, content=content, user="u"),
        }

    def bad_files(self):
        with mock.patch.object(tab, "MAX_IMPORT_ROWS", 3):
            many_rows = csv_bytes([["A"]] + [[i] for i in range(10)])
            many_xlsx = xlsx_bytes([["A"]] + [[i + 1] for i in range(10)])

        return {
            "csv demasiado grande": ("a.csv", b"A\r\n" + b"x" * tab.MAX_IMPORT_FILE_SIZE),
            "csv binario": ("a.csv", b"PK\x03\x04" + b"\x00" * 30),
            "csv 10 000 columnas": ("a.csv", csv_bytes([[f"c{i}" for i in range(10_000)]])),
            "xlsx zip bomb": ("a.xlsx", make_zip(skeleton(xl__worksheets__sheet1_xml=b"\x00" * (3 * MB)))),
            "xlsx zip slip": ("a.xlsx", make_zip({**XLSX_SKELETON, "../../evil": b"x"})),
            "xlsx corrupto": ("a.xlsx", b"PK\x03\x04" + os.urandom(100)),
            "xlsx 21 hojas": ("a.xlsx", xlsx_bytes([["A"], [1]], sheets=21)),
            "extension no permitida": ("a.xls", csv_bytes([["A"], [1]])),
            "xlsm": ("a.xlsm", xlsx_bytes([["A"], [1]])),
            "vacio": ("a.csv", b""),
            "_filas_": ("a.csv", many_rows),     # se valida con MAX_IMPORT_ROWS parcheado mas abajo
            "_filas_xlsx_": ("a.xlsx", many_xlsx),
        }

    def test_los_tres_aplican_exactamente_los_mismos_controles(self):
        for name, (filename, content) in self.bad_files().items():
            if name.startswith("_filas_"):
                continue

            results = {}

            for endpoint, call in self.entry_points().items():
                with self.assertRaises(HTTPException, msg=(name, endpoint)) as ctx:
                    call(filename, content)

                results[endpoint] = (ctx.exception.status_code, ctx.exception.detail)

            self.assertEqual(len(set(results.values())), 1, (name, results))

    def test_limite_de_filas_compartido(self):
        with mock.patch.object(tab, "MAX_IMPORT_ROWS", 3):
            for filename, content in (self.bad_files()["_filas_"], self.bad_files()["_filas_xlsx_"]):
                for endpoint, call in self.entry_points().items():
                    with self.assertRaises(HTTPException, msg=(filename, endpoint)) as ctx:
                        call(filename, content)

                    self.assertEqual(ctx.exception.detail, tab.MSG_TOO_MANY_ROWS)

    def test_un_preview_valido_no_autoriza_un_archivo_distinto_al_importar(self):
        good = csv_bytes([["A"], [1]])
        self.assertEqual(catalog_import_service.preview_file(filename="a.csv", content=good)["total_filas"], 1)

        # El cliente cambia el archivo entre el preview y el import: se valida de nuevo.
        bomb = make_zip(skeleton(xl__worksheets__sheet1_xml=b"\x00" * (3 * MB)))

        with self.assertRaises(HTTPException) as ctx:
            catalog_import_service.import_records_into_catalog(catalog_id="c", filename="a.xlsx", content=bomb, user="u")

        self.assertEqual(ctx.exception.detail, tab.MSG_UNSAFE_XLSX)


# ---------------------------------------------------------------------------
# 6) Autorizacion de las rutas
# ---------------------------------------------------------------------------
class RouteBase(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def record(name):
            def fake(*args, **kwargs):
                self.calls.append(name)
                if name == "preview":
                    return {"fields": [], "total_filas": 0}
                if name == "import-file":
                    return {"catalogo_id": "c9", "campos_creados": [], "registros_insertados": 0}
                return {"registros_insertados": 0, "registros_actualizados": 0, "duplicados_omitidos": 0,
                        "filas_omitidas": 0}
            return fake

        patches = [
            mock.patch.object(catalog_import_service, "preview_file", record("preview")),
            mock.patch.object(catalog_import_service, "import_from_file", record("import-file")),
            mock.patch.object(catalog_import_service, "import_records_into_catalog", record("import-records")),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: "orgA"),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def preview(self, current_user, organization_id="orgA", upload=None):
        return asyncio.run(catalogs_routes.preview_catalog_file(
            organization_id=organization_id, file=upload or BytesUpload(csv_bytes([["A"], [1]]), "a.csv"),
            current_user=current_user))

    def import_records(self, current_user, upload=None, **extra):
        return asyncio.run(catalogs_routes.import_records_into_catalog(
            catalog_id="c1", file=upload or BytesUpload(csv_bytes([["A"], [1]]), "a.csv"),
            key_fields=extra.get("key_fields"), on_duplicate="skip", current_user=current_user))

    def import_file(self, current_user, organization_id="orgA", upload=None, **extra):
        return asyncio.run(catalogs_routes.import_catalog_from_file(
            organization_id=organization_id, nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False,
            campo_nombre_imagen=None, tipo_catalogo=None, field_types=extra.get("field_types"),
            file=upload or BytesUpload(csv_bytes([["A"], [1]]), "a.csv"), current_user=current_user))

    def assertForbidden(self, call, upload):
        with self.assertRaises(HTTPException) as ctx:
            call()

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(upload.reads, 0, "no se lee el archivo de quien no tiene permiso")
        self.assertEqual(self.calls, [])


class PreviewAuthorization(RouteBase):
    def test_viewer_es_403(self):
        upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")
        self.assertForbidden(lambda: self.preview(user("VIEWER"), upload=upload), upload)

    def test_usuario_sin_rol_es_403(self):
        upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")
        self.assertForbidden(lambda: self.preview(user(None), upload=upload), upload)

    def test_editor_y_admin_de_la_organizacion_correcta_pueden(self):
        for role in ("EDITOR", "ADMIN"):
            self.calls.clear()
            self.assertEqual(self.preview(user(role))["total_filas"], 0)
            self.assertEqual(self.calls, ["preview"])

    def test_super_admin_puede(self):
        self.preview(user(None, super_admin=True))
        self.assertEqual(self.calls, ["preview"])

    def test_editor_de_otra_organizacion_es_403(self):
        upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")
        self.assertForbidden(lambda: self.preview(user("EDITOR", org="orgB"), upload=upload), upload)

    def test_manipular_la_organizacion_del_request_no_sirve(self):
        upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")

        # EDITOR de orgA pide la organizacion orgB, o una inexistente: el backend decide.
        for org in ("orgB", "orgZ", "", "orgA "):
            with self.subTest(org=org):
                self.calls.clear()
                self.assertForbidden(lambda: self.preview(user("EDITOR", org="orgA"), organization_id=org, upload=upload), upload)

    def test_el_request_exige_organization_id(self):
        import inspect

        parameter = inspect.signature(catalogs_routes.preview_catalog_file).parameters["organization_id"]
        self.assertTrue(parameter.default.is_required())    # Form(...) -> obligatorio


class ImportAuthorization(RouteBase):
    def test_import_records_viewer_y_otra_organizacion_son_403(self):
        for current_user in (user("VIEWER"), user("EDITOR", org="orgB"), user(None)):
            upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")
            self.calls.clear()
            self.assertForbidden(lambda: self.import_records(current_user, upload=upload), upload)

    def test_import_records_editor_admin_y_super_admin_pueden(self):
        for current_user in (user("EDITOR"), user("ADMIN"), user(None, super_admin=True)):
            self.calls.clear()
            self.import_records(current_user)
            self.assertEqual(self.calls, ["import-records"])

    def test_import_file_solo_admin(self):
        for current_user in (user("VIEWER"), user("EDITOR"), user("ADMIN", org="orgB"), user(None)):
            upload = BytesUpload(csv_bytes([["A"], [1]]), "a.csv")
            self.calls.clear()
            self.assertForbidden(lambda: self.import_file(current_user, upload=upload), upload)

        for current_user in (user("ADMIN"), user(None, super_admin=True)):
            self.calls.clear()
            self.import_file(current_user)
            self.assertEqual(self.calls, ["import-file"])


class RouteLimits(RouteBase):
    def test_un_archivo_enorme_es_413_sin_leerlo_entero_ni_llamar_al_servicio(self):
        for call in (lambda up: self.preview(user("ADMIN"), upload=up),
                     lambda up: self.import_records(user("ADMIN"), upload=up),
                     lambda up: self.import_file(user("ADMIN"), upload=up)):
            upload = StreamUpload(80 * MB)
            upload.filename = "grande.csv"

            with self.assertRaises(HTTPException) as ctx:
                call(upload)

            self.assertEqual(ctx.exception.status_code, 413)
            self.assertLess(upload.sent, 11 * MB)

        self.assertEqual(self.calls, [])

    def test_parametros_json_invalidos_son_400_no_500(self):
        bad = ("no es json", "{not json", '{"a": 1}', "[1, 2]", "null-ish", '"texto"')

        for value in bad:
            with self.subTest(key_fields=value):
                with self.assertRaises(HTTPException) as ctx:
                    self.import_records(user("ADMIN"), key_fields=value)

                self.assertEqual(ctx.exception.status_code, 400)

        for value in ("no es json", "[1]", '"texto"'):
            with self.subTest(field_types=value):
                with self.assertRaises(HTTPException) as ctx:
                    self.import_file(user("ADMIN"), field_types=value)

                self.assertEqual(ctx.exception.status_code, 400)

        self.assertEqual(self.calls, [])

    def test_parametros_json_validos(self):
        self.import_records(user("ADMIN"), key_fields='["ID", "NOMBRE"]')
        self.import_file(user("ADMIN"), field_types='{"EDAD": "INT64"}')

        self.assertEqual(self.calls, ["import-records", "import-file"])

    def test_concurrencia_acotada(self):
        self.assertEqual(catalogs_routes.MAX_CONCURRENT_IMPORTS, 3)


# ---------------------------------------------------------------------------
# 7) Limite del cuerpo durante la recepcion (app real)
# ---------------------------------------------------------------------------
IMPORT_PATHS = ("/catalogs/preview-file", "/catalogs/import-file", "/catalogs/c1/import-records")
IMAGE_PATH = "/images/catalogs/c1/records/r1"


class BodyLimitOnRealApp(unittest.TestCase):
    def test_content_length_mayor_al_limite_rechaza_antes_de_leer(self):
        for path in IMPORT_PATHS:
            with self.subTest(path=path):
                status, _, body, state = call_asgi(
                    app_(), path, headers=[MULTIPART, ("content-length", str(80 * MB))], chunks=big_stream(80 * MB))

                self.assertEqual(status, 413)
                self.assertIn(tab.MSG_TOO_LARGE.encode("utf-8"), body)
                self.assertEqual(state["bytes"], 0)

    def test_sin_content_length_se_corta_durante_la_lectura(self):
        for path in IMPORT_PATHS:
            with self.subTest(path=path):
                total = 80 * MB
                status, _, _, state = call_asgi(app_(), path, headers=[MULTIPART], chunks=big_stream(total))

                self.assertEqual(status, 413)
                self.assertLessEqual(state["bytes"], tab.MAX_IMPORT_REQUEST_SIZE + image_service.CHUNK_SIZE)
                self.assertLess(state["bytes"], total // 4)

    def test_content_length_falso_pequeno_con_flujo_grande(self):
        for path in IMPORT_PATHS:
            with self.subTest(path=path):
                status, _, _, state = call_asgi(
                    app_(), path, headers=[MULTIPART, ("content-length", "500")], chunks=big_stream(60 * MB))

                self.assertEqual(status, 413)
                self.assertLessEqual(state["bytes"], tab.MAX_IMPORT_REQUEST_SIZE + image_service.CHUNK_SIZE)

    def test_cada_ruta_tiene_su_propio_limite_5_mb_imagenes_10_mb_importaciones(self):
        seven_mb = ("content-length", str(7 * MB))

        status_image, _, body_image, _ = call_asgi(app_(), IMAGE_PATH, headers=[MULTIPART, seven_mb])
        self.assertEqual(status_image, 413)
        self.assertIn("5 MB".encode(), body_image)

        for path in IMPORT_PATHS:
            # 7 MB es valido para una importacion: no se corta con 413; sigue su curso normal
            # (aqui, un cuerpo multipart de mentira da 400 / sin token 401).
            status, _, _, _ = call_asgi(app_(), path, headers=[MULTIPART, seven_mb], chunks=[b"x" * 100])
            self.assertIn(status, (400, 401, 422), path)

    def test_el_413_lleva_cors(self):
        _, headers, _, _ = call_asgi(
            app_(), IMPORT_PATHS[0], headers=[MULTIPART, ("content-length", str(80 * MB))], origin="http://localhost:3000")

        self.assertEqual(headers.get(b"access-control-allow-origin"), b"http://localhost:3000")

    def test_dentro_del_limite_pasa(self):
        for path in IMPORT_PATHS:
            status, _, _, _ = call_asgi(app_(), path, headers=[("content-length", "1024")], chunks=[b"x" * 1024])

            self.assertEqual(status, 401, path)      # sin token: llega a la autenticacion (no es 413)


def app_():
    from app.main import app

    return app


if __name__ == "__main__":
    unittest.main()

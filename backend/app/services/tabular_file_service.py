"""A-08: lectura segura de archivos tabulares (CSV / XLSX) subidos por usuarios.

UNA sola politica para preview-file, import-file e import-records (los tres llaman a
`parse_tabular_file` a traves de `catalog_import_service.parse_file`):

    bytes (lectura por bloques, <= MAX_IMPORT_FILE_SIZE) -> extension permitida
    -> CSV: sin binarios, filas/columnas/celdas acotadas, lectura fila a fila
    -> XLSX: se inspecciona el ZIP ANTES de que openpyxl lo toque (bombas ZIP, Zip Slip,
       macros, objetos OLE, cifrado), hojas acotadas, lectura en modo read_only/data_only
       deteniendose en cuanto se supera un limite
    -> encabezados + filas

Nada se evalua: las formulas XLSX no se calculan (data_only; sin valor en cache = celda
vacia). Un archivo rechazado nunca llega a BigQuery.
"""

import csv
import io
import re
import zipfile

from fastapi import HTTPException
from openpyxl import load_workbook

# --- Limites ---------------------------------------------------------------

MAX_IMPORT_FILE_SIZE = 10 * 1024 * 1024      # bytes
MAX_IMPORT_ROWS = 50_000                      # filas de datos (sin contar el encabezado)
MAX_IMPORT_COLUMNS = 200
# Memoria: cada celda es un objeto Python. 1 M de celdas (p. ej. 50 000 x 20) es lo que una
# instancia de 512 MiB soporta con margen; el limite de filas por si solo (50 000 x 200 = 10 M)
# no la protege.
MAX_IMPORT_CELLS = 1_000_000
MAX_EMPTY_ROWS = 10_000                       # filas vacias toleradas (formato sobrante al final)
CHUNK_SIZE = 64 * 1024

MULTIPART_OVERHEAD = 128 * 1024               # cabeceras multipart + campos del formulario
MAX_IMPORT_REQUEST_SIZE = MAX_IMPORT_FILE_SIZE + MULTIPART_OVERHEAD

# XLSX (es un ZIP)
MAX_XLSX_UNCOMPRESSED_SIZE = 200 * 1024 * 1024   # suma de los tamanos declarados
MAX_XLSX_ENTRIES = 500                            # un XLSX normal tiene decenas
MAX_XLSX_COMPRESSION_RATIO = 100                  # descomprimido / comprimido
MAX_XLSX_RATIO_ENTRY_SIZE = 1024 * 1024           # ratio por entrada solo si pesa mas de 1 MiB
MAX_SHEETS = 20

ALLOWED_EXTENSIONS = (".csv", ".xlsx")

# --- Mensajes (genericos: sin trazas ni errores internos de pandas/openpyxl) -----

MSG_UNSUPPORTED = "Formato no soportado, usa .csv o .xlsx"
MSG_TOO_LARGE = "El archivo supera el límite de 10 MB"
MSG_INVALID = "Archivo no válido"
MSG_EMPTY = "El archivo esta vacio"
MSG_TOO_MANY_ROWS = "El archivo excede el número máximo de filas permitido"
MSG_TOO_MANY_COLUMNS = "El archivo excede el número máximo de columnas permitido"
MSG_TOO_MUCH_DATA = "El archivo excede el tamaño máximo de datos permitido"
MSG_TOO_MANY_SHEETS = "El archivo excede el número máximo de hojas permitido"
MSG_UNSAFE_XLSX = "El archivo XLSX no es seguro: su estructura o compresión no están permitidas"


class ImportFileTooLarge(HTTPException):
    def __init__(self):
        super().__init__(status_code=413, detail=MSG_TOO_LARGE)


class InvalidImportFile(HTTPException):
    def __init__(self, detail: str = MSG_INVALID):
        super().__init__(status_code=400, detail=detail)


# --- Lectura limitada del request ------------------------------------------------


async def read_import_upload(
    upload,
    max_size: int | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> bytes:
    """Lee el archivo por bloques y se detiene en cuanto supera el limite (413).

    Nunca `await upload.read()` completo. Exactamente el limite se acepta; un byte mas, no.
    (El limite del cuerpo del request lo corta antes en `BodySizeLimitMiddleware`; este es el
    limite del propio archivo.)
    """

    limit = MAX_IMPORT_FILE_SIZE if max_size is None else max_size
    declared = getattr(upload, "size", None)

    if isinstance(declared, int) and declared > limit:
        raise ImportFileTooLarge()

    buffer = bytearray()

    while True:
        chunk = await upload.read(chunk_size)

        if not chunk:
            break

        if len(buffer) + len(chunk) > limit:
            raise ImportFileTooLarge()

        buffer += chunk

    return bytes(buffer)


# --- Acumulador de filas (aplica TODOS los limites mientras se lee) ------------------


class _RowCollector:
    def __init__(self, count_raw_width: bool):
        self.rows: list[list] = []
        self.empty = 0
        self.cells = 0
        self.count_raw_width = count_raw_width

    def add(self, row) -> None:
        values = list(row)

        # Ancho efectivo: hasta la ultima celda con dato.
        last = len(values)

        while last > 0 and values[last - 1] in (None, ""):
            last -= 1

        self.cells += len(values) if self.count_raw_width else last

        if self.cells > MAX_IMPORT_CELLS:
            raise InvalidImportFile(MSG_TOO_MUCH_DATA)

        if last == 0:
            self.empty += 1

            if self.empty > MAX_EMPTY_ROWS:
                raise InvalidImportFile(MSG_TOO_MANY_ROWS)

            return

        if last > MAX_IMPORT_COLUMNS:
            raise InvalidImportFile(MSG_TOO_MANY_COLUMNS)

        self.rows.append(values[:last])

        # +1 por el encabezado. Se corta de inmediato: no se sigue leyendo un archivo rechazado.
        if len(self.rows) > MAX_IMPORT_ROWS + 1:
            raise InvalidImportFile(MSG_TOO_MANY_ROWS)


# --- CSV ---------------------------------------------------------------------------


def read_csv_limited(content: bytes) -> list[list]:
    # Un CSV es texto: un NUL o una firma ZIP/binaria delata un archivo renombrado.
    if b"\x00" in content or content.startswith((b"PK\x03\x04", b"PK\x05\x06", b"%PDF", b"\x89PNG", b"\xff\xd8\xff")):
        raise InvalidImportFile()

    # Politica de codificacion (sin cambios): UTF-8 (con o sin BOM); los bytes invalidos
    # se sustituyen por U+FFFD en lugar de fallar.
    text = content.decode("utf-8-sig", errors="replace")

    if text.count("�") > max(10, len(text) // 20):
        raise InvalidImportFile()          # demasiado "ruido": no es texto tabular

    collector = _RowCollector(count_raw_width=True)

    try:
        # Se lee fila a fila (no `list(reader)`): se corta al superar un limite.
        for row in csv.reader(io.StringIO(text)):
            collector.add(row)
    except HTTPException:
        raise
    except csv.Error:
        # p. ej. un campo mayor a 128 KiB (limite por defecto de csv): una "fila gigante".
        raise InvalidImportFile(MSG_TOO_MUCH_DATA)

    return collector.rows


# --- XLSX ----------------------------------------------------------------------------

_SHEET_ENTRY = re.compile(r"xl/worksheets/[^/]+\.xml", re.IGNORECASE)
_DRIVE = re.compile(r"^[A-Za-z]:")

# Contenido activo o embebido que un XLSX de datos no necesita.
_FORBIDDEN_PREFIXES = ("xl/embeddings/", "xl/activex/", "xl/vbaproject", "xl/macrosheets/", "xl/dialogsheets/")


def _unsafe_entry_name(name: str) -> bool:
    """Zip Slip: nombres que, si algun dia se extrajeran, escaparian del directorio."""

    if not name or "\x00" in name or "\\" in name or name.startswith("/") or _DRIVE.match(name):
        return True

    return ".." in name.split("/")


def inspect_xlsx_archive(content: bytes) -> None:
    """Valida la estructura del ZIP ANTES de que openpyxl lo procese. Lanza 400 si es peligroso
    o no es un XLSX. Los tamanos se toman de los encabezados del ZIP: `zipfile` nunca entrega
    mas bytes de los declarados (el CRC falla), y asi tambien acota lo que leera openpyxl."""

    if not content.startswith(b"PK\x03\x04"):
        raise InvalidImportFile()

    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except Exception:  # noqa: BLE001  (zip corrupto o truncado)
        raise InvalidImportFile()

    with archive:
        infos = archive.infolist()

        if not infos:
            raise InvalidImportFile()

        if len(infos) > MAX_XLSX_ENTRIES:
            raise InvalidImportFile(MSG_UNSAFE_XLSX)

        names = [info.filename for info in infos]

        if len(set(n.lower() for n in names)) != len(names):
            raise InvalidImportFile(MSG_UNSAFE_XLSX)          # entradas duplicadas: ambiguo

        total = 0
        sheets = 0

        for info in infos:
            name = info.filename

            if _unsafe_entry_name(name):
                raise InvalidImportFile(MSG_UNSAFE_XLSX)

            lowered = name.lower()

            if lowered.startswith(_FORBIDDEN_PREFIXES):
                raise InvalidImportFile(MSG_UNSAFE_XLSX)

            if info.flag_bits & 0x1:                           # cifrado
                raise InvalidImportFile(MSG_UNSAFE_XLSX)

            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise InvalidImportFile(MSG_UNSAFE_XLSX)       # bzip2/lzma: no son de un XLSX normal

            total += info.file_size

            if total > MAX_XLSX_UNCOMPRESSED_SIZE:
                raise InvalidImportFile(MSG_UNSAFE_XLSX)

            if (
                info.file_size > MAX_XLSX_RATIO_ENTRY_SIZE
                and info.file_size > MAX_XLSX_COMPRESSION_RATIO * max(info.compress_size, 1)
            ):
                raise InvalidImportFile(MSG_UNSAFE_XLSX)

            if _SHEET_ENTRY.fullmatch(name):
                sheets += 1

        # Razon global frente al tamano del archivo recibido.
        if total > MAX_XLSX_COMPRESSION_RATIO * max(len(content), 1):
            raise InvalidImportFile(MSG_UNSAFE_XLSX)

        if sheets > MAX_SHEETS:
            raise InvalidImportFile(MSG_TOO_MANY_SHEETS)

        # Tiene que ser realmente un libro de Excel, no cualquier ZIP.
        if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
            raise InvalidImportFile()


def read_xlsx_limited(content: bytes) -> list[list]:
    inspect_xlsx_archive(content)

    workbook = None

    try:
        # read_only: no se carga el libro completo; data_only: nunca se evaluan formulas
        # (sin valor en cache la celda llega vacia). Con `defusedxml` instalado, openpyxl
        # tambien se protege de bombas de entidades XML.
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)

        if len(workbook.sheetnames) > MAX_SHEETS:
            raise InvalidImportFile(MSG_TOO_MANY_SHEETS)

        sheet = workbook.active

        # Ancho declarado por la hoja (su rango usado). Si pasa del limite se rechaza (un dato
        # en la columna XFD no puede ignorarse en silencio). Un rango usado que incluye
        # columnas vacias con formato mas alla de la 200 tambien se rechaza: hay que borrarlas.
        declared_columns = getattr(sheet, "max_column", None)

        if isinstance(declared_columns, int) and declared_columns > MAX_IMPORT_COLUMNS:
            raise InvalidImportFile(MSG_TOO_MANY_COLUMNS)

        collector = _RowCollector(count_raw_width=False)

        # `max_col` acota el ancho de cada fila aunque el XML MIENTA sobre su dimension (declare
        # menos de lo real); el bucle se corta en cuanto se supera cualquier limite (tambien
        # las filas vacias generadas por saltos de indice).
        for row in sheet.iter_rows(values_only=True, max_col=MAX_IMPORT_COLUMNS + 1):
            collector.add(row)

        return collector.rows

    except HTTPException:
        raise
    except Exception:  # noqa: BLE001  (xml invalido, hoja de graficos, KeyError, ...)
        raise InvalidImportFile()
    finally:
        if workbook is not None:
            try:
                workbook.close()
            except Exception:  # noqa: BLE001
                pass


# --- Punto de entrada unico ---------------------------------------------------------------


def parse_tabular_file(filename: str, content: bytes) -> tuple[list[str], list[list]]:
    """(encabezados, filas de datos) con todos los limites aplicados. Mismo resultado y mismos
    controles para preview-file, import-file e import-records."""

    lower = (filename or "").lower()

    if not lower.endswith(ALLOWED_EXTENSIONS):
        raise InvalidImportFile(MSG_UNSUPPORTED)

    if len(content) > MAX_IMPORT_FILE_SIZE:
        raise ImportFileTooLarge()

    rows = read_csv_limited(content) if lower.endswith(".csv") else read_xlsx_limited(content)

    if not rows:
        raise InvalidImportFile(MSG_EMPTY)

    headers = [str(h).strip() if h is not None else "" for h in rows[0]]

    return headers, rows[1:]

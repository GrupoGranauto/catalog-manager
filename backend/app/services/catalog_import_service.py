import datetime
import decimal
import io
import logging
import re
import uuid

from fastapi import HTTPException
from google.cloud import bigquery
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.services import bq_policy, catalog_type, catalog_vigencia, image_operations
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import build_job_config
from app.services import required_enforcement, required_observation
from app.services import hermosillo
from app.services import timestamp_source
from app.services import reference_guard
from app.services import historic_sync
from app.services import import_config
from app.services import reference_import
from app.services import reference_read, reference_view
from app.services.catalog_service import ALLOWED_FIELD_TYPES, INTERNAL_COLUMNS, CalculatedFieldNotImportable, catalog_service
from app.services.ftp_service import UnsafeFtpFilename, safe_filename
from app.services.tabular_file_service import parse_tabular_file
from app.utils.ops_events import emit_error
from app.utils.sql_identifiers import (
    is_reserved,
    quote_column,
    validate_new_field_name,
)

MAX_FIELD_NAME_LENGTH = 64

logger = logging.getLogger(__name__)


def sanitize_field_name(header: str, used_names: set[str]) -> str:
    """Propone un nombre valido para una columna del archivo (A-29).

    Solo es una PROPUESTA para la vista previa de la importacion: el resultado siempre cumple la politica de campos nuevos
    (letra inicial, A-Z 0-9 _, maximo 64) y nunca coincide con una columna interna ni una pseudocolumna de BigQuery; si
    colisiona con otro nombre o con uno reservado se le anade un sufijo numerico. Las cabeceras jamas llegan al SQL sin
    pasar por aqui y por validate_new_field_name."""

    name = re.sub(r"[^A-Za-z0-9_]+", "_", (header or "").strip().upper())
    name = name.strip("_")

    if not name:
        name = "CAMPO"

    if not name[0].isalpha():
        name = f"CAMPO_{name}"

    name = name[:MAX_FIELD_NAME_LENGTH].rstrip("_") or "CAMPO"

    base = name
    counter = 2

    # Los nombres reservados cuentan como usados (REGISTRO_ID -> REGISTRO_ID_2).
    while name in used_names or is_reserved(name):
        suffix = f"_{counter}"
        name = f"{base[:MAX_FIELD_NAME_LENGTH - len(suffix)]}{suffix}"
        counter += 1

    used_names.add(name)

    return validate_new_field_name(name)


def cell_to_text(value) -> str | None:
    if value is None:
        return None

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    if isinstance(value, datetime.datetime):
        # Una fecha de Excel trae hora 00:00:00: se guarda solo el dia. Si la
        # celda tiene hora de verdad, se conserva (columnas DATETIME/TIMESTAMP).
        if value.time() == datetime.time(0, 0):
            return value.strftime("%Y-%m-%d")

        return value.strftime("%Y-%m-%d %H:%M:%S")

    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d")

    text = str(value).strip()

    return text if text else None


MSG_CHUNK_FAILED = "no se pudo guardar"

# Limites de entrada (STRING 120 caracteres, INT64/NUMERIC 12 digitos): las mismas reglas y la misma funcion que el alta y la edicion manuales.
from app.services.field_limits import measure as exceeded_limit, limit_reason as limit_reason_text


def chunk_error_message(error: Exception) -> str:
    """Texto que ve el usuario cuando falla el guardado de un lote de filas (A-10).

    La importacion es tolerante: un lote que falla se informa fila por fila y el resto sigue.
    El mensaje de BigQuery (SQL, tablas, bytes, detalles del job) NUNCA se devuelve: va al log
    con su traceback. Solo el rechazo por presupuesto (A-09) tiene mensaje propio, que es seguro."""

    if isinstance(error, bq_policy.QueryBudgetExceeded):
        return error.detail

    logger.error("Fallo al guardar un lote de la importacion (%s)", type(error).__name__, exc_info=error)
    emit_error(error, resource_type="bigquery")

    return MSG_CHUNK_FAILED


def parse_exact_int(text: str) -> int | None:
    """Entero exacto (sin pasar por float, que pierde precision con mas de ~15
    digitos). Acepta '123', '-5', '123.0' y '1e3'; None si no es entero."""

    try:
        return int(text)
    except ValueError:
        pass

    try:
        number = decimal.Decimal(text)
    except decimal.InvalidOperation:
        return None

    if not number.is_finite() or number != number.to_integral_value():
        return None

    return int(number)


def temporal_part(value) -> str | None:
    """Una fecha y hora como texto unico, venga del archivo ("...T10:00") o de BigQuery (con zona UTC en TIMESTAMP). None si no se puede leer."""

    if not isinstance(value, datetime.datetime):
        try:
            value = datetime.datetime.fromisoformat(str(value).strip())
        except ValueError:
            return None

    if value.tzinfo is not None:
        value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)

    return value.isoformat(sep=" ")


def key_part(value, field_type: str) -> str:
    """Texto comparable de un valor de clave: los numeros se comparan por valor
    (1.50 == 1.5), el resto sin importar mayusculas ni espacios."""

    if field_type.upper() in ("INT64", "NUMERIC"):
        try:
            return format(decimal.Decimal(str(value).strip()).normalize(), "f")
        except decimal.InvalidOperation:
            pass

    if field_type.upper() in ("DATETIME", "TIMESTAMP"):
        moment = temporal_part(value)

        if moment is not None:
            return moment

    return str(value).strip().lower()


def lookup_existing_keys(
    *,
    catalog: dict,
    table_ref: str,
    fields: list[dict],
    field_names: list[str],
    key_indexes: list[int],
    valid_rows: list,
    inactive: set | None = None,
) -> dict[tuple, str]:
    """registro_id existente por clave, SOLO para las claves presentes en el archivo.

    Antes: `SELECT registro_id, claves FROM tabla` y todo el resultado a un dict en memoria
    (un millon de filas para importar cincuenta). Ahora:

    1. se toman las claves distintas del archivo (las repetidas dentro del archivo se detectan
       despues, en memoria, sin consultas);
    2. se consultan por LOTES de DUPLICATE_BATCH_SIZE claves con `col IN UNNEST(@parametro)`
       por cada columna clave (parametros tipados; nada se concatena al SQL);
    3. la consulta devuelve un SUPERCONJUNTO (con claves compuestas, el producto de los
       valores del lote) y aqui se vuelve a aplicar exactamente key_part() sobre cada fila: el
       resultado es el mismo de siempre, pero solo pasan por memoria las filas candidatas.

    Para texto se compara LOWER(TRIM(col)) con el valor normalizado por key_part; para numeros,
    fechas y Si/No, igualdad tipada (1.50 = 1.5).
    """

    wanted: dict[tuple, list] = {}

    for _, parsed in valid_rows:
        if any(parsed[i][0] is None for i in key_indexes):
            continue

        key = tuple(key_part(parsed[i][0], fields[i]["tipo"]) for i in key_indexes)
        wanted.setdefault(key, [parsed[i] for i in key_indexes])

    existing: dict[tuple, str] = {}

    if not wanted:
        return existing

    key_names = [field_names[i] for i in key_indexes]
    key_columns = [quote_column(name) for name in key_names]
    entries = list(wanted.items())
    batch_size = bq_policy.DUPLICATE_BATCH_SIZE

    for start in range(0, len(entries), batch_size):
        batch = entries[start:start + batch_size]
        params = []
        conditions = []

        for position, (column_name, index) in enumerate(zip(key_columns, key_indexes)):
            bq_type = batch[0][1][position][1]
            name = f"k{position}"

            if bq_type == "STRING":
                values = sorted({key[position] for key, _ in batch})
                conditions.append(f"LOWER(TRIM(CAST({column_name} AS STRING))) IN UNNEST(@{name})")
            else:
                seen, values = set(), []

                for key, typed in batch:
                    typed_value = typed[position][0]

                    if key[position] not in seen:
                        seen.add(key[position])
                        values.append(typed_value)

                conditions.append(f"{column_name} IN UNNEST(@{name})")

            params.append(bigquery.ArrayQueryParameter(name, bq_type, values))

        sql = (
            f"SELECT registro_id, {', '.join(key_columns)}{', `_activo`' if inactive is not None else ''} "
            f"FROM `{table_ref}` "
            f"WHERE {' AND '.join(conditions)}"
        )

        config = build_job_config(
            bq_policy.OP_DUPLICATES,
            query_parameters=params,
            organization_id=catalog.get("organizacion_id"),
            catalog_id=catalog.get("catalogo_id"),
        )

        for row in bigquery_service.client.query(sql, job_config=config).result():
            parts = [row[c] for c in key_names]

            if any(p is None for p in parts):
                continue

            key = tuple(key_part(p, fields[i]["tipo"]) for p, i in zip(parts, key_indexes))

            if key in wanted:
                existing.setdefault(key, row["registro_id"])

                if inactive is not None and row["_activo"] is False:
                    inactive.add(row["registro_id"])

    return existing


def parse_file(filename: str, content: bytes):
    """(encabezados, filas). Punto UNICO de lectura de archivos tabulares: preview-file,
    import-file e import-records pasan por aqui, asi que comparten los mismos controles
    (tamano, filas, columnas, ZIP/XLSX seguro). Ver tabular_file_service (A-08)."""

    return parse_tabular_file(filename, content)


def cast_value(text: str | None, field_type: str):
    """Devuelve (valor_para_bigquery, tipo_bigquery) segun el tipo elegido."""

    field_type = field_type.upper()

    if field_type == "IMAGEN":
        bq_type = "STRING"
    else:
        bq_type = field_type

    if text is None:
        return None, bq_type

    if field_type == "IMAGEN":
        # Un campo IMAGEN solo guarda nombres de archivo validos (nunca rutas);
        # en esta importacion tolerante, un valor no valido queda en NULL.
        try:
            return safe_filename(text), bq_type
        except UnsafeFtpFilename:
            return None, bq_type

    if field_type == "INT64":
        exact = parse_exact_int(text)

        if exact is not None:
            return exact, bq_type

        try:
            # Comportamiento previo para valores con decimales: se trunca.
            return int(float(text)), bq_type
        except (ValueError, OverflowError):              # «inf»/«Infinity»: int(float(...)) lanza OverflowError (antes terminaba en 500)
            return None, bq_type

    if field_type == "NUMERIC":
        try:
            number = decimal.Decimal(text)
        except decimal.InvalidOperation:
            return None, bq_type

        # NaN/Infinity no caben en NUMERIC: BigQuery rechazaria el parametro y la importacion terminaria en 500.
        return (number if number.is_finite() else None), bq_type

    if field_type == "BOOL":
        return text.strip().upper() in ("TRUE", "1", "SI", "SÍ", "YES"), bq_type

    if field_type == "TIMESTAMP":
        # MOT-03: misma regla que la validacion estricta; un valor que no se lee se envia tal cual (BigQuery lo rechazara, como antes).
        try:
            return hermosillo.read_timestamp(text).isoformat(sep=" "), bq_type
        except ValueError:
            return text, bq_type

    # STRING, DATE, DATETIME, IMAGEN: BigQuery recibe el texto
    # y lo interpreta segun el tipo del parametro.
    return text, bq_type


MAX_HISTORIC_IMPORT_ROWS = 5000        # una sola transaccion todo-o-nada: un tope menor que el de la importacion normal
SYNC_DETAIL_ROWS = 300                  # filas del detalle que se devuelven al revisar una actualizacion
RESERVED_HEADERS = frozenset({"ENTIDAD_ID", "VERSION", "VIGENCIA_DESDE", "VIGENCIA_HASTA", "REGISTRO_ID", "FECHA_CREACION", "FECHA_ACTUALIZACION", "CREADO_POR", "ACTUALIZADO_POR"})


def normalize_header(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]+", "_", (value or "").strip().upper())
    return name.strip("_")


def timestamp_columns(fields: list[dict], column_of_field: list) -> dict[int, str]:
    """{indice de columna del archivo: nombre del campo} de los campos TIMESTAMP con columna asignada (MOT-03)."""

    return {index: field["nombre_campo"] for field, index in zip(fields, column_of_field)
            if index is not None and str(field["tipo"]).upper() == "TIMESTAMP"}


def with_source_notice(summary: dict, source: dict | None) -> dict:
    """La vista previa dice en que zona se leyeron las fechas sin desfase (la del archivo o la declarada): nada se convierte sin avisar."""

    if source:
        summary["zona_origen"] = source

    return summary


def parse_value_strict(text: str, field_type: str):
    """Valida y convierte; lanza ValueError con un mensaje legible."""

    field_type = field_type.upper()

    if field_type == "STRING":
        exceeded = exceeded_limit("STRING", text)

        if exceeded:
            raise ValueError(limit_reason_text(exceeded[0]))

        return text, "STRING"

    if field_type == "IMAGEN":
        # Un campo IMAGEN solo guarda nombres de archivo validos (nunca rutas).
        try:
            return safe_filename(text), "STRING"
        except UnsafeFtpFilename:
            raise ValueError(
                "nombre de archivo no permitido (solo letras, numeros, _ y -, "
                "con extension .jpg, .jpeg, .png o .webp)"
            )

    if field_type == "INT64":
        exact = parse_exact_int(text)

        if exact is None:
            raise ValueError(f"'{text}' no es un entero")

        exceeded = exceeded_limit("INT64", exact)

        if exceeded:
            raise ValueError(limit_reason_text(exceeded[0]))

        return exact, "INT64"

    if field_type == "NUMERIC":
        try:
            number = decimal.Decimal(text)
        except decimal.InvalidOperation:
            raise ValueError(f"'{text}' no es un numero")

        if not number.is_finite():                       # NaN/Infinity: error de la fila, nunca un 500 de BigQuery
            raise ValueError(f"'{text}' no es un numero")

        exceeded = exceeded_limit("NUMERIC", number)

        if exceeded:
            raise ValueError(limit_reason_text(exceeded[0]))

        return number, "NUMERIC"

    if field_type == "BOOL":
        upper = text.strip().upper()

        if upper in ("TRUE", "1", "SI", "SÍ", "YES"):
            return True, "BOOL"

        if upper in ("FALSE", "0", "NO"):
            return False, "BOOL"

        raise ValueError(f"'{text}' no es un valor Si/No")

    if field_type == "DATE":
        # Una celda de Excel con fecha y hora en una columna DATE conserva
        # solo el dia (como antes de guardar la hora en DATETIME/TIMESTAMP).
        day = text[:10] if text[10:11] in (" ", "T") else text

        try:
            # Se envia en la forma canonica: Python admite variantes ("20240101") que BigQuery rechaza.
            return datetime.date.fromisoformat(day).isoformat(), "DATE"
        except ValueError:
            raise ValueError(f"'{text}' no es una fecha valida (usa AAAA-MM-DD)")

    if field_type in ("DATETIME", "TIMESTAMP"):
        try:
            moment = datetime.datetime.fromisoformat(text)
        except ValueError:
            moment = None

        # DATETIME no tiene zona horaria: con ella BigQuery rechazaria la fila al guardar.
        if moment is None or (field_type == "DATETIME" and moment.tzinfo is not None):
            raise ValueError(
                f"'{text}' no es una fecha y hora valida (usa AAAA-MM-DD HH:MM:SS)"
            )

        # Con segundos siempre (BigQuery no admite "2024-01-01 10:00"); DATETIME con "T" y TIMESTAMP con desfase pasado a UTC, que son las formas que la libreria tambien sabe releer.
        if field_type == "DATETIME":
            return moment.isoformat(), field_type

        # MOT-03: un TIMESTAMP sin zona es hora de Hermosillo; con `Z` o desfase explicito se respeta. Se envia SIEMPRE como instante UTC con zona (nada queda para que BigQuery lo asuma UTC).
        return hermosillo.read_timestamp(text).isoformat(sep=" "), field_type

    raise ValueError(f"Tipo no soportado: {field_type}")


TEMPLATE_HINTS = {
    "STRING": ("Texto", "Texto libre", "Texto de ejemplo"),
    "INT64": ("Número entero", "Sin decimales", "123"),
    "NUMERIC": ("Número decimal", "Usa punto decimal", "1250.50"),
    "BOOL": ("Sí / No", "Sí o No (también 1/0, TRUE/FALSE)", "Sí"),
    "DATE": ("Fecha", "AAAA-MM-DD", "2026-01-31"),
    "DATETIME": ("Fecha y hora", "AAAA-MM-DD HH:MM:SS", "2026-01-31 14:30:00"),
    "TIMESTAMP": ("Fecha y hora", "AAAA-MM-DD HH:MM:SS (hora de Hermosillo)", "2026-01-31 14:30:00"),
    "IMAGEN": ("Nombre de imagen", "Nombre del archivo de la foto", "foto.png"),
}


def match_columns(fields: list[dict], headers: list, naming_field: str, reference_names: frozenset = frozenset(), omittable: frozenset = frozenset()) -> list[int | None]:
    """Cada campo del catalogo, en orden, debe aparecer en el archivo con el mismo nombre (o etiqueta); solo los campos de imagen y el que nombra la imagen pueden omitirse. Devuelve, por campo, el indice
    de su columna (o None). Cabeceras que no coinciden -> 400 (mismo mensaje que la importacion de siempre). Compartida con la importacion historica."""


    def is_optional(field: dict) -> bool:
        return (
            field["tipo"].upper() == "IMAGEN"
            or field["nombre_campo"] in omittable          # historico automatico: la columna de fecha inicial es opcional
            or (
                naming_field != ""
                and normalize_header(field["nombre_campo"]) == naming_field
            )
        )

    # Cada campo del catalogo, en orden, debe aparecer en el archivo con el
    # mismo nombre; solo los campos de imagen pueden omitirse.
    column_of_field: list[int | None] = []
    pointer = 0
    problems = []
    # CAT-LOOKUP: nombres y etiquetas EXACTOS del catalogo (una cabecera que sea un campo real nunca se ignora).
    exact_names = {str(value).strip().casefold() for field in fields for value in import_config.header_names(field)}

    for field in fields:
        accepted = {normalize_header(name) for name in import_config.header_names(field)}

        if pointer < len(headers) and normalize_header(headers[pointer]) in accepted:
            column_of_field.append(pointer)
            pointer += 1

            # Tras un campo REFERENCIA se ignoran sus dos columnas derivadas de la exportacion (presentacion y estado): nunca escriben.
            if field["nombre_campo"] in reference_names:
                derived_names = import_config.header_names(field)        # el archivo puede venir con nombres o con etiquetas (solo etiquetas para VIEWER/EDITOR)
                derived = {header(name).casefold() for name in derived_names for header in (reference_view.presentation_header, reference_view.state_header)}

                while pointer < len(headers):
                    text = str(headers[pointer] or "").strip().casefold()

                    if text not in derived or text in exact_names:
                        break

                    derived.discard(text)
                    pointer += 1
        elif is_optional(field):
            column_of_field.append(None)
        else:
            found = f"'{headers[pointer]}'" if pointer < len(headers) else "nada (faltan columnas)"
            problems.append(
                f"Columna {pointer + 1}: se esperaba "
                f"'{field['nombre_campo']}' y el archivo trae {found}"
            )
            break

    if not problems and pointer < len(headers):
        problems.append(
            f"El archivo tiene columnas de mas desde la columna {pointer + 1} "
            f"('{headers[pointer]}')"
        )

    if problems:
        required_names = [f["nombre_campo"] for f in fields if not is_optional(f)]

        raise HTTPException(
            status_code=400,
            detail=(
                "Las cabeceras no coinciden con el catalogo (mismos nombres y "
                "mismo orden). " + problems[0]
                + f". Columnas esperadas: {', '.join(required_names)}."
            ),
        )

    return column_of_field


def parse_rows(fields: list[dict], column_of_field: list, data_rows) -> tuple[list, list[str], int]:
    """Valida y convierte las filas del archivo contra los campos (tipos estrictos, obligatorios). Devuelve (filas validas `(numero_de_fila, [(valor, tipo)])`, errores por fila, filas omitidas).
    Compartida con la importacion historica (que rechaza el lote completo si hay algun error)."""

    valid_rows = []
    errors = []
    skipped = 0

    for row_index, row in enumerate(data_rows, start=2):
        file_texts = [cell_to_text(v) for v in row]

        # Vacia = sin valor en las columnas que SI se importan (una columna descartada no convierte la fila en un registro vacio).
        if all(column is None or column >= len(file_texts) or file_texts[column] is None for column in column_of_field):
            continue

        parsed = []
        row_errors = []

        for field, column in zip(fields, column_of_field):
            text = (
                file_texts[column]
                if column is not None and column < len(file_texts)
                else None
            )

            if text is None:
                if field["obligatorio"] and column is not None:
                    row_errors.append(
                        f"{field['nombre_campo']}: es obligatorio"
                    )

                parsed.append((None, "STRING" if field["tipo"].upper() == "IMAGEN" else field["tipo"].upper()))
                continue

            try:
                parsed.append(parse_value_strict(text, field["tipo"]))
            except ValueError as error:
                row_errors.append(f"{field['nombre_campo']}: {error}")

        if row_errors:
            skipped += 1
            errors.append(f"Fila {row_index}: " + "; ".join(row_errors))
            continue

        valid_rows.append((row_index, parsed))

    return valid_rows, errors, skipped


def import_summary(*, insert: int, update: int = 0, duplicates: list | None = None, skipped: int = 0, errors: list | None = None, blocked: bool = False) -> dict:
    """Resultado de una vista previa: lo que haria la importacion con ese mismo archivo y configuracion. `bloqueado`: no se escribiria ninguna fila."""

    duplicates, errors = duplicates or [], errors or []

    return {
        "bloqueado": blocked,
        "registros_a_insertar": 0 if blocked else insert,
        "registros_a_actualizar": 0 if blocked else update,
        "duplicados_omitidos": len(duplicates),
        "filas_omitidas": skipped,
        "duplicados": duplicates[:100],
        "errores": errors[:100],
    }


def exact_part(value, field_type: str) -> str:
    """Comparacion EXACTA de un valor de clave (la que hace la transaccion historica): solo los numeros se comparan por valor."""

    if field_type.upper() in ("INT64", "NUMERIC"):
        return format(decimal.Decimal(str(value)).normalize(), "f")

    if field_type.upper() in ("DATETIME", "TIMESTAMP"):
        moment = temporal_part(value)

        if moment is not None:
            return moment

    return str(value)


def assert_photo_names(data_rows: list, column: int, field_name: str) -> None:
    """Con fotos compartidas, cada valor de la columna que nombra la imagen debe ser ya un nombre de archivo valido (o ir vacio)."""

    invalid = []

    for row_index, row in enumerate(data_rows, start=2):
        text = cell_to_text(row[column]) if column < len(row) else None

        if text is None or not text.strip():
            continue

        try:
            safe_filename(text.strip())
        except UnsafeFtpFilename:
            invalid.append(f"fila {row_index} «{text.strip()[:60]}»")

    if invalid:
        raise HTTPException(status_code=400, detail=(
            f"Para compartir fotos, {field_name} debe traer el nombre del archivo (letras, números, _ y -, con .jpg, .jpeg, .png o .webp). "
            f"{len(invalid)} fila(s) no lo cumplen: {', '.join(invalid[:5])}."
        ))


class CatalogImportService:

    def build_template(self, catalog: dict, fields: list[dict]) -> bytes:
        """Excel con la hoja 'Plantilla' (solo cabeceras, lista para llenar) y la
        hoja 'Guia' con el tipo, formato y un ejemplo de cada columna. El ejemplo
        va en otra hoja a proposito: si estuviera en la fila 2 de la plantilla,
        se importaria como un registro mas."""

        naming_field = normalize_header(catalog.get("campo_nombre_imagen") or "")

        def is_optional(field: dict) -> bool:
            return (
                field["tipo"].upper() == "IMAGEN"
                or (
                    naming_field != ""
                    and normalize_header(field["nombre_campo"]) == naming_field
                )
            )

        # Los campos calculados no son de entrada: no van en la plantilla (import_records_into_catalog rechaza un archivo que los traiga).
        calculated = [f for f in fields if f.get("calculado")]
        fields = [f for f in fields if not f.get("calculado")]

        # Mismas columnas que acepta import_records_into_catalog: los campos de
        # imagen son opcionales, asi que no se incluyen en la plantilla.
        columns = [f for f in fields if not is_optional(f)]
        omitted = [f for f in fields if is_optional(f)]

        workbook = Workbook()
        workbook.properties.keywords = timestamp_source.MARKER          # MOT-03: las fechas y horas sin zona de la plantilla son de Hermosillo (asi lo indica la Guia)
        sheet = workbook.active
        sheet.title = "Plantilla"

        header_fill = PatternFill("solid", fgColor="111827")
        header_font = Font(bold=True, color="FFFFFF")

        for index, field in enumerate(columns, start=1):
            tipo = field["tipo"].upper()
            _, fmt, example = TEMPLATE_HINTS.get(tipo, TEMPLATE_HINTS["STRING"])

            cell = sheet.cell(row=1, column=index, value=field["nombre_campo"])
            cell.fill = header_fill
            cell.font = header_font
            cell.comment = Comment(
                f"{'Obligatorio' if field.get('obligatorio') else 'Opcional'} · "
                f"{fmt}\nEjemplo: {example}",
                "Catalog Manager",
            )

            letter = get_column_letter(index)
            sheet.column_dimensions[letter].width = max(
                16, len(field["nombre_campo"]) + 4
            )

            if tipo == "STRING":
                # Texto: conserva ceros a la izquierda en IDs como 00123.
                sheet.column_dimensions[letter].number_format = "@"

            if tipo == "BOOL":
                validation = DataValidation(
                    type="list", formula1='"Sí,No"', allow_blank=True
                )
                sheet.add_data_validation(validation)
                validation.add(f"{letter}2:{letter}5000")

        sheet.freeze_panes = "A2"

        guide = workbook.create_sheet("Guía")
        guide.append(["Columna", "Tipo", "Obligatorio", "Formato", "Ejemplo"])

        for cell in guide[1]:
            cell.fill = header_fill
            cell.font = header_font

        for field in columns:
            tipo = field["tipo"].upper()
            label, fmt, example = TEMPLATE_HINTS.get(tipo, TEMPLATE_HINTS["STRING"])

            guide.append(
                [
                    field["nombre_campo"],
                    label,
                    "Sí" if field.get("obligatorio") else "No",
                    fmt,
                    example,
                ]
            )

        # El ejemplo es texto fijo, pero se fuerza como texto por si alguno
        # empezara con = + @ (no ocurre hoy; evita formulas si cambian los ejemplos).
        for row in guide.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"

        for letter, width in zip("ABCDE", (26, 20, 14, 38, 24)):
            guide.column_dimensions[letter].width = width

        notes = [
            "",
            "Notas:",
            "- Llena la hoja 'Plantilla' a partir de la fila 2 y no cambies el nombre ni el orden de las cabeceras.",
            "- Esta hoja 'Guía' es solo de consulta; no se importa.",
        ]

        if omitted:
            notes.append(
                "- Columnas de imagen que NO van en la plantilla (opcionales): "
                + ", ".join(f["nombre_campo"] for f in omitted)
                + "."
            )

        if calculated:
            notes.append(
                "- Campos calculados (se generan automaticamente; NO los incluyas en el archivo, la importacion lo rechaza): "
                + ", ".join(f["nombre_campo"] for f in calculated)
                + "."
            )

        for note in notes:
            guide.append([note])

        buffer = io.BytesIO()
        workbook.save(buffer)

        return buffer.getvalue()

    def sync_historic_catalog(
        self, catalog_id: str, filename: str, content: bytes, user: str, effective_date: str | None, mapping: dict | None,
        dry_run: bool = False, source_zone: str | None = None, leave_column: int | None = None, close_absent: str = "",
    ) -> dict:
        """Actualiza un catalogo HISTORICO contra un archivo: altas, nuevas vigencias, correcciones, bajas y reingresos (reglas en `historic_sync`). `dry_run`: solo dice que haria."""

        from app.services.temporal_service import parse_date, temporal_service

        rejection = catalog_vigencia.TemporalRejection
        catalog = catalog_service.get_catalog(catalog_id)

        if not catalog_vigencia.is_historic(catalog):
            raise HTTPException(status_code=400, detail="Actualizar con el archivo solo aplica a catalogos con historial por vigencia")

        image_operations.assert_importable(catalog_service.get_catalog_fields(catalog_id))

        if not catalog_service.table_exists(catalog_id):
            raise HTTPException(status_code=400, detail="La tabla fisica de este catalogo aun no existe. Creala primero.")

        ctx = temporal_service.context(catalog_id)
        fields = ctx["normal"]

        if not ctx["keys"]:
            raise rejection(catalog_vigencia.TEMPORAL_CONFIGURATION_INVALID, "El catálogo no tiene clave de negocio configurada: defínela antes de importar.")

        temporal_service.sync_guard_plan(ctx)          # lo que rechazaria la escritura se dice ya en la revision previa

        if mapping is None:
            raise HTTPException(status_code=400, detail="Asigna las columnas del archivo a los campos del catálogo.")

        try:
            effective = parse_date(effective_date, "fecha_efectiva")
        except HTTPException as error:
            raise rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha efectiva es obligatoria (AAAA-MM-DD).") from error

        if not catalog_vigencia.EFFECTIVE_DATE_MIN <= effective <= catalog_vigencia.EFFECTIVE_DATE_MAX:
            raise rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha efectiva está fuera del rango permitido.")

        names = [f["nombre_campo"] for f in fields]

        if close_absent not in ("", "*") and close_absent not in names:
            raise HTTPException(status_code=400, detail="El campo que limita las bajas no existe en este catálogo.")

        headers, data_rows = parse_file(filename, content)
        key_names = [f["nombre_campo"] for f in ctx["keys"]]
        column_of_field = import_config.resolve_mapping(fields, headers, mapping, set(key_names))

        if close_absent not in ("", "*") and column_of_field[names.index(close_absent)] is None:
            raise HTTPException(status_code=400, detail="El archivo debe traer la columna del campo que limita las bajas.")

        if leave_column is not None and not 0 <= leave_column < len(headers):
            raise HTTPException(status_code=400, detail="La columna de fecha de baja no existe en el archivo.")

        data_rows, source = timestamp_source.localize(data_rows, timestamp_columns(fields, column_of_field), filename, content, source_zone)

        # La fecha de baja viaja como una columna mas, con las mismas reglas de lectura que cualquier campo DATE.
        parse_fields = [*fields, {"nombre_campo": "fecha_baja", "tipo": "DATE", "obligatorio": False}]
        valid_rows, errors, _ = parse_rows(parse_fields, [*column_of_field, leave_column], data_rows)

        if errors or not valid_rows:
            failure = rejection(catalog_vigencia.TEMPORAL_IMPORT_INVALID_ROWS)
            failure.detail["errors"] = errors[:50]
            failure.detail["error_count"] = len(errors)
            raise failure

        if len(valid_rows) > MAX_HISTORIC_IMPORT_ROWS:
            raise rejection(catalog_vigencia.TEMPORAL_IMPORT_TOO_LARGE, f"{catalog_vigencia.MESSAGES[catalog_vigencia.TEMPORAL_IMPORT_TOO_LARGE]} (máximo {MAX_HISTORIC_IMPORT_ROWS}).")

        rows = []

        for row_index, parsed in valid_rows:
            values = {name: (value.strip() if isinstance(value, str) else value) for name, (value, _) in zip(names, parsed)}
            leave = parsed[len(names)][0]
            rows.append((row_index, values, historic_sync.as_date(leave)))

        label = next((name for name in names if name.upper() == "NOMBRE"), None)
        plan = historic_sync.plan_sync(
            fields=fields, provided={name for name, column in zip(names, column_of_field) if column is not None}, rows=rows, versions=temporal_service.all_versions(ctx),
            key_names=key_names, versioned_names=[f["nombre_campo"] for f in ctx["versioned"]], start_field=catalog.get("campo_fecha_inicio"),
            effective=effective, close_absent=close_absent, label_field=label,
        )

        if plan["problems"]:
            failure = rejection(catalog_vigencia.TEMPORAL_IMPORT_INVALID_ROWS)
            failure.detail["errors"] = plan["problems"][:50]
            failure.detail["error_count"] = len(plan["problems"])
            raise failure

        counts = plan["counts"]
        updated = counts[historic_sync.CHANGE] + counts[historic_sync.FIX] + counts[historic_sync.REJOIN] + counts[historic_sync.CLOSE]
        detail = {"cuentas": counts, "filas": plan["details"][:SYNC_DETAIL_ROWS], "total_filas_detalle": len(plan["details"])}

        if dry_run:
            summary = import_summary(insert=counts[historic_sync.NEW], update=updated)
            summary["sincronizacion"] = detail

            return with_source_notice(summary, source)

        temporal_service.sync_entities(ctx, plan, user)

        return with_source_notice({
            "status": "ok",
            "message": "Actualizacion terminada",
            "modo_vigencia": catalog_vigencia.MODE_HISTORIC,
            "fecha_efectiva": effective.isoformat(),
            "registros_insertados": counts[historic_sync.NEW],
            "registros_actualizados": updated,
            "duplicados_omitidos": 0,
            "filas_omitidas": 0,
            "errores": [],
            "sincronizacion": detail,
        }, source)

    def import_historic_entities(
        self, catalog: dict, filename: str, content: bytes, user: str, key_fields: list[str] | None, on_duplicate: str, effective_date: str | None,
        mapping: dict | None = None, dry_run: bool = False, source_zone: str | None = None,
    ) -> dict:
        """Importacion inicial de un catalogo HISTORICO (H-C): solo crea entidades nuevas (`_version = 1`, `_vigencia_desde = fecha efectiva comun`, `_vigencia_hasta = NULL`), TODO O NADA y en una sola
        transaccion. Sin actualizacion, upsert ni reconstruccion de historia. Reutiliza la lectura, la coincidencia de cabeceras y la validacion de filas de la importacion normal."""

        from app.services.temporal_service import parse_date, temporal_service

        rejection = catalog_vigencia.TemporalRejection

        if on_duplicate != "skip" or key_fields:
            raise rejection(catalog_vigencia.TEMPORAL_IMPORT_NOT_SUPPORTED)

        start = catalog.get("campo_fecha_inicio")          # historico automatico: la fecha puede venir por fila; la comun es opcional (por omision, hoy)

        if effective_date in (None, "") and start:
            from app.services.temporal_service import today

            effective_date = today().isoformat()

        if effective_date in (None, ""):
            raise rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha efectiva es obligatoria para importar a un catálogo con historial por vigencia.")

        try:
            desde = parse_date(effective_date, "fecha_efectiva")
        except HTTPException as error:
            raise rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha efectiva debe tener formato AAAA-MM-DD.") from error

        if not catalog_vigencia.EFFECTIVE_DATE_MIN <= desde <= catalog_vigencia.EFFECTIVE_DATE_MAX:
            raise rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, "La fecha efectiva está fuera del rango permitido.")

        if not catalog_service.table_exists(catalog["catalogo_id"]):
            raise HTTPException(status_code=400, detail="La tabla fisica de este catalogo aun no existe. Creala primero.")

        ctx = temporal_service.context(catalog["catalogo_id"])
        fields = ctx["normal"]

        if not ctx["keys"]:
            raise rejection(catalog_vigencia.TEMPORAL_CONFIGURATION_INVALID, "El catálogo no tiene clave de negocio configurada: defínela antes de importar.")

        if any(str(f["tipo"]).upper() == "IMAGEN" for f in fields) and not catalog.get("permite_imagenes"):
            raise rejection(catalog_vigencia.TEMPORAL_IMAGES_NOT_SUPPORTED)

        headers, data_rows = parse_file(filename, content)
        known = {normalize_header(f[k]) for f in ctx["fields"] for k in ("nombre_campo", "etiqueta")}
        calculated = {}

        for field in ctx["fields"]:
            if field.get("calculado"):
                calculated[normalize_header(field["nombre_campo"])] = field["nombre_campo"]
                calculated[normalize_header(field["etiqueta"])] = field["nombre_campo"]

        reserved = sorted({str(h) for h in headers if normalize_header(h) in RESERVED_HEADERS and normalize_header(h) not in known})

        if reserved and mapping is None:
            raise rejection(catalog_vigencia.TEMPORAL_IMPORT_RESERVED_COLUMN, f"{catalog_vigencia.MESSAGES[catalog_vigencia.TEMPORAL_IMPORT_RESERVED_COLUMN]} ({', '.join(reserved)})")

        included = list(dict.fromkeys(calculated[normalize_header(h)] for h in headers if normalize_header(h) in calculated))

        if included and mapping is None:
            raise CalculatedFieldNotImportable(
                f"El archivo incluye columnas de campos calculados ({', '.join(included)}). Los campos calculados se generan automaticamente y no deben incluirse en el archivo: "
                "descarga la plantilla de importacion actualizada y usala."
            )

        if mapping is None:
            column_of_field = match_columns(fields, headers, "", reference_read.reference_names(catalog["catalogo_id"]), frozenset({start} if start else ()))
        else:
            column_of_field = import_config.resolve_mapping(fields, headers, mapping, self.mandatory_fields(catalog, fields))

        key_names = [f["nombre_campo"] for f in ctx["keys"]]
        names = [f["nombre_campo"] for f in fields]

        if any(column_of_field[names.index(name)] is None for name in key_names):
            raise rejection(catalog_vigencia.TEMPORAL_IMPORT_MISSING_KEY, "El archivo debe incluir las columnas de la clave de negocio.")

        data_rows, source = timestamp_source.localize(data_rows, timestamp_columns(fields, column_of_field), filename, content, source_zone)          # MOT-03: antes de escribir
        valid_rows, errors, _ = parse_rows(fields, column_of_field, data_rows)
        if not dry_run:
            required_observation.observe_rows("historic_import", catalog["catalogo_id"], fields, column_of_field, data_rows)        # E1: solo registra

        if errors or not valid_rows:
            failure = rejection(catalog_vigencia.TEMPORAL_IMPORT_INVALID_ROWS)
            failure.detail["errors"] = errors[:50]
            failure.detail["error_count"] = len(errors)
            raise failure

        if len(valid_rows) > MAX_HISTORIC_IMPORT_ROWS:
            raise rejection(catalog_vigencia.TEMPORAL_IMPORT_TOO_LARGE, f"{catalog_vigencia.MESSAGES[catalog_vigencia.TEMPORAL_IMPORT_TOO_LARGE]} (máximo {MAX_HISTORIC_IMPORT_ROWS}).")

        rows, row_numbers, seen, missing, repeated = [], [], {}, [], []

        for row_index, parsed in valid_rows:
            values = {f["nombre_campo"]: (v.strip() if isinstance(v, str) and f.get("clave_negocio") is True else v) for f, (v, _) in zip(fields, parsed)}
            key = tuple(values[name] for name in key_names)

            if any(part is None or part == "" for part in key):
                missing.append(row_index)
            elif key in seen:
                repeated.append(row_index)
            else:
                seen[key] = row_index
                rows.append(values)
                row_numbers.append(row_index)

        if missing:
            failure = rejection(catalog_vigencia.TEMPORAL_IMPORT_MISSING_KEY)
            failure.detail["rows"] = missing[:50]
            raise failure

        if repeated:
            failure = rejection(catalog_vigencia.TEMPORAL_IMPORT_DUPLICATE_KEY)
            failure.detail["rows"] = repeated[:50]
            raise failure

        dates = None

        if start:
            dates, invalid = [], []

            for row_index, values in zip(row_numbers, rows):
                own = values.get(start)

                try:
                    value = parse_date(own, start) if own not in (None, "") else desde
                except HTTPException:
                    value = None

                if value is None or not catalog_vigencia.EFFECTIVE_DATE_MIN <= value <= catalog_vigencia.EFFECTIVE_DATE_MAX:
                    invalid.append(row_index)
                    continue

                values[start] = value.isoformat()
                dates.append(value)

            if invalid:
                failure = rejection(catalog_vigencia.TEMPORAL_INVALID_EFFECTIVE_DATE, f"Hay filas con {start} no válida o fuera de rango.")
                failure.detail["rows"] = invalid[:50]
                raise failure

        if dry_run:
            temporal_service.import_entities(ctx, rows, desde, user, row_numbers=row_numbers, dry_run=True)
            self._assert_new_entities(catalog, ctx, rows, row_numbers)

            return with_source_notice(import_summary(insert=len(rows)), source)

        result = temporal_service.import_entities(ctx, rows, desde, user, row_numbers=row_numbers, **({"dates": dates} if dates is not None else {}))

        return with_source_notice({
            "status": "ok",
            "message": "Importacion terminada",
            "modo_vigencia": catalog_vigencia.MODE_HISTORIC,
            "fecha_efectiva": result["effective_date"],
            "registros_insertados": result["entities"],
            "registros_actualizados": 0,
            "duplicados_omitidos": 0,
            "filas_omitidas": 0,
            "errores": [],
        }, source)

    def import_records_into_catalog(
        self,
        catalog_id: str,
        filename: str,
        content: bytes,
        user: str,
        key_fields: list[str] | None = None,
        on_duplicate: str = "skip",
        effective_date: str | None = None,
        mapping: dict | None = None,
        dry_run: bool = False,
        source_zone: str | None = None,
        leave_column: int | None = None,
        close_absent: str = "",
    ) -> dict:
        if on_duplicate == "sync":
            return self.sync_historic_catalog(catalog_id, filename, content, user, effective_date, mapping, dry_run=dry_run, source_zone=source_zone, leave_column=leave_column, close_absent=close_absent)

        if on_duplicate not in ("skip", "update"):
            raise HTTPException(
                status_code=400,
                detail="on_duplicate debe ser 'skip' o 'update'",
            )

        catalog = catalog_service.get_catalog(catalog_id)
        image_operations.assert_importable(catalog_service.get_catalog_fields(catalog_id))          # D4

        # Catalogo con historial por vigencia (H-C): importacion inicial atomica de entidades NUEVAS con una fecha efectiva comun; no hay actualizacion ni upsert.
        if catalog_vigencia.is_historic(catalog):
            return self.import_historic_entities(catalog, filename, content, user, key_fields, on_duplicate, effective_date, mapping=mapping, dry_run=dry_run, source_zone=source_zone)

        if effective_date not in (None, ""):
            raise HTTPException(status_code=400, detail="La fecha efectiva solo aplica a catalogos con historial por vigencia")

        if not catalog_service.table_exists(catalog_id):
            raise HTTPException(
                status_code=400,
                detail="La tabla fisica de este catalogo aun no existe. Creala primero.",
            )

        all_fields = catalog_service.get_catalog_fields(catalog_id)

        # Un campo calculado NO es de entrada (se calcula en la vista): el archivo se compara solo contra los campos NORMALES, y un archivo que traiga una columna calculada,
        # o un campo calculado como clave de duplicados, se rechaza (400, calculated_field_not_importable); nunca se ignora ni se sobrescribe en silencio.
        fields = [field for field in all_fields if not field.get("calculado")]
        calculated_headers = {}

        for field in all_fields:
            if field.get("calculado"):
                calculated_headers[normalize_header(field["nombre_campo"])] = field["nombre_campo"]
                calculated_headers[normalize_header(field["etiqueta"])] = field["nombre_campo"]

        for key in key_fields or []:
            if normalize_header(key) in calculated_headers:
                raise CalculatedFieldNotImportable(
                    f"El campo calculado '{calculated_headers[normalize_header(key)]}' no puede usarse para detectar duplicados: se genera automaticamente."
                )
        headers, data_rows = parse_file(filename, content)

        included = list(dict.fromkeys(calculated_headers[normalize_header(h)] for h in headers if normalize_header(h) in calculated_headers))

        # Con mapeo explicito, una columna sin asignar se descarta a la vista de la persona; sin mapeo, el archivo debe venir limpio.
        if included and mapping is None:
            raise CalculatedFieldNotImportable(
                f"El archivo incluye columnas de campos calculados ({", ".join(included)}). Los campos calculados se generan automaticamente y no deben incluirse en el archivo: "
                "descarga la plantilla de importacion actualizada y usala."
            )

        if mapping is None:
            column_of_field = match_columns(fields, headers, normalize_header(catalog.get("campo_nombre_imagen") or ""), reference_read.reference_names(catalog_id))
        else:
            column_of_field = import_config.resolve_mapping(fields, headers, mapping, self.mandatory_fields(catalog, fields))

        project = catalog_service.validate_identifier(catalog["proyecto_bigquery"])
        dataset = catalog_service.validate_identifier(catalog["dataset_bigquery"])
        table = catalog_service.validate_identifier(catalog["tabla_bigquery"])

        field_names = [
            catalog_service.validate_identifier(f["nombre_campo"])
            for f in fields
        ]

        # Preflight de la carga masiva: la tabla fisica debe tener todas las columnas del INSERT; si no, 409 `table_out_of_sync` antes de leer una sola fila.
        catalog_service.assert_physical_columns(catalog, ["registro_id", *field_names, *INTERNAL_COLUMNS])

        columns_sql = ", ".join(
            ["`registro_id`"]
            + [quote_column(name) for name in field_names]
            + ["`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
        )

        data_rows, source = timestamp_source.localize(data_rows, timestamp_columns(fields, column_of_field), filename, content, source_zone)          # MOT-03: antes de escribir
        valid_rows, errors, skipped = parse_rows(fields, column_of_field, data_rows)

        # --- Deteccion de duplicados por campo(s) clave ---
        key_indexes = []

        for key in key_fields or []:
            matches = [
                i for i, f in enumerate(fields)
                if normalize_header(f["nombre_campo"]) == normalize_header(key)
            ]

            if not matches:
                raise HTTPException(
                    status_code=400,
                    detail=f"El campo clave '{key}' no existe en el catalogo",
                )

            index = matches[0]

            if column_of_field[index] is None:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"El campo clave '{fields[index]['nombre_campo']}' "
                        "debe venir en el archivo"
                    ),
                )

            key_indexes.append(index)

        existing_keys: dict[tuple, str] = {}
        # Vista previa de un catalogo que conserva bajas: se informa que filas apuntan a un registro inactivo (la transaccion real las rechaza).
        guard_plan = reference_guard.involved_plan(catalog)
        inactive: set | None = set() if dry_run and guard_plan is not None and guard_plan.guards_inactive else None

        if key_indexes:
            # A-09: ya no se lee la tabla completa. Solo se consultan las claves que trae el
            # archivo, por lotes (ver lookup_existing_keys).
            existing_keys = lookup_existing_keys(
                catalog=catalog,
                table_ref=f"{project}.{dataset}.{table}",
                fields=fields,
                field_names=field_names,
                key_indexes=key_indexes,
                valid_rows=valid_rows,
                **({"inactive": inactive} if inactive is not None else {}),
            )

        insert_rows = []
        update_rows = []
        duplicates = []
        seen_keys = set()
        # D2 (solo con REQUIRED_FIELD_ENFORCEMENT=on): un obligatorio cuya columna no viene en el archivo rechaza las filas NUEVAS; una fila que actualiza no lo toca.
        absent = "; ".join(f"{name}: es obligatorio" for name in required_enforcement.missing_columns(fields, column_of_field))

        for row_index, parsed in valid_rows:
            if not key_indexes:
                if absent:
                    skipped += 1
                    errors.append(f"Fila {row_index}: {absent}")
                    continue

                insert_rows.append((row_index, parsed))
                continue

            label = ", ".join(
                f"{fields[i]['nombre_campo']}={parsed[i][0]}"
                for i in key_indexes
            )

            if any(parsed[i][0] is None for i in key_indexes):
                skipped += 1
                errors.append(f"Fila {row_index}: el campo clave esta vacio")
                continue

            key = tuple(
                key_part(parsed[i][0], fields[i]["tipo"]) for i in key_indexes
            )

            if key in seen_keys:
                duplicates.append(
                    f"Fila {row_index}: repetida dentro del archivo ({label})"
                )
                continue

            seen_keys.add(key)

            if key in existing_keys:
                if on_duplicate == "update":
                    update_rows.append((row_index, existing_keys[key], parsed))
                else:
                    duplicates.append(f"Fila {row_index}: ya existe ({label})")
                continue

            if absent:
                skipped += 1
                errors.append(f"Fila {row_index}: {absent}")
                continue

            insert_rows.append((row_index, parsed))

        if dry_run:
            blocking = [] if guard_plan is None else self._guard_preview(guard_plan, fields, insert_rows, update_rows, inactive or set())

            return with_source_notice(import_summary(
                insert=len(insert_rows), update=len(update_rows), duplicates=duplicates, skipped=skipped,
                errors=blocking + errors, blocked=bool(blocking),
            ), source)

        # E1: solo registra. Las filas validas que actualizan o se omiten por duplicadas no crean registro.
        not_inserted = {row_index for row_index, _ in valid_rows} - {row_index for row_index, _ in insert_rows}
        required_observation.observe_rows("import_insert", catalog_id, fields, column_of_field, data_rows, skip_rows=not_inserted)

        # CAT-LOOKUP etapa 2: un catalogo con llave o referencias importa en UNA transaccion protegida (todo o nada respecto de las referencias).
        if guard_plan is not None:
            return with_source_notice(self._guarded_import(
                guard_plan, catalog, fields, field_names, column_of_field, insert_rows, update_rows, duplicates, errors, skipped, user,
            ), source)

        # --- Actualizacion de registros existentes (modo update) ---
        updated = 0
        present_indexes = [
            i for i, column in enumerate(column_of_field) if column is not None
        ]
        UPDATE_CHUNK = 50

        for chunk_start in range(0, len(update_rows), UPDATE_CHUNK):
            chunk = update_rows[chunk_start:chunk_start + UPDATE_CHUNK]

            statements = []
            params = [bigquery.ScalarQueryParameter("user", "STRING", user)]

            for r, (row_index, registro_id, parsed) in enumerate(chunk):
                sets = []

                for i in present_indexes:
                    value, bq_type = parsed[i]

                    # Una celda vacia nunca borra el dato que ya existe.
                    if value is None:
                        continue

                    p_name = f"u{r}_f{i}"
                    params.append(
                        bigquery.ScalarQueryParameter(p_name, bq_type, value)
                    )
                    sets.append(f"{quote_column(field_names[i])} = @{p_name}")

                sets.append("`fecha_actualizacion` = CURRENT_TIMESTAMP()")
                sets.append("`actualizado_por` = @user")

                rid_param = f"u{r}_id"
                params.append(
                    bigquery.ScalarQueryParameter(
                        rid_param, "STRING", registro_id
                    )
                )

                statements.append(
                    f"UPDATE `{project}.{dataset}.{table}` "
                    f"SET {', '.join(sets)} "
                    f"WHERE registro_id = @{rid_param};"
                )

            try:
                bigquery_service.client.query(
                    "\n".join(statements),
                    job_config=build_job_config(
                        bq_policy.OP_IMPORT_UPDATE, query_parameters=params, kind="dml",
                        organization_id=catalog.get("organizacion_id"), catalog_id=catalog.get("catalogo_id"),
                    ),
                ).result()
                updated += len(chunk)

            except Exception as error:
                message = chunk_error_message(error)

                for row_index, _, _ in chunk:
                    skipped += 1
                    errors.append(f"Fila {row_index}: {message}")

        inserted = 0
        CHUNK_SIZE = 200

        for chunk_start in range(0, len(insert_rows), CHUNK_SIZE):
            chunk = insert_rows[chunk_start:chunk_start + CHUNK_SIZE]

            value_tuples = []
            params = [bigquery.ScalarQueryParameter("user", "STRING", user)]

            for r, (row_index, parsed) in enumerate(chunk):
                rid_param = f"rid_{r}"

                params.append(
                    bigquery.ScalarQueryParameter(
                        rid_param, "STRING", str(uuid.uuid4())
                    )
                )

                col_params = [f"@{rid_param}"]

                for i, (value, bq_type) in enumerate(parsed):
                    p_name = f"r{r}_f{i}"
                    params.append(
                        bigquery.ScalarQueryParameter(p_name, bq_type, value)
                    )
                    col_params.append(f"@{p_name}")

                col_params.extend([
                    "CURRENT_TIMESTAMP()",
                    "CURRENT_TIMESTAMP()",
                    "@user",
                    "@user",
                ])

                value_tuples.append("(" + ", ".join(col_params) + ")")

            insert_query = f"""
            INSERT INTO `{project}.{dataset}.{table}`
            ({columns_sql})
            VALUES
            {", ".join(value_tuples)}
            """

            try:
                bigquery_service.client.query(
                    insert_query,
                    job_config=build_job_config(
                        bq_policy.OP_IMPORT_INSERT, query_parameters=params, kind="dml",
                        organization_id=catalog.get("organizacion_id"), catalog_id=catalog.get("catalogo_id"),
                    ),
                ).result()
                inserted += len(chunk)

            except Exception as error:
                message = chunk_error_message(error)

                for row_index, _ in chunk:
                    skipped += 1
                    errors.append(f"Fila {row_index}: {message}")

        return with_source_notice({
            "status": "ok",
            "message": "Importacion terminada",
            "registros_insertados": inserted,
            "registros_actualizados": updated,
            "duplicados_omitidos": len(duplicates),
            "filas_omitidas": skipped,
            "duplicados": duplicates[:100],
            "errores": errors[:100],
        }, source)

    def _guarded_import(self, plan, catalog, fields, field_names, column_of_field, insert_rows, update_rows, duplicates, errors, skipped, user) -> dict:
        """Importacion de un catalogo involucrado en referencias: normaliza la llave y las referencias, informa CADA fila con problema y no escribe nada si alguna falla;
        si todas cumplen, se cargan en un staging temporal y UPDATE e INSERT van en una sola transaccion bajo las tablas de control (CL-04, CL-13)."""

        plan_rows, rows, problems = self._guard_rows(plan, fields, insert_rows, update_rows)

        if problems:
            raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_IMPORT_REJECTED, errors=problems[:100], filas_rechazadas=len(problems))

        # ADR-LK-002: staging temporal + UNA transaccion (sin un parametro por celda).
        for item, (_, _, parsed, updating) in zip(rows, plan_rows):
            item["op"] = reference_import.UPDATE_OP if updating else reference_import.INSERT_OP
            item["values"] = [value for value, _ in parsed]

        if plan_rows:
            reference_import.protected_import(
                plan, rows, field_names=field_names, types=[bq_type for _, bq_type in plan_rows[0][2]],
                present=[i for i, column in enumerate(column_of_field) if column is not None], user=user,
                config_factory=lambda: build_job_config(bq_policy.OP_IMPORT_INSERT, kind="dml", organization_id=catalog.get("organizacion_id"), catalog_id=catalog.get("catalogo_id")),
            )

        return {
            "status": "ok",
            "message": "Importacion terminada",
            "registros_insertados": len(insert_rows),
            "registros_actualizados": len(update_rows),
            "duplicados_omitidos": len(duplicates),
            "filas_omitidas": skipped,
            "duplicados": duplicates[:100],
            "errores": errors[:100],
        }

    def _assert_new_entities(self, catalog: dict, ctx: dict, rows: list[dict], row_numbers: list[int]) -> None:
        """Vista previa historica: una clave que ya existe haria fallar todo el archivo. Una sola consulta por lote de claves."""

        keys = [(field["nombre_campo"], str(field["tipo"]).upper()) for field in ctx["keys"]]
        wanted = {tuple(exact_part(values[name], kind) for name, kind in keys): number for values, number in zip(rows, row_numbers)}
        found: set = set()
        entries = list(rows)

        for start in range(0, len(entries), bq_policy.DUPLICATE_BATCH_SIZE):
            batch = entries[start:start + bq_policy.DUPLICATE_BATCH_SIZE]
            conditions, params = [], []

            for position, (name, kind) in enumerate(keys):
                values = [value for value in dict.fromkeys(row[name] for row in batch)]
                bq_type = "STRING" if kind == "STRING" else kind
                conditions.append(f"{quote_column(name)} IN UNNEST(@k{position})")
                params.append(bigquery.ArrayQueryParameter(f"k{position}", bq_type, values))

            sql = f"SELECT {', '.join(quote_column(name) for name, _ in keys)} FROM {ctx['table']} WHERE {' AND '.join(conditions)}"
            config = build_job_config(
                bq_policy.OP_DUPLICATES, query_parameters=params,
                organization_id=catalog.get("organizacion_id"), catalog_id=catalog.get("catalogo_id"),
            )

            for row in bigquery_service.client.query(sql, job_config=config).result():
                key = tuple(exact_part(row[name], kind) for name, kind in keys)

                if key in wanted:
                    found.add(wanted[key])

        if found:
            failure = catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_ENTITY_EXISTS)
            failure.detail["rows"] = sorted(found)[:50]
            raise failure

    def preview_records(
        self, catalog_id: str, filename: str, content: bytes, user: str, mapping: dict | None = None,
        key_fields: list[str] | None = None, on_duplicate: str = "skip", effective_date: str | None = None, source_zone: str | None = None,
        leave_column: int | None = None, close_absent: str = "",
    ) -> dict:
        """Vista previa para un catalogo existente: columnas del archivo, campos destino y, con `mapping`, lo que haria la importacion (misma ruta de codigo, sin escribir)."""

        catalog = catalog_service.get_catalog(catalog_id)
        image_operations.assert_importable(catalog_service.get_catalog_fields(catalog_id))

        if not catalog_service.table_exists(catalog_id):
            raise HTTPException(status_code=400, detail="La tabla fisica de este catalogo aun no existe. Creala primero.")

        fields = [field for field in catalog_service.get_catalog_fields(catalog_id) if not field.get("calculado")]
        headers, data_rows = parse_file(filename, content)
        texts = [[cell_to_text(value) for value in row] for row in data_rows]
        filled = [row for row in texts if any(value is not None for value in row)]
        # Al actualizar un historico con el archivo solo la clave tiene que venir: lo que no viene se conserva.
        mandatory = ({f["nombre_campo"] for f in fields if f.get("clave_negocio") is True} if on_duplicate == "sync"
                     else self.mandatory_fields(catalog, fields))

        result = {
            "encabezados": [str(header or "").strip() for header in headers],
            "muestra": import_config.sample_rows(filled, len(headers)),
            "total_filas": len(filled),
            "campos": [
                {"nombre_campo": f["nombre_campo"], "etiqueta": f["etiqueta"], "tipo": str(f["tipo"]).upper(), "obligatorio": f["nombre_campo"] in mandatory}
                for f in fields
            ],
            "mapeo_sugerido": import_config.suggest_mapping(fields, headers, normalize_header),
        }

        if mapping is not None:
            result["validacion"] = self.import_records_into_catalog(
                catalog_id, filename, content, user, key_fields=key_fields, on_duplicate=on_duplicate,
                effective_date=effective_date, mapping=mapping, dry_run=True, source_zone=source_zone,
                **({"leave_column": leave_column, "close_absent": close_absent} if on_duplicate == "sync" else {}),
            )

        return result

    def _guard_rows(self, plan, fields, insert_rows, update_rows) -> tuple[list, list, list]:
        """Normaliza la llave y las referencias de cada fila (en memoria). La usan la vista previa y la importacion protegida."""

        index_of = {field["nombre_campo"]: index for index, field in enumerate(fields)}
        key_index = index_of.get(plan.key.nombre_campo) if plan.key is not None else None
        ref_indexes = [(ref, index_of[ref.nombre_campo]) for ref in plan.refs if ref.nombre_campo in index_of]
        problems, rows = [], []
        plan_rows = [(row_index, str(uuid.uuid4()), parsed, False) for row_index, parsed in insert_rows]
        plan_rows += [(row_index, registro_id, parsed, True) for row_index, registro_id, parsed in update_rows]

        for row_index, registro_id, parsed, updating in plan_rows:
            item = {"row": row_index, "registro_id": registro_id, "key": None, "refs": {}}

            # H-ORDEN: llave y referencias se revisan en el orden configurado de los campos.
            checked = [(plan.key, key_index)] if key_index is not None else []
            checked += ref_indexes

            try:
                for field, index in sorted(checked, key=lambda pair: pair[0].orden):
                    stored, norm = reference_guard.key_value(parsed[index][0], field.tipo)
                    parsed[index] = (stored, parsed[index][1])

                    if field is plan.key:
                        item["key"] = norm

                        if plan.key.declared and norm is None and not updating:
                            problems.append(f"Fila {row_index}: la llave de referencia {plan.key.nombre_campo} es obligatoria")
                    else:
                        item["refs"][field.campo_id] = norm

                        if norm is not None and field.origin.key_campo_id is None:
                            problems.append(f"Fila {row_index}: {field.nombre_campo} apunta a un catálogo sin llave de referencia declarada")
            except reference_guard.rk.ReferenceKeyRejection:
                problems.append(f"Fila {row_index}: valor de llave no válido")

            rows.append(item)

        return plan_rows, rows, problems

    def _guard_preview(self, plan, fields, insert_rows, update_rows, inactive: set) -> list[str]:
        """Comprobaciones de SOLO LECTURA que haria la importacion protegida (que es todo o nada): cualquier problema bloquea el archivo completo."""

        _, rows, problems = self._guard_rows(plan, fields, insert_rows, update_rows)

        if problems:
            return problems

        problems = [f"Fila {row['row']}: el registro está inactivo; la importación no lo modifica ni lo reactiva" for row in rows if row["registro_id"] in inactive]
        seen: dict = {}

        for row in rows:
            if row["key"] is None:
                continue

            first = seen.setdefault(row["key"], row["row"])

            if first != row["row"]:
                problems.append(f"Fila {row['row']}: la llave se repite en el archivo (fila {first})")

        return problems or reference_guard.import_problems(plan, rows)

    def mandatory_fields(self, catalog: dict, fields: list[dict]) -> set[str]:
        """Campos que un mapeo explicito no puede dejar sin columna: obligatorios (salvo imagen y fecha inicial automatica), clave de negocio, llave y referencias."""

        optional = {catalog.get("campo_fecha_inicio")}
        mandatory = {
            f["nombre_campo"] for f in fields
            if (f.get("obligatorio") and str(f["tipo"]).upper() != "IMAGEN" and f["nombre_campo"] not in optional) or f.get("clave_negocio") is True
        }
        plan = reference_guard.involved_plan(catalog)

        if plan is not None:
            if plan.key is not None and plan.key.declared:
                mandatory.add(plan.key.nombre_campo)

            mandatory.update(ref.nombre_campo for ref in plan.refs)

        return mandatory & {f["nombre_campo"] for f in fields}

    def preview_file(self, filename: str, content: bytes, columns: list | None = None, source_zone: str | None = None) -> dict:
        """Analiza un archivo SIN escribir nada: columnas con nombre y tipo propuestos y las primeras filas. Con `columns` valida ademas esa configuracion fila por fila."""

        headers, data_rows = parse_file(filename, content)
        texts = [[cell_to_text(value) for value in row] for row in data_rows]
        filled = [(number, row) for number, row in enumerate(texts, start=2) if any(value is not None for value in row)]
        labels = [str(header or "").strip() for header in headers]
        seen_headers = [normalize_header(label) for label in labels]

        used_names: set[str] = set()
        fields = []

        for index, header in enumerate(headers):
            values = [row[index] if index < len(row) else None for _, row in filled]
            fields.append({
                "indice": index,
                "nombre_campo": sanitize_field_name(header, used_names),
                "etiqueta_original": header,
                "tipo": import_config.detect_type(values),
                "duplicado": bool(seen_headers[index]) and seen_headers.count(seen_headers[index]) > 1,
                "vacios": sum(1 for value in values if value is None),
            })

        result = {
            "fields": fields,
            "total_filas": len(filled),
            "encabezados": labels,
            "muestra": import_config.sample_rows([row for _, row in filled], len(headers)),
        }

        if columns is not None:
            chosen = import_config.resolve_columns(headers, columns, ALLOWED_FIELD_TYPES)
            data_rows, source = timestamp_source.localize(
                data_rows, {item["indice"]: item["nombre_campo"] for item in chosen if item["tipo"] == "TIMESTAMP"}, filename, content, source_zone)
            valid, errors, skipped = self._configured_rows(chosen, data_rows)
            result["validacion"] = with_source_notice(import_summary(insert=len(valid), skipped=skipped, errors=errors), source)

        return result

    def _configured_rows(self, chosen: list[dict], data_rows) -> tuple[list, list[str], int]:
        """Filas de un catalogo nuevo con las columnas ELEGIDAS y validacion estricta por tipo: una fila con algun valor incompatible se omite entera (nunca se trunca ni se vacia)."""

        fields = [{"nombre_campo": item["nombre_campo"], "tipo": item["tipo"], "obligatorio": False} for item in chosen]

        return parse_rows(fields, [item["indice"] for item in chosen], data_rows)

    def import_from_file(
        self,
        organization_id: str,
        nombre: str,
        descripcion: str,
        tabla_bigquery: str,
        permite_imagenes: bool,
        campo_nombre_imagen: str | None,
        filename: str,
        content: bytes,
        user: str,
        field_types: dict[str, str] | None = None,
        carpeta_imagenes: str | None = None,
        dataset_bigquery: str | None = None,
        columns: list | None = None,
        source_zone: str | None = None,
        fotos_compartidas: bool = False,
    ) -> dict:
        headers, data_rows = parse_file(filename, content)

        used_names: set[str] = set()
        chosen = None

        if columns is None:
            field_names = [
                sanitize_field_name(header, used_names)
                for header in headers
            ]

            field_types = field_types or {}

            resolved_types = {}

            for name in field_names:
                tipo = str(field_types.get(name, "STRING")).upper()

                if tipo not in ALLOWED_FIELD_TYPES:
                    tipo = "STRING"

                resolved_types[name] = tipo
        else:
            # Importador avanzado: TODA la configuracion se valida antes de crear nada.
            chosen = import_config.resolve_columns(headers, columns, ALLOWED_FIELD_TYPES)
            field_names = [item["nombre_campo"] for item in chosen]
            resolved_types = {item["nombre_campo"]: item["tipo"] for item in chosen}
            used_names.update(field_names)

            if permite_imagenes and campo_nombre_imagen and campo_nombre_imagen.strip().upper() not in used_names:
                raise HTTPException(status_code=400, detail="El campo que nombra la imagen debe ser una de las columnas que se importan.")

        # MOT-03: la zona de las fechas sin desfase se comprueba ANTES de crear el catalogo (si no se sabe, no se crea nada).
        instant_columns = ({item["indice"]: item["nombre_campo"] for item in chosen if item["tipo"] == "TIMESTAMP"} if chosen is not None
                           else {index: name for index, name in enumerate(field_names) if resolved_types[name] == "TIMESTAMP"})
        data_rows, _ = timestamp_source.localize(data_rows, instant_columns, filename, content, source_zone)

        if chosen is None:
            timestamp_source.assert_readable(data_rows, instant_columns)

        # Fotos compartidas (opcion del catalogo que se esta creando): FOTO se llena con el valor de la columna que nombra la imagen, para que varias filas usen
        # el mismo archivo ya puesto en el almacenamiento. Se valida TODO antes de crear nada.
        photo_index = None

        if permite_imagenes and fotos_compartidas:
            wanted = (campo_nombre_imagen or "").strip().upper()

            if wanted not in field_names:
                raise HTTPException(status_code=400, detail="Para compartir fotos, el campo que nombra la imagen debe ser una de las columnas que se importan.")

            photo_index = field_names.index(wanted)
            assert_photo_names(data_rows, chosen[photo_index]["indice"] if chosen is not None else photo_index, wanted)

        catalog_result = catalog_service.create_catalog(
            organization_id=organization_id,
            nombre=nombre,
            descripcion=descripcion,
            tabla_bigquery=tabla_bigquery,
            permite_imagenes=permite_imagenes,
            campo_nombre_imagen=campo_nombre_imagen,
            user=user,
            carpeta_imagenes=carpeta_imagenes,
            # Crear desde archivo es SIEMPRE catalogo normal (v1): se fija aqui de forma explicita, no por el valor por omision.
            tipo_catalogo=catalog_type.TYPE_NORMAL,
            # Mismo resolver de dataset que la creacion manual (allowlist + barrera + existencia): no hay logica paralela.
            dataset_bigquery=dataset_bigquery,
            # El campo FOTO se crea justo debajo, evitando choques con las
            # columnas del archivo.
            create_image_field=False,
        )

        catalog_id = catalog_result["catalogo_id"]

        existing_fields = catalog_service.get_catalog_fields(catalog_id)
        existing_names = {
            f["nombre_campo"].upper() for f in existing_fields
        }
        next_orden = len(existing_fields) + 1

        created_fields = []

        if permite_imagenes:
            foto_name = sanitize_field_name("FOTO", used_names)

            catalog_service.create_catalog_field(
                catalog_id=catalog_id,
                nombre_campo=foto_name,
                etiqueta="Foto",
                tipo="IMAGEN",
                obligatorio=False,
                orden=next_orden,
                user=user,
                check_physical=False,          # catalogo recien creado: aun no tiene tabla fisica
                fresh_catalog=True,            # su id aun no es conocido por nadie mas: sin escritor concurrente posible (ver create_catalog_field)
            )

            existing_names.add(foto_name.upper())
            created_fields.append(foto_name)
            next_orden += 1

        for name in field_names:
            if name.upper() in existing_names:
                continue

            catalog_service.create_catalog_field(
                catalog_id=catalog_id,
                nombre_campo=name,
                etiqueta=name.replace("_", " ").title(),
                tipo=resolved_types[name],
                obligatorio=False,
                orden=next_orden,
                user=user,
                check_physical=False,          # catalogo recien creado: aun no tiene tabla fisica
                fresh_catalog=True,            # su id aun no es conocido por nadie mas: sin escritor concurrente posible (ver create_catalog_field)
            )

            existing_names.add(name.upper())
            created_fields.append(name)
            next_orden += 1

        table_result = catalog_service.create_physical_table(catalog_id)

        # Insercion masiva directa: el catalogo/campos ya se conocen,
        # no hace falta re-validar en cada fila como hace create_record.
        catalog = catalog_service.get_catalog(catalog_id)

        project = catalog_service.validate_identifier(
            catalog["proyecto_bigquery"]
        )
        dataset = catalog_service.validate_identifier(
            catalog["dataset_bigquery"]
        )
        table = catalog_service.validate_identifier(
            catalog["tabla_bigquery"]
        )

        data_field_names = [
            catalog_service.validate_identifier(name)
            for name in field_names
        ]

        column_types = [resolved_types[name] for name in field_names]

        if photo_index is not None:
            data_field_names.append(catalog_service.validate_identifier(foto_name))

        columns_sql = ", ".join(
            ["`registro_id`"]
            + [quote_column(name) for name in data_field_names]
            + ["`fecha_creacion`", "`fecha_actualizacion`", "`creado_por`", "`actualizado_por`"]
        )

        # Filtrar filas vacias antes de armar los lotes.
        valid_rows = []
        errors = []
        skipped = 0

        if chosen is not None:
            valid_rows, errors, skipped = self._configured_rows(chosen, data_rows)
            data_rows = []          # ya convertidas: el recorrido de abajo es el de la importacion sin configuracion

        for row_index, row in enumerate(data_rows, start=2):
            values = [cell_to_text(v) for v in row]

            while len(values) < len(field_names):
                values.append(None)

            values = values[:len(field_names)]

            if all(v is None for v in values):
                continue

            # Limites de entrada: una fila que los excede se omite y se informa fila por fila (como en la importacion a un catalogo existente); nunca se trunca.
            row_errors = []

            for name, column_type, raw_value in zip(field_names, column_types, values):
                exceeded = exceeded_limit(column_type, raw_value)

                if exceeded:
                    row_errors.append(f"{name}: {limit_reason_text(exceeded[0])}")

            if row_errors:
                skipped += 1
                errors.append(f"Fila {row_index}: " + "; ".join(row_errors))
                continue

            valid_rows.append((row_index, [cast_value(value, kind) for value, kind in zip(values, column_types)]))

        if photo_index is not None:
            valid_rows = [(row_index, [*values, cast_value(None if values[photo_index][0] is None else str(values[photo_index][0]).strip(), "IMAGEN")])
                          for row_index, values in valid_rows]

        inserted = 0

        CHUNK_SIZE = 200

        for chunk_start in range(0, len(valid_rows), CHUNK_SIZE):
            chunk = valid_rows[chunk_start:chunk_start + CHUNK_SIZE]

            value_tuples = []
            params = [
                bigquery.ScalarQueryParameter("user", "STRING", user)
            ]

            for r, (row_index, values) in enumerate(chunk):
                rid_param = f"rid_{r}"

                params.append(
                    bigquery.ScalarQueryParameter(
                        rid_param, "STRING", str(uuid.uuid4())
                    )
                )

                col_params = [f"@{rid_param}"]

                for i, (cast, bq_type) in enumerate(values):
                    p_name = f"r{r}_f{i}"

                    params.append(
                        bigquery.ScalarQueryParameter(p_name, bq_type, cast)
                    )

                    col_params.append(f"@{p_name}")

                col_params.extend([
                    "CURRENT_TIMESTAMP()",
                    "CURRENT_TIMESTAMP()",
                    "@user",
                    "@user",
                ])

                value_tuples.append("(" + ", ".join(col_params) + ")")

            insert_query = f"""
            INSERT INTO `{project}.{dataset}.{table}`
            ({columns_sql})
            VALUES
            {", ".join(value_tuples)}
            """

            job_config = build_job_config(
                bq_policy.OP_IMPORT_INSERT, query_parameters=params, kind="dml",
                organization_id=catalog.get("organizacion_id"), catalog_id=catalog.get("catalogo_id"),
            )

            try:
                bigquery_service.client.query(
                    insert_query, job_config=job_config
                ).result()
                inserted += len(chunk)

            except Exception as error:
                message = chunk_error_message(error)

                for row_index, _ in chunk:
                    errors.append(f"Fila {row_index}: {message}")

        return {
            "status": "ok",
            "message": "Catalogo importado correctamente",
            "catalogo_id": catalog_id,
            "campos_creados": created_fields,
            "registros_insertados": inserted,
            "filas_omitidas": skipped,
            "errores": errors,
            "table": table_result,
        }


catalog_import_service = CatalogImportService()

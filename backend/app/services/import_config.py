"""Configuracion del importador avanzado: deteccion de tipos, columnas elegidas al crear un catalogo y mapeo de columnas del archivo a campos existentes.

Todo es puro (en memoria, sin BigQuery) y se aplica igual en la vista previa y en la importacion."""

import contextlib
import contextvars
import datetime
import decimal
import re

from fastapi import HTTPException

from app.services.field_limits import measure as exceeded_limit
from app.utils.sql_identifiers import validate_new_field_name

# VIEWER/EDITOR solo conocen NOMBRES VISIBLES (etiquetas): las cabeceras de un archivo no se reconocen por el nombre fisico de la columna. La ruta lo activa con `visible_names_only`
# alrededor de la importacion; el contexto viaja al hilo que ejecuta la tarea. ADMIN y SUPER_ADMIN siguen aceptando nombre fisico o etiqueta.
_VISIBLE_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("import_visible_names_only", default=False)


@contextlib.contextmanager
def visible_names_only(enabled: bool):
    token = _VISIBLE_ONLY.set(bool(enabled))

    try:
        yield
    finally:
        _VISIBLE_ONLY.reset(token)


def header_names(field: dict) -> list[str]:
    """Textos con los que un archivo puede referirse a un campo: la etiqueta y, solo para quien conoce la estructura, el nombre fisico."""

    label = str(field.get("etiqueta") or "").strip() or str(field["nombre_campo"])

    return [label] if _VISIBLE_ONLY.get() else [str(field["nombre_campo"]), label]


SAMPLE_ROWS = 20
SAMPLE_TEXT = 100

# Sin ceros a la izquierda: "00123" es un codigo y debe quedar como texto.
_INTEGER = re.compile(r"-?(0|[1-9]\d*)")
_DECIMAL = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?")
# 1 / 0 quedan fuera a proposito: una columna de unos y ceros se propone como numero.
_BOOLEANS = frozenset({"TRUE", "FALSE", "SI", "SÍ", "NO", "YES"})


def _fits(kind: str, text: str) -> bool:
    if kind == "BOOL":
        return text.upper() in _BOOLEANS

    if kind == "INT64":
        return bool(_INTEGER.fullmatch(text)) and not exceeded_limit("INT64", int(text))

    if kind == "NUMERIC":
        return bool(_DECIMAL.fullmatch(text)) and not exceeded_limit("NUMERIC", decimal.Decimal(text))

    pattern, parse = (_DATE, datetime.date) if kind == "DATE" else (_DATETIME, datetime.datetime)

    if not pattern.fullmatch(text):
        return False

    try:
        parse.fromisoformat(text)
    except ValueError:
        return False

    return True


def detect_type(texts) -> str:
    """Tipo propuesto para una columna: el primero en el que caben TODOS sus valores no vacios; sin valores, texto."""

    values = [text for text in texts if text is not None]

    if values:
        for kind in ("BOOL", "INT64", "NUMERIC", "DATE", "DATETIME"):
            if all(_fits(kind, text) for text in values):
                return kind

    return "STRING"


def sample_rows(rows: list[list], width: int) -> list[list]:
    """Primeras filas (texto ya normalizado) para mostrar; los textos largos se acortan solo en pantalla."""

    shown = []

    for row in rows[:SAMPLE_ROWS]:
        cells = [value if value is None or len(value) <= SAMPLE_TEXT else value[:SAMPLE_TEXT] + "…" for value in row[:width]]
        shown.append(cells + [None] * (width - len(cells)))

    return shown


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _index(value, width: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < width:
        raise _bad("La configuración señala una columna que no está en el archivo. Vuelve a seleccionar el archivo.")

    return value


def resolve_columns(headers: list, columns: list, allowed_types) -> list[dict]:
    """Columnas ELEGIDAS para un catalogo nuevo, en el orden pedido: [{indice, nombre_campo, tipo}]. Lo que no venga aqui se descarta."""

    if not isinstance(columns, list) or not columns:
        raise _bad("Selecciona al menos una columna para importar.")

    chosen, used_indexes, used_names = [], set(), set()

    for item in columns:
        if not isinstance(item, dict):
            raise _bad("Parámetro columns no válido")

        index = _index(item.get("indice"), len(headers))
        raw = item.get("nombre_campo")
        name = raw.strip().upper() if isinstance(raw, str) else raw

        try:
            validate_new_field_name(name)
        except HTTPException as error:
            raise _bad(f"'{raw}': {error.detail}") from error

        if index in used_indexes:
            raise _bad("Una columna del archivo está seleccionada dos veces.")

        if name in used_names:
            raise _bad(f"El nombre de campo '{name}' está repetido.")

        kind = str(item.get("tipo") or "").upper()

        if kind not in allowed_types:
            raise _bad(f"Tipo no válido para '{name}'.")

        used_indexes.add(index)
        used_names.add(name)
        chosen.append({"indice": index, "nombre_campo": name, "tipo": kind})

    return chosen


def suggest_mapping(fields: list[dict], headers: list, normalize) -> dict:
    """Por campo, la UNICA columna cuyo encabezado coincide con su nombre o etiqueta; con cero o varias coincidencias queda sin asignar (no se adivina)."""

    mapping, used = {}, set()

    for field in fields:
        accepted = {normalize(name) for name in header_names(field)}
        found = [index for index, header in enumerate(headers) if index not in used and normalize(str(header or "")) in accepted]
        mapping[field["nombre_campo"]] = found[0] if len(found) == 1 else None

        if len(found) == 1:
            used.add(found[0])

    return mapping


def resolve_mapping(fields: list[dict], headers: list, mapping: dict, mandatory: set) -> list:
    """`{nombre_campo: indice | null}` -> indice de columna por campo, en el orden de `fields`. `mandatory`: campos que tienen que venir del archivo."""

    if not isinstance(mapping, dict):
        raise _bad("Parámetro mapping no válido")

    names = [field["nombre_campo"] for field in fields]
    unknown = sorted(set(mapping) - set(names))

    if unknown:
        raise _bad(f"No se puede asignar una columna a '{unknown[0]}': no es un campo capturable de este catálogo.")

    column_of_field, used = [], set()

    for name in names:
        value = mapping.get(name)

        if value is None:
            column_of_field.append(None)
            continue

        index = _index(value, len(headers))

        if index in used:
            raise _bad("Una columna del archivo está asignada a dos campos.")

        used.add(index)
        column_of_field.append(index)

    if not used:
        raise _bad("Asigna al menos una columna del archivo a un campo.")

    missing = [name for name, column in zip(names, column_of_field) if column is None and name in mandatory]

    if missing:
        raise _bad(f"Asigna una columna a los campos obligatorios: {', '.join(missing)}.")

    return column_of_field

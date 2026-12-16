"""A-29: UNICO lugar donde se validan y se citan los identificadores que entran en SQL dinamico de BigQuery.

Regla general:   IDENTIFICADORES -> gramatica estricta + citados siempre;   VALORES -> parametros de BigQuery (nunca concatenados).

BigQuery no admite parametros para nombres de proyecto / dataset / tabla / columna, asi que esas partes salen SOLO de:
  - metadata del servidor (`catalogos`, `organizaciones`, `catalogos_campos`), nunca del cliente; y
  - este modulo, que valida CADA componente por separado (nunca el texto completo `p.d.t`) y los cita con comillas invertidas.

Politica de nombres de campos NUEVOS (crear campo, crear catalogo, importar desde archivo):
  - ASCII, empieza con letra, luego letras / digitos / guion bajo, maximo 64 caracteres (nada de espacios, puntos, guiones,
    comillas, comentarios, saltos de linea, acentos ni caracteres de control: no se "sanean" en silencio, se rechazan con 400);
  - la comparacion de duplicados y de reservados es SIN distinguir mayusculas (BigQuery tampoco las distingue);
  - no pueden coincidir con las columnas internas de Catalog Manager ni con pseudocolumnas de BigQuery. Como todo nombre
    nuevo empieza con una letra, `_PARTITIONTIME`, `_TABLE_SUFFIX`... ya quedan fuera por gramatica; se listan ademas.
Palabras clave de SQL (SELECT, FROM, GROUP...) NO se rechazan: como todo identificador se cita con comillas invertidas y su
gramatica no permite cerrar el identificador, son inofensivas; mantener una lista gigante seria fragil.

Los campos LEGACY (ya existentes) conservan la regla anterior de operacion (letras, digitos, `_` y `-`): se pueden listar, leer,
actualizar y exportar, pero ese patron no se puede volver a crear. El inventario real (2026-10-22) no tiene ninguno fuera de la
politica nueva.
"""

import re

from fastapi import HTTPException

# --- nombres de campo ---------------------------------------------------------------------------------

FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}", re.ASCII)
LEGACY_COLUMN = re.compile(r"[A-Za-z0-9_-]{1,300}", re.ASCII)       # lo que el sistema ya aceptaba para operar
RESOURCE_PART = re.compile(r"[A-Za-z0-9_-]{1,1024}", re.ASCII)       # proyecto / dataset / tabla (un componente)

# Columnas fisicas que Catalog Manager crea y usa en TODA tabla de catalogo (create_physical_table / create_record / update_record).
INTERNAL_COLUMNS = ("registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")
# Pseudocolumnas / nombres especiales de BigQuery (tablas particionadas, comodines, externas y CDC).
BIGQUERY_PSEUDOCOLUMNS = (
    "_PARTITIONTIME", "_PARTITIONDATE", "_TABLE_SUFFIX", "_FILE_NAME", "_ROW_TIMESTAMP",
    "_CHANGE_TYPE", "_CHANGE_SEQUENCE_NUMBER", "_CHANGE_TIMESTAMP",
)
# Normal con «conservar bajas» (CAT-LOOKUP/Gestion): estado y fecha de baja. Empiezan con `_`, que un nombre de campo nunca puede usar.
RETENTION_DDL = (("_activo", "BOOL"), ("_fecha_baja", "DATE"))
RETENTION_COLUMNS = tuple(name for name, _ in RETENTION_DDL)
RESERVED_FIELD_NAMES = frozenset(name.upper() for name in INTERNAL_COLUMNS + BIGQUERY_PSEUDOCOLUMNS)

# Tipos permitidos de campo -> tipo SQL (allowlist unica; IMAGEN se guarda como nombre de archivo).
SQL_TYPES = {
    "STRING": "STRING",
    "INT64": "INT64",
    "NUMERIC": "NUMERIC",
    "BOOL": "BOOL",
    "DATE": "DATE",
    "DATETIME": "DATETIME",
    "TIMESTAMP": "TIMESTAMP",
    "IMAGEN": "STRING",
}

MSG_INVALID_FIELD = (
    "El nombre del campo no es válido: use solo letras, números y guion bajo, empiece con una letra y no pase de 64 caracteres."
)
MSG_RESERVED_FIELD = "El nombre del campo está reservado."


def canonical(name: str) -> str:
    """Representacion para comparar duplicados y reservados (BigQuery no distingue mayusculas en columnas)."""

    return name.upper()


def validate_new_field_name(name) -> str:
    """Nombre de un campo NUEVO. Lo devuelve sin cambios o lanza 400; nunca lo transforma."""

    if not isinstance(name, str) or not FIELD_NAME.fullmatch(name):
        raise HTTPException(status_code=400, detail=MSG_INVALID_FIELD)

    if canonical(name) in RESERVED_FIELD_NAMES:
        raise HTTPException(status_code=400, detail=MSG_RESERVED_FIELD)

    return name


def is_reserved(name: str) -> bool:
    return canonical(name) in RESERVED_FIELD_NAMES


def validate_column(name) -> str:
    """Nombre de una columna EXISTENTE (incluye legacy). Solo letras, digitos, `_` y `-`; no puede cerrar el identificador."""

    if not isinstance(name, str) or not LEGACY_COLUMN.fullmatch(name):
        raise HTTPException(status_code=400, detail=f"Identificador no valido: {name}")

    return name


def quote_column(name) -> str:
    """Columna citada con comillas invertidas, tras validarla (nunca `f"`{input}`"` sin validar)."""

    return f"`{validate_column(name)}`"


def validate_resource_part(value) -> str:
    """UN componente de proyecto / dataset / tabla."""

    if not isinstance(value, str) or not RESOURCE_PART.fullmatch(value):
        raise HTTPException(status_code=400, detail=f"Identificador no valido: {value}")

    return value


def table_ref(project, dataset, table) -> str:
    """`proyecto.dataset.tabla` validando cada componente por separado (un punto dentro de un componente se rechaza)."""

    return ".".join(validate_resource_part(part) for part in (project, dataset, table))


def sql_type(field_type) -> str:
    """Tipo de campo (allowlist) -> tipo SQL. Un tipo arbitrario nunca llega al SQL."""

    key = str(field_type).upper()

    if key not in SQL_TYPES:
        raise HTTPException(status_code=400, detail=f"Tipo no soportado: {key}")

    return SQL_TYPES[key]


# --- CAT-LOOKUP: tablas de control de integridad de referencias (§27) ----------------------------------
# Unico patron aceptado: `ref_ctl_c_<32 hex>` (catalogo) o `ref_ctl_o_<32 hex>` (organizacion), derivado del identificador INTERNO (UUID sin guiones), nunca del nombre visible.
# Cualquier otro nombre se rechaza ANTES de componer SQL.

REFERENCE_CONTROL_NAME = re.compile(r"ref_ctl_[co]_[0-9a-f]{32}", re.ASCII)
REFERENCE_CONTROL_PREFIXES = {"catalog": "ref_ctl_c_", "organization": "ref_ctl_o_"}


def reference_control_name(scope: str, identifier) -> str:
    """Nombre de la tabla de control de un catalogo (`scope="catalog"`) o de una organizacion (`scope="organization"`) a partir de su UUID. ValueError si no es un UUID canonico."""

    import uuid as _uuid

    if scope not in REFERENCE_CONTROL_PREFIXES or not isinstance(identifier, str):
        raise ValueError("Ambito o identificador de control no valido")

    try:
        parsed = _uuid.UUID(identifier)
    except ValueError:
        raise ValueError("El identificador de control debe ser un UUID") from None

    if str(parsed) != identifier.lower():
        raise ValueError("El identificador de control debe ser un UUID canonico")

    return validate_reference_control_name(REFERENCE_CONTROL_PREFIXES[scope] + parsed.hex)


def validate_reference_control_name(name) -> str:
    """Nombre de tabla de control ya compuesto: exactamente el patron estricto o ValueError."""

    if not isinstance(name, str) or not REFERENCE_CONTROL_NAME.fullmatch(name):
        raise ValueError("Nombre de tabla de control no valido")

    return name

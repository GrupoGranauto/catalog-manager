"""Modo de vigencia de un catalogo (`modo_vigencia`) y su configuracion (H-B de "Historico por vigencia"; ver docs/catalog-vigencia.md). Modulo PURO (salvo `HTTPException` para los rechazos
con codigo estable, como catalog_type): no consulta BigQuery.

  * `modo_vigencia` es ORTOGONAL a `tipo_catalogo`: `actual` (valor por omision; un catalogo sin valor, columna NULL o metadata anterior es `actual`) o `historico` (SCD2: una fila por version).
    Se decide al CREAR el catalogo y es inmutable (H9).
  * v1 NO habilita `objetivos` + `historico` ni `historico` + imagenes (el modelo sigue siendo ortogonal; solo se limita el alcance con un rechazo explicito).
  * Configuracion de un catalogo historico (H13): campos de CLAVE DE NEGOCIO (`clave_negocio`) y campos VERSIONADOS (`versionado`), marcados por campo. Se pueden fijar mientras no exista la tabla
    fisica; despues son inmutables en v1.

Los rechazos usan `detail = {"code", "message"}`.
"""

from collections.abc import Iterable, Mapping
from datetime import date

from fastapi import HTTPException

from app.services.temporal_versions import is_technical_column

MODE_ACTUAL = "actual"
MODE_HISTORIC = "historico"
MODES = (MODE_ACTUAL, MODE_HISTORIC)
DEFAULT_MODE = MODE_ACTUAL

# Rango de la fecha efectiva de una importacion inicial (evita errores de captura como 0001-01-01 o 2999-01-01).
EFFECTIVE_DATE_MIN = date(1990, 1, 1)
EFFECTIVE_DATE_MAX = date(2100, 12, 31)

TEMPORAL_MODE_INVALID = "TEMPORAL_MODE_INVALID"
TEMPORAL_OBJECTIVES_NOT_SUPPORTED = "TEMPORAL_OBJECTIVES_NOT_SUPPORTED"
TEMPORAL_IMAGES_NOT_SUPPORTED = "TEMPORAL_IMAGES_NOT_SUPPORTED"
TEMPORAL_CONFIGURATION_INVALID = "TEMPORAL_CONFIGURATION_INVALID"
TEMPORAL_CONFIGURATION_IMMUTABLE = "TEMPORAL_CONFIGURATION_IMMUTABLE"
TEMPORAL_NOT_HISTORIC = "TEMPORAL_NOT_HISTORIC"
TEMPORAL_ENTITY_NOT_FOUND = "TEMPORAL_ENTITY_NOT_FOUND"
TEMPORAL_ENTITY_EXISTS = "TEMPORAL_ENTITY_EXISTS"
TEMPORAL_VERSION_CONFLICT = "TEMPORAL_VERSION_CONFLICT"
TEMPORAL_VERSION_REQUIRED = "TEMPORAL_VERSION_REQUIRED"
TEMPORAL_INVALID_EFFECTIVE_DATE = "TEMPORAL_INVALID_EFFECTIVE_DATE"
TEMPORAL_ALREADY_CLOSED = "TEMPORAL_ALREADY_CLOSED"
TEMPORAL_ALREADY_OPEN = "TEMPORAL_ALREADY_OPEN"
TEMPORAL_DELETE_NOT_ALLOWED = "TEMPORAL_DELETE_NOT_ALLOWED"
TEMPORAL_RECORD_OPERATION_REQUIRED = "TEMPORAL_RECORD_OPERATION_REQUIRED"
TEMPORAL_KEY_CHANGE_NOT_ALLOWED = "TEMPORAL_KEY_CHANGE_NOT_ALLOWED"
TEMPORAL_IMPORT_NOT_SUPPORTED = "TEMPORAL_IMPORT_NOT_SUPPORTED"
TEMPORAL_IMPORT_DUPLICATE_KEY = "TEMPORAL_IMPORT_DUPLICATE_KEY"
TEMPORAL_IMPORT_RESERVED_COLUMN = "TEMPORAL_IMPORT_RESERVED_COLUMN"
TEMPORAL_IMPORT_MISSING_KEY = "TEMPORAL_IMPORT_MISSING_KEY"
TEMPORAL_IMPORT_INVALID_ROWS = "TEMPORAL_IMPORT_INVALID_ROWS"
TEMPORAL_IMPORT_TOO_LARGE = "TEMPORAL_IMPORT_TOO_LARGE"
TEMPORAL_EXPORT_MODE_INVALID = "TEMPORAL_EXPORT_MODE_INVALID"
TEMPORAL_INVARIANT_VIOLATION = "TEMPORAL_INVARIANT_VIOLATION"
TEMPORAL_SERIALIZATION_CONFLICT = "TEMPORAL_SERIALIZATION_CONFLICT"
TEMPORAL_VIEW_STALE = "TEMPORAL_VIEW_STALE"
TEMPORAL_INPUT_INVALID = "TEMPORAL_INPUT_INVALID"

MESSAGES = {
    TEMPORAL_MODE_INVALID: "El modo de vigencia no es válido. Usa «actual» o «historico».",
    TEMPORAL_OBJECTIVES_NOT_SUPPORTED: "Por ahora un catálogo de objetivos no puede tener historial por vigencia.",
    TEMPORAL_IMAGES_NOT_SUPPORTED: "Por ahora un catálogo con historial por vigencia no admite imágenes.",
    TEMPORAL_CONFIGURATION_INVALID: "La configuración de vigencia del catálogo no es válida.",
    TEMPORAL_CONFIGURATION_IMMUTABLE: "La configuración de vigencia no se puede cambiar después de crear la tabla.",
    TEMPORAL_NOT_HISTORIC: "Esta operación solo está disponible en catálogos con historial por vigencia.",
    TEMPORAL_ENTITY_NOT_FOUND: "No se encontró el registro indicado.",
    TEMPORAL_ENTITY_EXISTS: "Ya existe un registro con esa clave: usa una nueva vigencia o un reingreso.",
    TEMPORAL_VERSION_CONFLICT: "El registro cambió desde que lo cargaste. Recárgalo e inténtalo de nuevo.",
    TEMPORAL_VERSION_REQUIRED: "Este campo genera una nueva vigencia: usa «Cambiar asignación» o corrige el registro de forma explícita.",
    TEMPORAL_INVALID_EFFECTIVE_DATE: "La fecha efectiva no es válida para esta operación.",
    TEMPORAL_ALREADY_CLOSED: "El registro ya está dado de baja.",
    TEMPORAL_ALREADY_OPEN: "El registro ya está vigente.",
    TEMPORAL_DELETE_NOT_ALLOWED: "En un catálogo con historial por vigencia un registro no se elimina: se da de baja.",
    TEMPORAL_RECORD_OPERATION_REQUIRED: "En un catálogo con historial por vigencia usa la operación de historial correspondiente.",
    TEMPORAL_KEY_CHANGE_NOT_ALLOWED: "La clave de negocio no se puede modificar.",
    TEMPORAL_IMPORT_NOT_SUPPORTED: "Este modo de importación no está disponible en catálogos con historial por vigencia: solo se pueden crear registros nuevos con una fecha efectiva común.",
    TEMPORAL_IMPORT_DUPLICATE_KEY: "El archivo repite la clave de negocio en más de una fila. No se importó nada.",
    TEMPORAL_IMPORT_RESERVED_COLUMN: "El archivo incluye columnas de vigencia o internas que administra el sistema. Quítalas e inténtalo de nuevo.",
    TEMPORAL_IMPORT_MISSING_KEY: "Hay filas sin clave de negocio. No se importó nada.",
    TEMPORAL_IMPORT_INVALID_ROWS: "El archivo tiene filas no válidas o está vacío. No se importó nada.",
    TEMPORAL_IMPORT_TOO_LARGE: "El archivo supera el máximo de filas para importar a un catálogo con historial por vigencia.",
    TEMPORAL_EXPORT_MODE_INVALID: "El modo de exportación no es válido. Usa «actual» o «historico».",
    TEMPORAL_INVARIANT_VIOLATION: "La operación se canceló porque habría dejado el historial inconsistente.",
    TEMPORAL_SERIALIZATION_CONFLICT: "Hubo un conflicto de concurrencia al guardar. No se aplicó el cambio: inténtalo de nuevo.",
    TEMPORAL_VIEW_STALE: "La vista del estado vigente está desactualizada. Usa «Actualizar tabla».",
    TEMPORAL_INPUT_INVALID: "Los datos enviados no son válidos.",
}

# 400 = dato de entrada invalido; 404 = no existe; 409 = estado/concurrencia (incluida la serializacion del motor, reintentable a mano: misma convencion que FIELD_STRUCTURE_CONFLICT).
STATUS = {
    TEMPORAL_MODE_INVALID: 400,
    TEMPORAL_OBJECTIVES_NOT_SUPPORTED: 400,
    TEMPORAL_IMAGES_NOT_SUPPORTED: 400,
    TEMPORAL_CONFIGURATION_INVALID: 400,
    TEMPORAL_INVALID_EFFECTIVE_DATE: 400,
    TEMPORAL_KEY_CHANGE_NOT_ALLOWED: 400,
    TEMPORAL_INPUT_INVALID: 400,
    TEMPORAL_IMPORT_NOT_SUPPORTED: 400,
    TEMPORAL_IMPORT_DUPLICATE_KEY: 400,
    TEMPORAL_IMPORT_RESERVED_COLUMN: 400,
    TEMPORAL_IMPORT_MISSING_KEY: 400,
    TEMPORAL_IMPORT_INVALID_ROWS: 400,
    TEMPORAL_IMPORT_TOO_LARGE: 400,
    TEMPORAL_EXPORT_MODE_INVALID: 400,
    TEMPORAL_ENTITY_NOT_FOUND: 404,
}


class TemporalRejection(HTTPException):
    """Rechazo con codigo estable. `reason` (opcional) es el motivo estructurado del modulo puro (para auditoria/pruebas); el mensaje al usuario sale de `MESSAGES`."""

    def __init__(self, code: str, message: str | None = None, reason: str | None = None):
        detail = {"code": code, "message": message or MESSAGES[code]}

        if reason:
            detail["reason"] = reason

        super().__init__(status_code=STATUS.get(code, 409), detail=detail)
        self.code = code
        self.reason = reason


def validate_mode(value) -> str:
    """Modo canonico. `None` -> actual (clientes anteriores). Un valor que no sea texto `actual`/`historico` se rechaza: nunca se adivina."""

    if value is None:
        return DEFAULT_MODE

    if not isinstance(value, str) or value.strip().lower() not in MODES:
        raise TemporalRejection(TEMPORAL_MODE_INVALID)

    return value.strip().lower()


def effective_mode(catalog: Mapping | None) -> str:
    """Modo efectivo de una fila de metadata: NULL/ausente/desconocido (metadata anterior) -> actual. La lectura nunca se rompe por metadata anterior."""

    value = (catalog or {}).get("modo_vigencia")

    return value.strip().lower() if isinstance(value, str) and value.strip().lower() in MODES else DEFAULT_MODE


def is_historic(catalog: Mapping | None) -> bool:
    return effective_mode(catalog) == MODE_HISTORIC


def validate_creation(modo, tipo_catalogo, permite_imagenes) -> str:
    """Validacion de la CREACION (antes de tocar BigQuery o el FTPS). v1: `objetivos` + `historico` y `historico` + imagenes se rechazan de forma explicita."""

    mode = validate_mode(modo)

    if mode == MODE_HISTORIC:
        if str(tipo_catalogo or "").strip().lower() == "objetivos":
            raise TemporalRejection(TEMPORAL_OBJECTIVES_NOT_SUPPORTED)

        if bool(permite_imagenes):
            raise TemporalRejection(TEMPORAL_IMAGES_NOT_SUPPORTED)

    return mode


def _flag(field: Mapping, name: str) -> bool:
    return field.get(name) is True


def key_field_names(fields: Iterable[Mapping]) -> list[str]:
    return [f["nombre_campo"] for f in fields if f.get("activo", True) and _flag(f, "clave_negocio")]


def versioned_field_names(fields: Iterable[Mapping]) -> list[str]:
    return [f["nombre_campo"] for f in fields if f.get("activo", True) and _flag(f, "versionado")]


def configuration_problem(fields: Iterable[Mapping]) -> str | None:
    """Motivo (texto corto, no para el usuario final) por el que la configuracion de vigencia NO es valida, o None. Reglas (H13/H12/H3):
    al menos UNA clave de negocio; claves y versionados deben ser campos NORMALES activos (no calculados, no IMAGEN, no tecnicos); un campo no puede ser clave y versionado a la vez
    (cambiar la clave seria otra entidad, no una nueva vigencia)."""

    items = [f for f in fields if f.get("activo", True)]
    keys = [f for f in items if _flag(f, "clave_negocio")]
    versioned = [f for f in items if _flag(f, "versionado")]

    if not keys:
        return "falta al menos un campo de clave de negocio"

    for field in keys + versioned:
        if field.get("calculado") or isinstance(field.get("calculo"), dict):
            return f"el campo {field['nombre_campo']} es calculado"

        if str(field.get("tipo", "")).upper() == "IMAGEN":
            return f"el campo {field['nombre_campo']} es de imagen"

        if is_technical_column(field["nombre_campo"]):
            return f"el campo {field['nombre_campo']} es una columna tecnica reservada"

    if {f["nombre_campo"].upper() for f in keys} & {f["nombre_campo"].upper() for f in versioned}:
        return "un campo no puede ser clave de negocio y versionado a la vez"

    return None


def validate_configuration(fields: Iterable[Mapping]) -> None:
    """Rechaza (TEMPORAL_CONFIGURATION_INVALID) una configuracion invalida; el motivo va en `reason`."""

    problem = configuration_problem(list(fields))

    if problem is not None:
        raise TemporalRejection(TEMPORAL_CONFIGURATION_INVALID, f"{MESSAGES[TEMPORAL_CONFIGURATION_INVALID]} ({problem}).", reason=problem)


def reject_config_change_after_table(table_exists: bool) -> None:
    if table_exists:
        raise TemporalRejection(TEMPORAL_CONFIGURATION_IMMUTABLE)


def field_is_configuration(field: Mapping | None) -> bool:
    """El campo participa de la configuracion temporal (clave o versionado): no se elimina, desactiva ni cambia de tipo en un catalogo historico con tabla."""

    return field is not None and (_flag(field, "clave_negocio") or _flag(field, "versionado"))

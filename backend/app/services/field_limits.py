"""Limites globales de entrada de los campos DINAMICOS de un catalogo: la unica fuente de verdad para alta, edicion e importacion.

    STRING                  maximo STRING_MAX_LENGTH (60) caracteres
    INT64                   maximo NUMERIC_MAX_DIGITS (12) digitos
    NUMERIC                 maximo NUMERIC_MAX_DIGITS (12) digitos TOTALES (enteros + decimales)

Un TIMESTAMP que llega por la API (alta, edicion e historial) es un instante y debe traer zona: `Z` o desfase `+HH:MM` / `-HH:MM`. Sin zona BigQuery lo tomaria como UTC, 7 horas
distinto de lo que la importacion lee como Hermosillo. La importacion no pasa por aqui: resuelve su zona de origen antes (MOT-03). DATE y DATETIME son civiles y no cambian.

Los demas tipos (BOOL, DATE, DATETIME, IMAGEN) conservan sus validaciones. La regla vive en Catalog Manager: el esquema fisico de BigQuery no cambia. No se
aplica a identificadores, tokens, correos del sistema, rutas ni configuracion: solo a los valores de los campos editables de un catalogo.

Como se mide:
  * Caracteres: `len(str)` de Python (puntos de codigo Unicode), NUNCA bytes ("Jose Perez" y un texto con acentos o emoji se cuentan por caracter). No se trunca: se rechaza.
  * Digitos: de la representacion NUMERICA CANONICA. El signo y el punto no cuentan. Los ceros a la izquierda de la parte entera no cuentan (el valor guardado no los conserva);
    los decimales escritos si, ceros finales incluidos. `1234567890.12` = 12; `12345678901.12` = 13; `0.05` = 2; `000000000001` = 1. El frontend aplica
    exactamente esta definicion (lib/fieldLimits.ts) y ambos comparten los mismos casos de prueba.
  * Notacion cientifica: la API y la importacion ya aceptaban `1e3` (los archivos de Excel la usan); se conserva, pero el conteo se hace sobre el valor EXPANDIDO sin expandirlo en
    memoria: `1e999` tiene 1000 digitos y se rechaza. La interfaz manual no la acepta.

Mensajes funcionales (sin valores, sin esquema, sin SQL): el valor completo nunca se devuelve ni se registra; el log tecnico lleva solo campo y medida.
"""

import datetime
import decimal
import logging
import re

from fastapi import HTTPException

logger = logging.getLogger(__name__)

STRING_MAX_LENGTH = 120
NUMERIC_MAX_DIGITS = 12

LENGTH = "length"
DIGITS = "digits"

NUMERIC_TYPES = frozenset({"INT64", "NUMERIC"})

# Un entero de mas de 64 bits ya supera el maximo de digitos: no se convierte a texto (Python limita esa conversion y seria trabajo inutil).
_HUGE_INT_BITS = 64


def count_digits(number: decimal.Decimal) -> int | None:
    """Digitos de la representacion canonica de un Decimal finito (ver el docstring del modulo); None si no es finito. No expande exponentes."""

    if not number.is_finite():
        return None

    _, digits, exponent = number.as_tuple()

    if digits == (0,) or not any(digits):
        return max(-exponent, 0)                      # cero: solo cuentan los decimales escritos

    adjusted = exponent + len(digits) - 1             # posicion del primer digito significativo
    integer_digits = max(adjusted + 1, 0)
    fraction_digits = max(-exponent, 0)

    return integer_digits + fraction_digits


def _decimal_of(value) -> decimal.Decimal | None:
    """Decimal de un valor numerico (int, float, Decimal o texto); None si no es un numero valido o no se debe medir (bool, otros)."""

    if isinstance(value, bool) or value is None:
        return None

    if isinstance(value, decimal.Decimal):
        return value

    if isinstance(value, float):
        return decimal.Decimal(repr(value))           # repr = el decimal mas corto que reproduce el float (lo que escribio el usuario)

    if isinstance(value, str):
        try:
            return decimal.Decimal(value.strip())
        except decimal.InvalidOperation:
            return None

    return None


def measure(field_type, value) -> tuple[str, int] | None:
    """(clase, medida) si el valor EXCEDE el limite de su tipo; None si cumple, es nulo o el tipo no tiene limite."""

    kind = str(field_type or "").upper()

    if value is None or isinstance(value, bool):
        return None

    if kind == "STRING":
        if isinstance(value, str):
            text = value
        elif isinstance(value, (int, float, decimal.Decimal)):
            text = str(value)
        else:
            return None

        length = len(text)

        return (LENGTH, length) if length > STRING_MAX_LENGTH else None

    if kind in NUMERIC_TYPES:
        if isinstance(value, int):
            if abs(value).bit_length() > _HUGE_INT_BITS:
                return (DIGITS, NUMERIC_MAX_DIGITS + 1)

            digits = len(str(abs(value))) if value else 0
        else:
            number = _decimal_of(value)
            digits = count_digits(number) if number is not None else None

        if digits is not None and digits > NUMERIC_MAX_DIGITS:
            return (DIGITS, digits)

    return None


INTEGER_TYPES = frozenset({"INT64"})
DECIMAL_TYPES = frozenset({"NUMERIC", "BIGNUMERIC", "FLOAT64"})
NOT_A_NUMBER = "not_a_number"
NOT_AN_INTEGER = "not_an_integer"


def not_numeric(field_type, value) -> str | None:
    """`NOT_AN_INTEGER` / `NOT_A_NUMBER` si el valor NO puede guardarse en un campo entero / numerico; None si cumple, es nulo o el tipo no es numerico.

    Sin esta comprobacion BigQuery rechaza el parametro ("Bad int64 value") y la persona recibia un error interno 500.
    """

    kind = str(field_type or "").upper()

    if value is None or kind not in INTEGER_TYPES | DECIMAL_TYPES:
        return None

    wanted = NOT_AN_INTEGER if kind in INTEGER_TYPES else NOT_A_NUMBER

    if isinstance(value, bool):
        return wanted

    if isinstance(value, int):
        return None

    number = _decimal_of(value)

    if number is None or not number.is_finite():
        return wanted

    if kind in INTEGER_TYPES and number != number.to_integral_value():
        return wanted

    return None


def numeric_message(field_name: str, problem: str) -> str:
    return f'El campo "{field_name}" debe ser un número entero.' if problem == NOT_AN_INTEGER else f'El campo "{field_name}" debe ser un número.'


def limit_reason(kind: str) -> str:
    """Motivo corto (filas de una importacion): `maximo 60 caracteres` / `maximo 12 digitos`."""

    if kind == LENGTH:
        return f"máximo {STRING_MAX_LENGTH} caracteres"

    return f"máximo {NUMERIC_MAX_DIGITS} dígitos"


def limit_message(field_name: str, kind: str) -> str:
    if kind == LENGTH:
        return f'El campo "{field_name}" permite un máximo de {STRING_MAX_LENGTH} caracteres.'

    return f'El campo "{field_name}" permite un máximo de {NUMERIC_MAX_DIGITS} dígitos.'


# Forma que BigQuery acepta como instante y que no deja la zona implicita: fecha, hora CON segundos, fraccion opcional y `Z` o desfase de dos digitos.
_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d{1,6})?(Z|[+-]((0\d|1[0-3]):[0-5]\d|14:00))", re.ASCII)


# Fecha y hora sin segundos (con o sin zona): es la forma que envia un control `datetime-local`. BigQuery no la admite; los segundos omitidos son 00.
_NO_SECONDS = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2})(Z|[+-]\d{2}:\d{2})?", re.ASCII)
# DATETIME (hora civil, sin zona) en la forma que BigQuery admite; la parte de hora es opcional.
_CIVIL = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ Tt](\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.\d{1,6})?)?)?", re.ASCII)


def complete_seconds(kind, value):
    """Agrega `:00` a una fecha y hora escrita sin segundos (DATETIME y TIMESTAMP). No agrega ni cambia la zona."""

    if str(kind or "").upper() not in ("DATETIME", "TIMESTAMP") or not isinstance(value, str):
        return value

    match = _NO_SECONDS.fullmatch(value)

    return f"{match.group(1)}:00{match.group(2) or ''}" if match else value


def is_civil_datetime(value) -> bool:
    """True si `value` es una fecha y hora civil valida (sin zona), o un valor interno de fecha."""

    if isinstance(value, datetime.date):
        return getattr(value, "tzinfo", None) is None

    match = _CIVIL.fullmatch(value) if isinstance(value, str) else None

    if match is None:
        return False

    try:
        datetime.datetime(*(int(part or 0) for part in match.groups()))
    except ValueError:
        return False

    return True


def civil_message(field_name: str) -> str:
    return f'El campo "{field_name}" requiere una fecha y hora válida sin zona, por ejemplo 2026-01-31T14:30:00.'


def is_zoned_instant(value) -> bool:
    """True si `value` es un instante sin ambiguedad: texto con zona valida y dentro del rango, o un datetime con zona (valores internos)."""

    if isinstance(value, datetime.datetime):
        return value.tzinfo is not None

    if not isinstance(value, str) or not _INSTANT.fullmatch(value):
        return False

    try:
        datetime.datetime.fromisoformat(value).astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return False

    return True


def zone_message(field_name: str) -> str:
    return f'El campo "{field_name}" requiere fecha, hora y zona (Z o desfase), por ejemplo 2026-01-31T14:30:00-07:00.'


def validate_field_value(field: dict, value) -> None:
    """Rechaza (400, mensaje funcional) un valor que excede el limite de su campo o un TIMESTAMP sin zona. Se llama ANTES de cualquier escritura en BigQuery."""

    if str(field.get("tipo") or "").upper() == "TIMESTAMP" and value is not None and not is_zoned_instant(value):
        logger.info("Valor rechazado por fecha y hora sin zona valida: campo=%s", field.get("nombre_campo"))

        raise HTTPException(status_code=400, detail=zone_message(str(field.get("nombre_campo"))))

    if str(field.get("tipo") or "").upper() == "DATETIME" and value is not None and not is_civil_datetime(value):
        logger.info("Valor rechazado por fecha y hora no valida: campo=%s", field.get("nombre_campo"))

        raise HTTPException(status_code=400, detail=civil_message(str(field.get("nombre_campo"))))

    problem = not_numeric(field.get("tipo"), value)

    if problem is not None:
        logger.info("Valor rechazado por no ser numerico: campo=%s tipo=%s", field.get("nombre_campo"), str(field.get("tipo")).upper())

        raise HTTPException(status_code=400, detail=numeric_message(str(field.get("nombre_campo")), problem))

    exceeded = measure(field.get("tipo"), value)

    if exceeded is None:
        return

    kind, size = exceeded
    name = field.get("nombre_campo")
    logger.info("Valor rechazado por limite de entrada: campo=%s tipo=%s medida=%s", name, str(field.get("tipo")).upper(), size)

    raise HTTPException(status_code=400, detail=limit_message(str(name), kind))


def prepare_field_value(field: dict, value):
    """El valor que se va a escribir: completa los segundos omitidos y lo valida (400 antes de cualquier escritura)."""

    value = complete_seconds(field.get("tipo"), value)
    validate_field_value(field, value)

    return value

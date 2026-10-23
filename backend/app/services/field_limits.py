"""Limites globales de entrada de los campos DINAMICOS de un catalogo: la unica fuente de verdad para alta, edicion e importacion.

    STRING                  maximo STRING_MAX_LENGTH (120) caracteres
    INT64                   maximo NUMERIC_MAX_DIGITS (15) digitos
    NUMERIC                 maximo NUMERIC_MAX_DIGITS (15) digitos TOTALES (enteros + decimales)

Los demas tipos (BOOL, DATE, DATETIME, TIMESTAMP, IMAGEN) conservan sus validaciones. La regla vive en Catalog Manager: el esquema fisico de BigQuery no cambia. No se
aplica a identificadores, tokens, correos del sistema, rutas ni configuracion: solo a los valores de los campos editables de un catalogo.

Como se mide:
  * Caracteres: `len(str)` de Python (puntos de codigo Unicode), NUNCA bytes ("Jose Perez" y un texto con acentos o emoji se cuentan por caracter). No se trunca: se rechaza.
  * Digitos: de la representacion NUMERICA CANONICA. El signo y el punto no cuentan. Los ceros a la izquierda de la parte entera no cuentan (el valor guardado no los conserva);
    los decimales escritos si, ceros finales incluidos. `1234567890.12345` = 15; `123456789012345.67` = 17; `0.05` = 2; `000000000000001` = 1. El frontend aplica
    exactamente esta definicion (lib/fieldLimits.ts) y ambos comparten los mismos casos de prueba.
  * Notacion cientifica: la API y la importacion ya aceptaban `1e3` (los archivos de Excel la usan); se conserva, pero el conteo se hace sobre el valor EXPANDIDO sin expandirlo en
    memoria: `1e999` tiene 1000 digitos y se rechaza. La interfaz manual no la acepta.

Mensajes funcionales (sin valores, sin esquema, sin SQL): el valor completo nunca se devuelve ni se registra; el log tecnico lleva solo campo y medida.
"""

import decimal
import logging

from fastapi import HTTPException

logger = logging.getLogger(__name__)

STRING_MAX_LENGTH = 120
NUMERIC_MAX_DIGITS = 15

LENGTH = "length"
DIGITS = "digits"

NUMERIC_TYPES = frozenset({"INT64", "NUMERIC"})

# Un entero de mas de 64 bits ya supera 15 digitos: no se convierte a texto (Python limita esa conversion y seria trabajo inutil).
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


def limit_reason(kind: str) -> str:
    """Motivo corto (filas de una importacion): `maximo 120 caracteres` / `maximo 15 digitos`."""

    if kind == LENGTH:
        return f"máximo {STRING_MAX_LENGTH} caracteres"

    return f"máximo {NUMERIC_MAX_DIGITS} dígitos"


def limit_message(field_name: str, kind: str) -> str:
    if kind == LENGTH:
        return f'El campo "{field_name}" permite un máximo de {STRING_MAX_LENGTH} caracteres.'

    return f'El campo "{field_name}" permite un máximo de {NUMERIC_MAX_DIGITS} dígitos.'


def validate_field_value(field: dict, value) -> None:
    """Rechaza (400, mensaje funcional) un valor que excede el limite de su campo. Se llama ANTES de cualquier escritura en BigQuery."""

    exceeded = measure(field.get("tipo"), value)

    if exceeded is None:
        return

    kind, size = exceeded
    name = field.get("nombre_campo")
    logger.info("Valor rechazado por limite de entrada: campo=%s tipo=%s medida=%s", name, str(field.get("tipo")).upper(), size)

    raise HTTPException(status_code=400, detail=limit_message(str(name), kind))

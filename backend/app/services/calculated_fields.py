"""Motor PURO de campos calculados (V1): valida una formula, infiere el tipo de salida, extrae dependencias y renderiza la EXPRESION SQL.

No consulta BigQuery, no escribe metadata, no conoce HTTP ni el frontend: recibe la formula y la lista de campos del catalogo como argumentos. Quien lo use despues
(catalog_service, la vista de BigQuery, las rutas) traduce `CalculatedFieldValidationError` a su propia respuesta.

Modelo de formula (JSON, version 1). Las claves desconocidas se RECHAZAN; nada se ignora en silencio:

    {"v": 1, "op": "AGE", "args": [{"field": "<campo_id>"}], "timezone": "America/Hermosillo"}

    op        AGE | YEARS_MONTHS | DATE_DIFF | CONCAT | ADD | SUBTRACT | MULTIPLY | DIVIDE
    args      operandos: {"field": campo_id} | {"sep": " "} (solo CONCAT) | {"number": "1.16"} (solo aritmetica)
    timezone  solo AGE y DATE_DIFF (zona IANA; por defecto America/Hermosillo). El resultado normalizado siempre la lleva explicita.
    null_as_empty  solo CONCAT (bool, por defecto false)

Las formulas referencian campos por `campo_id` (un nombre desactivado puede reutilizarse); el SQL se renderiza resolviendo campo_id -> nombre_campo del esquema y
citandolo con `quote_column`. Del JSON del usuario NUNCA pasa texto al SQL: los separadores salen de una lista cerrada, los numeros se reimprimen desde un `Decimal`,
la zona horaria se valida contra la base IANA y la operacion es una constante.

Semantica (NULL en cualquier entrada -> NULL, igual que BigQuery; la aritmetica usa SAFE_* para que una fila defectuosa de NULL en lugar de romper la consulta):

    AGE(nacimiento[, referencia])        INT64   anos CUMPLIDOS; sin referencia, CURRENT_DATE(zona). Una fecha futura da un resultado negativo.
    YEARS_MONTHS(inicio[, fin])          STRING  «N Años M Meses» cumplidos; sin fin, hoy. NULL si el inicio es posterior al fin.
    DATE_DIFF(inicio[, fin])             INT64   dias = fin - inicio; sin fin, CURRENT_DATE(zona). Solo DAY en V1.
    CONCAT(2 a 5 partes)                 STRING  separadores {" ", "-", "/", ", ", ""}; null_as_empty=true cambia NULL por "".
    ADD / SUBTRACT / MULTIPLY (2)        INT64 si todos los operandos son INT64 estrictos (campo INT64 o literal entero); si no, NUMERIC.
    DIVIDE (2)                           NUMERIC (division entre cero -> NULL).
    LOOKUP(campo propio)                 el valor de un campo de OTRO catalogo en la fila cuya columna coincide con la de aqui. Lleva ademas "origen" (catalogo_id,
                                         llave_id, valor_id) y "tipo" (el del campo traido, que fija el servidor). La union la arma calculated_view.

Un campo calculado solo puede depender de campos NORMALES (profundidad 1): los ciclos son imposibles por construccion.
"""

import decimal
import functools
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo, available_timezones

from app.utils.sql_identifiers import quote_column

# --- limites y constantes --------------------------------------------------------------------------------------------

FORMULA_VERSION = 1
MAX_FORMULA_BYTES = 2048                 # tamano maximo de la formula serializada (JSON compacto, UTF-8)
MIN_CONCAT_PARTS = 2
MAX_CONCAT_PARTS = 5                     # campos + separadores
ARITHMETIC_OPERANDS = 2
DEFAULT_TIMEZONE = "America/Hermosillo"
MAX_TIMEZONE_LENGTH = 64
MAX_FIELD_ID_LENGTH = 128

OP_AGE = "AGE"
OP_DATE_DIFF = "DATE_DIFF"
OP_YEARS_MONTHS = "YEARS_MONTHS"
OP_CONCAT = "CONCAT"
OP_ADD = "ADD"
OP_SUBTRACT = "SUBTRACT"
OP_MULTIPLY = "MULTIPLY"
OP_DIVIDE = "DIVIDE"

OP_LOOKUP = "LOOKUP"

OPERATIONS = (OP_AGE, OP_YEARS_MONTHS, OP_DATE_DIFF, OP_CONCAT, OP_ADD, OP_SUBTRACT, OP_MULTIPLY, OP_DIVIDE, OP_LOOKUP)
DATE_OPERATIONS = frozenset({OP_AGE, OP_YEARS_MONTHS, OP_DATE_DIFF})
ARITHMETIC_OPERATIONS = frozenset({OP_ADD, OP_SUBTRACT, OP_MULTIPLY, OP_DIVIDE})

DATE_LIKE_TYPES = frozenset({"DATE", "DATETIME", "TIMESTAMP"})
NUMBER_TYPES = frozenset({"INT64", "NUMERIC"})
CONCAT_TYPES = frozenset({"STRING", "INT64", "NUMERIC"})

TYPE_INT64 = "INT64"
TYPE_NUMERIC = "NUMERIC"
TYPE_STRING = "STRING"

# Unico origen de texto literal del SQL de un separador: la clave es lo que el usuario puede enviar, el valor es lo que se escribe.
SEPARATOR_SQL = {" ": "' '", "-": "'-'", "/": "'/'", ", ": "', '", "": "''"}

SQL_FUNCTION = {OP_ADD: "SAFE_ADD", OP_SUBTRACT: "SAFE_SUBTRACT", OP_MULTIPLY: "SAFE_MULTIPLY", OP_DIVIDE: "SAFE_DIVIDE"}

KIND_FIELD = "field"
KIND_SEP = "sep"
KIND_NUMBER = "number"

_TOP_LEVEL_KEYS = frozenset({"v", "op", "args", "timezone", "null_as_empty", "origen", "tipo"})
LOOKUP_SOURCE_KEYS = ("catalogo_id", "llave_id", "valor_id")
# Tipos que se pueden comparar al cruzar y tipos que se pueden traer (nunca una imagen ni una referencia).
LOOKUP_MATCH_TYPES = frozenset({"STRING", "INT64", "NUMERIC", "DATE"})
LOOKUP_VALUE_TYPES = frozenset({"STRING", "INT64", "NUMERIC", "DATE", "DATETIME", "TIMESTAMP", "BOOL"})

# NUMERIC de BigQuery: 29 digitos enteros y 9 decimales. Sin signo +, sin exponente, sin espacios.
_NUMBER_TEXT = re.compile(r"-?[0-9]{1,29}(\.[0-9]{1,9})?")
_INT64_MIN = -(2 ** 63)
_INT64_MAX = 2 ** 63 - 1
# Forma que puede tener una zona IANA (Area/Ciudad, America/Argentina/Buenos_Aires, Etc/GMT+5, UTC): doble barrera antes de escribirla en el SQL.
_TIMEZONE_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*")


class CalculatedFieldValidationError(ValueError):
    """Formula u operandos no validos. `code` identifica la causa para que las capas superiores la mapeen; el mensaje es funcional (sin SQL)."""

    def __init__(self, message: str, code: str = "invalid_formula"):
        super().__init__(message)
        self.code = code


# --- modelo normalizado ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Operand:
    kind: str         # KIND_FIELD | KIND_SEP | KIND_NUMBER
    value: str        # campo_id | separador | numero en forma canonica

    def to_dict(self) -> dict:
        return {self.kind: self.value}


@dataclass(frozen=True)
class Formula:
    """Formula estructuralmente valida y normalizada (sin conocer aun los campos del catalogo)."""

    op: str
    args: tuple
    timezone: str | None = None           # solo AGE / DATE_DIFF (siempre explicita)
    null_as_empty: bool | None = None     # solo CONCAT
    source: tuple | None = None           # solo LOOKUP: (catalogo_id, llave_id, valor_id)
    result_type: str | None = None        # solo LOOKUP

    def to_dict(self) -> dict:
        data: dict[str, Any] = {"v": FORMULA_VERSION, "op": self.op, "args": [operand.to_dict() for operand in self.args]}

        if self.timezone is not None:
            data["timezone"] = self.timezone

        if self.null_as_empty is not None:
            data["null_as_empty"] = self.null_as_empty

        if self.source is not None:
            data["origen"] = dict(zip(LOOKUP_SOURCE_KEYS, self.source))
            data["tipo"] = self.result_type

        return data

    @property
    def dependencies(self) -> tuple:
        """campo_id usados, sin repetir, en orden de aparicion."""

        return tuple(dict.fromkeys(operand.value for operand in self.args if operand.kind == KIND_FIELD))


@dataclass(frozen=True, eq=False)
class CompiledFormula:
    """Formula validada contra los campos del catalogo: lista para inferir el tipo o renderizar SQL."""

    formula: Formula
    output_type: str
    columns: Mapping      # campo_id -> (nombre_campo, TIPO) de cada dependencia

    @property
    def dependencies(self) -> tuple:
        return self.formula.dependencies

    def to_dict(self) -> dict:
        return self.formula.to_dict()


# --- zona horaria ----------------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def _known_timezones() -> frozenset:
    return frozenset(available_timezones())


def validate_timezone(value) -> str:
    """Zona IANA valida (existe en la base de zonas) o CalculatedFieldValidationError. Es el UNICO punto por el que una zona llega al SQL."""

    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_TIMEZONE_LENGTH
        or not _TIMEZONE_TEXT.fullmatch(value)
        or value not in _known_timezones()
    ):
        raise CalculatedFieldValidationError("La zona horaria no es una zona IANA válida.", "invalid_timezone")

    try:
        ZoneInfo(value)
    except Exception as error:          # zona presente en el listado pero ilegible: se trata como no valida
        raise CalculatedFieldValidationError("La zona horaria no es una zona IANA válida.", "invalid_timezone") from error

    return value


# --- parseo estructural ----------------------------------------------------------------------------------------------

def _fail(message: str, code: str):
    raise CalculatedFieldValidationError(message, code)


def _canonical_number(value) -> str:
    """Numero literal en su forma canonica. Acepta texto o entero JSON (nunca float: perderia precision); rechaza todo lo demas."""

    if isinstance(value, bool) or not isinstance(value, (str, int)):
        _fail("El número debe escribirse como texto, por ejemplo \"1.16\".", "invalid_number")

    text = str(value)

    if not _NUMBER_TEXT.fullmatch(text):
        _fail("El número no es válido (use dígitos y punto decimal; máximo 29 enteros y 9 decimales).", "invalid_number")

    number = decimal.Decimal(text)

    if number == 0:
        return "0"

    if number == number.to_integral_value():
        return str(int(number))

    return format(number.normalize(), "f")


def _number_is_integer(canonical: str) -> bool:
    return "." not in canonical and _INT64_MIN <= int(canonical) <= _INT64_MAX


def _parse_operand(raw) -> Operand:
    if not isinstance(raw, dict) or len(raw) != 1:
        _fail("Cada operando debe tener exactamente una clave: field, sep o number.", "invalid_operand")

    (key, value), = raw.items()

    if key == KIND_FIELD:
        if not isinstance(value, str) or not value or len(value) > MAX_FIELD_ID_LENGTH:
            _fail("El campo del operando no es válido.", "invalid_operand")

        return Operand(KIND_FIELD, value)

    if key == KIND_SEP:
        if not isinstance(value, str) or value not in SEPARATOR_SQL:
            _fail("Separador no permitido. Use espacio, guion, diagonal, coma con espacio o ninguno.", "invalid_separator")

        return Operand(KIND_SEP, value)

    if key == KIND_NUMBER:
        return Operand(KIND_NUMBER, _canonical_number(value))

    _fail("Operando desconocido: use field, sep o number.", "unknown_key")


def _check_size(raw) -> None:
    try:
        size = len(json.dumps(raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        _fail("La fórmula no es un JSON válido.", "invalid_formula")

    if size > MAX_FORMULA_BYTES:
        _fail(f"La fórmula excede el máximo de {MAX_FORMULA_BYTES} bytes.", "formula_too_large")


def _check_arity(op: str, args: tuple) -> None:
    kinds = [operand.kind for operand in args]
    field_ids = [operand.value for operand in args if operand.kind == KIND_FIELD]

    if op == OP_LOOKUP:
        if len(args) != 1 or kinds != [KIND_FIELD]:
            _fail("El cruce requiere un solo campo de este catalogo.", "invalid_arguments")

        return

    if op in DATE_OPERATIONS:
        if not 1 <= len(args) <= 2 or any(kind != KIND_FIELD for kind in kinds):
            _fail(f"{op} requiere 1 o 2 campos de fecha.", "invalid_arguments")

        if len(set(field_ids)) != len(field_ids):
            _fail(f"{op} no admite el mismo campo dos veces.", "duplicate_field")

    elif op == OP_CONCAT:
        if not MIN_CONCAT_PARTS <= len(args) <= MAX_CONCAT_PARTS:
            _fail(f"CONCAT admite de {MIN_CONCAT_PARTS} a {MAX_CONCAT_PARTS} partes.", "invalid_arguments")

        if any(kind == KIND_NUMBER for kind in kinds):
            _fail("CONCAT solo admite campos y separadores.", "invalid_arguments")

        if len(field_ids) < 2:
            _fail("CONCAT requiere al menos dos campos.", "invalid_arguments")

    else:
        if len(args) != ARITHMETIC_OPERANDS or any(kind == KIND_SEP for kind in kinds):
            _fail(f"{op} requiere exactamente {ARITHMETIC_OPERANDS} operandos (campos o números).", "invalid_arguments")

        if not field_ids:
            _fail(f"{op} requiere al menos un campo.", "invalid_arguments")

        if op == OP_DIVIDE and args[1].kind == KIND_NUMBER and decimal.Decimal(args[1].value) == 0:
            _fail("El divisor no puede ser cero.", "division_by_zero")


def parse_formula(raw) -> Formula:
    """Valida la ESTRUCTURA de la formula (sin conocer los campos) y la devuelve normalizada. Lanza CalculatedFieldValidationError."""

    if isinstance(raw, Formula):
        return raw

    if not isinstance(raw, dict):
        _fail("La fórmula debe ser un objeto JSON.", "invalid_formula")

    _check_size(raw)

    unknown = set(raw) - _TOP_LEVEL_KEYS

    if unknown:
        _fail("La fórmula contiene claves no permitidas.", "unknown_key")

    version = raw.get("v")

    if type(version) is not int or version != FORMULA_VERSION:
        _fail(f"Versión de fórmula no soportada (se espera {FORMULA_VERSION}).", "unsupported_version")

    op = raw.get("op")

    if not isinstance(op, str) or op not in OPERATIONS:
        _fail("Operación no soportada.", "unknown_operation")

    raw_args = raw.get("args")

    if not isinstance(raw_args, (list, tuple)):
        _fail("La fórmula requiere una lista de operandos (args).", "invalid_arguments")

    if len(raw_args) > MAX_CONCAT_PARTS:
        _fail("La fórmula tiene demasiados operandos.", "invalid_arguments")

    args = tuple(_parse_operand(item) for item in raw_args)
    _check_arity(op, args)

    timezone = None
    null_as_empty = None

    if "timezone" in raw:
        if op not in DATE_OPERATIONS:
            _fail("La zona horaria solo aplica a AGE, YEARS_MONTHS y DATE_DIFF.", "unknown_key")

    if op in DATE_OPERATIONS:
        timezone = validate_timezone(raw["timezone"] if "timezone" in raw else DEFAULT_TIMEZONE)

    if "null_as_empty" in raw:
        if op != OP_CONCAT:
            _fail("null_as_empty solo aplica a CONCAT.", "unknown_key")

        if not isinstance(raw["null_as_empty"], bool):
            _fail("null_as_empty debe ser verdadero o falso.", "invalid_arguments")

    if op == OP_CONCAT:
        null_as_empty = raw.get("null_as_empty", False)

    if op != OP_LOOKUP:
        if "origen" in raw or "tipo" in raw:
            _fail("La fórmula contiene claves no permitidas.", "unknown_key")

        return Formula(op=op, args=args, timezone=timezone, null_as_empty=null_as_empty)

    source = raw.get("origen")

    if not isinstance(source, dict) or set(source) != set(LOOKUP_SOURCE_KEYS) or not all(isinstance(v, str) and 0 < len(v) <= MAX_FIELD_ID_LENGTH for v in source.values()):
        _fail("El cruce requiere el catálogo de origen, el campo con el que se compara y el campo que se trae.", "invalid_arguments")

    if raw.get("tipo") not in LOOKUP_VALUE_TYPES:
        _fail("El campo que se trae no tiene un tipo admitido.", "field_type")

    return Formula(op=op, args=args, source=tuple(source[key] for key in LOOKUP_SOURCE_KEYS), result_type=raw["tipo"])


# --- validacion contra los campos del catalogo ----------------------------------------------------------------------

def _is_calculated(field: Mapping) -> bool:
    return bool(field.get("calculado")) or field.get("calculo") not in (None, "")


def _index_fields(fields: Iterable[Mapping]) -> dict:
    index: dict = {}

    for field in fields:
        campo_id = field.get("campo_id") if isinstance(field, Mapping) else None

        if not isinstance(campo_id, str) or not campo_id:
            _fail("La lista de campos del catálogo no es válida.", "invalid_fields")

        if campo_id in index:
            _fail("La lista de campos del catálogo repite un campo_id.", "invalid_fields")

        index[campo_id] = field

    return index


def _quote(name) -> str:
    """Nombre de columna citado con la utilidad centralizada. Esa utilidad levanta HTTPException; el motor no depende de HTTP, asi que se traduce."""

    try:
        return quote_column(name)
    except Exception as error:
        raise CalculatedFieldValidationError("El nombre del campo no es válido para SQL.", "invalid_field_name") from error


def _allowed_types(op: str) -> frozenset:
    if op in DATE_OPERATIONS:
        return DATE_LIKE_TYPES

    if op == OP_CONCAT:
        return CONCAT_TYPES

    if op == OP_LOOKUP:
        return LOOKUP_MATCH_TYPES

    return NUMBER_TYPES


def _output_type(formula: Formula, columns: Mapping) -> str:
    op = formula.op

    if op == OP_LOOKUP:
        return formula.result_type

    if op in (OP_CONCAT, OP_YEARS_MONTHS):
        return TYPE_STRING

    if op in DATE_OPERATIONS:
        return TYPE_INT64

    if op == OP_DIVIDE:
        return TYPE_NUMERIC

    for operand in formula.args:
        integer = columns[operand.value][1] == TYPE_INT64 if operand.kind == KIND_FIELD else _number_is_integer(operand.value)

        if not integer:
            return TYPE_NUMERIC

    return TYPE_INT64


def validate_formula(formula, fields: Iterable[Mapping]) -> CompiledFormula:
    """Valida la formula contra los campos del catalogo y devuelve el objeto compilado. `fields`: mapeos con campo_id, nombre_campo, tipo, activo
    y (opcional) calculado/calculo; el motor no consulta nada."""

    parsed = parse_formula(formula)
    index = _index_fields(fields)
    allowed = _allowed_types(parsed.op)
    columns: dict = {}

    for campo_id in parsed.dependencies:
        field = index.get(campo_id)

        if field is None:
            _fail("La fórmula usa un campo que no existe en el catálogo.", "field_not_found")

        label = str(field.get("nombre_campo"))

        if not field.get("activo", True):
            _fail(f'El campo "{label}" está inactivo.', "field_inactive")

        if _is_calculated(field):
            _fail(f'El campo "{label}" es calculado; un campo calculado solo puede depender de campos normales.', "field_calculated")

        field_type = str(field.get("tipo") or "").upper()

        if field_type not in allowed:
            _fail(f'El campo "{label}" ({field_type or "sin tipo"}) no es válido para {parsed.op}.', "field_type")

        _quote(field.get("nombre_campo"))                       # un nombre que no se pueda citar falla aqui, no al renderizar
        columns[campo_id] = (field["nombre_campo"], field_type)

    return CompiledFormula(formula=parsed, output_type=_output_type(parsed, columns), columns=columns)


def _compiled(formula, fields) -> CompiledFormula:
    if isinstance(formula, CompiledFormula):
        return formula

    if fields is None:
        _fail("Se necesitan los campos del catálogo para validar la fórmula.", "invalid_fields")

    return validate_formula(formula, fields)


def infer_output_type(formula, fields: Iterable[Mapping] | None = None) -> str:
    """Tipo de salida (INT64 / NUMERIC / STRING). Lo fija la operacion; el usuario no lo elige."""

    return _compiled(formula, fields).output_type


def extract_dependencies(formula) -> tuple:
    """campo_id usados por la formula (sin repetir, en orden de aparicion). Funcion pura sobre la estructura: no necesita los campos."""

    if isinstance(formula, CompiledFormula):
        return formula.dependencies

    return parse_formula(formula).dependencies


def normalize_formula(formula, fields: Iterable[Mapping] | None = None) -> dict:
    """Formula normalizada lista para guardar (zona explicita, numeros canonicos). Con `fields` tambien la valida contra el catalogo."""

    if fields is None:
        return parse_formula(formula).to_dict()

    return _compiled(formula, fields).to_dict()


# --- SQL -------------------------------------------------------------------------------------------------------------

def _timezone_sql(timezone: str) -> str:
    return f"'{validate_timezone(timezone)}'"


def _date_sql(column: str, field_type: str, timezone: str) -> str:
    """UNICA conversion de un campo de fecha a DATE (la usan AGE y DATE_DIFF). DATETIME es sin zona; TIMESTAMP se pasa a DATE en la zona de la formula."""

    if field_type == "DATE":
        return column

    if field_type == "DATETIME":
        return f"DATE({column})"

    return f"DATE({column}, {_timezone_sql(timezone)})"


def _today_sql(timezone: str) -> str:
    return f"CURRENT_DATE({_timezone_sql(timezone)})"


def _column_sql(compiled: CompiledFormula, operand: Operand) -> tuple:
    name, field_type = compiled.columns[operand.value]

    return _quote(name), field_type


def _date_operands(compiled: CompiledFormula) -> list:
    return [_date_sql(*_column_sql(compiled, operand), compiled.formula.timezone) for operand in compiled.formula.args]


def _render_age(compiled: CompiledFormula) -> str:
    operands = _date_operands(compiled)
    born = operands[0]
    reference = operands[1] if len(operands) == 2 else _today_sql(compiled.formula.timezone)

    # Anos cumplidos: DATE_DIFF(YEAR) cuenta cambios de ano calendario, asi que se resta 1 si el cumpleanos de este ano aun no llega.
    return (
        f"(DATE_DIFF({reference}, {born}, YEAR) - "
        f"IF(DATE_ADD({born}, INTERVAL DATE_DIFF({reference}, {born}, YEAR) YEAR) > {reference}, 1, 0))"
    )


def _render_years_months(compiled: CompiledFormula) -> str:
    operands = _date_operands(compiled)
    start = operands[0]
    end = operands[1] if len(operands) == 2 else _today_sql(compiled.formula.timezone)

    # Meses CUMPLIDOS: DATE_DIFF(MONTH) cuenta cambios de mes calendario, asi que se resta 1 si el dia del mes aun no llega.
    months = f"(DATE_DIFF({end}, {start}, MONTH) - IF(DATE_ADD({start}, INTERVAL DATE_DIFF({end}, {start}, MONTH) MONTH) > {end}, 1, 0))"

    # Sin fecha, o con la fecha inicial posterior a la final: sin valor (CONCAT ya devuelve NULL si falta una fecha).
    return (
        f"IF({start} > {end}, NULL, CONCAT("
        f"CAST(DIV({months}, 12) AS STRING), IF(DIV({months}, 12) = 1, ' Año ', ' Años '), "
        f"CAST(MOD({months}, 12) AS STRING), IF(MOD({months}, 12) = 1, ' Mes', ' Meses')))"
    )


def _render_date_diff(compiled: CompiledFormula) -> str:
    operands = _date_operands(compiled)
    start = operands[0]
    end = operands[1] if len(operands) == 2 else _today_sql(compiled.formula.timezone)

    return f"DATE_DIFF({end}, {start}, DAY)"


def _render_concat(compiled: CompiledFormula) -> str:
    parts = []

    for operand in compiled.formula.args:
        if operand.kind == KIND_SEP:
            parts.append(SEPARATOR_SQL[operand.value])
            continue

        column, field_type = _column_sql(compiled, operand)
        text = column if field_type == TYPE_STRING else f"CAST({column} AS STRING)"
        parts.append(f"IFNULL({text}, '')" if compiled.formula.null_as_empty else text)

    return f"CONCAT({', '.join(parts)})"


def _render_number(canonical: str, as_numeric: bool) -> str:
    # `canonical` ya paso por _canonical_number: solo digitos, signo y punto.
    if as_numeric:
        return f"NUMERIC '{canonical}'"

    return f"({canonical})" if canonical.startswith("-") else canonical


def _render_arithmetic(compiled: CompiledFormula) -> str:
    as_numeric = compiled.output_type == TYPE_NUMERIC
    operands = []

    for operand in compiled.formula.args:
        if operand.kind == KIND_NUMBER:
            operands.append(_render_number(operand.value, as_numeric))
            continue

        column, field_type = _column_sql(compiled, operand)
        operands.append(f"CAST({column} AS NUMERIC)" if as_numeric and field_type == TYPE_INT64 else column)

    return f"{SQL_FUNCTION[compiled.formula.op]}({', '.join(operands)})"


def render_sql(formula, fields: Iterable[Mapping] | None = None) -> str:
    """SOLO la expresion SQL de la formula (sin SELECT, sin `AS nombre`, sin CREATE VIEW: eso es de la capa de vistas)."""

    compiled = _compiled(formula, fields)
    op = compiled.formula.op

    if op == OP_AGE:
        return _render_age(compiled)

    if op == OP_YEARS_MONTHS:
        return _render_years_months(compiled)

    if op == OP_DATE_DIFF:
        return _render_date_diff(compiled)

    if op == OP_CONCAT:
        return _render_concat(compiled)

    if op == OP_LOOKUP:
        return f"{_quote(lookup_alias(compiled.formula))}.{_quote('valor')}"

    return _render_arithmetic(compiled)


def lookup_alias(formula: Formula) -> str:
    """Alias de la union de un cruce: sale solo de identificadores ya validados, pasados por un hash."""

    text = "|".join((*formula.source, formula.args[0].value))

    return f"__c_{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"

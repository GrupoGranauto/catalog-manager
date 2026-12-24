"""CAT-LOOKUP, etapa 1: llave de referencia de un catalogo origen. Logica PURA (sin BigQuery): contrato `referencia` v1, normalizacion unica de llaves, expresiones SQL equivalentes y
codigos de error estables. Diseno: ADR-LK-001 (§17), politica P1-P9 (§22, §26), ciclo de vida de controles (§27) y plan de la etapa 1 (§28) de la pagina CAT-LOOKUP.

Reglas:
  * Llave SIMPLE: un solo campo STRING o INT64 por catalogo origen, normal, activo y no calculado. En un catalogo historico solo puede ser su `clave_negocio` (unica y simple).
  * Normalizacion UNICA (CL-11): NFC, sin espacios U+0020 al inicio o final, sin caracteres de control, formato, separadores de linea/parrafo ni otros espacios Unicode, maximo 256
    caracteres. El valor guardado conserva su forma; la COMPARACION usa la forma normalizada en mayusculas. INT64 se compara tal cual. `normalize_key` (backend) y `sql_comparison_key`
    (SQL) son la misma definicion; la equivalencia real en BigQuery es CL-11 (validacion DEV pendiente de autorizacion).
  * Contrato `referencia` v1 (metadata de un campo REFERENCIA, etapas 2+): `{"v": 1, "catalogo_id", "campo_llave_id", "campo_presentacion_id"}` con ids reales (UUID), claves desconocidas
    rechazadas y nunca nombres. La etapa 1 solo lo valida y lo lee para contar referencias entrantes; no crea campos REFERENCIA.
  * Los errores usan `detail = {"code", "message", ...}` (mismo formato que el resto de rechazos con codigo).
"""

import json
import re
import unicodedata
import uuid
from collections.abc import Mapping

from fastapi import HTTPException

CONTRACT_VERSION = 1
CONTRACT_KEYS = frozenset({"v", "catalogo_id", "campo_llave_id", "campo_presentacion_id"})

KEY_TYPES = ("STRING", "INT64")
MAX_KEY_LENGTH = 256
MAX_ORIGIN_ROWS = 50_000          # ADR-LK-001: maximo inicial de registros por catalogo origen; ampliarlo exige nueva medicion
MAX_EXAMPLES = 5                  # ejemplos de valores en conflicto que se devuelven a un ADMIN (nunca mas)
MAX_EXAMPLE_LENGTH = 64

# --- codigos estables ------------------------------------------------------------------------------------------------------

REFERENCE_KEYS_DISABLED = "REFERENCE_KEYS_DISABLED"
REFERENCE_KEY_REQUEST_INVALID = "REFERENCE_KEY_REQUEST_INVALID"
REFERENCE_KEY_FIELD_INVALID = "REFERENCE_KEY_FIELD_INVALID"
REFERENCE_KEY_TYPE_UNSUPPORTED = "REFERENCE_KEY_TYPE_UNSUPPORTED"
REFERENCE_KEY_CATALOG_UNSUPPORTED = "REFERENCE_KEY_CATALOG_UNSUPPORTED"
REFERENCE_KEY_REQUIRES_RETENTION = "REFERENCE_KEY_REQUIRES_RETENTION"
REFERENCE_KEY_TABLE_MISSING = "REFERENCE_KEY_TABLE_MISSING"
REFERENCE_KEY_NOT_UNIQUE = "REFERENCE_KEY_NOT_UNIQUE"
REFERENCE_KEY_NULL = "REFERENCE_KEY_NULL"
REFERENCE_KEY_VALUE_INVALID = "REFERENCE_KEY_VALUE_INVALID"
REFERENCE_KEY_RESERVED = "REFERENCE_KEY_RESERVED"
REFERENCE_KEY_NOT_DECLARED = "REFERENCE_KEY_NOT_DECLARED"
REFERENCE_ORIGIN_TOO_LARGE = "REFERENCE_ORIGIN_TOO_LARGE"
REFERENCE_IN_USE = "REFERENCE_IN_USE"
REFERENCE_TARGET_INVALID = "REFERENCE_TARGET_INVALID"
REFERENCE_CONTRACT_INVALID = "REFERENCE_CONTRACT_INVALID"
REFERENCE_CONTROL_MISSING = "REFERENCE_CONTROL_MISSING"
REFERENCE_CONTROL_NAME_INVALID = "REFERENCE_CONTROL_NAME_INVALID"
CATALOG_BUSY = "CATALOG_BUSY"
REFERENCE_STATE_UNAVAILABLE = "REFERENCE_STATE_UNAVAILABLE"      # no se pudo comprobar el estado de los registros: no se escribe
# Etapa 2: escrituras protegidas y campos REFERENCIA.
REFERENCE_KEY_REQUIRED = "REFERENCE_KEY_REQUIRED"
REFERENCE_VALUE_INVALID = "REFERENCE_VALUE_INVALID"
REFERENCE_KEY_NOT_FOUND = "REFERENCE_KEY_NOT_FOUND"
REFERENCE_KEY_INACTIVE = "REFERENCE_KEY_INACTIVE"
REFERENCE_KEY_CONFLICT = "REFERENCE_KEY_CONFLICT"
REFERENCE_DELETE_FORBIDDEN = "REFERENCE_DELETE_FORBIDDEN"
REFERENCE_CONFIG_CHANGED = "REFERENCE_CONFIG_CHANGED"
REFERENCE_RECORD_NOT_FOUND = "REFERENCE_RECORD_NOT_FOUND"
REFERENCE_CYCLE = "REFERENCE_CYCLE"
REFERENCE_FIELD_INVALID = "REFERENCE_FIELD_INVALID"
REFERENCE_FIELD_IMMUTABLE = "REFERENCE_FIELD_IMMUTABLE"
REFERENCE_PROTECTION_REQUIRED = "REFERENCE_PROTECTION_REQUIRED"
REFERENCE_PROTECTION_PENDING = "REFERENCE_PROTECTION_PENDING"
REFERENCE_RECORD_INACTIVE = "REFERENCE_RECORD_INACTIVE"
REFERENCE_FIELD_NAME_USED = "REFERENCE_FIELD_NAME_USED"
REFERENCE_KEY_CHANGE_FORBIDDEN = "REFERENCE_KEY_CHANGE_FORBIDDEN"
REFERENCE_IMPORT_REJECTED = "REFERENCE_IMPORT_REJECTED"
REFERENCE_UNPROTECT_BLOCKED = "REFERENCE_UNPROTECT_BLOCKED"
REFERENCE_DESTINATION_PENDING = "REFERENCE_DESTINATION_PENDING"
# Etapa 3: lectura.
REFERENCE_VIEW_OUTDATED = "REFERENCE_VIEW_OUTDATED"

MESSAGES = {
    REFERENCE_KEYS_DISABLED: "Las llaves de referencia no están habilitadas.",
    REFERENCE_KEY_REQUEST_INVALID: 'El cuerpo debe ser {"campo_id": "<id del campo>"} o {"campo_id": null}.',
    REFERENCE_KEY_FIELD_INVALID: "El campo no existe en este catálogo, está inactivo o es calculado.",
    REFERENCE_KEY_TYPE_UNSUPPORTED: "La llave de referencia debe ser un campo de texto (STRING) o entero (INT64).",
    REFERENCE_KEY_CATALOG_UNSUPPORTED: "Este catálogo no admite una llave de referencia.",
    REFERENCE_KEY_REQUIRES_RETENTION: "Para declarar una llave de referencia el catálogo debe conservar los registros dados de baja.",
    REFERENCE_KEY_TABLE_MISSING: "El catálogo todavía no tiene su tabla de datos o le falta la columna del campo.",
    REFERENCE_KEY_NOT_UNIQUE: "La llave tiene valores repetidos. Corrígelos en el catálogo antes de declararla.",
    REFERENCE_KEY_NULL: "La llave tiene registros sin valor. Complétalos antes de declararla.",
    REFERENCE_KEY_VALUE_INVALID: "La llave tiene valores no válidos (caracteres de control o más de 256 caracteres).",
    REFERENCE_KEY_RESERVED: "La llave de este catálogo está reservada: solo puede volver a declararse sobre el mismo campo y sin reutilizar valores.",
    REFERENCE_KEY_NOT_DECLARED: "Este catálogo no tiene una llave de referencia declarada.",
    REFERENCE_ORIGIN_TOO_LARGE: f"El catálogo supera el máximo de {MAX_ORIGIN_ROWS:,} registros para usarse como origen de referencias.".replace(",", " "),
    REFERENCE_IN_USE: "La llave está en uso por otros catálogos. No se modificó nada.",
    REFERENCE_TARGET_INVALID: "El catálogo cambió mientras se procesaba la solicitud. Vuelve a cargarlo e inténtalo de nuevo.",
    REFERENCE_CONTRACT_INVALID: "La configuración de referencia no es válida.",
    REFERENCE_CONTROL_MISSING: "Falta el control de integridad del catálogo. No se modificó nada; un administrador debe repararlo.",
    REFERENCE_CONTROL_NAME_INVALID: "El identificador no permite crear el control de integridad.",
    REFERENCE_STATE_UNAVAILABLE: "No se pudo comprobar el estado de los registros. No se modificó nada; intenta de nuevo.",
    CATALOG_BUSY: "Otra operación sobre los catálogos relacionados está en curso. Intenta de nuevo en unos segundos.",
    REFERENCE_KEY_REQUIRED: "La llave de referencia del catálogo es obligatoria en cada registro.",
    REFERENCE_VALUE_INVALID: "El valor de la llave no es válido (vacío, caracteres de control o más de 256 caracteres).",
    REFERENCE_KEY_NOT_FOUND: "La llave indicada no existe en el catálogo de origen.",
    REFERENCE_KEY_INACTIVE: "La llave indicada corresponde a un registro inactivo del catálogo de origen.",
    REFERENCE_KEY_CONFLICT: "La llave indicada está repetida en el catálogo de origen y no puede usarse hasta corregirla allí.",
    REFERENCE_DELETE_FORBIDDEN: "Este catálogo tiene una llave de referencia declarada: sus registros no se eliminan físicamente.",
    REFERENCE_CONFIG_CHANGED: "La configuración de referencias cambió mientras se procesaba la solicitud. Vuelve a cargar e inténtalo de nuevo.",
    REFERENCE_RECORD_NOT_FOUND: "Registro no encontrado",
    REFERENCE_CYCLE: "La referencia crearía un ciclo entre catálogos. No se modificó nada.",
    REFERENCE_FIELD_INVALID: "La configuración del campo de referencia no es válida para el catálogo de origen indicado.",
    REFERENCE_FIELD_IMMUTABLE: "La configuración de un campo de referencia no puede modificarse.",
    REFERENCE_PROTECTION_REQUIRED: "El catálogo aún no está en modo protegido. Debe activarse antes de declarar su llave de referencia.",
    REFERENCE_PROTECTION_PENDING: "El catálogo está activando su modo protegido. Intenta de nuevo cuando termine; no se modificó nada.",
    REFERENCE_FIELD_NAME_USED: "Un campo de referencia necesita un nombre que el catálogo nunca haya usado. No se modificó nada.",
    REFERENCE_RECORD_INACTIVE: "El registro está dado de baja y no puede modificarse.",
    REFERENCE_KEY_CHANGE_FORBIDDEN: "La importación no puede cambiar la llave de referencia de un registro existente.",
    REFERENCE_IMPORT_REJECTED: "La importación tiene filas que no cumplen las llaves de referencia. No se importó nada.",
    REFERENCE_UNPROTECT_BLOCKED: "El modo protegido solo puede desactivarse sin llaves declaradas, sin referencias entrantes o salientes y sin registros dados de baja. No se modificó nada.",
    REFERENCE_DESTINATION_PENDING: "Un catálogo que usa esta llave todavía no actualizó su tabla de datos. Actualízala antes de cambiar, cerrar o dar de baja la llave. No se modificó nada.",
    REFERENCE_VIEW_OUTDATED: "La vista de referencias de este catálogo está desactualizada. Usa «Actualizar tabla»; si persiste, revisa el catálogo de origen.",
}

STATUS = {
    REFERENCE_KEYS_DISABLED: 404,
    REFERENCE_KEY_REQUEST_INVALID: 400,
    REFERENCE_KEY_FIELD_INVALID: 400,
    REFERENCE_KEY_TYPE_UNSUPPORTED: 400,
    REFERENCE_KEY_CATALOG_UNSUPPORTED: 409,
    REFERENCE_KEY_REQUIRES_RETENTION: 409,
    REFERENCE_KEY_TABLE_MISSING: 409,
    REFERENCE_KEY_NOT_UNIQUE: 409,
    REFERENCE_KEY_NULL: 409,
    REFERENCE_KEY_VALUE_INVALID: 409,
    REFERENCE_KEY_RESERVED: 409,
    REFERENCE_KEY_NOT_DECLARED: 409,
    REFERENCE_ORIGIN_TOO_LARGE: 409,
    REFERENCE_IN_USE: 409,
    REFERENCE_TARGET_INVALID: 409,
    REFERENCE_CONTRACT_INVALID: 400,
    REFERENCE_CONTROL_MISSING: 409,
    REFERENCE_CONTROL_NAME_INVALID: 422,
    CATALOG_BUSY: 409,
    REFERENCE_STATE_UNAVAILABLE: 503,
    REFERENCE_KEY_REQUIRED: 400,
    REFERENCE_VALUE_INVALID: 400,
    REFERENCE_KEY_NOT_FOUND: 409,
    REFERENCE_KEY_INACTIVE: 409,
    REFERENCE_KEY_CONFLICT: 409,
    REFERENCE_DELETE_FORBIDDEN: 409,
    REFERENCE_CONFIG_CHANGED: 409,
    REFERENCE_RECORD_NOT_FOUND: 404,
    REFERENCE_UNPROTECT_BLOCKED: 409,
    REFERENCE_DESTINATION_PENDING: 409,
    REFERENCE_CYCLE: 409,
    REFERENCE_FIELD_INVALID: 400,
    REFERENCE_FIELD_IMMUTABLE: 409,
    REFERENCE_PROTECTION_REQUIRED: 409,
    REFERENCE_PROTECTION_PENDING: 409,
    REFERENCE_RECORD_INACTIVE: 409,
    REFERENCE_FIELD_NAME_USED: 409,
    REFERENCE_KEY_CHANGE_FORBIDDEN: 409,
    REFERENCE_IMPORT_REJECTED: 409,
    REFERENCE_VIEW_OUTDATED: 409,
}

# Marcas de los RAISE de los scripts transaccionales (se reconocen en el mensaje del error de BigQuery). Cada marca ES el codigo estable.
TRANSACTION_MARKS = (
    REFERENCE_CONTROL_MISSING,
    REFERENCE_TARGET_INVALID,
    REFERENCE_KEY_REQUIRES_RETENTION,
    REFERENCE_KEY_RESERVED,
    REFERENCE_KEY_NOT_UNIQUE,
    REFERENCE_KEY_NULL,
    REFERENCE_KEY_VALUE_INVALID,
    REFERENCE_ORIGIN_TOO_LARGE,
    REFERENCE_IN_USE,
    REFERENCE_KEY_NOT_DECLARED,
    REFERENCE_KEY_NOT_FOUND,
    REFERENCE_KEY_INACTIVE,
    REFERENCE_KEY_CONFLICT,
    REFERENCE_DELETE_FORBIDDEN,
    REFERENCE_CONFIG_CHANGED,
    REFERENCE_RECORD_NOT_FOUND,
    REFERENCE_CYCLE,
    REFERENCE_KEY_CHANGE_FORBIDDEN,
    REFERENCE_PROTECTION_REQUIRED,
    REFERENCE_RECORD_INACTIVE,
    REFERENCE_FIELD_NAME_USED,
    REFERENCE_UNPROTECT_BLOCKED,
    REFERENCE_DESTINATION_PENDING,
)

# BigQuery informa una tabla de control inexistente DENTRO de un script como `invalidQuery` (400), no como NotFound (medido en DEV): se reconoce por el texto, solo para nombres de control.
MISSING_CONTROL_PATTERN = re.compile(r"Not found: Table \S*?[.:]ref_ctl_[co]_[0-9a-f]{32}(?![0-9A-Za-z_])")


CONTROL_NAME_PATTERN = re.compile(r"ref_ctl_[co]_[0-9a-f]{32}(?![0-9A-Za-z_])")


class ReferenceKeyRejection(HTTPException):
    """Rechazo estable: `detail = {code, message, **extra}` (conteos, ejemplos acotados). Sin datos de otros catalogos."""

    # CL-M3: contexto interno para la auditoria de REFERENCE_CONTROL_MISSING. Nunca forma parte de la respuesta.
    audited = False                          # su evento ya quedo registrado (una fila por rechazo)
    control_names: tuple = ()                # controles de la escritura rechazada (o solo el ausente, si BigQuery lo nombro)
    control_catalog_id: str | None = None    # catalogo que se estaba escribiendo

    def about(self, sql: str = "", *, catalog_id: str | None = None, cause: str = ""):
        """Anota que se estaba escribiendo. Del SQL y del error solo se toman NOMBRES de control: nunca valores."""

        missing = MISSING_CONTROL_PATTERN.search(cause)
        self.control_names = tuple(dict.fromkeys(CONTROL_NAME_PATTERN.findall(missing.group(0) if missing else sql)))
        self.control_catalog_id = catalog_id

        return self

    def __init__(self, code: str, message: str | None = None, **extra):
        detail = {"code": code, "message": message or MESSAGES.get(code, code)}
        detail.update({key: value for key, value in extra.items() if value is not None})
        super().__init__(status_code=STATUS.get(code, 409), detail=detail)
        self.code = code


def code_from_error(error: Exception) -> str | None:
    """Codigo estable que lleva el mensaje de un error de BigQuery (nuestro RAISE), o None. Las marcas mas largas primero (ninguna es prefijo de otra hoy, pero se protege)."""

    text = str(error)

    for mark in sorted(TRANSACTION_MARKS, key=len, reverse=True):
        if mark in text:
            return mark

    if MISSING_CONTROL_PATTERN.search(text):
        return REFERENCE_CONTROL_MISSING

    return None


# --- normalizacion unica (backend) -------------------------------------------------------------------------------------------

_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _forbidden(char: str) -> bool:
    category = unicodedata.category(char)

    return category in _FORBIDDEN_CATEGORIES or (category == "Zs" and char != " ")


def clean_string_key(value) -> str | None:
    """Forma GUARDADA de una llave STRING: NFC y sin espacios U+0020 al inicio o final. None si queda vacia (equivale a sin valor). ValueError si es invalida (no se sanea en silencio)."""

    if value is None:
        return None

    if not isinstance(value, str):
        raise ValueError("La llave STRING debe ser texto")

    cleaned = unicodedata.normalize("NFC", value).strip(" ")

    if not cleaned:
        return None

    if any(_forbidden(char) for char in cleaned):
        raise ValueError("La llave contiene caracteres de control o espacios no permitidos")

    if len(cleaned) > MAX_KEY_LENGTH:
        raise ValueError(f"La llave supera {MAX_KEY_LENGTH} caracteres")

    return cleaned


def normalize_key(value, key_type: str):
    """Forma de COMPARACION de una llave (unicidad, busqueda, referencias entrantes). STRING: limpia + mayusculas; INT64: el entero tal cual. None = sin valor."""

    key_type = str(key_type).upper()

    if key_type == "INT64":
        if value is None:
            return None

        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("La llave INT64 debe ser un entero")

        return value

    if key_type != "STRING":
        raise ValueError(f"Tipo de llave no soportado: {key_type}")

    cleaned = clean_string_key(value)

    return cleaned.upper() if cleaned is not None else None


# --- normalizacion unica (SQL) -----------------------------------------------------------------------------------------------
# `column` es SIEMPRE un identificador ya citado por app.utils.sql_identifiers.quote_column (nunca entrada del cliente).

_SQL_FORBIDDEN = r"[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Zs}]"


def sql_clean(column: str) -> str:
    """Equivalente SQL de `clean_string_key` (sin el rechazo): NFC y TRIM de U+0020."""

    return f"TRIM(NORMALIZE({column}, NFC), ' ')"


def sql_comparison_key(column: str, key_type: str) -> str:
    """Equivalente SQL de `normalize_key`: la forma de comparacion. Una cadena vacia tras limpiar es NULL (sin valor)."""

    if str(key_type).upper() == "INT64":
        return column

    return f"NULLIF(UPPER({sql_clean(column)}), '')"


def sql_invalid_predicate(column: str, key_type: str) -> str:
    """TRUE si el valor existe pero no es una llave valida (controles, otros espacios o longitud). INT64 nunca es invalido."""

    if str(key_type).upper() == "INT64":
        return "FALSE"

    clean = sql_clean(column)

    return f"({clean} != '' AND (REGEXP_CONTAINS(REPLACE({clean}, ' ', ''), r'{_SQL_FORBIDDEN}') OR CHAR_LENGTH({clean}) > {MAX_KEY_LENGTH}))"


def sql_reservation_key(column: str, key_type: str) -> str:
    """Forma de comparacion como STRING (la tabla de reservas guarda STRING para ambos tipos)."""

    if str(key_type).upper() == "INT64":
        return f"CAST({column} AS STRING)"

    return sql_comparison_key(column, key_type)


# --- contrato `referencia` v1 ------------------------------------------------------------------------------------------------


def _is_uuid(value) -> bool:
    if not isinstance(value, str):
        return False

    try:
        return str(uuid.UUID(value)) == value.lower() and "-" in value
    except ValueError:
        return False


def validate_contract(raw) -> dict:
    """Valida ESTRICTAMENTE un contrato `referencia` v1 (dict o texto JSON). Devuelve el dict canonico o lanza 400 REFERENCE_CONTRACT_INVALID. Claves desconocidas, version distinta,
    ids que no son UUID (nombres, cadenas libres) o llave igual a presentacion se rechazan."""

    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ReferenceKeyRejection(REFERENCE_CONTRACT_INVALID, reason="json") from None

    if not isinstance(raw, Mapping) or set(raw) != CONTRACT_KEYS:
        raise ReferenceKeyRejection(REFERENCE_CONTRACT_INVALID, reason="keys")

    version = raw["v"]

    if isinstance(version, bool) or version != CONTRACT_VERSION:
        raise ReferenceKeyRejection(REFERENCE_CONTRACT_INVALID, reason="version")

    for key in ("catalogo_id", "campo_llave_id", "campo_presentacion_id"):
        if not _is_uuid(raw[key]):
            raise ReferenceKeyRejection(REFERENCE_CONTRACT_INVALID, reason=key)

    if raw["campo_llave_id"] == raw["campo_presentacion_id"]:
        raise ReferenceKeyRejection(REFERENCE_CONTRACT_INVALID, reason="presentation_is_key")

    return {"v": CONTRACT_VERSION, "catalogo_id": raw["catalogo_id"], "campo_llave_id": raw["campo_llave_id"], "campo_presentacion_id": raw["campo_presentacion_id"]}


def serialize_contract(contract: Mapping) -> str:
    """Texto JSON canonico (claves ordenadas, sin espacios) de un contrato ya validado."""

    return json.dumps(validate_contract(dict(contract)), sort_keys=True, separators=(",", ":"))


# --- solicitud y elegibilidad --------------------------------------------------------------------------------------------------


def parse_request(body) -> str | None:
    """Cuerpo de PUT /catalogs/{id}/reference-key: exactamente `{"campo_id": <uuid> | null}`."""

    if not isinstance(body, Mapping) or set(body) != {"campo_id"}:
        raise ReferenceKeyRejection(REFERENCE_KEY_REQUEST_INVALID)

    campo_id = body["campo_id"]

    if campo_id is None:
        return None

    if not isinstance(campo_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", campo_id, re.ASCII):
        raise ReferenceKeyRejection(REFERENCE_KEY_REQUEST_INVALID)

    return campo_id


def field_problem(field: Mapping | None, *, historic: bool, fields: list[Mapping]) -> str | None:
    """Codigo que impide usar `field` como llave, o None. `fields` son los campos ACTIVOS del catalogo (para la regla del historico)."""

    if field is None or not field.get("activo", True) or field.get("calculado") or field.get("calculo"):
        return REFERENCE_KEY_FIELD_INVALID

    if str(field.get("tipo", "")).upper() not in KEY_TYPES:
        return REFERENCE_KEY_TYPE_UNSUPPORTED

    if historic:
        keys = [item for item in fields if item.get("clave_negocio")]

        if len(keys) != 1 or keys[0].get("campo_id") != field.get("campo_id"):
            return REFERENCE_KEY_FIELD_INVALID

    return None


def safe_examples(values) -> list[str]:
    """Hasta MAX_EXAMPLES ejemplos acotados y sin caracteres de control (solo para el ADMIN que declara; nunca se registran)."""

    examples = []

    for value in values:
        if len(examples) >= MAX_EXAMPLES:
            break

        text = "".join(char for char in str(value) if not _forbidden(char))[:MAX_EXAMPLE_LENGTH]
        examples.append(text)

    return examples

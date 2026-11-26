"""PHASE-4A / E1: observacion de campos obligatorios vacios. SOLO OBSERVA.

No rechaza, no modifica datos, no consulta BigQuery ni FTPS (usa lo que cada operacion ya cargo) y nunca lanza: las validaciones existentes siguen siendo las unicas que deciden.
No existe modo `enforce`.

Un evento por operacion con incumplimientos, en el logger `app.required_fields` (JSON). PRIVACIDAD: solo ids internos, tipo y conteos; nunca valores, nombres de campo, usuario, registro, numero de
fila ni nombre de archivo. Se observa el INTENTO: la operacion todavia puede fallar despues por otra causa.

  kind    missing (no vino) | null | empty ("") | whitespace
  state   omitted (no vino en un alta o importacion) | sent (vino en un alta o importacion) | modified (una edicion lo deja vacio) | existing (ya estaba vacio antes de la operacion)
  effect  already_rejected (la validacion actual ya lo rechaza) | would_reject (hoy se permite y una exigencia futura lo rechazaria) | legacy (vacio heredado: no es un incumplimiento nuevo)

`0` y `false` NUNCA son vacios: solo lo son null y los textos sin contenido.
"""

import json
import logging
import re
from collections import Counter

logger = logging.getLogger("app.required_fields")

TEMPLATE = "required_field_observation %s"

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAFE_TYPE = re.compile(r"[A-Z0-9]{1,20}")


def blank_kind(value) -> str | None:
    if value is None:
        return "null"

    if isinstance(value, str):
        if value == "":
            return "empty"

        if not value.strip():
            return "whitespace"

    return None


def required_fields(fields) -> list[dict]:
    """Campos obligatorios que una persona captura: activos y no calculados."""

    return [field for field in fields if field.get("obligatorio") and field.get("activo") is not False and not field.get("calculado")]


def _safe(value, pattern) -> str:
    text = str(value)

    return text if pattern.fullmatch(text) else "?"


def _emit(operation: str, catalog_id, found: Counter) -> None:
    if not found:
        return

    violations = [
        {"field_id": field_id, "type": field_type, "kind": kind, "state": state, "effect": effect, "count": count}
        for (field_id, field_type, kind, state, effect), count in sorted(found.items())
    ]
    payload = {"mode": "observe", "operation": operation, "catalog_id": _safe(catalog_id, _SAFE_ID), "violations": violations}

    logger.info(TEMPLATE, json.dumps(payload, sort_keys=True))


def _add(found: Counter, field: dict, kind: str, state: str, effect: str) -> None:
    found[(_safe(field.get("campo_id"), _SAFE_ID), _safe(str(field.get("tipo", "")).upper(), _SAFE_TYPE), kind, state, effect)] += 1


def _failed(error_name: str) -> None:
    # Solo el NOMBRE de la clase: un mensaje de excepcion podria arrastrar un valor.
    try:
        logger.warning("required_field_observation_failed %s", error_name)
    except Exception:  # noqa: BLE001
        pass


def observe_create(operation: str, catalog_id, fields, data) -> None:
    """Alta (normal o historica). Hoy se rechaza un obligatorio ausente o null; un texto vacio o de solo espacios se permite."""

    try:
        found: Counter = Counter()

        for field in required_fields(fields):
            name = field["nombre_campo"]

            if name not in data:
                _add(found, field, "missing", "omitted", "already_rejected")
                continue

            kind = blank_kind(data[name])

            if kind:
                _add(found, field, kind, "sent", "already_rejected" if kind == "null" else "would_reject")

        _emit(operation, catalog_id, found)
    except Exception as error:  # noqa: BLE001
        _failed(type(error).__name__)


def observe_update(operation: str, catalog_id, fields, data, current) -> None:
    """Edicion, correccion, nueva vigencia o reingreso. `data`: lo enviado; `current`: el registro antes del cambio (None si quien llama no lo tiene: lo enviado vacio cuenta como modificado).
    La validacion actual no exige obligatorios al modificar."""

    try:
        found: Counter = Counter()

        for field in required_fields(fields):
            name = field["nombre_campo"]
            known = current is not None and name in current
            before = blank_kind(current[name]) if known else None

            if name in data:
                kind = blank_kind(data[name])

                if kind is None:
                    continue

                if before:
                    _add(found, field, kind, "existing", "legacy")
                else:
                    _add(found, field, kind, "modified", "would_reject")
            elif before:
                _add(found, field, before, "existing", "legacy")

        _emit(operation, catalog_id, found)
    except Exception as error:  # noqa: BLE001
        _failed(type(error).__name__)


def observe_rows(operation: str, catalog_id, fields, column_of_field, data_rows, skip_rows=frozenset()) -> None:
    """Filas de un archivo (conteos agregados). `skip_rows`: numeros de fila (la primera de datos es la 2) que no crean registro: actualizaciones (una celda vacia nunca borra) y duplicados.
    La importacion actual rechaza la fila con un obligatorio vacio en una columna presente, pero admite que falte la columna (imagen o campo que nombra la imagen)."""

    try:
        required = {field["nombre_campo"] for field in required_fields(fields)}

        if not required:
            return

        columns = [(field, column) for field, column in zip(fields, column_of_field) if field["nombre_campo"] in required]
        found: Counter = Counter()

        for number, row in enumerate(data_rows, start=2):
            if number in skip_rows or all(blank_kind(cell) for cell in row):
                continue

            for field, column in columns:
                if column is None:
                    _add(found, field, "missing", "omitted", "would_reject")
                    continue

                kind = blank_kind(row[column] if column < len(row) else None)

                if kind:
                    _add(found, field, kind, "sent", "already_rejected")

        _emit(operation, catalog_id, found)
    except Exception as error:  # noqa: BLE001
        _failed(type(error).__name__)

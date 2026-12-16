"""Exigencia de campos obligatorios (D2). APAGADA por defecto: REQUIRED_FIELD_ENFORCEMENT=off|on (se lee al arrancar). Un valor no reconocido equivale a `off` y se avisa una vez, sin repetirlo.

Con `on`, un obligatorio null, "" o de solo espacios se rechaza (400) en un alta y en un campo MODIFICADO de una edicion, correccion, nueva vigencia o reingreso. Un valor heredado que ya estaba vacio no
bloquea la operacion. `0` y `false` son valores. Con `off` deciden solo las validaciones de siempre. Es independiente del observador (required_observation.py, REQUIRED_FIELD_OBSERVATION), que sigue sin
rechazar nada: primero se observa y despues, con esos datos, se decide exigir.
"""

import logging

from fastapi import HTTPException

from app.config import settings
from app.services.required_observation import blank_kind, required_fields

logger = logging.getLogger("app.required_fields")

_warned = {"invalid_mode": False}


def enforcing() -> bool:
    raw = getattr(settings, "required_field_enforcement", "off")
    mode = raw.strip().lower() if isinstance(raw, str) else ""

    if mode == "on":
        return True

    if mode != "off" and not _warned["invalid_mode"]:
        _warned["invalid_mode"] = True
        logger.warning("required_field_enforcement_invalid_mode: se usa off")          # sin el valor: podria ser cualquier texto pegado por error

    return False


def log_startup_mode() -> None:
    """Modo RESUELTO en el log de arranque, nunca el valor configurado."""

    logger.info("required_field_enforcement_startup mode=%s", "on" if enforcing() else "off")


def _empty(name: str) -> HTTPException:
    return HTTPException(status_code=400, detail=f"Campo obligatorio vacio: {name}")


def check_create(fields, data) -> None:
    if not enforcing():
        return

    for field in required_fields(fields):
        name = field["nombre_campo"]

        if name not in data:
            raise HTTPException(status_code=400, detail=f"Campo obligatorio faltante: {name}")

        if blank_kind(data[name]):
            raise _empty(name)


def check_update(fields, data, current) -> None:
    """`data`: lo enviado; `current`: el registro antes del cambio (None si quien llama no lo tiene: lo enviado vacio cuenta como modificado)."""

    if not enforcing():
        return

    for field in required_fields(fields):
        name = field["nombre_campo"]

        if name in data and blank_kind(data[name]) and not (current is not None and name in current and blank_kind(current[name])):
            raise _empty(name)


def missing_columns(fields, column_of_field) -> list[str]:
    """Obligatorios sin columna en el archivo: con la exigencia activa la fila no puede crear un registro. Una IMAGEN nunca viene en un archivo: sigue permitida hasta que exista el alta con imagen."""

    if not enforcing():
        return []

    required = {field["nombre_campo"] for field in required_fields(fields)}

    return [
        field["nombre_campo"] for field, column in zip(fields, column_of_field)
        if column is None and field["nombre_campo"] in required and str(field.get("tipo", "")).upper() != "IMAGEN"
    ]

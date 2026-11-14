"""Ayuda de pruebas: descompone un SCRIPT de identidad de catalogo (crear / reactivar; app/services/catalog_identity.py) en las sentencias de escritura que los dobles de BigQuery ya sabian
interpretar. Sin red.

Los dobles antiguos reconocian `INSERT INTO ...catalogos`, `INSERT INTO ...catalog_field_structure_control` y `UPDATE ...catalogos SET activo = TRUE` como sentencias sueltas; ahora el servicio las envia
juntas dentro de una transaccion (`BEGIN TRANSACTION; CONTROL; COMPROBACIONES; INSERT...; COMMIT`). Esto NO simula la concurrencia ni los conflictos de BigQuery (eso lo hacen `identity_world.py` y la prueba
DEV real): solo permite que las pruebas de comportamiento de siempre sigan comprobando QUE se escribe y CON QUE valores.
"""

import re

from google.api_core.exceptions import BadRequest

NOT_SCRIPT = object()

_IDENTITY = re.compile(r"catalog_identity_control")
_STATEMENT = re.compile(r"(INSERT INTO `[^`]+`\s*\(.*?\)\s*(?:VALUES\s*\(.*?\)|SELECT .*?)|UPDATE `[^`]+\.catalogos`\s+SET\s+activo = TRUE.*?)\s*;\s*(?=IF\b|COMMIT\b|INSERT\b|UPDATE\b)", re.DOTALL | re.IGNORECASE)


def is_identity_script(sql: str) -> bool:
    return bool(_IDENTITY.search(sql)) and "BEGIN TRANSACTION" in sql.upper()


def writes(sql: str) -> list[str]:
    """Las sentencias de ESCRITURA del script, en orden (sin el UPDATE de control)."""

    found = []
    sql = re.sub(r"--[^\n]*", "", sql)                    # los comentarios del script no son sentencias

    for match in _STATEMENT.finditer(sql):
        statement = " ".join(match.group(1).split())

        if "catalog_identity_control" not in statement:
            found.append(statement)

    return found


def execute(query, sql: str, job_config=None):
    """Ejecuta las escrituras del script con `query` (el `query` del doble). Devuelve el ultimo job, o NOT_SCRIPT si `sql` no es un script de identidad.

    Reactivar: si el UPDATE no afecta ninguna fila, el script real lanza CATALOG_NOT_REACTIVATABLE (RAISE): se reproduce con un BadRequest que lleva esa marca."""

    if not is_identity_script(sql):
        return NOT_SCRIPT

    job = None

    for statement in writes(sql):
        job = query(statement, job_config)

        if statement.upper().startswith("UPDATE") and getattr(job, "num_dml_affected_rows", None) == 0:
            raise BadRequest("CATALOG_NOT_REACTIVATABLE")

    return job

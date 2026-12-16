"""Vista `<tabla>__ref` de un catalogo con campos REFERENCIA (CAT-LOOKUP etapa 3). Modulo PURO: arma el DDL y la firma; no consulta ni escribe en BigQuery.

Pila de lectura: tabla -> `__calc` (si hay calculados) -> `__ref` (si hay referencias) -> `__actual` (Historico). La vista vive en el dataset del DESTINO y por cada campo REFERENCIA agrega dos
columnas internas: `_ref_<CAMPO>_estado` y `_ref_<CAMPO>_presentacion`. No expone ninguna otra columna del origen (CL-16).

NO MULTIPLICA FILAS por construccion (CL-05): cada origen se agrega por su llave normalizada ANTES de unirse (`GROUP BY`), asi que el lado derecho del LEFT JOIN tiene como maximo una fila por
llave, aunque el origen tenga duplicados heredados. La presentacion solo se muestra cuando hay exactamente UNA entidad y UNA fila vigente (CL-14): `MIN` no elige entre duplicados.

Estados, con la misma precedencia que la validacion de escritura: VACIA, NO_ENCONTRADA, CONFLICTO, INACTIVA, OK.
"""

import hashlib
from dataclasses import dataclass

from app.services import reference_keys as rk
from app.services.calculated_view import (
    CATALOG_ID_LABEL,
    MANAGED_BY_LABEL,
    RESOURCE_TYPE_LABEL,
    SIGNATURE_LABEL,
    SIGNATURE_LENGTH,
    CalculatedViewError,
    ViewPlan,
    _label,
)
from app.services.reference_guard import Origin
from app.utils.sql_identifiers import quote_column, validate_resource_part

REFERENCE_SUFFIX = "__ref"
RESOURCE_TYPE_REFERENCE = "reference-view"
COLUMN_PREFIX = "_ref_"

STATE_OK = "OK"
STATE_EMPTY = "VACIA"
STATE_NOT_FOUND = "NO_ENCONTRADA"
STATE_CONFLICT = "CONFLICTO"
STATE_INACTIVE = "INACTIVA"
STATES = (STATE_OK, STATE_EMPTY, STATE_NOT_FOUND, STATE_CONFLICT, STATE_INACTIVE)


@dataclass(frozen=True)
class ReferenceSpec:
    """Un campo REFERENCIA ya validado: columna del destino y origen con su columna de presentacion."""

    campo_id: str
    field_name: str
    tipo: str                        # tipo de la llave (STRING | INT64)
    origin: Origin
    presentation: str                # nombre de la columna de presentacion en el origen
    presentation_tipo: str


def state_column(field_name: str) -> str:
    return f"{COLUMN_PREFIX}{field_name}_estado"


def label_column(field_name: str) -> str:
    return f"{COLUMN_PREFIX}{field_name}_presentacion"


def presentation_header(field_name: str) -> str:
    """Cabecera derivada del archivo exportado (la importacion la ignora)."""

    return f"{field_name} (presentación)"


def state_header(field_name: str) -> str:
    return f"{field_name} (estado)"


def reference_name(table: str) -> str:
    return validate_resource_part(f"{validate_resource_part(table)}{REFERENCE_SUFFIX}")


def reference_ref(project: str, dataset: str, table: str) -> str:
    return ".".join(validate_resource_part(part) for part in (project, dataset, reference_name(table)))


def origin_cte(alias: str, spec: ReferenceSpec) -> str:
    """Una fila por llave normalizada del origen: entidades distintas, filas vigentes y la presentacion de la vigente."""

    origin = spec.origin
    key = origin.key("o")
    active = origin.active("o")

    return (
        f"`{alias}` AS (\n"
        f"  SELECT {key} AS _ref_k,\n"
        f"         COUNT(DISTINCT {origin.entity('o')}) AS _ref_n,\n"
        f"         COUNTIF({active}) AS _ref_v,\n"
        f"         MIN(IF({active}, o.{quote_column(spec.presentation)}, NULL)) AS _ref_p\n"
        f"  FROM `{origin.table}` AS o\n"
        f"  WHERE {key} IS NOT NULL\n"
        f"  GROUP BY _ref_k\n"
        f")"
    )


def reference_columns(alias: str, spec: ReferenceSpec) -> list[str]:
    value = rk.sql_reservation_key(f"t.{quote_column(spec.field_name)}", spec.tipo)
    state = (
        f"CASE WHEN {value} IS NULL THEN '{STATE_EMPTY}' WHEN {alias}._ref_k IS NULL THEN '{STATE_NOT_FOUND}' "
        f"WHEN {alias}._ref_n > 1 OR {alias}._ref_v > 1 THEN '{STATE_CONFLICT}' WHEN {alias}._ref_v = 0 THEN '{STATE_INACTIVE}' ELSE '{STATE_OK}' END"
    )

    return [
        f"{state} AS {quote_column(state_column(spec.field_name))}",
        f"IF({alias}._ref_n = 1 AND {alias}._ref_v = 1, {alias}._ref_p, NULL) AS {quote_column(label_column(spec.field_name))}",
    ]


def build_select(source: str, columns, specs) -> str:
    """SELECT de la vista: columnas explicitas de la fuente mas estado y presentacion de cada referencia."""

    ctes, selected, joins = [], [f"t.{quote_column(name)}" for name in columns], []

    for number, spec in enumerate(specs, start=1):
        alias = f"_ref_o{number}"
        joined = f"r{number}"
        value = rk.sql_reservation_key(f"t.{quote_column(spec.field_name)}", spec.tipo)
        ctes.append(origin_cte(alias, spec))
        selected.extend(reference_columns(joined, spec))
        joins.append(f"LEFT JOIN `{alias}` AS {joined} ON {value} = {joined}._ref_k")

    return "WITH " + ",\n".join(ctes) + "\nSELECT\n  " + ",\n  ".join(selected) + f"\nFROM `{source}` AS t\n" + "\n".join(joins)


def build_reference_plan(project: str, dataset: str, table: str, columns, source: str, specs, ownership_labels: dict) -> ViewPlan:
    """Plan de `<tabla>__ref`. `columns`: columnas de la fuente (`__calc` o tabla); `source`: su referencia completa; `specs`: referencias validadas (al menos una)."""

    names = list(columns)
    present = {name.upper() for name in names}

    if not specs:
        raise CalculatedViewError("El catalogo no tiene campos de referencia con columna fisica.", "no_reference_fields")

    if "REGISTRO_ID" not in present:
        raise CalculatedViewError("La fuente no tiene la columna registro_id: sincronice la tabla.", "table_out_of_sync")

    if any(name.upper().startswith(COLUMN_PREFIX.upper()) for name in names):
        raise CalculatedViewError(f"Un campo del catalogo usa el prefijo reservado «{COLUMN_PREFIX}».", "duplicate_column")

    if any(spec.field_name.upper() not in present for spec in specs):
        raise CalculatedViewError("Un campo de referencia no tiene columna en la fuente: sincronice la tabla.", "table_out_of_sync")

    target = reference_ref(project, dataset, table)
    select_sql = build_select(source, names, specs)
    signature = hashlib.sha256(select_sql.encode("utf-8")).hexdigest()[:SIGNATURE_LENGTH]
    labels = tuple(
        (key, _label(value, key))
        for key, value in (*sorted(ownership_labels.items()), (RESOURCE_TYPE_LABEL, RESOURCE_TYPE_REFERENCE), (SIGNATURE_LABEL, signature))
    )
    labels_sql = ", ".join(f'("{_label(key, "clave")}", "{value}")' for key, value in labels)
    ddl = f"CREATE OR REPLACE VIEW `{target}`\nOPTIONS (labels=[{labels_sql}])\nAS\n{select_sql}"
    output = (*names, *(column for spec in specs for column in (state_column(spec.field_name), label_column(spec.field_name))))

    return ViewPlan(view_ref=target, table_ref=source, select_sql=select_sql, signature=signature, columns=output, labels=labels, ddl=ddl)


def is_owned_reference_view(bq_view, catalog_id: str) -> bool:
    labels = getattr(bq_view, "labels", None) or {}

    return (
        labels.get(MANAGED_BY_LABEL) == "catalog-manager"
        and labels.get(CATALOG_ID_LABEL) == str(catalog_id).strip().lower()
        and labels.get(RESOURCE_TYPE_LABEL) == RESOURCE_TYPE_REFERENCE
        and getattr(bq_view, "table_type", "VIEW") == "VIEW"
    )


def reference_signature(bq_view) -> str | None:
    return (getattr(bq_view, "labels", None) or {}).get(SIGNATURE_LABEL)

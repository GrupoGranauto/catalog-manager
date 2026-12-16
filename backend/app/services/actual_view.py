"""Vista `<tabla>__actual` de un catalogo HISTORICO (H8/H14 de "Historico por vigencia"). Modulo PURO: arma el DDL y la firma; no consulta ni escribe en BigQuery.

`tabla` contiene TODAS las versiones; `tabla__actual` expone solo las versiones EN VIGOR HOY en America/Hermosillo (H14). NO filtra por `_vigencia_hasta IS NULL`: una version futura
programada puede ser la abierta y todavia no esta en vigor, mientras que la version de hoy ya tiene `_vigencia_hasta`:

    _vigencia_desde <= CURRENT_DATE('America/Hermosillo') AND (_vigencia_hasta IS NULL OR CURRENT_DATE('America/Hermosillo') < _vigencia_hasta)

Fuente: `<tabla>__ref` si el catalogo tiene campos REFERENCIA resueltos (CAT-LOOKUP; se apoya en `__calc` o en la tabla); si no, `<tabla>__calc` si el catalogo tiene campos calculados (conserva todas las versiones y calcula sobre cada una), si no la tabla fisica; no existen vistas `__actual_calc`. El SELECT es EXPLICITO
(nunca `SELECT *`), con las columnas de la fuente, y la vista lleva etiquetas de propiedad y una firma del SELECT para detectar drift, igual que `__calc`.
"""

import hashlib

from app.services.calculated_view import (
    CATALOG_ID_LABEL,
    MANAGED_BY_LABEL,
    SIGNATURE_LABEL,
    SIGNATURE_LENGTH,
    RESOURCE_TYPE_LABEL,
    INTERNAL_COLUMNS,
    CalculatedViewError,
    ViewPlan,
    _label,
    _ordered,
    table_ref,
    view_ref,
)
from app.services.temporal_versions import TIMEZONE
from app.utils.sql_identifiers import quote_column, validate_resource_part

ACTUAL_SUFFIX = "__actual"
RESOURCE_TYPE_ACTUAL = "current-view"

IN_FORCE_PREDICATE = (
    f"{quote_column('_vigencia_desde')} <= CURRENT_DATE('{TIMEZONE}') "
    f"AND ({quote_column('_vigencia_hasta')} IS NULL OR CURRENT_DATE('{TIMEZONE}') < {quote_column('_vigencia_hasta')})"
)


def actual_name(table: str) -> str:
    return validate_resource_part(f"{validate_resource_part(table)}{ACTUAL_SUFFIX}")


def actual_ref(project: str, dataset: str, table: str) -> str:
    return ".".join(validate_resource_part(part) for part in (project, dataset, actual_name(table)))


def visible_columns(fields: list[dict], physical_columns, technical_columns) -> list[str]:
    """Columnas de la vista cuando la fuente es la TABLA (sin campos calculados): `registro_id`, las tecnicas que existan, los campos normales ACTIVOS con columna fisica (en el orden logico) y
    las internas que existan. Las columnas fisicas de campos desactivados NO se exponen (igual que `__calc`)."""

    physical = {str(name).upper() for name in physical_columns}

    if "REGISTRO_ID" not in physical:
        raise CalculatedViewError("La tabla fisica no tiene la columna registro_id: sincronice la tabla antes de crear la vista.", "table_out_of_sync")

    columns = ["registro_id"]
    seen = {"REGISTRO_ID"}

    for technical in technical_columns:
        if technical.upper() in physical:
            columns.append(technical)
            seen.add(technical.upper())

    for field in _ordered([f for f in fields if f.get("activo", True)]):
        name = field["nombre_campo"]

        if name.upper() in seen:
            raise CalculatedViewError(f'El nombre de campo "{name}" esta repetido en la vista.', "duplicate_column")

        if name.upper() in physical:
            columns.append(name)
            seen.add(name.upper())

    for internal in INTERNAL_COLUMNS:
        if internal.upper() in physical:
            columns.append(internal)

    return columns


def build_actual_plan(project: str, dataset: str, table: str, columns, source_is_calc: bool, ownership_labels: dict, source: str | None = None) -> ViewPlan:
    """Plan de `<tabla>__actual`. `columns`: nombres de columnas de la fuente (los de `__calc` si `source_is_calc`, o `visible_columns` si es la tabla). `source`: otra fuente ya resuelta
    (la vista `__ref` de un catalogo con campos REFERENCIA), con sus columnas."""

    source = source or (view_ref(project, dataset, table) if source_is_calc else table_ref(project, dataset, table))
    target = actual_ref(project, dataset, table)
    names = list(columns)

    if not names or "registro_id" not in names or "_vigencia_desde" not in names or "_vigencia_hasta" not in names:
        raise CalculatedViewError("La fuente no tiene las columnas de vigencia: sincronice la tabla.", "table_out_of_sync")

    select_sql = "SELECT\n" + ",\n".join(f"  {quote_column(name)}" for name in names) + f"\nFROM `{source}`\nWHERE {IN_FORCE_PREDICATE}"
    signature = hashlib.sha256(select_sql.encode("utf-8")).hexdigest()[:SIGNATURE_LENGTH]
    labels = tuple(
        (key, _label(value, key))
        for key, value in (*sorted(ownership_labels.items()), (RESOURCE_TYPE_LABEL, RESOURCE_TYPE_ACTUAL), (SIGNATURE_LABEL, signature))
    )
    labels_sql = ", ".join(f'("{_label(key, "clave")}", "{value}")' for key, value in labels)
    ddl = f"CREATE OR REPLACE VIEW `{target}`\nOPTIONS (labels=[{labels_sql}])\nAS\n{select_sql}"

    return ViewPlan(view_ref=target, table_ref=source, select_sql=select_sql, signature=signature, columns=tuple(names), labels=labels, ddl=ddl)


def is_owned_actual_view(bq_view, catalog_id: str) -> bool:
    labels = getattr(bq_view, "labels", None) or {}

    return (
        labels.get(MANAGED_BY_LABEL) == "catalog-manager"
        and labels.get(CATALOG_ID_LABEL) == str(catalog_id).strip().lower()
        and labels.get(RESOURCE_TYPE_LABEL) == RESOURCE_TYPE_ACTUAL
        and getattr(bq_view, "table_type", "VIEW") == "VIEW"
    )


def actual_signature(bq_view) -> str | None:
    return (getattr(bq_view, "labels", None) or {}).get(SIGNATURE_LABEL)

"""Vista logica `<tabla>__calc` de un catalogo con campos calculados (fase 3). Modulo PURO: arma el DDL y la firma; no consulta ni escribe en BigQuery.

Reparto de responsabilidades:
  * calculated_fields.render_sql(formula, campos)  -> SOLO la expresion SQL de un campo calculado (motor, fase 1).
  * este modulo                                     -> dataset / tabla / lista de columnas / alias / etiquetas / DDL / firma.
  * catalog_service                                 -> consultar BigQuery, decidir cuando crear, reemplazar o eliminar la vista.

La vista vive en el MISMO dataset que la tabla fisica y se llama `<tabla_bigquery>__calc`. Su SELECT es EXPLICITO (nunca `SELECT *`): evita que una columna nueva o
huerfana de la tabla aparezca sola. Contiene, en el orden logico del catalogo (`orden`): `registro_id`, los campos activos que tienen columna fisica, los campos calculados
activos (`<expresion> AS \\`NOMBRE\\``, en su posicion) y las columnas internas que existan. Las columnas fisicas de campos desactivados NO se exponen.

Deteccion de drift: la firma (`calc_signature`, etiqueta de la vista) es el hash del SELECT que se generaria HOY a partir de la metadata y de las columnas fisicas. Si la
formula, el orden, los campos o las columnas fisicas cambian, la firma esperada cambia y la vista guardada queda "pendiente" sin comparar texto de DDL.

Los identificadores se validan y citan con las utilidades de sql_identifiers; los valores/literales salen del motor (listas cerradas, Decimal, zona IANA validada).
"""

import hashlib
import re
from dataclasses import dataclass

from app.services import calculated_fields
from app.utils.sql_identifiers import quote_column, validate_resource_part

VIEW_SUFFIX = "__calc"
INTERNAL_COLUMNS = ("fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")

MANAGED_BY_LABEL = "managed_by"
CATALOG_ID_LABEL = "catalogo_id"
RESOURCE_TYPE_LABEL = "resource_type"
SIGNATURE_LABEL = "calc_signature"
RESOURCE_TYPE_VIEW = "calculated-view"
SIGNATURE_LENGTH = 40                       # hex de SHA-256 acotado: cabe en un valor de etiqueta (maximo 63)

_LABEL = re.compile(r"[a-z0-9_-]{1,63}")


class CalculatedViewError(ValueError):
    """No se puede construir la vista (formula invalida, dependencia sin columna fisica, nombres repetidos...). `code` la identifica para la capa superior."""

    def __init__(self, message: str, code: str = "calculated_view_error"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ViewPlan:
    view_ref: str            # proyecto.dataset.tabla__calc
    table_ref: str           # proyecto.dataset.tabla
    select_sql: str          # el SELECT (sin CREATE)
    signature: str           # firma del SELECT
    columns: tuple           # nombres de las columnas de salida, en orden
    labels: tuple            # ((clave, valor), ...) etiquetas de la vista
    ddl: str                 # CREATE OR REPLACE VIEW ...


def view_name(table: str) -> str:
    """`<tabla>__calc` validado como UN componente de recurso (sin puntos ni caracteres de control)."""

    return validate_resource_part(f"{validate_resource_part(table)}{VIEW_SUFFIX}")


def view_ref(project: str, dataset: str, table: str) -> str:
    return ".".join(validate_resource_part(part) for part in (project, dataset, view_name(table)))


def table_ref(project: str, dataset: str, table: str) -> str:
    return ".".join(validate_resource_part(part) for part in (project, dataset, table))


def _ordered(fields: list[dict]) -> list[dict]:
    return sorted(fields, key=lambda field: (field["orden"], str(field["campo_id"])))


def _label(value, what: str) -> str:
    text = str(value)

    if not _LABEL.fullmatch(text):
        raise CalculatedViewError(f"Etiqueta no valida ({what}).", "invalid_label")

    return text


@dataclass(frozen=True)
class LookupSource:
    """Catalogo de origen de un cruce, ya resuelto y autorizado por el servicio."""

    table_ref: str           # proyecto.dataset.tabla
    key_column: str          # columna con la que se compara
    value_column: str        # columna que se trae
    value_type: str
    only_active: bool        # el origen conserva bajas: las filas dadas de baja no cuentan


MANY_MATCHES = "Varias coincidencias"


def _matching(expression: str) -> str:
    """Como se comparan dos valores al cruzar: sin mayusculas, acentos ni espacios sobrantes."""

    return f"REGEXP_REPLACE(REGEXP_REPLACE(NORMALIZE(LOWER(TRIM(CAST({expression} AS STRING))), NFD), r'\\pM', ''), r'\\s+', ' ')"


def _lookup_join(alias: str, source: LookupSource, local_column: str) -> str:
    key, value = quote_column(source.key_column), quote_column(source.value_column)
    ref = ".".join(validate_resource_part(part) for part in source.table_ref.split("."))
    # Varias filas con valores distintos: no se elige una. En texto se avisa; en otro tipo queda vacio.
    several = f"'{MANY_MATCHES}'" if source.value_type == "STRING" else "NULL"
    active = " AND `_activo` IS NOT FALSE" if source.only_active else ""

    return (f"LEFT JOIN (\n  SELECT {_matching(key)} AS `llave`, IF(COUNT(DISTINCT {value}) > 1, {several}, ANY_VALUE({value})) AS `valor`\n"
            f"  FROM `{ref}`\n  WHERE {_matching(key)} != ''{active}\n  GROUP BY 1\n) AS `{alias}` ON `{alias}`.`llave` = {_matching(f'`__t`.{quote_column(local_column)}')}")


def build_view_plan(project: str, dataset: str, table: str, fields: list[dict], physical_columns, ownership_labels: dict, technical_columns=(), lookups=None) -> ViewPlan:
    """Plan de la vista para un catalogo. `fields`: campos ACTIVOS (con calculado/calculo); `physical_columns`: nombres de las columnas fisicas de la tabla;
    `ownership_labels`: etiquetas de propiedad (managed_by, catalogo_id). `technical_columns`: columnas tecnicas de vigencia (catalogo historico) que se conservan tras `registro_id` si la tabla las tiene.
    Sin ningun campo calculado activo no hay vista que planear (CalculatedViewError)."""

    physical = {str(name).upper() for name in physical_columns}
    active = [field for field in fields if field.get("activo", True)]
    calculated = [field for field in active if field.get("calculado")]

    if not calculated:
        raise CalculatedViewError("El catalogo no tiene campos calculados activos.", "no_calculated_fields")

    source = table_ref(project, dataset, table)
    target = view_ref(project, dataset, table)

    if "REGISTRO_ID" not in physical:
        raise CalculatedViewError("La tabla fisica no tiene la columna registro_id: sincronice la tabla antes de crear la vista.", "table_out_of_sync")

    columns = [("registro_id", quote_column("registro_id"))]
    seen = {"REGISTRO_ID"}
    joins: dict[str, str] = {}

    for technical in technical_columns:
        if technical.upper() in physical:
            columns.append((technical, quote_column(technical)))
            seen.add(technical.upper())

    for field in _ordered(active):
        name = field["nombre_campo"]

        if name.upper() in seen:
            raise CalculatedViewError(f'El nombre de campo "{name}" esta repetido en la vista.', "duplicate_column")

        if field.get("calculado"):
            try:
                compiled = calculated_fields.validate_formula(field["calculo"], active)
                expression = calculated_fields.render_sql(compiled)
            except calculated_fields.CalculatedFieldValidationError as error:
                raise CalculatedViewError(f'La formula del campo "{name}" no es valida: {error}', "invalid_formula") from error

            missing = [column for column, _ in compiled.columns.values() if column.upper() not in physical]

            if missing:
                raise CalculatedViewError(
                    f'El campo calculado "{name}" depende de columnas que la tabla fisica aun no tiene ({", ".join(missing)}): sincronice la tabla.',
                    "table_out_of_sync",
                )

            if compiled.formula.op == calculated_fields.OP_LOOKUP:
                source_info = (lookups or {}).get(field["campo_id"])

                if source_info is None:
                    raise CalculatedViewError(f'No se puede leer el catalogo de origen del campo "{name}".', "lookup_unavailable")

                alias = calculated_fields.lookup_alias(compiled.formula)
                joins[alias] = _lookup_join(alias, source_info, next(iter(compiled.columns.values()))[0])

            columns.append((name, f"{expression} AS {quote_column(name)}"))
        elif name.upper() in physical:
            columns.append((name, quote_column(name)))
        else:
            continue                                          # campo normal sin columna fisica todavia: no entra a la vista

        seen.add(name.upper())

    for internal in INTERNAL_COLUMNS:
        if internal.upper() in physical:
            columns.append((internal, quote_column(internal)))

    select_sql = "SELECT\n" + ",\n".join(f"  {expression}" for _, expression in columns) + f"\nFROM `{source}`" + "".join([" AS `__t`", *(f"\n{join}" for join in joins.values())] if joins else [])
    signature = hashlib.sha256(select_sql.encode("utf-8")).hexdigest()[:SIGNATURE_LENGTH]

    labels = tuple(
        (key, _label(value, key))
        for key, value in (
            *sorted(ownership_labels.items()),
            (RESOURCE_TYPE_LABEL, RESOURCE_TYPE_VIEW),
            (SIGNATURE_LABEL, signature),
        )
    )
    labels_sql = ", ".join(f'("{_label(key, "clave")}", "{value}")' for key, value in labels)
    ddl = f"CREATE OR REPLACE VIEW `{target}`\nOPTIONS (labels=[{labels_sql}])\nAS\n{select_sql}"

    return ViewPlan(
        view_ref=target, table_ref=source, select_sql=select_sql, signature=signature,
        columns=tuple(name for name, _ in columns), labels=labels, ddl=ddl,
    )


def is_owned_view(bq_view, catalog_id: str) -> bool:
    """La vista la creo Catalog Manager PARA ESTE catalogo (etiquetas de propiedad + tipo de recurso). Una tabla o una vista ajena con el mismo nombre NO cumple."""

    labels = getattr(bq_view, "labels", None) or {}

    return (
        labels.get(MANAGED_BY_LABEL) == "catalog-manager"
        and labels.get(CATALOG_ID_LABEL) == str(catalog_id).strip().lower()
        and labels.get(RESOURCE_TYPE_LABEL) == RESOURCE_TYPE_VIEW
        and getattr(bq_view, "table_type", "VIEW") == "VIEW"
    )


def view_signature(bq_view) -> str | None:
    return (getattr(bq_view, "labels", None) or {}).get(SIGNATURE_LABEL)

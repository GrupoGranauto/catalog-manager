"""A-09: busqueda y filtros de registros traducidos a SQL PARAMETRIZADO.

Antes, buscar y filtrar se hacia despues de traer TODA la tabla (en el navegador y en Python al
exportar). Ahora se aplican en BigQuery, ANTES de LIMIT/OFFSET, con la misma semantica:

- busqueda: el texto (sin mayusculas) aparece en cualquiera de los campos del catalogo;
- fechas: por dia calendario, ambos extremos incluidos (un valor vacio nunca cumple un rango);
- numeros: rango [min, max];  Si/No: igualdad;  texto: "contiene" sin mayusculas;
- lista de valores elegidos (filtro de cabecera): la clave canonica de la celda (misma que
  cell_key del backend y cellKey() del frontend) esta en la lista;
- todos los filtros se combinan con AND.
- campo REFERENCIA (CAT-LOOKUP): la busqueda mira la llave y la presentacion; un filtro admite `by` = `llave` (por omision) o `presentacion`.

Ningun valor del usuario se concatena al SQL: van como parametros. Los nombres de columna salen
del catalogo y se validan como identificadores.
"""

import decimal

from fastapi import HTTPException
from google.cloud import bigquery

from app.services import hermosillo
from app.services.bq_policy import MAX_FILTER_VALUES, MAX_FILTERS, MAX_SEARCH_LENGTH
from app.services.catalog_export_service import _to_date, _to_decimal
from app.utils.sql_identifiers import quote_column

DATE_TYPES = ("DATE", "DATETIME", "TIMESTAMP")
NUMBER_TYPES = ("INT64", "NUMERIC")
FILTER_BY = ("llave", "presentacion")          # solo campos REFERENCIA

# NUMERIC de BigQuery: 29 digitos enteros y 9 decimales.
_NUMERIC_MAX = decimal.Decimal(10) ** 29
_NUMERIC_MIN_EXPONENT = -9


def column(name: str) -> str:
    """Nombre de columna entre comillas invertidas; solo identificadores validos."""

    return quote_column(name or "")


def key_expression(col: str, tipo: str) -> str:
    """Clave canonica de una celda como texto (igual a cell_key de catalog_export_service):
    vacio para NULL; Si/No como true/false; fechas por dia ISO; el resto como texto."""

    tipo = tipo.upper()

    if tipo == "BOOL":
        return f"IFNULL(LOWER(CAST({col} AS STRING)), '')"

    if tipo in DATE_TYPES:
        return f"IFNULL(CAST({day_expression(col, tipo)} AS STRING), '')"

    return f"IFNULL(CAST({col} AS STRING), '')"


def day_expression(col: str, tipo: str) -> str:
    """Dia calendario de una celda de fecha. MOT-03: un TIMESTAMP es un instante y su dia es el de Hermosillo (el que se ve en pantalla); DATE y DATETIME son civiles y no se convierten."""

    return hermosillo.sql_local_day(col) if tipo.upper() == "TIMESTAMP" else f"CAST({col} AS DATE)"


def search_text(col: str, tipo: str) -> str:
    """Texto de una celda para la busqueda. MOT-03: un TIMESTAMP se busca como se ve (hora de Hermosillo), no en UTC."""

    return hermosillo.sql_local_text(col) if tipo.upper() == "TIMESTAMP" else f"CAST({col} AS STRING)"


class Condition:
    """Fragmento WHERE (sin la palabra WHERE) y sus parametros."""

    def __init__(self):
        self.parts: list[str] = []
        self.params: list = []
        self._counter = 0

    def param(self, kind: str, value, array: bool = False) -> str:
        self._counter += 1
        name = f"q{self._counter}"

        if array:
            self.params.append(bigquery.ArrayQueryParameter(name, kind, value))
        else:
            self.params.append(bigquery.ScalarQueryParameter(name, kind, value))

        return f"@{name}"

    def add(self, sql: str) -> None:
        self.parts.append(sql)

    @property
    def sql(self) -> str:
        return " AND ".join(f"({part})" for part in self.parts)

    def __bool__(self) -> bool:
        return bool(self.parts)


def _numeric(value, label: str) -> decimal.Decimal | None:
    number = _to_decimal(value, label)

    if number is None:
        return None

    if not number.is_finite() or abs(number) >= _NUMERIC_MAX or number.as_tuple().exponent < _NUMERIC_MIN_EXPONENT:
        raise HTTPException(status_code=400, detail=f"Numero no valido en el filtro de {label}: {value}")

    return number


def order_clause(fields: list[dict], name: str, direction: str) -> tuple[str, dict]:
    """(expresion de ORDER BY, campo) para ordenar la lista por UNA columna. El nombre solo puede ser el de un campo del catalogo; el texto ignora mayusculas y acentos."""

    field = next((f for f in fields if f["nombre_campo"].upper() == str(name).upper()), None)

    if field is None or field["tipo"].upper() == "IMAGEN" or direction not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="El orden solicitado no es valido")

    shown = field.get("_presentacion") or {"columna": field["nombre_campo"], "tipo": field["tipo"]}          # una referencia se ordena por lo que se ve
    expression = column(shown["columna"])

    if shown["tipo"].upper() in ("STRING", "TEXT"):
        expression = f"REGEXP_REPLACE(NORMALIZE(LOWER({expression}), NFD), r'\\pM', '')"

    return f"{expression} {direction.upper()} NULLS LAST", field


def validate_search(search) -> str:
    text = (search or "").strip()

    if len(text) > MAX_SEARCH_LENGTH:
        raise HTTPException(status_code=400, detail=f"La busqueda no puede pasar de {MAX_SEARCH_LENGTH} caracteres")

    return text


def build_condition(fields: list[dict], search: str | None, filters: list | None) -> Condition:
    """Condicion SQL de busqueda + filtros. Lanza 400 ante filtros invalidos (mismos criterios
    que el filtrado en Python que reemplaza)."""

    condition = Condition()
    by_name = {f["nombre_campo"].upper(): f for f in fields}

    # --- busqueda en todos los campos --------------------------------------------------
    needle = validate_search(search).lower()

    if needle and fields:
        placeholder = condition.param("STRING", needle)
        searched = [(f["nombre_campo"], f["tipo"]) for f in fields] + [(f["_presentacion"]["columna"], f["_presentacion"]["tipo"]) for f in fields if f.get("_presentacion")]
        any_field = " OR ".join(
            f"STRPOS(LOWER({search_text(column(searched_column), searched_type)}), {placeholder}) > 0" for searched_column, searched_type in searched
        )
        condition.add(any_field)

    # --- filtros de columna ---------------------------------------------------------------
    filters = filters or []

    if not isinstance(filters, list) or len(filters) > MAX_FILTERS:
        raise HTTPException(status_code=400, detail="Los filtros no son validos")

    for flt in filters:
        if not isinstance(flt, dict):
            raise HTTPException(status_code=400, detail="Los filtros no son validos")

        field = by_name.get(str(flt.get("field", "")).upper())

        if not field:
            raise HTTPException(
                status_code=400,
                detail=f"Filtro sobre una columna que no existe: {flt.get('field')}",
            )

        name = field["nombre_campo"]
        col = column(name)
        tipo = field["tipo"].upper()
        by = flt.get("by")

        if by is not None:
            presentation = field.get("_presentacion")

            if by not in FILTER_BY or presentation is None:
                raise HTTPException(status_code=400, detail=f"En {name}, el filtro por «by» no es valido")

            if by == "presentacion":
                col = column(presentation["columna"])
                tipo = presentation["tipo"].upper()

        if tipo in DATE_TYPES:
            start = _to_date(flt["from"], name) if flt.get("from") else None
            end = _to_date(flt["to"], name) if flt.get("to") else None

            if start and end and start > end:
                raise HTTPException(status_code=400, detail=f"En {name}, la fecha inicial es posterior a la final")

            if start:
                condition.add(f"{day_expression(col, tipo)} >= {condition.param('DATE', start)}")

            if end:
                condition.add(f"{day_expression(col, tipo)} <= {condition.param('DATE', end)}")

        elif tipo in NUMBER_TYPES:
            low = _numeric(flt.get("min"), name)
            high = _numeric(flt.get("max"), name)

            if low is not None and high is not None and low > high:
                raise HTTPException(status_code=400, detail=f"En {name}, el minimo es mayor que el maximo")

            if low is not None:
                condition.add(f"{col} >= {condition.param('NUMERIC', low)}")

            if high is not None:
                condition.add(f"{col} <= {condition.param('NUMERIC', high)}")

        elif tipo == "BOOL":
            raw = flt.get("value")

            if raw is not None and str(raw) != "":
                condition.add(f"{col} = {condition.param('BOOL', str(raw).lower() in ('true', '1'))}")

        else:
            text = str(flt.get("value") or "").strip().lower()

            if text:
                condition.add(f"STRPOS(LOWER(CAST({col} AS STRING)), {condition.param('STRING', text)}) > 0")

        # Lista blanca de valores (filtro de cabecera). Lista vacia = no mostrar nada.
        values = flt.get("values")

        if isinstance(values, list):
            if len(values) > MAX_FILTER_VALUES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Demasiados valores elegidos en {name} (maximo {MAX_FILTER_VALUES}); usa el filtro de texto",
                )

            selected = sorted({str(v) for v in values})
            condition.add(f"{key_expression(col, tipo)} IN UNNEST({condition.param('STRING', selected, array=True)})")

    return condition


def referenced_fields(fields: list[dict], search: str | None, filters: list | None) -> list[dict]:
    """Campos cuya columna referencia `build_condition` para esta busqueda y estos filtros (sin repetir). Se llama DESPUES de `build_condition` (que ya valido los filtros):
    la busqueda toca todos los campos; cada filtro, el suyo."""

    referenced: dict[str, dict] = {}
    by_name = {f["nombre_campo"].upper(): f for f in fields}

    if validate_search(search) and fields:
        referenced.update(by_name)

    for flt in filters or []:
        field = by_name.get(str(flt.get("field", "")).upper()) if isinstance(flt, dict) else None

        if field:
            referenced[field["nombre_campo"].upper()] = field

    return list(referenced.values())


def where_clause(condition: Condition) -> str:
    return f"WHERE {condition.sql}" if condition else ""


__all__ = [
    "Condition", "build_condition", "column", "key_expression", "order_clause", "referenced_fields", "validate_search", "where_clause",
    "DATE_TYPES", "NUMBER_TYPES",
]

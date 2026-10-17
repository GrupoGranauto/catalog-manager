import csv
import datetime
import decimal
import io

from fastapi import HTTPException
from openpyxl import Workbook

FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


def _cell_value(value):
    if value is None:
        return None

    if isinstance(value, decimal.Decimal):
        return float(value)

    if isinstance(value, datetime.datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value

    return value


def _csv_text(value) -> str:
    if value is None:
        return ""

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime.datetime) else value.isoformat()

    text = str(value)

    # Excel ejecuta como formula los textos que empiezan con estos simbolos.
    if text.startswith(FORMULA_PREFIXES):
        return "'" + text

    return text


def _to_date(value, label: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Fecha no valida en el filtro de {label}: {value}",
        )


def _to_decimal(value, label: str):
    if value is None or str(value).strip() == "":
        return None

    try:
        return decimal.Decimal(str(value))
    except decimal.InvalidOperation:
        raise HTTPException(
            status_code=400,
            detail=f"Numero no valido en el filtro de {label}: {value}",
        )


def cell_key(value, tipo: str) -> str:
    """Texto canonico de una celda para comparar contra la lista de valores
    elegidos en un filtro de cabecera. Debe coincidir con cellKey() de
    frontend/src/lib/columnFilters.ts."""

    if value is None:
        return ""

    if isinstance(value, bool):
        return "true" if value else "false"

    if tipo in ("DATE", "DATETIME", "TIMESTAMP"):
        day = value.date() if isinstance(value, datetime.datetime) else value
        return day.isoformat()

    if tipo in ("INT64", "NUMERIC"):
        try:
            return format(decimal.Decimal(str(value)).normalize(), "f")
        except decimal.InvalidOperation:
            return str(value)

    return str(value)


class CatalogExportService:

    def apply_search(
        self,
        records: list[dict],
        fields: list[dict],
        term: str,
    ) -> list[dict]:
        needle = term.strip().lower()

        if not needle:
            return records

        names = [f["nombre_campo"] for f in fields]

        return [
            record
            for record in records
            if any(
                record.get(name) is not None
                and needle in str(record.get(name)).lower()
                for name in names
            )
        ]

    def apply_filters(
        self,
        records: list[dict],
        fields: list[dict],
        filters: list[dict],
    ) -> list[dict]:
        # 1) rangos / "contiene" / Si-No; 2) lista de valores elegidos
        # (como el filtro de cabecera de Excel). Ambos se combinan con AND.
        records = self._apply_bound_filters(records, fields, filters)

        by_name = {f["nombre_campo"].upper(): f for f in fields}

        for flt in filters:
            values = flt.get("values")

            if not isinstance(values, list):
                continue

            field = by_name.get(str(flt.get("field", "")).upper())

            if not field:
                continue

            selected = {str(v) for v in values}
            column = field["nombre_campo"]
            tipo = field["tipo"].upper()

            records = [
                r for r in records
                if cell_key(r.get(column), tipo) in selected
            ]

        return records

    def _apply_bound_filters(
        self,
        records: list[dict],
        fields: list[dict],
        filters: list[dict],
    ) -> list[dict]:
        by_name = {f["nombre_campo"].upper(): f for f in fields}
        checks = []

        for flt in filters:
            field = by_name.get(str(flt.get("field", "")).upper())

            if not field:
                raise HTTPException(
                    status_code=400,
                    detail=f"Filtro sobre una columna que no existe: {flt.get('field')}",
                )

            column = field["nombre_campo"]
            tipo = field["tipo"].upper()

            if tipo in ("DATE", "DATETIME", "TIMESTAMP"):
                start = _to_date(flt["from"], column) if flt.get("from") else None
                end = _to_date(flt["to"], column) if flt.get("to") else None

                if start is None and end is None:
                    continue

                if start and end and start > end:
                    raise HTTPException(
                        status_code=400,
                        detail=f"En {column}, la fecha inicial es posterior a la final",
                    )

                def check(record, column=column, start=start, end=end):
                    value = record.get(column)

                    if value is None:
                        return False

                    day = value.date() if isinstance(value, datetime.datetime) else value

                    return (start is None or day >= start) and (end is None or day <= end)

            elif tipo in ("INT64", "NUMERIC"):
                low = _to_decimal(flt.get("min"), column)
                high = _to_decimal(flt.get("max"), column)

                if low is None and high is None:
                    continue

                if low is not None and high is not None and low > high:
                    raise HTTPException(
                        status_code=400,
                        detail=f"En {column}, el minimo es mayor que el maximo",
                    )

                def check(record, column=column, low=low, high=high):
                    value = record.get(column)

                    if value is None:
                        return False

                    number = decimal.Decimal(str(value))

                    return (low is None or number >= low) and (high is None or number <= high)

            elif tipo == "BOOL":
                raw = flt.get("value")

                if raw is None or str(raw) == "":
                    continue

                wanted = str(raw).lower() in ("true", "1")

                def check(record, column=column, wanted=wanted):
                    value = record.get(column)

                    return value is not None and bool(value) == wanted

            else:
                text = str(flt.get("value") or "").strip().lower()

                if not text:
                    continue

                def check(record, column=column, text=text):
                    value = record.get(column)

                    return value is not None and text in str(value).lower()

            checks.append(check)

        return [r for r in records if all(c(r) for c in checks)]

    def build_csv(self, fields: list[dict], records: list[dict]) -> bytes:
        buffer = io.StringIO()
        writer = csv.writer(buffer)

        writer.writerow([f["nombre_campo"] for f in fields])

        for record in records:
            writer.writerow(
                [_csv_text(record.get(f["nombre_campo"])) for f in fields]
            )

        # BOM para que Excel abra bien los acentos.
        return ("﻿" + buffer.getvalue()).encode("utf-8")

    def build_xlsx(self, fields: list[dict], records: list[dict]) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Registros"

        sheet.append([f["nombre_campo"] for f in fields])

        for record in records:
            sheet.append(
                [_cell_value(record.get(f["nombre_campo"])) for f in fields]
            )

        # Los textos como "=1+1" no deben convertirse en formulas.
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"

        buffer = io.BytesIO()
        workbook.save(buffer)

        return buffer.getvalue()


catalog_export_service = CatalogExportService()

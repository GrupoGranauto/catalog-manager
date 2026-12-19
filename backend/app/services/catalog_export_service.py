import csv
import datetime
import decimal
import io

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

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

    # Excel ejecuta como formula los textos que empiezan con estos simbolos. "-" solo en TEXTO: un numero negativo
    # (INT64/NUMERIC) debe seguir siendo numero.
    if text.startswith(FORMULA_PREFIXES) or (isinstance(value, str) and text.startswith("-")):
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

    def build_csv(self, fields: list[dict], records: list[dict]) -> bytes:
        buffer = io.StringIO()
        writer = csv.writer(buffer)

        writer.writerow([f.get("encabezado") or f["nombre_campo"] for f in fields])

        for record in records:
            writer.writerow(
                [_csv_text(record.get(f["nombre_campo"])) for f in fields]
            )

        # BOM para que Excel abra bien los acentos.
        return ("﻿" + buffer.getvalue()).encode("utf-8")

    def build_xlsx(self, fields: list[dict], records: list[dict]) -> bytes:
        # PERF-5: modo de solo escritura. El modo normal guarda un objeto por celda (con el tope de 1 M de celdas,
        # cientos de MB por exportacion); este escribe las filas conforme llegan.
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("Registros")

        sheet.append([f.get("encabezado") or f["nombre_campo"] for f in fields])

        for record in records:
            sheet.append([self._xlsx_cell(sheet, record.get(f["nombre_campo"])) for f in fields])

        buffer = io.BytesIO()
        workbook.save(buffer)

        return buffer.getvalue()

    @staticmethod
    def _xlsx_cell(sheet, raw):
        value = _cell_value(raw)

        if not isinstance(value, str):
            return value

        # Los textos como "=1+1" no deben convertirse en formulas.
        cell = WriteOnlyCell(sheet, value=value)
        cell.data_type = "s"

        return cell


catalog_export_service = CatalogExportService()

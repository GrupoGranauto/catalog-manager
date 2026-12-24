import csv
import datetime
import decimal
import io

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from app.services import hermosillo
from app.services import timestamp_source

FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


def _cell_value(value):
    if value is None:
        return None

    if isinstance(value, decimal.Decimal):
        return float(value)

    if isinstance(value, datetime.datetime):
        if not hermosillo.is_instant(value):
            return value                                  # DATETIME: hora civil, tal cual

        # MOT-03: un instante (TIMESTAMP) se escribe en hora de Hermosillo, sin zona (Excel no la tiene). Al importar, una hora sin zona es de Hermosillo: el instante vuelve igual.
        local = hermosillo.to_local(value)

        # Excel guarda la hora con precision de milisegundos: con fraccion de segundo se escribe como texto con desfase, que se relee exacto.
        # Igual si no hay hora local (primeras horas del ano 1): sin desfase se leeria como otro instante. Y antes de 1900: Excel no tiene esas fechas (1899-12-31 queda como hora sin dia).
        if local.microsecond or local.tzinfo is not hermosillo.ZONE or local.year < 1900:
            return local.isoformat(sep=" ")

        return local.replace(tzinfo=None)

    return value


def _csv_text(value) -> str:
    if value is None:
        return ""

    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    if isinstance(value, (datetime.datetime, datetime.date)):
        if isinstance(value, datetime.datetime):
            # MOT-03: un instante sale en hora de Hermosillo CON su desfase (-07:00): inequivoco y se relee como el mismo instante. DATETIME (sin zona) no se convierte.
            return (hermosillo.to_local(value) if hermosillo.is_instant(value) else value).isoformat(sep=" ")

        return value.isoformat()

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
        if hermosillo.is_instant(value):
            return hermosillo.local_day(value).isoformat()          # MOT-03: el dia de Hermosillo (igual que key_expression)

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
        workbook.properties.keywords = timestamp_source.MARKER          # MOT-03: las horas sin zona del libro son de Hermosillo
        sheet = workbook.create_sheet(timestamp_source.EXPORT_SHEET)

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

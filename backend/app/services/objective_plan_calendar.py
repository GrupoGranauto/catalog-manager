"""CAT-OBJETIVOS: tabla de dias de la organizacion. De ella salen los periodos de un plan, para no escribir las fechas a mano.

La ruta `proyecto.dataset.tabla` la guarda un superadministrador, asi que moverla de dataset no pide publicar nada. La tabla solo necesita cuatro columnas:
`mes_nissan`, `periodo` (SEMANA n o CIERRE), `periodo_desde` y `periodo_hasta`. Las claves siguen la convencion de la vista de BI ("AAAA-MM", "AAAA-MM SEMANA n",
"AAAA-MM CIERRE"). Modulo puro: no consulta nada.
"""

import re
from datetime import date

from app.services import objective_plan as op

MAX_MONTHS = 24
SPLITS = ("meses", "semanas")

_TABLE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]\.[A-Za-z0-9_]{1,1024}\.[A-Za-z0-9_]{1,1024}")
_MONTH = re.compile(r"(20\d{2})-(0[1-9]|1[0-2])")


def _invalid(message: str) -> op.PlanError:
    return op.PlanError("PLAN_CALENDAR_INVALID", message, 400)


def clean_table(value: str) -> str:
    """Ruta completa y sin comillas; vacia = sin tabla."""

    table = (value or "").strip().strip("`")

    if table and not _TABLE.fullmatch(table):
        raise _invalid("Escribe la tabla como proyecto.dataset.tabla.")

    return table


def month_range(first: str, months: int) -> tuple[date, date]:
    """Primer dia del primer y del ultimo mes pedidos."""

    found = _MONTH.fullmatch(first or "")

    if not found or not 1 <= months <= MAX_MONTHS:
        raise _invalid(f"Indica el primer mes (AAAA-MM) y entre 1 y {MAX_MONTHS} meses.")

    year, month = int(found.group(1)), int(found.group(2))
    end = year * 12 + month - 1 + months - 1

    return date(year, month, 1), date(end // 12, end % 12 + 1, 1)


def query(table: str) -> str:
    return (f"SELECT DISTINCT FORMAT_DATE('%Y-%m', CAST(mes_nissan AS DATE)) AS mes, UPPER(TRIM(periodo)) AS periodo, "
            f"CAST(periodo_desde AS DATE) AS desde, CAST(periodo_hasta AS DATE) AS hasta "
            f"FROM `{clean_table(table)}` WHERE CAST(mes_nissan AS DATE) BETWEEN @desde AND @hasta ORDER BY mes, desde")


def periods(rows: list[dict], split: str, first: str, months: int) -> list[dict]:
    """Periodos del plan a partir de las filas del calendario. Un mes sin filas detiene todo: nunca se entrega un calendario con huecos."""

    if split not in SPLITS:
        raise _invalid("Elige dividir por meses o por semanas.")

    start, _ = month_range(first, months)
    expected = [f"{(start.year * 12 + start.month - 1 + i) // 12}-{(start.month - 1 + i) % 12 + 1:02d}" for i in range(months)]
    by_month = {month: [row for row in rows if row["mes"] == month] for month in expected}
    missing = [month for month, found in by_month.items() if not found]

    if missing:
        raise _invalid(f"La tabla de días no tiene el mes {missing[0]}.")

    if split == "meses":
        result = [{"key": month, "start": min(row["desde"] for row in found), "end": max(row["hasta"] for row in found)} for month, found in by_month.items()]
    else:
        result = [{"key": f"{month} {row['periodo']}", "start": row["desde"], "end": row["hasta"]}
                  for month, found in by_month.items() for row in sorted(found, key=lambda row: row["desde"])]

    if len({item["key"] for item in result}) != len(result):
        raise _invalid("La tabla de días repite un periodo con fechas distintas.")

    return [{"key": item["key"], "start": item["start"].isoformat(), "end": item["end"].isoformat()} for item in result]

"""MOT-03: zona de negocio America/Hermosillo (UTC-7 fijo, sin horario de verano desde 1999; igual que temporal_service y el formulario del frontend).

Un TIMESTAMP es un INSTANTE (BigQuery lo devuelve con zona UTC): aqui solo se cambia como se MUESTRA o se LEE, nunca el instante guardado. DATE y DATETIME son civiles y no pasan por este modulo.
"""

import datetime

OFFSET_HOURS = -7
ZONE = datetime.timezone(datetime.timedelta(hours=OFFSET_HOURS), "America/Hermosillo")

# Fragmento SQL de la misma conversion (desfase fijo, sin tablas de zona: coincide con ZONE para cualquier fecha). Se usa solo sobre columnas TIMESTAMP.
SQL_SHIFT = "INTERVAL 7 HOUR"


def is_instant(value) -> bool:
    """Un datetime con zona es un instante (TIMESTAMP); uno sin zona es hora civil (DATETIME) y no se toca."""

    return isinstance(value, datetime.datetime) and value.tzinfo is not None


def to_local(value: datetime.datetime) -> datetime.datetime:
    """El mismo instante expresado en hora de Hermosillo (con su desfase). En las primeras horas del ano 1 no existe hora local: se devuelve en UTC."""

    try:
        return value.astimezone(ZONE)
    except OverflowError:
        return value.astimezone(datetime.timezone.utc)


def local_day(value: datetime.datetime) -> datetime.date:
    return to_local(value).date()


def read_timestamp(text: str) -> datetime.datetime:
    """Lee el texto de un TIMESTAMP del archivo y devuelve el instante en UTC. Sin zona = hora de Hermosillo; con `Z` o desfase explicito se respeta. Lanza ValueError si no es una fecha y hora o esta fuera del rango admitido."""

    moment = datetime.datetime.fromisoformat(text)

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZONE)

    try:
        instant = moment.astimezone(datetime.timezone.utc)
        instant.astimezone(ZONE)                       # tambien tiene que poder mostrarse en hora de Hermosillo
    except OverflowError:
        raise ValueError(f"'{text}' está fuera del rango de fechas admitido") from None

    return instant


def sql_local_day(column: str) -> str:
    """DATE de Hermosillo de una columna TIMESTAMP."""

    return f"DATE(TIMESTAMP_SUB({column}, {SQL_SHIFT}))"


def sql_local_text(column: str) -> str:
    """Texto `AAAA-MM-DD HH:MM:SS` de Hermosillo de una columna TIMESTAMP (lo mismo que ve la persona en pantalla)."""

    return f"FORMAT_TIMESTAMP('%F %T', TIMESTAMP_SUB({column}, {SQL_SHIFT}))"

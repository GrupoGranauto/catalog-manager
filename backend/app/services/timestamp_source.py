"""MOT-03: de que zona vienen las fechas y horas SIN zona de un archivo importado. Nunca se adivina.

Un TIMESTAMP escrito sin zona solo se interpreta cuando se sabe de que zona viene:
1. el archivo XLSX lo declara (marca que la aplicacion escribe en sus exportaciones y plantillas): hora de Hermosillo;
2. quien importa declara la zona (`zona_origen`; en la web, el selector «Zona de origen»).
En cualquier otro caso la importacion se detiene ANTES de escribir nada y pide la zona. Nada del libro distingue con seguridad una exportacion anterior a MOT-03
(el nombre de la hoja y el autor `openpyxl` los puede tener cualquier archivo), asi que no se reconoce sola. Las fechas con `Z` o desfase explicito se respetan siempre.
DATE y DATETIME son civiles: no pasan por aqui.
"""

import datetime
import io

from fastapi import HTTPException
from openpyxl import load_workbook

from app.services import hermosillo

HERMOSILLO = "America/Hermosillo"
UTC = "UTC"
ZONES = {HERMOSILLO: hermosillo.ZONE, UTC: datetime.timezone.utc}

# Marca en las propiedades del libro (docProps/core.xml); Excel la conserva al guardar.
MARKER = "catalog-manager:timestamps=America/Hermosillo"

EXPORT_SHEET = "Registros"

# Codigo estable: la web muestra con el el selector de zona. El mensaje no pasa de 300 caracteres (la web descarta textos mas largos).
ZONE_REQUIRED_CODE = "IMPORT_SOURCE_ZONE_REQUIRED"
ZONE_REQUIRED_MESSAGE = (
    "No se importó nada: hay fechas y horas sin zona horaria. Elige la zona de origen de esos datos, "
    "o escribe cada una con su desfase (por ejemplo -07:00, o Z si es UTC)."
)


def check_declared(declared: str | None) -> str | None:
    """Valida `zona_origen`; vacio = no se declaro."""

    if declared is None or declared == "":
        return None

    if declared not in ZONES:
        raise HTTPException(status_code=400, detail=f"Zona de origen no válida: usa {HERMOSILLO} o {UTC}.")

    return declared


def file_zone(filename: str, content: bytes) -> str | None:
    """Zona que el propio archivo acredita, o None. El archivo ya paso los controles de `parse_tabular_file` (A-08)."""

    if not (filename or "").lower().endswith(".xlsx"):
        return None                                    # un CSV no tiene metadatos: sin desfase es ambiguo

    workbook = None

    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)

        return HERMOSILLO if MARKER in (workbook.properties.keywords or "") else None
    except Exception:  # noqa: BLE001  (propiedades ilegibles: sin evidencia)
        return None
    finally:
        if workbook is not None:
            workbook.close()


def resolve(filename: str, content: bytes, declared: str | None = None) -> tuple[str | None, str | None]:
    """(zona, origen) con origen `archivo` o `declarada`; (None, None) si no se sabe."""

    declared = check_declared(declared)
    evidence = file_zone(filename, content)

    if evidence:
        if declared and declared != evidence:
            raise HTTPException(status_code=400, detail="El archivo indica que sus horas son de Hermosillo (UTC-7); no se puede leer como UTC. No se importó nada.")

        return evidence, "archivo"

    return (declared, "declarada") if declared else (None, None)


def _naive_moment(value) -> datetime.datetime | None:
    """La fecha y hora SIN zona de una celda, o None si ya trae zona o no es una fecha (eso lo juzga la validacion normal)."""

    if isinstance(value, datetime.datetime):
        return value if value.tzinfo is None else None

    if isinstance(value, datetime.date):
        return datetime.datetime.combine(value, datetime.time())

    if not isinstance(value, str) or not value.strip():
        return None

    try:
        moment = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None

    return moment if moment.tzinfo is None else None


def localize(data_rows: list, columns: dict[int, str], filename: str, content: bytes, declared: str | None = None) -> tuple[list, dict | None]:
    """Devuelve las filas con cada fecha y hora sin zona de las columnas TIMESTAMP (`columns`: indice -> nombre) escrita CON su desfase, y la zona
    aplicada `{"zona", "origen"}` (None si no hizo falta). Conserva los microsegundos. Sin saber la zona y con horas sin ella: 400 con codigo, sin escribir nada."""

    if not columns:
        check_declared(declared)
        return data_rows, None

    found = []                                          # (fila, columna, fecha y hora sin zona)

    for row_position, row in enumerate(data_rows):
        for index in columns:
            if index < len(row):
                moment = _naive_moment(row[index])

                if moment is not None:
                    found.append((row_position, index, moment))

    if not found:
        check_declared(declared)
        return data_rows, None

    zone, source = resolve(filename, content, declared)

    if zone is None:
        message = f"{ZONE_REQUIRED_MESSAGE} Primera: fila {found[0][0] + 2}; en total {len(found)}."

        raise HTTPException(status_code=400, detail={"code": ZONE_REQUIRED_CODE, "message": message})

    rows = list(data_rows)
    copied = set()

    for row_position, index, moment in found:
        if row_position not in copied:
            rows[row_position] = list(rows[row_position])
            copied.add(row_position)

        rows[row_position][index] = moment.replace(tzinfo=ZONES[zone]).isoformat(sep=" ")

    return rows, {"zona": zone, "origen": source}


def assert_readable(data_rows: list, columns: dict[int, str]) -> None:
    """Para la carga SIN validacion por fila (`import-file` sin `columns`): un TIMESTAMP que no se puede leer se enviaria tal cual y BigQuery podria
    tomarlo como UTC, o el catalogo quedaria a medias. Se comprueba antes de crear nada."""

    for row_position, row in enumerate(data_rows):
        for index, name in columns.items():
            value = row[index] if index < len(row) else None

            if value is None or (isinstance(value, str) and not value.strip()):
                continue

            try:
                hermosillo.read_timestamp(value.isoformat() if isinstance(value, datetime.date) else str(value).strip())
            except ValueError:
                raise HTTPException(status_code=400, detail=f"No se importó nada: la fila {row_position + 2} tiene una fecha y hora no válida o fuera de rango.") from None

"""Tipo de catalogo (`tipo_catalogo`): modulo PURO (no consulta BigQuery). Paso A de "Soporte para catalogos normales y de objetivos"; ver docs/catalog-types.md.

  * Valores: `normal` y `objetivos` (minusculas en la metadata). No hay mas tipos.
  * `tipo_catalogo` is immutable after catalog creation in v1: se elige al crear el catalogo y no existe ningun camino (endpoint, PUT, script de la aplicacion) que lo cambie.
  * Compatibilidad: un catalogo SIN valor (columna NULL, o metadata anterior a la migracion) es `normal`. `effective_catalog_type` es el unico lugar donde se aplica ese valor por defecto
    en Python; las consultas SQL hacen lo mismo con COALESCE(tipo_catalogo, 'normal').
  * Un catalogo de objetivos no permite imagenes (D4).
  * Los requisitos minimos de un catalogo de objetivos NO se deciden aqui: viven en objective_integrity (regla) y objective_rules (decisiones de servicio).

Los rechazos usan `detail = {"code", "message"}` (codigo estable de maquina + mensaje para el usuario), como la estructura de campos.
"""

from fastapi import HTTPException

TYPE_NORMAL = "normal"
TYPE_OBJECTIVES = "objetivos"
CATALOG_TYPES = (TYPE_NORMAL, TYPE_OBJECTIVES)
DEFAULT_CATALOG_TYPE = TYPE_NORMAL

CATALOG_TYPE_INVALID = "CATALOG_TYPE_INVALID"
OBJECTIVE_IMAGES_NOT_ALLOWED = "OBJECTIVE_IMAGES_NOT_ALLOWED"
CATALOG_TYPE_IMPORT_NOT_SUPPORTED = "CATALOG_TYPE_IMPORT_NOT_SUPPORTED"

MSG_CATALOG_TYPE_INVALID = "El tipo de catálogo no es válido. Usa «normal» u «objetivos»."
MSG_OBJECTIVE_IMAGES_NOT_ALLOWED = "Un catálogo de objetivos no permite imágenes. Crea el catálogo sin imágenes o elige el tipo normal."
MSG_CATALOG_TYPE_IMPORT_NOT_SUPPORTED = "Crear un catálogo desde un archivo solo está disponible para catálogos normales."


class CatalogTypeRejection(HTTPException):
    """Rechazo del tipo de catalogo con codigo estable. 400: es un dato de entrada invalido o una combinacion no permitida; no se escribe nada."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(status_code=status_code, detail={"code": code, "message": message})
        self.code = code


def validate_catalog_type(value) -> str:
    """Tipo canonico (minusculas). `None` -> normal (clientes anteriores que no envian el tipo). Cualquier otro valor que no sea un texto `normal`/`objetivos` se rechaza: nunca se
    adivina ni se corrige un valor desconocido."""

    if value is None:
        return DEFAULT_CATALOG_TYPE

    if not isinstance(value, str):
        raise CatalogTypeRejection(CATALOG_TYPE_INVALID, MSG_CATALOG_TYPE_INVALID)

    canonical = value.strip().lower()

    if canonical not in CATALOG_TYPES:
        raise CatalogTypeRejection(CATALOG_TYPE_INVALID, MSG_CATALOG_TYPE_INVALID)

    return canonical


def effective_catalog_type(catalog: dict | None) -> str:
    """Tipo efectivo de una fila de metadata: el guardado si es valido; NULL/ausente (metadata anterior) -> normal. Un valor guardado que no es valido tambien se trata como normal:
    la metadata anterior nunca debe romper una lectura (la escritura es la que valida)."""

    value = (catalog or {}).get("tipo_catalogo")

    if isinstance(value, str) and value.strip().lower() in CATALOG_TYPES:
        return value.strip().lower()

    return DEFAULT_CATALOG_TYPE


def is_objectives(catalog: dict | None) -> bool:
    return effective_catalog_type(catalog) == TYPE_OBJECTIVES


def validate_creation(tipo_catalogo, permite_imagenes) -> str:
    """Validacion de la CREACION, antes de tocar BigQuery o el FTPS: devuelve el tipo canonico. Objetivos + imagenes se rechaza (D4)."""

    canonical = validate_catalog_type(tipo_catalogo)

    if canonical == TYPE_OBJECTIVES and bool(permite_imagenes):
        raise CatalogTypeRejection(OBJECTIVE_IMAGES_NOT_ALLOWED, MSG_OBJECTIVE_IMAGES_NOT_ALLOWED)

    return canonical


def validate_import_type(value) -> str:
    """Crear desde archivo es solo `normal` (D6). Un valor invalido es CATALOG_TYPE_INVALID; `objetivos` se rechaza de forma explicita (no se ignora en silencio)."""

    canonical = validate_catalog_type(value)

    if canonical != TYPE_NORMAL:
        raise CatalogTypeRejection(CATALOG_TYPE_IMPORT_NOT_SUPPORTED, MSG_CATALOG_TYPE_IMPORT_NOT_SUPPORTED)

    return canonical

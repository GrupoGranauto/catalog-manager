"""Integridad de la configuracion de imagenes de un catalogo (modulo PURO: no consulta BigQuery ni conoce HTTP).

Invariante: si `permite_imagenes` es verdadero, el catalogo conserva siempre
  * al menos un campo de tipo IMAGEN ACTIVO, y
  * un `campo_nombre_imagen` que existe y esta ACTIVO (si el catalogo lo tiene configurado).

Con `permite_imagenes` falso no se exige nada y todo funciona como siempre.

Una sola implementacion para todas las rutas: validar la configuracion (`validate_image_configuration`, la usa "Actualizar tabla") y decidir si un campo puede
eliminarse, desactivarse o dejar de ser IMAGEN (`check_field_removal`). El catalogo recibe `fields` con los campos ACTIVOS (asi los entrega `get_catalog_fields`).
Nunca se repara metadata existente: un catalogo ya inconsistente se detecta y se informa; el usuario lo corrige de forma explicita.
"""

from dataclasses import dataclass

IMAGE_TYPE = "IMAGEN"

CODE_IMAGE_FIELD_REQUIRED = "image_field_required"
CODE_IMAGE_NAME_FIELD_REQUIRED = "image_name_field_required"
CODE_IMAGE_NAME_FIELD_INVALID = "image_name_field_invalid"
CODE_IMAGE_REQUIRED_UNAVAILABLE = "image_required_unavailable"

# D8: mismo texto que la interfaz (FieldAdditionalSettings.tsx).
MSG_IMAGE_NOT_REQUIRED = "Por ahora un campo de imagen no puede ser obligatorio."

# D3: una sola foto por registro en los catalogos con foto obligatoria.
CODE_SINGLE_REQUIRED_IMAGE = "single_required_image"
MSG_SINGLE_REQUIRED_IMAGE = "Este catálogo tiene una foto obligatoria y solo admite un campo de imagen. Quita «Obligatorio» de la foto actual antes de agregar otra."


@dataclass(frozen=True)
class ImageProblem:
    code: str
    message: str


def _name(value) -> str:
    return str(value or "").strip().upper()


def _is_image(field: dict) -> bool:
    return str(field.get("tipo") or "").upper() == IMAGE_TYPE


def _active(fields) -> list[dict]:
    return [field for field in fields if field.get("activo", True)]


def activates_required_image(current: dict | None, field_type: str | None, required) -> bool:
    """True si la operacion dejaria obligatorio un campo IMAGEN que no lo era ya (campo nuevo, activacion, o cambio de tipo). Conservarlo o desactivarlo se permite."""

    if not required or str(field_type or "").upper() != IMAGE_TYPE:
        return False

    return not (current is not None and _is_image(current) and bool(current.get("obligatorio")))


def allows_images(catalog: dict) -> bool:
    return bool(catalog.get("permite_imagenes"))


def validate_image_configuration(catalog: dict, fields) -> ImageProblem | None:
    """None si la configuracion de imagenes es valida; si no, el primer problema (codigo estable + mensaje para el usuario)."""

    if not allows_images(catalog):
        return None

    active = _active(fields)

    if not any(_is_image(field) for field in active):
        return ImageProblem(
            CODE_IMAGE_FIELD_REQUIRED,
            "El catálogo permite imágenes pero no tiene ningún campo de tipo IMAGEN activo. "
            "Agrega o reactiva un campo IMAGEN, o desactiva las imágenes del catálogo, antes de continuar.",
        )

    naming = str(catalog.get("campo_nombre_imagen") or "").strip()

    if naming and _name(naming) not in {_name(field.get("nombre_campo")) for field in active}:
        return ImageProblem(
            CODE_IMAGE_NAME_FIELD_INVALID,
            f'El campo "{naming}" está configurado como el nombre de imagen del catálogo pero no existe o está inactivo. '
            "Reactívalo o configura otro campo antes de continuar.",
        )

    return None


def check_field_removal(catalog: dict, fields, campo_id: str, new_type: str | None = None) -> ImageProblem | None:
    """None si el campo `campo_id` puede eliminarse / desactivarse (`new_type=None`) o cambiar a `new_type` sin romper el invariante; si no, el problema.

    * Ultimo campo IMAGEN activo (o un cambio de tipo que lo deja sin ser IMAGEN): bloqueado. Con varios IMAGEN activos se puede quitar uno.
    * El campo configurado como nombre de imagen no se elimina ni se desactiva mientras siga configurado (un cambio de tipo no lo afecta)."""

    if not allows_images(catalog):
        return None

    active = _active(fields)
    target = next((field for field in active if field.get("campo_id") == campo_id), None)

    if target is None:
        return None

    removing = new_type is None
    loses_image = _is_image(target) and (removing or str(new_type).upper() != IMAGE_TYPE)

    if loses_image and not any(_is_image(field) for field in active if field.get("campo_id") != campo_id):
        return ImageProblem(
            CODE_IMAGE_FIELD_REQUIRED,
            "No se puede eliminar o desactivar este campo porque el catálogo permite imágenes y necesita al menos un campo de tipo IMAGEN activo."
            if removing
            else "No se puede cambiar el tipo de este campo porque el catálogo permite imágenes y necesita al menos un campo de tipo IMAGEN activo.",
        )

    naming = str(catalog.get("campo_nombre_imagen") or "").strip()

    if removing and naming and _name(target.get("nombre_campo")) == _name(naming):
        return ImageProblem(
            CODE_IMAGE_NAME_FIELD_REQUIRED,
            f'No se puede eliminar o desactivar el campo "{target.get("nombre_campo")}" porque está configurado como el nombre de imagen del catálogo.',
        )

    return None

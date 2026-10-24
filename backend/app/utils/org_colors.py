"""Colores del icono (avatar) de una organizacion: fondo y letras. Identidad visual, no secreto: salen para todo usuario que ve la organizacion.

Formato unico `#RRGGBB` (6 digitos hexadecimales con almohadilla). Nada de nombres de color, rgb(), `#FFF`, ni CSS arbitrario: lo que no encaja se rechaza al escribir
y, al leer, un valor ausente, vacio o invalido se sustituye por el valor por defecto (las organizaciones antiguas no se rompen).
"""

import re

from fastapi import HTTPException

DEFAULT_ICON_BACKGROUND = "#EEEDF7"
DEFAULT_ICON_TEXT = "#4F46A5"

COLOR_FIELDS = ("color_icono_fondo", "color_icono_texto")
DEFAULTS = {"color_icono_fondo": DEFAULT_ICON_BACKGROUND, "color_icono_texto": DEFAULT_ICON_TEXT}

_HEX = re.compile(r"#[0-9A-Fa-f]{6}")


def normalize_hex(value: object) -> str | None:
    """`#c3002f` -> `#C3002F`. Devuelve None si no es exactamente `#RRGGBB` (sin espacios ni nada mas)."""

    if not isinstance(value, str) or not _HEX.fullmatch(value):
        return None

    return value.upper()


def resolve_color(value: object, field: str) -> str:
    """Lo que se envia al cliente: el valor guardado si es valido; si no, el predeterminado del campo."""

    return normalize_hex(value) or DEFAULTS[field]


def with_resolved_colors(organization: dict) -> dict:
    """Copia de la organizacion con ambos colores siempre presentes y validos."""

    return {**organization, **{field: resolve_color(organization.get(field), field) for field in COLOR_FIELDS}}


def parse_color_payload(data: dict) -> dict[str, str | None]:
    """Colores recibidos del cliente. Solo se incluyen las claves presentes: ausente = no tocar. Vacio o null = volver al predeterminado (se guarda NULL).
    Un valor presente y no vacio que no sea `#RRGGBB` es un 400 (no se guarda nada)."""

    colors: dict[str, str | None] = {}

    for field in COLOR_FIELDS:
        if field not in data:
            continue

        raw = data[field]

        if raw is None or (isinstance(raw, str) and raw.strip() == ""):
            colors[field] = None

            continue

        normalized = normalize_hex(raw)

        if normalized is None:
            raise HTTPException(status_code=400, detail="Color no valido: usa el formato #RRGGBB")

        colors[field] = normalized

    return colors

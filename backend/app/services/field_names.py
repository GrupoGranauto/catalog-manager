"""Nombres publicos de los campos para VIEWER y EDITOR.

Esos roles no pueden conocer los nombres fisicos de las columnas (infraestructura). En la frontera de la API cada campo viaja con un alias opaco derivado de su `campo_id`
(`c_<hex>`): el esquema, los registros, los filtros guardados y las columnas pedidas se traducen aqui, en las dos direcciones. El almacenamiento no cambia. ADMIN y
SUPER_ADMIN ven los nombres reales (`RealNames`, identidad: sus respuestas son las de siempre).
"""

import contextlib
import hashlib
import re

from fastapi import HTTPException

from app.utils.authorization import Role, role_for
from app.utils.sql_identifiers import INTERNAL_COLUMNS

RESTRICTED_ROLES = frozenset({Role.VIEWER.value, Role.EDITOR.value})

# Nombres convencionales a los que la interfaz da un trato especial. En vez del nombre viaja `funcion`.
FIELD_FUNCTIONS = {"ESTATUS": "estatus", "FECHA_BAJA": "fecha_baja", "FOTO": "foto"}

REFERENCE_PREFIX = "_ref_"
REFERENCE_SUFFIXES = ("_estado", "_presentacion")
REFERENCES_KEY = "_referencias"
CATALOG_FIELD_KEYS = ("campo_nombre_imagen", "campo_fecha_inicio")


def is_restricted(user: dict, organization_id: str | None) -> bool:
    return bool(organization_id) and role_for(user, organization_id) in RESTRICTED_ROLES


def alias_of(campo_id) -> str:
    return "c_" + re.sub(r"[^0-9a-z]", "", str(campo_id).lower())


class RealNames:
    """ADMIN / SUPER_ADMIN: todo pasa sin cambios."""

    restricted = False

    def out(self, name):
        return name

    def inn(self, name):
        return name

    def out_list(self, names):
        return names

    def in_list(self, names):
        return names

    def record(self, record):
        return record

    def values_in(self, data):
        return data

    def filters_in(self, filters):
        return filters

    def definition_in(self, definition):
        return definition

    def definition_out(self, definition):
        return definition

    def filter_sets_out(self, result):
        return result

    def catalog_out(self, catalog):
        return catalog

    def list_catalog_out(self, catalog):
        return catalog

    def schema_out(self, fields):
        return fields

    def export_headers(self, fields):
        return fields

    def import_preview_out(self, result):
        return result

    def columns_in(self, columns: str | None):
        return columns

    def text(self, message: str) -> str:
        return message

    @contextlib.contextmanager
    def errors(self):
        yield


class AliasNames(RealNames):
    restricted = True

    def __init__(self, fields: list[dict]):
        self._out: dict[str, str] = {}
        self._in: dict[str, str] = {}
        self._labels: dict[str, str] = {}
        self._active = {str(field.get("nombre_campo") or "").upper() for field in fields}

        for field in fields:
            name = str(field.get("nombre_campo") or "")

            if not name or not field.get("campo_id"):
                continue

            alias = alias_of(field["campo_id"])

            if alias.upper() in self._in and self._in[alias.upper()] != name:
                # Dos identificadores distintos darian el mismo alias (p. ej. "a-1" y "a1"): el segundo recibe un sufijo estable, nunca se mezclan columnas.
                alias = f"{alias}_{hashlib.sha1(str(field['campo_id']).encode('utf-8')).hexdigest()[:6]}"

            self._out[name.upper()] = alias
            self._in[alias.upper()] = name
            self._labels[name] = str(field.get("etiqueta") or "") or "Campo"

    def out(self, name):
        if not isinstance(name, str):
            return name

        return self._out.get(name.upper(), name)

    def inn(self, name):
        if not isinstance(name, str):
            return name

        return self._in.get(name.upper(), name)

    def out_list(self, names):
        return [self.out(name) for name in names] if isinstance(names, list) else names

    def in_list(self, names):
        return [self.inn(name) for name in names] if isinstance(names, list) else names

    def _visible(self, key: str) -> bool:
        return key.startswith("_") or key == "registro_id" or key in INTERNAL_COLUMNS or key.upper() in self._active

    def _key_out(self, key: str) -> str:
        if key.startswith(REFERENCE_PREFIX):
            for suffix in REFERENCE_SUFFIXES:
                if key.endswith(suffix):
                    return f"{REFERENCE_PREFIX}{self.out(key[len(REFERENCE_PREFIX):-len(suffix)])}{suffix}"

        return self.out(key)

    def record(self, record):
        if not isinstance(record, dict):
            return record

        # La fila fisica conserva las columnas de campos desactivados: un rol restringido solo recibe campos activos y columnas de sistema.
        translated = {self._key_out(key): value for key, value in record.items() if self._visible(key)}
        references = translated.get(REFERENCES_KEY)

        # El detalle de los campos REFERENCIA va anidado por nombre de campo (reference_read.shape_rows): sus claves tambien se traducen.
        if isinstance(references, dict):
            translated[REFERENCES_KEY] = {self.out(name): cell for name, cell in references.items()}

        return translated

    def values_in(self, data):
        if not isinstance(data, dict):
            return data

        return {self.inn(key): value for key, value in data.items()}

    def filters_in(self, filters):
        if not isinstance(filters, list):
            return filters

        return [{**item, "field": self.inn(item["field"])} if isinstance(item, dict) and "field" in item else item for item in filters]

    def definition_in(self, definition):
        if not isinstance(definition, dict) or "filters" not in definition:
            return definition

        return {**definition, "filters": self.filters_in(definition["filters"])}

    def definition_out(self, definition):
        if not isinstance(definition, dict) or not isinstance(definition.get("filters"), list):
            return definition

        # Un filtro guardado sobre un campo ya desactivado llevaria su nombre fisico y el valor filtrado: no se entrega.
        filters = [{**item, "field": self.out(item["field"])} if isinstance(item, dict) and "field" in item else item for item in definition["filters"]
                   if not (isinstance(item, dict) and isinstance(item.get("field"), str) and not self._visible(item["field"]))]

        return {**definition, "filters": filters}

    def filter_sets_out(self, result):
        """Respuestas de filtros guardados y de ultima vista."""

        if not isinstance(result, dict):
            return result

        def item(entry):
            if isinstance(entry, dict) and "definition" in entry:
                return {**entry, "definition": self.definition_out(entry["definition"])}

            return entry

        translated = dict(result)

        if "definition" in translated:
            translated["definition"] = self.definition_out(translated["definition"])

        if "catalog_default" in translated:
            translated["catalog_default"] = item(translated["catalog_default"])

        if isinstance(translated.get("sets"), list):
            translated["sets"] = [item(entry) for entry in translated["sets"]]

        return translated

    def catalog_out(self, catalog):
        return {key: self.out(value) if key in CATALOG_FIELD_KEYS else value for key, value in catalog.items()}

    def schema_out(self, fields):
        translated = []

        for field in fields:
            name = str(field.get("nombre_campo") or "")
            item = {**field, "nombre_campo": self.out(name)}

            if name.upper() in FIELD_FUNCTIONS:
                item["funcion"] = FIELD_FUNCTIONS[name.upper()]

            translated.append(item)

        return translated

    def header(self, column: str) -> str:
        """Cabecera visible de una columna de archivo (incluidas las derivadas de una referencia: «<nombre> (estado)»)."""

        name, separator, rest = column.partition(" (")
        label = next((text for real, text in self._labels.items() if real.upper() == name.upper()), None)

        return column if label is None else f"{label}{separator}{rest}"

    def export_headers(self, fields):
        return [{**field, "encabezado": self.header(field["nombre_campo"])} for field in fields]

    def import_preview_out(self, result):
        if not isinstance(result, dict):
            return result

        translated = dict(result)
        translated["campos"] = [{**field, "nombre_campo": self.out(field["nombre_campo"])} for field in result.get("campos") or []]
        translated["mapeo_sugerido"] = {self.out(name): index for name, index in (result.get("mapeo_sugerido") or {}).items()}

        if isinstance(result.get("validacion"), dict):
            translated["validacion"] = self.strings(result["validacion"])

        return translated

    def strings(self, value):
        """Mensajes de una validacion: cualquier texto que nombre una columna."""

        if isinstance(value, str):
            return self.text(value)

        if isinstance(value, list):
            return [self.strings(item) for item in value]

        if isinstance(value, dict):
            return {key: self.strings(item) for key, item in value.items()}

        return value

    def columns_in(self, columns: str | None):
        if not columns:
            return columns

        return ",".join(self.inn(name.strip()) for name in columns.split(","))

    def text(self, message: str) -> str:
        """Un mensaje que nombre una columna la cambia por su etiqueta visible."""

        for name, label in sorted(self._labels.items(), key=lambda item: -len(item[0])):
            for variant in {name, name.upper()}:
                message = re.sub(rf"(?<![\w]){re.escape(variant)}(?![\w])", lambda _: label, message)

        return message

    @contextlib.contextmanager
    def errors(self):
        try:
            yield
        except HTTPException as error:
            detail = error.detail

            if isinstance(detail, str):
                error.detail = self.text(detail)
            elif isinstance(detail, dict):
                error.detail = {key: self.text(value) if isinstance(value, str) else value for key, value in detail.items()}

            raise


REAL_NAMES = RealNames()


def names_for(user: dict, organization_id: str | None, catalog_id: str, load_fields) -> RealNames:
    """`load_fields` solo se llama para los roles restringidos (la metadata de campos ya va en cache junto con el catalogo)."""

    if not is_restricted(user, organization_id):
        return REAL_NAMES

    return AliasNames(load_fields(catalog_id))

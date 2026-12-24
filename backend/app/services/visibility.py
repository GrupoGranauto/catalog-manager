"""Visibilidad de la metadata de infraestructura: la UNICA capa que decide que campos de una organizacion o de un catalogo salen del backend.

VIEWER y EDITOR no deben recibir, ni poder descubrir, la infraestructura interna (proyectos y datasets de BigQuery, tablas fisicas, rutas y hosts del FTPS,
almacenamiento de imagenes). Se resuelve en el servidor con LISTAS BLANCAS (allow-lists), no escondiendo elementos en React ni quitando campos de una lista
negra: un campo nuevo de la base NO sale hasta que alguien lo clasifique aqui.

Clases de campo:

  FUNCTIONAL        puede verlo cualquier usuario autorizado sobre ese recurso (nombre, codigo, descripcion, estado...)
  ADMIN_TECHNICAL   solo SUPER_ADMIN y el ADMIN de ESA organizacion (proyecto, dataset, tabla fisica, rutas de imagenes...)
  INTERNAL_ONLY     no se envia a nadie (identificadores y rutas que solo necesita el servidor)

`can_view_infrastructure_metadata(user, organization_id)` = SUPER_ADMIN, o ADMIN activo en esa organizacion. Ser ADMIN de una organizacion no da metadata de otra
(de hecho la otra ni siquiera se le devuelve). El campo ausente esta AUSENTE de la respuesta (no `null`).
"""

from app.utils.authorization import Role, role_for

# VIEWER y EDITOR reciben una vista funcional: ni el codigo de la organizacion ni su estado (activa/inactiva) son suyos; es metadata administrativa.
# Los colores del icono son identidad visual (los ve cualquiera que vea la organizacion: tarjetas, menu lateral), no infraestructura.
ORGANIZATION_FUNCTIONAL = ("organizacion_id", "nombre", "color_icono_fondo", "color_icono_texto", "tiene_logo")
ORGANIZATION_ADMIN_TECHNICAL = ("codigo", "activo", "proyecto_bigquery", "dataset_catalogos", "ruta_ftp_base", "url_publica_base")
ORGANIZATION_INTERNAL_ONLY = ("logo_ruta",)          # referencia interna al logo en el FTPS: nunca sale; el frontend recibira una URL logica

CATALOG_FUNCTIONAL = (
    "catalogo_id",
    "organizacion_id",
    "nombre",
    "descripcion",
    "campo_nombre_imagen",
    "conserva_bajas",             # normal que conserva bajas: la interfaz muestra baja, reactivacion y filtro de estado.
    "campo_fecha_inicio",         # historico automatico: nombre de la columna de fecha inicial.
    "modo_vigencia",              # actual | historico: configuracion funcional que la interfaz necesita para todos los roles. Inmutable tras crear el catalogo.
    "tipo_catalogo",              # normal | objetivos: no es infraestructura; la interfaz lo necesita para todos los roles (se muestra como etiqueta). Inmutable tras crear el catalogo.
    "activo",
    "fecha_creacion",
    "fecha_actualizacion",
)
CATALOG_ADMIN_TECHNICAL = (
    "permite_imagenes",           # configuracion del catalogo (la foto de un registro SI se ve: es contenido, no configuracion)
    "proyecto_bigquery",
    "dataset_bigquery",
    "tabla_bigquery",
    "ruta_imagenes",
    "url_publica_imagenes",
    "borrado_solicitado",
    "borrado_solicitado_por",
)
CATALOG_INTERNAL_ONLY = ("storage_id",)

# Campos (esquema) de un catalogo. VIEWER recibe solo lo necesario para DIBUJAR la tabla de registros (columna, etiqueta, orden y tipo, que necesitan los filtros y las celdas);
# la configuracion de los campos (obligatoriedad, identificador del catalogo...) es de quien captura o administra.
# EDITOR ademas necesita saber que campos son obligatorios para capturar registros; la configuracion completa de campos (catalogo_id, etc.) es de ADMIN/SUPER_ADMIN.
# `calculado` (si el campo es calculado) lo necesita cualquiera que dibuje la tabla o el formulario (solo lectura, indicador). La formula (`calculo`) es configuracion
# del campo: solo ADMIN y SUPER_ADMIN. Con la funcion apagada el esquema no trae estas claves y la respuesta es identica a la de siempre.
# `es_referencia` (CAT-LOOKUP) la necesita cualquiera que dibuje la tabla; el contrato `referencia` (ids del origen) es configuracion: solo ADMIN y SUPER_ADMIN.
FIELD_VIEWER = ("campo_id", "nombre_campo", "etiqueta", "tipo", "orden", "activo", "calculado", "es_referencia", "descripcion")
FIELD_EDITOR = FIELD_VIEWER + ("obligatorio", "clave_negocio", "versionado")       # banderas de vigencia: el editor necesita saber que campos generan una nueva vigencia
FIELD_FULL = FIELD_EDITOR + ("catalogo_id", "calculo", "referencia", "clave_referencia")


def can_view_infrastructure_metadata(user: dict, organization_id: str | None) -> bool:
    """SUPER_ADMIN, o ADMIN activo de esa organizacion. VIEWER, EDITOR y cualquier otro rol: no."""

    if user.get("is_super_admin") is True:
        return True

    return bool(organization_id) and role_for(user, organization_id) == Role.ADMIN.value


def _pick(source: dict, fields: tuple[str, ...]) -> dict:
    return {name: source[name] for name in fields if name in source}


def serialize_organization(user: dict, organization: dict) -> dict:
    fields = ORGANIZATION_FUNCTIONAL

    if can_view_infrastructure_metadata(user, organization.get("organizacion_id")):
        fields = fields + ORGANIZATION_ADMIN_TECHNICAL

    return _pick(organization, fields)


def serialize_catalog(user: dict, catalog: dict) -> dict:
    fields = CATALOG_FUNCTIONAL

    if can_view_infrastructure_metadata(user, catalog.get("organizacion_id")):
        fields = fields + CATALOG_ADMIN_TECHNICAL

    return _pick(catalog, fields)


def serialize_organizations(user: dict, organizations: list[dict]) -> list[dict]:
    return [serialize_organization(user, organization) for organization in organizations]


def serialize_catalogs(user: dict, catalogs: list[dict]) -> list[dict]:
    return [serialize_catalog(user, catalog) for catalog in catalogs]


def serialize_fields(user: dict, organization_id: str | None, fields: list[dict]) -> list[dict]:
    """VIEWER: esquema funcional minimo para dibujar la tabla. EDITOR: ese esquema mas `obligatorio` (formularios de captura). ADMIN y SUPER_ADMIN: completo. Sin rol: nada."""

    role = role_for(user, organization_id) if organization_id else None

    if role is None:
        return []

    allowed = {Role.VIEWER.value: FIELD_VIEWER, Role.EDITOR.value: FIELD_EDITOR}.get(role, FIELD_FULL)

    return [_pick(field, allowed) for field in fields]

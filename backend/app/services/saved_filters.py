"""Conjuntos de filtros guardados de un catalogo.

Hay un PREDETERMINADO DEL CATALOGO (lo fija un administrador; lo ven todos) y los conjuntos PERSONALES de cada usuario (solo suyos). Cada conjunto guarda la busqueda,
los filtros de columna y el estado (Activos / Inactivos / Todos); nunca filas ni resultados, y aplicarlo no concede acceso a nada: la lista sigue autorizando cada
peticion.

Metadata en `<catalog_manager>.filtros_guardados` (`scripts/migrate_saved_filters.py`). Mientras la tabla no exista, la funcion se anuncia como no disponible y el
resto de la pantalla funciona igual.

Sin claves unicas en BigQuery: dos guardados simultaneos del mismo nombre podrian dejar dos filas; la LECTURA es determinista (gana la mas reciente por nombre y hay
a lo mas un predeterminado personal)."""

import json
import uuid

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import MAX_FILTERS_PARAM_LENGTH, MAX_SEARCH_LENGTH
from app.services.catalog_service import catalog_service

TABLE = "filtros_guardados"
SCOPE_PERSONAL, SCOPE_CATALOG = "PERSONAL", "CATALOGO"
CATALOG_DEFAULT_NAME = "Predeterminado del catálogo"
STATES = ("activos", "inactivos", "todos")
MAX_SETS_PER_USER = 20
MAX_NAME_LENGTH = 60
MSG_UNAVAILABLE = "Los filtros guardados todavía no están disponibles."
MSG_NOT_FOUND = "El conjunto de filtros ya no existe."


def table_ref() -> str:
    return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{TABLE}"


def _run(sql: str, params: dict):
    """Una consulta (o script) de metadata con todos sus valores como parametros."""

    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter(name, "BOOL" if isinstance(value, bool) else "STRING", value) for name, value in params.items()]
    )

    try:
        return list(bigquery_service.client.query(sql, job_config=job_config).result())
    except NotFound:
        raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)


def validate_name(name) -> str:
    text = " ".join(name.split()) if isinstance(name, str) else ""

    if not text:
        raise HTTPException(status_code=400, detail="Escribe un nombre para el conjunto de filtros.")

    if len(text) > MAX_NAME_LENGTH:
        raise HTTPException(status_code=400, detail=f"El nombre admite como máximo {MAX_NAME_LENGTH} caracteres.")

    return text


def validate_definition(catalog_id: str, definition) -> dict:
    """Forma canonica de la vista. Los campos y los operadores se validan con el MISMO armado de condiciones que usa la lista (400 si no son validos)."""

    if not isinstance(definition, dict) or set(definition) - {"search", "filters", "estado"}:
        raise HTTPException(status_code=400, detail="Los filtros no son validos")

    search = definition.get("search")
    filters = definition.get("filters")
    search = "" if search is None else search
    filters = [] if filters is None else filters
    estado = definition.get("estado")

    if not isinstance(search, str) or len(search.strip()) > MAX_SEARCH_LENGTH:
        raise HTTPException(status_code=400, detail="La busqueda no es valida")

    if not isinstance(filters, list) or len(json.dumps(filters)) > MAX_FILTERS_PARAM_LENGTH:
        raise HTTPException(status_code=400, detail="Los filtros no son validos")

    if estado is not None and estado not in STATES:
        raise HTTPException(status_code=400, detail="estado debe ser «activos», «inactivos» o «todos».")

    catalog_service._record_filter(catalog_id, search.strip(), filters)

    return {"search": search.strip(), "filters": filters, **({"estado": estado} if estado else {})}


def _shape(row) -> dict | None:
    try:
        definition = json.loads(row["definicion"])
    except (TypeError, ValueError):
        return None          # una fila ilegible no rompe la lista

    return {"id": row["filtro_id"], "name": row["nombre"], "default": bool(row["predeterminado"]), "definition": definition}


def list_sets(catalog_id: str, user_id: str) -> dict:
    """{"available", "catalog_default", "sets"}: el predeterminado del catalogo y SOLO los conjuntos personales de quien pregunta."""

    try:
        rows = _run(
            f"""
            SELECT filtro_id, alcance, nombre, definicion, predeterminado
            FROM `{table_ref()}`
            WHERE catalogo_id = @catalogo_id AND activo
              AND (alcance = '{SCOPE_CATALOG}' OR (alcance = '{SCOPE_PERSONAL}' AND usuario_id = @usuario_id))
            ORDER BY fecha_actualizacion DESC
            LIMIT 100
            """,
            {"catalogo_id": catalog_id, "usuario_id": user_id},
        )
    except HTTPException as error:
        if error.status_code == 503:
            return {"available": False, "catalog_default": None, "sets": []}

        raise

    catalog_default, personal, seen, has_default = None, [], set(), False

    for row in rows:          # mas recientes primero
        item = _shape(row)

        if item is None:
            continue

        if row["alcance"] == SCOPE_CATALOG:
            catalog_default = catalog_default or {**item, "default": True}
            continue

        key = item["name"].casefold()

        if key in seen:
            continue

        seen.add(key)
        item["default"] = item["default"] and not has_default
        has_default = has_default or item["default"]
        personal.append(item)

    return {"available": True, "catalog_default": catalog_default, "sets": sorted(personal, key=lambda item: item["name"].casefold())}


def _save(organization_id: str, catalog_id: str, user_id: str, scope: str, name: str, definition: dict, default: bool) -> None:
    # El predeterminado del catalogo es uno solo (se sustituye, sea quien sea quien lo fijo); un personal se identifica por usuario y nombre.
    same = "" if scope == SCOPE_CATALOG else "AND T.usuario_id = @usuario_id AND LOWER(T.nombre) = LOWER(@nombre)"

    _run(
        f"""
        BEGIN TRANSACTION;

        UPDATE `{table_ref()}` SET predeterminado = FALSE
        WHERE @predeterminado AND catalogo_id = @catalogo_id AND alcance = @alcance AND usuario_id = @usuario_id AND predeterminado;

        MERGE `{table_ref()}` T
        USING (SELECT 1 AS fila) S
        ON T.catalogo_id = @catalogo_id AND T.alcance = @alcance AND T.activo {same}
        WHEN MATCHED THEN UPDATE SET
            usuario_id = @usuario_id, nombre = @nombre, definicion = @definicion, predeterminado = @predeterminado, fecha_actualizacion = CURRENT_TIMESTAMP()
        WHEN NOT MATCHED THEN INSERT
            (filtro_id, organizacion_id, catalogo_id, usuario_id, alcance, nombre, definicion, predeterminado, activo, fecha_creacion, fecha_actualizacion)
        VALUES
            (@filtro_id, @organizacion_id, @catalogo_id, @usuario_id, @alcance, @nombre, @definicion, @predeterminado, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP());

        COMMIT TRANSACTION;
        """,
        {
            "filtro_id": str(uuid.uuid4()), "organizacion_id": organization_id, "catalogo_id": catalog_id, "usuario_id": user_id, "alcance": scope,
            "nombre": name, "definicion": json.dumps(definition, ensure_ascii=False), "predeterminado": default,
        },
    )


def save_personal(organization_id: str, catalog_id: str, user_id: str, name, definition, default) -> dict:
    """Crea o sustituye (mismo nombre) un conjunto propio."""

    text = validate_name(name)

    if not isinstance(default, bool):
        raise HTTPException(status_code=400, detail="«default» debe ser verdadero o falso.")

    view = validate_definition(catalog_id, definition)
    current = list_sets(catalog_id, user_id)

    if not current["available"]:
        raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

    names = {item["name"].casefold() for item in current["sets"]}

    if text.casefold() not in names and len(names) >= MAX_SETS_PER_USER:
        raise HTTPException(status_code=400, detail=f"Puedes guardar hasta {MAX_SETS_PER_USER} conjuntos por catálogo. Usa un nombre existente para sustituirlo.")

    _save(organization_id, catalog_id, user_id, SCOPE_PERSONAL, text, view, default)

    return list_sets(catalog_id, user_id)


def _delete(sql: str, params: dict) -> None:
    """Baja logica (activo = FALSE). 404 si no habia nada que eliminar para quien pide: no distingue «no existe» de «es de otra persona»."""

    job_config = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter(name, "STRING", value) for name, value in params.items()])

    try:
        job = bigquery_service.client.query(sql, job_config=job_config)
        job.result()
    except NotFound:
        raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

    if not job.num_dml_affected_rows:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)


def delete_personal(catalog_id: str, user_id: str, filter_id: str) -> dict:
    """Elimina un conjunto PROPIO. Se dan de baja todas sus filas del mismo nombre (si quedara una repetida, reapareceria)."""

    own = f"catalogo_id = @catalogo_id AND alcance = '{SCOPE_PERSONAL}' AND usuario_id = @usuario_id AND activo"

    _delete(
        f"""
        UPDATE `{table_ref()}` SET activo = FALSE, predeterminado = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE {own} AND LOWER(nombre) IN (SELECT LOWER(nombre) FROM `{table_ref()}` WHERE filtro_id = @filtro_id AND {own})
        """,
        {"catalogo_id": catalog_id, "usuario_id": user_id, "filtro_id": filter_id},
    )

    return list_sets(catalog_id, user_id)


def delete_catalog_default(catalog_id: str, user_id: str) -> dict:
    """Quita el predeterminado del catalogo (lo haya fijado quien lo haya fijado). La ruta exige permiso de administracion."""

    _delete(
        f"""
        UPDATE `{table_ref()}` SET activo = FALSE, predeterminado = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE catalogo_id = @catalogo_id AND alcance = '{SCOPE_CATALOG}' AND activo
        """,
        {"catalogo_id": catalog_id},
    )

    return list_sets(catalog_id, user_id)


def save_catalog_default(organization_id: str, catalog_id: str, user_id: str, definition) -> dict:
    """Sustituye el predeterminado del catalogo. Una vista vacia equivale a no tener predeterminado."""

    view = validate_definition(catalog_id, definition)
    _save(organization_id, catalog_id, user_id, SCOPE_CATALOG, CATALOG_DEFAULT_NAME, view, True)

    return list_sets(catalog_id, user_id)


# --- ultimo filtro por persona, organizacion y catalogo (entre dispositivos) -----------------------------------------------
VIEW_TABLE = "usuario_vista"
VIEW_TTL_SECONDS = 60 * 60


def view_table_ref() -> str:
    return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{VIEW_TABLE}"


def get_last_view(organization_id: str, catalog_id: str, user_id: str) -> dict:
    """{"available", "state": "fresh" | "expired" | "none", "definition", "age_seconds"}. La edad la calcula el servidor: no depende del reloj del equipo."""

    empty = {"available": True, "state": "none", "definition": None, "age_seconds": None}

    try:
        rows = _run(
            f"""
            SELECT definicion, TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), visto_en, SECOND) AS edad
            FROM `{view_table_ref()}`
            WHERE usuario_id = @usuario_id AND organizacion_id = @organizacion_id AND catalogo_id = @catalogo_id
            ORDER BY visto_en DESC
            LIMIT 1
            """,
            {"usuario_id": user_id, "organizacion_id": organization_id, "catalogo_id": catalog_id},
        )
    except HTTPException as error:
        if error.status_code == 503:
            return {**empty, "available": False}

        raise

    if not rows:
        return empty

    age = max(0, int(rows[0]["edad"]))

    if age > VIEW_TTL_SECONDS:
        return {**empty, "state": "expired", "age_seconds": age}

    try:
        definition = json.loads(rows[0]["definicion"])
    except (TypeError, ValueError):
        return empty

    return {"available": True, "state": "fresh", "definition": definition, "age_seconds": age}


def save_last_view(organization_id: str, catalog_id: str, user_id: str, definition) -> dict:
    """Guarda la vista y renueva el plazo. Solo la propia: el usuario sale de la sesion."""

    canonical = validate_definition(catalog_id, definition)
    _run(
        f"""
        MERGE `{view_table_ref()}` AS destino
        USING (SELECT @usuario_id AS usuario_id, @organizacion_id AS organizacion_id, @catalogo_id AS catalogo_id) AS origen
        ON destino.usuario_id = origen.usuario_id AND destino.organizacion_id = origen.organizacion_id AND destino.catalogo_id = origen.catalogo_id
        WHEN MATCHED THEN
          UPDATE SET definicion = @definicion, visto_en = CURRENT_TIMESTAMP()
        WHEN NOT MATCHED THEN
          INSERT (usuario_id, organizacion_id, catalogo_id, definicion, visto_en)
          VALUES (@usuario_id, @organizacion_id, @catalogo_id, @definicion, CURRENT_TIMESTAMP())
        """,
        {"usuario_id": user_id, "organizacion_id": organization_id, "catalogo_id": catalog_id, "definicion": json.dumps(canonical, ensure_ascii=False)},
    )

    return {"status": "ok"}

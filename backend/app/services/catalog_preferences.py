"""Favoritos y catalogos frecuentes: preferencias POR PERSONA Y ORGANIZACION, guardadas en BigQuery (`preferencias_catalogo`) para que sigan a la persona entre dispositivos.

* Favorito: lo marca o quita la persona con la estrella (como maximo `FAVORITE_LIMIT` por organizacion).
* Frecuente: se deduce del uso. Abrir un catalogo cuenta como mucho UNA vez cada 30 minutos (la MERGE ya lo decide en el servidor) y un catalogo es frecuente si tiene al menos
  `FREQUENT_MIN_USES` accesos dentro de los ultimos `FREQUENT_WINDOW_DAYS` dias (ventana movil: `accesos` guarda las marcas de tiempo de ese periodo). Maximo `FREQUENT_LIMIT`.
  Un favorito nunca se repite como frecuente.
* Quien llama solo ve y cambia sus propias filas. Esta capa NO autoriza: la ruta autoriza la organizacion y el catalogo, y quien arma el resumen descarta lo que ya no esta autorizado.

Mientras la tabla no exista (scripts/migrate_dashboard_schema.py) la funcion se anuncia como no disponible y el resto de la aplicacion no cambia.
"""

from fastapi import HTTPException
from google.api_core.exceptions import BadRequest, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.utils.cache import TTLCache

TABLE = "preferencias_catalogo"
USE_COOLDOWN_MINUTES = 30
FREQUENT_MIN_USES = 3
FREQUENT_WINDOW_DAYS = 30
FREQUENT_LIMIT = 5
FAVORITE_LIMIT = 5
ACCESS_HISTORY_LIMIT = 100          # marcas de tiempo guardadas por catalogo y persona (con 30 min de espera entre accesos caben mas de las que se necesitan)

MSG_UNAVAILABLE = "Los favoritos todavía no están disponibles."
MSG_FAVORITE_LIMIT = f"Puedes fijar hasta {FAVORITE_LIMIT} catálogos favoritos por organización. Quita uno para fijar otro."

# Accesos de la ventana movil: `accesos` es un arreglo JSON de marcas de tiempo (texto); aditivo, la migracion lo agrega (ALTER ... ADD COLUMN IF NOT EXISTS).
# Una fila anterior a la migracion tiene `accesos` NULL (sin historial): devuelve NULL para que `recent_uses` aplique el mismo criterio que sin la columna y los frecuentes no se vacien al migrar.
_RECENT_ACCESSES = (
    f"IF(accesos IS NULL, NULL, ARRAY_LENGTH(ARRAY(SELECT x FROM UNNEST(IFNULL(JSON_VALUE_ARRAY(accesos), [])) AS x "
    f"WHERE SAFE_CAST(x AS TIMESTAMP) >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {FREQUENT_WINDOW_DAYS} DAY))))"
)
_NEW_ACCESS = "FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', CURRENT_TIMESTAMP())"


# PERF-4: aperturas ya contadas por este proceso en los ultimos 30 minutos. La MERGE no contaria otra, asi que
# repetirla solo gasta un trabajo DML de BigQuery (~2 s) sobre una tabla compartida. Tras un reinicio el filtro
# empieza vacio y la MERGE vuelve a decidir: nunca se cuenta de mas.
_counted_uses = TTLCache(default_ttl=USE_COOLDOWN_MINUTES * 60, max_entries=5000)


def table_ref() -> str:
    return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{TABLE}`"


def _params(**values) -> bigquery.QueryJobConfig:
    return bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter(name, "BOOL" if isinstance(value, bool) else "STRING", value) for name, value in values.items()]
    )


def read(user_id: str, organization_id: str) -> dict:
    """{"available": bool, "items": {catalogo_id: {"favorito", "usos", "dias", "recientes"}}}. `dias` = dias desde el ultimo uso (o None); `recientes` = accesos de los ultimos
    `FREQUENT_WINDOW_DAYS` dias (None si la columna `accesos` aun no existe). Una sola consulta."""

    def run(with_accesses: bool):
        recent = _RECENT_ACCESSES if with_accesses else "CAST(NULL AS INT64)"

        return bigquery_service.client.query(
            f"""
            SELECT catalogo_id,
                   ARRAY_AGG(STRUCT(favorito, usos, TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), ultimo_uso, DAY) AS dias, {recent} AS recientes) ORDER BY fecha_actualizacion DESC LIMIT 1)[OFFSET(0)] AS p
            FROM {table_ref()}
            WHERE usuario_id = @usuario_id AND organizacion_id = @organizacion_id
            GROUP BY catalogo_id
            """,
            job_config=_params(usuario_id=user_id, organizacion_id=organization_id),
        ).result()

    try:
        try:
            rows = run(True)
        except BadRequest as error:
            if "accesos" not in str(error).lower():
                raise

            rows = run(False)                  # la migracion de `accesos` aun no se aplico: se usa el contador acumulado
    except NotFound:
        return {"available": False, "items": {}}

    items = {}

    for row in rows:
        preference = row["p"]
        items[row["catalogo_id"]] = {
            "favorito": preference["favorito"] is True,
            "usos": int(preference["usos"] or 0),
            "dias": None if preference["dias"] is None else int(preference["dias"]),
            "recientes": None if preference["recientes"] is None else int(preference["recientes"]),
        }

    return {"available": True, "items": items}


def recent_uses(item: dict) -> int:
    """Accesos dentro de la ventana movil; sin la columna `accesos`, el acumulado solo si el ultimo uso cae dentro de la ventana."""

    if item.get("recientes") is not None:
        return item["recientes"]

    days = item.get("dias")

    return item["usos"] if days is not None and days <= FREQUENT_WINDOW_DAYS else 0


def split(preferences: dict, authorized: set[str]) -> tuple[list[str], list[str]]:
    """(favoritos, frecuentes) SOLO de catalogos autorizados y sin duplicados entre si: lo que dejo de estar autorizado desaparece al instante, aunque siga guardado."""

    items = {catalog_id: item for catalog_id, item in preferences.get("items", {}).items() if catalog_id in authorized}
    favorites = sorted(catalog_id for catalog_id, item in items.items() if item["favorito"])
    candidates = [
        (catalog_id, item) for catalog_id, item in items.items()
        if not item["favorito"] and recent_uses(item) >= FREQUENT_MIN_USES and item["dias"] is not None
    ]
    candidates.sort(key=lambda pair: (-recent_uses(pair[1]), pair[1]["dias"], pair[0]))

    return favorites, [catalog_id for catalog_id, _ in candidates[:FREQUENT_LIMIT]]


def set_favorite(user_id: str, organization_id: str, catalog_id: str, favorite: bool) -> None:
    try:
        bigquery_service.client.query(
            f"""
            MERGE {table_ref()} AS destino
            USING (SELECT @usuario_id AS usuario_id, @organizacion_id AS organizacion_id, @catalogo_id AS catalogo_id) AS origen
            ON destino.usuario_id = origen.usuario_id AND destino.organizacion_id = origen.organizacion_id AND destino.catalogo_id = origen.catalogo_id
            WHEN MATCHED THEN
              UPDATE SET favorito = @favorito, fecha_actualizacion = CURRENT_TIMESTAMP()
            WHEN NOT MATCHED THEN
              INSERT (usuario_id, organizacion_id, catalogo_id, favorito, usos, ultimo_uso, fecha_actualizacion)
              VALUES (@usuario_id, @organizacion_id, @catalogo_id, @favorito, 0, NULL, CURRENT_TIMESTAMP())
            """,
            job_config=_params(usuario_id=user_id, organizacion_id=organization_id, catalogo_id=catalog_id, favorito=bool(favorite)),
        ).result()
    except NotFound:
        raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE) from None


def record_use(user_id: str, organization_id: str, catalog_id: str) -> None:
    """Cuenta una apertura (como mucho una cada 30 minutos por catalogo y persona). Una tabla ausente no es un error: no hay nada que contar."""

    key = (user_id, organization_id, catalog_id)
    already_counted, _ = _counted_uses.get(key)

    if already_counted:
        return

    def run(with_accesses: bool):
        history = ", accesos = origen.accesos_nuevos" if with_accesses else ""
        # El historial nuevo (los accesos de los ultimos 30 dias mas este) se calcula en el ORIGEN: BigQuery no admite subconsultas correlacionadas en el UPDATE de un MERGE (validado contra DEV).
        previous = (
            f", TO_JSON_STRING(ARRAY(SELECT x FROM UNNEST(ARRAY_CONCAT(IFNULL(JSON_VALUE_ARRAY(anterior.accesos), []), [{_NEW_ACCESS}])) AS x "
            f"WHERE SAFE_CAST(x AS TIMESTAMP) >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {FREQUENT_WINDOW_DAYS} DAY) ORDER BY x DESC LIMIT {ACCESS_HISTORY_LIMIT})) AS accesos_nuevos"
            if with_accesses else ""
        )
        source = (
            f"(SELECT @usuario_id AS usuario_id, @organizacion_id AS organizacion_id, @catalogo_id AS catalogo_id{previous} FROM "
            f"(SELECT (SELECT p.accesos FROM {table_ref()} AS p WHERE p.usuario_id = @usuario_id AND p.organizacion_id = @organizacion_id AND p.catalogo_id = @catalogo_id LIMIT 1) AS accesos) AS anterior)"
            if with_accesses else "(SELECT @usuario_id AS usuario_id, @organizacion_id AS organizacion_id, @catalogo_id AS catalogo_id)"
        )
        columns = ", accesos" if with_accesses else ""
        values = ", origen.accesos_nuevos" if with_accesses else ""

        job = bigquery_service.client.query(
            f"""
            MERGE {table_ref()} AS destino
            USING {source} AS origen
            ON destino.usuario_id = origen.usuario_id AND destino.organizacion_id = origen.organizacion_id AND destino.catalogo_id = origen.catalogo_id
            WHEN MATCHED AND (destino.ultimo_uso IS NULL OR destino.ultimo_uso < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {USE_COOLDOWN_MINUTES} MINUTE)) THEN
              UPDATE SET usos = COALESCE(destino.usos, 0) + 1, ultimo_uso = CURRENT_TIMESTAMP(), fecha_actualizacion = CURRENT_TIMESTAMP(){history}
            WHEN NOT MATCHED THEN
              INSERT (usuario_id, organizacion_id, catalogo_id, favorito, usos, ultimo_uso, fecha_actualizacion{columns})
              VALUES (origen.usuario_id, origen.organizacion_id, origen.catalogo_id, FALSE, 1, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP(){values})
            """,
            job_config=_params(usuario_id=user_id, organizacion_id=organization_id, catalogo_id=catalog_id),
        )
        job.result()

        return job

    try:
        try:
            job = run(True)
        except BadRequest as error:
            if "accesos" not in str(error).lower():
                raise

            job = run(False)                   # sin la columna `accesos` (migracion pendiente): solo el contador acumulado
    except NotFound:
        return

    # Solo se recuerda una apertura que la MERGE conto (fila insertada o actualizada): si no la conto, la
    # anterior pudo ser hace casi 30 minutos y la siguiente ya debe llegar a BigQuery.
    affected = getattr(job, "num_dml_affected_rows", None)

    if isinstance(affected, int) and affected > 0:
        _counted_uses.set(key, True)

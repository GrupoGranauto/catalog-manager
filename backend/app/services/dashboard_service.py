"""Inicio (resumen de la organizacion) y Analisis y estadisticas.

Reglas de diseno (docs/dashboard-analisis.md):

* El resumen y el analisis son ENDPOINTS DISTINTOS: entrar a Inicio nunca ejecuta consultas analiticas (series por dia, distribuciones, errores por periodo).
* Presupuesto de jobs por peticion, SIN importar cuantos catalogos tenga la organizacion: 1 lectura de `catalogos`, 1 de preferencias, 0-1 de conteos (por dataset),
  y para ADMIN/SUPER_ADMIN 1 resumen administrativo. Nada es una consulta por catalogo.
* Los totales de registros salen de la metadata de la tabla (`num_rows`, sin job) y solo los catalogos cuyo total no es `num_rows` (conservan bajas o son historicos) entran
  en UN `UNION ALL` por dataset. Un indicador que no puede calcularse viaja como `null` (nunca se inventa un valor).
* Cada rol recibe SOLO lo que le corresponde: el filtrado ocurre aqui, no en el cliente. VIEWER/EDITOR no reciben nada tecnico (proyecto, dataset, tabla, columnas).
"""

import copy
import datetime
import logging
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import actual_view, catalog_preferences, catalog_vigencia
from app.services.audit_service import AuditAction
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_DATA_READ, build_job_config
from app.services.catalog_service import catalog_service
from app.utils import parallel
from app.utils.authorization import SUPER_ADMIN, Role, catalog_scope, role_for, visible_organization_ids
from app.utils.cache import TTLCache

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300            # los indicadores se reutilizan 5 minutos; la actualizacion manual los recalcula

# Resultados ya calculados. La clave incluye organizacion, rol y alcance de catalogos (o la persona, en el resumen general), asi que nunca se comparte entre alcances distintos.
dashboard_cache = TTLCache(default_ttl=CACHE_TTL_SECONDS, max_entries=500)

TIMEZONE = "America/Hermosillo"
RECENT_WINDOW_DAYS = 30            # actividad reciente y errores operativos del Inicio
RECENT_ACTIVITY_LIMIT = 8
MODIFIED_LIMIT = 5
MODIFIED_WINDOW_DAYS = 365          # las ultimas modificaciones se buscan en el ultimo anio de auditoria
COUNT_UNION_LIMIT = 40             # catalogos por consulta de conteo (por dataset)
MAX_CUSTOM_DAYS = 366

PERIODS = ("month", "7d", "30d", "custom")

MSG_PERIOD = "El periodo no es válido."
MSG_CUSTOM_PERIOD = "Elige una fecha de inicio y una de fin válidas (la de inicio no puede ser posterior a la de fin ni a hoy)."
MSG_CUSTOM_RANGE = f"El periodo personalizado admite como máximo {MAX_CUSTOM_DAYS} días."

A = AuditAction

# Clasificacion de las constancias de auditoria (solo resultado SUCCESS). Cada accion pertenece como mucho a una categoria.
RECORD_CATEGORIES = {
    "altas": {A.CREATE_RECORD, A.ENTITY_CREATED, A.ENTITY_REACTIVATED, A.REACTIVATE_RECORD},
    "cambios": {A.UPDATE_RECORD, A.VERSION_CREATED, A.VERSION_CORRECTED},
    "bajas": {A.DELETE_RECORD, A.DEACTIVATE_RECORD, A.VERSION_CLOSED},
    "importaciones": {A.IMPORT_RECORDS},
}
ADMIN_CATEGORIES = {
    "accesos": {
        A.ASSIGN_ROLE, A.REVOKE_ROLE, A.USER_CREATED, A.USER_DEACTIVATED, A.USER_REACTIVATED, A.USER_DELETION_REQUESTED, A.USER_DELETION_REJECTED, A.USER_DELETED,
        A.ORG_ROLE_GRANTED, A.ORG_ROLE_CHANGED, A.ORG_ROLE_REVOKED, A.CATALOG_ACCESS_GRANTED, A.CATALOG_ACCESS_REVOKED,
    },
    "catalogos": {
        A.CREATE_CATALOG, A.DEACTIVATE_CATALOG, A.REACTIVATE_CATALOG, A.REQUEST_DELETE_CATALOG, A.APPROVE_DELETE_CATALOG, A.REJECT_DELETE_CATALOG,
        A.CREATE_OR_UPDATE_TABLE, A.CANCEL_CATALOG_CREATION, A.IMPORT_CATALOG_FROM_FILE,
    },
    "campos": {
        A.CREATE_FIELD, A.UPDATE_FIELD, A.DELETE_FIELD, A.CREATE_CATALOG_FIELDS_BATCH, A.REORDER_CATALOG_FIELDS, A.CANCEL_PENDING_FIELDS, A.SET_VIGENCIA_CONFIG,
        A.REFERENCE_KEY_DECLARED, A.REFERENCE_KEY_WITHDRAWN,
    },
    "configuracion": {
        A.UPDATE_ORGANIZATION, A.ORG_DOMAIN_CREATED, A.ORG_DOMAIN_UPDATED, A.ORG_DOMAIN_DISABLED, A.ORG_DOMAIN_ENABLED, A.ORG_DOMAIN_PRIMARY_CHANGED,
        A.ORG_LOGO_CHANGED, A.ORG_LOGO_REMOVED, A.SAVE_CATALOG_FILTER, A.DELETE_CATALOG_FILTER,
    },
}
# Lo que el Inicio NO lista como actividad (ruido de seguridad: se cuenta aparte, no es una operacion de la organizacion).
HIDDEN_ACTIVITY = {A.ACCESS_REJECTED, A.QUERY_REJECTED_LIMIT}


def _action_values(groups: dict) -> dict[str, str]:
    return {action.value: name for name, actions in groups.items() for action in actions}


RECORD_BY_ACTION = _action_values(RECORD_CATEGORIES)
ADMIN_BY_ACTION = _action_values(ADMIN_CATEGORIES)


def today() -> datetime.date:
    return datetime.datetime.now(ZoneInfo(TIMEZONE)).date()


def resolve_period(period: str | None, start: str | None = None, end: str | None = None, *, current: datetime.date | None = None) -> dict:
    """Periodo de las metricas TEMPORALES, en dias calendario de America/Hermosillo (extremos incluidos). Predeterminado: el mes actual."""

    current = current or today()
    kind = period or "month"

    if kind not in PERIODS:
        raise HTTPException(status_code=400, detail=MSG_PERIOD)

    if kind == "month":
        first, last = current.replace(day=1), current
    elif kind == "7d":
        first, last = current - datetime.timedelta(days=6), current
    elif kind == "30d":
        first, last = current - datetime.timedelta(days=29), current
    else:
        try:
            first, last = datetime.date.fromisoformat(str(start)), datetime.date.fromisoformat(str(end))
        except ValueError:
            raise HTTPException(status_code=400, detail=MSG_CUSTOM_PERIOD) from None

        if first > last or last > current:
            raise HTTPException(status_code=400, detail=MSG_CUSTOM_PERIOD)

        if (last - first).days + 1 > MAX_CUSTOM_DAYS:
            raise HTTPException(status_code=400, detail=MSG_CUSTOM_RANGE)

    return {"tipo": kind, "desde": first.isoformat(), "hasta": last.isoformat(), "zona": TIMEZONE}


def _iso(value) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


class DashboardService:
    @staticmethod
    def _base() -> str:
        return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

    # --- catalogos de la organizacion (UNA lectura) -----------------------------------------------------------------
    def catalog_rows(self, organization_id: str) -> list[dict]:
        rows = bigquery_service.client.query(
            f"""
            SELECT
                c.catalogo_id,
                c.nombre,
                c.descripcion,
                c.proyecto_bigquery,
                c.dataset_bigquery,
                c.tabla_bigquery,
                COALESCE(c.tipo_catalogo, 'normal') AS tipo_catalogo,
                COALESCE(c.modo_vigencia, 'actual') AS modo_vigencia,
                COALESCE(SAFE_CAST(JSON_VALUE(TO_JSON_STRING(c), '$.conserva_bajas') AS BOOL), FALSE) AS conserva_bajas,
                c.activo,
                c.borrado_solicitado,
                c.fecha_actualizacion
            FROM `{self._base()}.catalogos` c
            WHERE c.organizacion_id = @organizacion_id
            ORDER BY c.nombre
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id)]),
        ).result()

        return [dict(row.items()) for row in rows]

    def authorized(self, user: dict, organization_id: str, rows: list[dict], *, only_active: bool) -> list[dict]:
        """Catalogos que ESTA persona puede usar: VIEWER/EDITOR solo los asignados; ADMIN y SUPER_ADMIN, todos."""

        scope = catalog_scope(user, organization_id)

        return [
            row for row in rows
            if (scope is None or row["catalogo_id"] in scope) and (not only_active or row.get("activo") is True)
        ]

    # --- metadata de tablas (sin jobs) y totales ------------------------------------------------------------------
    def snapshots(self, rows: list[dict]) -> dict[str, dict]:
        pending = [(row["catalogo_id"], parallel.submit(catalog_service.table_snapshot, row)) for row in rows]

        return {catalog_id: deferred.get() for catalog_id, deferred in pending}

    def totals(self, rows: list[dict], snapshots: dict[str, dict]) -> dict[str, int | None]:
        """Registros por catalogo. `num_rows` cuando es exacto; un UNION ALL por dataset para los que conservan bajas o son historicos; `None` si no puede calcularse."""

        result: dict[str, int | None] = {}
        grouped: dict[str, list[tuple[dict, str | None]]] = {}

        for row in rows:
            snapshot = snapshots.get(row["catalogo_id"]) or {}
            state = snapshot.get("state")

            if state == "missing":
                result[row["catalogo_id"]] = 0                    # sin tabla fisica todavia: no puede tener registros
                continue

            if state != "ready":
                result[row["catalogo_id"]] = None
                continue

            predicate = None

            if catalog_vigencia.is_historic(row):
                predicate = actual_view.IN_FORCE_PREDICATE
            elif row.get("conserva_bajas"):
                predicate = "COALESCE(`_activo`, TRUE)"

            if predicate is None and snapshot.get("num_rows") is not None:
                result[row["catalogo_id"]] = snapshot["num_rows"]
                continue

            grouped.setdefault(f"{row['proyecto_bigquery']}.{row['dataset_bigquery']}", []).append((row, predicate))

        for items in grouped.values():
            for start in range(0, len(items), COUNT_UNION_LIMIT):
                result.update(self._count_union(items[start:start + COUNT_UNION_LIMIT]))

        return result

    def _count_union(self, items: list[tuple[dict, str | None]]) -> dict[str, int | None]:
        parts, params = [], []

        try:
            for index, (row, predicate) in enumerate(items):
                where = f" WHERE {predicate}" if predicate else ""
                parts.append(f"SELECT @c{index} AS catalogo_id, COUNT(*) AS n FROM `{catalog_service._table_ref(row)}`{where}")
                params.append(bigquery.ScalarQueryParameter(f"c{index}", "STRING", row["catalogo_id"]))

            rows = bigquery_service.client.query(
                "\nUNION ALL\n".join(parts), job_config=build_job_config(OP_DATA_READ, query_parameters=params),
            ).result()

            counted = {row["catalogo_id"]: int(row["n"]) for row in rows}
        except Exception:
            logger.warning("dashboard_count_failed catalogs=%s", len(items), exc_info=True)

            return {row["catalogo_id"]: None for row, _ in items}

        return {row["catalogo_id"]: counted.get(row["catalogo_id"]) for row, _ in items}

    # --- resumen administrativo (UNA consulta) --------------------------------------------------------------------
    def admin_summary(self, organization_id: str, *, current: datetime.date | None = None) -> dict:
        return self.admin_summary_many([organization_id], current=current, with_activity=True)

    def admin_summary_many(self, organization_ids: list[str], *, current: datetime.date | None = None, with_activity: bool = False) -> dict:
        """Usuarios (cada persona UNA vez aunque este en varias organizaciones), solicitudes de eliminacion de usuarios y errores operativos de las organizaciones indicadas.

        Errores operativos = constancias de auditoria con resultado FAILURE que pertenecen a un catalogo administrado (con `catalogo_id`) en los ultimos `RECENT_WINDOW_DAYS` dias:
        son las fallas de Catalog Manager y de BigQuery que el sistema registra; los rechazos de acceso no cuentan. No incluye errores que no dejaron constancia.
        """

        since = (current or today()) - datetime.timedelta(days=RECENT_WINDOW_DAYS - 1)
        hidden = ", ".join(repr(action.value) for action in HIDDEN_ACTIVITY)

        def run(with_requests: bool):
            base = self._base()
            requests_cte = (
                f""",
            solicitudes AS (
              SELECT usuario_id, ARRAY_AGG(STRUCT(borrado_solicitado_por AS por) ORDER BY fecha_actualizacion DESC LIMIT 1)[SAFE_OFFSET(0)] AS s
              FROM `{base}.usuario_perfil`
              WHERE usuario_id IN (SELECT usuario_id FROM vinculos)
              GROUP BY usuario_id
            )"""
                if with_requests else ""
            )
            requests_count = "(SELECT COUNTIF(s.por IS NOT NULL) FROM solicitudes)" if with_requests else "CAST(NULL AS INT64)"
            activity = (
                f""",
                  ARRAY(
                    SELECT AS STRUCT e.accion, e.resultado, e.fecha_evento, c.nombre AS catalogo, u.nombre AS usuario
                    FROM eventos e
                    LEFT JOIN `{base}.catalogos` c ON c.catalogo_id = e.catalogo_id
                    LEFT JOIN `{base}.usuarios` u ON u.usuario_id = e.usuario_id
                    WHERE e.accion NOT IN ({hidden})
                    ORDER BY e.fecha_evento DESC
                    LIMIT {RECENT_ACTIVITY_LIMIT}
                  ) AS actividad"""
                if with_activity else ""
            )

            return bigquery_service.client.query(
                f"""
                WITH vinculos AS (
                  SELECT DISTINCT uo.usuario_id, u.activo AS activo
                  FROM `{base}.usuario_organizacion` uo
                  JOIN `{base}.usuarios` u ON u.usuario_id = uo.usuario_id
                  WHERE uo.organizacion_id IN UNNEST(@organizaciones) AND uo.activo = TRUE
                ),
                eventos AS (
                  SELECT accion, resultado, fecha_evento, catalogo_id, usuario_id
                  FROM `{base}.auditoria`
                  WHERE organizacion_id IN UNNEST(@organizaciones) AND fecha_evento >= TIMESTAMP(@desde, '{TIMEZONE}')
                ){requests_cte}
                SELECT
                  (SELECT COUNTIF(activo IS TRUE) FROM vinculos) AS usuarios_activos,
                  (SELECT COUNTIF(activo IS NOT TRUE) FROM vinculos) AS usuarios_inactivos,
                  {requests_count} AS solicitudes_usuarios,
                  (SELECT COUNTIF(resultado = 'FAILURE' AND catalogo_id IS NOT NULL AND accion NOT IN ({hidden})) FROM eventos) AS errores{activity}
                """,
                job_config=bigquery.QueryJobConfig(query_parameters=[
                    bigquery.ArrayQueryParameter("organizaciones", "STRING", list(organization_ids)),
                    bigquery.ScalarQueryParameter("desde", "DATE", since),
                ]),
            ).result()

        try:
            rows = list(run(True))
        except NotFound:
            rows = list(run(False))          # `usuario_perfil` aun no existe: las solicitudes de usuarios no pueden calcularse (null)

        row = dict(rows[0].items()) if rows else {}
        summary = {
            "usuarios": {"activos": int(row.get("usuarios_activos") or 0), "inactivos": int(row.get("usuarios_inactivos") or 0)},
            "solicitudes_usuarios": None if row.get("solicitudes_usuarios") is None else int(row["solicitudes_usuarios"]),
            "errores": {"total": int(row.get("errores") or 0), "dias": RECENT_WINDOW_DAYS},
        }

        if with_activity:
            summary["actividad"] = [
                {
                    "accion": event["accion"],
                    "resultado": event["resultado"],
                    "fecha": _iso(event["fecha_evento"]),
                    "catalogo": event.get("catalogo"),
                    "usuario": event.get("usuario"),
                }
                for event in row.get("actividad") or []
            ]

        return summary

    # --- ultimas modificaciones (UNA consulta, solo operaciones COMPLETADAS) --------------------------------------
    def recent_modifications(self, organization_id: str, catalog_ids: list[str] | None) -> list[dict]:
        """Las ultimas `MODIFIED_LIMIT` operaciones de registros terminadas con exito (alta, cambio, baja, importacion) en catalogos AUTORIZADOS.

        La fuente es la auditoria con resultado SUCCESS: un intento fallido, rechazado o pendiente nunca cuenta como modificacion. `catalog_ids=None` = todos los de la organizacion (ADMIN).
        """

        if catalog_ids is not None and not catalog_ids:
            return []

        scope = "AND e.catalogo_id IN UNNEST(@catalogos)" if catalog_ids is not None else ""
        params = [
            bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id),
            bigquery.ArrayQueryParameter("acciones", "STRING", sorted(RECORD_BY_ACTION)),
        ]

        if catalog_ids is not None:
            params.append(bigquery.ArrayQueryParameter("catalogos", "STRING", sorted(catalog_ids)))

        rows = bigquery_service.client.query(
            f"""
            SELECT e.accion, e.fecha_evento, e.catalogo_id, c.nombre AS catalogo, u.nombre AS usuario
            FROM `{self._base()}.auditoria` e
            JOIN `{self._base()}.catalogos` c ON c.catalogo_id = e.catalogo_id AND c.organizacion_id = @organizacion_id
            LEFT JOIN `{self._base()}.usuarios` u ON u.usuario_id = e.usuario_id
            WHERE e.organizacion_id = @organizacion_id
              AND e.resultado = 'SUCCESS'
              AND e.accion IN UNNEST(@acciones)
              AND e.fecha_evento >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {MODIFIED_WINDOW_DAYS} DAY)
              {scope}
            ORDER BY e.fecha_evento DESC
            LIMIT {MODIFIED_LIMIT}
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=params),
        ).result()

        return [
            {
                "catalogo_id": row["catalogo_id"],
                "catalogo": row["catalogo"],
                "operacion": RECORD_BY_ACTION.get(row["accion"], "cambios"),
                "responsable": row["usuario"],
                "fecha": _iso(row["fecha_evento"]),
            }
            for row in rows
        ]

    # --- cache de resultados (seguro: la clave incluye organizacion, rol y alcance de catalogos) --------------------
    @staticmethod
    def _cached(key, force: bool, compute):
        if not force:
            hit, value = dashboard_cache.get(key)

            if hit:
                return copy.deepcopy(value)

        value = compute()
        dashboard_cache.set(key, copy.deepcopy(value))

        return value

    # --- Inicio ---------------------------------------------------------------------------------------------------
    def overview(self, user: dict, organization_id: str, role: str, *, refresh: bool = False) -> dict:
        is_admin = role in (Role.ADMIN.value, SUPER_ADMIN)
        preferences = parallel.submit(catalog_preferences.read, user["usuario_id"], organization_id)

        try:
            scope = catalog_scope(user, organization_id)
            key = ("overview", organization_id, role, None if scope is None else tuple(sorted(scope)))
            base = self._cached(key, refresh, lambda: self._overview_base(user, organization_id, is_admin))

            return self._overview_response(organization_id, role, base, preferences.get())
        finally:
            preferences.wait()                           # ninguna lectura lanzada sobrevive a la peticion

    def _overview_base(self, user: dict, organization_id: str, is_admin: bool) -> dict:
        """Todo lo que NO depende de las preferencias de la persona: es lo que se reutiliza entre peticiones."""

        summary = parallel.submit(self.admin_summary, organization_id) if is_admin else None
        scope = catalog_scope(user, organization_id)
        modified = None

        try:
            rows = self.catalog_rows(organization_id)
            mine = self.authorized(user, organization_id, rows, only_active=False)
            active = [row for row in mine if row.get("activo") is True]
            modified = parallel.submit(self.recent_modifications, organization_id, None if scope is None else [row["catalogo_id"] for row in active])
            snapshots = self.snapshots(active)
            totals = self.totals(active, snapshots)

            cards = {}

            for row in active:
                snapshot = snapshots.get(row["catalogo_id"]) or {}

                cards[row["catalogo_id"]] = {
                    "catalogo_id": row["catalogo_id"],
                    "nombre": row["nombre"],
                    "descripcion": row.get("descripcion") or None,
                    "registros": totals.get(row["catalogo_id"]),
                    "modificado": _iso(snapshot.get("modified")) or _iso(row.get("fecha_actualizacion")),
                    "disponible": snapshot.get("state") == "ready",
                }

            counted = list(totals.values())
            base = {
                "actualizado": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "indicadores": {
                    "catalogos_disponibles": sum(1 for item in cards.values() if item["disponible"]),
                    "catalogos_activos": len(active),
                    "registros": None if any(value is None for value in counted) else sum(counted),
                },
                "tarjetas": cards,
                "ultimas_modificaciones": modified.get(),
            }

            if is_admin:
                admin = summary.get()
                base["administracion"] = {
                    "catalogos_inactivos": sum(1 for row in mine if row.get("activo") is not True),
                    "usuarios": admin["usuarios"],
                    "solicitudes": {
                        "catalogos": sum(1 for row in mine if row.get("borrado_solicitado") is True),
                        "usuarios": admin["solicitudes_usuarios"],
                    },
                    "errores": admin["errores"],
                    "actividad": admin["actividad"],
                }

            return base
        finally:
            for deferred in (summary, modified):
                if deferred is not None:
                    deferred.wait()

    @staticmethod
    def _overview_response(organization_id: str, role: str, base: dict, preferences: dict) -> dict:
        cards = base["tarjetas"]
        favorites, frequent = catalog_preferences.split(preferences, set(cards))
        response = {
            "organizacion_id": organization_id,
            "rol": role,
            "actualizado": base["actualizado"],
            "indicadores": base["indicadores"],
            "favoritos": [cards[catalog_id] for catalog_id in favorites],
            "frecuentes": [cards[catalog_id] for catalog_id in frequent],
            "ultimas_modificaciones": base["ultimas_modificaciones"],
            "favoritos_disponibles": preferences["available"],
        }

        if "administracion" in base:
            response["administracion"] = base["administracion"]

        return response

    # --- Resumen general de las organizaciones de la persona -------------------------------------------------------
    def general(self, user: dict, *, refresh: bool = False) -> dict:
        """Indicadores consolidados de TODAS las organizaciones autorizadas y una tarjeta por organizacion. Cada persona se cuenta una vez; sin consultas por organizacion."""

        visible = visible_organization_ids(user)
        scopes = {}

        if visible is not None:
            for organization_id in sorted(visible):
                scope = catalog_scope(user, organization_id)
                scopes[organization_id] = None if scope is None else tuple(sorted(scope))

        key = ("general", user["usuario_id"], bool(user.get("is_super_admin")), tuple(scopes.items()) if visible is not None else "all")

        return self._cached(key, refresh, lambda: self._general(user, visible))

    def _general(self, user: dict, visible: set[str] | None) -> dict:
        organizations = self.organization_rows(visible)
        ids = [row["organizacion_id"] for row in organizations]
        admin_ids = [organization_id for organization_id in ids if role_for(user, organization_id) in (SUPER_ADMIN, Role.ADMIN.value)]
        summary = parallel.submit(self.admin_summary_many, admin_ids) if admin_ids else None

        try:
            rows = self.catalog_rows_many(ids) if ids else []
            by_org: dict[str, list[dict]] = {organization_id: [] for organization_id in ids}

            for row in rows:
                by_org[row["organizacion_id"]].append(row)

            mine, active = {}, {}

            for organization_id in ids:
                mine[organization_id] = self.authorized(user, organization_id, by_org[organization_id], only_active=False)
                active[organization_id] = [row for row in mine[organization_id] if row.get("activo") is True]

            every_active = [row for organization_id in ids for row in active[organization_id]]
            snapshots = self.snapshots(every_active)
            totals = self.totals(every_active, snapshots)

            def records(items: list[dict]) -> int | None:
                values = [totals.get(row["catalogo_id"]) for row in items]

                return None if any(value is None for value in values) else sum(values)

            response = {
                "actualizado": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "indicadores": {
                    "organizaciones": len(ids),
                    "catalogos_disponibles": sum(1 for row in every_active if (snapshots.get(row["catalogo_id"]) or {}).get("state") == "ready"),
                    "catalogos_activos": len(every_active),
                    "registros": records(every_active),
                },
                "organizaciones": [
                    {
                        "organizacion_id": organization_id,
                        "nombre": next(row["nombre"] for row in organizations if row["organizacion_id"] == organization_id),
                        "catalogos": len(active[organization_id]),
                        "registros": records(active[organization_id]),
                    }
                    for organization_id in ids
                ],
            }

            if admin_ids:
                admin = summary.get()
                response["administracion"] = {
                    "catalogos_inactivos": sum(1 for organization_id in admin_ids for row in mine[organization_id] if row.get("activo") is not True),
                    "usuarios": admin["usuarios"],
                    "solicitudes": {
                        "catalogos": sum(1 for organization_id in admin_ids for row in mine[organization_id] if row.get("borrado_solicitado") is True),
                        "usuarios": admin["solicitudes_usuarios"],
                    },
                    "errores": admin["errores"],
                }

            return response
        finally:
            if summary is not None:
                summary.wait()

    def organization_rows(self, visible: set[str] | None) -> list[dict]:
        """Organizaciones activas visibles para la persona (`None` = todas). Una sola lectura; solo identificador y nombre."""

        if visible is not None and not visible:
            return []

        where = "WHERE activo = TRUE" + (" AND organizacion_id IN UNNEST(@organizaciones)" if visible is not None else "")
        params = [bigquery.ArrayQueryParameter("organizaciones", "STRING", sorted(visible))] if visible is not None else []
        rows = bigquery_service.client.query(
            f"SELECT organizacion_id, nombre FROM `{self._base()}.organizaciones` {where} ORDER BY nombre",
            job_config=bigquery.QueryJobConfig(query_parameters=params),
        ).result()

        return [dict(row.items()) for row in rows]

    def catalog_rows_many(self, organization_ids: list[str]) -> list[dict]:
        rows = bigquery_service.client.query(
            f"""
            SELECT
                c.organizacion_id,
                c.catalogo_id,
                c.nombre,
                c.proyecto_bigquery,
                c.dataset_bigquery,
                c.tabla_bigquery,
                COALESCE(c.tipo_catalogo, 'normal') AS tipo_catalogo,
                COALESCE(c.modo_vigencia, 'actual') AS modo_vigencia,
                COALESCE(SAFE_CAST(JSON_VALUE(TO_JSON_STRING(c), '$.conserva_bajas') AS BOOL), FALSE) AS conserva_bajas,
                c.activo,
                c.borrado_solicitado
            FROM `{self._base()}.catalogos` c
            WHERE c.organizacion_id IN UNNEST(@organizaciones)
            ORDER BY c.nombre
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("organizaciones", "STRING", list(organization_ids))]),
        ).result()

        return [dict(row.items()) for row in rows]

    # --- Analisis y estadisticas ----------------------------------------------------------------------------------
    def analytics(self, user: dict, organization_id: str, role: str, period: dict) -> dict:
        is_admin = role in (Role.ADMIN.value, SUPER_ADMIN)
        temporal = parallel.submit(self._temporal, organization_id, period) if is_admin else None
        users = parallel.submit(self._users_distribution, organization_id) if is_admin else None

        try:
            return self._analytics(user, organization_id, role, period, is_admin, temporal, users)
        finally:
            for deferred in (temporal, users):
                if deferred is not None:
                    deferred.wait()

    def _analytics(self, user: dict, organization_id: str, role: str, period: dict, is_admin: bool, temporal, users) -> dict:
        rows = self.authorized(user, organization_id, self.catalog_rows(organization_id), only_active=True)
        totals = self.totals(rows, self.snapshots(rows))

        response = {
            "organizacion_id": organization_id,
            "rol": role,
            "periodo": period,
            "tiene_metricas_temporales": is_admin,
            "distribucion_registros": sorted(
                ({"catalogo_id": row["catalogo_id"], "nombre": row["nombre"], "registros": totals.get(row["catalogo_id"])} for row in rows),
                key=lambda item: (-(item["registros"] or 0), item["nombre"]),
            ),
        }

        if is_admin:
            response["administracion"] = {**temporal.get(), "usuarios": users.get()}

        return response

    def _temporal(self, organization_id: str, period: dict) -> dict:
        first, last = datetime.date.fromisoformat(period["desde"]), datetime.date.fromisoformat(period["hasta"])
        rows = bigquery_service.client.query(
            f"""
            SELECT DATE(fecha_evento, '{TIMEZONE}') AS dia, accion, resultado, COUNT(*) AS n
            FROM `{self._base()}.auditoria`
            WHERE organizacion_id = @organizacion_id
              AND fecha_evento >= TIMESTAMP(@desde, '{TIMEZONE}')
              AND fecha_evento < TIMESTAMP(DATE_ADD(@hasta, INTERVAL 1 DAY), '{TIMEZONE}')
            GROUP BY dia, accion, resultado
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id),
                bigquery.ScalarQueryParameter("desde", "DATE", first),
                bigquery.ScalarQueryParameter("hasta", "DATE", last),
            ]),
        ).result()

        return self.shape_temporal([dict(row.items()) for row in rows], first, last)

    @staticmethod
    def shape_temporal(rows: list[dict], first: datetime.date, last: datetime.date) -> dict:
        """Series por dia SIN huecos (un dia sin eventos es 0, no falta) a partir de las constancias agrupadas."""

        days = [first + datetime.timedelta(days=offset) for offset in range((last - first).days + 1)]
        records = {day: dict.fromkeys(RECORD_CATEGORIES, 0) for day in days}
        admin = {day: 0 for day in days}
        errors = {day: 0 for day in days}
        admin_totals = dict.fromkeys(ADMIN_CATEGORIES, 0)
        error_types: dict[str, int] = {}

        for row in rows:
            day, action, outcome, count = row["dia"], row["accion"], row["resultado"], int(row["n"])

            if day not in records:
                continue

            if outcome == "FAILURE":
                errors[day] += count
                error_types[action] = error_types.get(action, 0) + count
                continue

            if outcome != "SUCCESS":
                continue

            if action in RECORD_BY_ACTION:
                records[day][RECORD_BY_ACTION[action]] += count
            elif action in ADMIN_BY_ACTION:
                admin[day] += count
                admin_totals[ADMIN_BY_ACTION[action]] += count

        return {
            "actividad_registros": [{"dia": day.isoformat(), **records[day]} for day in days],
            "actividad_administrativa": {
                "por_dia": [{"dia": day.isoformat(), "total": admin[day]} for day in days],
                "por_categoria": [{"categoria": name, "total": total} for name, total in admin_totals.items()],
            },
            "errores": {
                "total": sum(errors.values()),
                "por_dia": [{"dia": day.isoformat(), "total": errors[day]} for day in days],
                "por_accion": [{"accion": name, "total": total} for name, total in sorted(error_types.items(), key=lambda item: (-item[1], item[0]))[:5]],
            },
        }

    def _users_distribution(self, organization_id: str) -> list[dict]:
        base = self._base()
        rows = bigquery_service.client.query(
            f"""
            SELECT UPPER(uo.rol) AS rol, u.activo AS activo, COUNT(DISTINCT uo.usuario_id) AS n
            FROM `{base}.usuario_organizacion` uo
            JOIN `{base}.usuarios` u ON u.usuario_id = uo.usuario_id
            WHERE uo.organizacion_id = @organizacion_id AND uo.activo = TRUE
            GROUP BY rol, activo
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id)]),
        ).result()
        by_role: dict[str, dict] = {}

        for row in rows:
            entry = by_role.setdefault(row["rol"], {"rol": row["rol"], "activos": 0, "inactivos": 0})
            entry["activos" if row["activo"] is True else "inactivos"] += int(row["n"])

        order = {"ADMIN": 0, "EDITOR": 1, "VIEWER": 2}

        return sorted(by_role.values(), key=lambda item: (order.get(item["rol"], 9), item["rol"]))


dashboard_service = DashboardService()

"""Administracion global de accesos (`/access`): usuarios, roles por organizacion y catalogos asignados.

Alcance, siempre calculado en el backend a partir del usuario autenticado (nunca de lo que mande el cliente):

  SUPER_ADMIN   todas las organizaciones, usuarios y catalogos (modelo especial: SUPER_ADMIN_EMAILS)
  ADMIN         solo las organizaciones donde tiene un vinculo ADMIN activo; no ve roles ni catalogos de las demas
  VIEWER/EDITOR sin acceso a este modulo (403)

Roles concedibles: VIEWER, EDITOR, ADMIN. SUPER_ADMIN no existe aqui: no se puede conceder ni siquiera por una peticion manipulada.

Modelo (ver docs/acceso-catalogos.md): `usuario_organizacion` define organizacion + rol; `usuario_catalogo` los catalogos de un VIEWER/EDITOR.
ADMIN no necesita filas en `usuario_catalogo`. Todo es baja LOGICA (`activo`), nunca DELETE fisico.

Atomicidad. BigQuery no ofrece aqui una transaccion entre sentencias, asi que cada operacion compuesta se ordena para que **un fallo a medias
nunca conceda acceso ni deje un estado ambiguo**:
  * Conceder VIEWER/EDITOR: primero las filas de catalogo (sin vinculo de organizacion no autorizan nada) y por ULTIMO el vinculo, que es lo que
    activa el acceso. Si el vinculo falla, las filas recien creadas se desactivan (compensacion) y el error se informa; no queda una concesion
    parcial silenciosa.
  * ADMIN -> VIEWER/EDITOR: primero se crean los catalogos, luego se cambia el rol (el usuario sigue siendo ADMIN mientras tanto).
  * VIEWER/EDITOR -> ADMIN: primero el rol; despues se desactivan las asignaciones individuales (si esa limpieza fallara quedan filas inertes:
    ADMIN no las usa, y la consulta de catalogos efectivos solo las considera para VIEWER/EDITOR).
  * Revocar una organizacion: primero el vinculo (el acceso se corta de inmediato), despues los catalogos.
La cache de identidad se vacia al terminar (`@invalidates_users`), asi que el siguiente request del usuario afectado ya ve el cambio (local a la
instancia; Railway corre con 1 replica).

Auditoria: cada operacion registra actor, organizacion, rol anterior/nuevo, catalogo y usuario afectado ENMASCARADO. Nunca tokens ni secretos.
"""

import logging
import uuid

from fastapi import HTTPException
from google.cloud import bigquery

from app.config import settings
from app.services.audit_service import AuditAction, Outcome, audit_service, mask_email
from app.services.auth_service import EMAIL_PATTERN, auth_service
from app.services.bigquery_service import bigquery_service
from app.services.email_domains import is_email_domain_allowed
from app.utils.authorization import administrable_organization_ids
from app.utils.cache import invalidates_users

logger = logging.getLogger(__name__)

ROLES = ("VIEWER", "EDITOR", "ADMIN")
SCOPED_ROLES = ("VIEWER", "EDITOR")
ESTADOS = ("activo", "inactivo", "sin_organizacion")

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
MAX_USERS_SCAN = 1000
MAX_SEARCH_LENGTH = 100
MAX_CATALOGS_PER_REQUEST = 50

MSG_LAST_ADMIN = "La organización debe conservar al menos un administrador."


def fail(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    return f"%{escaped}%"


class AccessRepository:
    """Toda consulta es parametrizada; ningun valor del cliente se concatena en el SQL."""

    @staticmethod
    def _t(name: str) -> str:
        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{name}`"

    def _rows(self, sql: str, params: list) -> list[dict]:
        rows = bigquery_service.client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()

        return [dict(row.items()) for row in rows]

    def _dml(self, sql: str, params: list) -> int:
        job = bigquery_service.client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
        job.result()

        return int(job.num_dml_affected_rows or 0)

    @staticmethod
    def _s(name: str, value: str | None):
        return bigquery.ScalarQueryParameter(name, "STRING", value)

    @staticmethod
    def _a(name: str, values: list[str]):
        return bigquery.ArrayQueryParameter(name, "STRING", list(values))

    # --- usuarios ------------------------------------------------------------------------------------------------
    def get_user(self, usuario_id: str) -> dict | None:
        rows = self._rows(
            f"SELECT usuario_id, email, nombre, activo FROM {self._t('usuarios')} WHERE usuario_id = @usuario_id LIMIT 1",
            [self._s("usuario_id", usuario_id)],
        )

        return rows[0] if rows else None

    def find_user_by_email(self, email: str) -> dict | None:
        rows = self._rows(
            f"SELECT usuario_id, email, nombre, activo FROM {self._t('usuarios')} WHERE LOWER(TRIM(email)) = @email ORDER BY fecha_creacion ASC NULLS LAST, usuario_id ASC LIMIT 1",
            [self._s("email", email)],
        )

        return rows[0] if rows else None

    def list_users(self, like: str | None, limit: int) -> list[dict]:
        where = "WHERE (LOWER(email) LIKE @like OR LOWER(nombre) LIKE @like)" if like else ""
        params = [bigquery.ScalarQueryParameter("limit", "INT64", limit)]

        if like:
            params.append(self._s("like", like))

        return self._rows(
            f"SELECT usuario_id, email, nombre, activo FROM {self._t('usuarios')} {where} ORDER BY LOWER(email) LIMIT @limit",
            params,
        )

    # --- organizaciones y catalogos ------------------------------------------------------------------------------
    def list_organizations(self, organization_ids: list[str] | None) -> list[dict]:
        where = "AND organizacion_id IN UNNEST(@ids)" if organization_ids is not None else ""
        params = [self._a("ids", organization_ids)] if organization_ids is not None else []

        return self._rows(
            f"SELECT organizacion_id, nombre, codigo FROM {self._t('organizaciones')} WHERE activo = TRUE {where} ORDER BY nombre",
            params,
        )

    def list_catalogs(self, organization_ids: list[str]) -> list[dict]:
        return self._rows(
            f"SELECT catalogo_id, organizacion_id, nombre FROM {self._t('catalogos')} "
            "WHERE activo = TRUE AND organizacion_id IN UNNEST(@ids) ORDER BY nombre",
            [self._a("ids", organization_ids)],
        )

    # --- vinculos usuario-organizacion ---------------------------------------------------------------------------
    def list_assignments(self, usuario_ids: list[str]) -> list[dict]:
        """Vinculos ACTIVOS hacia organizaciones ACTIVAS (los mismos que cuentan para el gate de plataforma)."""

        return self._rows(
            f"""
            SELECT uo.usuario_organizacion_id, uo.usuario_id, uo.organizacion_id, UPPER(uo.rol) AS rol,
                   o.nombre AS organizacion_nombre, o.codigo AS organizacion_codigo
            FROM {self._t('usuario_organizacion')} uo
            JOIN {self._t('organizaciones')} o ON o.organizacion_id = uo.organizacion_id AND o.activo = TRUE
            WHERE uo.activo = TRUE AND uo.usuario_id IN UNNEST(@ids)
            ORDER BY o.nombre
            """,
            [self._a("ids", usuario_ids)],
        )

    def get_assignment(self, usuario_organizacion_id: str) -> dict | None:
        rows = self._rows(
            f"""
            SELECT uo.usuario_organizacion_id, uo.usuario_id, uo.organizacion_id, UPPER(uo.rol) AS rol
            FROM {self._t('usuario_organizacion')} uo
            JOIN {self._t('organizaciones')} o ON o.organizacion_id = uo.organizacion_id AND o.activo = TRUE
            WHERE uo.usuario_organizacion_id = @id AND uo.activo = TRUE
            LIMIT 1
            """,
            [self._s("id", usuario_organizacion_id)],
        )

        return rows[0] if rows else None

    def find_active_assignment(self, usuario_id: str, organization_id: str) -> dict | None:
        rows = self._rows(
            f"SELECT usuario_organizacion_id, UPPER(rol) AS rol FROM {self._t('usuario_organizacion')} "
            "WHERE usuario_id = @usuario_id AND organizacion_id = @org AND activo = TRUE LIMIT 1",
            [self._s("usuario_id", usuario_id), self._s("org", organization_id)],
        )

        return rows[0] if rows else None

    def count_active_admins(self, organization_id: str) -> int:
        rows = self._rows(
            f"""
            SELECT COUNT(DISTINCT uo.usuario_id) AS n
            FROM {self._t('usuario_organizacion')} uo
            JOIN {self._t('usuarios')} u ON u.usuario_id = uo.usuario_id AND u.activo = TRUE
            WHERE uo.organizacion_id = @org AND uo.activo = TRUE AND UPPER(uo.rol) = 'ADMIN'
            """,
            [self._s("org", organization_id)],
        )

        return int(rows[0]["n"]) if rows else 0

    def insert_assignment(self, usuario_organizacion_id: str, usuario_id: str, organization_id: str, rol: str) -> None:
        self._dml(
            f"""
            INSERT INTO {self._t('usuario_organizacion')}
            (usuario_organizacion_id, usuario_id, organizacion_id, rol, activo, fecha_creacion, fecha_actualizacion)
            VALUES (@id, @usuario_id, @org, @rol, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
            """,
            [self._s("id", usuario_organizacion_id), self._s("usuario_id", usuario_id), self._s("org", organization_id), self._s("rol", rol)],
        )

    def update_role(self, usuario_organizacion_id: str, rol: str) -> int:
        return self._dml(
            f"UPDATE {self._t('usuario_organizacion')} SET rol = @rol, fecha_actualizacion = CURRENT_TIMESTAMP() "
            "WHERE usuario_organizacion_id = @id AND activo = TRUE",
            [self._s("rol", rol), self._s("id", usuario_organizacion_id)],
        )

    def deactivate_assignment(self, usuario_organizacion_id: str) -> int:
        return self._dml(
            f"UPDATE {self._t('usuario_organizacion')} SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP() "
            "WHERE usuario_organizacion_id = @id AND activo = TRUE",
            [self._s("id", usuario_organizacion_id)],
        )

    # --- asignaciones de catalogo --------------------------------------------------------------------------------
    def list_catalog_assignments(self, usuario_ids: list[str]) -> list[dict]:
        """Asignaciones ACTIVAS de catalogos activos que pertenecen a la organizacion de la fila (DISTINCT: sin duplicados)."""

        return self._rows(
            f"""
            SELECT DISTINCT uc.usuario_id, uc.organizacion_id, uc.catalogo_id, c.nombre AS catalogo_nombre
            FROM {self._t('usuario_catalogo')} uc
            JOIN {self._t('catalogos')} c
              ON c.catalogo_id = uc.catalogo_id AND c.organizacion_id = uc.organizacion_id AND c.activo = TRUE
            WHERE uc.activo = TRUE AND uc.usuario_id IN UNNEST(@ids)
            ORDER BY c.nombre
            """,
            [self._a("ids", usuario_ids)],
        )

    def active_catalog_ids(self, usuario_id: str, organization_id: str) -> set[str]:
        rows = self._rows(
            f"SELECT DISTINCT catalogo_id FROM {self._t('usuario_catalogo')} "
            "WHERE usuario_id = @usuario_id AND organizacion_id = @org AND activo = TRUE",
            [self._s("usuario_id", usuario_id), self._s("org", organization_id)],
        )

        return {row["catalogo_id"] for row in rows}

    def insert_catalog_rows(self, row_ids: list[str], usuario_id: str, organization_id: str, catalog_ids: list[str], actor_id: str) -> None:
        # row_ids[i] <-> catalog_ids[i]: los identificadores los genera el servicio para poder compensar si algo falla despues.
        self._dml(
            f"""
            INSERT INTO {self._t('usuario_catalogo')}
            (usuario_catalogo_id, usuario_id, organizacion_id, catalogo_id, activo, creado_por, fecha_creacion, fecha_actualizacion)
            SELECT rid, @usuario_id, @org, cid, TRUE, @actor, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP()
            FROM UNNEST(@catalog_ids) AS cid WITH OFFSET AS i
            JOIN UNNEST(@row_ids) AS rid WITH OFFSET AS j ON i = j
            """,
            [self._s("usuario_id", usuario_id), self._s("org", organization_id), self._s("actor", actor_id),
             self._a("catalog_ids", catalog_ids), self._a("row_ids", row_ids)],
        )

    def deactivate_catalog_rows(self, usuario_id: str, organization_id: str, catalog_ids: list[str] | None = None) -> int:
        only = "AND catalogo_id IN UNNEST(@catalog_ids)" if catalog_ids is not None else ""
        params = [self._s("usuario_id", usuario_id), self._s("org", organization_id)]

        if catalog_ids is not None:
            params.append(self._a("catalog_ids", catalog_ids))

        return self._dml(
            f"UPDATE {self._t('usuario_catalogo')} SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP() "
            f"WHERE usuario_id = @usuario_id AND organizacion_id = @org AND activo = TRUE {only}",
            params,
        )

    def deactivate_catalog_rows_by_id(self, row_ids: list[str]) -> int:
        return self._dml(
            f"UPDATE {self._t('usuario_catalogo')} SET activo = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP() "
            "WHERE usuario_catalogo_id IN UNNEST(@row_ids) AND activo = TRUE",
            [self._a("row_ids", row_ids)],
        )


class AccessService:
    def __init__(self, repository: AccessRepository | None = None):
        self.repo = repository or AccessRepository()

    # --- alcance --------------------------------------------------------------------------------------------------
    @staticmethod
    def scope(actor: dict) -> set[str] | None:
        """Organizaciones que el actor administra: None = todas (SUPER_ADMIN). Se calcula siempre en el servidor."""

        return administrable_organization_ids(actor)

    def require_org(self, actor: dict, organization_id: str) -> None:
        scope = self.scope(actor)

        if scope is not None and organization_id not in scope:
            raise fail(403, "ACCESS_SCOPE_DENIED", "No puedes administrar los accesos de esta organización.")

    def _assignment_in_scope(self, actor: dict, usuario_organizacion_id: str) -> dict:
        assignment = self.repo.get_assignment(usuario_organizacion_id)

        if assignment is None:
            raise fail(404, "ASSIGNMENT_NOT_FOUND", "No se encontró ese acceso.")

        self.require_org(actor, assignment["organizacion_id"])

        return assignment

    def _validate_role(self, rol) -> str:
        value = str(rol or "").upper()

        if value not in ROLES:
            raise fail(400, "INVALID_ROLE", "Rol no válido. Debe ser VIEWER, EDITOR o ADMIN.")

        return value

    def _validate_catalogs(self, organization_id: str, catalog_ids, *, required: bool) -> list[str]:
        ids = list(dict.fromkeys(str(c) for c in (catalog_ids or [])))            # sin duplicados, en orden

        if len(ids) > MAX_CATALOGS_PER_REQUEST:
            raise fail(400, "TOO_MANY_CATALOGS", f"Máximo {MAX_CATALOGS_PER_REQUEST} catálogos por operación.")

        if required and not ids:
            raise fail(400, "CATALOGS_REQUIRED", "Selecciona al menos un catálogo para un VIEWER o EDITOR.")

        valid = {c["catalogo_id"] for c in self.repo.list_catalogs([organization_id])}

        if any(cid not in valid for cid in ids):
            raise fail(400, "INVALID_CATALOG", "Algún catálogo no existe, está inactivo o no pertenece a esa organización.")

        return ids

    def _check_last_admin(self, actor: dict, assignment: dict, confirm: bool) -> bool:
        """Evita dejar una organizacion sin administradores. Devuelve True si SUPER_ADMIN lo confirmo explicitamente."""

        if assignment["rol"] != "ADMIN" or self.repo.count_active_admins(assignment["organizacion_id"]) > 1:
            return False

        if actor.get("is_super_admin") and confirm:
            return True

        raise fail(409, "LAST_ADMIN", MSG_LAST_ADMIN, requires_confirmation=bool(actor.get("is_super_admin")))

    def _audit(self, actor: dict, action: AuditAction, **details) -> None:
        audit_service.event(actor, action, **details)

    # --- lectura ---------------------------------------------------------------------------------------------------
    def options(self, actor: dict) -> dict:
        scope = self.scope(actor)
        organizations = self.repo.list_organizations(None if scope is None else sorted(scope))
        catalogs = self.repo.list_catalogs([o["organizacion_id"] for o in organizations]) if organizations else []

        return {
            "roles": list(ROLES),
            "can_manage_all": scope is None,
            "organizations": [
                {
                    "organizacion_id": o["organizacion_id"],
                    "nombre": o["nombre"],
                    "codigo": o["codigo"],
                    "catalogs": [
                        {"catalogo_id": c["catalogo_id"], "nombre": c["nombre"]}
                        for c in catalogs if c["organizacion_id"] == o["organizacion_id"]
                    ],
                }
                for o in organizations
            ],
        }

    def list_users(self, actor: dict, *, search=None, organization_id=None, rol=None, estado=None, page=1, page_size=DEFAULT_PAGE_SIZE) -> dict:
        scope = self.scope(actor)
        search = (search or "").strip().lower()[:MAX_SEARCH_LENGTH]

        if rol is not None:
            rol = self._validate_role(rol)

        if estado is not None and estado not in ESTADOS:
            raise fail(400, "INVALID_FILTER", "Estado no válido.")

        if organization_id:
            self.require_org(actor, organization_id)

        page = max(1, int(page))
        page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)

        users = self.repo.list_users(_like(search) if search else None, MAX_USERS_SCAN)
        ids = [u["usuario_id"] for u in users]
        assignments = self.repo.list_assignments(ids) if ids else []
        catalog_rows = self.repo.list_catalog_assignments(ids) if ids else []

        by_user: dict[str, list[dict]] = {}
        for assignment in assignments:
            by_user.setdefault(assignment["usuario_id"], []).append(assignment)

        catalogs_by_key: dict[tuple, list[dict]] = {}
        for row in catalog_rows:
            catalogs_by_key.setdefault((row["usuario_id"], row["organizacion_id"]), []).append(
                {"catalogo_id": row["catalogo_id"], "nombre": row["catalogo_nombre"]}
            )

        data = []

        for user in users:
            everything = by_user.get(user["usuario_id"], [])
            # El ADMIN solo recibe lo que administra; lo ajeno se descarta aqui (no se envia para esconderlo en React).
            visible = [a for a in everything if scope is None or a["organizacion_id"] in scope]
            sin_organizacion = not everything

            if not visible and not sin_organizacion:
                continue

            if organization_id and not any(a["organizacion_id"] == organization_id for a in visible):
                continue

            if rol and not any(a["rol"] == rol for a in visible):
                continue

            if estado == "activo" and user["activo"] is not True:
                continue
            if estado == "inactivo" and user["activo"] is True:
                continue
            if estado == "sin_organizacion" and not sin_organizacion:
                continue

            rows = []
            for a in visible:
                if organization_id and a["organizacion_id"] != organization_id:
                    continue

                admin = a["rol"] == "ADMIN"
                catalogs = [] if admin else catalogs_by_key.get((user["usuario_id"], a["organizacion_id"]), [])
                rows.append({
                    "usuario_organizacion_id": a["usuario_organizacion_id"],
                    "organizacion_id": a["organizacion_id"],
                    "organizacion_nombre": a["organizacion_nombre"],
                    "rol": a["rol"],
                    "all_catalogs": admin,
                    "catalogs": catalogs,
                    "catalog_count": len(catalogs),
                    "effective": admin or bool(catalogs),
                })

            data.append({
                "usuario_id": user["usuario_id"],
                "email": user["email"],
                "nombre": user["nombre"],
                "activo": user["activo"] is True,
                "pendiente": str(user["nombre"]).strip().lower() == str(user["email"]).strip().lower(),
                "sin_organizacion": sin_organizacion,
                "assignments": rows,
            })

        total = len(data)
        total_pages = max(1, -(-total // page_size))
        start = (page - 1) * page_size

        return {"total": total, "page": page, "page_size": page_size, "total_pages": total_pages, "data": data[start:start + page_size]}

    # --- usuarios --------------------------------------------------------------------------------------------------
    def create_user(self, actor: dict, email: str) -> dict:
        email = str(email or "").strip().lower()

        if not EMAIL_PATTERN.fullmatch(email) or len(email) > 254:
            raise fail(400, "INVALID_EMAIL", "El correo no es válido.")

        domain_allowed = is_email_domain_allowed(email)
        existing = self.repo.find_user_by_email(email)

        if existing:
            return {"usuario_id": existing["usuario_id"], "email": existing["email"], "created": False, "domain_allowed": domain_allowed}

        user = auth_service.create_pending_user(email)

        # Otra peticion pudo registrar el mismo correo entre la consulta y el alta: es la misma respuesta que «ya existia», sin segunda fila ni evento de creacion.
        if not user.get("created", True):
            return {"usuario_id": user["usuario_id"], "email": user["email"], "created": False, "domain_allowed": domain_allowed}

        self._audit(actor, AuditAction.USER_CREATED, field=mask_email(email), resource_type="usuario", resource_id=user["usuario_id"],
                    metadata={"dominio_permitido": domain_allowed})

        # Crear un usuario NO concede entrada: sin organizacion (y, si es VIEWER/EDITOR, sin catalogo) el gate de plataforma lo rechaza.
        return {"usuario_id": user["usuario_id"], "email": user["email"], "created": True, "domain_allowed": domain_allowed}

    # --- ruta legacy (/users/organizations/{id}/roles, solo SUPER_ADMIN) ------------------------------------------
    def assign_admin_by_email(self, actor: dict, organization_id: str, email: str, rol: str) -> dict:
        """Camino de la pagina antigua de roles, ahora sobre ESTE servicio (un solo modelo de concesion): solo ADMIN. VIEWER y EDITOR necesitan catalogos
        y se conceden desde Accesos; asi la pagina antigua no puede crear un vinculo VIEWER/EDITOR activo sin catalogos."""

        if str(rol or "").upper() != "ADMIN":
            raise fail(400, "USE_ACCESS_ADMIN", "VIEWER y EDITOR se conceden desde Accesos: necesitan al menos un catálogo.")

        email = str(email or "").strip().lower()

        if not EMAIL_PATTERN.fullmatch(email):
            raise fail(400, "INVALID_EMAIL", "El correo no es válido.")

        self.require_org(actor, organization_id)

        user = self.repo.find_user_by_email(email)
        pending = user is None

        if pending:
            user = auth_service.create_pending_user(email)

            # Solo quien inserta la fila deja el evento de creacion; si otra peticion la creo antes, se sigue con esa misma fila.
            if user.get("created", True):
                self._audit(actor, AuditAction.USER_CREATED, field=mask_email(email), resource_type="usuario", resource_id=user["usuario_id"],
                            metadata={"dominio_permitido": is_email_domain_allowed(email)})

        existing = self.repo.find_active_assignment(user["usuario_id"], organization_id)

        if existing and existing["rol"] == "ADMIN":
            return {"status": "ok", "message": "Rol actualizado correctamente", "usuario_organizacion_id": existing["usuario_organizacion_id"],
                    "usuario_pendiente": False, "rol_existente": True}

        if existing:
            self.change_role(actor, existing["usuario_organizacion_id"], "ADMIN")
            assignment_id = existing["usuario_organizacion_id"]
        else:
            assignment_id = self.grant_organization(actor, usuario_id=user["usuario_id"], organizacion_id=organization_id, rol="ADMIN")[
                "usuario_organizacion_id"
            ]

        return {
            "status": "ok",
            "message": (
                "Rol asignado. La persona aun no ha iniciado sesion: tendra acceso en cuanto entre con su cuenta de Google"
                if pending
                else ("Rol actualizado correctamente" if existing else "Rol asignado correctamente")
            ),
            "usuario_organizacion_id": assignment_id,
            "usuario_pendiente": pending,
            "rol_existente": bool(existing),
        }

    # --- organizaciones --------------------------------------------------------------------------------------------
    @invalidates_users
    def grant_organization(self, actor: dict, *, usuario_id: str, organizacion_id: str, rol: str, catalogo_ids=None) -> dict:
        rol = self._validate_role(rol)
        self.require_org(actor, organizacion_id)

        if not self.repo.list_organizations([organizacion_id]):
            raise fail(404, "ORGANIZATION_NOT_FOUND", "La organización no existe o está inactiva.")

        user = self.repo.get_user(usuario_id)

        if user is None:
            raise fail(404, "USER_NOT_FOUND", "El usuario no existe. Agrégalo primero.")

        if user["activo"] is not True:
            raise fail(409, "USER_INACTIVE", "El usuario está inactivo.")

        if self.repo.find_active_assignment(usuario_id, organizacion_id):
            raise fail(409, "ASSIGNMENT_EXISTS", "Ya tiene acceso a esta organización. Edita su rol o sus catálogos.")

        scoped = rol in SCOPED_ROLES

        if not scoped and catalogo_ids:
            raise fail(400, "ADMIN_HAS_ALL_CATALOGS", "Un ADMIN tiene todos los catálogos de su organización; no se asignan individualmente.")

        catalogs = self._validate_catalogs(organizacion_id, catalogo_ids, required=True) if scoped else []
        assignment_id = str(uuid.uuid4())
        row_ids = [str(uuid.uuid4()) for _ in catalogs]

        # Catalogos primero (inertes sin vinculo), vinculo ultimo (es lo que activa el acceso).
        if catalogs:
            self.repo.insert_catalog_rows(row_ids, usuario_id, organizacion_id, catalogs, actor["usuario_id"])

        try:
            self.repo.insert_assignment(assignment_id, usuario_id, organizacion_id, rol)
        except Exception:
            self._compensate(actor, row_ids, "grant_organization")
            raise

        self._audit(actor, AuditAction.ORG_ROLE_GRANTED, organization_id=organizacion_id, field=mask_email(user["email"]), after=rol,
                    resource_type="usuario_organizacion", resource_id=assignment_id,
                    metadata={"rol": rol, "catalogos": catalogs, "cantidad_catalogos": len(catalogs)})

        return {"status": "ok", "usuario_organizacion_id": assignment_id, "rol": rol, "catalog_count": len(catalogs), "effective": (not scoped) or bool(catalogs)}

    def _compensate(self, actor: dict, row_ids: list[str], operation: str) -> None:
        """Desactiva las filas de catalogo creadas por una operacion que fallo. Si ni eso se logra, queda constancia (son filas inertes)."""

        if not row_ids:
            return

        try:
            self.repo.deactivate_catalog_rows_by_id(row_ids)
        except Exception:
            logger.error("No se pudo compensar la operacion de accesos %s (%s filas inertes)", operation, len(row_ids), exc_info=True)
            self._audit(actor, AuditAction.CATALOG_ACCESS_REVOKED, outcome=Outcome.FAILURE,
                        metadata={"operacion": operation, "compensacion_fallida": True, "filas": len(row_ids)})

    @invalidates_users
    def change_role(self, actor: dict, usuario_organizacion_id: str, rol: str, catalogo_ids=None, confirm_last_admin: bool = False) -> dict:
        new_role = self._validate_role(rol)
        assignment = self._assignment_in_scope(actor, usuario_organizacion_id)
        old_role = assignment["rol"]
        organization_id, usuario_id = assignment["organizacion_id"], assignment["usuario_id"]

        if new_role == old_role:
            return {"status": "ok", "unchanged": True, "rol": old_role}

        override = False

        if old_role == "ADMIN":
            override = self._check_last_admin(actor, assignment, confirm_last_admin)

        created: list[str] = []
        catalogs: list[str] = []

        if old_role == "ADMIN" and new_role in SCOPED_ROLES:
            # No se hereda "todos los catalogos": hay que elegir explicitamente al menos uno.
            catalogs = self._validate_catalogs(organization_id, catalogo_ids, required=True)
            missing = [c for c in catalogs if c not in self.repo.active_catalog_ids(usuario_id, organization_id)]

            if missing:
                created = [str(uuid.uuid4()) for _ in missing]
                self.repo.insert_catalog_rows(created, usuario_id, organization_id, missing, actor["usuario_id"])
        elif catalogo_ids:
            raise fail(400, "CATALOGS_NOT_APPLICABLE", "Los catálogos solo se eligen al pasar de ADMIN a VIEWER o EDITOR.")

        try:
            changed = self.repo.update_role(usuario_organizacion_id, new_role)
        except Exception:
            self._compensate(actor, created, "change_role")
            raise

        if changed == 0:
            self._compensate(actor, created, "change_role")
            raise fail(404, "ASSIGNMENT_NOT_FOUND", "No se encontró ese acceso.")

        if new_role == "ADMIN":
            # ADMIN ya tiene todos los catalogos: las asignaciones individuales se dan de baja para evitar ambiguedad.
            try:
                self.repo.deactivate_catalog_rows(usuario_id, organization_id)
            except Exception:
                logger.error("No se pudieron desactivar las asignaciones de catalogo tras pasar a ADMIN", exc_info=True)

        user = self.repo.get_user(usuario_id) or {}
        self._audit(actor, AuditAction.ORG_ROLE_CHANGED, organization_id=organization_id, field=mask_email(user.get("email")),
                    before=old_role, after=new_role, resource_type="usuario_organizacion", resource_id=usuario_organizacion_id,
                    metadata={"rol_anterior": old_role, "rol_nuevo": new_role, "catalogos": catalogs, "ultimo_admin_confirmado": override})

        return {"status": "ok", "unchanged": False, "rol": new_role}

    @invalidates_users
    def revoke_organization(self, actor: dict, usuario_organizacion_id: str, confirm_last_admin: bool = False) -> dict:
        assignment = self._assignment_in_scope(actor, usuario_organizacion_id)
        override = self._check_last_admin(actor, assignment, confirm_last_admin)
        organization_id, usuario_id = assignment["organizacion_id"], assignment["usuario_id"]

        # Primero el vinculo (corta el acceso al instante), despues los catalogos (para no dejar permisos huerfanos activos).
        if self.repo.deactivate_assignment(usuario_organizacion_id) == 0:
            raise fail(404, "ASSIGNMENT_NOT_FOUND", "No se encontró ese acceso.")

        revoked = self.repo.deactivate_catalog_rows(usuario_id, organization_id)
        user = self.repo.get_user(usuario_id) or {}
        self._audit(actor, AuditAction.ORG_ROLE_REVOKED, organization_id=organization_id, field=mask_email(user.get("email")),
                    before=assignment["rol"], resource_type="usuario_organizacion", resource_id=usuario_organizacion_id,
                    metadata={"rol": assignment["rol"], "catalogos_revocados": revoked, "ultimo_admin_confirmado": override})

        return {"status": "ok", "catalogs_revoked": revoked}

    # --- catalogos -------------------------------------------------------------------------------------------------
    @invalidates_users
    def add_catalogs(self, actor: dict, usuario_organizacion_id: str, catalogo_ids) -> dict:
        assignment = self._assignment_in_scope(actor, usuario_organizacion_id)

        if assignment["rol"] not in SCOPED_ROLES:
            raise fail(400, "ADMIN_HAS_ALL_CATALOGS", "Un ADMIN ya tiene todos los catálogos de su organización.")

        organization_id, usuario_id = assignment["organizacion_id"], assignment["usuario_id"]
        catalogs = self._validate_catalogs(organization_id, catalogo_ids, required=True)
        existing = self.repo.active_catalog_ids(usuario_id, organization_id)
        missing = [c for c in catalogs if c not in existing]                 # nunca se duplica una asignacion activa

        if missing:
            self.repo.insert_catalog_rows([str(uuid.uuid4()) for _ in missing], usuario_id, organization_id, missing, actor["usuario_id"])
            user = self.repo.get_user(usuario_id) or {}
            self._audit(actor, AuditAction.CATALOG_ACCESS_GRANTED, organization_id=organization_id, catalog_id=missing[0] if len(missing) == 1 else None,
                        field=mask_email(user.get("email")), after=assignment["rol"], resource_type="usuario_organizacion",
                        resource_id=usuario_organizacion_id, metadata={"rol": assignment["rol"], "catalogos": missing})

        return {"status": "ok", "added": missing, "already_assigned": [c for c in catalogs if c in existing],
                "catalog_count": len(existing) + len(missing), "effective": True}

    @invalidates_users
    def revoke_catalog(self, actor: dict, usuario_organizacion_id: str, catalogo_id: str) -> dict:
        assignment = self._assignment_in_scope(actor, usuario_organizacion_id)

        if assignment["rol"] not in SCOPED_ROLES:
            raise fail(400, "ADMIN_HAS_ALL_CATALOGS", "Un ADMIN tiene todos los catálogos; no hay asignaciones individuales que revocar.")

        organization_id, usuario_id = assignment["organizacion_id"], assignment["usuario_id"]

        if self.repo.deactivate_catalog_rows(usuario_id, organization_id, [catalogo_id]) == 0:
            raise fail(404, "CATALOG_NOT_ASSIGNED", "Ese catálogo no está asignado a este usuario.")

        remaining = len(self.repo.active_catalog_ids(usuario_id, organization_id))
        user = self.repo.get_user(usuario_id) or {}
        # Se conserva el vinculo de organizacion: el usuario queda "sin catalogos" (sin acceso efectivo) y se le puede volver a conceder uno.
        self._audit(actor, AuditAction.CATALOG_ACCESS_REVOKED, organization_id=organization_id, catalog_id=catalogo_id,
                    field=mask_email(user.get("email")), before=assignment["rol"], resource_type="usuario_organizacion",
                    resource_id=usuario_organizacion_id, metadata={"rol": assignment["rol"], "restantes": remaining, "ultimo_catalogo": remaining == 0})

        return {"status": "ok", "catalog_count": remaining, "effective": remaining > 0}


access_service = AccessService()

"""Dominios de correo por organizacion (`catalog_manager.organizacion_dominios`) y la regla central de elegibilidad de un correo.

REGLA FUNDAMENTAL: un dominio permitido NUNCA concede acceso a Catalog Manager. Solo decide que una identidad de correo es ELEGIBLE para autenticarse. La autorizacion sigue
siendo: usuario registrado y activo + organizacion + rol + catalogos (VIEWER/EDITOR) + `has_platform_access`. Un dominio no asigna organizacion, ni crea usuarios, roles o catalogos, y
no limita a que organizacion puede pertenecer una persona (alguien de @empresa.mx puede recibir acceso a otra organizacion si un administrador se lo concede).

Dominios elegibles = `ALLOWED_EMAIL_DOMAINS` (lista global, variable de entorno) UNION los dominios activos de `organizacion_dominios` (de organizaciones activas). La lista global sigue
siendo independiente: un dominio puede estar en ambas sin efectos duplicados. No tiene relacion con los "Authorized domains" de Firebase (esos son dominios web del frontend).

Normalizacion: `trim`, minusculas y sin `@` inicial. Formato: solo dominios con puntos, etiquetas LDH (letras, digitos y guion), TLD de letras; sin `@` interior, esquema, ruta ni espacios.
No hay consulta DNS. Dominios internacionalizados: se guardan en punycode (`xn--`).

Unicidad: un mismo dominio ACTIVO no puede pertenecer a dos organizaciones (409 DOMAIN_ALREADY_ASSIGNED). BigQuery no tiene restricciones: la comprobacion es del servicio (verificar y luego
escribir; no es atomica entre peticiones simultaneas, pero solo SUPER_ADMIN escribe y la tabla es minima). Principal: como maximo UNO activo por organizacion; para cambiarlo se quita primero
el anterior y despues se marca el nuevo, de modo que un fallo a medias deja CERO principales (seguro), nunca dos.

Permisos (API): SUPER_ADMIN crea, modifica y desactiva; el ADMIN de la organizacion solo lee (sus dominios activos); los demas no. Desactivar es BAJA LOGICA (`activo = FALSE`, y deja de
ser principal): no borra usuarios, roles ni catalogos; reactivar el dominio restaura la elegibilidad sin reconstruir permisos.

Cache: la lista de dominios NO se cachea (se consulta solo cuando el dominio del correo no esta en la lista global y la identidad no esta en la cache de 60 s). Aun asi, cada cambio vacia la
cache de identidad (`invalidate_user_access`) para que un dominio desactivado deje de aceptarse en el siguiente request, no hasta 60 s despues.
"""

import re
import uuid

from fastapi import HTTPException
from google.cloud import bigquery

from app.config import settings
from app.services.audit_service import AuditAction, audit_service
from app.services.bigquery_service import bigquery_service
from app.utils.cache import invalidate_user_access

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN_PATTERN = re.compile(rf"(?=.{{1,253}}$)(?:{_LABEL}\.)+[a-z]{{2,63}}")

MSG_INVALID_DOMAIN = "El dominio no es válido. Usa un dominio como empresa.mx (sin @, sin https:// y sin rutas)."


def normalize_email_domain(value) -> str:
    """trim + minusculas + sin `@` inicial. No valida: usar `validate_email_domain` para guardar."""

    text = str(value if value is not None else "").strip().lower()

    return text[1:] if text.startswith("@") else text


def validate_email_domain(value) -> str:
    """Dominio normalizado y con formato seguro; lanza 400 INVALID_DOMAIN si no lo es."""

    domain = normalize_email_domain(value)

    if not DOMAIN_PATTERN.fullmatch(domain):
        raise fail(400, "INVALID_DOMAIN", MSG_INVALID_DOMAIN)

    return domain


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class DomainRepository:
    """Toda consulta es parametrizada; los nombres de columna de UPDATE salen de una lista fija."""

    COLUMNS = ("dominio", "activo", "principal")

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
    def _s(name, value):
        return bigquery.ScalarQueryParameter(name, "STRING", value)

    def organization_is_active(self, organization_id: str) -> bool:
        rows = self._rows(
            f"SELECT organizacion_id FROM {self._t('organizaciones')} WHERE organizacion_id = @org AND activo = TRUE LIMIT 1", [self._s("org", organization_id)]
        )

        return bool(rows)

    def list_for_organization(self, organization_id: str) -> list[dict]:
        return self._rows(
            f"SELECT organizacion_dominio_id, organizacion_id, dominio, activo, principal FROM {self._t('organizacion_dominios')} "
            "WHERE organizacion_id = @org ORDER BY principal DESC, dominio",
            [self._s("org", organization_id)],
        )

    def get(self, domain_id: str) -> dict | None:
        rows = self._rows(
            f"SELECT organizacion_dominio_id, organizacion_id, dominio, activo, principal FROM {self._t('organizacion_dominios')} "
            "WHERE organizacion_dominio_id = @id LIMIT 1",
            [self._s("id", domain_id)],
        )

        return rows[0] if rows else None

    def find_by_domain(self, domain: str) -> list[dict]:
        return self._rows(
            f"SELECT organizacion_dominio_id, organizacion_id, dominio, activo, principal FROM {self._t('organizacion_dominios')} WHERE dominio = @domain",
            [self._s("domain", domain)],
        )

    def insert(self, domain_id: str, organization_id: str, domain: str, principal: bool, actor_id: str) -> None:
        self._dml(
            f"""
            INSERT INTO {self._t('organizacion_dominios')}
            (organizacion_dominio_id, organizacion_id, dominio, activo, principal, creado_por, fecha_creacion, fecha_actualizacion)
            VALUES (@id, @org, @domain, TRUE, @principal, @actor, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
            """,
            [self._s("id", domain_id), self._s("org", organization_id), self._s("domain", domain),
             bigquery.ScalarQueryParameter("principal", "BOOL", principal), self._s("actor", actor_id)],
        )

    def update(self, domain_id: str, **changes) -> int:
        sets, params = [], [self._s("id", domain_id)]

        for column, value in changes.items():
            if column not in self.COLUMNS:
                raise ValueError(column)

            sets.append(f"{column} = @{column}")
            params.append(self._s(column, value) if column == "dominio" else bigquery.ScalarQueryParameter(column, "BOOL", value))

        return self._dml(
            f"UPDATE {self._t('organizacion_dominios')} SET {', '.join(sets)}, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE organizacion_dominio_id = @id",
            params,
        )

    def clear_principal_except(self, organization_id: str, keep_id: str) -> int:
        return self._dml(
            f"UPDATE {self._t('organizacion_dominios')} SET principal = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP() "
            "WHERE organizacion_id = @org AND principal = TRUE AND organizacion_dominio_id != @keep",
            [self._s("org", organization_id), self._s("keep", keep_id)],
        )

    def is_active_domain(self, domain: str) -> bool:
        """Dominio activo de una organizacion ACTIVA (lo que vuelve elegible a un correo)."""

        rows = self._rows(
            f"""
            SELECT d.organizacion_dominio_id
            FROM {self._t('organizacion_dominios')} d
            JOIN {self._t('organizaciones')} o ON o.organizacion_id = d.organizacion_id AND o.activo = TRUE
            WHERE d.dominio = @domain AND d.activo = TRUE
            LIMIT 1
            """,
            [self._s("domain", domain)],
        )

        return bool(rows)


def _public(row: dict) -> dict:
    """Solo lo que el cliente necesita: nunca infraestructura de la organizacion."""

    return {"domain_id": row["organizacion_dominio_id"], "dominio": row["dominio"], "activo": row["activo"] is True, "principal": row["principal"] is True}


class EmailDomainService:
    def __init__(self, repository: DomainRepository | None = None):
        self.repo = repository or DomainRepository()

    # --- elegibilidad de un correo (login) ---------------------------------------------------------------------------
    def is_email_domain_allowed(self, email: str) -> bool:
        """El dominio del correo es elegible: esta en ALLOWED_EMAIL_DOMAINS O es un dominio activo de una organizacion activa. Comparacion EXACTA del dominio completo (nada de
        sufijos). Elegible no significa autorizado. Si la consulta falla, el error se propaga (el acceso no se concede)."""

        text = str(email)
        domain = normalize_email_domain(text.rpartition("@")[2]) if text.count("@") == 1 else ""

        if not domain:
            return False

        if domain in settings.allowed_email_domains_list:
            return True                                    # la lista global no consulta BigQuery

        if not DOMAIN_PATTERN.fullmatch(domain):
            return False

        return self.repo.is_active_domain(domain)

    # --- lectura -------------------------------------------------------------------------------------------------------
    def list_domains(self, actor: dict, organization_id: str) -> dict:
        """SUPER_ADMIN ve todos (activos e inactivos); el ADMIN de la organizacion ve solo los activos. La autorizacion de la ruta ya comprobo el rol."""

        rows = self.repo.list_for_organization(organization_id)

        if actor.get("is_super_admin") is not True:
            rows = [row for row in rows if row["activo"] is True]

        return {"total": len(rows), "data": [_public(row) for row in rows], "can_manage": actor.get("is_super_admin") is True}

    # --- escritura (solo SUPER_ADMIN: la ruta lo exige y el servicio lo vuelve a comprobar) -------------------------------
    @staticmethod
    def _require_super(actor: dict) -> None:
        if actor.get("is_super_admin") is not True:
            raise fail(403, "DOMAIN_ADMIN_REQUIRED", "Solo un SUPER_ADMIN puede administrar los dominios.")

    def _organization(self, organization_id: str) -> None:
        if not self.repo.organization_is_active(organization_id):
            raise fail(404, "ORGANIZATION_NOT_FOUND", "La organización no existe o está inactiva.")

    def _assert_free(self, domain: str, organization_id: str, *, ignore_id: str | None = None) -> None:
        """Un dominio ACTIVO no puede pertenecer a otra organizacion."""

        for row in self.repo.find_by_domain(domain):
            if row["activo"] is True and row["organizacion_id"] != organization_id and row["organizacion_dominio_id"] != ignore_id:
                raise fail(409, "DOMAIN_ALREADY_ASSIGNED", "Ese dominio ya está asignado a otra organización.")

    def _audit(self, actor: dict, action: AuditAction, organization_id: str, domain_id: str, domain: str, **metadata) -> None:
        audit_service.event(actor, action, organization_id=organization_id, resource_type="organizacion_dominio", resource_id=domain_id, after=domain,
                            metadata=metadata or None)

    def create_domain(self, actor: dict, organization_id: str, domain, principal: bool = False) -> dict:
        self._require_super(actor)
        normalized = validate_email_domain(domain)
        self._organization(organization_id)
        self._assert_free(normalized, organization_id)

        existing = [row for row in self.repo.find_by_domain(normalized) if row["organizacion_id"] == organization_id]

        if any(row["activo"] is True for row in existing):
            raise fail(409, "DOMAIN_EXISTS", "Esa organización ya tiene ese dominio.")

        active = [row for row in self.repo.list_for_organization(organization_id) if row["activo"] is True]
        had_principal = any(row["principal"] is True for row in active)
        make_principal = bool(principal) or not had_principal                   # el primero (o el unico sin principal) queda como principal

        try:
            if existing:                                   # reactivar la fila dada de baja (nunca una segunda fila del mismo dominio)
                domain_id = existing[0]["organizacion_dominio_id"]
                self.repo.update(domain_id, activo=True, principal=False)
                action = AuditAction.ORG_DOMAIN_ENABLED
            else:
                domain_id = str(uuid.uuid4())
                self.repo.insert(domain_id, organization_id, normalized, False, actor["usuario_id"])
                action = AuditAction.ORG_DOMAIN_CREATED

            if make_principal:
                self._set_principal(organization_id, domain_id)
        finally:
            invalidate_user_access()

        self._audit(actor, action, organization_id, domain_id, normalized, principal=make_principal)

        if make_principal and had_principal:
            self._audit(actor, AuditAction.ORG_DOMAIN_PRIMARY_CHANGED, organization_id, domain_id, normalized, principal=True)

        return {"status": "ok", "domain_id": domain_id, "dominio": normalized, "principal": make_principal}

    def _set_principal(self, organization_id: str, domain_id: str) -> None:
        # Primero se quita el anterior, despues se marca el nuevo: un fallo a medias deja cero principales, nunca dos.
        self.repo.clear_principal_except(organization_id, domain_id)
        self.repo.update(domain_id, principal=True)

    def update_domain(self, actor: dict, organization_id: str, domain_id: str, data: dict) -> dict:
        self._require_super(actor)
        row = self._row_of(organization_id, domain_id)
        unknown = set(data) - {"dominio", "activo", "principal"}

        if unknown or not data:
            raise fail(400, "INVALID_CHANGES", "Indica qué cambiar: dominio, activo o principal.")

        new_domain = row["dominio"]
        new_active = row["activo"] is True
        changed_domain = changed_active = changed_principal = False

        if "dominio" in data:
            new_domain = validate_email_domain(data["dominio"])
            changed_domain = new_domain != row["dominio"]

        if "activo" in data:
            if not isinstance(data["activo"], bool):
                raise fail(400, "INVALID_CHANGES", "activo debe ser verdadero o falso.")

            new_active = data["activo"]
            changed_active = new_active != (row["activo"] is True)

        want_principal = None

        if "principal" in data:
            if not isinstance(data["principal"], bool):
                raise fail(400, "INVALID_CHANGES", "principal debe ser verdadero o falso.")

            want_principal = data["principal"]

        if want_principal is True and not new_active:
            raise fail(409, "DOMAIN_INACTIVE", "Un dominio inactivo no puede ser el principal.")

        if (changed_domain or (changed_active and new_active)) and new_active:
            self._assert_free(new_domain, organization_id, ignore_id=domain_id)

            if changed_domain and any(r["organizacion_dominio_id"] != domain_id and r["activo"] is True and r["organizacion_id"] == organization_id
                                      for r in self.repo.find_by_domain(new_domain)):
                raise fail(409, "DOMAIN_EXISTS", "Esa organización ya tiene ese dominio.")

        changes: dict = {}

        if changed_domain:
            changes["dominio"] = new_domain

        if changed_active:
            changes["activo"] = new_active

            if not new_active:
                changes["principal"] = False               # un dominio inactivo nunca es principal

        try:
            if changes:
                self.repo.update(domain_id, **changes)

            if want_principal is True and new_active and row["principal"] is not True:
                self._set_principal(organization_id, domain_id)
                changed_principal = True
            elif want_principal is False and row["principal"] is True and new_active:
                self.repo.update(domain_id, principal=False)
                changed_principal = True
        finally:
            invalidate_user_access()

        if changed_active:
            self._audit(actor, AuditAction.ORG_DOMAIN_ENABLED if new_active else AuditAction.ORG_DOMAIN_DISABLED, organization_id, domain_id, new_domain)

        if changed_domain:
            self._audit(actor, AuditAction.ORG_DOMAIN_UPDATED, organization_id, domain_id, new_domain, anterior=row["dominio"])

        if changed_principal:
            self._audit(actor, AuditAction.ORG_DOMAIN_PRIMARY_CHANGED, organization_id, domain_id, new_domain, principal=want_principal)

        return {"status": "ok", "domain_id": domain_id, "dominio": new_domain,
                "activo": new_active, "unchanged": not (changed_domain or changed_active or changed_principal)}

    def disable_domain(self, actor: dict, organization_id: str, domain_id: str) -> dict:
        """DELETE = baja logica: el dominio deja de ser elegible; usuarios, roles y catalogos no se tocan."""

        self._require_super(actor)
        row = self._row_of(organization_id, domain_id)

        if row["activo"] is not True:
            return {"status": "ok", "unchanged": True}

        try:
            self.repo.update(domain_id, activo=False, principal=False)
        finally:
            invalidate_user_access()

        self._audit(actor, AuditAction.ORG_DOMAIN_DISABLED, organization_id, domain_id, row["dominio"])

        return {"status": "ok", "unchanged": False}

    def _row_of(self, organization_id: str, domain_id: str) -> dict:
        row = self.repo.get(domain_id)

        # El dominio debe ser de la organizacion de la URL: un id de otra organizacion no se puede tocar por esta ruta.
        if row is None or row["organizacion_id"] != organization_id:
            raise fail(404, "DOMAIN_NOT_FOUND", "No se encontró ese dominio.")

        return row


email_domain_service = EmailDomainService()


def is_email_domain_allowed(email: str) -> bool:
    return email_domain_service.is_email_domain_allowed(email)

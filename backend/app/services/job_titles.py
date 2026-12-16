"""Catalogo GLOBAL de puestos (`catalog_manager.puestos`). Lo administran ADMIN y SUPER_ADMIN (rutas /access/job-titles). Baja logica, nunca DELETE.

Un puesto es solo una etiqueta del usuario: no concede ningun permiso. Mientras la tabla no exista (scripts/migrate_user_profile.py) la lista sale vacia.
"""

import uuid

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service

TABLE = "puestos"
MAX_TITLE_LENGTH = 80
MSG_UNAVAILABLE = "El catálogo de puestos todavía no está disponible."
MSG_DUPLICATE = "Ya existe un puesto con ese nombre."


class JobTitleRepository:
    @staticmethod
    def _t() -> str:
        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{TABLE}`"

    def _query(self, sql: str, params: dict) -> list[dict]:
        config = bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter(name, "BOOL" if isinstance(value, bool) else "STRING", value) for name, value in params.items()
        ])

        return [dict(row.items()) for row in bigquery_service.client.query(sql, job_config=config).result()]

    def list(self) -> list[dict]:
        return self._query(f"SELECT puesto_id, nombre, activo FROM {self._t()} ORDER BY LOWER(nombre)", {})

    def save(self, puesto_id: str, nombre: str, activo: bool, actor_id: str) -> None:
        """Alta o cambio, sin duplicar nombres (comparacion sin mayusculas) ni bajo concurrencia."""

        table = self._t()
        self._query(
            f"""
            BEGIN
              BEGIN TRANSACTION;
              DELETE FROM {table} WHERE FALSE;
              IF NOT EXISTS (SELECT 1 FROM {table} WHERE LOWER(nombre) = LOWER(@nombre) AND puesto_id != @puesto_id) THEN
                MERGE {table} AS destino
                USING (SELECT @puesto_id AS puesto_id) AS origen
                ON destino.puesto_id = origen.puesto_id
                WHEN MATCHED THEN UPDATE SET nombre = @nombre, activo = @activo, fecha_actualizacion = CURRENT_TIMESTAMP()
                WHEN NOT MATCHED THEN INSERT (puesto_id, nombre, activo, creado_por, fecha_creacion, fecha_actualizacion)
                  VALUES (@puesto_id, @nombre, @activo, @actor, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP());
              END IF;
              COMMIT TRANSACTION;
            EXCEPTION WHEN ERROR THEN
              ROLLBACK TRANSACTION;
              RAISE;
            END
            """,
            {"puesto_id": puesto_id, "nombre": nombre, "activo": activo, "actor": actor_id},
        )


class JobTitleService:
    def __init__(self, repository: JobTitleRepository | None = None):
        self.repo = repository or JobTitleRepository()

    def list(self) -> dict:
        try:
            rows = self.repo.list()
        except NotFound:
            return {"available": False, "data": []}

        return {"available": True, "data": [{"puesto_id": r["puesto_id"], "nombre": r["nombre"], "activo": r["activo"] is True} for r in rows]}

    def names(self) -> dict[str, str]:
        try:
            return {row["puesto_id"]: row["nombre"] for row in self.repo.list()}
        except Exception:
            return {}

    def name_of(self, puesto_id: str | None) -> str | None:
        return self.names().get(puesto_id) if puesto_id else None

    def require_active(self, puesto_id: str) -> str:
        if not any(row["puesto_id"] == puesto_id and row["activo"] for row in self.list()["data"]):
            raise HTTPException(status_code=400, detail={"code": "INVALID_JOB_TITLE", "message": "El puesto no existe o está inactivo."})

        return puesto_id

    def create(self, actor: dict, nombre: str) -> dict:
        return self._save(actor, str(uuid.uuid4()), nombre, True)

    def update(self, actor: dict, puesto_id: str, nombre: str, activo: bool) -> dict:
        if not any(row["puesto_id"] == puesto_id for row in self.list()["data"]):
            raise HTTPException(status_code=404, detail="El puesto ya no existe.")

        return self._save(actor, puesto_id, nombre, activo)

    def _save(self, actor: dict, puesto_id: str, nombre: str, activo: bool) -> dict:
        from app.services.audit_service import AuditAction, audit_service
        from app.services.user_profile import _clean

        text = _clean(nombre, "El puesto", MAX_TITLE_LENGTH)

        if text is None:
            raise HTTPException(status_code=400, detail="Escribe el nombre del puesto.")

        listed = self.list()

        if not listed["available"]:
            raise HTTPException(status_code=503, detail=MSG_UNAVAILABLE)

        if any(row["nombre"].casefold() == text.casefold() and row["puesto_id"] != puesto_id for row in listed["data"]):
            raise HTTPException(status_code=409, detail=MSG_DUPLICATE)

        self.repo.save(puesto_id, text, activo, actor["usuario_id"])
        audit_service.event(actor, AuditAction.JOB_TITLE_SAVED, resource_type="puesto", resource_id=puesto_id, metadata={"nombre": text, "activo": activo})

        return self.list()


job_title_service = JobTitleService()

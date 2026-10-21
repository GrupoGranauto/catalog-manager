import logging
import uuid

from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service

logger = logging.getLogger(__name__)


class AuditService:

    def log(
        self,
        usuario_id: str,
        accion: str,
        organizacion_id: str | None = None,
        catalogo_id: str | None = None,
        registro_id: str | None = None,
        campo: str | None = None,
        valor_anterior: object = None,
        valor_nuevo: object = None,
    ) -> None:
        try:
            query = f"""
            INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria`
            (auditoria_id, usuario_id, organizacion_id, catalogo_id, registro_id, accion, campo, valor_anterior, valor_nuevo, fecha_evento)
            VALUES
            (@auditoria_id, @usuario_id, @organizacion_id, @catalogo_id, @registro_id, @accion, @campo, @valor_anterior, @valor_nuevo, CURRENT_TIMESTAMP())
            """

            job_config = bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter(
                        "auditoria_id", "STRING", str(uuid.uuid4())
                    ),
                    bigquery.ScalarQueryParameter(
                        "usuario_id", "STRING", usuario_id
                    ),
                    bigquery.ScalarQueryParameter(
                        "organizacion_id", "STRING", organizacion_id
                    ),
                    bigquery.ScalarQueryParameter(
                        "catalogo_id", "STRING", catalogo_id
                    ),
                    bigquery.ScalarQueryParameter(
                        "registro_id", "STRING", registro_id
                    ),
                    bigquery.ScalarQueryParameter(
                        "accion", "STRING", accion
                    ),
                    bigquery.ScalarQueryParameter(
                        "campo", "STRING", campo
                    ),
                    bigquery.ScalarQueryParameter(
                        "valor_anterior",
                        "STRING",
                        str(valor_anterior) if valor_anterior is not None else None,
                    ),
                    bigquery.ScalarQueryParameter(
                        "valor_nuevo",
                        "STRING",
                        str(valor_nuevo) if valor_nuevo is not None else None,
                    ),
                ]
            )

            bigquery_service.client.query(
                query, job_config=job_config
            ).result()

        except Exception:
            # La auditoria nunca debe romper la accion real del usuario; el detalle va al log.
            logger.exception("No se pudo registrar el evento de auditoria (accion=%s)", accion)

    def list_events(
        self,
        organization_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        where_clause = ""
        query_parameters = [
            bigquery.ScalarQueryParameter("limit", "INT64", limit),
        ]

        if organization_id:
            where_clause = "WHERE a.organizacion_id = @organizacion_id"
            query_parameters.append(
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organization_id
                )
            )

        query = f"""
        SELECT
            a.auditoria_id,
            a.usuario_id,
            u.email AS usuario_email,
            a.organizacion_id,
            a.catalogo_id,
            c.nombre AS catalogo_nombre,
            a.registro_id,
            a.accion,
            a.campo,
            a.valor_anterior,
            a.valor_nuevo,
            a.fecha_evento
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria` a
        LEFT JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios` u
          ON u.usuario_id = a.usuario_id
        LEFT JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos` c
          ON c.catalogo_id = a.catalogo_id
        {where_clause}
        ORDER BY a.fecha_evento DESC
        LIMIT @limit
        """

        job_config = bigquery.QueryJobConfig(query_parameters=query_parameters)

        rows = bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        return [dict(row.items()) for row in rows]


audit_service = AuditService()

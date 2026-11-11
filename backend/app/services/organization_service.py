import re
import uuid

from fastapi import HTTPException
from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.services.catalog_dataset_service import catalog_dataset_service
from app.utils.cache import invalidates_metadata
from app.utils.org_colors import COLOR_FIELDS


def validate_codigo(value: str) -> str:
    value = (value or "").strip().upper()

    if not re.fullmatch(r"[A-Z0-9_-]+", value):
        raise HTTPException(
            status_code=400,
            detail=f"Codigo no valido: {value}",
        )

    return value


class OrganizationService:

    def _check_duplicates(
        self,
        nombre: str,
        codigo: str,
        exclude_organization_id: str | None = None,
    ) -> None:
        query = f"""
        SELECT organizacion_id, nombre, codigo
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
        WHERE activo = TRUE
          AND (LOWER(nombre) = LOWER(@nombre) OR UPPER(codigo) = UPPER(@codigo))
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
                bigquery.ScalarQueryParameter("codigo", "STRING", codigo),
            ]
        )

        rows = bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        for row in rows:
            if row["organizacion_id"] == exclude_organization_id:
                continue

            if row["nombre"].lower() == nombre.lower():
                raise HTTPException(
                    status_code=409,
                    detail=f"Ya existe una organizacion con el nombre '{nombre}'",
                )

            if row["codigo"].upper() == codigo.upper():
                raise HTTPException(
                    status_code=409,
                    detail=f"Ya existe una organizacion con el codigo '{codigo}'",
                )

    @invalidates_metadata
    def create_organization(
        self,
        nombre: str,
        codigo: str,
        proyecto_bigquery: str,
        dataset_catalogos: str,
        ruta_ftp_base: str | None,
        url_publica_base: str | None,
        colors: dict[str, str | None] | None = None,
    ) -> dict:
        codigo = validate_codigo(codigo)

        self._check_duplicates(nombre, codigo)

        # D13 (estricto al escribir): la pareja proyecto/dataset se valida ANTES de insertar; un rechazo no deja ninguna fila.
        proyecto_bigquery, dataset_catalogos = catalog_dataset_service.validate_organization_write(None, proyecto_bigquery, dataset_catalogos)

        organizacion_id = str(uuid.uuid4())

        # Colores del icono: NULL = predeterminados. Los nombres de columna son constantes del servidor; el valor va parametrizado.
        colors = colors or {}

        query = f"""
        INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
        (organizacion_id, nombre, codigo, proyecto_bigquery, dataset_catalogos,
         activo, fecha_creacion, fecha_actualizacion, ruta_ftp_base, url_publica_base,
         color_icono_fondo, color_icono_texto)
        VALUES
        (@organizacion_id, @nombre, @codigo, @proyecto_bigquery, @dataset_catalogos,
         TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP(), @ruta_ftp_base, @url_publica_base,
         @color_icono_fondo, @color_icono_texto)
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organizacion_id
                ),
                bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
                bigquery.ScalarQueryParameter("codigo", "STRING", codigo),
                bigquery.ScalarQueryParameter(
                    "proyecto_bigquery", "STRING", proyecto_bigquery
                ),
                bigquery.ScalarQueryParameter(
                    "dataset_catalogos", "STRING", dataset_catalogos
                ),
                bigquery.ScalarQueryParameter(
                    "ruta_ftp_base", "STRING", ruta_ftp_base
                ),
                bigquery.ScalarQueryParameter(
                    "url_publica_base", "STRING", url_publica_base
                ),
                bigquery.ScalarQueryParameter(
                    "color_icono_fondo", "STRING", colors.get("color_icono_fondo")
                ),
                bigquery.ScalarQueryParameter(
                    "color_icono_texto", "STRING", colors.get("color_icono_texto")
                ),
            ]
        )

        bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        return {
            "status": "ok",
            "message": "Organizacion creada correctamente",
            "organizacion_id": organizacion_id,
        }

    @invalidates_metadata
    def update_organization(
        self,
        organizacion_id: str,
        nombre: str,
        codigo: str,
        proyecto_bigquery: str,
        dataset_catalogos: str,
        ruta_ftp_base: str | None,
        url_publica_base: str | None,
        colors: dict[str, str | None] | None = None,
    ) -> dict:
        codigo = validate_codigo(codigo)

        self._check_duplicates(
            nombre, codigo, exclude_organization_id=organizacion_id
        )

        # D13: se valida la pareja FINAL (un valor ausente conserva el actual). Una pareja sin cambios no se revalida: una organizacion historica sigue editable.
        proyecto_bigquery, dataset_catalogos = catalog_dataset_service.validate_organization_write(organizacion_id, proyecto_bigquery, dataset_catalogos)

        # Solo se actualizan los colores que llegaron (clave ausente = no tocar; None = volver al predeterminado). Las columnas salen de COLOR_FIELDS (constantes), nunca del cliente.
        colors = colors or {}
        color_sets = "".join(f",\n            {field} = @{field}" for field in COLOR_FIELDS if field in colors)

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
        SET
            nombre = @nombre,
            codigo = @codigo,
            proyecto_bigquery = @proyecto_bigquery,
            dataset_catalogos = @dataset_catalogos,
            ruta_ftp_base = @ruta_ftp_base,
            url_publica_base = @url_publica_base{color_sets},
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE organizacion_id = @organizacion_id
          AND activo = TRUE
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organizacion_id
                ),
                bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
                bigquery.ScalarQueryParameter("codigo", "STRING", codigo),
                bigquery.ScalarQueryParameter(
                    "proyecto_bigquery", "STRING", proyecto_bigquery
                ),
                bigquery.ScalarQueryParameter(
                    "dataset_catalogos", "STRING", dataset_catalogos
                ),
                bigquery.ScalarQueryParameter(
                    "ruta_ftp_base", "STRING", ruta_ftp_base
                ),
                bigquery.ScalarQueryParameter(
                    "url_publica_base", "STRING", url_publica_base
                ),
                *[
                    bigquery.ScalarQueryParameter(field, "STRING", colors[field])
                    for field in COLOR_FIELDS
                    if field in colors
                ],
            ]
        )

        job = bigquery_service.client.query(
            query, job_config=job_config
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Organizacion no encontrada",
            )

        return {
            "status": "ok",
            "message": "Organizacion actualizada correctamente",
            "organizacion_id": organizacion_id,
        }


organization_service = OrganizationService()

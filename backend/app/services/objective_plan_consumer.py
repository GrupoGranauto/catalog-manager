"""CAT-OBJETIVOS (CL-F5): lo publicado por los planes es un consumidor de sus catalogos origen; mientras exista, no se retira su llave ni se elimina el catalogo.

Se registra solo con OBJECTIVE_PLANS_ENABLED: apagado, no se consulta ninguna tabla de planes. El conteo va como SQL dentro de la transaccion de retiro. La publicacion toma los mismos
controles de referencias (`objective_plan_repository._source_guard`), asi que no puede confirmar a la vez que el retiro.
"""

from google.cloud import bigquery

from app.config import settings
from app.environments import PLAN_COUNTED_LEDGERS, PROFILES, Environment
from app.services import objective_plan_schema as schema
from app.services import reference_dimensions
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_METADATA, build_job_config

NAME = "planes_de_objetivos"


def count_sql(control: str, ledger: tuple[str, str]) -> str:
    """Conteo escalar sin leer los proyectos de cada organizacion: cada publicacion anota sus catalogos en el evento (misma transaccion), mas la bitacora anterior a eso."""

    project, dataset = ledger

    return (f"(SELECT COUNT(*) FROM (SELECT 1 FROM `{ledger[0]}.{control}.{schema.METADATA_PREFIX}_events` WHERE @catalogo_id IN UNNEST(JSON_VALUE_ARRAY(detalle, '$.catalogos')) "
            f"UNION ALL SELECT 1 FROM `{project}.{dataset}.{schema.LEDGER}` WHERE JSON_VALUE(instantanea_1, '$.catalogo_id') = @catalogo_id "
            "OR JSON_VALUE(instantanea_2, '$.catalogo_id') = @catalogo_id))")


def register() -> bool:
    environment = Environment.parse(settings.environment)

    if not settings.objective_plans_enabled or environment is Environment.TEST:
        return False

    (control,) = PROFILES[environment].control_datasets
    sql = count_sql(control, PLAN_COUNTED_LEDGERS[environment])

    def counter(catalog_id: str) -> int:
        job = bigquery_service.client.query(f"SELECT {sql} AS n", job_config=build_job_config(
            OP_METADATA, query_parameters=[bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)]))

        return int(next(iter(job.result()))["n"])

    reference_dimensions.register_consumer(NAME, counter, sql)

    return True

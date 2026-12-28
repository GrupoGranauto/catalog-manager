from google.cloud import bigquery

from app.config import settings
from app.environments import check_dataset_ref, check_sql, check_table_ref
from app.services.bq_policy import GovernedClient
from app.services.gcp_credentials import BIGQUERY_SCOPES, CredentialsError, load_credentials
from app.utils.ops_events import report_startup_rejected


class BigQueryService:

    def __init__(self):
        # Credenciales: en produccion (Railway) la llave de la cuenta de servicio exclusiva, en memoria; sin ella el arranque se rechaza
        # (sin respaldo a ADC). Fuera de produccion credentials es None y el cliente usa ADC del desarrollador, como antes.
        try:
            credentials = load_credentials(BIGQUERY_SCOPES)
        except CredentialsError as error:
            report_startup_rejected(error)
            raise

        # A-09: el cliente real va envuelto: cada consulta sale con maximum_bytes_billed y
        # etiquetas (ver bq_policy.GovernedClient). El proyecto de jobs sigue siendo settings.google_cloud_project.
        self.client = GovernedClient(
            bigquery.Client(project=settings.google_cloud_project, credentials=credentials),
            metadata_dataset=settings.catalog_manager_dataset,
            sql_guard=lambda sql, source=None: check_sql(settings, sql, source),
            ref_guard=lambda ref: check_table_ref(settings, ref),
            dataset_guard=lambda ref: check_dataset_ref(settings, *ref.split(".", 1)) if "." in ref else check_dataset_ref(settings, "", ref),
            base_labels={"application": "catalog-manager", "environment": str(getattr(settings.environment, "value", settings.environment))},
            single_round_trip_reads=settings.bq_single_round_trip_reads,
            jobs_project=settings.google_cloud_project,
        )

    def execute_query(self, query: str):
        query_job = self.client.query(query)
        return query_job.result()

    def query_to_list(self, query: str):
        rows = self.execute_query(query)

        return [
            dict(row.items())
            for row in rows
        ]


bigquery_service = BigQueryService()

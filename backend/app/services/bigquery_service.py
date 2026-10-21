from google.cloud import bigquery

from app.config import settings
from app.services.bq_policy import GovernedClient


class BigQueryService:

    def __init__(self):
        # A-09: el cliente real va envuelto: cada consulta sale con maximum_bytes_billed y
        # etiquetas (ver bq_policy.GovernedClient).
        self.client = GovernedClient(
            bigquery.Client(project=settings.google_cloud_project),
            metadata_dataset=settings.catalog_manager_dataset,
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

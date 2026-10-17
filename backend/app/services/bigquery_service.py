from google.cloud import bigquery

from app.config import settings


class BigQueryService:

    def __init__(self):
        self.client = bigquery.Client(
            project=settings.google_cloud_project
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
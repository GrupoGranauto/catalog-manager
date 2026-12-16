"""Servidor local de QA para el importador: ejecuta las rutas y el servicio REALES de importacion con permisos, metadata y BigQuery sustituidos en memoria. Datos sinteticos; sin red externa.

    python scripts/qa-harness/import_server.py 8766 http://127.0.0.1:8765

El backend simulado (`mock_backend.mjs`) le reenvia las rutas de importacion cuando se arranca con QA_IMPORT_BACKEND=http://127.0.0.1:8766. Los campos salen de su `/schema`."""

import json
import os
import sys
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")
os.environ.setdefault("CATALOG_MANAGER_DATASET", "catalog_manager_dev")          # nunca se conecta: el cliente de BigQuery es un doble

PORT = int(sys.argv[1])
MOCK = sys.argv[2]

with mock.patch("google.cloud.bigquery.Client"):
    import uvicorn
    from fastapi import FastAPI

    from app.routes import catalogs as routes
    from app.services import catalog_import_service as service
    from app.services.catalog_service import catalog_service


class Job:
    num_dml_affected_rows = 0

    def result(self):
        return []


class Client:
    def get_table(self, ref, *args, **kwargs):
        from google.api_core.exceptions import NotFound

        raise NotFound(ref)

    def query(self, sql, job_config=None):
        print("QA-BQ", " ".join(sql.split())[:90], flush=True)

        return Job()


def schema(catalog_id):
    request = urllib.request.Request(f"{MOCK}/catalogs/{catalog_id}/schema", headers={"Authorization": "Bearer qa-admin"})

    with urllib.request.urlopen(request) as response:
        return json.load(response)


def catalog(catalog_id):
    return {**schema(catalog_id)["catalog"], "proyecto_bigquery": "qa", "dataset_bigquery": "qa", "tabla_bigquery": "t"}


created = {"fields": []}


def create_field(**data):
    created["fields"].append(data)


def fields(catalog_id):
    return [] if catalog_id == "nuevo" else schema(catalog_id)["fields"]


patches = [
    mock.patch.object(routes, "authorize_organization", lambda *a, **k: None),
    mock.patch.object(routes, "authorize_catalog", lambda *a, **k: mock.Mock(organization_id="qa", catalog=None)),
    mock.patch.object(routes.audit_service, "event", lambda *a, **k: True),
    mock.patch.object(catalog_service, "get_catalog", lambda cid: {"catalogo_id": "nuevo", "proyecto_bigquery": "qa", "dataset_bigquery": "qa", "tabla_bigquery": "t"} if cid == "nuevo" else catalog(cid)),
    mock.patch.object(catalog_service, "get_catalog_fields", fields),
    mock.patch.object(catalog_service, "table_exists", lambda cid: True),
    mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),
    mock.patch.object(catalog_service, "create_catalog", lambda **data: {"catalogo_id": "nuevo"}),
    mock.patch.object(catalog_service, "create_catalog_field", create_field),
    mock.patch.object(catalog_service, "create_physical_table", lambda cid: {"status": "ok"}),
    mock.patch.object(service.reference_guard, "involved_plan", lambda *a, **k: None),
    mock.patch.object(service.reference_read, "reference_names", lambda *a, **k: frozenset()),
    mock.patch.object(service.required_observation, "observe_rows", lambda *a, **k: None),
    mock.patch.object(service.bigquery_service, "client", Client()),
]

for patcher in patches:
    patcher.start()

app = FastAPI()
app.include_router(routes.router)
app.dependency_overrides[routes.get_current_user] = lambda: {"usuario_id": "qa-admin"}

uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")

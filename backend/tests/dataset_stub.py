"""Doble de la seleccion de dataset para las pruebas ANTERIORES a F-B, que fabrican organizaciones con proyecto/dataset arbitrarios ("p"/"d") y dobles de BigQuery sin `get_dataset` ni allowlist.

Replica el comportamiento previo (el destino es la configuracion de la organizacion). La validacion REAL (allowlist, barrera, existencia) se prueba en test_catalog_dataset_selection.py.
"""

from unittest import mock

from app.services.catalog_dataset_service import catalog_dataset_service


def legacy_dataset_resolution(testcase) -> None:
    patcher = mock.patch.object(
        catalog_dataset_service, "resolve", lambda organization, organization_id, requested=None: (organization["proyecto_bigquery"], organization["dataset_catalogos"]),
    )
    patcher.start()
    testcase.addCleanup(patcher.stop)


def legacy_organization_validation(testcase) -> None:
    """Las pruebas ANTERIORES a D13 escriben organizaciones con "p"/"d": la validacion estricta (formato, barrera, existencia) se prueba en test_organization_dataset_config.py."""

    patcher = mock.patch.object(catalog_dataset_service, "validate_organization_write", lambda organization_id, project, dataset: (project, dataset))
    patcher.start()
    testcase.addCleanup(patcher.stop)

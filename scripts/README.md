# Scripts de operación (OPS-01)

Índice y contrato común de los scripts que ya existen. No describe infraestructura ni valores de entorno: este repositorio es público.

## Contrato

Para todo script que escribe:

1. **Dry-run por omisión**; escribir exige `--apply`.
2. **Entorno explícito** (`scripts/_environment.py`, A-21): sin declararlo no se escribe.
3. **Identidad comprobada** antes de la primera escritura.
4. **Salida** 0 solo si todo lo pedido quedó hecho; cualquier omisión o duda se informa.
5. **Evidencia** de cada corrida real en un archivo fuera de Git, sin secretos ni datos personales.
6. **Prueba** en `backend/tests` sin red antes de usarse en un entorno real.

Ejecutar cualquier script contra un entorno real requiere autorización del Owner. Este índice no la concede.

## Uso recurrente

| Script | Para qué | Escribe | Contrato pendiente |
| --- | --- | --- | --- |
| `_environment.py` | Selección obligatoria de entorno (librería) | no | — |
| `ci_secret_scan.py` | Secretos en archivos versionados (CI) | no | — |
| `check_workflows.py` | Reglas de los workflows (CI) | no | — |
| `backup_catalog_manager.py` | Snapshots, verificación y restauración | sí | — |
| `grant_bigquery_access.py` | Acceso de la cuenta de servicio por dataset | sí | — |
| `quarterly_iam_review.py` | Revisión IAM trimestral | no (solo lectura) | — |
| `check_ftps_tls.py` | TLS del FTPS, sin credenciales | no | — |
| `purge_expired_photos.py` | Atajo de `app.maintenance.purge_photos` | sí | — |
| `activate_reference_protection.py` | Modo protegido de un catálogo (CAT-LOOKUP) | sí | Sin uso: función apagada |
| `label_managed_tables.py` | Etiquetar tablas propias | sí | — |
| `load_read_probe.py` | Sondeo de carga de solo lectura (local o DEV) | no (solo lectura) | — |
| `qa-harness/` | QA local con datos sintéticos, sin red | no | — |

## Migraciones (una vez por entorno)

`migrate_audit_schema`, `migrate_calculated_fields_schema`, `migrate_catalog_access_schema`, `migrate_catalog_dataset_allowlist`, `migrate_catalog_delete_state`,
`migrate_catalog_identity_control`, `migrate_catalog_type`, `migrate_catalog_vigencia`, `migrate_dashboard_schema`, `migrate_field_structure_control`,
`migrate_image_cleanup_table`, `migrate_image_operations_table`, `migrate_reference_key_schema`, `migrate_saved_filters`, `migrate_user_profile`.

Un script de migración se archiva solo cuando exista constancia de que se aplicó en cada entorno. Que la función esté en uso no es constancia.

## Preparados y no aplicados, o heredados

`configure_audit_archive` (A-32, parcial), `configure_budget_alerts` (A-25, sin aplicar), `configure_monitoring_alerts` (A-24, parcial), `configure_private_image_bucket`
(A-34, cancelada) y `deploy_cloud_run` (A-26, nunca ejecutado). Retirar los dos últimos requiere decisión del Owner.

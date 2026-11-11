# Dataset configurable por catálogo

> **Estado: Paso F-A (metadata/allowlist, migración, política pura y endurecimiento de la barrera) IMPLEMENTADO. F-B (backend de opciones y selección), F-C (frontend) y F-D (DEV/E2E, IAM) siguen PENDIENTES.**
> Tarea de Notion: «Dataset configurable por catálogo» (Estado: En curso).

## 1. Arquitectura y principio de seguridad

El usuario **nunca** envía libremente `proyecto.dataset`. El backend es la autoridad: el proyecto es siempre el de la organización y el dataset solo puede ser uno de la **allowlist híbrida** (D7):

1. **Metadata por organización**: tabla `organization_catalog_datasets` (qué datasets puede usar cada organización).
2. **Barrera explícita por entorno** (`app/environments.py`): lista de pares `(proyecto, dataset)` admitidos como destino + lista de datasets que **nunca** son destino.

Un nombre de dataset **no** es un control de seguridad: `raw_*`, `int_*`, `bi_*` no autorizan nada. Solo cuenta lo que está listado de forma explícita.

## 2. Metadata vs. destino

| Concepto | Qué es | Dónde se decide |
|---|---|---|
| Acceso técnico interno | El servicio lee/escribe sus propios metadatos (`catalog_manager`, `catalog_manager_dev`). | `environments._allowed_pair` (sin cambios) |
| Destino válido de catálogo | Dataset donde se crean tablas de catálogo. | `environments.is_catalog_destination` / `catalog_barrier` |

El dataset de metadatos es accesible para el servicio pero **no es destino**: no hay una sola función booleana que permita ambos usos.

### Datasets prohibidos como destino (lista explícita real)

`FORBIDDEN_CATALOG_DATASETS = {catalog_manager, catalog_manager_dev, catalog_manager_backups}` (metadatos PROD, metadatos DEV, respaldos de `scripts/backup_catalog_manager.py`). La comparación ignora mayúsculas. Cualquier dataset interno nuevo (auditoría, infraestructura) debe añadirse **ahí**, a mano. Ojo con la ambigüedad de nombres: `catalog_manager*` (metadatos) ≠ `raw_catalogos*` (destino de catálogos).

Destinos admitidos hoy: PROD `raw_catalogos` en los 7 proyectos de `PROD_CATALOG_DESTINATIONS`; DEV `base-maestra-gn.raw_catalogos_dev`. Una prueba verifica que los destinos de cada perfil no intersecten la lista prohibida.

## 3. Tabla `organization_catalog_datasets`

| Columna | Tipo |
|---|---|
| `organizacion_id` | STRING NOT NULL |
| `proyecto_bigquery` | STRING NOT NULL |
| `dataset_bigquery` | STRING NOT NULL |
| `es_default` | BOOL NOT NULL |
| `activo` | BOOL NOT NULL |
| `created_at`, `updated_at` | TIMESTAMP NOT NULL |

Sin `id`: la clave lógica compuesta `(organizacion_id, proyecto_bigquery, dataset_bigquery)` basta. BigQuery no tiene restricciones, así que los invariantes los hacen cumplir `catalog_dataset_policy.allowlist_problems`, la migración y las pruebas: varios datasets activos por organización; **como máximo un default y debe estar activo**; el proyecto es el de la organización; no vacío; sin duplicados; ningún dataset prohibido ni fuera del entorno.

## 4. Política pura (`backend/app/services/catalog_dataset_policy.py`)

Solo biblioteca estándar (sin BigQuery, FastAPI, red ni credenciales; una prueba lo verifica). Recibe la barrera como datos (`Barrier`).

- `evaluate_catalog_dataset(org, proyecto_org, allowlist, dataset|None, barrier)` → `DatasetDecision(allowed, project, dataset, reason, is_default)`. `None` = usar el default. Orden: formato → proyecto de la organización → allowlist organizacional → activo → prohibido → barrera del entorno. **No** consulta BigQuery.
- `evaluate_organization_config(proyecto, dataset, barrier)`: validación **estricta para escribir** `proyecto_bigquery`/`dataset_catalogos` de una organización (D13). Helper listo; **no está cableado** (F-B).
- `allowlist_problems`, `plan_backfill`: usados por la migración.
- Formato: dataset `[A-Za-z0-9_]{1,1024}` (reglas reales de BigQuery; sin guion); proyecto GCP 6–30 caracteres, minúsculas, dígitos y guion.
- Motivos: `invalid_format`, `no_default`, `not_in_organization_allowlist`, `inactive`, `forbidden_dataset`, `not_in_environment`. F-B los traducirá a `CATALOG_DATASET_INVALID` / `_NOT_ALLOWED` / `_NOT_FOUND` (400) y `_IMMUTABLE` (409) (D15).

## 5. Endurecimiento del cliente

`GovernedClient` (`bq_policy.py`):
- `get_dataset` ahora pasa por `dataset_guard` (`environments.check_dataset_ref`) **antes** de salir; sin guardia o sin referencia `proyecto.dataset` → `PermissionError` (falla cerrada).
- `list_datasets` queda **bloqueado** (las opciones saldrán de la allowlist, no de BigQuery; F-B).
- `install_test_guards` también bloquea `Client.list_datasets`.
Ningún uso interno existente cambia (no había llamadas a `get_dataset`/`list_datasets` en `app/`).

Orden de validación para quien cablee (D11): formato → organización → allowlist → barrera → **solo entonces** `get_dataset`, fallando cerrado. Nunca se consulta primero un dataset arbitrario.

## 6. Migración `scripts/migrate_catalog_dataset_allowlist.py`

`--environment development|production` obligatorio; dry-run por defecto; `--apply` escribe; producción exige `--allow-production` (incluso para el dry-run). Solo `bdccenter@grupogranauto.mx`. Idempotente (`CREATE TABLE IF NOT EXISTS` + INSERT parametrizado con `WHERE NOT EXISTS`).

Backfill: cada organización conserva `(proyecto_bigquery, dataset_catalogos)` como opción activa y default. **No** toca `catalogos.proyecto_bigquery/dataset_bigquery` ni `organizaciones`. Las anomalías (vacío, formato inválido, dataset prohibido, fuera del entorno) se **reportan** y esa organización no se migra. Una allowlist existente inconsistente (p. ej. duplicados) aborta `--apply` sin escribir. El dry-run muestra organizaciones inspeccionadas, filas a insertar, existentes, anomalías, rechazados y lo NO ejecutado; no imprime secretos.

### Orden de migraciones productivas (NO ejecutadas)

1. `scripts/migrate_field_structure_control.py`
2. `scripts/migrate_catalog_type.py`
3. `scripts/migrate_catalog_dataset_allowlist.py`
4. deploy

## 7. Decisiones aprobadas (D7–D16)

D7 allowlist híbrida · D8 dataset **inmutable** tras crear el catálogo · D9 import-file puede elegir dataset con la misma validación · D10 un solo dataset → el frontend lo mostrará fijo/deshabilitado · D11 orden de validación (arriba) · D12 `MANAGE_CATALOG` crea, `IMPORT_FILE` importa, `SUPER_ADMIN` administra la allowlist, sin roles nuevos · D13 estricto al escribir, compatible al leer · D14 allowlist administrada por migración/script/SQL auditado, sin UI · D15 errores `detail={code,message}` · D16 extender `scripts/grant_bigquery_access.py` sin conceder IAM; la concesión real requiere Owner y autorización aparte.

## 8. Compatibilidad

Los catálogos existentes conservan su destino persistido; nada cambia para ellos. `create_catalog`, `import-file` y las rutas de organizaciones **no** están modificados en F-A.

## 9. IAM futuro

Un nuevo dataset destino requiere permisos del servicio sobre él. F-D extenderá `grant_bigquery_access.py` para **informar** lo que falta; no concede IAM ni usa `bdccenter` para elevar permisos.

## 10. Pasos

| Paso | Contenido | Estado |
|---|---|---|
| F-A | Metadata, migración, política pura, barrera, cliente | **Implementado** |
| F-B | Backend: endpoint de opciones, `create_catalog`, `import-file`, existencia real (`get_dataset`), auditoría, validación estricta de organizaciones | Pendiente |
| F-C | Frontend: selector de dataset | Pendiente |
| F-D | DEV/E2E, extensión del script IAM | Pendiente |

## 11. Validación en DEV (F-A)

Con `bdccenter` en `base-maestra-gn` / `catalog_manager_dev`: dry-run (tabla inexistente, 1 fila a insertar), primera ejecución (tabla creada, 1 fila, default activo), segunda ejecución sin cambios; con organizaciones sintéticas: dataset prohibido y dataset vacío reportados como anomalía y no insertados, organización válida insertada; fila duplicada sintética → `--apply` abortado sin escribir; sintéticos eliminados. La fila de la organización real de DEV (`dev-org-demo`) queda en la allowlist.

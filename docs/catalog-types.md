# Tipo de catálogo: normal y objetivos

> **Estado: Paso A IMPLEMENTADO (solo backend, script y documentación). Los Pasos B/C/D/E siguen PENDIENTES.**
> Tarea de Notion: *Soporte para catálogos normales y de objetivos*. Decisiones D1–D6 aprobadas el 2026-11-11.

## 1. Qué existe en el Paso A (implementado)

| Pieza | Detalle |
|---|---|
| Metadata | `catalogos.tipo_catalogo` (`STRING`, nullable). Valores: **`normal`** y **`objetivos`** (minúsculas). No hay más tipos. |
| Compatibilidad | Todo catálogo **sin valor** (`NULL`, o metadata anterior a la migración) es **`normal`**. Las lecturas (`get_catalog`, `get_catalogs`) usan `COALESCE(tipo_catalogo, 'normal')`; `get_catalog_any_status` (`SELECT *`) aplica el mismo valor por omisión en Python (`catalog_type.effective_catalog_type`). |
| Creación | `POST /catalogs` acepta `tipo_catalogo` (opcional; ausente = `normal`, así los clientes actuales no cambian). Se valida **antes** de consultar la organización, crear la carpeta FTPS o insertar nada. La respuesta incluye `tipo_catalogo` y la auditoría `CREATE_CATALOG` lo registra en `metadata`. |
| Validación | Solo `normal` / `objetivos` (se normaliza mayúsculas y espacios; un valor que no es texto o es desconocido se rechaza, nunca se corrige). |
| Visibilidad | `tipo_catalogo` es metadata **funcional** (`visibility.CATALOG_FUNCTIONAL`): la reciben VIEWER, EDITOR, ADMIN y SUPER_ADMIN. No es infraestructura. |
| Código | `backend/app/services/catalog_type.py` (módulo puro), `catalog_service.create_catalog`, `routes/catalogs.py`, `visibility.py`. |
| Migración | `scripts/migrate_catalog_type.py` (ver §4). |
| Pruebas | `backend/tests/test_catalog_type.py` y `test_catalog_type_migration.py`. |

### Errores estables (`detail = {"code", "message"}`)

| Código | HTTP | Cuándo |
|---|---|---|
| `CATALOG_TYPE_INVALID` | 400 | `tipo_catalogo` no es `normal` ni `objetivos` (o no es texto). No se escribe nada. |
| `OBJECTIVE_IMAGES_NOT_ALLOWED` | 400 | `tipo_catalogo = objetivos` con `permite_imagenes` verdadero. Se rechaza **antes** de crear metadata, carpeta FTPS o campos: sin estado parcial. |
| `CATALOG_TYPE_IMPORT_NOT_SUPPORTED` | 400 | `POST /catalogs/import-file` recibió `tipo_catalogo = objetivos`. |

## 2. Reglas de esta versión

- **`tipo_catalogo` is immutable after catalog creation in v1.** Se elige al crear el catálogo. No existe endpoint, parámetro del `PUT` de campos ni script de la aplicación que lo cambie (hay pruebas que lo vigilan). No se implementa Normal → Objetivos ni Objetivos → Normal.
- **Catálogo de objetivos inicialmente vacío (D3).** Al crear uno se insertan la fila del catálogo y su fila de `catalog_field_structure_control`; **no** se crean campos (ni STRING/DATE/NUMERIC automáticos, ni de imagen) ni tabla física. `nombre_campo` no se puede renombrar después, así que no se inventan nombres estructurales: la persona configura sus campos. Puede existir incompleto mientras se configura.
- **Imágenes (D4).** Los catálogos de objetivos no permiten imágenes (rechazo en backend). No se tocó el FTPS.
- **Dataset (D5).** Sin cambios: `organización.dataset_catalogos` → `catalogo.dataset_bigquery`. La selección por catálogo y su allowlist son un bloque separado (no se modificó `environments.py`).
- **Importación desde archivo (D6).** Solo catálogo `normal`. `POST /catalogs/import-file` acepta un `tipo_catalogo` opcional **solo** para rechazar explícitamente `objetivos` (no se ignora en silencio); `catalog_import_service.import_from_file` fija `tipo_catalogo = normal` de forma explícita al llamar a `create_catalog`. El proceso de importación no cambió.

## 3. Lo que NO existe todavía (no asumir que está implementado)

Pertenece a los Pasos B/C/D/E y **no** está en el código:

- Requisitos mínimos de un catálogo de objetivos: **≥ 1 STRING, ≥ 1 DATE, ≥ 1 NUMERIC** activos (`NUMERIC` es el tipo numérico requerido; no se usa `FLOAT64` y `INT64` no lo sustituye).
- `objective_integrity.py` y su cableado: bloqueo de eliminar o cambiar el tipo del último campo requerido, y bloqueo de crear/actualizar la tabla física mientras falte algún requisito (errores previstos: `OBJECTIVE_REQUIRED_FIELD`, `OBJECTIVE_REQUIREMENTS_UNMET`).
- Transacción con la fila de `catalog_field_structure_control` para `DELETE` y cambio de tipo en objetivos.
- Interfaz: selector Normal | Objetivos, indicador de campos mínimos y protección visual.
- Etiqueta `catalog_type` en las tablas de BigQuery.

Mientras tanto, **un catálogo de objetivos se comporta como uno normal** en campos, tabla y registros.

## 4. Migración (`scripts/migrate_catalog_type.py`)

Agrega `catalogos.tipo_catalogo` y marca los existentes como `normal`.

- `ALTER TABLE … ADD COLUMN IF NOT EXISTS tipo_catalogo STRING`.
- `UPDATE … SET tipo_catalogo = 'normal' WHERE tipo_catalogo IS NULL` (no toca ninguna otra columna ni `fecha_actualizacion`; nunca cambia un valor existente).
- **Idempotente**: con la columna presente y sin `NULL`, no hace nada.
- **Verifica** al terminar (sin `NULL`; avisa, sin corregir, de valores distintos de `normal`/`objetivos`).
- **Dry-run por defecto.** `--environment` es obligatorio siempre (incluso para el dry-run). `development` → `catalog_manager_dev`; `production` exige además `--allow-production` y autorización de promoción. Solo la cuenta `bdccenter@grupogranauto.mx` en el proyecto `base-maestra-gn`.

```
python scripts/migrate_catalog_type.py --environment development                    # dry-run DEV
python scripts/migrate_catalog_type.py --apply --environment development
python scripts/migrate_catalog_type.py --environment production --allow-production  # dry-run PROD
```

### Orden de migraciones antes de desplegar

1. `scripts/migrate_field_structure_control.py` (ver `catalog-field-batch-and-reorder.md`)
2. `scripts/migrate_catalog_type.py`
3. despliegue del código dependiente

> **DEPLOY PREREQUISITE.** El código nuevo lee `COALESCE(tipo_catalogo, 'normal')` y escribe la columna al crear catálogos: **sin la columna esas consultas fallan** (`get_catalog` se usa en casi todas las rutas). La migración va **antes** del despliegue. Esta fase no ejecutó ninguna migración en producción.

## 5. Riesgos conocidos

- Desplegar antes de migrar rompe las lecturas de catálogo (mitigación: orden de migraciones arriba; no se añadió una lectura tolerante a la columna ausente para no esconder una migración pendiente).
- Hasta el Paso B/C un catálogo de objetivos puede crear su tabla física sin STRING/DATE/NUMERIC.
- Las pruebas de visibilidad existentes fijan las claves funcionales de un catálogo; añadir `tipo_catalogo` obligó a actualizar sus datos de prueba (contrato nuevo, no un cambio de comportamiento).

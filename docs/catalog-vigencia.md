# Histórico por vigencia de catálogos

> **Estado: H-A (modelo, invariantes puros, spike), H-B (backend atómico de versiones, vistas y auditoría), H-C (importación inicial y exportación) y H-D (frontend) IMPLEMENTADOS y validados en DEV. H-E (auditoría final, E2E selectivo y cierre) COMPLETADO: la capacidad queda lista para cerrar; el release y la migración funcional son posteriores y separados. Nada de producción.**
> **La migración de catálogos actuales NO está iniciada ni autorizada.** Ni APV ni ningún catálogo existente se ha migrado, reconstruido ni rellenado; H-C solo se probó con catálogos sintéticos `zz_hc_*` en DEV.
> Tarea de Notion: «Histórico por vigencia para catálogos como APV». El histórico **no** entra en el release pendiente; la migración real de APV espera a este bloque.

## 1. Decisiones aprobadas (H1–H12)

| # | Decisión |
|---|---|
| H1 | SCD tipo 2 **en la misma tabla física** del catálogo; cada fila es una versión. Sin tabla actual+histórica separadas, sin snapshots como fuente ni event sourcing. |
| H2 | `_vigencia_desde DATE` inclusive y `_vigencia_hasta DATE` exclusive; `NULL` = versión abierta. |
| H3 | `_entidad_id` (UUID estable generado por el sistema) y `_version` por versión. La clave de negocio es independiente y configurable; **nunca el nombre**. |
| H4 | Capacidad **ortogonal** a `tipo_catalogo` (no existe `tipo_catalogo = historico`): `modo_vigencia = actual \| historico`. Futuro posible: `objetivos` + `historico` (v1 no lo habilita). |
| H5 | Retroactividad v1: cambio efectivo solo sobre la versión **abierta**, con fecha actual, futura o pasada controlada y `fecha_efectiva > _vigencia_desde` de esa versión. No se inserta en historia cerrada. |
| H6 | «Dar de baja» cierra la vigencia (sin `DELETE` físico); el hueco es válido; reingreso = nueva versión con el mismo `_entidad_id`. Operaciones separadas: Dar de baja, Nueva vigencia, Corregir, Eliminar por error. |
| H7 | Importación v1: solo entidades nuevas con una fecha efectiva común; sin actualizar existentes, sin múltiples vigencias, sin reconstruir historia, sin crear catálogos históricos desde archivo. |
| H8 | La tabla física contiene **todas** las versiones. Vista `<tabla>__actual` con el estado vigente. No se oculta el histórico tras una vista con el nombre original: `tabla` = histórico completo, `tabla__actual` = vigente. |
| H9 | Sin conversión normal → histórico en v1: `modo_vigencia` se decide al crear y es inmutable. APV debe nacer histórico. |
| H10 | Concurrencia por entidad (no un bloqueo global), **validada por el spike** (§3). |
| H11 | Columnas técnicas reservadas `_entidad_id`, `_version`, `_vigencia_desde`, `_vigencia_hasta`: no editables, no eliminables, no reordenables. |
| H12 | Lista configurable de **campos versionados** por catálogo (ej. AGENCIA, GRUPO, MARCA, GERENTE): cambiar uno = nueva vigencia; cambiar un campo no versionado = corrección. |

Imágenes (v1): **fuera del histórico**. La imagen pertenece a la entidad/estado actual y no genera una vigencia nueva.

## 2. Semántica de fechas y «fecha de baja» de negocio (resolución de H2)

La tarea de Notion usa «fecha de baja» **inclusive** (último día en vigor) y la nueva vigencia empieza el día siguiente. Esa semántica visible **no cambia**. El almacenamiento usa un rango semiabierto:

```
_vigencia_hasta = fecha_baja + 1 día        fecha_baja visible = _vigencia_hasta - 1 día
```

Ejemplo: baja visible **14-mar** → `_vigencia_hasta = 15-mar`; la versión siguiente empieza el **15-mar** (`_vigencia_desde = 15-mar`). Así el negocio conserva `fecha_fin` inclusive, el almacenamiento no puede solaparse y no hay huecos accidentales. Está implementado y probado en `temporal_versions.hasta_from_baja` / `baja_from_hasta` (incluye fin de mes, fin de año y bisiesto).

Join de BI (reemplaza el patrón `<=` de la tarea):

```sql
ON fact.apv = dim.<clave>   -- por clave de negocio o _entidad_id
AND fact.fecha >= dim._vigencia_desde
AND (fact.fecha < dim._vigencia_hasta OR dim._vigencia_hasta IS NULL)
```

Fecha de negocio = `DATE` en `America/Hermosillo` (sin horario de verano). Validado en DEV: factura del 14-mar → versión anterior; 15-mar → nueva; una factura dentro de una baja no encuentra versión (`NULL`); el reingreso vuelve a unir; ninguna factura se duplica.

## 3. Spike de concurrencia (DEV, tabla sintética; ya eliminada)

Identidad `bdccenter`, `base-maestra-gn.raw_catalogos_dev.zz_h_spike` (12 entidades). Patrón probado (H10): leer versión abierta → `expected_version` → **transacción** { `UPDATE` que cierra la abierta **solo si** `_version = expected AND _vigencia_hasta IS NULL AND _vigencia_desde < @eff`; `ASSERT` de 1 fila afectada; `INSERT` de la nueva versión; `ASSERT` de una sola abierta, sin rangos vacíos y sin solapes } → commit.

| Hallazgo | Resultado |
|---|---|
| Misma entidad, mismo `expected`, 2/4/8 cambios simultáneos (varias rondas) | **Exactamente 1 éxito** siempre; el resto falla (serialización del motor o `VIGENCIA_CONFLICT`). 0 violaciones de invariantes (una abierta, sin solapes, sin rangos vacíos, sin versiones duplicadas). |
| Con reintento solo ante serialización | Los perdedores terminan en `ASSERT: VIGENCIA_CONFLICT` (nunca escriben un cambio obsoleto). |
| Entidades **distintas** en paralelo | El motor también emite errores de serialización (conflicto de DML a nivel de **tabla**, no de entidad): sin reintento fallaban 4–7 de 8; con reintento+espera terminaron todas. **El aislamiento por entidad evita la carrera lógica, no el conflicto del motor: el reintento es obligatorio.** |
| `expected_version` obsoleto | Rechazado, estado intacto. |
| Fecha efectiva ≤ inicio de la abierta | Rechazado por el predicado `desde < @eff` y por los `ASSERT`, estado intacto. (Una primera variante sin ese predicado **sí** aceptaba el caso: el predicado y el `ASSERT` de rango vacío son necesarios.) |
| Línea base ingenua (UPDATE + INSERT sueltos, 4 hilos) | **4 versiones abiertas** y solapes: demuestra que sin transacción el invariante se rompe. |
| `MERGE` de una sentencia | **Descartado**: más rápido (~2 s) pero inseguro: si el cierre no coincide (versión obsoleta o fecha inválida) igual inserta la versión nueva y deja dos abiertas; no admite `ASSERT`. |
| Latencia | Transacción sin contención ≈ 6.5 s; con 8 cambios simultáneos al mismo catálogo, 13–46 s en total (reintentos). Admisible para un catálogo administrativo con baja concurrencia; la interfaz usa loader con «Actualizando vigencia…». |

**Conclusión (H10 validada con matices)**: transacción + `UPDATE` condicional + `ASSERT` mantiene los invariantes bajo concurrencia. Reglas para H-B: reintentar **solo** `serialization` (espera con jitter y tope), nunca `conflict` (`classify_engine_error` en el módulo puro); `expected_version` obligatorio; ejecutar el plan del módulo puro en una sola transacción. Optimización posible (no necesaria hoy): partición para que entidades distintas no conflicten; no se probó.

## 4. Módulo puro `backend/app/services/temporal_versions.py`

Sin BigQuery, FastAPI ni red (una prueba lo verifica; 49 pruebas). Recibe las versiones de **una entidad** y la fecha de hoy y devuelve resultados estructurados:

- `validate_versions`: misma entidad, versión única y consecutiva, `desde < hasta`, sin solapes, a lo más una abierta y es la última, huecos permitidos (baja = 0 abiertas válido).
- `in_force` / `version_on`: la semántica exacta del join de BI.
- Planes: `plan_create`, `plan_change` (cambio efectivo, retroactividad v1), `plan_close` (baja inclusive), `plan_reactivate` (reingreso con o sin hueco); rechazos estructurados (`stale_version`, `no_open_version`, `already_open`, `effective_not_after_start`, `history_insert_not_supported`, `baja_before_start`, `reactivation_overlaps`, `future_too_far`…).
- `classify_edit` / `changed_fields`: corrección (solo no versionados) vs cambio versionado.
- `business_key`: clave de negocio de **uno o varios** campos, sin partes vacías.
- Columnas técnicas (`TECHNICAL_COLUMNS`, `is_technical_column`) y `classify_engine_error`.

## 5. Metadata propuesta (sin ampliar el esquema todavía)

| Dato | Dónde | Por qué |
|---|---|---|
| `modo_vigencia` (`NULL`/`actual` \| `historico`) | `catalogos.modo_vigencia STRING NULLABLE` | Mismo patrón que `tipo_catalogo`: se decide al crear, inmutable, `NULL` = actual (compatibilidad, migración idempotente). |
| Campos de la clave de negocio | `catalogos_campos.clave_negocio BOOL NULLABLE` | Los flags viajan con el campo (`campo_id`): sobreviven a renombres, se validan con su tipo/estado (activo, no calculado, no IMAGEN), se protegen como los campos mínimos de Objetivos y viven en la misma tabla/transacción que ya serializa la estructura de campos. **Soporta clave compuesta sin costo.** |
| Campos versionados | `catalogos_campos.versionado BOOL NULLABLE` | Idem. |

Alternativa descartada: tabla auxiliar `catalogos_vigencia_config` con listas de nombres: se rompe al renombrar un campo y queda fuera de la transacción de estructura. Costo de la elegida: dos columnas nuevas en `catalogos_campos` y una en `catalogos` (migración tipo `migrate_catalog_type.py`).

**Clave de negocio: uno o varios campos.** v1 puede soportar la lista (el módulo puro ya lo hace); el costo es solo la comparación por tupla en la unicidad de entidad y en la UI de configuración. Si H-B prefiere acotar, una clave simple es un subconjunto sin cambio de modelo.

Reglas para H-B: una clave de negocio debe existir y no estar vacía; hay a lo más una entidad abierta por clave (misma clave ⇒ misma entidad ⇒ reingreso); campos clave/versionados no calculados, no IMAGEN, activos y no eliminables ni desactivables; la configuración queda fijada al crear la tabla física (propuesta H13, abajo).

## 6. Columnas técnicas reservadas — puntos a proteger (sin cablear todavía)

Los nombres `_…` ya **no pueden crearse** como campo de usuario (`FIELD_NAME` exige empezar con letra; una prueba lo fija). Aun así, H-B debe revisar y proteger: `create_physical_table` (añadir las 4 columnas, `_vigencia_desde NOT NULL`) y la detección de columnas físicas legadas con esos nombres al activar el modo; `assert_physical_columns` / `INTERNAL_COLUMNS` en insert/update; creación y lote de campos (`field_structure`); importación (`sanitize_field_name` ya genera nombres que empiezan con letra); exportación y listados (columnas y filtro de vigentes por omisión); `calculated_view` (el `SELECT` explícito debe conservar las columnas técnicas y calcular sobre **cada versión**, sin duplicarlas); sincronización de tabla (`table-status`, columnas faltantes); duplicados por clave; `PUT`/`DELETE` de registros (rechazar el `DELETE` físico y clasificar corrección vs cambio); imágenes (no versionadas). También añadirlas a `RESERVED_FIELD_NAMES` como defensa en profundidad.

## 7. Vistas (mínimas): `tabla`, `tabla__calc` (si hay calculados) y `tabla__actual`

`tabla__actual` se construye sobre `tabla__calc` si existe y, si no, sobre `tabla`; no existen `__actual_calc` ni combinaciones.

```sql
CREATE OR REPLACE VIEW `proyecto.dataset.tabla__actual` AS
SELECT registro_id, _entidad_id, _version, _vigencia_desde, _vigencia_hasta, <campos explícitos…>, <columnas internas…>
FROM `proyecto.dataset.tabla__calc`            -- o `tabla` si no hay calculados
WHERE _vigencia_desde <= CURRENT_DATE('America/Hermosillo')
  AND (_vigencia_hasta IS NULL OR CURRENT_DATE('America/Hermosillo') < _vigencia_hasta)
```

**Hallazgo (a decidir, H14):** el filtro pedido `WHERE _vigencia_hasta IS NULL` es incorrecto cuando existe un cambio **programado a futuro** (H5 lo permite): la versión abierta aún no está en vigor y la vigente de hoy ya tiene `hasta`. Validado en DEV: con `IS NULL` el APV con cambio programado aparece con la agencia futura; con el predicado por fecha aparece la vigente hoy. Sin cambios futuros ambos coinciden. Recomendación: usar el predicado por fecha. El `SELECT` explícito, las etiquetas de propiedad y una firma anti-drift siguen el patrón de `__calc`.

## 8. Auditoría (diseño)

Nuevas acciones de `AuditAction`, mapeadas al evento existente (`outcome`, actor, organización, catálogo): `ENTITY_CREATED`, `VERSION_CREATED` (cambio efectivo), `VERSION_CORRECTED`, `VERSION_CLOSED` (baja), `ENTITY_REACTIVATED`. Metadata sin valores (las versiones ya conservan el valor anterior): `entity_id`, `version`, `effective_date`, `changed_fields` (nombres) — claves que el saneador de auditoría conserva (descarta claves con `query`, `nombre`, `file`, `path`…). Los rechazos van como `REJECTED` con el código estable (`stale_version`, etc.).

## 9. Decisiones H13–H15 (aprobadas)

- **H13 — configuración inmutable tras crear la tabla**: `clave_negocio` y `versionado` se pueden configurar mientras no exista la tabla física; después son inmutables en v1 (cambiarlos reinterpretaría datos históricos). Sin conversión dinámica.
- **H14 — `__actual` por fecha efectiva**: `_vigencia_desde <= CURRENT_DATE('America/Hermosillo') AND (_vigencia_hasta IS NULL OR CURRENT_DATE('America/Hermosillo') < _vigencia_hasta)`. Una versión futura existe en la tabla (puede ser la abierta) y no aparece en `__actual` antes de su fecha. Sin otro tope artificial: el predicado temporal es la autoridad.
- **H15 — reintentos y latencia**: reintentar **solo** errores de serialización/transacción reconocidos del motor; máximo **3 intentos totales** (1 + 2 reintentos) con backoff corto y jitter; nunca conflictos funcionales, `expected_version` incorrecto, fechas inválidas, solapes, entidad inexistente, doble baja ni errores de policy. **Sin mutex en memoria** por catálogo (no coordina procesos ni réplicas, bloquearía entidades independientes): el control real es BigQuery + concurrencia optimista. Agotados los reintentos: error estable de concurrencia distinto del de negocio (`TEMPORAL_SERIALIZATION_CONFLICT`), reintentable manualmente.
- Permisos: `WRITE_RECORDS` para altas y cambios; `MANAGE_CATALOG` solo para correcciones de versiones cerradas.

## 9b. H-B — implementación real (backend)

### Metadata y migración

| Dato | Dónde | Notas |
|---|---|---|
| `modo_vigencia` | `catalogos.modo_vigencia STRING NULLABLE` | `actual` \| `historico`; `NULL`/ausente/desconocido = `actual` (`COALESCE(modo_vigencia,'actual')`). Ortogonal a `tipo_catalogo`; inmutable. Se serializa para todos los roles. |
| `clave_negocio`, `versionado` | `catalogos_campos.clave_negocio BOOL`, `.versionado BOOL` | Banderas por `campo_id` (sobreviven a renombres); `COALESCE(..., FALSE)`; visibles para EDITOR/ADMIN/SUPER_ADMIN (no VIEWER). |

`scripts/migrate_catalog_vigencia.py`: idempotente, dry-run por omisión, `--environment` obligatorio, producción solo con `--allow-production`, solo `ALTER ... ADD COLUMN IF NOT EXISTS` y `UPDATE catalogos SET modo_vigencia='actual' WHERE modo_vigencia IS NULL` (no toca tablas de catálogo ni escribe `catalogos_campos`). **Aplicada solo en DEV** (dry-run, primera ejecución, segunda sin cambios). **NO ejecutada en producción.**

**Orden productivo de la release que incluya el histórico** (posterior a la pendiente actual): 1) `migrate_field_structure_control.py`, 2) `migrate_catalog_type.py`, 3) `migrate_catalog_dataset_allowlist.py`, 4) **`migrate_catalog_vigencia.py`**, 5) `grant_bigquery_access.py` en simulacro (grants solo si faltan), 6) deploy. Va antes del deploy porque el código lee `COALESCE(modo_vigencia, …)` y las banderas de campo y escribe `modo_vigencia` al crear catálogos.

### Creación del catálogo y configuración (H13)

- `POST /catalogs` acepta `modo_vigencia` (omitido = `actual`). Se valida antes de cualquier efecto: `TEMPORAL_MODE_INVALID`, y en v1 `TEMPORAL_OBJECTIVES_NOT_SUPPORTED` (objetivos + histórico) y `TEMPORAL_IMAGES_NOT_SUPPORTED` (histórico + imágenes). El modelo sigue siendo ortogonal; solo se limita el alcance.
- `PUT /catalogs/{id}/vigencia-config` `{clave_negocio:[nombres], versionado:[nombres]}` (permiso `MANAGE_FIELDS`): fija las banderas **solo mientras no exista la tabla física**; después `TEMPORAL_CONFIGURATION_IMMUTABLE`. Reglas: al menos una clave; clave compuesta permitida; ni calculados, ni IMAGEN, ni columnas técnicas; un campo no es clave y versionado a la vez. **Desvío del diseño**: las banderas se configuran por este endpoint y no dentro del lote de campos (no se tocó el contrato del lote, el `PUT` de campo ni el reordenamiento, así que no pueden cambiar las banderas).
- Tras crear la tabla, un campo de clave/versionado no se elimina, desactiva ni cambia de tipo (`TEMPORAL_CONFIGURATION_IMMUTABLE`).
- `POST .../create-table` de un catálogo histórico valida la configuración (`TEMPORAL_CONFIGURATION_INVALID` sin tocar BigQuery) y crea, antes de los campos de negocio: `_entidad_id STRING NOT NULL`, `_version INT64 NOT NULL`, `_vigencia_desde DATE NOT NULL`, `_vigencia_hasta DATE` (más las existentes `registro_id` y las 4 internas). **Relación `registro_id` ↔ `_entidad_id`**: `registro_id` identifica la fila/versión; `_entidad_id` (UUID de sistema) la entidad; no se reutiliza uno como el otro.

### Operaciones (todas en `temporal_service`; reglas puras en `temporal_versions`)

| Operación | Ruta | Permiso | Mecanismo |
|---|---|---|---|
| Alta de entidad | `POST /catalogs/{id}/records` (+`fecha_efectiva` opcional; por omisión hoy Hermosillo) | `WRITE_RECORDS` | Transacción: `UPDATE` de la fila del catálogo en `catalogos` (bloqueo) + `INSERT` versión 1 + `ASSERT` de clave única e invariantes |
| Nueva vigencia | `POST /catalogs/{id}/entities/{entidad}/versions` `{fecha_efectiva, expected_version, values}` | `WRITE_RECORDS` | Transacción: `UPDATE` condicional (`_version = expected AND hasta IS NULL AND desde < fecha`) + `ASSERT n=1` + `INSERT` + `ASSERT` de invariantes |
| Baja | `POST .../close` `{fecha_baja, expected_version}` | `WRITE_RECORDS` | **Una** sentencia `UPDATE` condicionada; `_vigencia_hasta = fecha_baja + 1 día`; 0 filas = conflicto |
| Reingreso | `POST .../reactivate` `{fecha_inicio, expected_version, values?}` | `WRITE_RECORDS` | Transacción: `UPDATE` "tocar" la última versión (bloqueo por entidad) + `INSERT` versión+1 + `ASSERT` |
| Corrección | `PUT /catalogs/{id}/records/{registro_id}` | `WRITE_RECORDS`; **versión cerrada ⇒ `MANAGE_CATALOG`** | `update_record` en sitio (no crea versión); un campo versionado ⇒ `TEMPORAL_VERSION_REQUIRED`; la clave no se corrige |
| Historial | `GET .../entities/{entidad}/history` | `READ` | Versiones ordenadas con `vigencia_desde/hasta`, `fecha_baja` visible (inclusive), `vigente`, `futura`, valores de negocio y `consistente` |
| Eliminar | `DELETE .../records/{id}` | — | **Rechazado** (`TEMPORAL_DELETE_NOT_ALLOWED`); la baja cierra vigencia. La eliminación administrativa por error y el rollback quedan **fuera de v1** (documentado). |

Versión "cerrada" = `_vigencia_hasta <= hoy`: una versión con cambio programado a futuro sigue en vigor y se corrige con el permiso normal. El resto de caminos (`create_record`, `update_record` directo) se rechazan en catálogos históricos (`TEMPORAL_RECORD_OPERATION_REQUIRED`); `import-records` tiene su propio camino (§9c, H-C).

**Hallazgo de la validación en DEV (cambia el diseño del spike):** un `ASSERT` que cuenta filas solo ve la instantánea de su transacción y dos `INSERT` concurrentes **no** chocan entre sí; con solo `ASSERT` tres altas simultáneas con la misma clave crearon tres entidades. La unicidad se garantiza con una fila real que todas las transacciones concurrentes actualizan (el `UPDATE` de la fila del catálogo en el alta; el de la última versión en el reingreso; el de la abierta en el cambio y la baja): BigQuery aborta a las que chocan, el reintento las vuelve a evaluar y el `ASSERT` ya ve la fila confirmada. Coste asumido: las altas de un mismo catálogo se serializan (ráfagas de >2 altas simultáneas pueden recibir `TEMPORAL_SERIALIZATION_CONFLICT`, reintentable); la carga masiva (H-C, §9c) usa el mismo mecanismo en un solo script. Un `MERGE` de alta tampoco es único (probado en DEV).

### Concurrencia y reintentos (H15)

`run_with_retry`: reintenta **solo** errores clasificados como serialización (`classify_engine_error`); máximo **3 intentos totales** (1 + 2) con espera `0.4 s × intento × U(0.5, 1.5)`; sin mutex en memoria. Conflictos funcionales (`expected_version` obsoleto, fecha inválida, solape, entidad inexistente, doble baja, `ASSERT`) **no** se reintentan. Agotado: `TEMPORAL_SERIALIZATION_CONFLICT` (**409**, misma convención que `FIELD_STRUCTURE_CONFLICT`; mensaje y código distintos de `TEMPORAL_VERSION_CONFLICT`). Un `expected_version` obsoleto es un 409 funcional.

**Idempotencia (sin clave de idempotencia en v1):** reintentar por HTTP una operación ya aplicada no duplica nada: el cambio responde `TEMPORAL_VERSION_CONFLICT` (versión obsoleta), el alta `TEMPORAL_ENTITY_EXISTS`, el reingreso `TEMPORAL_ALREADY_OPEN`, la baja `TEMPORAL_ALREADY_CLOSED`. El cliente debe tratar un 409 tras un doble clic como «refrescar y comprobar».

### Errores estables (`detail = {code, message}`)

400: `TEMPORAL_MODE_INVALID`, `TEMPORAL_OBJECTIVES_NOT_SUPPORTED`, `TEMPORAL_IMAGES_NOT_SUPPORTED`, `TEMPORAL_CONFIGURATION_INVALID`, `TEMPORAL_INVALID_EFFECTIVE_DATE`, `TEMPORAL_KEY_CHANGE_NOT_ALLOWED`, `TEMPORAL_INPUT_INVALID`; H-C: `TEMPORAL_IMPORT_NOT_SUPPORTED`, `TEMPORAL_IMPORT_DUPLICATE_KEY`, `TEMPORAL_IMPORT_RESERVED_COLUMN`, `TEMPORAL_IMPORT_MISSING_KEY`, `TEMPORAL_IMPORT_INVALID_ROWS`, `TEMPORAL_IMPORT_TOO_LARGE`, `TEMPORAL_EXPORT_MODE_INVALID`. 404: `TEMPORAL_ENTITY_NOT_FOUND`. 409: `TEMPORAL_CONFIGURATION_IMMUTABLE`, `TEMPORAL_NOT_HISTORIC`, `TEMPORAL_ENTITY_EXISTS`, `TEMPORAL_VERSION_CONFLICT`, `TEMPORAL_VERSION_REQUIRED`, `TEMPORAL_ALREADY_CLOSED`, `TEMPORAL_ALREADY_OPEN`, `TEMPORAL_DELETE_NOT_ALLOWED`, `TEMPORAL_RECORD_OPERATION_REQUIRED`, `TEMPORAL_INVARIANT_VIOLATION`, `TEMPORAL_SERIALIZATION_CONFLICT`, `TEMPORAL_VIEW_STALE`.

### Vistas y lecturas

`tabla` = todas las versiones; `tabla__calc` (si hay calculados) conserva las columnas técnicas y calcula sobre cada versión; `tabla__actual` (H14) se construye sobre `__calc` si existe y si no sobre la tabla, con el predicado por fecha en Hermosillo (no `hasta IS NULL`); no existen `__actual_calc`. Se crea con la tabla (`create-table`), se regenera al cambiar campos calculados y su estado (`actual_view_*`) forma parte de `table-status` (una vista pendiente deja la tabla «pendiente»). Las lecturas de un catálogo histórico (`GET .../records`, distinct, export) usan por omisión `__actual`; `?vigencia=todos` lee todas las versiones; otro valor = 400. `GET .../records/{registro_id}` lee todas las versiones. Un catálogo `actual` ignora el parámetro. Si la vista falta o está desactualizada: `TEMPORAL_VIEW_STALE` (409; «Actualizar tabla»). El alcance «solo históricos» queda para H-D (hoy `todos`).

### Auditoría

`ENTITY_CREATED`, `VERSION_CREATED`, `VERSION_CORRECTED`, `VERSION_CLOSED`, `ENTITY_REACTIVATED` (+ `SET_VIGENCIA_CONFIG`) con actor, organización y catálogo en el evento y `metadata = {entity_id, version, effective_date, changed_fields}` (nombres, nunca valores). Los rechazos van como `REJECTED` con `status_code` y `metadata.code` (+ `entity_id`). `CREATE_CATALOG` añade `modo_vigencia`. Verificado en DEV real.

### Validación en DEV (REAL DEV; catálogos sintéticos `zz_hb_*`, `bdccenter`, limpieza completa)

Creación histórica + rechazos de combinaciones; configuración válida/ inválida/ inmutable; `create-table` con columnas técnicas y `__actual`; alta, alta duplicada, cambio efectivo, cambio futuro (la versión futura existe pero `__actual` devuelve la de hoy), fechas inválidas, expected obsoleto, historia cerrada, correcciones (vigente, cerrada, versionado, clave), baja inclusiva (`hasta = baja + 1`), doble baja, reingreso con hueco, historial consistente, campo calculado (`__calc` con todas las versiones y columnas técnicas, `__actual` sobre `__calc`), lecturas `actual`/`todos`, catálogo normal sin regresión (INSERT/UPDATE/DELETE y sin columnas técnicas). Concurrencia real: 4 cambios simultáneos de la misma entidad → 1 éxito + 3 `TEMPORAL_VERSION_CONFLICT`; 3 altas con la misma clave → 1 entidad; 3 reingresos simultáneos → 1 versión nueva sin duplicados; invariantes en la tabla (una abierta, sin solapes, sin rangos vacíos, sin versiones duplicadas) = 0 violaciones.

Rendimiento observado (DEV, sin optimizar): cada operación tarda ≈ 5–17 s (6–7 consultas de metadata ≈ 1 s c/u + ≈ 6 s de transacción); con contención, hasta ≈ 20 s. Admisible para administración de catálogos; la interfaz usará el loader con «Actualizando vigencia…».

## 9c. H-C — importación inicial y exportación (backend)

> No se tocó el frontend ni la migración de catálogos actuales. `registro_id` sigue siendo el id de la fila/versión y `_entidad_id` el de la entidad.

### Importación histórica v1 (H7): solo ALTAS iniciales

`POST /catalogs/{id}/import-records` (misma ruta) con el campo de formulario nuevo **`fecha_efectiva`** (`AAAA-MM-DD`). En un catálogo **histórico** crea **entidades nuevas** y nada más; en un catálogo normal la ruta y el flujo son exactamente los de siempre (y `fecha_efectiva` allí es 400).

| Regla | Detalle |
|---|---|
| Fecha efectiva | **Obligatoria**, una sola para todo el archivo, `DATE` validado (`TEMPORAL_INVALID_EFFECTIVE_DATE`, 400): formato estricto (no admite hora), rango `1990-01-01 … 2100-12-31`. Nunca se infiere del reloj. Se valida **antes** de leer el archivo. |
| Resultado | Una entidad por fila: `_entidad_id` UUID, `_version = 1`, `_vigencia_desde = fecha efectiva`, `_vigencia_hasta = NULL`. |
| Qué no hace | No actualiza entidades existentes, no hace upsert, no crea vigencias intermedias, no reconstruye historia, no hace reingresos/bajas/correcciones masivas. `on_duplicate=update` o `key_fields` ⇒ `TEMPORAL_IMPORT_NOT_SUPPORTED` (400). |
| Flujo | Crear catálogo histórico → definir clave de negocio y versionados → crear tabla → importar. **No** se crea el catálogo histórico *desde archivo* (`import-file`; decisión: no ampliar contratos sin diseño). La clave de negocio debe estar configurada (`TEMPORAL_CONFIGURATION_INVALID` si no). |
| Clave en el archivo | Cada fila trae todas las partes de la clave, no vacías (`TEMPORAL_IMPORT_MISSING_KEY`, con `rows`), y no se repite en el archivo (`TEMPORAL_IMPORT_DUPLICATE_KEY`, con `rows`; textos recortados). |
| Clave en la tabla | Si **alguna** clave ya existe ⇒ `TEMPORAL_ENTITY_EXISTS` (409) y **no se escribe nada** (se rechaza, no se actualiza). |
| Columnas reservadas | `_entidad_id`, `_version`, `_vigencia_desde`, `_vigencia_hasta`, `registro_id`, `fecha_creacion`, `fecha_actualizacion`, `creado_por`, `actualizado_por` ⇒ `TEMPORAL_IMPORT_RESERVED_COLUMN` (400, el mensaje las nombra). Los campos calculados siguen sin importarse (misma regla/rechazo que hoy); imágenes siguen bloqueadas. |
| Filas inválidas | Todo o nada: cualquier fila no válida (tipo, obligatorio) ⇒ `TEMPORAL_IMPORT_INVALID_ROWS` (400, con `errors` —máx. 50— y `error_count`); archivo sin filas igual. Reutiliza la misma lectura/coincidencia de cabeceras/validación de tipos que la importación normal (`match_columns`, `parse_rows`). |
| Límites | Los de siempre (tamaño, filas, columnas, celdas, ZIP, hojas, autorización `IMPORT_RECORDS`, cupo de importaciones simultáneas y limitador de tasa) **más** un tope de **5 000 filas** por archivo en histórico (`TEMPORAL_IMPORT_TOO_LARGE`): va en una sola transacción. |

**Atomicidad y unicidad (`temporal_sql.import_script`).** Un único script transaccional: `UPDATE` de la fila del catálogo (serializa las cargas y altas del catálogo; es lo que hace real la unicidad, ver hallazgo de H-B) → un `INSERT … SELECT … FROM UNNEST(@rows)` (los valores viajan como `ARRAY<STRUCT>` parametrizado, nunca en el texto del SQL) → `ASSERT` de que cada clave del archivo quedó en **una** entidad, de que cada entidad tiene su única versión y de que todas están abiertas. Cualquier `ASSERT` revierte todo. Mismos reintentos que H-B (solo serialización, 3 intentos); política de BigQuery `import-insert`.

### Exportación: `GET /catalogs/{id}/export?vigencia=actual|historico`

Misma ruta y parámetro `vigencia` que ya existía para lecturas; en exportación los valores son:

| Modo | Contenido |
|---|---|
| `actual` (por omisión) | Una fila por entidad vigente **hoy** (desde `__actual`, o `__calc` por debajo si hay calculados). **Sin** columnas técnicas, igual que cualquier exportación. |
| `historico` | **Todas** las versiones (pasadas, vigente y futuras programadas) sin inventar filas para bajas ni huecos, más las columnas técnicas **`_entidad_id`, `_version`, `_vigencia_desde`, `_vigencia_hasta`** al final (sin ellas las filas de una misma entidad serían indistinguibles); las versiones salen agrupadas por entidad y por versión. Los calculados salen como **valores** (`__calc`), nunca como fórmula. |

Decisión sobre la «fecha de baja»: **no** se añade una columna derivada. `_vigencia_hasta` es **exclusiva** (primer día en que ya no está vigente; `NULL` = sigue vigente); la fecha de baja de negocio es `_vigencia_hasta − 1 día`. Una columna extra con otra convención haría ambiguo el archivo. Cualquier otro valor de `vigencia` en un catálogo histórico ⇒ `TEMPORAL_EXPORT_MODE_INVALID` (400); un catálogo normal ignora el parámetro, como siempre. Se conservan el máximo de filas, los permisos y el limitador de exportación.

### Auditoría

- Importación: sigue siendo **un** evento resumen `IMPORT_RECORDS` (`inserted`, `updated`, `duplicates_skipped`, `rejected_rows`, `key_fields`, `on_duplicate`) y, solo en histórico, `effective_date` y `mode`; el rechazo se audita con `REJECTED`, el código y `effective_date`. Nunca contenido del archivo ni valores.
- Exportación: `EXPORT_RECORDS` con los contadores de siempre y, solo en histórico, `vigencia` = `actual` | `historico`. Sin ruido adicional.

### Validación en DEV (REAL DEV; catálogos sintéticos `zz_hc_*`, `bdccenter`, limpieza completa; nunca `raw_catalogos.nis_apv_granauto` ni datos reales)

Catálogo histórico vacío con clave simple y otro con clave compuesta, más un catálogo normal de control:

- Fecha efectiva ausente / formato inválido / fuera de rango / con hora ⇒ `TEMPORAL_INVALID_EFFECTIVE_DATE`; `on_duplicate=update` y `key_fields` ⇒ `TEMPORAL_IMPORT_NOT_SUPPORTED`; **0 filas** escritas.
- Archivo inválido (clave repetida —también con espacios—, columnas reservadas `_entidad_id`/`_version`/`_vigencia_desde`/`registro_id`, fila sin clave, cabeceras que no coinciden, archivo vacío) ⇒ rechazo estable y **0 filas**.
- Importación inicial de 3 entidades con `2026-01-01`: 3 entidades, 3 `registro_id` distintos, `_version = 1`, `_vigencia_hasta NULL`, invariantes (una abierta, sin duplicados, sin solapes) = 0 violaciones.
- Clave ya existente (+ una nueva en el mismo archivo) ⇒ `TEMPORAL_ENTITY_EXISTS`, la nueva **no** se insertó y la existente quedó intacta. Clave compuesta: válida, repetida, ya existente y parte vacía.
- Concurrencia real: 3 importaciones con la misma clave ⇒ 1 éxito, 1 `TEMPORAL_ENTITY_EXISTS` y 1 `TEMPORAL_SERIALIZATION_CONFLICT`; **1 entidad** para esa clave. Importación + alta manual con la misma clave ⇒ 1 éxito + 1 `TEMPORAL_ENTITY_EXISTS`, 1 entidad. 2 importaciones con claves compartidas en una sola ⇒ 1 éxito + 1 `TEMPORAL_ENTITY_EXISTS`, y la perdedora no dejó ni su fila no compartida. 2 importaciones con claves distintas ⇒ 1 éxito + 1 `TEMPORAL_SERIALIZATION_CONFLICT` (se serializan; ver riesgos). Ninguna clave con más de una entidad.
- Volumen: 2 000 filas en una transacción ≈ 16 s; repetir la misma carga ⇒ `TEMPORAL_ENTITY_EXISTS` sin cambiar nada (siguen 2 000); 5 001 filas ⇒ `TEMPORAL_IMPORT_TOO_LARGE`.
- Sobre lo importado: cambio efectivo, cambio futuro, baja, reingreso con hueco, campo calculado (`__calc`); importar con columna calculada se rechaza; importar con calculado definido calcula el valor para la fila nueva.
- Exportación: `actual` (omisión) = filas de `__actual`, sin técnicas, y el futuro/bajas no aparecen; `historico` = todas las versiones con las cuatro columnas técnicas (incluye la futura y el hueco del reingreso), agrupadas por entidad; con columnas elegidas conserva las técnicas; XLSX; calculados como valor; `todos`/`otra`/`HISTORICO` ⇒ `TEMPORAL_EXPORT_MODE_INVALID`; compuesta; la auditoría distingue `actual`/`historico`.
- Catálogo normal: importación con `fecha_efectiva` ⇒ 400; importación e upsert de siempre sin cambios; exportación igual y sin columnas técnicas (ignora `vigencia`).

Rendimiento observado (DEV, sin optimizar): ≈ 12 s una importación pequeña (metadata + transacción), ≈ 16 s con 2 000 filas.

## 9d. H-D — frontend del histórico por vigencia

> **La migración de catálogos actuales NO está iniciada ni autorizada.** H-D solo usa código, mocks y catálogos sintéticos DEV (`zz_hd_*`, datos ficticios).

**Identificación del catálogo.** Siempre por `modo_vigencia` de la metadata (`vigenciaModeOf` en `lib/catalogVigencia.ts`); nunca por nombre, columnas ni `_vigencia_*`. Sin valor/NULL/desconocido = actual. Un catálogo actual no cambia en nada (misma ruta, mismos controles, mismas peticiones).

### Componentes y módulos

| Pieza | Papel |
|---|---|
| `lib/catalogVigencia.ts` (puro) | Modo, reglas de creación, validación de configuración, fechas (`_vigencia_hasta` exclusiva → «fecha de baja» = hasta − 1 día, hoy en Hermosillo), estado de versiones/filas, cuerpos de petición, alcance de lista y exportación. |
| `lib/temporalErrors.ts` (puro) | Mapa estable `TEMPORAL_*` → mensaje funcional; clasifica `stale`, `serialization`, `view-stale`, `rejection`, `other`. El mensaje sale del **código**, nunca del texto del servidor. |
| `lib/temporalApi.ts`, `lib/temporalValues.ts` | Llamadas de historial (history, versions, close, reactivate) y captura tipada de valores. |
| `NewCatalogForm` | Sección «Vigencia» (Actual \| Histórico) **separada** de «Tipo»; Objetivos, imágenes y «crear desde archivo» bloqueados con el motivo visible antes del envío. |
| `VigenciaConfigPanel` + `CreateTableButton` | Clave de negocio (simple o compuesta) y campos que generan nueva vigencia (cero o más) vía `PUT /catalogs/{id}/vigencia-config`; «Crear tabla» bloqueada sin clave; tras crear la tabla la configuración es de **solo lectura** con la explicación de inmutabilidad. |
| `RecordsTable` | Lista de **estado actual** por omisión (una fila por entidad vigente hoy) con selector «Estado actual \| Todas las versiones» (`?vigencia=todos`), columnas Versión / Vigencia / Estado (texto) / Historial y acciones (nueva vigencia, dar de baja, corregir); **sin eliminar**. |
| `EntityHistoryDrawer` | «Ver historial»: línea de tiempo de la entidad (más reciente primero) con Vigente / Programada / Cerrada en **texto**, «Vigente desde … · Fecha de baja: …» y valores; acciones según estado (abierta: nueva vigencia y baja; cerrada: reingresar). |
| `EntityActionDialog` | Nueva vigencia, baja y reingreso: fecha **explícita** (sin «hoy» silencioso), advertencia retroactiva, nota de cambio programado, resumen del efecto, `expected_version` = versión real de la última versión, `LoadingOverlay` mientras el backend procesa y botón/cierre bloqueados (sin doble envío). |
| `DynamicRecordForm` | Alta histórica con fecha efectiva obligatoria; edición = **corrección en sitio**: clave y campos versionados bloqueados con explicación; jamás viajan en el cuerpo. |
| `ImportRecordsForm` | Importación inicial: fecha efectiva común obligatoria, «Solo se crearán entidades nuevas», «Máximo 5,000 filas por importación histórica»; sin actualizar/upsert/duplicados; detalle de filas/errores del rechazo. |
| `ExportButton` | Selector «Estado actual» (por omisión, `vigencia=actual`) / «Historial completo» (`vigencia=historico`) con explicación de columnas técnicas. |

### Errores (por código)

`TEMPORAL_VERSION_CONFLICT` (versión obsoleta): se cierra el diálogo, **no se sobrescribe nada**, se recarga el historial y se pide revisar. `TEMPORAL_SERIALIZATION_CONFLICT`: «La operación coincidió con otro cambio. Intenta nuevamente.» (no es validación; el diálogo sigue abierto; **sin reintento automático**). El resto de códigos de H-B/H-C (`VERSION_REQUIRED`, `INVALID_EFFECTIVE_DATE`, `ALREADY_CLOSED`, `CONFIGURATION_IMMUTABLE`, `ENTITY_EXISTS`, `IMPORT_*`, `EXPORT_MODE_INVALID`…) tienen mensaje funcional propio.

### Evidencia

- **UNIT TEST:** `tests/vigenciaHistorica.test.mjs` (44 pruebas: modo, creación Objetivos/imágenes, configuración, fechas, estados, `expected_version`, cuerpos, errores, importación, exportación, permisos) y ajustes a pruebas existentes que fijaban texto de JSX; frontend completo 773 OK, `tsc`, `eslint` y `build` limpios.
- **REAL DEV** (UI real contra DEV con usuario sintético; catálogo `zz_hd_apv_demo`, `bdccenter`): crear Normal+Histórico (Objetivos e imágenes bloqueados, `modo_vigencia=historico`); configurar clave/versionados y crear tabla (configuración queda de solo lectura); alta con fecha explícita; nueva vigencia retroactiva (advertencia, resumen, loader; v1 cerrada, v2 creada); **cambio futuro** (v3 *Programada*; la lista sigue mostrando la v2 vigente); historial; baja (fecha de baja 30 jun inclusive, sale del estado actual, historial intacto); reingreso con hueco (misma entidad, v2, vuelve al estado actual); corrección de un campo no versionado (sin versión nueva; clave y versionados bloqueados); importación de 2 entidades con fecha común; exportación `vigencia=actual` (una fila por entidad vigente, sin técnicas) y `vigencia=historico` (todas las versiones, futuras incluidas, con `_entidad_id`, `_version`, `_vigencia_desde`, `_vigencia_hasta`).
- **SIMULATED RESPONSE:** `TEMPORAL_VERSION_CONFLICT` y `TEMPORAL_SERIALIZATION_CONFLICT` (respuesta 409 interceptada en el navegador): loader, segundo clic bloqueado (1 sola petición), mensajes específicos, recarga en el caso stale.
- **Responsive** (1440 / 1024 / 768 / 375): lista, historial, diálogos de baja y nueva vigencia, panel de exportación, configuración, importación y alta sin scroll horizontal de página (solo el contenedor propio de la tabla); línea de tiempo y diálogos legibles a 375.
- **Accesibilidad:** diálogos con foco atrapado y Escape (bloqueado mientras procesa), etiquetas en todos los campos y casillas, estados vigente/programada/cerrada en texto, errores con `role="alert"`, loader con estado accesible, botones deshabilitados con el motivo visible.
- La UI se ejercitó con una **copia de pruebas fuera del repositorio** que sustituye el inicio de sesión de Firebase por una sesión sintética (no se usó Firebase real).

### Limitaciones

La corrección de una versión **cerrada** (exige `MANAGE_CATALOG`) se cubre con pruebas y con el mismo backend validado en H-B, no se recorrió desde la UI. El filtro de valores distintos de cabecera usa siempre el estado actual. «Fecha de baja» se muestra también en una versión sustituida por otra posterior (es el último día de esa versión). Los viewers solo ven el historial en lectura.

## 9e. H-E — auditoría final y cierre

> **La migración de catálogos actuales NO está iniciada ni autorizada.** H-E no añade funcionalidad: audita, clasifica criterios, repite una pasada corta real en DEV y deja el estado final.

### Matriz H1–H15

| # | Decisión | Estado | Evidencia |
|---|---|---|---|
| H1 | SCD2 en la misma tabla (una fila por versión) | PASS | create-table histórico, REAL DEV H-B/H-C/H-D/H-E |
| H2 | `DATE`, `_vigencia_hasta` exclusiva; «fecha de baja» = hasta − 1 | PASS | §2, pruebas de fechas (fin de mes/año/bisiesto), UI y export |
| H3 | `_entidad_id` UUID + clave de negocio (simple/compuesta) | PASS | H-B alta/import, REAL DEV (clave compuesta en H-C) |
| H4 | `modo_vigencia` ortogonal a `tipo_catalogo` | PASS | creación (Objetivos+histórico bloqueado), UI con controles separados |
| H5 | Retroactividad v1 solo sobre la versión abierta | PASS | H-B REAL DEV, advertencia retroactiva en UI |
| H6 | Baja cierra vigencia; reingreso = misma entidad (hueco válido) | PASS | H-B y H-D REAL DEV |
| H7 | Importación solo de entidades nuevas con fecha común | PASS | H-C REAL DEV (2 000 filas, todo o nada), H-D UI |
| H8 | `tabla`, `__calc`, `__actual` | PASS | vistas REAL DEV (H-B), export actual/histórico |
| H9 | Sin conversión normal → histórico | PASS | `modo_vigencia` inmutable (H-B) |
| H10 | Concurrencia por transacción + fila de bloqueo | PASS | REAL DEV H-B/H-C (misma clave, import vs alta, reingresos) |
| H11 | Columnas técnicas `_entidad_id/_version/_vigencia_*` reservadas | PASS | gramática de campos, import rechaza reservadas, UI no las edita |
| H12 | Campos versionados configurables | PASS | config UI/API; cambio de un versionado exige nueva vigencia |
| H13 | Configuración inmutable tras crear la tabla | PASS | REAL DEV (`TEMPORAL_CONFIGURATION_IMMUTABLE`) y UI de solo lectura |
| H14 | `__actual` por fecha en Hermosillo | PASS | REAL DEV: versión futura existe y no aparece antes de su fecha |
| H15 | Reintento solo de serialización (3 intentos) | PASS | pruebas del helper, REAL DEV (conflictos de serialización); UI sin auto-reintento |

### Evidencia por capa (clasificación)

- **Backend:** metadata y migración técnica (REAL DEV), create-table, operaciones atómicas, baja, reingreso, corrección, historial, vistas, reintentos, conflictos, auditoría, importación y exportación (REAL DEV + suite backend 3267 OK), catálogos normales sin regresión, Objetivos+histórico bloqueado.
- **Frontend:** 773 pruebas, `tsc`, `eslint` y `build` limpios; UI real contra DEV para creación, configuración, inmutabilidad, alta, nueva vigencia (retroactiva y futura), historial, baja, reingreso, corrección, importación y exportación; conflictos con **respuesta simulada**; responsive 1440/1024/768/375; accesibilidad revisada.
- **Corrección de una versión cerrada:** **BACKEND REAL DEV + UNIT/FRONTEND TEST** (no REAL UI E2E). Ningún criterio de Notion exige recorrerla en la UI: no bloquea.
- **Pasada selectiva H-E (REAL DEV, catálogo sintético `zz_he_apv`, limpieza completa):** crear histórico (y rechazo de Objetivos+histórico) → configurar clave/versionado → crear tabla (configuración inmutable) → alta con fecha efectiva → nueva vigencia → cambio futuro → `__actual` muestra la vigente de hoy → historial (cerrada / vigente / programada) → export `actual` (1 fila, sin técnicas) y `historico` (3 versiones con columnas técnicas). **Patrón de join de BI** sobre datos sintéticos: una operación del 2026-02-28 toma «Agencia A», la del 2026-03-01 «Agencia B» (las anteriores no adoptan la agencia actual).
- **Baja, reingreso, importación y concurrencia** conservan la evidencia REAL DEV de H-B/H-C/H-D (no hubo cambios posteriores que las afecten).

### Join de BI (patrón documentado y validado)

```sql
ON factura.apv_id = catalogo.apv_id
AND factura.fecha >= catalogo._vigencia_desde
AND (catalogo._vigencia_hasta IS NULL OR factura.fecha < catalogo._vigencia_hasta)
```

### Rendimiento observado (DEV, sin optimizar)

Operaciones temporales ≈ 5–17 s (consultas de metadata + transacción ≈ 6 s); con contención, más. Las importaciones y altas de un mismo catálogo se **serializan** (la perdedora puede recibir `TEMPORAL_SERIALIZATION_CONFLICT`, reintentable a mano). La UI mantiene el loader real durante toda la operación. No se optimizó en H-E.

### Riesgos residuales

Latencia de BigQuery; serialización por tabla; altas e importaciones concurrentes pueden recibir conflicto; sin eliminación administrativa ni rollback en v1; imágenes bloqueadas en histórico; Objetivos+histórico bloqueado en v1; el inicio de sesión real de Firebase no se probó en E2E (la UI se ejercitó con una copia de pruebas fuera del repositorio y sesión sintética; es una limitación de prueba, no un fallo funcional); producción sin migración técnica; APV sin migración funcional.

### Dos migraciones distintas (no mezclar)

- **Migración técnica** (`scripts/migrate_catalog_vigencia.py`): añade `catalogos.modo_vigencia`, `catalogos_campos.clave_negocio` y `.versionado` y marca los catálogos existentes como `actual`; idempotente, dry-run por omisión, solo metadata. Solo DEV aplicada. Necesaria **antes de un deploy futuro** del histórico.
- **Migración funcional de catálogos** (APV y demás catálogos reales): **NO autorizada y no iniciada.** La migración de catálogos actuales NO está iniciada ni autorizada.

### Release

El histórico **NO entra en el release pendiente actual**; su release será posterior y no modifica el plan de deploy existente. Prerrequisitos futuros (documentados, no ejecutados), en el orden de migraciones técnicas ya definido: 1) `field_structure_control`, 2) `catalog_type`, 3) `dataset_allowlist`, 4) **`catalog_vigencia` (`migrate_catalog_vigencia.py`)**, 5) grants (simulacro), 6) deploy de backend y frontend. Después de ese release, la migración funcional de cada catálogo requiere autorización expresa.

### APV (sin migrar)

APV real todavía no está migrado. `ID` es el candidato a clave de negocio (el nombre no lo es: hay un nombre repetido). El histórico real de agencia/grupo/marca no existe; `FECHA_BAJA` solo aporta parte de la historia. No se reconstruyó nada.

### Estado final

Capacidad completa (backend, frontend, DEV) y documentada. Criterios propios de la tarea: PASS o clasificados como reemplazados por decisión / limitación aceptada (ver Notion). Pendiente solo la decisión del usuario sobre el Estado de la tarea.

## 9f. Corrección previa al release: eliminación definitiva de un catálogo histórico (VIGENCIA-RELEASE-0)

> **La migración de catálogos actuales NO está iniciada ni autorizada.**

**Defecto encontrado (preflight del release de Histórico).** `approve_permanent_deletion` (A-28) eliminaba la tabla y la vista `__calc`, pero **no** la vista `__actual` de un catálogo con historial por vigencia: tras aprobar el borrado físico quedaba una vista huérfana apuntando a una tabla inexistente. No se había visto antes porque Histórico no se ha usado en producción.

**Corrección.** Nuevo `catalog_service._drop_actual_view(catalog)`, llamado dentro del mismo paso de borrado físico y ANTES de `__calc` y de la tabla (una vista que apunta a un objeto borrado queda rota; se elimina primero lo que depende):

1. `__actual` (solo catálogos históricos; solo si es **propia**: etiquetas `managed_by`, `catalogo_id` y tipo de recurso `current-view`; un objeto ajeno con ese nombre no se toca; ausente = no falla, `not_found_ok`);
2. `__calc` (comportamiento de siempre: solo si es propia y la función está encendida);
3. la tabla física.

| Caso | Resultado |
|---|---|
| Normal sin calculados | igual que antes: no consulta ni intenta eliminar `__actual` |
| Normal con `__calc` | elimina `__calc` y la tabla |
| Histórico sin calculados | elimina `__actual` y la tabla |
| Histórico con calculados | elimina `__actual`, `__calc` y la tabla |
| `__actual` ausente | no falla |
| `__actual` ajena (otro catálogo, sin etiquetas o de otro tipo) | no se toca |
| Borrado solo de metadata (sin borrado físico) | no se elimina ninguna vista ni la tabla (contrato de siempre) |

**Fallo parcial.** El estado sigue `DELETING` y la metadata (campos, control, fila del catálogo) no se toca hasta completar la fase física. Si falla el drop de `__actual`, la tabla sigue intacta y el reintento continúa. Si falla el drop de la tabla, `__actual` ya se retiró (no queda huérfana) y el reintento no vuelve a intentar la vista.

**Sin cambios en cuatro ojos, solicitud, permisos ni auditoría.** La validación de cuatro ojos sigue ocurriendo antes de cualquier borrado; el patrón de eventos (`DELETE_CATALOG_STARTED`, `DELETE_CATALOG_TABLE_DELETED`) y el orden «la fila principal al final» no cambian; no se añadieron eventos.

**Evidencia.** `tests/test_vigencia_delete.py` (21 pruebas: los casos anteriores, fallos parciales, cuatro ojos —auto-aprobación rechazada antes de cualquier drop— y permisos sin regresión; sin el fix fallan 9) y backend completo 3 288 pruebas OK (3 267 + 21). **REAL DEV** (catálogo sintético `zz_vigencia_delete_test`, `bdccenter`): histórico con campo calculado → tabla + `__calc` + `__actual`; flujo real desactivar → solicitar → aprobar con borrado físico → tabla = 0, `__calc` = 0, `__actual` = 0, catálogos = 0, campos = 0, control = 0. En DEV la función de cuatro ojos está apagada (valor por omisión), así que la aprobación siguió el flujo normal; el comportamiento con cuatro ojos encendido se cubre con las pruebas.

Consecuencia para el release: el candidate pasa de `13aa069` al commit de esta corrección.

## 10. Riesgos

- Latencia de las transacciones de BigQuery (≈ 6.5 s) y conflictos de serialización a nivel de tabla.
- El histórico real de APV no existe (solo `Activo` y `FECHA_BAJA`): la historia empieza al migrar o hay que reconstruirla (fuera de v1).
- Los consumidores de la tabla de catálogo deberán usar `__actual` o unir por vigencia (decisión H8).
- Tablas externas de APV (Sheets) no inspeccionables con ADC.
- H-C: las importaciones (y altas) de un mismo catálogo se serializan por la fila del catálogo; con contención, la que pierde puede recibir `TEMPORAL_SERIALIZATION_CONFLICT` (409, reintentable a mano; no escribe nada) porque la transacción de la ganadora dura más que los 3 intentos con backoff corto. Aceptable para cargas iniciales administrativas; si hiciera falta, una cola o un backoff mayor es una mejora futura.
- H-C: tope de 5 000 filas por archivo en histórico (una sola transacción); cargas mayores se parten en archivos con claves distintas.
- H-C: la importación no puede crear historia (solo la vigencia inicial común): la historia real de APV no existe en los datos y su reconstrucción/migración está fuera de alcance y **no autorizada**.

## 11. Fases

H-A → H-B backend atómico de versiones, vistas y auditoría → H-C importación inicial/exportación → H-D frontend → **H-E** auditoría final y cierre (este). La migración de catálogos actuales NO está iniciada ni autorizada.

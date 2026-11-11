# Histórico por vigencia de catálogos

> **Estado: H-A (spike de concurrencia, módulo puro de invariantes y diseño de metadata) COMPLETADO. H-B (backend atómico, vistas, auditoría) y siguientes PENDIENTES. Nada de producción.**
> Tarea de Notion: «Histórico por vigencia para catálogos como APV» (Estado: Planificación). El histórico **no** entra en el release pendiente; la migración real de APV espera a este bloque.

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

## 10. Riesgos

- Latencia de las transacciones de BigQuery (≈ 6.5 s) y conflictos de serialización a nivel de tabla.
- El histórico real de APV no existe (solo `Activo` y `FECHA_BAJA`): la historia empieza al migrar o hay que reconstruirla (fuera de v1).
- Los consumidores de la tabla de catálogo deberán usar `__actual` o unir por vigencia (decisión H8).
- Tablas externas de APV (Sheets) no inspeccionables con ADC.

## 11. Fases

H-A (este) → **H-B** backend atómico de versiones, vistas y auditoría → H-C importación/exportación → H-D frontend → H-E DEV/E2E y cierre.

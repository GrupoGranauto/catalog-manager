# Tipo de catálogo: normal y objetivos

> **Estado: Paso A (metadata y contrato), Paso B (módulo puro `objective_integrity`), Paso C (cableado al backend bajo `catalog_field_structure_control`) y Paso D (experiencia frontend) IMPLEMENTADOS. El Paso E (E2E final, auditoría de criterios y cierre) sigue PENDIENTE.**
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

## 3. Requisitos de objetivos: `objective_integrity` (Paso B, módulo puro)

`backend/app/services/objective_integrity.py` centraliza las reglas estructurales de un catálogo de objetivos. Es un módulo **puro** (solo biblioteca estándar: sin FastAPI, BigQuery, HTTP, rutas ni transacciones); las rutas lo usan a través de `services/objective_rules.py` (ver §3b).

### Regla

Un catálogo de objetivos cumple si tiene, entre sus campos:

- **≥ 1 STRING normal y activo**
- **≥ 1 DATE normal y activo**
- **≥ 1 NUMERIC normal y activo**

Un campo **cuenta** si y solo si está activo, **no** es calculado y su tipo es STRING, DATE o NUMERIC. **No cuentan** los calculados, los inactivos, INT64 (no sustituye a NUMERIC), FLOAT64, BOOL, DATETIME, TIMESTAMP, IMAGEN ni ningún otro tipo. Los nombres, el orden y los identificadores no influyen.

**Calculated fields do not satisfy objective catalog minimum-field requirements.** Un campo calculado no tiene columna física (su valor solo existe en la vista `__calc`), no admite captura manual, no es importable y nunca es DATE: contarlo podría dar por válido un catálogo que no tiene la columna necesaria en la tabla física.

### API (resultados estructurados, sin excepciones de negocio ni códigos HTTP)

| Función | Qué responde |
|---|---|
| `evaluate_objective_requirements(fields)` | `ObjectiveRequirementsResult`: `counts` por tipo, `missing_types` (orden STRING, DATE, NUMERIC) e `is_valid`. |
| `evaluate_batch(current, new)` | Cumplimiento **final** de los campos actuales más los borradores de un lote (soporta catálogo vacío). |
| `check_field_removal(fields, field_id)` | `ObjectiveOperationResult` de eliminar (o desactivar) un campo. |
| `check_type_change(fields, field_id, new_type, new_calculated=None)` | Idem para cambiar el tipo (el tipo anterior sale del propio estado). `new_calculated` modela pasar a calculado/normal. |
| `check_active_change(fields, field_id, active)` | Idem para activar o desactivar sin eliminar. |
| `protected_fields(fields)` | `{id: tipo_requerido}` de los campos que hoy son el único contable de su tipo. |

`ObjectiveOperationResult` expone `allowed`, `requirements` (estado resultante), `missing_types`, `is_valid_after`, `required_type` (el tipo que se perdería), `lost_types` y `reason` (`last_required_field` | `field_not_found`).

El estado de los campos puede ser `ObjectiveField(tipo, activo, calculado, id)` o un mapeo con `tipo` y, opcionalmente, `activo` (omisión: activo), `calculado` (o una fórmula `calculo` dict) e identificador (`campo_id`, `client_id` o `id`): sirve para campos persistidos y para borradores. Nunca muta lo que recibe.

### Protección dinámica

Ningún campo es protegido por sí mismo. Una operación se rechaza **solo si dejaría sin ningún campo contable a un tipo requerido que hoy tiene alguno** (el "último" STRING/DATE/NUMERIC). Con dos DATE se puede quitar uno; después el restante pasa a ser estructuralmente necesario. Un catálogo todavía incompleto (D3: se configura poco a poco) sigue siendo editable: una operación nunca se rechaza por un requisito que **ya faltaba**, solo por uno que perdería. La validez **final** (`is_valid`) es lo que decidirá si se puede crear la tabla física.

El sistema actual **no permite** convertir un campo de normal a calculado ni al revés (`PUT` responde 409); `check_type_change(..., new_calculated=...)` lo cubre solo como defensa genérica, no porque exista ese flujo.

## 3b. Cableado al backend (Paso C, implementado)

**Un catálogo `normal` no cambia en nada**: sigue con la sentencia simple de siempre (sin lectura de control, sin transacción, sin reglas de objetivos); hay pruebas que lo vigilan. Todo lo siguiente aplica solo cuando `tipo_catalogo = objetivos`. La regla vive solo en `objective_integrity`; `services/objective_rules.py` adapta las filas de metadata y traduce el resultado a errores estables (sin duplicar la regla).

| Operación | Comportamiento en un catálogo de objetivos |
|---|---|
| `POST /catalogs/{id}/create-table` (crear **y** actualizar la tabla) | Se valida **antes de cualquier DDL**: sin ≥ 1 STRING, DATE y NUMERIC normales y activos → **409 `OBJECTIVE_REQUIREMENTS_UNMET`** con `missing_types` y no se crea nada. **No toma el control**: un DDL no cabe en una transacción de BigQuery y, una vez cumplida la estructura, ninguna operación protegida puede volver a incumplirla. |
| `DELETE /catalogs/{id}/fields/{campo_id}` | Si es el último STRING/DATE/NUMERIC contable → **409 `OBJECTIVE_REQUIRED_FIELD`** (`required_type`, `campo_id`). Si se permite, la baja se hace **dentro de la transacción con la fila de control**. Un campo **calculado** se elimina como siempre (no cuenta ni puede volverse normal). |
| `PUT /catalogs/{id}/fields/{campo_id}` | Un cambio de **tipo** de un campo normal se evalúa con la misma regla (**409 `OBJECTIVE_REQUIRED_FIELD`**) y, si se permite, toma el control (una sola transacción aunque cambien orden y tipo a la vez). Etiqueta, obligatorio y mismo tipo siguen siendo la sentencia simple. Convertir normal ↔ calculado sigue rechazado (409 `calculated_conversion`); no se amplió esa capacidad. |
| `POST /catalogs/{id}/cancel-pending` | Con tabla física, descartar campos pendientes se evalúa como quitarlos uno a uno (p. ej. el único DATE activo es un campo nuevo sin columna) y se ejecuta bajo el control. Sin tabla física cancela la **creación del catálogo completo** (no deja un catálogo con la estructura rota): no se protege. |
| `POST /catalogs/{id}/fields/batch` | **Sin bloqueo**: solo agrega, así que no puede empeorar nada, y D3 permite construir el catálogo de forma incremental (STRING, luego DATE, luego NUMERIC). Para objetivos la respuesta añade `objective_requirements` (`is_valid`, `missing_types`, `counts`), informativo. Un catálogo normal no recibe esa clave. |

### Semántica «no empeorar» (D3)

Un catálogo de objetivos puede existir incompleto mientras se configura. Una operación estructural se rechaza **solo** si hace desaparecer un requisito que hoy está satisfecho (el último STRING/DATE/NUMERIC), nunca por un requisito que ya faltaba. La estructura **completa** solo se exige para crear o actualizar la tabla física.

### Transacción y concurrencia (misma fila de control, sin una segunda estrategia)

Para las mutaciones protegidas (DELETE, PUT de tipo, descarte de pendientes) la secuencia es:

1. leer la **versión** de `catalog_field_structure_control` (sin cache; sin fila → `FIELD_STRUCTURE_CONTROL_MISSING`, 500, no se crea de forma perezosa);
2. leer los campos activos **sin cache**;
3. evaluar con `objective_integrity` (si rompe un requisito → `OBJECTIVE_REQUIRED_FIELD`, **nada se escribe**);
4. transacción: `UPDATE` de la fila de control **comparando la versión leída** (`... AND version = @expected_version`) → si otra operación estructural confirmó entretanto, `FIELD_STRUCTURE_CONFLICT` (409) con la transacción revertida → mutación → `COMMIT`.

Así la decisión nunca se toma sobre un estado que otra operación cambió (sin TOCTOU), y dos `DELETE` simultáneos de los únicos dos DATE no pueden dejar DATE = 0: gana uno y el otro recibe `FIELD_STRUCTURE_CONFLICT`; al reintentar ya ve un solo DATE y recibe `OBJECTIVE_REQUIRED_FIELD`. Alta, batch, reorden y `PUT` con cambio de orden ya tomaban la misma fila. Se separan tres cosas: infraestructura (`FIELD_STRUCTURE_CONFLICT`), regla funcional (`OBJECTIVE_REQUIRED_FIELD`) y estructura incompleta (`OBJECTIVE_REQUIREMENTS_UNMET`). El mensaje «Could not serialize access to table … due to concurrent update» de BigQuery (visto en DEV) también se reconoce como conflicto de estructura.

### Errores estables (409, `detail = {"code", "message", ...}`)

| Código | Cuándo | Contexto |
|---|---|---|
| `OBJECTIVE_REQUIRED_FIELD` | eliminar, cambiar el tipo o descartar el último campo contable de un tipo requerido | `required_type`, `campo_id` |
| `OBJECTIVE_REQUIREMENTS_UNMET` | crear o actualizar la tabla sin la estructura mínima | `missing_types` |
| `FIELD_STRUCTURE_CONFLICT` | otra operación estructural confirmó entretanto (nada escrito) | — |
| `FIELD_STRUCTURE_CONTROL_MISSING` (500) | el catálogo no tiene fila de control | — |

Los rechazos se auditan como `REJECTED` con el código del motivo (`DELETE_FIELD`, `UPDATE_FIELD`, `CANCEL_PENDING_FIELDS`, `CREATE_OR_UPDATE_TABLE`), sin nombres de campo ni mensajes.

### Impacto de latencia y límites conocidos

- En un catálogo de objetivos, `DELETE` y el `PUT` que cambia el tipo pagan una lectura extra de la versión y una transacción (~5–12 s en DEV); el `PUT` de etiqueta y la edición de un calculado no. Un catálogo normal no paga nada.
- El **GLOBAL TABLE LOCK** aceptado de `catalog_field_structure_control` también aplica a estas transacciones.
- **OPEN EXTERNAL RISK**: un escritor externo directo a `catalogos_campos` no participa en el control y podría saltarse estas reglas.
- Crear la tabla no toma el control (ver arriba); el alta individual de un campo (`POST /fields`) no cambia.
- No hay todavía interfaz: el frontend recibirá estos códigos en el Paso D.

## 3c. Experiencia frontend (Paso D, implementado)

El backend es la autoridad; el frontend solo anticipa con la misma regla para guiar y manejar los códigos estables. **No hay cambios de backend en este paso.**

| Pieza | Comportamiento |
|---|---|
| Selector de tipo (`NewCatalogForm`) | Reutiliza `SegmentedControl` con **Normal \| Objetivos** (Normal por omisión) y una ayuda breve con nombres amigables (Texto, Fecha, Decimal). El cuerpo de `POST /catalogs` lleva siempre `tipo_catalogo`. Un catálogo de objetivos se crea **vacío** y se navega al flujo normal de campos. |
| Inmutabilidad | Solo la creación tiene selector. En campos, nuevo campo y editar campo el tipo aparece como una **insignia informativa** (`CatalogTypeBadge`), sin acción. |
| Importar desde archivo | Al adjuntar un archivo el tipo vuelve a **Normal**, el selector queda bloqueado con la explicación «Crear un catálogo desde un archivo siempre genera un catálogo normal» y no se envía ningún tipo (el backend rechaza `objetivos` en ese flujo). |
| Imágenes | Con Objetivos la casilla «Permite imágenes» se apaga, se limpia la carpeta y queda deshabilitada con «Los catálogos de objetivos no admiten imágenes». |
| Indicador (`ObjectiveRequirementsStatus`) | «Campos mínimos de objetivos»: Texto / Fecha / Decimal con icono **y** texto («· listo» / «· falta») y «Falta: …»; se apila (`flex-wrap`) y no genera scroll horizontal. En la lista usa los campos activos; en el constructor, **existentes + borradores** en vivo (un borrador sin nombre no cuenta; reordenar no cambia nada). Es una guía: un catálogo incompleto se puede seguir editando y un lote incompleto se guarda (D3). |
| Regla del indicador | Espejo de `objective_integrity`: cuenta solo campos **normales, activos** de tipo STRING, DATE o NUMERIC. No cuentan calculados, INT64, otros tipos ni inactivos; `obligatorio`, nombres y orden no influyen. Código: `lib/objectiveRequirements.ts`. |
| Protección dinámica | `lib/objectiveProtection.ts` deriva qué campo es hoy el **único** requerido de su tipo y reutiliza `FieldProtection` (candado, «Protegido», motivo «Es el único campo Fecha requerido por un catálogo de objetivos.» y tipo requerido). No hay bandera permanente: con dos DATE ninguno aparece; al eliminar uno, el restante pasa a estar protegido. La protección de imágenes sigue igual (`lib/imageProtection.ts`). Un campo protegido no ofrece Eliminar. |
| Editar tipo | En objetivos, el único campo requerido de su tipo muestra las demás opciones **deshabilitadas** («— no disponible») con una explicación; con dos del mismo tipo no se bloquea nada. Etiqueta y Obligatorio no cambian. |
| Crear tabla (`CreateTableButton`) | `OBJECTIVE_REQUIREMENTS_UNMET` se muestra como una condición de configuración (no como error del sistema): «El catálogo aún no cumple los campos mínimos para crear la tabla.» y «Falta:» con los `missing_types` del backend. Antes un `detail` en forma de objeto se mostraba como «[object Object]»; ya se interpreta. |
| Errores estables (`lib/structureErrors.ts`) | `OBJECTIVE_REQUIRED_FIELD` se mapea por `required_type` (no por el texto del servidor) y por operación (eliminar / cambiar tipo); se distingue de `FIELD_STRUCTURE_CONFLICT` (infraestructura). `CATALOG_TYPE_INVALID`, `OBJECTIVE_IMAGES_NOT_ALLOWED` y `CATALOG_TYPE_IMPORT_NOT_SUPPORTED` se muestran como error general. |
| Estado desactualizado | Aunque la interfaz no proteja un campo (otro cliente cambió la estructura), el `409 OBJECTIVE_REQUIRED_FIELD` del backend se muestra en el diálogo de eliminación con su tipo, el loader termina y se puede reintentar o cancelar. |

Validado en DEV (backend real, catálogo sintético): crear Objetivos (vacío), indicador en vacío / parcial / completo, create-table incompleto con faltantes, create-table completo, eliminación bloqueada con estado desactualizado, dos DATE sin protección y, tras eliminar uno, el restante protegido, y las opciones de tipo deshabilitadas. Sin scroll horizontal a 1440, 1024, 768 y 375 px.

### Lo que sigue pendiente (Paso E y bloques separados, NO implementado)

- Paso E: E2E final, auditoría de los criterios de aceptación y cierre de la tarea.
- Etiqueta `catalog_type` en las tablas de BigQuery.
- Dataset configurable por catálogo: en curso, ver `docs/catalog-datasets.md` (F-A implementado; F-B/F-C/F-D pendientes).
- Importación de catálogos de objetivos (fuera de la v1).
- Login real de Firebase y la navegación posterior a crear/guardar no se ejercitaron en el arnés de validación.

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
- Un catálogo de objetivos ya no puede crear su tabla física ni perder su estructura mínima por la API, salvo escritores externos al control (OPEN EXTERNAL RISK).
- Las pruebas de visibilidad existentes fijan las claves funcionales de un catálogo; añadir `tipo_catalogo` obligó a actualizar sus datos de prueba (contrato nuevo, no un cambio de comportamiento).

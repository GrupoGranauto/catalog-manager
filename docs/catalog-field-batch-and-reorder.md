# Creación de campos por lote y reordenamiento en bloque

> **Estado: IMPLEMENTADO en el backend (Fase 2, Paso D) y probado con BigQuery simulado y en DEV. El frontend (Paso E) ya usa el batch y el reorden: ver §10.**
>
> **Historia de la concurrencia (importa para no repetir errores):**
> 1. `INSERT ... WHERE NOT EXISTS`: insuficiente (BigQuery no hace que dos `INSERT` entren en conflicto).
> 2. Transacción con bloqueo `DELETE ... WHERE FALSE`: **la prueba DEV la refutó** (11 de 20 pares de lotes confirmaron el mismo nombre; un `INSERT` suelto la atravesaba; una transacción con instantánea anterior obtenía el bloqueo y seguía con datos viejos). `MERGE` solo-insert tampoco (20 de 20 duplicados).
> 3. **Vigente: transacción cuyo primer paso es un `UPDATE` de una FILA REAL de control** (`catalog_field_structure_control`), usada por el batch, el alta individual, el reorden **y el `PUT` de un campo cuando cambia su `orden`** (§2.4, §3.2 y §3.4). Validada en DEV (§6).
>
> Procedimiento y resultados de DEV: [`catalog-field-batch-concurrency-dev-test.md`](catalog-field-batch-concurrency-dev-test.md).
>
> Código: `backend/app/services/field_structure.py` (análisis y validación, sin BigQuery), `catalog_service.py` (`create_catalog_fields_batch`, `reorder_catalog_fields`) y `routes/catalogs.py`.
> Pruebas: `backend/tests/test_field_batch.py`, `test_field_reorder.py` y el doble con estado `fields_world.py`.

Relacionado: [`nombres-campos-seguros.md`](nombres-campos-seguros.md) (A-29), [`campos-calculados.md`](campos-calculados.md), [`campos-tabla-pendiente.md`](campos-tabla-pendiente.md), [`auditoria.md`](auditoria.md), [`manejo-errores.md`](manejo-errores.md).

## 1. Motivación

| Problema anterior | Cómo lo resuelve |
|---|---|
| El constructor guardaba un `POST /fields` por campo y se detenía en el primer error: quedaban creados los anteriores (estado parcial) | `POST /fields/batch`: se valida el lote **completo** y se escribe en **una transacción** con fila de control (§2.4): todo el lote o nada |
| `orden` es único por catálogo y se validaba contra el estado actual campo por campo: intercambiar A=1, B=2 con dos `PUT` daba 409 | `PUT /fields/order` valida el **estado final** y lo escribe como **conjunto** |
| Un calculado solo podía usar campos ya creados | Referencias **tipadas** a campos del mismo lote, resueltas antes de compilar |

`POST /fields`, `PUT /fields/{campo_id}` y `DELETE /fields/{campo_id}` **no cambian** y conviven con los nuevos (los usa la edición individual y la importación).

## 2. Creación por lote

`POST /catalogs/{catalog_id}/fields/batch` → **`201 Created`**. Permiso: `MANAGE_FIELDS` sobre la organización **real** del catálogo (igual que `POST /fields`; el rol y la organización nunca salen del cuerpo).

### 2.1 Petición

```json
{
  "fields": [
    { "client_id": "fecha", "nombre_campo": "FECHA_NACIMIENTO", "etiqueta": "Fecha de nacimiento", "tipo": "DATE", "obligatorio": false },
    { "client_id": "edad", "nombre_campo": "EDAD", "etiqueta": "Edad",
      "calculo": { "v": 1, "op": "AGE", "args": [ { "field": { "kind": "client", "id": "fecha" } } ], "timezone": "America/Hermosillo" } }
  ]
}
```

| Propiedad | Regla |
|---|---|
| `fields` | Única clave del cuerpo. De 1 a **100** elementos por solicitud. **Es un límite del endpoint, no del catálogo**: un catálogo puede tener más de 100 campos en total |
| `client_id` | Obligatorio, único en el lote, `^[A-Za-z0-9_-]{1,64}$`. Solo vive en esa solicitud: **no se persiste** y sirve para mapear la respuesta y las referencias |
| `nombre_campo` | Regla A-29: empieza con letra, ASCII (letras, dígitos, `_`), máximo 64; no reservado. Duplicados sin distinguir mayúsculas |
| `etiqueta` | Obligatoria (texto no vacío) |
| `tipo` | Campo normal: obligatorio y uno de `SQL_TYPES`. Calculado: opcional; si viene y contradice la fórmula, error |
| `obligatorio` | Booleano (por omisión `false`). Un calculado se guarda siempre en `false` |
| `orden` | Opcional. Entero ≥ 1, único en el lote y contra los campos **activos** existentes. Si falta, recibe el siguiente libre (después del mayor entre los existentes y los explícitos, en el orden del lote) |
| `calculo` | Ausente = campo normal. Presente = calculado (requiere `CALCULATED_FIELDS_ENABLED`; máximo 20 calculados por catálogo contando los existentes) |

Cualquier otra propiedad (en el cuerpo o en un elemento) se rechaza (`FIELD_BATCH_INVALID`).

### 2.2 Referencias de los campos calculados (tipadas)

Un operando `field` de una fórmula del lote es un **objeto con tipo**, nunca una cadena suelta ni un nombre:

| Referencia | Significa | Válida si |
|---|---|---|
| `{ "kind": "client", "id": "<client_id>" }` | Un campo **normal del mismo lote** | el `client_id` existe en el lote y no es calculado |
| `{ "kind": "field", "id": "<campo_id>" }` | Un campo **ya existente** | es un campo **activo de este catálogo** |

No hay ambigüedad posible: el `kind` decide, así que un `client_id` que casualmente se parezca a un UUID real sigue siendo una referencia al lote. Una cadena suelta, un nombre, un `kind` desconocido o claves
extra → `FIELD_REFERENCE_INVALID`. El motor de fórmulas **no cambia**: el servidor
1. valida todo el lote;
2. asigna el `campo_id` (UUID) definitivo a **todos** los campos nuevos;
3. arma el mapa `client_id → campo_id` y sustituye cada referencia por el id real;
4. compila cada fórmula con el motor actual contra *campos existentes + campos del lote* y guarda la forma normalizada.

La metadata guardada solo contiene ids reales: **nunca** referencias temporales del cliente. Reglas heredadas del motor (V1): un calculado no depende de otro calculado, ni de `IMAGEN`/`BOOL`, ni de tipos incompatibles.

### 2.3 Validación previa completa (antes de escribir)

Se evalúa **todo** y se devuelven **todos** los problemas detectables (no solo el primero):

| Fase | Comprobación | Código |
|---|---|---|
| Permisos / catálogo | `MANAGE_FIELDS`; el catálogo existe y está activo | 403 / 404 (como hoy) |
| Forma | cuerpo, elementos, propiedades desconocidas, 1–100 elementos | `FIELD_BATCH_INVALID`, `FIELD_BATCH_LIMIT_EXCEEDED` |
| `client_id` | obligatorio, formato, único | `FIELD_CLIENT_ID_INVALID` |
| Campo | formato, reservado, etiqueta, tipo, `obligatorio`, `orden` | `FIELD_NAME_INVALID`, `FIELD_NAME_RESERVED`, `FIELD_LABEL_INVALID`, `FIELD_TYPE_UNSUPPORTED`, `FIELD_ORDER_INVALID` |
| Duplicados | dentro del lote (se marcan todos los repetidos) y contra campos activos existentes | `FIELD_NAME_DUPLICATE`, `FIELD_ORDER_INVALID` |
| Calculados | bandera, tope, referencias, fórmula, tipo declarado | `FIELD_CALCULATION_DISABLED`, `FIELD_CALCULATION_LIMIT`, `FIELD_REFERENCE_INVALID`, `FIELD_CALCULATION_INVALID` |
| Tabla física | una sola lectura: columna existente con otro tipo (normal) o con ese nombre (calculado) | `FIELD_COLUMN_CONFLICT` |

Si hay **un** problema no se escribe **ninguna** fila (ni siquiera se envía la sentencia).

### 2.4 Escritura: transacción con fila de control (batch **e** individual)

Toda alta de campos en un catálogo existente — el lote **y** `POST /catalogs/{id}/fields` — ejecuta el mismo patrón en un script de BigQuery (un solo job, ver `_control_step`, `_run_structure_transaction`, `_insert_field_serialized` y `create_catalog_fields_batch`):

```sql
BEGIN TRANSACTION;

-- 1) CONTROL: UPDATE de la fila REAL del catálogo; si no afecta exactamente una fila, no se inserta nada.
UPDATE `<proyecto>.<dataset>.catalog_field_structure_control`
SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id;
IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_CONTROL_MISSING'; END IF;

-- 2) COMPROBACIÓN, ya con el control: ningún campo ACTIVO del catálogo con el mismo nombre u orden.
IF (SELECT COUNT(*) FROM `<proyecto>.<dataset>.catalogos_campos` c, UNNEST(@rows) AS x
    WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE
      AND (UPPER(c.nombre_campo) = UPPER(x.nombre_campo) OR c.orden = x.orden)) > 0 THEN
  RAISE USING MESSAGE = 'FIELD_STRUCTURE_CONFLICT';
END IF;

-- 3) INSERCIÓN (lote: SELECT ... FROM UNNEST(@rows); individual: VALUES con parámetros escalares) y verificación de filas.
INSERT INTO `<proyecto>.<dataset>.catalogos_campos` (...) SELECT ... FROM UNNEST(@rows) AS r;
IF @@row_count != @total THEN RAISE USING MESSAGE = 'FIELD_BATCH_ROWS'; END IF;

COMMIT TRANSACTION;
```

**Por qué una fila real de control y no `DELETE ... WHERE FALSE`.** Medido en DEV: BigQuery aborta una transacción cuando una fila que **ella intenta actualizar** cambió por otra transacción confirmada después de su instantánea (o la está modificando otra abierta). Un `DELETE ... WHERE FALSE` no modifica ninguna fila, así que no detecta nada: la transacción obtenía el bloqueo con una instantánea anterior y duplicaba el campo. El `UPDATE` de la fila de control sí detecta ese caso (`Transaction is aborted due to concurrent update`).

- **Tabla de control.** `catalog_field_structure_control(catalogo_id STRING NOT NULL, version INT64 NOT NULL, updated_at TIMESTAMP NOT NULL)`, una fila por catálogo. No hay columnas decorativas: `version` y `updated_at` existen solo porque el `UPDATE` necesita modificar algo real.
- **Inicialización.** La fila nace **con el catálogo** (`create_catalog` la inserta *antes* de la fila principal) y los catálogos existentes se rellenan con `scripts/migrate_field_structure_control.py` (idempotente, dry-run por defecto, DEV/PROD explícitos). Nunca se crea de forma perezosa en la primera alta de campos (reintroduciría una carrera de creación). La fila se retira al borrar el catálogo.
- **Fila ausente.** `@@row_count != 1` → `RAISE FIELD_CONTROL_MISSING` → se revierte todo → el servicio responde **500** `FIELD_STRUCTURE_CONTROL_MISSING` (estado de reparación: ejecutar la migración) y no inserta nada.
- **La comprobación va después del control** y lee la instantánea de la transacción: si alguien confirmó entre el `BEGIN` y el control, el `UPDATE` ya abortó; si confirmó antes del `BEGIN`, la comprobación lo ve.
- **Primer confirmador gana.** Si dos transacciones llegan a tomar el control a la vez (ambas `UPDATE` OK), la segunda **aborta en el `COMMIT`** (medido en DEV, 8 de 8).
- **Rollback.** Cualquier fallo (el control, el `RAISE`, el `INSERT`) revierte la transacción automáticamente, incluida la `version` de control. No se usa un manejador `EXCEPTION`.
- **Sin reintentos.** Un conflicto se responde **409 `FIELD_STRUCTURE_CONFLICT`** ("La estructura de campos está siendo modificada o cambió desde que se inició la operación. Vuelve a cargar los campos e inténtalo de nuevo.") y el cliente decide. El mismo código sirve al batch y al alta individual. Se mapean a 409: nuestro `RAISE` de conflicto, `FIELD_BATCH_ROWS` (además se registra en el log), `concurrent update against table`, `Transaction is aborted` y la cola de DML saturada (`_is_structure_conflict`).
- **Altas internas de un catálogo recién creado** (`create_catalog` y la importación pasan `fresh_catalog=True`) siguen usando un `INSERT` simple: su `catalogo_id` es nuevo y aún no lo conoce nadie más, y una transacción por campo costaría ~5 s cada una. Ver §6.

### 2.5 Vista `__calc`

Fuera de la atomicidad DML (es DDL). Tras confirmar, si el lote trae calculados se llama **una sola vez** al mecanismo existente (`_auto_sync_view`). Si falla, **la metadata se conserva** (nada se borra) y la respuesta lo dice:
`view.status = "pending"` con `reason` (`table_missing` si todavía no hay tabla física; `sync_failed` si la sincronización falló). Las lecturas responden 409 hasta «Actualizar tabla», como hoy. No hay un mecanismo paralelo.

### 2.6 Respuesta (201)

```json
{
  "status": "created",
  "batch_id": "6b0f…",
  "count": 2,
  "fields": [
    { "client_id": "fecha", "campo_id": "uuid-1", "nombre_campo": "FECHA_NACIMIENTO", "orden": 6, "tipo": "DATE", "calculado": false, "status": "created" },
    { "client_id": "edad",  "campo_id": "uuid-2", "nombre_campo": "EDAD", "orden": 7, "tipo": "INT64", "calculado": true, "status": "created" }
  ],
  "view": { "status": "pending", "reason": "table_missing" }
}
```

`view.status`: `not_required` (sin calculados), `ready` (vista sincronizada) o `pending` (metadata confirmada, vista pendiente: **no es un éxito completo** y se informa). El frontend mapea cada borrador por `client_id`.

## 3. Reordenamiento en bloque

`PUT /catalogs/{catalog_id}/fields/order` → **`200 OK`**. Permiso: `MANAGE_FIELDS`. La ruta se declara **antes** de `/fields/{campo_id}` (si no, «order» se interpretaría como un `campo_id`; hay una prueba).

### 3.1 Petición (concurrencia optimista)

```json
{
  "expected": [ { "campo_id": "A", "orden": 1 }, { "campo_id": "B", "orden": 2 } ],
  "fields":   [ { "campo_id": "B", "orden": 1 }, { "campo_id": "A", "orden": 2 } ]
}
```

`expected` es el orden que el cliente **vio**; `fields` el que quiere **guardar**. Ambos deben incluir **todos los campos activos** del catálogo, sin repetidos.

| Comprobación | Regla | Código |
|---|---|---|
| Forma | solo `expected` y `fields`; cada elemento exactamente `{campo_id, orden}`; `orden` entero ≥ 1 (no booleano) | `FIELD_ORDER_INVALID` (400) |
| Repetidos | `campo_id` y `orden` únicos en cada lista | `FIELD_ORDER_INVALID` (400) |
| Mismos campos | `expected` y `fields` tienen exactamente los mismos `campo_id` | `FIELD_ORDER_INVALID` (400) |
| Permutación exacta | `fields` es **exactamente `1..n`**: sin huecos ni repetidos (`1,2,4,5` y `1,1,2,3` se rechazan). `expected` puede tener huecos (catálogos existentes) | `FIELD_ORDER_INVALID` (400) |
| Pertenencia | cada `campo_id` es un campo **activo** de este catálogo | de otro catálogo: `FIELD_CATALOG_MISMATCH` (400); inexistente o inactivo: `FIELD_NOT_FOUND` (404) |
| Conjunto completo | no faltan campos activos ni sobran | `FIELD_ORDER_CONFLICT` (409) |
| Estado esperado | los órdenes actuales coinciden con `expected` | `FIELD_ORDER_CONFLICT` (409) |

### 3.2 Escritura: transacción con la fila de control + una sentencia con guarda

El reorden usa **la misma fila de control** que las altas (§2.4). Antes de este cambio no la tomaba y un alta con instantánea anterior podía confirmar un `orden` que el reorden acababa de ocupar (dos campos activos con el mismo `orden`, medido en DEV).

```sql
BEGIN TRANSACTION;

-- 1) CONTROL (igual que las altas): UPDATE de la fila del catálogo; exactamente 1 fila o RAISE 'FIELD_CONTROL_MISSING'.
UPDATE `<proyecto>.<dataset>.catalog_field_structure_control` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id;
IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_CONTROL_MISSING'; END IF;

-- 2) REORDEN: una sola sentencia con guardas, sobre la instantánea posterior al control.
UPDATE `<proyecto>.<dataset>.catalogos_campos` t
SET orden = m.orden_nuevo, fecha_actualizacion = CURRENT_TIMESTAMP()
FROM UNNEST(@pairs) AS m                          -- ARRAY<STRUCT<campo_id, orden_esperado, orden_nuevo>>
WHERE t.catalogo_id = @catalogo_id AND t.activo = TRUE AND t.campo_id = m.campo_id AND t.orden <> m.orden_nuevo
  AND (SELECT COUNT(*) FROM `…catalogos_campos` a WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE) = @total
  AND (SELECT COUNT(*) FROM `…catalogos_campos` a JOIN UNNEST(@pairs) AS p ON p.campo_id = a.campo_id
       WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE AND a.orden = p.orden_esperado) = @total;

-- 3) Filas actualizadas = campos que cambian de posición; otra cifra (0 = `expected` desactualizado) => se revierte todo.
IF @@row_count != @moved THEN RAISE USING MESSAGE = 'FIELD_ORDER_CONFLICT'; END IF;

COMMIT TRANSACTION;
```

- **Control y `expected` resuelven problemas distintos y se conservan los dos.** El control serializa las mutaciones de estructura (alta, lote, reorden); `expected` protege contra una pantalla desactualizada. Las guardas del `UPDATE` se mantienen.
- **Errores:** control tomado por otra transacción, instantánea anterior o aborto en el `COMMIT` → **409 `FIELD_STRUCTURE_CONFLICT`** (mismo código que las altas); `expected` desactualizado (la guarda no actualizó lo esperado) → **409 `FIELD_ORDER_CONFLICT`**; fila de control ausente → **500 `FIELD_STRUCTURE_CONTROL_MISSING`** sin escribir nada. Cualquier fallo revierte también la `version` de control.
- **Sin swaps ni `PUT` individuales:** una sola sentencia aplica el estado final como conjunto. Las dos subconsultas de la guarda **no están correlacionadas**: se evalúan una vez y exigen, en la instantánea de la transacción, que el conjunto activo tenga exactamente `n` campos y que cada uno conserve el orden esperado.
- Solo se actualizan los campos que cambian de posición (`t.orden <> m.orden_nuevo`), así la cifra esperada (`moved`) es exacta. Se perdió un detalle respecto a la versión sin transacción: ya no se registra en el log la cifra inesperada de filas (un `RAISE` no puede llevar la cifra); el efecto para el cliente es el mismo.
- La comprobación previa (lectura de los campos activos) solo da errores claros; **no es la protección**.
- Mismo orden que el actual → `200` sin escribir **y sin abrir transacción ni tocar el control** (idempotente). Si el script llegara a ejecutarse con `moved = 0` (medido en DEV) confirma sin cambios pero sí incrementa la versión de control.

### 3.3 Efectos y respuesta (200)

Con calculados activos el orden cambia el `SELECT` de la vista `__calc`: se regenera una vez después de confirmar (mecanismo existente); si falla se conserva el orden y `view.status = "pending"`.

```json
{ "status": "ok", "count": 4, "moved": 2,
  "fields": [ { "campo_id": "B", "orden": 1 }, { "campo_id": "A", "orden": 2 }, { "campo_id": "C", "orden": 3 }, { "campo_id": "D", "orden": 4 } ],
  "view": { "status": "not_required" } }
```

### 3.4 `PUT /catalogs/{id}/fields/{campo_id}` con cambio de `orden`

Qué puede cambiar hoy el endpoint (inspección del código, `update_catalog_field` y `_update_calculated_field`):

| Campo modificable | ¿Puede romper nombre/orden? | ¿Requiere control? |
|---|---:|---:|
| `etiqueta` | no | no |
| `obligatorio` | no | no |
| `tipo` (con sus propias guardas: columna física, imagen, dependencias) | no | no |
| `calculo` (fórmula de un calculado; la vista `__calc` se regenera fuera) | no | no |
| `orden` | **sí** (el orden debe ser único entre los campos activos) | **sí, solo si cambia** |
| `nombre_campo` | no es modificable por este endpoint | – |
| `activo` | no es modificable por este endpoint (lo hace `DELETE`) | – |

**Regla.** Un `PUT` cuyo `orden` es igual al actual (o que no es de un campo existente) conserva el flujo de siempre: **una sentencia `UPDATE` simple, sin transacción** (~2 s en DEV). Solo un cambio **real** de `orden` pasa a una transacción (~6 s):

```sql
BEGIN TRANSACTION;
-- 1) CONTROL (igual que las altas y el reorden)
UPDATE `…catalog_field_structure_control` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id;
IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_CONTROL_MISSING'; END IF;
-- 2) COMPROBACIÓN, ya con el control: el nuevo orden no es de OTRO campo activo
IF (SELECT COUNT(*) FROM `…catalogos_campos` c WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE AND c.orden = @orden AND c.campo_id != @campo_id) > 0 THEN
  RAISE USING MESSAGE = 'FIELD_ORDER_TAKEN';
END IF;
-- 3) UPDATE del campo (etiqueta, tipo, obligatorio, orden y, si es calculado, la fórmula: TODO junto)
UPDATE `…catalogos_campos` SET etiqueta = @etiqueta, tipo = @tipo, obligatorio = @obligatorio, orden = @orden, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE campo_id = @campo_id AND catalogo_id = @catalogo_id;
IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_PUT_MISSING'; END IF;
COMMIT TRANSACTION;
```

- **Los cambios mixtos van juntos:** si cambia el orden, la etiqueta, `obligatorio` y el tipo se escriben en el mismo `UPDATE` de la misma transacción; se confirma todo o se revierte todo (incluida la `version` de control).
- **Errores.** Control tomado por otra transacción, instantánea anterior o aborto en el `COMMIT` → **409 `FIELD_STRUCTURE_CONFLICT`**. Orden ya ocupado (conflicto **lógico**, detectado con el control) → **409** con el mismo mensaje de siempre («Ya existe un campo con el orden N en este catálogo»), que NO se convierte en conflicto de infraestructura. Fila de control ausente → **500 `FIELD_STRUCTURE_CONTROL_MISSING`** sin escribir (un `PUT` sin cambio de orden sigue funcionando sin fila de control). Campo inexistente → 404.
- **Calculados.** La vista `__calc` se regenera **después** y fuera de la transacción (patrón existente): si falla, la metadata se conserva y la vista queda pendiente.
- La comprobación previa de orden (lectura en memoria) se conserva para dar el error claro sin abrir transacción; la protección real es la de la transacción.

## 4. Errores estables

Los endpoints nuevos **no** dependen solo de `{"detail": "..."}`. Reutilizan la forma que ya usa la autorización (`detail` como objeto con `code` y `message`) y la amplían:

```json
{ "detail": { "code": "FIELD_NAME_DUPLICATE", "message": "…", "client_id": "field_2", "field": "nombre_campo",
              "errors": [ { "code": "…", "message": "…", "client_id": "…", "field": "…" } ] } }
```

El código, el mensaje y el contexto del **primer** problema van en `detail`; **todos** los problemas, en `detail.errors` (una lista, aunque sea de uno). `campo_id` aparece en los errores del reorden. Estado HTTP de un rechazo con varios problemas: **400 si alguno es 400**; si no, el del primero. Los mensajes no incluyen SQL, tablas ni valores internos. Un 403/404 de permisos o de catálogo conserva su forma de siempre. El cuerpo que no es JSON válido es un 422 estándar de FastAPI.

| Código | HTTP | Uso |
|---|---:|---|
| `FIELD_BATCH_LIMIT_EXCEEDED` | 400 | más de 100 campos en el lote |
| `FIELD_BATCH_INVALID` | 400 | forma del cuerpo o de un elemento, propiedad desconocida, `obligatorio` no booleano |
| `FIELD_CLIENT_ID_INVALID` | 400 | `client_id` ausente, con formato inválido o repetido |
| `FIELD_NAME_INVALID` | 400 | nombre con formato inválido (A-29) |
| `FIELD_NAME_RESERVED` | 400 | nombre reservado (columnas internas, pseudocolumnas de BigQuery) |
| `FIELD_NAME_DUPLICATE` | 400 / 409 | repetido dentro del lote (400) o ya existe un campo activo con ese nombre (409) |
| `FIELD_LABEL_INVALID` | 400 | etiqueta vacía o que no es texto |
| `FIELD_TYPE_UNSUPPORTED` | 400 | tipo no permitido o ausente en un campo normal |
| `FIELD_ORDER_INVALID` | 400 / 409 | orden mal formado, repetido, fuera de la permutación `1..n` (400); en el lote, orden ya usado por un campo activo (409) |
| `FIELD_ORDER_CONFLICT` | 409 | el reorden se calculó sobre una estructura que cambió (`expected` distinto, campos nuevos o dados de baja, o la guarda de la escritura no actualizó nada) |
| `FIELD_REFERENCE_INVALID` | 400 | referencia ambigua, a un `client_id` inexistente, a un campo no existente/inactivo, o a un calculado |
| `FIELD_CALCULATION_INVALID` | 400 | fórmula inválida para el motor, o tipo declarado distinto del de la fórmula |
| `FIELD_CALCULATION_DISABLED` | 400 | campos calculados deshabilitados (`CALCULATED_FIELDS_ENABLED`) |
| `FIELD_CALCULATION_LIMIT` | 400 | se superaría el máximo de 20 calculados por catálogo |
| `FIELD_COLUMN_CONFLICT` | 409 | la tabla física ya tiene una columna con ese nombre (otro tipo, o un calculado) |
| `FIELD_STRUCTURE_CONFLICT` | 409 | otra alta de campos modificó la estructura o la está modificando (control tomado por otra transacción, instantánea anterior, nombre u orden ya activos, o el `INSERT` no insertó lo esperado): **transacción revertida, no se creó ningún campo**. Lo comparten el batch y el `POST /fields` individual |
| `FIELD_STRUCTURE_CONTROL_MISSING` | 500 | el catálogo no tiene fila de control: **no se insertó nada**; ejecutar `scripts/migrate_field_structure_control.py` |
| `FIELD_NOT_FOUND` | 404 | un `campo_id` no existe o está inactivo en este catálogo |
| `FIELD_CATALOG_MISMATCH` | 400 | un `campo_id` pertenece a otro catálogo |

## 5. Auditoría

Eventos nuevos (`AuditAction`): **`CREATE_CATALOG_FIELDS_BATCH`** y **`REORDER_CATALOG_FIELDS`**. Un evento por operación (no un `CREATE_FIELD` por campo). Siguen el patrón existente: `audit_service.event` en el éxito y `audit_operation_error`
en el fallo (HTTP 4xx → `REJECTED`; cualquier otro → `FAILURE`, solo el estado, nunca el mensaje).

| Evento | Resultado | Metadata (solo escalares y listas cortas; sin nombres, fórmulas ni valores) |
|---|---|---|
| `CREATE_CATALOG_FIELDS_BATCH` | SUCCESS | `batch_id`, `count`, `calculated_count`, `field_ids` (primeros 30), `field_ids_truncated`, `view_status` |
| `CREATE_CATALOG_FIELDS_BATCH` | REJECTED / FAILURE | `reason` (código), `error_count`, `error_codes` (hasta 10) |
| `REORDER_CATALOG_FIELDS` | SUCCESS | `count`, `moved`, `moved_field_ids`, `from_positions`, `to_positions` (los que cambiaron de posición, hasta 30, en el orden anterior), `moved_truncated`, `view_status` |
| `REORDER_CATALOG_FIELDS` | REJECTED / FAILURE | `reason`, `error_count`, `error_codes` |

No se registra un evento de éxito si la operación falla. Las listas se acotan a 30 elementos porque la metadata de auditoría tiene un tope de 2000 caracteres; `count` / `moved` conservan el total.

## 6. Atomicidad, concurrencia y límites (BigQuery)

| Nivel | Garantía |
|---|---|
| Validación previa | Solo lecturas y cálculo en memoria: si falla, **no queda nada** |
| Alta por lote / individual | **Transacción multi-sentencia** con fila de control (§2.4): confirma todo o lo revierte |
| Reordenamiento | **Transacción** con la fila de control + una sola sentencia `UPDATE` con guardas (§3.2) |
| Vista `__calc` | DDL, fuera de la transacción: si falla, metadata conservada y `view.status = "pending"` |
| Tabla física | No forma parte de estos endpoints (los campos nuevos quedan pendientes de columna, como hoy) |

### 6.1 Resultados medidos en DEV (tabla de control, SQL exacto del servicio)

Proyecto `base-maestra-gn`, dataset `catalog_manager_dev` (nunca producción), identidad `bdccenter@grupogranauto.mx`, tablas temporales sintéticas con expiración de 1 día, ya eliminadas. Detalle: [`catalog-field-batch-concurrency-dev-test.md`](catalog-field-batch-concurrency-dev-test.md).

| Escenario | Resultado |
|---|---|
| Batch vs batch, mismo nombre (×20) | **0 duplicados**; en cada iteración un éxito y un perdedor (aborto por actualización concurrente, o `FIELD_STRUCTURE_CONFLICT` si empezó después de la confirmación del ganador) |
| Batch vs individual, mismo nombre (×20) | **0 duplicados**: 20 de 20 «un éxito + un aborto» |
| Individual vs individual, mismo nombre (×20) | **0 duplicados**: 20 de 20 «un éxito + un aborto» |
| Snapshot antiguo: B empieza, A confirma, B toma el control (×10, SQL exacto en sesión) | **B aborta siempre** al tomar el control (10 de 10); nunca continúa con la instantánea vieja |
| Ambos empiezan antes y ambos toman el control (8 casos de 12) | El segundo **aborta en el `COMMIT`** (8 de 8); 0 filas duplicadas |
| Rollback tras el control / durante el `INSERT` / antes del `COMMIT` | La `version` de control y las filas **no cambian**; el control se libera y el siguiente alta funciona |
| Catálogo sin fila de control (lote e individual) | `FIELD_CONTROL_MISSING`, 0 filas insertadas, la fila no se crea sola |
| **Catálogos distintos en paralelo (×15)** | **GLOBAL TABLE LOCK CONFIRMED**: en las 15 iteraciones uno de los dos recibió aborto, aunque eran catálogos distintos |
| Rendimiento (mediana, 5 repeticiones) | individual ~5,0 s; lote de 1 ~5,1 s; de 10 ~5,1 s; de 100 ~5,6 s; con conflicto lógico ~3,6–3,9 s (el `INSERT` suelto anterior ~1,8–2 s; el bloqueo `DELETE WHERE FALSE` anterior 6,7–7,6 s) |

**Reorden con la fila de control (ronda 3, SQL exacto, tablas temporales ya eliminadas):**

| Escenario | Resultado |
|---|---|
| Reorden vs alta individual (×20, catálogo con huecos: orden 4 libre) | **0 órdenes duplicados**; 20 de 20 «un éxito + un aborto» |
| Reorden vs batch (×20) | **0 órdenes duplicados**; 20 de 20 «un éxito + un aborto» |
| Reorden vs reorden con estados finales distintos (×20) | **0 mezclas parciales**: 12 veces quedó exactamente el estado del primero y 8 veces el del segundo; el otro abortó |
| Snapshot: el reorden empieza, un alta confirma, el reorden toma el control (×10) | **El reorden aborta siempre** |
| Snapshot: el alta empieza, un reorden confirma, el alta toma el control (×10; el caso que fallaba) | **La alta aborta siempre** |
| El reorden tiene el control y entra un alta (×6) | **La alta aborta** (aborto inmediato) |
| Rollback tras el control / durante el `UPDATE` / antes del `COMMIT` | `version` y órdenes sin cambios; el control se libera y el siguiente reorden funciona |
| `expected` desactualizado | `RAISE FIELD_ORDER_CONFLICT`; `version` y órdenes sin cambios |
| Reorden en catálogo A vs alta en catálogo B (×10) | **GLOBAL TABLE LOCK CONFIRMED** (10 de 10 con un aborto) |
| Rendimiento (mediana) | reorden normal ~6,0 s; reorden con conflicto ~5,7 s |


**`PUT` con cambio de orden y la fila de control (ronda 4, SQL exacto, tablas temporales ya eliminadas):**

| Escenario | Resultado |
|---|---|
| `PUT` vs `PUT`, mismo orden destino (×20) | **0 duplicados**; en las 20 exactamente un campo con el orden en disputa (11 «aborta + OK», 9 «OK + aborta») |
| `PUT` vs reorden (×20, catálogo con huecos) | **0 órdenes duplicados** (15 / 5) |
| `PUT` vs batch (×20) | **0 órdenes duplicados** (14 / 6) |
| `PUT` vs alta individual (×20) | **0 órdenes duplicados** (16 / 4) |
| Snapshot: el `PUT` empieza, un alta confirma, el `PUT` toma el control (×10) | **El `PUT` aborta siempre** |
| Snapshot: el alta empieza, un `PUT` confirma, el alta toma el control (×10) | **La alta aborta siempre** |
| Rollback tras el control / durante el `UPDATE` / antes del `COMMIT` | `version`, `orden` **y etiqueta** sin cambios; el control queda libre y el siguiente `PUT` funciona |
| Rendimiento (mediana, 5 repeticiones) | `PUT` sin cambio de orden **~1,9 s** (sentencia simple); con cambio de orden **~6,3 s**; orden ocupado (`RAISE`) ~3,7 s: solo el cambio estructural paga la transacción |
| `PUT` con el mismo orden / sin orden / control ausente | Validado en pruebas locales: sin transacción, sin tocar el control, y un `PUT` sin cambio de orden funciona incluso sin fila de control |

**LIMITATION CONFIRMED (serialización global).** Aunque la fila de control es por catálogo, BigQuery bloquea a nivel de **tabla**: dos altas de campos en catálogos distintos que coinciden en el tiempo se excluyen y una recibe 409. Es una limitación aceptada para una operación administrativa poco frecuente; no se resolvió con tablas por catálogo, Redis, Firestore, Cloud SQL ni un servicio externo (decisión arquitectónica separada).

**Costo de latencia.** Cada alta individual pasó de ~2 s a ~5 s. Un constructor que crea N campos con N `POST` secuenciales tarda ~5 s × N; por eso el Paso E debe usar el batch (una sola transacción de ~5 s para hasta 100 campos).

### 6.2 Límites conocidos y riesgos residuales

1. **Clasificación final de mutaciones estructurales:**

   | Mutación | ¿Puede romper la invariancia? | Control |
   |---|---|---|
   | `POST /fields` (alta individual) | sí | **Sí** |
   | `POST /fields/batch` | sí | **Sí** |
   | `PUT /fields/order` (reorden) | sí | **Sí** |
   | `PUT /fields/{campo_id}` **con cambio de `orden`** | sí | **Sí** (§3.4) |
   | `PUT /fields/{campo_id}` sin cambio de `orden` | no | No |
   | `DELETE /fields/{campo_id}` (`activo = FALSE`) | no crea duplicados (libera nombre/orden); un reorden con instantánea vieja podría escribir un orden en un campo recién desactivado (no duplica, deja un hueco) | No, salvo nueva evidencia |
   | Altas internas de catálogo recién creado (`fresh_catalog=True`) | no (id nuevo) | No (documentado) |
2. **Serialización global** (§6.1): 409 espurios entre catálogos distintos.
3. **Altas internas de un catálogo recién creado** sin transacción (`fresh_catalog=True`): no hay escritor concurrente posible porque el `catalogo_id` aún no es conocido; el único riesgo teórico es un `POST /fields` sobre ese id durante los milisegundos de la creación (no medido).
4. **Otros procesos que escriban `catalogos_campos` fuera del servicio** (scripts manuales, importaciones externas) no pasan por el control.
5. **Sin reintentos automáticos.** El cliente recibe 409 y decide. Dado el costo (~5 s) y los 409 entre catálogos, el frontend debe tratar `FIELD_STRUCTURE_CONFLICT` como «recargar y reintentar», con un mensaje claro.
6. **La reparación de la fila de control es manual** (`scripts/migrate_field_structure_control.py`); no hay autorreparación a propósito.

## 7. Decisiones cerradas

| Decisión | Resultado |
|---|---|
| Tope de creación | **100 campos nuevos por solicitud** (límite del endpoint; `FIELD_BATCH_LIMIT_EXCEEDED`) |
| Orden | El reorden recibe el conjunto completo de campos activos y el estado final es la permutación exacta `1..n` |
| Referencias de calculados | **Tipadas** (`kind: "client" | "field"`), sin cadenas mágicas ni nombres |
| Concurrencia del reorden | `expected` obligatorio + guarda dentro del `UPDATE` (`FIELD_ORDER_CONFLICT`, 409) |
| Éxito | Batch **201**; reorder **200** |
| Auditoría | `CREATE_CATALOG_FIELDS_BATCH` y `REORDER_CATALOG_FIELDS`, un evento por operación |
| Errores | Código de máquina, mensaje, `client_id` / `field` / `campo_id` y lista `errors`, sobre la forma `detail` objeto ya usada por la autorización |
| Concurrencia de las altas de campos (batch **e** individual) | **Transacción cuyo primer paso es un `UPDATE` de la fila de control del catálogo** (`catalog_field_structure_control`), comprobación **después** del control, rollback automático, **sin reintentos** (409 `FIELD_STRUCTURE_CONFLICT`). `DELETE ... WHERE FALSE`, `INSERT ... WHERE NOT EXISTS` y `MERGE` solo-insert **fueron refutados en DEV** |

Diferencias con el borrador de diseño anterior: la referencia `client:<id>` pasó a ser un objeto tipado; el tope pasó de 50 a 100; el reorden exige `expected` (antes era opcional); el orden de un campo del lote es opcional (si falta, se asigna el siguiente libre);
los eventos de auditoría se llaman `CREATE_CATALOG_FIELDS_BATCH` y `REORDER_CATALOG_FIELDS`; se agregaron los códigos `FIELD_BATCH_INVALID`, `FIELD_CLIENT_ID_INVALID`, `FIELD_LABEL_INVALID`, `FIELD_CALCULATION_DISABLED`, `FIELD_CALCULATION_LIMIT`,
`FIELD_COLUMN_CONFLICT` y `FIELD_STRUCTURE_CONFLICT` (compartido por el alta individual; antes `FIELD_BATCH_CONFLICT`) más `FIELD_STRUCTURE_CONTROL_MISSING`.

## 8. Compatibilidad

- `POST /fields` **conserva endpoint, payload y códigos HTTP**; solo cambia por dentro: ahora se serializa con la fila de control. Cambio observable: bajo una carrera responde 409 con `detail` objeto `{code: "FIELD_STRUCTURE_CONFLICT", message}` (los 409 de nombre/orden duplicado detectados por la comprobación previa siguen siendo texto), y cada alta tarda ~5 s en lugar de ~2 s. `PUT /fields/{campo_id}` conserva endpoint, payload y códigos; solo un cambio real de `orden` pasa por la transacción con control (~6 s en lugar de ~2 s, y puede responder 409 `FIELD_STRUCTURE_CONFLICT` bajo una carrera). `DELETE /fields/{campo_id}` no se modificó.
- **Cambio de esquema aditivo:** tabla nueva `catalog_field_structure_control` (migración `scripts/migrate_field_structure_control.py`, **debe aplicarse antes de desplegar**: sin la tabla y la fila de cada catálogo, las altas de campos fallan de forma segura). Sin nuevas dependencias. Los jobs de alta se etiquetan `operation = field-batch-create` (`OP_FIELD_BATCH`).
- El frontend usa ahora el batch y el reorden (§10). El `POST /fields` individual sigue existiendo para otros usos, pero el constructor ya no lo usa.
- Los endpoints nuevos están en el manifiesto de rutas de `test_route_auth.py` (`MANAGE_FIELDS`: ADMIN y SUPER_ADMIN).

## 9. Riesgos residuales

| Riesgo | Estado |
|---|---|
| Sintaxis, rollback, `@@row_count` y `RAISE` en un script con parámetros `ARRAY<STRUCT>` | **VERIFIED en DEV** (SQL exacto del servicio) |
| Unicidad bajo concurrencia: batch/batch, batch/individual, individual/individual | **VERIFIED en DEV** (0 duplicados en 60 pares) |
| Snapshot antiguo (B empieza, A confirma, B toma el control) | **VERIFIED en DEV**: B aborta siempre |
| Dos transacciones que toman el control a la vez | **VERIFIED en DEV**: la segunda aborta en el `COMMIT` |
| Serialización global entre catálogos distintos | **LIMITATION CONFIRMED** (§6.1); aceptada, 409 espurios posibles |
| Latencia ~5 s por alta (individual y lote) | **VERIFIED**; el Paso E debe usar el batch |
| Reorden vs alta / batch: dos campos activos con el mismo orden | **RESOLVED y VERIFIED en DEV** (el reorden toma la fila de control; 0 duplicados en 40 pares, snapshot seguro en 20 de 20) |
| Reorden vs reorden | **VERIFIED en DEV** (20 de 20: un estado íntegro, sin mezcla parcial) |
| Tabla/fila de control ausente en un entorno | Falla segura (`FIELD_STRUCTURE_CONTROL_MISSING`); requiere la migración antes del despliegue |
| Escritores externos a `catalogos_campos` | **OPEN** (no pasan por el control) |
| `PUT /fields/{campo_id}` con cambio de `orden` vs alta, batch, reorden y otro `PUT` | **RESOLVED y VERIFIED en DEV** (80 pares con 0 órdenes duplicados; snapshot seguro en 20 de 20; §3.4 y §6.1) |
| Bloqueo global de tabla entre catálogos distintos | **ACCEPTED LIMITATION** |
| Despliegue sin la tabla/filas de control | **DEPLOY PREREQUISITE**: ejecutar y validar `scripts/migrate_field_structure_control.py` (en DEV ya probada; la ejecución productiva NO se ha hecho) |
| Vista `__calc` pendiente tras confirmar la metadata | Informado en `view.status`; se repara con «Actualizar tabla» |
| Divergencia entre las reglas del frontend y las del backend | El backend manda; el frontend repite la regla solo para feedback inmediato y tiene pruebas que comparan ambos |
| Asociación de errores por texto en el `POST` individual | No aplica a los endpoints nuevos (códigos estables); el `POST` individual sigue dependiendo del texto salvo `FIELD_STRUCTURE_CONFLICT` |

## 10. Frontend (Paso E)

Fuente de verdad: el código del backend (`field_structure.py`); el frontend lo refleja y no inventa contratos. Código: `lib/fieldBuilder.ts`, `lib/structureErrors.ts`, `lib/fieldOrder.ts`, `lib/useListReorder.ts`, `components/NewCatalogFieldForm.tsx`, `CatalogFieldList.tsx`, `FieldOrderPanel.tsx`, `ui/LoadingOverlay.tsx`, `ui/MoveButtons.tsx`. Pruebas: `fieldBuilder.test.mjs`, `fieldBuilderValidation.test.mjs`, `fieldStructureUi.test.mjs`.

**Constructor (`/fields/new`).** Una sola solicitud `POST /catalogs/{id}/fields/batch` con todos los borradores (atómica). Se retiró el guardado secuencial (`saveRows`) y **no hay fallback silencioso** a `POST` individuales ni reintento automático.

- `client_id` = `c<id interno del borrador>`: estable durante toda la edición (no se regenera al enviar) y válido para el backend. Se usa para llevar cada error al borrador correcto y, tras el éxito, para mapear `client_id → campo_id`.
- No se envía `orden`: el servidor asigna el siguiente libre a cada campo **en el orden del lote**, así que el orden de la lista es el orden de creación.
- Campos calculados: el editor ofrece los campos del catálogo **y los campos normales del lote** (como `client:<id>`); al enviar cada referencia pasa al formato tipado `{kind: "client" | "field", id}`. Un calculado no puede usar otro calculado ni a sí mismo.
- Errores por campo (`detail.errors[]`): el **código** decide el control (`nombre_campo` → nombre, `etiqueta`, `tipo`, `calculo` → fórmula) y el `client_id` decide el borrador; se muestran junto al control, la lista marca «Error» y se selecciona el primer campo con error. Los problemas sin borrador (p. ej. el tope de calculados) se muestran como error general, sin perder el detalle. Como el lote es atómico, los borradores sin error vuelven a editables.
- **`FIELD_STRUCTURE_CONFLICT`** (otra operación estructural en curso, snapshot antiguo o aborto en el `COMMIT`) y **`FIELD_ORDER_CONFLICT`**: se detiene el loader, se informa que **no se creó ningún campo**, se hace `router.refresh()` para recargar los campos existentes y **se conservan los borradores**. El usuario revisa y vuelve a enviar; nunca se reintenta solo. Fila de control ausente (500) y demás rechazos: se muestra el mensaje real.
- Éxito: los borradores quedan «Creado»; si `view.status = "pending"` **no se navega solo** y se muestra el aviso (`sync_failed`: advertencia con «Actualizar tabla»; `table_missing`: informativo) con el botón «Ir a los campos». Con `ready`/`not_required` se navega a la lista.
- Carga: `LoadingButton` + `LoadingOverlay` («Creando campos...», ~5–6 s) ligados a la solicitud real, sin temporizadores; doble envío bloqueado (`saving` ref) y lista/editor deshabilitados mientras dura.

**Orden automático y reordenamiento (decisión aprobada).** Nadie escribe números de orden: el orden depende de la **posición visual** y la interfaz trabaja siempre con una permutación `1..n` (sin huecos, duplicados ni orden 0).
- *Antes de crear (`Campos a crear`):* el orden de un borrador es su posición en la lista y se recalcula tras agregar, quitar o mover (`normalizeRowOrder`). Se arrastra por el asa o con las flechas (solo estado local). El lote **no envía `orden`**: el servidor asigna el siguiente libre a cada campo en el orden del arreglo, es decir, la posición visual, al final del catálogo. No hay campo «Orden» en la creación. Mover un campo no cambia las referencias de un calculado (siguen por `client_id`).
- *Campos existentes (`/fields`):* se eligió la **opción A**: la propia tabla de campos (`CatalogFieldsTable`) es reordenable, sin tabla y panel de orden separados (se eliminó `FieldOrderPanel`, que duplicaba la representación). Cada fila tiene un asa («Arrastrar para cambiar el orden»; solo el asa arma el arrastre), flechas subir/bajar (`MoveButtons`, alternativa accesible y método fiable en móvil), la posición `1..n` (no el número guardado) y una región viva que anuncia «X movido a la posición N de M». Estilo de lista/cola reordenable: fila origen atenuada, línea de destino del color primario (debajo si se arrastra hacia abajo, encima si hacia arriba) y transición sutil; sin dependencias nuevas (HTML5 nativo y `useListReorder`).
- *Guardar:* los movimientos son locales («Cambios de orden sin guardar»); «Guardar orden» está habilitado solo si el orden visible difiere de `expected` y envía UNA solicitud `PUT /catalogs/{id}/fields/order` con `expected` (lo cargado) y `fields` (lo visible, `1..n`). Tras el éxito, lo confirmado es el nuevo `expected` y aparece «Orden guardado». «Guardando orden...» deshabilita arrastre, flechas y segundo envío. Los huecos que deja una eliminación se normalizan en el siguiente guardado; no se pide al usuario corregir números.
- *Conflictos:* `FIELD_ORDER_CONFLICT` → «El orden de los campos cambió mientras estabas editando.», rollback visual y recarga (no se sobrescribe); `FIELD_STRUCTURE_CONFLICT` → se conserva el orden local, se recarga y se pide reintentar. Nunca hay retry automático.
- *Un campo protegido contra eliminación sí se puede mover* (no es una posición fija) y un calculado también (mover cambia `orden`, no su fórmula ni referencias).
- *Edición individual:* ya no tiene campo «Orden»; el `PUT` sigue enviando el orden actual (el backend lo exige y no lo cambia), así que editar etiqueta, tipo u obligatorio no altera la posición. El soporte backend de `orden` no se modificó.
- *Responsive:* a 375 px la fila cabe completa (asa, posición como prefijo del nombre, flechas, editar y eliminar) sin scroll horizontal; etiqueta y tipo pasan bajo el nombre. El arrastre táctil con HTML5 nativo no es fiable: las flechas son el mecanismo móvil.

**Costo de latencia a tener en cuenta en la UX:** alta individual ~5 s; batch ~5–6 s incluso con 100 campos; `PUT` de orden ~6 s. Los loaders asumen varios segundos.

**Límites:** el panel de orden usa los campos activos entregados por el servidor al cargar la página; si la lista cambia mientras está abierto, se reconcilia al recargar (se conserva el orden local de los campos que siguen y los nuevos van al final). La edición individual de un campo (`PUT /fields/{campo_id}`) no se modificó en este paso y conserva su formulario.

**Edición, eliminación y protección (Paso F).** Crear y editar comparten estructura: «Información del campo» (modalidad, nombre, etiqueta, tipo), la fórmula de un calculado y «Configuración adicional» (Obligatorio como interruptor `role="switch"`, configuración avanzada cerrada con «Próximamente» y un contenedor `data-slot="advanced-settings"` listo para crecer). Un calculado mantiene Obligatorio apagado y bloqueado.
- **Editar:** una sola solicitud `PUT`; `LoadingButton` + `LoadingOverlay` («Guardando cambios...», un cambio de orden puede tardar ~6 s), doble envío bloqueado y el éxito solo tras la confirmación del backend. Un `409 FIELD_STRUCTURE_CONFLICT` se muestra con su mensaje real (pide recargar) y no se reintenta solo.
- **Eliminar:** el diálogo de confirmación queda abierto con «Eliminando campo...» mientras dura la solicitud (no se cierra con Escape, fondo ni Cancelar, sin doble confirmación); si falla, el mensaje real queda dentro del diálogo.
- **Campos protegidos:** `fieldProtection` (sobre `imageProtection.ts`) solo representa la protección que el backend ya aplica: candado + «Protegido» en la tabla y un aviso con el motivo (y el tipo requerido si lo hay) en la edición. No agrega reglas; el contrato del backend no cambió.

# Creación de campos por lote y reordenamiento en bloque

> **Estado: IMPLEMENTADO en el backend (Fase 2, Paso D) y probado con BigQuery simulado. El frontend todavía NO los usa** (Paso E). No se ejecutó nada contra BigQuery real:
> el SQL se validó con pruebas de estructura y con el razonamiento de este documento, y su comportamiento real sigue **NOT VERIFIED** (ver §6).
>
> **Revisión de concurrencia del batch (cerrada en código, pendiente de prueba en DEV):** la primera versión usaba `INSERT ... WHERE NOT EXISTS`, que **no** impide que dos altas simultáneas pasen la guarda
> (BigQuery no hace que dos `INSERT` entren en conflicto). El batch ahora es una **transacción con bloqueo de tabla** (§2.4 y §6). Procedimiento de prueba real, preparado y **no ejecutado**:
> [`catalog-field-batch-concurrency-dev-test.md`](catalog-field-batch-concurrency-dev-test.md).
>
> Código: `backend/app/services/field_structure.py` (análisis y validación, sin BigQuery), `catalog_service.py` (`create_catalog_fields_batch`, `reorder_catalog_fields`) y `routes/catalogs.py`.
> Pruebas: `backend/tests/test_field_batch.py`, `test_field_reorder.py` y el doble con estado `fields_world.py`.

Relacionado: [`nombres-campos-seguros.md`](nombres-campos-seguros.md) (A-29), [`campos-calculados.md`](campos-calculados.md), [`campos-tabla-pendiente.md`](campos-tabla-pendiente.md), [`auditoria.md`](auditoria.md), [`manejo-errores.md`](manejo-errores.md).

## 1. Motivación

| Problema anterior | Cómo lo resuelve |
|---|---|
| El constructor guardaba un `POST /fields` por campo y se detenía en el primer error: quedaban creados los anteriores (estado parcial) | `POST /fields/batch`: se valida el lote **completo** y se escribe en **una transacción** con bloqueo de tabla: todo el lote o nada |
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

### 2.4 Escritura: transacción con bloqueo de tabla

**Por qué `INSERT ... WHERE NOT EXISTS` no basta.** La guarda de una sentencia `INSERT` solo mira lo que **ya estaba confirmado** cuando empieza. Según la documentación de BigQuery, los `INSERT` **no entran en
conflicto entre sí**, así que dos solicitudes que crean `CAMPO_X` a la vez evalúan ambas el estado anterior, ambas pasan la guarda y ambas insertan: nombre duplicado. La carrera exacta está entre la lectura
de la guarda y la confirmación del `INSERT`, y nada la serializa.

**Mecanismo final.** Un *script* de BigQuery con una transacción multi-sentencia (un solo job). El orden es obligatorio: **BLOQUEAR → COMPROBAR → INSERTAR → COMMIT**.

```sql
BEGIN TRANSACTION;

-- 1) BLOQUEO. No borra nada: convierte la transacción en mutante y toma el bloqueo a nivel de tabla.
DELETE FROM `<proyecto>.<dataset>.catalogos_campos` WHERE FALSE;

-- 2) COMPROBACIÓN, ya con el bloqueo: ningún campo ACTIVO del catálogo con el mismo nombre u orden.
IF (
  SELECT COUNT(*) FROM `…catalogos_campos` c, UNNEST(@rows) AS x
  WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE
    AND (UPPER(c.nombre_campo) = UPPER(x.nombre_campo) OR c.orden = x.orden)
) > 0 THEN
  RAISE USING MESSAGE = 'FIELD_BATCH_CONFLICT';
END IF;

-- 3) INSERCIÓN de todo el lote.
INSERT INTO `…catalogos_campos` (campo_id, catalogo_id, nombre_campo, etiqueta, tipo, obligatorio, orden, activo, fecha_creacion, fecha_actualizacion[, calculo])
SELECT r.campo_id, @catalogo_id, r.nombre_campo, r.etiqueta, r.tipo, r.obligatorio, r.orden, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP()[, IF(r.calculo IS NULL, NULL, PARSE_JSON(r.calculo))]
FROM UNNEST(@rows) AS r;

IF @@row_count != @total THEN RAISE USING MESSAGE = 'FIELD_BATCH_ROWS'; END IF;

COMMIT TRANSACTION;
```

- **El bloqueo.** La documentación de BigQuery indica que una transacción que actualiza o elimina filas toma un **bloqueo a nivel de tabla**, que solo puede haber **una transacción mutante por tabla**, que una transacción
  en conflicto **no se encola: falla de inmediato** al intentar modificar la tabla bloqueada (`Transaction is aborted due to concurrent update against table …`), y que un `DELETE ... WHERE FALSE` adquiere el bloqueo
  aunque no modifique filas. El `DELETE ... WHERE FALSE` **no borra datos**; solo existe para tomar el bloqueo antes de comprobar.
- **La comprobación va después del bloqueo.** Comprobar antes de `BEGIN` (o antes del bloqueo) dejaría la misma ventana abierta. La comprobación previa que hace el servicio (`plan_batch`, fuera de la transacción) solo sirve para dar errores
  claros y rápidos; **no es la protección**.
- **Rollback.** Cualquier fallo (el bloqueo, el `RAISE`, el `INSERT`) hace que BigQuery **revierta la transacción automáticamente**; no queda ningún lote parcial. No se usa un manejador `EXCEPTION ... ROLLBACK` para no
  enmascarar el error original (el servicio lo necesita para clasificarlo).
- **Sin reintentos.** Un conflicto **no se reintenta**: se responde `FIELD_BATCH_CONFLICT` (409) y el cliente vuelve a cargar y decide. Un reintento ciego duplicaría la intención, ocultaría la carrera y alargaría la latencia. Un reintento
  controlado (una vez, con retardo corto) puede evaluarse después con datos reales de la prueba DEV.
- **Parámetros** (`@rows`, `@catalogo_id`, `@total`) viajan como parámetros de la consulta: nada se concatena al SQL. El job lleva la etiqueta `operation = field-batch-create` y el presupuesto de DML.
- **Cifra de filas.** `@@row_count` debe ser exactamente `n`; si no, se revierte todo (`FIELD_BATCH_ROWS`, que el servicio informa como `FIELD_BATCH_CONFLICT` y registra en el log).

**Cómo se mapea cada error de BigQuery** (`_is_structure_conflict`): el mensaje de nuestro `RAISE`, `concurrent update against table`, `Transaction is aborted` y `Too many DML statements outstanding` (cola de DML saturada) → **`FIELD_BATCH_CONFLICT`, 409**,
con el mensaje «La estructura de campos del catálogo cambió, o hay otra operación concurrente modificándolos. No se creó ningún campo; vuelve a cargar los campos e inténtalo de nuevo.». Cualquier otro error (permisos, sintaxis, fallo interno) **no se
disfraza de conflicto**: se propaga (500 genérico y auditoría `FAILURE`).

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

### 3.2 Escritura: una sentencia con guarda

```sql
UPDATE `<proyecto>.<dataset>.catalogos_campos` t
SET orden = m.orden_nuevo, fecha_actualizacion = CURRENT_TIMESTAMP()
FROM UNNEST(@pairs) AS m                          -- ARRAY<STRUCT<campo_id, orden_esperado, orden_nuevo>>
WHERE t.catalogo_id = @catalogo_id AND t.activo = TRUE AND t.campo_id = m.campo_id AND t.orden <> m.orden_nuevo
  AND (SELECT COUNT(*) FROM `…catalogos_campos` a WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE) = @total
  AND (SELECT COUNT(*) FROM `…catalogos_campos` a JOIN UNNEST(@pairs) AS p ON p.campo_id = a.campo_id
       WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE AND a.orden = p.orden_esperado) = @total
```

- **Sin swaps ni `PUT` individuales:** una sola sentencia aplica el estado final como conjunto. Las colisiones de hoy venían de validar cada `PUT` contra el estado *actual*; BigQuery no tiene restricción UNIQUE que se rompa a mitad de camino.
- Las dos subconsultas de la guarda **no están correlacionadas**: se evalúan una vez y valen igual para todas las filas. Exigen, **en la misma instantánea que lee el `UPDATE`**, que el conjunto activo tenga exactamente `n` campos y que cada uno conserve el orden esperado. Si no, **no se actualiza ninguna fila**.
- Solo se actualizan los campos que cambian de posición (`t.orden <> m.orden_nuevo`); así la cifra esperada es exacta (`moved`) sea cual sea la forma en que BigQuery cuente filas sin cambio. Se comprueba `num_dml_affected_rows == moved`; otra cifra → `FIELD_ORDER_CONFLICT` (y se registra un error si no es 0).
- La comprobación previa (lectura de los campos activos) solo da errores claros y evita enviar una sentencia segura de fallar; **no es la protección**: la protección es la guarda.
- Mismo orden que el actual → `200` sin escribir (idempotente).

### 3.3 Efectos y respuesta (200)

Con calculados activos el orden cambia el `SELECT` de la vista `__calc`: se regenera una vez después de confirmar (mecanismo existente); si falla se conserva el orden y `view.status = "pending"`.

```json
{ "status": "ok", "count": 4, "moved": 2,
  "fields": [ { "campo_id": "B", "orden": 1 }, { "campo_id": "A", "orden": 2 }, { "campo_id": "C", "orden": 3 }, { "campo_id": "D", "orden": 4 } ],
  "view": { "status": "not_required" } }
```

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
| `FIELD_BATCH_CONFLICT` | 409 | la transacción detectó un nombre u orden concurrente, otra transacción tenía el bloqueo de la tabla, o el `INSERT` no insertó lo esperado: **transacción revertida, no se creó ningún campo** |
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
| Creación por lote | **Transacción multi-sentencia** con bloqueo de tabla (§2.4): confirma el lote completo o lo revierte |
| Reordenamiento | **Una sola sentencia `UPDATE`** con guardas dentro de la propia operación (§3.2) |
| Vista `__calc` | DDL, fuera de la transacción: si falla, metadata conservada y `view.status = "pending"` |
| Tabla física | No forma parte de estos endpoints (los campos nuevos quedan pendientes de columna, como hoy) |

**Qué se afirma y con qué base.** Lo siguiente sale de la **documentación de BigQuery**, no de una prueba contra BigQuery real (**NOT VERIFIED**; ver la prueba DEV preparada):

- Una transacción que actualiza o elimina filas toma un bloqueo a nivel de tabla; solo una transacción mutante por tabla; las demás no se encolan y fallan de inmediato; un `DELETE ... WHERE FALSE` adquiere el bloqueo.
- Los `INSERT` no entran en conflicto entre sí ni con otras sentencias DML.
- Un `UPDATE`/`DELETE`/`MERGE` que corre solo (sin transacción) entra en conflicto con otro mutante concurrente sobre la misma partición y BigQuery lo reintenta hasta 3 veces; hay una cola por tabla de 20 sentencias.

### Comportamiento concurrente del batch (según el diseño y el doble)

| Escenario | Resultado esperado |
|---|---|
| Dos solicitudes crean el **mismo** campo a la vez | Una completa; la otra falla **de inmediato** con 409 al intentar tomar el bloqueo. Solo existe un `CAMPO_X` |
| La otra confirma **antes** del `BEGIN` de esta, después de su validación previa | La comprobación dentro de la transacción (ya con el bloqueo) ve el campo → `RAISE` → revertida → 409 |
| La otra confirma **entre** el `BEGIN` y el bloqueo | Aborto por actualización concurrente → 409, **aunque no haya conflicto lógico** (el cliente recarga y reintenta) |
| Dos lotes **distintos** a la vez (`CAMPO_A` y `CAMPO_B`) | Uno completa; el otro falla con 409 (bloqueo por tabla, no por catálogo). Reintentado en solitario, funciona. **Es el comportamiento esperado del bloqueo**, con un costo: las altas por lote de catálogos distintos también se serializan |
| Fallo al tomar el bloqueo | Revertida, 409 si es de concurrencia; cualquier otro error se propaga |
| Error después del bloqueo y antes del `INSERT`, o durante el `INSERT` | Revertida; cero escritura; el bloqueo se libera (la siguiente solicitud no queda bloqueada) |
| `@@row_count` distinto del esperado | Revertida; 409 y registro en el log |
| Un `INSERT` individual (alta de un campo con `POST /fields`) mientras el lote tiene el bloqueo | **No queda excluido** (ver límites) |

### Límites conocidos y riesgos residuales del batch

1. **El alta individual no toma el bloqueo.** `POST /fields` (y la creación de campos de `POST /catalogs` y de la importación) usan un `INSERT` sin transacción. Como los `INSERT` no entran en conflicto con una transacción, un alta individual del mismo nombre que
   coincida en el tiempo con un lote puede crear un duplicado. Hay una prueba que **documenta** este límite. Cerrarlo exige pasar **todas** las altas de campos por el mismo bloqueo; no se hizo porque el contrato individual no debía cambiar en este paso.
2. **Serialización por tabla.** Todas las transacciones del batch compiten por el mismo bloqueo de `catalogos_campos`: dos organizaciones distintas que crean campos por lote a la vez pueden recibir 409. Es poco probable (alta administrativa, poco frecuente) pero real.
3. **Un `UPDATE` suelto (el reorden) contra el bloqueo de una transacción:** la documentación no precisa si espera, se encola o falla. **NOT VERIFIED**; la prueba DEV lo mide. En cualquier caso el reorden conserva sus guardas y nunca aplica un estado parcial.
4. **Instantánea de la transacción.** La comprobación lee la instantánea de la transacción. Los conflictos de operaciones *mutantes* confirmadas después de ella abortan la transacción; un `INSERT` sin transacción confirmado después no se ve (mismo límite que el punto 1).
5. **Sin reintentos automáticos.** El cliente recibe 409 y decide. Si la prueba DEV muestra que los 409 espurios por serialización son frecuentes, se evaluará un reintento controlado.
6. **Sintaxis y semántica no verificadas contra BigQuery real:** script con `BEGIN TRANSACTION`, `RAISE`, `@@row_count` y parámetros `ARRAY<STRUCT<...>>` dentro de un script, y la forma exacta del error (clase y texto) que usa el servicio para clasificar. Todo eso lo cubre la prueba DEV.

### Reordenamiento: ¿comparte la vulnerabilidad?

**No exactamente, y no se modificó.** El reorden es un `UPDATE` (DML mutante), que BigQuery sí hace entrar en conflicto con otros mutantes sobre la misma tabla, y su guarda va dentro de la sentencia (§3.2): un estado distinto del esperado nunca se
sobrescribe. Lo que **no** cubre es un `INSERT` (alta de un campo) confirmado después de su instantánea: aparecería como un campo adicional y el siguiente reordenamiento recibiría `FIELD_ORDER_CONFLICT`. Riesgo bajo (el alta usa el siguiente orden libre).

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
| Concurrencia del batch | **Transacción con bloqueo de tabla** (`DELETE ... WHERE FALSE`), comprobación **después** del bloqueo, rollback automático, **sin reintentos** (409). `MERGE` **no** se usa: un `MERGE` que solo inserta no está demostrado que se serialice |

Diferencias con el borrador de diseño anterior: la referencia `client:<id>` pasó a ser un objeto tipado; el tope pasó de 50 a 100; el reorden exige `expected` (antes era opcional); el orden de un campo del lote es opcional (si falta, se asigna el siguiente libre);
los eventos de auditoría se llaman `CREATE_CATALOG_FIELDS_BATCH` y `REORDER_CATALOG_FIELDS`; se agregaron los códigos `FIELD_BATCH_INVALID`, `FIELD_CLIENT_ID_INVALID`, `FIELD_LABEL_INVALID`, `FIELD_CALCULATION_DISABLED`, `FIELD_CALCULATION_LIMIT`,
`FIELD_COLUMN_CONFLICT` y `FIELD_BATCH_CONFLICT`.

## 8. Compatibilidad

- `POST /fields`, `PUT /fields/{campo_id}` y `DELETE /fields/{campo_id}` no se modificaron; coexisten con los nuevos. El `PUT` individual sigue validando `orden` único.
- No hay cambios de esquema en BigQuery ni nuevas dependencias. El job del batch se etiqueta `operation = field-batch-create` (`OP_FIELD_BATCH`).
- El frontend actual sigue funcionando sin cambios (guardado secuencial). Para adoptar los endpoints (Paso E): el constructor enviará un lote (`client_id` = id del borrador) y mapeará `detail.errors` por `client_id`; el arrastre enviará `expected` y `fields`.
- Los endpoints nuevos están en el manifiesto de rutas de `test_route_auth.py` (`MANAGE_FIELDS`: ADMIN y SUPER_ADMIN).

## 9. Riesgos residuales

| Riesgo | Estado |
|---|---|
| Sintaxis y comportamiento real de la transacción, del bloqueo, de `RAISE`, de `@@row_count` y de los parámetros en un script | **NOT VERIFIED**: solo probado con un doble que modela la transacción y verifica el orden del script. Prueba DEV preparada y **no ejecutada**: [`catalog-field-batch-concurrency-dev-test.md`](catalog-field-batch-concurrency-dev-test.md) |
| Forma exacta del error de concurrencia (clase y texto) | **NOT VERIFIED**: la clasificación usa fragmentos del texto; la prueba DEV captura el real |
| Alta individual concurrente con un lote | Límite conocido (§6.1): no queda excluida; cerrar pasando todas las altas por el mismo bloqueo |
| 409 espurios por serialización de lotes de catálogos distintos | Esperado (§6.2); medir en DEV y decidir si hace falta un reintento controlado |
| `UPDATE` (reorden) frente al bloqueo de una transacción | **NOT VERIFIED** (§6.3) |
| Alta concurrente durante un reorden | Residual; se detecta en el siguiente reordenamiento |
| Vista `__calc` pendiente tras confirmar la metadata | Informado en `view.status`; se repara con «Actualizar tabla» |
| Divergencia entre las reglas del frontend y las del backend | El backend manda; el frontend repite la regla solo para feedback inmediato y tiene pruebas que comparan ambos |
| Asociación de errores por texto en el `POST` individual | No aplica a los endpoints nuevos (códigos estables); el `POST` individual sigue dependiendo del texto |

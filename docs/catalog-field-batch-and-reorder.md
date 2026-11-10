# Creación de campos por lote y reordenamiento en bloque (diseño)

> **Estado: SOLO DISEÑO. No hay código de backend para esto.** El SQL de este documento es **ilustrativo**: la sintaxis exacta y los tipos de los parámetros se validan al implementar
> (Paso D). Este documento define los contratos de dos endpoints futuros
> (`POST /catalogs/{catalog_id}/fields/batch` y `PUT /catalogs/{catalog_id}/fields/order`) para que se implementen con tests en un paso
> posterior (Paso D de la Fase 2). El comportamiento actual de `POST /fields` y `PUT /fields/{campo_id}` **no cambia**.

Relacionado: [`nombres-campos-seguros.md`](nombres-campos-seguros.md) (A-29, reglas de nombre), [`campos-calculados.md`](campos-calculados.md) (fórmulas por `campo_id`),
[`campos-tabla-pendiente.md`](campos-tabla-pendiente.md) (estructura pendiente de la tabla física), [`manejo-errores.md`](manejo-errores.md) (forma de los errores).

## 1. Motivación y problema actual

| # | Problema hoy | Consecuencia |
|---|---|---|
| 1 | El constructor guarda **un `POST /fields` por campo**, en secuencia, y se detiene en el primer error | Si falla el campo 3 de 5, quedan creados el 1 y el 2 (estado parcial). El reintento no los reenvía, pero la persona ve una estructura a medias |
| 2 | `orden` es **único por catálogo** y se valida contra el estado actual, campo por campo (`409 Ya existe un campo con el orden N`) | Intercambiar A=1, B=2 con dos `PUT` falla: `B → 1` choca con A, que todavía vale 1. No hay un orden intermedio válido sin un valor temporal |
| 3 | Un campo calculado referencia **`campo_id`** reales | Hoy un calculado solo puede usar campos ya creados: hay que crear los normales, esperar y volver a abrir el constructor |
| 4 | Cada `POST` repite las lecturas (campos del catálogo, tabla física) y las comprobaciones | `n` campos son `n` rondas de validación y `n` sentencias DML |

Objetivos: **validar el lote completo antes de escribir**, escribir en **una sola sentencia atómica**, resolver las referencias de los calculados **dentro del mismo lote** y
reordenar **sin pasar por estados intermedios**. El backend sigue siendo la fuente de verdad: el frontend repite las reglas solo para dar feedback inmediato
(`frontend/src/lib/fieldNames.ts` y `fieldBuilder.ts`, con pruebas que leen el código del backend para detectar divergencias).

## 2. Qué atomicidad ofrece BigQuery (y qué no)

BigQuery **no tiene restricciones UNIQUE** ni claves: la unicidad de nombre y de `orden` la garantiza la aplicación. Tampoco hay una transacción que cubra DML y DDL.

| Nivel | Qué es | Atomicidad |
|---|---|---|
| 1. Validación previa | Solo lecturas y cálculo en memoria (formato, reservados, duplicados, fórmulas, choques con la tabla física) | No escribe nada: si falla, **no queda nada** |
| 2. Metadata de campos | **Una sola sentencia DML** sobre `catalogos_campos` (un `INSERT` de varias filas, o un `UPDATE ... FROM UNNEST`) | **Atómica**: una sentencia DML se aplica completa o no se aplica. No hace falta un script con `BEGIN TRANSACTION` |
| 3. Vista lógica `<tabla>__calc` | DDL (`CREATE OR REPLACE VIEW`) para catálogos con campos calculados | **No** es parte de la transacción. Si falla, la metadata ya está confirmada: la vista queda **pendiente** y las lecturas responden 409 hasta sincronizarla (comportamiento actual, ver `campos-calculados.md`) |
| 4. Tabla física | Crear columnas (`Crear / Actualizar tabla`) | **No** forma parte de estos endpoints. Los campos nuevos quedan "pendientes de columna física", igual que hoy |
| 5. Auditoría | Eventos después de la escritura | Se registran tras confirmar; un rechazo previo se registra como `REJECTED` sin valores |

**Compensación**: no se hace rollback de la metadata si falla solo la vista (se conserva el estado y se informa `view.status = "pending"`); el flujo existente
("estructura pendiente", `TableSyncGuard`) ya obliga a sincronizar antes de seguir. La garantía fuerte es: **o se crean todos los campos del lote o ninguno**.

## 3. Contrato: creación por lote

`POST /catalogs/{catalog_id}/fields/batch`

Permiso: el mismo que `POST /fields` (`MANAGE_FIELDS` sobre la organización **real** del catálogo; el rol y la organización nunca salen del cuerpo).

### 3.1 Petición

```json
{
  "fields": [
    {
      "client_id": "row-1",
      "nombre_campo": "FECHA_NACIMIENTO",
      "etiqueta": "Fecha Nacimiento",
      "tipo": "DATE",
      "obligatorio": false,
      "orden": 4
    },
    {
      "client_id": "row-2",
      "nombre_campo": "EDAD",
      "etiqueta": "Edad",
      "obligatorio": false,
      "orden": 5,
      "calculo": { "v": 1, "op": "AGE", "args": [{ "field": "client:row-1" }] }
    }
  ]
}
```

| Propiedad | Reglas |
|---|---|
| `fields` | Obligatoria, de 1 a **50** elementos (tope propuesto; ver §7). Sin claves desconocidas |
| `client_id` | Obligatorio, único en el lote, `^[A-Za-z0-9_-]{1,64}$`. Es el id del **borrador** en el navegador; no se guarda |
| `nombre_campo` | Misma regla que `POST /fields` (A-29): `validate_new_field_name`; duplicados y reservados sin distinguir mayúsculas |
| `etiqueta` | Obligatoria (como hoy) |
| `tipo` | Campo normal: obligatorio y en `ALLOWED_FIELD_TYPES`. Calculado: opcional; si viene y contradice la fórmula, 400 (como hoy) |
| `obligatorio` | Booleano; un calculado siempre se guarda en `false` |
| `orden` | Entero ≥ 1, **único dentro del lote y contra los campos activos existentes** (regla actual) |
| `calculo` | Ausente = campo normal. Presente = calculado (requiere `CALCULATED_FIELDS_ENABLED`, máximo 20 por catálogo contando los existentes) |

### 3.2 Referencias dentro del lote (campos calculados)

El motor de fórmulas (`calculated_fields.py`) **no cambia**: trabaja con `campo_id` reales y la fórmula se guarda normalizada con ellos. Para permitir que un calculado use un
campo del **mismo lote** se agrega una capa previa:

1. El servidor asigna un `campo_id` (UUID) a **cada** campo del lote **antes** de compilar nada.
2. Un operando `{ "field": "client:<client_id>" }` se sustituye por el `campo_id` asignado a ese borrador. Un `campo_id` real (UUID de un campo existente) se deja tal cual.
3. Cada fórmula se compila con el motor actual contra la lista **campos existentes + campos normales del lote** (con sus ids ya asignados).
4. La fórmula que se guarda lleva solo UUID reales; el prefijo `client:` nunca llega a BigQuery.

Reglas heredadas del motor (V1): un calculado no puede referenciar otro calculado (tampoco del lote), ni campos `IMAGEN`/`BOOL`, ni tipos incompatibles con la operación. Una referencia
`client:x` que no existe en el lote o apunta a un calculado → error `unknown_client_ref` / `calculated_reference_to_calculated`.

*Por qué `client_id` y no el nombre:* el nombre se puede editar mientras se arma el lote y se compara sin distinguir mayúsculas; el `client_id` del borrador es estable. *Por qué un prefijo y no
una clave nueva:* la fórmula conserva una sola forma (`{"field": ...}`) y el motor ni se entera.

### 3.3 Validación completa antes de escribir

El backend ejecuta **todo** esto antes de la sentencia DML y devuelve **todos** los problemas encontrados (no solo el primero):

| Fase | Comprobación | Código |
|---|---|---|
| Forma | lote vacío o mayor que el tope; `client_id` repetido o inválido; claves desconocidas | `batch_empty`, `batch_too_large`, `invalid_client_id`, `duplicate_client_id`, `unknown_key` |
| Catálogo | existe y la persona puede administrar sus campos | 404 / 403 (como hoy) |
| Campo | formato y longitud del nombre; reservados; tipo permitido; etiqueta | `invalid_name`, `reserved_name`, `unsupported_type`, `label_required` |
| Duplicados | nombre repetido dentro del lote; nombre ya existente en el catálogo (solo campos **activos**, como hoy) | `duplicate_name_in_batch`, `duplicate_name_existing` |
| Orden | `orden` repetido dentro del lote o contra un campo activo existente | `duplicate_order` |
| Calculados | bandera encendida; tope de 20; referencias resueltas; fórmula válida; sin calculado → calculado | `calculated_disabled`, `too_many_calculated_fields`, `unknown_client_ref`, `formula_invalid`, `calculated_reference_to_calculated` |
| Tabla física | una única lectura de la tabla: columna existente con otro tipo (normal) o con ese nombre (calculado) | `type_clash`, `physical_column_clash` |

### 3.4 Escritura atómica

Una sola sentencia que **no inserta nada si aparece un conflicto** entre la validación y la escritura (carrera con otra persona que cree el mismo nombre u orden). La unicidad no la impone BigQuery,
así que el propio `INSERT` lo comprueba:

```sql
INSERT INTO `proyecto.dataset.catalogos_campos`
  (campo_id, catalogo_id, nombre_campo, etiqueta, tipo, obligatorio, orden, activo,
   fecha_creacion, fecha_actualizacion, calculo)
SELECT r.campo_id, @catalogo_id, r.nombre_campo, r.etiqueta, r.tipo, r.obligatorio, r.orden, TRUE,
       CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP(), IF(r.calculo IS NULL, NULL, PARSE_JSON(r.calculo))
FROM UNNEST(@rows) AS r
WHERE (
  SELECT COUNT(*) FROM `proyecto.dataset.catalogos_campos` c
  WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE
    AND EXISTS (SELECT 1 FROM UNNEST(@rows) x WHERE UPPER(x.nombre_campo) = UPPER(c.nombre_campo) OR x.orden = c.orden)
) = 0
```

`num_dml_affected_rows` debe ser exactamente `len(fields)`; si es 0 → `409 concurrent_change` (nada se escribió; el cliente vuelve a leer y reintenta). Los valores viajan como **parámetros**
(`ARRAY<STRUCT<...>>`), nunca concatenados; la columna `calculo` solo se menciona si el esquema ya la tiene (compatibilidad con un esquema sin migrar, como hoy).

Después de confirmar: invalidar caché de metadata, y si hay calculados regenerar la vista **una vez** (`_auto_sync_view`).

### 3.5 Respuesta

Éxito (`200`; mismo código que el `POST` individual, para no romper clientes):

```json
{
  "status": "ok",
  "batch_id": "6b0f…",
  "created": [
    { "client_id": "row-1", "campo_id": "uuid-real-1", "nombre_campo": "FECHA_NACIMIENTO", "orden": 4, "tipo": "DATE", "calculado": false },
    { "client_id": "row-2", "campo_id": "uuid-real-2", "nombre_campo": "EDAD", "orden": 5, "tipo": "INT64", "calculado": true }
  ],
  "view": { "status": "ok" }
}
```

`view.status` es `ok`, `none` (sin calculados) o `pending` (la metadata está confirmada y la vista falló; se avisa y la guarda de estructura pendiente se encarga).

Error de validación: **no se escribió nada**. Se conserva `detail` como texto (el primer mensaje, para los clientes que ya lo leen) y se agrega `errors`:

```json
{
  "detail": "Ya existe un campo con el nombre 'APV' en este catalogo",
  "errors": [
    { "client_id": "row-3", "field": "nombre_campo", "code": "duplicate_name_existing", "message": "Ya existe un campo con el nombre 'APV' en este catalogo" },
    { "client_id": "row-5", "field": "calculo", "code": "formula_invalid", "message": "…" }
  ]
}
```

`field` ∈ `nombre_campo`, `etiqueta`, `tipo`, `orden`, `calculo` o `null` (error del lote). Con `errors` el frontend marca cada borrador en la lista y muestra el mensaje junto al control, sin
adivinar por el texto como hace ahora para el `POST` individual. Estado HTTP: **400** formato/forma/fórmula, **409** conflictos (duplicados, choques, carrera), 403/404 como hoy. La forma debe encajar con `manejo-errores.md` (mensajes sin SQL ni datos internos).

### 3.6 Auditoría

Un evento `CREATE_FIELD` por campo creado (misma metadata que hoy, más `batch_id`) y un evento resumen `CREATE_FIELDS_BATCH` (cantidad, nombres, `batch_id`). Un rechazo registra `CREATE_FIELDS_BATCH`
con resultado `REJECTED` y **solo códigos** (nunca valores de fórmulas ni SQL). Mismo límite de uso que las demás mutaciones.

### 3.7 Idempotencia y reintentos

Repetir un lote que ya se aplicó responde `409 duplicate_name_existing` (los nombres ya existen): no duplica campos. No se requiere una clave de idempotencia en V1.

## 4. Contrato: reordenamiento en bloque

`PUT /catalogs/{catalog_id}/fields/order`

Permiso: `MANAGE_FIELDS`, igual que `PUT /fields/{campo_id}`.

### 4.1 Petición

```json
{
  "fields": [
    { "campo_id": "uuid-B", "orden": 1 },
    { "campo_id": "uuid-A", "orden": 2 },
    { "campo_id": "uuid-C", "orden": 3 }
  ]
}
```

### 4.2 Validaciones

| Comprobación | Regla | Código |
|---|---|---|
| Forma | `fields` obligatoria, sin claves desconocidas, tope razonable (500) | `invalid_body` |
| Identificadores | cada `campo_id` es texto, **sin repetidos** | `duplicate_campo_id` |
| Orden | entero ≥ 1 (no booleano), **único**; se propone exigir la permutación exacta `1..n` | `invalid_order`, `duplicate_order`, `order_not_contiguous` |
| Pertenencia | todos pertenecen **a este catálogo** y están **activos** | `unknown_campo_id` |
| Conjunto completo | el lote contiene **todos** los campos activos del catálogo (ni uno más ni uno menos) | `field_set_mismatch` (con `missing` y `unknown`, solo ids) |
| Permisos y catálogo | como `PUT /fields/{campo_id}`; la organización sale del catálogo, no del cuerpo | 403 / 404 |

Exigir el conjunto completo evita dejar órdenes mezclados (parte vieja, parte nueva) y detecta que otra persona agregó o eliminó un campo mientras se arrastraba (`409 field_set_mismatch`: el cliente
vuelve a leer el esquema).

### 4.3 Sin colisiones: una sentencia, estado final validado

La unicidad de `orden` es una regla de aplicación; BigQuery no tiene una restricción que se rompa a mitad de camino. Las colisiones de hoy vienen de validar **cada `PUT` contra el estado actual**
(`B → 1` mientras A sigue valiendo 1). El endpoint en bloque valida **el estado final** y lo escribe en **una sola sentencia atómica**, sin valores temporales ni intercambios:

```sql
UPDATE `proyecto.dataset.catalogos_campos` t
SET t.orden = m.orden, t.fecha_actualizacion = CURRENT_TIMESTAMP()
FROM UNNEST(@pairs) AS m          -- ARRAY<STRUCT<campo_id STRING, orden INT64>>
WHERE t.campo_id = m.campo_id AND t.catalogo_id = @catalogo_id AND t.activo = TRUE
```

`num_dml_affected_rows` debe ser exactamente `n`; si no (un campo se desactivó entre la lectura y la escritura) → `409 field_set_mismatch` y la sentencia, al ser atómica, no cambió nada.
Ejemplo: A=1, B=2 y se arrastra B arriba → un solo envío `{B:1, A:2}`; no existe ningún instante en que dos campos activos compartan orden.

Los campos **inactivos** no participan (la comprobación actual de duplicados tampoco los mira). Con la permutación `1..n` los huecos que dejan las eliminaciones desaparecen.

### 4.4 Efectos

- Si el catálogo tiene campos calculados, el orden cambia el `SELECT` de la vista `__calc`: se regenera una vez después de confirmar (`_sync_view_after_normal_field_change`); si falla, la metadata se conserva y se informa `view.status = "pending"`.
- Invalidar la caché de metadata. Auditoría: `REORDER_FIELDS` con cantidad y `campo_id` de los campos que cambiaron de posición (sin valores).
- Idempotente: repetir el mismo orden responde `200` sin cambios visibles.

### 4.5 Respuesta

```json
{ "status": "ok", "fields": [ { "campo_id": "uuid-B", "orden": 1 }, { "campo_id": "uuid-A", "orden": 2 }, { "campo_id": "uuid-C", "orden": 3 } ], "view": { "status": "none" } }
```

Error: `400` forma/orden (con `errors` por `campo_id` cuando aplique) y `409 field_set_mismatch` con `{ "missing": [...], "unknown": [...] }`. Nunca se escribe nada parcial.

## 5. Compatibilidad y migración

| Tema | Decisión |
|---|---|
| `POST /fields` y `PUT /fields/{campo_id}` | **Se conservan sin cambios** (los usa la importación, la edición de un campo y el constructor actual). La edición individual sigue validando `orden` único |
| Despliegue | Primero el backend con los endpoints nuevos y sus tests; después el frontend. Mientras el backend no los tenga, el constructor sigue con el guardado secuencial |
| Transición del frontend | Si `POST /fields/batch` responde 404/405, el constructor usa el guardado secuencial actual (solo durante la transición) |
| Campo "Orden" manual | Sigue existiendo en la edición individual hasta que el reordenamiento por arrastre esté integrado; entonces se oculta |
| Catálogos existentes | Sin migración de esquema: no hay columnas nuevas. El primer reordenamiento normaliza `orden` a `1..n` |
| Calculados | Las fórmulas guardadas no cambian de formato |

## 6. Riesgos

| Riesgo | Mitigación |
|---|---|
| Divergencia entre las reglas del frontend y las del backend | El backend manda; el frontend solo adelanta feedback. Pruebas del frontend leen `sql_identifiers.py` y comparan expresión, reservados y mensajes; los códigos estables de `errors` evitan depender del texto |
| Carrera entre la validación y la escritura (BigQuery sin UNIQUE) | `INSERT ... WHERE NOT EXISTS` en la misma sentencia y comprobación de filas afectadas (§3.4); en el reorden, filas afectadas = `n` |
| Vista `__calc` desactualizada tras confirmar la metadata | Ya existe el estado "vista pendiente" y la guarda de estructura; el lote lo informa en `view.status` |
| Dos personas reordenando a la vez | El conjunto completo detecta altas y bajas (409). El último en escribir gana en el orden relativo; decisión abierta: `expected_order` opcional (§7) |
| Lotes grandes | Tope de 50 campos por lote; una sola sentencia DML (menos cuota que `n` sentencias) |

## 7. Decisiones pendientes (antes de implementar)

1. **Tope del lote** (propuesto: 50) y del reorden (500).
2. **Orden estricto `1..n`** en el reorden (propuesto) frente a aceptar cualquier conjunto de enteros únicos.
3. **Referencias**: prefijo `client:` dentro de `{"field": ...}` (propuesto) frente a una clave propia.
4. **Control de concurrencia del reorden**: agregar `expected_order` (la lista de `campo_id` en el orden que vio el cliente) para devolver `409 order_changed` si otra persona reordenó antes.
5. **Código de éxito** `200` (propuesto, compatible) o `201`.
6. **Eventos de auditoría**: nombres `CREATE_FIELDS_BATCH` y `REORDER_FIELDS`, y si se conserva un `CREATE_FIELD` por campo.
7. **Código estable en `errors`**: si se adopta para el `POST` individual en una fase posterior (hoy el frontend asocia el error por su texto).

## 8. Plan de implementación sugerido

| Paso | Contenido |
|---|---|
| D | Backend: `POST /fields/batch` y `PUT /fields/order` con tests (validación completa, conflictos, referencias, carrera simulada, vista pendiente, auditoría, permisos). Sin integrar el frontend |
| E | Frontend: guardado por lote en el constructor (`saveRows` pasa a enviar un lote y mapear `errors` por `client_id`), con el respaldo secuencial en la transición |
| F | Frontend: arrastre para reordenar (con alternativa por teclado) usando el endpoint de orden |

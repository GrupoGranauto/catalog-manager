# Unicidad atómica de la identidad de un catálogo (crear / reactivar)

> **Estado: IMPLEMENTADO LOCALMENTE (rama `fix/catalog-concurrent-uniqueness`); sin push ni deploy.** Código: `backend/app/services/catalog_identity.py`, `catalog_service.create_catalog` / `reactivate_catalog`.
> Migración previa obligatoria antes de desplegar: `scripts/migrate_catalog_identity_control.py` (crea `catalog_identity_control` con su fila única). Pruebas: `backend/tests/test_catalog_identity.py` y la prueba DEV real (§7).

## 1. El problema (reproducido en DEV antes de corregirlo)

`create_catalog` hacía **comprobar → insertar** (un `SELECT` de nombre/tabla y, más tarde, dos `INSERT` sueltos). BigQuery no tiene restricciones `UNIQUE` y los `INSERT` concurrentes **no entran en conflicto**, así
que N peticiones simultáneas pasaban la comprobación a la vez y todas insertaban. La guarda del frontend (`useSubmitGuard`) solo protege a un mismo cliente: no cubre dos pestañas, dos usuarios, reintentos ni varios workers.

Reproducción (DEV, `catalog_manager_dev`, organización sintética, procesos independientes que salen en el mismo instante; el servicio REAL de creación; mismo nombre y misma tabla):

| N | corridas | éxitos por corrida | filas de metadata | filas de control | eventos de auditoría (ruta, N=5) |
|---:|---:|---|---|---|---|
| 2 | 3 | 2, 2, 2 | 2, 2, 2 | 2, 2, 2 | – |
| 5 | 3 | 5, 5, 5 | 5, 5, 5 | 5, 5, 5 | 5 (uno por petición «exitosa») |
| 10 | 3 | 10, 10, 10 | 10, 10, 10 | 10, 10, 10 | – |

10 de 10 corridas con duplicados (100 %). Consecuencia adicional: al crear la tabla física de cada duplicado, solo una podía quedarse con la tabla (`UnmanagedTableError`): el resto quedaba como **metadata huérfana**.

## 2. Clave de unicidad

| Clave | Definición | Alcance | Origen |
|---|---|---|---|
| **K1 nombre** | `(organizacion_id, LOWER(nombre))` | catálogos **activos** | regla que ya existía |
| **K2 tabla** | `(organizacion_id, LOWER(tabla_bigquery))` | catálogos **activos** | regla que ya existía |
| **K3 física** | `(proyecto_bigquery, dataset_bigquery, LOWER(tabla_bigquery))` | **todas** las filas de `catalogos` (activas o inactivas, de cualquier organización) | **nueva** |

* El **dataset es configurable** (D7–D16): K3 usa el `proyecto_bigquery`/`dataset_bigquery` ya resueltos y guardados, nunca una constante ni `raw_catalogos`. K1/K2 se mantienen por organización, como siempre (no se afloja nada).
* K3 existe porque dos filas de metadata no pueden apuntar a la misma tabla física (varias organizaciones comparten dataset, p. ej. `base-maestra-gn`). Un catálogo **inactivo** conserva su tabla; uno con eliminación **pendiente o en curso**
  (`borrado_solicitado` / `borrado_estado`) sigue ocupando su identidad hasta que su fila principal se borra, al **final** de la eliminación (A-28). Una identidad en eliminación nunca se puede «recrear».
* Filas heredadas con `proyecto_bigquery`/`dataset_bigquery` nulos no participan en K3 (la comparación con NULL no coincide): quedan fuera hasta migrarlas.

## 3. Mecanismos evaluados

| Opción | Resultado | Decisión |
|---|---|---|
| `INSERT … WHERE NOT EXISTS` / comprobar → insertar | Los `INSERT` concurrentes no entran en conflicto: **race reproducido (§1)** | descartada |
| **D. `MERGE` que solo inserta** | Medido en DEV (docs/catalog-field-batch-concurrency-dev-test.md, ronda 1): **20 de 20 con duplicado** | descartada |
| `DELETE … WHERE FALSE` como bloqueo | Medido en la misma ronda: **refutado** (no modifica filas, no es conflicto) | descartada |
| **C. Tabla de reservas** (una fila por clave, con TTL) | Insertar la reserva es otro `INSERT`: no es atómico; exige limpieza/TTL y recuperación de reservas abandonadas | descartada |
| **A. Reserva persistida** antes de la tabla física | Mismo problema de atomicidad del `INSERT` + estados intermedios visibles | descartada |
| **Transacción con UPDATE de una fila de control** (la elegida) | Validada en DEV para las altas de campos (rondas 2–3: 0 duplicados en todos los casos, aborto garantizado de una transacción con instantánea antigua); no deja **nada que limpiar** (ninguna reserva persiste: la «reserva» es la propia transacción) | **elegida** |
| `threading.Lock`, mutex, estado global, solo frontend | No protege varias instancias/workers | prohibida; hay una prueba de código fuente |

## 4. Mecanismo

Una **transacción de BigQuery** (un solo job de script) con este orden **obligatorio**:

1. `UPDATE catalog_identity_control SET version = version + 1 … WHERE scope = 'catalogs'` — fila **real** y única (`@@row_count != 1` → `CATALOG_IDENTITY_CONTROL_MISSING`, 500, nada escrito; no se crea de forma perezosa). BigQuery
   **aborta** a cualquier transacción que intente modificar esa tabla después de que otra la modificó (instantánea antigua) o mientras otra la está modificando; también aborta el `COMMIT` del que pierde (gana el primero que confirma).
2. `INSERT` de la fila de control de campos del catálogo (la fila principal va después; todo se revierte junto).
3. **Comprobar e insertar en UNA sola sentencia**, ya con el control tomado: `INSERT INTO catalogos (…) SELECT … FROM (SELECT 1) WHERE NOT EXISTS (K1 o K2 o K3)`. Si no inserta (`@@row_count != 1`) se clasifica qué clave chocó
   (`CASE … LOGICAL_OR` en K1, K2, K3) y se hace `RAISE` → `CATALOG_NAME_EXISTS` / `CATALOG_TABLE_EXISTS` / `CATALOG_PHYSICAL_TABLE_TAKEN`. (Un `NOT EXISTS` sin el control no es atómico: es el defecto original; aquí solo vale porque va **después** del control y dentro de la transacción.)
4. `COMMIT`. Cualquier fallo (incluidos los `RAISE`) revierte la transacción: **no queda nada a medias** (ni siquiera la fila de control de campos, que antes podía quedar huérfana).

Los conflictos de BigQuery son **por tabla**, no por fila (medido: «GLOBAL TABLE LOCK»): una sola fila de control sirve también para K3 **entre organizaciones**.

`reactivate_catalog` pasa por el **mismo** control: antes reactivaba sin comprobar nada y podía dejar dos catálogos activos con el mismo nombre/tabla. Ahora, en una transacción: control → el nombre y la tabla del catálogo a reactivar no están en uso por otro catálogo
**activo** de su organización → `UPDATE` (con las mismas guardas `activo = FALSE AND borrado_estado IS NULL`) → `COMMIT`. K3 no aplica (la fila ya está contada).

## 5. Flujo, fallos y compensación

```
validar petición (tipo, vigencia, identificadores, dataset)            -- sin efectos
precheck rápido (1 SELECT, NO autoritativo)  -> 409 si ya choca        -- corta duplicados evidentes y evita tocar el FTPS
assert_table_name_free (la tabla fisica no existe aun)
carpeta de imágenes (FTPS) si aplica
TRANSACCIÓN  control -> K1/K2/K3 -> INSERT control de campos -> INSERT catálogo -> COMMIT    <-- la garantía
campos por defecto (nombre de imagen / FOTO) si aplica
auditoría (ruta) -> respuesta
```

| Fallo | Qué ocurre |
|---|---|
| Pierde la carrera (BigQuery aborta) | Se **reintenta** hasta 6 veces con espera y *jitter*; antes de cada reintento una lectura previa corta de inmediato a quien ya tiene la identidad tomada (`409 CATALOG_NAME_EXISTS`…). Agotados: `409 CATALOG_CREATION_BUSY` (reintentar). Una petición legítima de **otra** identidad normalmente solo espera su turno; con muchas simultáneas puede agotar los intentos y recibir `CATALOG_CREATION_BUSY` (nunca un duplicado). |
| Identidad ya tomada (secuencial o concurrente) | `409 {code, message}` estable; sin escritura; sin evento de auditoría de éxito. |
| Falla la transacción por cualquier otra causa | Nada escrito. La carpeta que creó **esta** operación se retira si está vacía **y ningún catálogo la referencia** (el ganador pudo reutilizarla). |
| Metadata confirmada y fallan los campos por defecto | `_discard_fresh_catalog` borra campos, fila de control y fila principal (la principal **al final**, como A-28) y la carpeta; se registra si la compensación falla y se propaga el error original. |
| Tabla física | Se crea después y por separado (`create-table`): K3 garantiza que solo UN catálogo pueda reclamar esa tabla, así que dos `CREATE TABLE` concurrentes solo pueden venir del **mismo** catálogo (idempotente) y nunca queda metadata huérfana por una tabla ajena. |
| Timeout del cliente con el backend terminado | El reintento recibe `409 CATALOG_NAME_EXISTS` (consistente); la interfaz refresca y ve el catálogo. |
| El proceso muere a mitad | Transacción atómica: nada en la metadata. Solo puede quedar una carpeta vacía del FTPS, que el reintento **reutiliza** (comportamiento previo, no nuevo). **No hay reservas abandonadas** que detectar ni TTL que mantener. |

**Idempotency key / operation id: no se añade.** La unicidad atómica ya resuelve el caso y el reintento de la misma operación devuelve un error consistente; una clave de idempotencia exigiría almacenamiento persistente y cambios en el frontend sin aportar garantía adicional.

## 6. Contrato de errores

`409` con `detail = {"code", "message"}` (el frontend ya interpreta este formato con `parseApiError`; los mensajes de nombre y tabla son los de siempre):

| `code` | HTTP | Cuándo |
|---|---:|---|
| `CATALOG_NAME_EXISTS` | 409 | K1 |
| `CATALOG_TABLE_EXISTS` | 409 | K2 |
| `CATALOG_PHYSICAL_TABLE_TAKEN` | 409 | K3 (el mensaje no nombra la organización ni el catálogo que ocupa la tabla) |
| `CATALOG_CREATION_BUSY` | 409 | otra operación sobre catálogos en curso; reintentar |
| `CATALOG_IDENTITY_CONTROL_MISSING` | 500 | falta (o está duplicada) la fila de control: migración sin aplicar |

Nunca 500 por una carrera, ni error bruto de BigQuery, ni SQL.

## 7. Verificación

**Pruebas unitarias** (`backend/tests/test_catalog_identity.py`, 49 + 8 de la migración): contrato del script (orden, predicados, sin `MERGE` ni `DELETE … WHERE FALSE`, el `NOT EXISTS` solo después del control), errores estables, K1/K2/K3, inactivos y eliminación pendiente, reintentos, fila de control ausente o duplicada, compensación
(carpeta, catálogo recién creado, compensación fallida), reactivación, y **concurrencia con hilos reales** (N = 2, 5, 10; misma identidad, mismo nombre, misma tabla, organizaciones distintas con la misma tabla física; decenas de semillas y abortos reales del modelo) con la ruta y su auditoría. Las pruebas concurrentes usan `identity_world.py`, un
BigQuery **simulado** con la semántica transaccional medida en DEV: la coordinación vive en ese almacenamiento simulado y el servicio no tiene candados ni estado compartido (lo comprueba una prueba de código fuente). Es un modelo, no una demostración: la demostración es la de DEV real.

**DEV real** (`catalog_manager_dev`, identidad `bdccenter@grupogranauto.mx`; PROCESOS independientes que arrancan en el mismo instante, sin memoria compartida; datos sintéticos `zz_*`):

| Caso | Corridas | Resultado |
|---|---:|---|
| Antes (código anterior), misma identidad N = 2 / 5 / 10 | 3 + 3 + 3 | **10 de 10 con duplicados** (todas las N «exitosas»; N filas) |
| Misma identidad N = 2 | 3 | 1 éxito + 1 `CATALOG_NAME_EXISTS`; 1 fila |
| Misma identidad N = 5 | 5 | 1 éxito + 4 `CATALOG_NAME_EXISTS`; 1 fila |
| Misma identidad N = 10 | 3 | 1 éxito + 9 `CATALOG_NAME_EXISTS`; 1 fila |
| Misma identidad N = 5 por la **ruta** (con auditoría contada) | 1 | 1 éxito, **1 evento de auditoría**, 4 conflictos |
| Mismo nombre, tablas distintas N = 5 | 1 | 1 éxito + 4 `CATALOG_NAME_EXISTS` |
| Misma tabla, nombres distintos N = 5 | 1 | 1 éxito + 4 `CATALOG_TABLE_EXISTS` |
| **Dos organizaciones**, misma tabla física N = 2 / 5 / 10 (K3) | 2 + 2 + 2 | siempre **1 éxito**; el resto `CATALOG_TABLE_EXISTS` (misma organización) o `CATALOG_PHYSICAL_TABLE_TAKEN` (la otra) |
| Identidades **distintas** N = 2 | 3 | las 2 terminan (se serializan, ≈ 8 s de diferencia) |
| Identidades distintas N = 5 / N = 10 | 2 / 1 | 4 de 5 y 5 de 10 terminan; el resto `409 CATALOG_CREATION_BUSY` (reintentar); nunca duplicados |
| Desactivar libera el nombre; reactivar con el nombre en uso | 1 | `409 CATALOG_NAME_EXISTS`; el viejo sigue inactivo; la tabla física del inactivo sigue ocupada (`CATALOG_PHYSICAL_TABLE_TAKEN`) |
| Carrera reactivar vs. crear el mismo nombre | 5 | siempre **exactamente 1 activo** |
| Tabla física del ganador + segunda identidad sobre la misma tabla | 1 | **1 tabla física**; la segunda: `409` |

Residuos tras todas las pruebas: catálogos `zz_` = 0, campos huérfanos = 0, filas de control de campos huérfanas = 0, tablas/vistas `zz_` = 0, organización sintética = 0. (Auditoría: se contó con un doble que no escribe; no se escribió ningún evento en la tabla de auditoría.)

**Costo** (PERF-1 / DEV, creación aislada, mediana de 4): código anterior **≈ 7,7 s** (SELECT + 2 `INSERT`); transacción con 3 comprobaciones separadas ≈ 12,3 s (descartada); **transacción final ≈ 10,0 s (+2,3 s, ≈ +30 %)**. Crear catálogos es raro y el coste compra la garantía. El camino del perdedor es más corto que el del ganador (la lectura previa lo corta).
Límite conocido: los conflictos de BigQuery son por tabla, así que creaciones **simultáneas de identidades distintas** se serializan (≈ 5 s de sección crítica cada una); con 6 intentos (≈ 30–35 s) terminan unas 4–5; las demás reciben `CATALOG_CREATION_BUSY` y deben reintentar.

## 8. Operación y despliegue

1. **Antes de desplegar**: ejecutar `scripts/migrate_catalog_identity_control.py --environment production --allow-production --apply` (idempotente; el código anterior ignora la tabla). Sin ella, crear/reactivar responde `CATALOG_IDENTITY_CONTROL_MISSING` (500) y no escribe nada.
2. Rollback: revertir el código; la tabla `catalog_identity_control` es inocua si se deja.
3. Riesgos conocidos: coste (una transacción por creación/reactivación; ver medición), conflictos por tabla (creaciones simultáneas de **distintas** identidades se serializan con reintentos), unicidad de la carpeta de imágenes (la comprobación de `FOLDER_ALREADY_ASSIGNED` sigue siendo comprobar → crear, fuera de este alcance).

# Prueba controlada en DEV: concurrencia y sintaxis real del batch de campos

> **Estado: PREPARADA, NO EJECUTADA.** Nada de este documento se ha corrido contra BigQuery. Requiere **autorización expresa** del responsable antes de ejecutarse.
> Objetivo: confirmar, en un recurso aislado de DEV, lo que hoy solo está **NOT VERIFIED**: la sintaxis del script transaccional de `POST /catalogs/{id}/fields/batch` y su comportamiento
> concurrente real. Diseño y razonamiento: [`catalog-field-batch-and-reorder.md`](catalog-field-batch-and-reorder.md) §2.4 y §6.

## 1. Qué se quiere comprobar

| # | Pregunta | Por qué importa |
|---|---|---|
| Q1 | ¿El script (`BEGIN TRANSACTION`, `DELETE ... WHERE FALSE`, `IF (SELECT ...) THEN RAISE ... END IF`, `INSERT ... SELECT ... FROM UNNEST(@rows)`, `@@row_count`, `COMMIT`) es **válido** y los parámetros `ARRAY<STRUCT<...>>` funcionan dentro de un script? | Si no compila, el endpoint falla siempre |
| Q2 | ¿`DELETE ... WHERE FALSE` **adquiere el bloqueo** de la tabla? Dos scripts simultáneos: ¿falla uno de inmediato? | Es la base de la exclusión |
| Q3 | ¿**Exactamente qué** error devuelve el que pierde (clase de excepción y texto)? | `_is_structure_conflict` clasifica por fragmentos del texto |
| Q4 | Con el **mismo** nombre a la vez: ¿queda un solo campo? ¿Y con nombres **distintos**? | Es el caso que motivó el cambio |
| Q5 | ¿El `RAISE` revierte todo (cero filas) y el mensaje contiene `FIELD_BATCH_CONFLICT` / `FIELD_BATCH_ROWS`? | Rollback automático sin manejador `EXCEPTION` |
| Q6 | ¿Un `INSERT` suelto (el alta individual) **no** es bloqueado por la transacción? | Confirma el límite conocido |
| Q7 | ¿Qué hace un `UPDATE` suelto (el reorden) mientras una transacción tiene el bloqueo: espera, se encola o falla? | Hoy no está documentado |
| Q8 | ¿Cuánto tarda el script y cuántos 409 «espurios» ocurren con lotes distintos en paralelo? | Decide si hace falta un reintento controlado |

## 2. Reglas de seguridad (obligatorias)

- **Solo DEV.** Proyecto `base-maestra-gn` (compartido, no hay proyecto DEV), dataset **`catalog_manager_dev`**. **Prohibido** tocar `catalog_manager` (PROD) o cualquier dataset de catálogos. El procedimiento verifica por código que el script
  resultante **no menciona** `catalog_manager.` antes de enviarlo.
- **Identidad:** `bdccenter@grupogranauto.mx` (ADC / `gcloud auth login`). No usar cuentas personales ni claves de cuentas de servicio.
- **Recurso aislado:** una **tabla temporal propia** `zz_campos_conc_<aaaammddhhmm>` creada con el esquema de `catalogos_campos` y **expiración automática a 1 día**. No se escribe en `catalogos_campos` real, ni siquiera de DEV.
- **Datos sintéticos:** `campo_id` = UUID nuevos; `catalogo_id` = un UUID sintético (no corresponde a ningún catálogo); nombres con prefijo `ZZ_CONC_`. Nada de datos reales.
- **Presupuesto:** `maximum_bytes_billed` de 100 MiB por job (tabla de pocas filas); etiqueta `purpose = field-batch-concurrency-test`.
- **Sin efectos colaterales:** no se llama a la API de Catalog Manager, no se escribe auditoría, no se tocan Firebase, FTP ni Coolify.
- **Limpieza al final**, aunque algo falle (`finally`), y verificación de que la tabla ya no existe.
- **Registrar** todo resultado (clase y texto exactos de los errores, tiempos, conteos) en el informe de la prueba y en Notion.

## 3. Preparación (sin ejecutar)

1. Confirmar con el responsable la autorización y la ventana.
2. `gcloud auth list` → cuenta activa `bdccenter@grupogranauto.mx`; `gcloud config get-value project` → `base-maestra-gn`.
3. Entorno: `ENVIRONMENT=development` (la guardia de A-21 solo admite `catalog_manager_dev` y `raw_catalogos_dev` en DEV).
4. Crear la tabla temporal:

```sql
CREATE TABLE `base-maestra-gn.catalog_manager_dev.zz_campos_conc_202611091200`
LIKE `base-maestra-gn.catalog_manager_dev.catalogos_campos`
OPTIONS (expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 1 DAY),
         labels = [("purpose", "field-batch-concurrency-test")]);
```

   Si `catalogos_campos` de DEV no tiene la columna `calculo`, la prueba usa el script sin ella (igual que el servicio).

5. **Obtener el script EXACTO del servicio** (sin red, con el doble de pruebas). Así la prueba no depende de una copia del SQL:

```python
# desde la raíz del repositorio; no toca BigQuery (ENVIRONMENT=test)
import os, sys, unittest
os.environ["ENVIRONMENT"] = "test"
sys.path[:0] = ["backend", "backend/tests"]
import fields_world as fw

case = unittest.TestCase()
client = fw.install(case)
fw.catalog_service.create_catalog_fields_batch(fw.CAT, {"fields": [
    {"client_id": "c1", "nombre_campo": "ZZ_CONC_X", "etiqueta": "x", "tipo": "STRING"}]})

SCRIPT = client.scripts[0]                              # SQL original, con saltos de línea y comentarios
PARAMS = list(client.calls[0][2].values())              # parámetros reales del servicio (rows, catalogo_id, total)
case.doCleanups()
```

6. Sustituir la tabla y **comprobar que no queda ninguna referencia a PROD**:

```python
PROD = "`base-maestra-gn.catalog_manager.catalogos_campos`"
TEST = "`base-maestra-gn.catalog_manager_dev.zz_campos_conc_202611091200`"
sql = SCRIPT.replace(PROD, TEST)
assert ".catalog_manager.catalogos_campos" not in sql and sql.count(TEST) == 3      # DELETE, SELECT COUNT, INSERT
```

## 4. Casos de prueba

Cada caso se ejecuta con `bigquery.Client(project="base-maestra-gn")` (ADC `bdccenter`) usando `QueryJobConfig(query_parameters=..., labels=..., maximum_bytes_billed=100 * 2**20)` y `client.query(sql, job_config=...).result()`.
Para armar los lotes se reutiliza la construcción de parámetros del servicio (`rows` con `campo_id` UUID nuevos, `catalogo_id` sintético y `total` = número de filas).

| Caso | Procedimiento | Resultado esperado | Si no ocurre |
|---|---|---|---|
| **A. Sintaxis** | Un lote de 3 filas, solo. Después `SELECT COUNT(*)` en la tabla temporal | El script termina; 3 filas; sin error | Q1 falla: corregir el SQL antes de seguir |
| **B. Conflicto lógico** | Repetir **el mismo** lote | Error cuyo texto contiene `FIELD_BATCH_CONFLICT`; **0 filas nuevas** (rollback). Registrar clase y texto exactos | Q5/Q3: ajustar `_is_structure_conflict` |
| **C. Mismo nombre, simultáneo** | Dos hilos (o procesos) lanzan a la vez un lote con `ZZ_CONC_X`. Repetir **20 veces** con nombres nuevos y una barrera de sincronización | En cada iteración: **exactamente un** éxito y un fallo; **un solo** `ZZ_CONC_X`. Registrar el error del perdedor (¿`concurrent update`, `FIELD_BATCH_CONFLICT`?) | Si en alguna iteración quedan **2** filas: el bloqueo no excluye; **no usar este mecanismo** (ver §6) |
| **D. Nombres distintos, simultáneo** | Igual que C con `ZZ_CONC_A` / `ZZ_CONC_B` | Registrar cuántas veces falla uno (se espera uno de cada par) y el error | Si ambos tienen éxito siempre: documentar (mejor de lo esperado) |
| **E. Rollback tras el INSERT** | Variante del script con `RAISE USING MESSAGE = 'x';` justo antes de `COMMIT` | 0 filas persistidas | Q5: el rollback automático no basta; considerar un manejador `EXCEPTION` |
| **F. Cifra de filas** | Variante con `total` distinto del real (p. ej. `@total` = n+1) | `FIELD_BATCH_ROWS`, 0 filas | Ajustar la verificación |
| **G. `INSERT` suelto vs. bloqueo** | Hilo 1: transacción que toma el bloqueo y espera (`SELECT COUNT(*) FROM UNNEST(GENERATE_ARRAY(1, 200000000))` antes del `COMMIT`). Hilo 2: `INSERT` plano de una fila durante la espera | El `INSERT` plano **no se bloquea** (confirma el límite conocido) | Si se bloquea o falla: el límite es menor del documentado; actualizar §6 |
| **H. `UPDATE` suelto vs. bloqueo** | Igual que G, pero hilo 2 ejecuta un `UPDATE` de una fila de la tabla temporal | **Registrar**: ¿espera hasta el `COMMIT`, se encola, falla? ¿con qué error? | Cierra Q7 |
| **I. Aborto entre BEGIN y bloqueo** | Hilo 1: transacción con una espera **antes** del `DELETE ... WHERE FALSE`. Hilo 2 confirma un lote en ese intervalo | Hilo 1 aborta con `concurrent update` aunque no haya conflicto lógico | Documentar el comportamiento real |
| **J. Rendimiento** | Tiempo del script con 1, 10 y 100 filas; repetir 10 veces | Registrar mediana y máximo | Decide si el 409 por bloqueo molesta en uso real |

Notas de implementación para los casos concurrentes: usar `threading.Barrier` para arrancar a la vez; cada hilo con su propio `bigquery.Client`; capturar `type(error).__name__` y `str(error)` del perdedor; **no reintentar** (se mide el comportamiento sin reintentos).

## 5. Criterios de aceptación

El mecanismo se considera **verificado** solo si, en DEV:

1. A y E pasan (script válido; rollback efectivo).
2. En C, las 20 iteraciones terminan con **exactamente una** fila por nombre y **un** perdedor con error clasificable como conflicto por `_is_structure_conflict`.
3. B, E y F dejan **cero** filas nuevas.
4. G, H e I están **documentados** con el comportamiento real (sean cuales sean).
5. La tabla temporal se elimina y se verifica.

## 6. Si el resultado no es el esperado

| Hallazgo | Acción |
|---|---|
| El script no compila (Q1) | Corregir sintaxis/parámetros; repetir A |
| C deja dos filas (el bloqueo no excluye) | **No** cerrar el endpoint batch. Alternativas a evaluar: una fila «cerrojo» en una tabla de control actualizada con `UPDATE` condicional (los `UPDATE` sí entran en conflicto), o serializar las altas de campos en la aplicación; **no** sustituir por `MERGE` sin demostrar que se serializa |
| El error del perdedor no coincide con los fragmentos de `_is_structure_conflict` | Añadir el texto/clase real a la clasificación (con su prueba) |
| Demasiados 409 por lotes de catálogos distintos | Evaluar un reintento controlado (una vez, retardo corto con jitter) |
| H muestra que el `UPDATE` falla durante el bloqueo | Documentar y evaluar que el reorden reintente una vez o responda 409 |

## 7. Limpieza y registro

```sql
DROP TABLE IF EXISTS `base-maestra-gn.catalog_manager_dev.zz_campos_conc_202611091200`;
```

Verificar con `SELECT table_name FROM catalog_manager_dev.INFORMATION_SCHEMA.TABLES WHERE table_name LIKE 'zz_campos_conc_%'` (debe estar vacío). Guardar el informe (resultados de A–J, errores exactos, tiempos) y actualizar
[`catalog-field-batch-and-reorder.md`](catalog-field-batch-and-reorder.md) §6 y §9 y la tarea de Notion con el resultado real: pasa de **NOT VERIFIED** a **VERIFIED (DEV, <fecha>)** o a la corrección que corresponda.

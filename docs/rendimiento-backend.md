# Rendimiento del backend: instrumentación de latencia (PERF-1)

PERF-1 **solo mide**. No optimiza, no cachea, no cambia consultas, esquemas ni contratos HTTP. Su objetivo es responder con evidencia dónde se gastan los segundos antes de decidir qué optimizar (PERF-2).

## Qué se mide

Cada petición HTTP lleva un acumulador (`app/utils/perf.py`, en un `contextvar`) que registra intervalos con `time.perf_counter()` (reloj monotónico). Las rutas `def` corren en el threadpool de anyio, que copia el contexto, así que todas escriben en el mismo acumulador. No hay consultas extra, ni escrituras de auditoría, ni métricas externas.

| Categoría | Qué cubre |
|---|---|
| `total` / `duration_ms` | Desde que entra al middleware hasta el último byte de la respuesta (en `Server-Timing`, hasta el inicio de la respuesta). |
| `auth` | Verificación del token, búsqueda del usuario, roles, grants y la resolución del catálogo/organización al autorizar (`authorize_catalog_lookup`). **Incluye** las consultas BigQuery que haga. |
| `bigquery` | Cada consulta SQL (envío del job, espera de `result()`, descarga de la primera página al iterar las filas) y las llamadas `get_table` / `get_dataset` / `delete_table`. |
| `storage` | FTPS (conexión completa AUTH TLS + login + PROT P, listados, existencia, descarga del logo) y GCS (`_request`). |
| `app` | `total` − unión de los intervalos anteriores (la unión evita contar dos veces lo que se solapa). |

Por consulta BigQuery se guarda: nombre lógico (`metadata-read`, `count-records`, `list-records`, `record-insert`, `dml`…), destino (`metadata` o `data`), `submit_ms`, `wait_ms`, `rows_ms`, `bq_server_ms` (`ended − started` del job), `bytes_processed`, `cache_hit` de BigQuery, éxito/error y dos huellas del SQL (forma y exacta; hash de 10 caracteres). El SQL nunca se guarda.

También se cuentan los aciertos y fallos de `user_cache` y de `metadata_cache`.

## Qué NO se registra

Tokens, cookies, cabeceras `Authorization`, secretos, SQL completo, valores de parámetros, nombres de datasets o tablas, correos ni ids de registros. La ruta del log es la **plantilla** (`/catalogs/{catalog_id}/records`), nunca la URL real. Hay tests que lo comprueban.

## Salidas

1. **Log estructurado** (siempre que `PERF_TIMING_ENABLED=true`, valor por omisión), logger `app.perf`, una línea JSON por petición:

   ```json
   {"event":"request_timing","request_id":"…","method":"GET","path":"/catalogs/{catalog_id}/records","status":200,
    "ttfb_ms":…,"duration_ms":…,"auth_ms":…,"bigquery_ms":…,"storage_ms":…,"app_ms":…,
    "bigquery_queries":…,"bigquery_repeated_queries":…,"bigquery_cache_hits":…,"bigquery_bytes_processed":…,
    "bigquery_errors":…,"storage_calls":…,"cache":{"user_hit":…,"user_miss":…,"metadata_hit":…,"metadata_miss":…}}
   ```

   `PERF_LOG_OPERATIONS=true` añade `operations` (detalle por consulta/llamada, máx. 200). Reutiliza el `request_id` existente (`X-Request-ID`).

2. **`Server-Timing`** (opt-in, `PERF_SERVER_TIMING=true`, apagado por omisión):
   `total;dur=…, auth;dur=…, bq;dur=…, storage;dur=…, app;dur=…, bqn;desc="<nº consultas>"`.
   Solo nombres fijos y milisegundos: sin SQL, datasets, ids ni secretos. Se añade `Timing-Allow-Origin` únicamente cuando el `Origin` está en `CORS_ORIGINS`, para que el navegador (Resource Timing) pueda leer las cifras de la API entre orígenes. Un origen ajeno no recibe `Timing-Allow-Origin`.

El middleware (`app/utils/timing_middleware.py`) va por dentro de `RequestIdMiddleware` y por fuera de CORS. No cambia códigos de estado, cuerpos, autenticación ni contratos; si medir falla, la petición sigue.

## Sobrecosto

Medido con 300 peticiones ASGI a una ruta trivial: 0,79 ms sin instrumentación frente a 0,84 ms con ella (≈ 0,04 ms por petición). Cada consulta añade una huella SQL y unas pocas operaciones de reloj.

## Cómo medir

```bash
PERF_SERVER_TIMING=true PERF_LOG_OPERATIONS=true  # en el entorno del backend
```

En el navegador: pestaña Network → Timing → *Server Timing*, o `performance.getEntriesByType("resource")[i].serverTiming`. Un `POST` cualquiera vacía `metadata_cache` (middleware de escrituras): sirve para medir en frío.

## Resultados de la línea base (DEV, 2026-11-13)

Condiciones: backend real contra DEV (`catalog_manager_dev`) arrancado en el equipo de desarrollo, con la dependencia `get_current_user` sustituida por un usuario sintético SUPER_ADMIN (no hay credenciales de Firebase). Catálogo sintético `ZZ PERF1` (2 campos, 25 registros), ya eliminado. 8 muestras por endpoint y estado de caché. Valores en ms, mediana (mín–máx).

**Limitación importante:** la latencia hacia BigQuery desde el equipo de desarrollo no es la del servidor de producción (Coolify). Los **porcentajes y el número de viajes** son transferibles; los milisegundos absolutos de producción se leerán con esta misma instrumentación una vez desplegada. Tampoco se pudo medir FTPS en DEV (el FTP de DEV rechaza la conexión), ni el tiempo de verificación del token de Firebase (autenticación sustituida).

### En frío (`metadata_cache` vacía)

| Endpoint | Total | Auth¹ | BigQuery | Storage | App | Nº BQ |
|---|---|---|---|---|---|---|
| `/health` | 1 (1–2) | 0 | 0 | 0 | 1 | 0 |
| `/organizations` | 978 (897–1062) | 0 | 974 | 0 | 5 | 1 |
| `/organizations/{id}/logo` (404 sin logo) | 1020 (886–1304) | 0 | 1015 | 0 | 5 | 1 |
| `/catalogs?organization_id` | 1229 (826–2630) | 0 | 1224 | 0 | 6 | 1 |
| `/catalogs/{id}` | 1034 (864–1447) | 1026 | 1025 | 0 | 4 | 1 |
| `/catalogs/{id}/schema` | 2032 (1815–2088) | 1032 | 2024 | 0 | 6 | 2 |
| `/catalogs/{id}/records` | 5231 (4999–5773) | 882 | 5220 | 0 | 12 | 7² |
| `/catalogs/{id}/table-status` | 3244 (3010–4195) | 955 | 3238 | 0 | 6 | 5² |
| `/images/…/exists` (400, catálogo sin imágenes) | 3027 (2759–3322) | 1004 | 3019 | 0 | 6 | 3 |
| `/admin/deletion-requests` | 983 (906–1102) | 0 | 977 | 0 | 6 | 1 |

¹ En esta columna `auth` es la resolución de catálogo→organización al autorizar (una consulta BigQuery ya contada en la columna BigQuery); la autenticación del token estaba sustituida. ² Incluye `get_table` (llamadas a la API, ~200 ms cada una).

### Con la caché de metadatos caliente (30 s)

| Endpoint | Total | Auth | BigQuery | Storage | App | Nº BQ |
|---|---|---|---|---|---|---|
| `/health` | 1 (1–18) | 0 | 0 | 0 | 1 | 0 |
| `/organizations` | 4 (1–1797)³ | 0 | 0 | 0 | 4 | 0 |
| `/organizations/{id}/logo` (404 sin logo) | 977 (935–1156) | 0 | 974 | 0 | 4 | 1 |
| `/catalogs?organization_id` | 5 (3–1095)³ | 0 | 0 | 0 | 5 | 0 |
| `/catalogs/{id}` | 4 (3–1121)³ | 0 | 0 | 0 | 4 | 0 |
| `/catalogs/{id}/schema` | 6 (2–982)³ | 0 | 0 | 0 | 6 | 0 |
| `/catalogs/{id}/records` | 2055 (1804–3968) | 0 | 2046 | 0 | 9 | 2 |
| `/catalogs/{id}/table-status` | 1391 (1251–2368) | 0 | 1384 | 0 | 6 | 3 |
| `/images/…/exists` (400) | 4 (1–1968)³ | 0 | 0 | 0 | 4 | 0 |
| `/admin/deletion-requests` | 986 (932–1062) | 0 | 976 | 0 | 7 | 1 |

³ El máximo es la primera muestra (caché vacía); la mediana es la caché caliente.

Los endpoints de metadatos bajan a 3–6 ms. Siguen costando lo mismo los que leen datos o consultan BigQuery sin caché: `/records` ≈ 2 050 (2 consultas: contar + listar), `/table-status` ≈ 1 390 (3 llamadas, no usa caché por diseño), `/organizations/{id}/logo` ≈ 980 y `/admin/deletion-requests` ≈ 990 (1 consulta cada uno, sin caché).

### Cómo se reparte el tiempo de UNA consulta BigQuery

Mediana sobre 193 consultas SQL en frío: **envío del job ≈ 434 ms, `result()` ≈ 259 ms, descarga de la primera página de filas ≈ 250 ms, tiempo de ejecución en el servidor de BigQuery ≈ 83 ms.** Es decir, ≈ 1 s por consulta de los cuales solo ≈ 8 % es cómputo de BigQuery; el resto son tres viajes de red (insertar el job, esperar el resultado, traer la página). Todas las consultas leídas son de 0 bytes facturados (cache de resultados de BigQuery o tablas pequeñas) y ninguna se repitió con el mismo SQL y parámetros.

### Autenticación (medición directa, 2 consultas)

`get_registered_user` + `get_user_roles` ≈ 1,3–1,4 s en frío (≈ 0,7 s por consulta). El token verificado se cachea 60 s en `user_cache`, por lo que solo se paga en la primera petición de cada ventana de 60 s.

## Respuestas de PERF-1

- **Endpoint más lento (frío):** `/catalogs/{id}/records`, ≈ 5,2 s con 7 llamadas seriales a BigQuery. Le sigue `/table-status` (≈ 3,2 s) y `/images/…/exists` (≈ 3,0 s + FTPS en producción).
- **Operación BigQuery dominante:** el viaje de red por consulta (envío ≈ 434 ms + espera ≈ 259 ms + primera página ≈ 250 ms), no el cómputo (≈ 83 ms) ni los bytes. Por nombre lógico, las lecturas de metadatos (`metadata-read`: catálogo, organización, campos) son el 79 % del tiempo acumulado.
- **Consultas repetidas:** 0 consultas SQL idénticas dentro de una petición (misma huella exacta). Lo que sí hay son **varias lecturas seriales equivalentes de metadatos** en frío: la tabla `catalogos` se lee dos veces (`get_catalog_organization_id`, para autorizar, y `get_catalog`, para el detalle) en `/catalogs/{id}`, `/schema`, `/records` e `/images/…/exists`; y `/records` hace además una lectura de campos y dos llamadas `get_table` a tablas **distintas** (`catalogos_campos`, para saber si existe la columna `calculo`, y la tabla física del catálogo). No es el mismo objeto leído dos veces.
- **Caché de metadatos (30 s):** `get_organization`, `get_catalog_organization_id`, `get_catalog`, `get_catalog_fields`, `table_exists` y la comprobación de la columna `calculo` están cacheados; por eso, en caliente, `/catalogs/{id}`, `/schema` y los listados de metadatos bajan a 3–6 ms. NO están cacheados, y por tanto pagan el viaje completo en cada petición: el conteo y la lista de registros (`/records` ≈ 2 s en caliente), `/table-status` (≈ 1,4 s, 3 llamadas; su propósito es leer el estado real), `/organizations/{id}/logo` (≈ 1 s, 1 consulta) y `/admin/deletion-requests` (≈ 1 s, 1 consulta). La caché se vacía entera tras cualquier petición que no sea GET/HEAD/OPTIONS, así que la proporción de peticiones en frío en producción depende de cuántas escrituras haya.
- **Serial vs. paralelo:** todo es serial (la unión de intervalos coincide con la suma). Contar y listar registros no se solapan.
- **Peso de GCS/FTP:** no medible en DEV. La instrumentación queda lista (`ftp_connect`, `ftp_list`, `ftp_exists_check`, `logo_locate`, `logo_download`, `gcs_*`). Las cifras de navegador de la auditoría previa (logo ≈ 2,6 s, `images/exists` 1,1–3,4 s) sugieren que el FTPS pesa en esos dos endpoints; hay que confirmarlo con `storage_ms` en producción. NOT VERIFIED.
- **Opciones para PERF-2 (propuesta original; la opción A ya está implementada tras la bandera, ver «PERF-2: lecturas de un solo viaje»; las demás siguen sin implementar):** reducir viajes seriales en la ruta de registros (conteo + lista), reducir lecturas de metadatos en frío (p. ej. una sola lectura de `catalogos`), y revisar qué lecturas sin caché de solo lectura admiten un TTL corto respetando la invalidación por escritura. Ninguna se ha implementado ni probado; la elección debe apoyarse en `request_timing` de producción.

## PERF-2: lecturas de un solo viaje (implementado tras la bandera `BQ_SINGLE_ROUND_TRIP_READS`, APAGADA por omisión)

Estado: implementación local validada en DEV; **no desplegada y bandera apagada en todos los entornos** hasta que se autorice (ver la sección «Implementación y resultados» más abajo). El texto de diseño que sigue se conserva como contexto.

## Diseño de PERF-2 (propuesta original)

**Problema.** Toda lectura de BigQuery del backend cuesta ≈ 1 s de latencia fija, de la que solo ≈ 83 ms (≈ 8 %) es ejecución en BigQuery. Los endpoints de datos encadenan de 1 a 7 de estas lecturas en serie (`/records`: 5,2 s en frío con 7 llamadas; 2,0 s en caliente con 2).

**Evidencia.** PERF-1 (tablas anteriores): envío ≈ 434 ms + espera ≈ 259 ms + primera página ≈ 250 ms por consulta. Experimento de solo lectura en DEV, mismo SQL, 15 repeticiones alternadas (fuera del repositorio): `query()` + `result()` + iterar filas = **1009 ms** de mediana (870–1298) frente a `query_and_wait()` = **454 ms** (380–549), un 55 % menos. La vía `query_and_wait()` crea un job real con las mismas etiquetas y `maximum_bytes_billed`, y su iterador expone `job_id` y `total_bytes_processed` (no expone `cache_hit` ni los tiempos del servidor del job). Cliente `google-cloud-bigquery==3.45.0`. La auditoría previa del navegador contra producción (`/catalogs?organization_id` ≈ 1,05 s con una consulta) es coherente con ≈ 1 s por consulta también allí (evidencia indirecta; NOT VERIFIED con `request_timing` de producción).

**Causa.** `client.query()` hace tres viajes secuenciales (insertar el job, esperar con `getQueryResults`, traer la primera página al iterar). `jobs.query` resuelve una consulta corta en un viaje.

**Opciones** (sin asumir ninguna):
- **A. Lectura en un solo viaje** dentro de `GovernedClient` para consultas de tipo lectura (`query_and_wait`), conservando guardias de entorno, presupuesto, etiquetas y la traducción de exceso de presupuesto. No cambia SQL ni añade caché ni paralelismo. Ahorro medido ≈ 555 ms por consulta.
- **B. Menos consultas**: leer organización y catálogo de `catalogos` en una sola consulta; conteo y lista en una consulta. Cambia SQL; más riesgo; ahorro de un viaje por consulta eliminada.
- **C. Paralelizar conteo y lista**: introduce hilos o `gather` en código hoy serial; cuidado con el contexto de PERF-1 y la carga sobre BigQuery.
- **D. TTL corto en lecturas hoy sin caché** (`/logo`, `/admin/deletion-requests`): riesgo de datos obsoletos. En `/admin/deletion-requests` el dato debe ser fresco por Four-Eyes: no recomendable.
- **E. Región/colocalización del servidor con el dataset**: infraestructura; fuera del alcance (requiere Coolify).

**Recomendación.** PERF-2 = opción A: es la única medida que reduce el costo de TODAS las lecturas por igual, con el menor cambio funcional, y su beneficio ya está medido. B, C y D pasan a PERF-3 y se evalúan con la medición de A.

**Implementación prevista (cuando se autorice).** Solo sentencias de lectura; DML, DDL y scripts con transacción (alta de campos por lote, etc.) siguen por el camino actual. Mantener la interfaz de `GovernedJob` para no tocar los llamadores; una variable de configuración (apagada o encendida por entorno) para volver al camino anterior sin cambiar código. Conservar los valores por omisión de `retry` (600 s) y `job_retry` (2400 s): son los mismos que ya usa hoy `client.query()`, así que NO se pasa `job_retry=None`.

**Riesgos.** Los errores se lanzan en la propia llamada y no en `result()` (cubrir 4xx/5xx y presupuesto excedido con pruebas); la medición pierde `cache_hit` y los tiempos del servidor del job (quedan `job_id`, bytes y `slot_millis`); resultados grandes (paginación de `RowIterator` sin cambios); consultas largas (espera hasta terminar, igual que hoy). El costo facturado no cambia.

**Beneficio esperado (proyección, no medición).** ≈ −0,55 s por consulta: `/records` 5,2 → ≈ 2,5 s en frío y 2,0 → ≈ 0,9 s en caliente; `/table-status` 3,2 → ≈ 2,6 s en frío y 1,4 → ≈ 0,85 s en caliente; `/organizations`, `/logo`, `/admin/deletion-requests` ≈ 1,0 → ≈ 0,45 s.

**Cómo medir la mejora.** Mismo arnés y mismas muestras que PERF-1 (8 por endpoint, frío y caliente) antes y después, comparando por consulta y por endpoint; criterio: mediana por consulta ≤ 600 ms en DEV, hash idéntico de cuerpos JSON antes y después, mismos bytes facturados, mismas etiquetas del job. Confirmar después con `request_timing` de producción.

**Rollback.** Apagar la variable o revertir el commit; no hay migración de datos ni cambio de esquema.

**Orden recomendado.** (1) Autorizar el commit de PERF-1; (2) autorizar su release para obtener `request_timing` real de producción (incluido FTPS/GCS, hoy NOT VERIFIED); (3) PERF-2 en una rama aparte. (Los pasos 1 y 2 ya se hicieron; el 3 es esta implementación.)

## Implementación y resultados de PERF-2

**Arquitectura.** Todo queda encapsulado en `app/services/bq_policy.py`; ningún llamador cambia (los ~64 puntos de llamada usan `client.query(sql, job_config=...)` y `result()` sin argumentos).
- `GovernedClient(..., single_round_trip_reads=False)`: con la bandera encendida, `query()` devuelve un `GovernedSingleTripJob` para las lecturas elegibles; `result()` ejecuta `Client.query_and_wait()` (un solo viaje) con el MISMO `job_config` ya preparado (etiquetas, `maximum_bytes_billed`, parámetros) y los valores por omisión de `retry`, `job_retry` y timeouts (en el cliente 3.45.0 coinciden con los de `query()`; no se pasa `job_retry=None`). `query()` no sale a la red; cada `result()` ejecuta la consulta. El exceso de presupuesto se traduce a `QueryBudgetExceeded` (422) igual que antes; el resto de errores se propaga sin cambios.
- Configuración: `BQ_SINGLE_ROUND_TRIP_READS` (`settings.bq_single_round_trip_reads`, **False** por omisión). Con la bandera apagada el camino es exactamente el anterior.

**Lista blanca estricta** (`is_strict_single_select`; NO usa `statement_kind`, que clasifica como lectura `BEGIN TRANSACTION`, `DECLARE`, `CALL` y `EXPORT DATA`). Solo es elegible una sentencia de tipo lectura que, tras enmascarar comentarios (`--`, `#`, `/* */`), cadenas (simples, dobles y triples) e identificadores con comillas inversas, no contiene `;` y empieza por `SELECT`, o por `WITH` cuya sentencia principal (la primera palabra de nivel 0 tras el último CTE) es `SELECT`. Cualquier ambigüedad (cadena sin cerrar, cadenas `raw` o de bytes, entrada que no es texto, argumentos de `query()` distintos de `location`/`project`, `result()` con argumentos o un cliente sin `query_and_wait`) usa el camino actual.

**Exclusiones (siguen por el camino actual):** INSERT, UPDATE, DELETE, MERGE, CREATE, DROP, ALTER, TRUNCATE, DDL, DML, scripts, transacciones (`BEGIN TRANSACTION`, `COMMIT`, `ROLLBACK`), `DECLARE`, `CALL`, `EXPORT DATA`, sentencias múltiples y los casos ambiguos; `get_table`, `get_dataset`, `delete_table` y demás llamadas que no son consultas de lectura no cambian.

**Observabilidad (PERF-1).** El camino nuevo sigue alimentando `request_timing`: una sola operación por consulta (`bigquery_queries` no cambia), un intervalo BigQuery, bytes procesados (`total_bytes_processed` del iterador), huellas SQL y el nombre lógico; la operación lleva `path=single_trip`. **Se pierden** `cache_hit` (`bigquery_cache_hits` no cuenta en este camino) y `bq_server_ms`, porque el iterador de `query_and_wait` no los expone y recuperarlos costaría un viaje extra (no se hace). Ningún registro incluye SQL ni valores de parámetros.

**Pruebas.** `tests/test_single_round_trip_reads.py` (43 pruebas, sin red): clasificador (SELECT/CTE legítimos, palabras clave dentro de cadenas/comentarios/identificadores, escrituras, DDL, scripts, transacciones, multisentencia, comentario + script, mayúsculas/minúsculas, espacios, ambiguos), bandera apagada (mismas llamadas y errores; nunca `query_and_wait`), bandera encendida (un solo viaje, mismas etiquetas, presupuesto y parámetros que el camino actual, `location`/`project`, caídas al camino actual, errores y presupuesto), exclusiones, observabilidad y seguridad. Suite completa del backend: 3356 pruebas OK (3313 + 43).

**Resultados en DEV** (backend real contra `catalog_manager_dev`, catálogo sintético de 25 registros, arnés de PERF-1: 5 muestras por endpoint, frío y tibio; ms, mediana):

| Endpoint (frío) | OFF | ON | Mejora | Nº BQ |
|---|---:|---:|---:|---:|
| `/organizations` | 987 | 679 | 31 % | 1 |
| `/catalogs?organization_id` | 1006 | 459 | 54 % | 1 |
| `/catalogs/{id}` | 914 | 445 | 51 % | 1 |
| `/catalogs/{id}/schema` | 1798 | 890 | 50 % | 2 |
| `/catalogs/{id}/records` | 5305 | 2814 | 47 % | 7 |
| `/catalogs/{id}/table-status` | 3575 | 2033 | 43 % | 5 |
| `/images/…/exists` (400) | 2912 | 1363 | 53 % | 3 |
| `/admin/deletion-requests` | 986 | 625 | 37 % | 1 |

| Endpoint (tibio, lo que no usa caché) | OFF | ON | Mejora | Nº BQ |
|---|---:|---:|---:|---:|
| `/catalogs/{id}/records` | 1868 | 1032 | 45 % | 2 |
| `/catalogs/{id}/table-status` | 1313 | 912 | 31 % | 3 |
| `/organizations/{id}/logo` (404) | 947 | 466 | 51 % | 1 |
| `/admin/deletion-requests` | 929 | 461 | 50 % | 1 |

**Mediana por consulta: 925 ms (OFF) → 452 ms (ON), −51 %** (objetivo ≤ 600 ms cumplido). Los endpoints servidos desde la caché de 30 s (3–6 ms) no cambian. Mismo número de consultas BigQuery por endpoint en ambos modos.

**Paridad** (13 endpoints, frío y tibio): mismo código de estado y mismo hash del cuerpo JSON en todos, incluidos los 400/404. Contra BigQuery real (DEV, solo lectura): con la bandera apagada y encendida, el exceso de presupuesto da `QueryBudgetExceeded` 422, la tabla inexistente `NotFound`, el error de sintaxis `BadRequest`, la consulta parametrizada devuelve la misma fila; el job creado por `query_and_wait` lleva las mismas etiquetas y el mismo `maximum_bytes_billed` que se configuraron.

**Límites.** Medición en DEV desde el equipo de desarrollo (los milisegundos absolutos de producción serán distintos; la proporción es transferible); 5 muestras por endpoint; la autenticación del arnés está sustituida por un usuario sintético; no se midió FTPS/GCS (no cambian). Encender la bandera en producción requiere autorización y observación con `request_timing`; no se ha hecho.

## PERF-3: menos lecturas seriales de BigQuery (records, table-status, schema)

PERF-2 bajó el costo de CADA consulta (≈ 0,9 → ≈ 0,5 s). PERF-3 ataca lo que queda: el NÚMERO de viajes y que se hacían en serie aunque no dependieran entre sí. Prioridad aplicada: eliminar > reutilizar > consolidar > paralelizar > cachear.

### Call graph ANTES (DEV, PERF-2 activo, caché fría; cada línea espera a la anterior)

| Endpoint | Secuencia | Operaciones | Total (mediana) |
|---|---|---:|---:|
| `GET /catalogs/{id}/records` | org (autorización) → catálogo → campos → `get_table` (propiedad) → conteo → `get_table` (otra vez) → página | 7 | ≈ 2,9 s |
| `GET /catalogs/{id}/table-status` | org → `SELECT *` del catálogo → campos → `get_table` tabla → `get_table` vista `__calc` | 5 | ≈ 2,1 s |
| `GET /catalogs/{id}/schema` | catálogo → campos | 2 | ≈ 1,0 s |

### Qué se hizo con cada llamada

| Llamada | Decisión | Detalle |
|---|---|---|
| organización + catálogo + campos (3 lecturas de las mismas filas) | **reutilizar / consolidar** | UNA consulta (`catalogos` + CTE de `catalogos_campos` con `LEFT JOIN`) alimenta `get_catalog_organization_id`, `get_catalog` y `get_catalog_fields` (misma caché de 30 s y misma invalidación). La fila se lee sin filtrar por `activo` (la organización de un catálogo inactivo se resuelve como antes) y `get_catalog` aplica `activo = TRUE` después con el mismo 404. Los campos viajan crudos y se interpretan en `get_catalog_fields`: un error de interpretación (calculados deshabilitados) nunca rompe la autorización. Con campos calculados apagados solo se unifica la fila. BigQuery no admite la subconsulta correlacionada contra otra tabla (se descubrió en la prueba real): por eso el CTE agregado |
| `get_table` repetido en `records` | **eliminar** | `TableFetches`: lecturas de tabla de UNA petición (no es caché entre peticiones); la comprobación previa del conteo y la de la página comparten un solo `get_table`; con dos hilos, el segundo espera al primero |
| conteo + página de `records` | **paralelizar (acotado)** | solo con `offset = 0` y SIN búsqueda/filtros: la página siempre se necesita (salvo tabla vacía, sin bytes) y se lanza en cuanto el conteo pasa su comprobación previa. Con búsqueda/filtros u offset > 0 sigue en serie: el contrato de costo existente («si el offset queda fuera no se consulta la página»; un filtro sin coincidencias no paga un `SELECT *`) se conserva |
| fila del catálogo en `table-status` | **reutilizar** | sale de la lectura única cacheada (cualquier estado, mismo 404) en vez de un `SELECT *` propio |
| tabla física + vistas en `table-status` | **paralelizar** | lecturas reales (sin caché) e independientes entre sí: tabla, vista `__calc` y, si el catálogo es histórico, `__actual`. Las vistas son especulativas: si la tabla no existe o es ajena se descartan y su error no cambia la respuesta |
| `schema` | **consolidar** | catálogo + campos en una sola consulta |
| deletion-requests | sin cambio | ya es una consulta |

### Paralelismo (`app/utils/parallel.py`, interruptor `PERF_PARALLEL_READS`, por omisión `true`)

- Solo lecturas. Pool acotado (16 hilos) y ninguna tarea del pool lanza otras (sin bloqueos por agotamiento). El contexto de la medición PERF-1 viaja al hilo; `bigquery_ms` es la UNIÓN de intervalos (no la suma).
- Errores: se relanza la excepción que habría salido en serie; el error de una lectura especulativa descartada no cambia la respuesta. Cada lectura conserva sus reintentos y límites de tiempo; no se añade espera.
- Ninguna lectura lanzada sobrevive a la petición (`wait()` en `finally`): sus escrituras en la caché de metadatos no pueden llegar después de una invalidación (lo detectó la suite completa al principio).
- Con `PERF_PARALLEL_READS=false` todo se ejecuta en serie y en el mismo orden que antes (la parte «eliminar/reutilizar» no depende del interruptor).

### Resultado (DEV real, A/B intercalado, n = 8, ms, mediana / p95)

| Endpoint | modo | ANTES | DESPUÉS | Mejora | Op. BQ antes → después |
|---|---|---:|---:|---:|---|
| `records` | frío | 2907 / 3098 | 1336 / 1576 | 54 % | 7 → 4 |
| `records` (búsqueda) | frío | 3044 / 3253 | 1790 / 2262 | 41 % | 7 → 4 |
| `records` (offset 5) | frío | 3021 / 3593 | 1822 / 2484 | 40 % | 7 → 4 |
| `records` | tibio | 1002 / 1272 | 501 / 876 | 50 % | 2 → 2 (a la vez) |
| `table-status` | frío | 2054 / 2207 | 793 / 999 | 61 % | 5 → 3 |
| `table-status` | tibio | 1047 / 1492 | 286 / 414 | 73 % | 3 → 2 (a la vez) |
| `schema` | frío | 1045 / 1378 | 581 / 776 | 44 % | 2 → 1 |
| `deletion-requests` (control, sin cambios) | frío / tibio | 491 / 497 | 499 / 607 | ruido ± 20 % | 1 → 1 |

`records` con búsqueda u offset > 0 en tibio no cambia (en serie por el contrato de costo). El control sin cambios fluctúa hasta ≈ 20 %: las mejoras por debajo de eso no se atribuyen.

**Costo BigQuery (facturado, `INFORMATION_SCHEMA.JOBS_BY_USER`, DEV):** la lectura única factura ≈ 20 MB en 1 job (mínimo de 10 MB por tabla referenciada) frente a 3 jobs y ≈ 28 MB de las tres lecturas anteriores. Las consultas de conteo y de página no cambiaron de forma ni de bytes.

**Paridad (DEV real, 90 casos = 5 catálogos × 9 rutas × frío/tibio):** mismo status y mismo hash de cuerpo en todos (catálogo normal, sin tabla física, sin campos, inactivo, inexistente; búsqueda, filtro, offset fuera de rango, límite inválido; 200/400/404).

**Límites.** Medido desde el equipo de desarrollo (los milisegundos absolutos de producción serán distintos; la proporción es transferible); la autenticación del arnés está sustituida por un SUPER_ADMIN sintético (la autorización por rol no se modificó y sus pruebas siguen verdes). En producción, `request_timing` mostrará menos `bigquery_queries` y `bigquery_ms` menor que la suma de las operaciones.

## Validación de PERF-1

- Suite completa del backend: 3313 pruebas OK (3288 de la base + 25 de `tests/test_perf_timing.py`). Las pruebas de rutas usan llamadas ASGI directas porque `TestClient` requiere `httpx2`, que no está instalado.
- Paridad en DEV con la medición apagada y encendida: mismos códigos de estado y mismo cuerpo (hash) en 7 rutas de solo lectura; la única diferencia es la cabecera `Server-Timing`, que es opt-in.
- Sin consultas, escrituras ni tablas nuevas; sin SQL, tokens, cookies ni datos personales en logs ni cabeceras. Valores por omisión: `PERF_TIMING_ENABLED=true` (solo log), `PERF_SERVER_TIMING=false`, `PERF_LOG_OPERATIONS=false`. La huella `exact` por consulta (hash de 10 caracteres, incluye los valores de los parámetros) solo se registra con `PERF_LOG_OPERATIONS=true`.

## Límites conocidos

- La unión de intervalos de `auth` incluye BigQuery; no se suman las columnas.
- Las operaciones detalladas se limitan a 200 por petición (`operations_dropped`).
- `bytes_processed`/`bq_server_ms` provienen del job ya terminado; si BigQuery no los informa, aparecen vacíos.
- El tiempo hasta el último byte no entra en `Server-Timing` (las cabeceras salen antes); sí en el log.
- `rows_ms` mide solo las descargas de página lentas (> 1 ms); la conversión de filas queda en `app`.

## PERF-4: el uso y los favoritos ya no vacían la caché; límite general del cuerpo

**Evidencia (producción, logs `request_timing` del 2026-12-18).** Abrir un catálogo manda `POST /organizations/{id}/catalogs/{id}/usage`, que lanzaba una MERGE (1,7–2,3 s) en cada apertura aunque la MERGE no contara nada dentro de la espera de 30 minutos. Al ser un `POST`, además vaciaba `metadata_cache`: las siguientes `/schema` y `/records` de cualquier persona pasaban de ≈ 10 ms a 2–3 s (≈ 2 s solo de autenticación en frío).

**Qué se hizo.**

- `clear_metadata_cache_after_writes` ya no vacía la caché con `POST …/usage` ni con `POST`/`DELETE …/favorites/{catalogo}`: solo escriben en `preferencias_catalogo`, que no pasa por `metadata_cache`. Cualquier otra escritura la sigue vaciando.
- `catalog_preferences.record_use` recuerda en memoria (por proceso, 30 min, máx. 5000 entradas) las aperturas que la MERGE **sí contó** (`num_dml_affected_rows > 0`) y no repite la MERGE en ese plazo. Si la MERGE no contó, no se recuerda nada. Tras un reinicio el filtro empieza vacío y decide la MERGE: nunca se cuenta de más.
- Límite general de 1 MB para `POST`/`PUT`/`PATCH`/`DELETE` sin límite propio (`DEFAULT_MAX_REQUEST_SIZE` en `app/main.py`). Antes, un cuerpo de cualquier tamaño se recibía entero, aun sin token, antes del 401 (verificado en producción con 5 MB). `PUT /access/users/{id}` (fotografía de 1,5 MB en base64) recibe el mismo límite de 1,6 MB que `POST /access/users`. Las rutas con límite propio lo conservan.

**Pruebas.** `tests/test_request_limits.py` y la clase `UseThrottle` de `tests/test_dashboard.py`. Sin medición en DEV ni en producción todavía.

## PERF-5: logo en memoria, subida de imágenes fuera del event loop y exportación acotada

**Evidencia (producción, 2026-12-18).** `GET /organizations/{id}/logo` tardaba 1,4–2,2 s en cada carga, incluso para responder 304: una consulta BigQuery más la descarga completa del archivo por FTPS para calcular el ETag. La subida de una foto (`POST /images/catalogs/{id}/records/{id}`) es `async def`, pero llamaba a BigQuery y FTPS de forma síncrona: mientras subía, el único proceso no atendía nada más, ni `/health`. La exportación armaba el XLSX en modo normal (un objeto por celda) y no limitaba cuántas corrían a la vez.

**Qué se hizo.**

- `BrandingService` guarda el logo de cada organización en memoria (10 min, máx. 32 entradas de hasta 2 MB) y también el 404 de «sin logo». Subir o quitar el logo lo invalida en este proceso, aunque falle la escritura de la referencia. Un fallo de FTPS no se guarda. La autorización sigue en la ruta, antes de leer la copia.
- `upload_record_image` corre en el threadpool su parte síncrona: `prepare()` (autorización, organización, campos, registro, nombre y carpeta) y `store()` (FTPS, BigQuery y auditoría), en el mismo orden de antes. Leer y procesar la imagen sigue igual.
- `build_xlsx` usa `Workbook(write_only=True)`. Los textos siguen forzados a texto, para que `=1+1` no sea fórmula. Medido en local con 20 000 filas × 6 columnas: pico de 38 MB → 1 MB.
- Como máximo 3 exportaciones a la vez (`MAX_CONCURRENT_EXPORTS`). La siguiente espera hasta 30 s y luego recibe un 503 con `Retry-After`.
- `/health` es `async def`: ya no espera un hilo libre.

**Fuera de alcance.** No hay timeout por omisión en `.result()`. `GovernedClient` manda `result()` con argumentos al camino de dos viajes (PERF-2), y las transacciones de E3 tardan hasta ≈ 38 s. Necesita su propio diseño.

**Pruebas.** `LogoCache` en `tests/test_org_branding.py`, `test_la_subida_no_bloquea_a_las_demas_peticiones` en `tests/test_image_security.py` (falla con el código anterior: 1 tick contra ≥ 10) y `tests/test_export_xlsx.py`.

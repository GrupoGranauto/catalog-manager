# Costo y volumen de las consultas BigQuery (A-09)

Objetivo: que ningún endpoint pueda descargar tablas completas, que ninguna consulta pueda
escanear una cantidad imprevista de datos y que todo el gasto de Catalog Manager sea
identificable. Es un control **de la aplicación** (no cambia IAM).

## Riesgo anterior

| Dónde | Qué pasaba |
|---|---|
| `GET /catalogs/{id}/records` | `SELECT * … ORDER BY` de **toda** la tabla y la respuesta devolvía todo; el navegador buscaba, filtraba y paginaba. |
| `GET /catalogs/{id}/export` | traía la tabla completa y filtraba en Python; sin tope de filas. |
| Importación con claves (`key_fields`) | `SELECT registro_id, claves FROM tabla` completo, cargado en un `dict`. |
| `GET /users/organizations/{id}/audit?limit=` | `limit` sin tope. |
| ~40 consultas en 5 servicios | sin `maximum_bytes_billed` ni etiquetas. |

## Inventario: antes → después

| Operación | Antes | Después |
|---|---|---|
| Listar registros | tabla completa | **una página** en SQL (`LIMIT/OFFSET` con parámetros), `total` con `COUNT` aparte; `limit` 1–200 (defecto 50), `offset` 0–1 000 000, si no 400 |
| Buscar / filtrar | en el navegador | en SQL, parametrizado, **antes** de `LIMIT/OFFSET` |
| Valores del filtro de cabecera | calculados con todos los registros | `GET …/records/distinct?field=` (`GROUP BY` de **una** columna, máx. 1 000 valores) |
| Detalle | `WHERE registro_id … LIMIT 1` | igual, con presupuesto y etiquetas |
| Exportar | tabla completa + filtro en Python | filtros en SQL, **`LIMIT max+1`**, se corta al pasar el máximo (400) |
| Duplicados | toda la tabla | solo las **claves del archivo**, por lotes de 5 000 |
| INSERT/UPDATE/DELETE | sin límite ni etiqueta | etiquetados, con presupuesto DML |
| Metadatos (catálogos, usuarios, auditoría…) | sin límite ni etiqueta | presupuesto y etiqueta por defecto |
| DDL (`CREATE/ALTER/DROP`) | sin etiqueta | etiquetados (sin presupuesto: no escanean datos) |
| Auditoría `limit` | sin tope | 1–500, si no 400 |

## Presupuestos (`maximum_bytes_billed`)

Se aplican en **todas** las consultas: el cliente de BigQuery está envuelto
(`bq_policy.GovernedClient`), de modo que cualquier consulta nueva sale con presupuesto y
etiquetas aunque no use el helper `build_job_config`. Si BigQuery rechaza una consulta por
excederlo, la API responde **422** `La consulta excede el límite permitido` (sin bytes, SQL ni
ids; el detalle va al log) y queda `QUERY_REJECTED_LIMIT` en auditoría.

| Variable | Defecto | Por qué |
|---|---|---|
| `BQ_METADATA_MAX_BYTES` | 100 MiB | tablas de control pequeñas (la de auditoría crece: revisar si pasa de ~50 MiB) |
| `BQ_LIST_MAX_BYTES` | 1 GiB | una página ejecuta `ORDER BY` y BigQuery lee la tabla (columnar, sin particiones) |
| `BQ_COUNT_MAX_BYTES` | 1 GiB | `COUNTIF` con filtros lee las columnas filtradas |
| `BQ_DETAIL_MAX_BYTES` | 1 GiB | `SELECT *` por `registro_id` lee todas las columnas |
| `BQ_DISTINCT_MAX_BYTES` | 512 MiB | lee **una** columna |
| `BQ_DUPLICATE_MAX_BYTES` | 512 MiB | solo columnas clave + `registro_id`, por lote |
| `BQ_EXPORT_MAX_BYTES` | 2 GiB | la operación más pesada permitida |
| `BQ_DML_MAX_BYTES` | 2 GiB | BigQuery lee la tabla para localizar el registro |

Las tablas actuales pesan KiB; los valores dan ~1 000× de margen sobre lo que existe y siguen
siendo finitos. Si una tabla de un catálogo crece hasta rozar el presupuesto, las operaciones
empezarán a responder 422: es la señal para **subir el valor** (variable de entorno del
servicio) o, mejor, particionar/agrupar la tabla. Una variable inválida (cero, negativa, no
numérica, mayor de 1 TiB) **impide arrancar**: nunca se elimina el límite.

> BigQuery factura por bytes **leídos**; `LIMIT`/`WHERE` no los reducen en una tabla sin
> particiones. La paginación protege memoria y tiempo de respuesta; el presupuesto es la
> protección económica.

## Tope de tiempo de las lecturas (F18)

`BQ_READ_JOB_TIMEOUT_SECONDS` (0 por omisión = sin tope; máximo 600) pone `job_timeout_ms` a las lecturas de **una sola sentencia** `SELECT`/`WITH … SELECT`.
BigQuery cancela el trabajo y la API responde **504** `La consulta tardó demasiado. Intenta de nuevo.`

- **Nunca** se aplica a DML, DDL, transacciones ni scripts: las operaciones largas de escritura (E3 ≈ 38 s) no cambian y no quedan resultados sin conocer.
- Tampoco a trabajos con `job_id` propio (protocolo de idempotencia) ni a un `SELECT` con tabla destino.
- Una lectura de comprobación dentro de un flujo de escritura sí queda sujeta al tope; si se corta, el flujo la trata como cualquier lectura fallida.
- `/health` no depende de esto: es `async def` (PERF-5).
- No cubre la espera de red del cliente. El texto del error de BigQuery que se traduce a 504 está **sin verificar en DEV**.

## Paginación, conteo y búsqueda

- `GET /catalogs/{id}/records?limit=&offset=&search=&filters=` → `{total, total_unfiltered,
  limit, offset, data}`. `total` = registros que cumplen búsqueda y filtros;
  `total_unfiltered` = los de la tabla. Dos consultas acotadas (conteo y página); si el
  `offset` ya queda fuera del resultado no se consulta la página.
- Orden estable: `fecha_creacion DESC, registro_id DESC`.
- `limit` fuera de rango u `offset` negativo → **400** (rechazo explícito, sin recorte).
- Se mantiene `SELECT *` en listado, detalle y exportación: el esquema es dinámico y un
  campo recién agregado puede no tener aún su columna; enumerar columnas haría fallar la
  consulta. Duplicados, conteo y valores distintos **no** usan `SELECT *`.
- Búsqueda: texto (sin mayúsculas) contenido en cualquier campo (`STRPOS(LOWER(CAST(col AS
  STRING)))`). Diferencia: antes se buscaba sobre el JSON enviado al navegador; ahora sobre el
  texto de BigQuery (una fecha/hora se escribe como `2026-01-05 10:00:00`).
- Filtros (mismas reglas que antes): fechas por día (extremos incluidos), rangos numéricos,
  Sí/No, texto "contiene" y lista de valores elegidos (clave canónica de la celda); un valor
  vacío nunca cumple un rango. Todo con parámetros; los nombres de columna salen del catálogo
  y se validan.
- Límites de entrada: búsqueda ≤ 200 caracteres, `filters` ≤ 8 000 caracteres en la URL,
  ≤ 50 filtros, ≤ 200 valores elegidos por filtro (si se supera, 400: usar "contiene").

## Exportación

`MAX_EXPORT_ROWS` = 50 000 (variable de entorno) y, además, filas × columnas ≤ 1 000 000
(el archivo se arma en memoria: con 200 columnas, 5 000 filas). La consulta pide `max + 1`
filas y deja de leer al pasar el máximo; si no cabe → **400** pidiendo filtros o menos
columnas, con auditoría `QUERY_REJECTED_LIMIT`. La exportación usa los mismos búsqueda y
filtros que se ven en pantalla.

## Duplicados (importación con claves)

`lookup_existing_keys`: se toman las claves **distintas del archivo** y se consultan por
**lotes de `DUPLICATE_BATCH_SIZE` = 5 000** con `col IN UNNEST(@parametro)` por columna clave
(parámetros tipados: texto normalizado con `LOWER(TRIM())`; números, fechas y Sí/No por
igualdad tipada). Con claves compuestas la consulta devuelve un superconjunto y se vuelve a
aplicar exactamente `key_part()` en memoria, así el resultado es el de siempre pero solo pasan
por memoria las filas candidatas. 50 filas contra una tabla de un millón → 1 consulta con 50
claves; 2 501 claves con lote de 1 000 → 3 consultas. Los duplicados dentro del archivo se
siguen detectando en memoria, sin consultas.

## Etiquetas de jobs

Todo job lleva `app=catalog-manager`, `operation=<operación>` y, desde A-25, `application=catalog-manager` y
`environment=development|production|test` (atribución de costos; ver `docs/presupuesto-costos.md`), y cuando son valores seguros
(minúsculas, dígitos, `_`, `-`) `organization=<id>` y `catalog=<id>`; nunca correos, nombres ni
datos de registros. Operaciones: `list-records`, `count-records`, `get-record`,
`distinct-values`, `export-records`, `duplicate-lookup`, `record-insert/update/delete`,
`import-insert/update`, `metadata-read`, `data-read`, `dml`, `ddl`.

Costo de la aplicación por operación (últimos 7 días):

```sql
SELECT
  (SELECT value FROM UNNEST(labels) WHERE key = 'operation') AS operacion,
  COUNT(*) AS jobs,
  ROUND(SUM(total_bytes_billed) / POW(1024, 3), 3) AS gib_facturados
FROM `region-us`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
  AND EXISTS (SELECT 1 FROM UNNEST(labels) WHERE key = 'app' AND value = 'catalog-manager')
GROUP BY operacion
ORDER BY gib_facturados DESC;
```

## Decisiones

- **Dry-run**: no se hace en tiempo de ejecución (duplicaría las peticiones sin aportar:
  `maximum_bytes_billed` ya impide el gasto). Se usa para verificar y estimar (ver el smoke
  test) y podría añadirse a futuras operaciones especiales.
- **DML**: llevan presupuesto propio (`BQ_DML_MAX_BYTES`); **DDL** solo etiqueta.
- La caché de propiedad de tablas (A-06) no cambia.
- Pendiente fuera de A-09: particionar/agrupar las tablas de catálogos si crecen mucho, y
  límites de frecuencia por usuario.

## Smoke test contra BigQuery real (2026-10-21)

Ejecutado solo con `bdccenter@grupogranauto.mx` (proyecto `base-maestra-gn`), contra dos
catálogos administrados de prueba (1 registro cada uno), con la caché de resultados
desactivada solo en el arnés para medir. Solo lecturas y *dry-runs*; no se modificó ningún
recurso de GCP ni se ejecutó ningún UPDATE real. No se imprimieron datos de negocio.

| Operación | Resultado | Bytes procesados | Presupuesto | Etiquetas |
|---|---|---|---|---|
| Listado (`LIMIT/OFFSET`) | OK | 129 / 164 | 1 GiB | `app`, `operation=list-records`, `organization`, `catalog` |
| Conteo (`COUNT`, con y sin búsqueda/filtros) | OK | 0 / 57–92 | 1 GiB | `operation=count-records` |
| Detalle | OK | 129 / 164 | 1 GiB | `operation=get-record` |
| Valores distintos | OK | 14 / 18 | 512 MiB | `operation=distinct-values` |
| Exportación | OK | 129 / 164 | 2 GiB | `operation=export-records` |
| Duplicados tipados (STRING, BOOL, INT64) | OK, sin falsos positivos | 39–56 | 512 MiB | `operation=duplicate-lookup` |
| UPDATE (solo *dry-run*) | cabe en el presupuesto | 129 / 164 | 2 GiB | — |

- **Rechazo por presupuesto**: con `maximum_bytes_billed = 1` (solo en la prueba, por
  `mock.patch`) BigQuery rechazó la consulta (`bytesBilledLimitExceeded`) y la aplicación
  respondió **422** `La consulta excede el límite permitido`; el detalle quedó solo en el log.
- **Filtros por tipo**: 10 combinaciones búsqueda + filtro por catálogo (STRING, BOOL, INT64) en
  conteo y página reales. Los tipos sin campo en esos catálogos (NUMERIC, DATE, DATETIME,
  TIMESTAMP) se validaron contra BigQuery real con las condiciones que genera la aplicación,
  evaluadas sobre una tabla en línea de literales (15 condiciones, sin leer ninguna tabla).
- **Antes vs después (dry-run)**: los bytes estimados son **idénticos** (129 → 129, 164 → 164,
  52 → 52, 56 → 56). Es lo esperado: BigQuery factura por bytes leídos y estas tablas no están
  particionadas. La mejora medida no es en bytes, sino en filas transferidas a la API y la
  memoria, más el tope explícito de costo. No se afirma ahorro de bytes.
- BigQuery factura un mínimo de 10 MiB por consulta; con tablas de KiB, ese mínimo es el costo
  real por operación.
- No se probó una clave compuesta contra BigQuery real (no hay catálogo de prueba adecuado); la
  composición se cubre con las pruebas unitarias y los lookups tipados por tipo de columna.

## Contrato con el frontend

El listado dejó de devolver toda la tabla: `RecordsTable` pide cada página, la búsqueda y los
filtros al servidor (búsqueda con espera de 350 ms) y el filtro de cabecera pide los valores
distintos a `…/records/distinct`. Si una columna tiene más de 1 000 valores distintos el
filtro por valores no se ofrece (quedan el rango y el "contiene").

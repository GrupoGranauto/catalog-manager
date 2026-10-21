# Importaciones CSV / XLSX: controles de seguridad (A-08)

Aplica a `POST /catalogs/preview-file`, `POST /catalogs/import-file` y
`POST /catalogs/{id}/import-records`. Los tres leen el archivo con **la misma función**
(`catalog_import_service.parse_file` → `tabular_file_service.parse_tabular_file`), así que
comparten tamaño, formato, filas, columnas y seguridad XLSX.

## Riesgo original

- `preview-file` solo exigía estar autenticado (no recibía organización ni rol): cualquier
  usuario podía ejecutar un parseo costoso.
- Los tres hacían `await file.read()` (archivo entero en memoria) y **nunca** validaban el
  tamaño; no había límite de filas, columnas, hojas ni tamaño descomprimido.
- Un `.xlsx` es un ZIP: un archivo pequeño podía expandirse a cientos de MB (bomba ZIP) y
  `openpyxl` no se protegía de bombas de entidades XML (`defusedxml` no estaba instalado).
- Un campo CSV de más de 128 KiB lanzaba `csv.Error` y un ZIP corrupto una excepción de
  openpyxl: ambos terminaban en **500**.

## Flujo actual

```
request → límite del cuerpo (ASGI) → autorización → lectura por bloques (≤ 10 MB)
→ extensión (.csv/.xlsx) → CSV: binarios / XLSX: inspección del ZIP
→ lectura fila a fila con límites (filas, columnas, celdas) → encabezados y filas
→ validación de esquema/datos (sin cambios) → preview / import
```

Cada import vuelve a validar el archivo que recibe: **un preview aprobado no autoriza** un
archivo distinto en el import.

## Límites (`app/services/tabular_file_service.py`)

| Constante | Valor | Por qué |
|---|---|---|
| `MAX_IMPORT_FILE_SIZE` | 10 MB | el archivo (también aplica `MAX_IMPORT_REQUEST_SIZE` = 10 MB + 128 KiB al cuerpo multipart) |
| `MAX_IMPORT_ROWS` | 50 000 filas de datos (sin el encabezado) | exactamente 50 000 se acepta, 50 001 no |
| `MAX_IMPORT_COLUMNS` | 200 | ancho efectivo (hasta la última celda con dato) |
| `MAX_IMPORT_CELLS` | 1 000 000 | memoria: 50 000 × 200 = 10 M celdas no cabría en 512 MiB |
| `MAX_EMPTY_ROWS` | 10 000 | filas vacías sobrantes toleradas (formato al final de la hoja) |
| `MAX_XLSX_UNCOMPRESSED_SIZE` | 200 MiB | suma de tamaños declarados en el ZIP |
| `MAX_XLSX_ENTRIES` | 500 | un XLSX normal tiene decenas |
| `MAX_XLSX_COMPRESSION_RATIO` | 100 | descomprimido / comprimido (total y por entrada > 1 MiB) |
| `MAX_SHEETS` | 20 | hojas por libro |
| `MAX_CONCURRENT_IMPORTS` | 3 | operaciones de archivo simultáneas por instancia |

El límite de **imágenes** sigue siendo 5 MB (A-07); el de importaciones (10 MB) es propio y
tiene su mensaje. `BodySizeLimitMiddleware` se reutiliza con reglas y mensaje distintos.

## Límite durante la recepción (no solo `Content-Length`)

Starlette recibe y analiza todo el multipart antes de llamar a la ruta, así que un límite
solo en el handler llegaría tarde. El middleware: (1) responde **413** de inmediato si
`Content-Length` ya supera el límite, sin leer nada; (2) cuenta los bytes **reales** y corta
al pasarlos (un `Content-Length` ausente o falso no lo evita); y (3) la ruta lee por bloques
de 64 KiB con el límite propio del archivo. El 413 lleva cabeceras CORS.

## CSV

- Binarios renombrados (bytes NUL, firmas ZIP/PDF/PNG/JPEG, UTF-16 o demasiados bytes
  inválidos) → 400. Una fila de varios MB o un campo > 128 KiB → 400 (antes 500).
- **Codificación**: política sin cambios, UTF-8 con o sin BOM; bytes inválidos se sustituyen
  por `U+FFFD` (un CSV latin-1 normal se acepta pero pierde los acentos). Excel "Unicode
  texto" (UTF-16) ahora se rechaza en lugar de importarse como basura.
- Se lee fila a fila y se detiene en cuanto se supera un límite.

## XLSX

Antes de que openpyxl lo abra se inspecciona el ZIP (`inspect_xlsx_archive`):

| Control | Resultado |
|---|---|
| Firma ZIP, estructura de libro (`[Content_Types].xml`, `xl/workbook.xml`) | ZIP corrupto o que no es XLSX → 400 |
| Entradas, tamaño descomprimido y razón de compresión | bomba ZIP → 400 (usa los tamaños **declarados**; `zipfile` nunca entrega más de lo declarado) |
| Nombres de entrada (`../`, `/abs`, `C:\`, `\`, NUL, `a/../b`) | Zip Slip → 400; nunca se extrae nada al disco |
| Macros (`vbaProject`), objetos OLE (`embeddings`), ActiveX, macrohojas | 400 |
| Cifrado, compresiones distintas de deflate/stored, entradas duplicadas | 400 |
| Hojas > 20 | 400 |

Lectura: `load_workbook(read_only=True, data_only=True)` (no se carga el libro ni se evalúan
fórmulas; una fórmula sin valor en caché llega como celda vacía). `defusedxml` instalado
(`defusedxml==0.7.1`, requisito de seguridad de openpyxl) protege de bombas de entidades XML.
El ancho de cada fila se acota con `max_col` y el bucle se corta al superar filas, celdas o
filas vacías (también las generadas por saltos de índice de fila).

- **Ancho declarado**: si la hoja declara un rango usado de más de 200 columnas (aunque estén
  vacías con formato) se rechaza; hay que borrar las columnas sobrantes. No se puede saber sin
  recorrer cada fila si hay datos más allá de la 200, y no se descartan en silencio.
- Solo se procesa la **hoja activa** (como antes); las demás se inspeccionan y cuentan para
  el límite de hojas. `.xls`, `.xlsm`, `.xlsb` y cualquier otra extensión → 400.
- Enlaces externos (`xl/externalLinks`) se admiten: openpyxl no los sigue.

## Autorización

| Operación | VIEWER | EDITOR | ADMIN | SUPER_ADMIN |
|---|---|---|---|---|
| `preview-file` (**ahora recibe `organization_id` y lo valida en backend**) | 403 | sí | sí | sí |
| `import-records` | 403 | sí | sí | sí |
| `import-file` (crea un catálogo) | 403 | 403 | sí | sí |

Siempre sobre la organización indicada (preview/import-file) o la del catálogo
(import-records); un rol en otra organización o sin rol → 403. El archivo no se lee si no hay
permiso. El frontend (`NewCatalogForm.tsx`) envía `organization_id` en el preview.

## Errores HTTP

| Código | Cuándo |
|---|---|
| 413 | archivo/cuerpo > 10 MB |
| 400 | archivo inválido o corrupto, extensión no permitida, demasiadas filas/columnas/celdas/hojas, XLSX peligroso, `key_fields`/`field_types` con JSON inválido (antes 500) |
| 403 | rol insuficiente u organización distinta |

Mensajes genéricos: nunca trazas, errores de openpyxl/csv, rutas ni contenido del archivo.

## Atomicidad (comportamiento actual, sin cambios)

- `import-records` inserta/actualiza en bloques (200 / 50 filas). Si un bloque falla, esas
  filas se reportan en `errores` y **los bloques anteriores permanecen**: la importación es
  **parcial**, no transaccional.
- `import-file` crea primero el catálogo y sus campos y luego inserta datos; un fallo en los
  datos deja el catálogo creado con inserciones parciales.
- Fuera de A-08 y a revisar en una acción posterior: la detección de duplicados lee toda la
  tabla (`SELECT` sin límite; A-09), y reintentar una importación parcial puede duplicar filas
  si no hay campo clave.

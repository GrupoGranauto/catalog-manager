# Manejo de errores y registro (A-10)

Objetivo: ningún error inesperado devuelve al cliente información interna (`str(error)`,
traceback, SQL, rutas, hostname FTPS, detalles de BigQuery, mensajes de librerías). El
detalle queda **solo en el log del servidor**, ligado a la respuesta por un `request_id`.

## Qué recibe el cliente

| Situación | Código | Cuerpo |
|---|---:|---|
| Error **controlado** (`HTTPException`, `QueryBudgetExceeded`, `ExportTooLarge`, `UnmanagedTableError`, `InvalidImage`, `InvalidImportFile`, 413 de subidas…) | el suyo (400/401/403/404/409/413/422/503) | su mensaje seguro y sus cabeceras (`WWW-Authenticate`, `Retry-After`…) |
| Nombre o ruta FTP no permitidos (`UnsafeFtpValue`) | 400 | mensaje constante (nunca el valor recibido) |
| Validación de FastAPI (`RequestValidationError`) | 422 | el detalle estándar de FastAPI (qué campo falló); no pasa por el manejador de errores |
| Excepción **inesperada** | 500 | `{"detail": "Ocurrió un error interno", "request_id": "<uuid>"}` |
| Google respondió 503 (`ServiceUnavailable` de BigQuery) | 503 | `{"detail": "Servicio temporalmente no disponible", "request_id": "…"}` |

Un error conocido **conserva su código**: el manejador global no convierte nada en 500. Solo
se clasifica 503 cuando Google lo dijo explícitamente; cualquier otro error externo
(`BadRequest`, `Forbidden`, `NotFound`, `TooManyRequests`, FTP, `ssl`, `socket`, Pillow,
openpyxl…) es 500 genérico: preferible a una clasificación falsa. El rechazo por presupuesto
de BigQuery (A-09) sigue siendo 422 con su mensaje genérico.

Nunca salen al cliente: `str(error)`, `repr`, tipo de la excepción, traceback, SQL, nombres de
proyecto/dataset/tabla, rutas locales o FTP, hostname, usuario FTP, respuesta del servidor FTP,
bytes o detalles del job, tokens ni credenciales. Tampoco hay una variable tipo
`SHOW_INTERNAL_ERRORS`: ni en producción ni en desarrollo se devuelven trazas por la API (en
desarrollo están en la consola).

## Cómo está armado (`app/utils/error_handling.py`)

Orden de los middlewares, de fuera hacia dentro:

```text
SecurityHeadersMiddleware     (A-14) cabeceras de seguridad en TODA respuesta; ver docs/headers-seguridad.md
RequestIdMiddleware           X-Request-ID en TODA respuesta (200, 401, 413, 500, preflight)
  CORSMiddleware              cabeceras CORS (también en los 500)
    UnhandledErrorMiddleware  Exception no controlada -> 500 genérico + log
      BodySizeLimitMiddleware (PERF-4)       413 general: 1 MB para toda escritura sin límite propio
        BodySizeLimitMiddleware (A-08)       413 de importaciones
          BodySizeLimitMiddleware            413 de fotografía de perfil, usuarios y login por usuario
            BodySizeLimitMiddleware          413 del logo de la organización
              BodySizeLimitMiddleware (A-07) 413 de imágenes
                clear_metadata_cache_after_writes
                  Starlette: ExceptionMiddleware (HTTPException, validación, UnsafeFtpValue) -> rutas
```

Por qué un middleware y no solo `@app.exception_handler(Exception)`: ese handler lo ejecuta
`ServerErrorMiddleware`, que está **por fuera** de CORS; la respuesta 500 saldría sin cabeceras
CORS y el navegador la bloquearía. `UnhandledErrorMiddleware` va por dentro de CORS, así el 500
lleva `Access-Control-Allow-Origin`. Se mantiene además `app.add_exception_handler(Exception,
…)` como red de seguridad (formato idéntico) para lo que escape de los middlewares.

- Se captura `Exception`, nunca `BaseException` (`CancelledError`, `SystemExit`,
  `KeyboardInterrupt` siguen su curso).
- Si la respuesta ya empezó a enviarse, no se puede reemplazar: se registra y se vuelve a lanzar.
- Si el cliente corta la conexión (`ClientDisconnect`) se registra a nivel INFO, no como error.
- Los 401/403/404/409/413/422 los resuelve Starlette más abajo: **no llegan** a este middleware.

## Request ID

- Cabecera `X-Request-ID` en todas las respuestas, UUID v4 generado en el backend.
- **No se reutiliza el identificador que envíe el cliente** (no se puede forjar ni inyectar
  texto en los logs). `Access-Control-Expose-Headers` incluye `X-Request-ID` para que el
  frontend pueda leerlo.
- Va también en el JSON del 500/503 (`request_id`): añadir un campo no rompe a los clientes
  que leen `detail`. El frontend actual no lo muestra; soporte puede pedirlo desde la
  cabecera o el cuerpo de la respuesta.
- Se guarda en un `contextvar`: cada petición tiene el suyo (sin variables globales) y lo
  heredan las rutas síncronas que corren en el pool de hilos.
- No es un secreto ni deriva de datos del usuario (no es correo, `usuario_id`, token ni id de
  registro).

## Qué se registra en un 500

Formato (`stderr`, lo recoge Cloud Run):

```text
2026-10-21 12:54:32,285 ERROR [680bc496-73a7-45bd-9e20-6415d2d91043] app.utils.error_handling: Error no controlado en GET /ruta (RuntimeError)
Traceback (most recent call last): ...
```

Timestamp, nivel, `request_id`, método, ruta, tipo de excepción y traceback completo.

- **No** se registran: cabeceras (`Authorization`, cookies), cuerpos de petición (multipart,
  CSV, XLSX, imágenes), *query string* (los filtros del catálogo pueden llevar datos de
  clientes), ni valores de filas. No hay ningún middleware que registre cuerpos.
- Ojo: el mensaje de la excepción forma parte del traceback y puede contener SQL o nombres de
  tablas (p. ej. errores de BigQuery). Es el detalle que se necesita para investigar y por eso
  el log del servicio debe tener acceso restringido.
- Los 5xx no se escriben en la tabla de auditoría (solo en el log). Se conservan las
  auditorías de seguridad existentes (`QUERY_REJECTED_LIMIT`, tablas no administradas…).

## Puntos corregidos en A-10

| Dónde | Antes | Después |
|---|---|---|
| `GET /images/ftp-test` | 500 con `str(error)` (mensaje del servidor FTP) | ruta eliminada en A-19 (404) |
| `GET /images/catalogs/{id}/records/{id}/exists` | 500 con `str(error)` | 500 genérico; 400 de nombre no permitido intacto |
| `GET /organizations` | cualquier error a 500 con `str(error)` (p. ej. el mensaje de BigQuery) | sin captura genérica: un error controlado conserva su código; el resto, 500 genérico |
| Importación (3 sitios: insert/update por lotes) | el mensaje de BigQuery (SQL, tablas, bytes) dentro de `errores[]` | `Fila N: no se pudo guardar` (o el mensaje seguro de A-09 si fue presupuesto); detalle en el log |
| Renombrar imagen con nombre ya existente | `str(error)` de `FileExistsError` | 409 con el mensaje construido en la ruta |
| Borrado de registro: fallo al borrar la imagen en FTP | silenciado | se registra en el log (la respuesta no cambia) |
| `audit_service` | `print` del error | `logger.exception` (con `request_id`) |
| Manejador `UnsafeFtpValue` | `str(error)` | mensaje constante según sea nombre o ruta |
| Cualquier otra excepción no controlada | texto plano "Internal Server Error" sin CORS ni id | JSON genérico + `request_id` + CORS |

## Pruebas

`backend/tests/test_error_handling.py` (40): 500 genérico sin marcadores internos; traceback y
`request_id` en el log; logs sin cabeceras/cuerpo/query; códigos y cabeceras conservados
(400/403/404/409/413/422/503, 401 con `WWW-Authenticate`); validación 422; presupuesto A-09;
errores BigQuery/FTP; CORS en el 500; UUID en todas las respuestas (incluidas 401, 413 y
preflight); 25 peticiones concurrentes con ids distintos; no se atrapa `BaseException`; guardia
de código fuente contra `detail=str(error)`.

## Fuera de alcance (no se tocó)

- `GET /` publica nombre, versión y `environment` de la API (no es un error; pendiente de
  evaluar aparte).
- Una clave faltante en un cuerpo JSON de una ruta con `Body(dict)` (`data["nombre"]`) termina
  en 500 genérico en lugar de 422: no filtra nada; mejorarlo requiere modelos Pydantic.
- Política 403/404 y enumeración de recursos: sin cambios.

## Errores estables de la estructura de campos (Fase 2, Paso D)

Los endpoints `POST /catalogs/{id}/fields/batch` y `PUT /catalogs/{id}/fields/order` devuelven rechazos de validación con **código de máquina estable**: `detail` es un objeto
`{"code", "message", "client_id"?, "field"?, "campo_id"?, "errors": [...]}` (la forma de objeto ya la usa la autorización, `{"code", "message"}`). El primer problema va en `detail`
y todos en `detail.errors`. No incluyen SQL, tablas ni valores internos. Códigos y estados: [`catalog-field-batch-and-reorder.md`](catalog-field-batch-and-reorder.md).

## Mensajes amigables en la interfaz (2026-12-11)

El frontend pasa todo `detail` por `userDetail(...)` (`src/lib/friendlyMessages.ts`): si el texto parece técnico (trazas de excepción o de consulta) se sustituye por un mensaje claro; el detalle sigue en los logs del backend con el `request_id`. Los nombres de columna no llegan a VIEWER/EDITOR (ver `docs/visibilidad-infraestructura.md`).

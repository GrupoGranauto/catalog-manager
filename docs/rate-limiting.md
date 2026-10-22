# Limite de frecuencia de la API (A-15)

Objetivo: que un usuario (o un script con un token robado) no pueda saturar BigQuery, el FTP, la memoria o
la CPU repitiendo operaciones caras, ni usar los endpoints de sesion para forzar validaciones. Complementa a
A-09 (que acota el **costo** de cada consulta) limitando la **frecuencia**; no lo duplica.

## Arquitectura

| Aspecto | Decision |
|---|---|
| Implementacion | `backend/app/utils/rate_limit.py` (limitador, politica, configuracion) y `rate_limited.py` (dependencia de FastAPI). Sin dependencias nuevas |
| Algoritmo | **ventana deslizante exacta**: como mucho N peticiones en cualquier intervalo de T segundos; `Retry-After` = lo que realmente falta para que salga la marca mas antigua |
| Almacenamiento | memoria del proceso (diccionario ordenado de cubos con una cola de marcas de tiempo) |
| Alcance | **por instancia**, no global (ver "Cloud Run") |
| Concurrencia | un `threading.Lock` con seccion critica minima (sin `await` ni E/S dentro); valido para rutas async y para las sincronas del pool de hilos. Probado con 64 hilos y 30 peticiones concurrentes: nunca pasan mas de N |
| Reloj | `time.monotonic()` (inyectable en las pruebas); no depende del reloj de pared |
| Memoria | cada cubo guarda como maximo N marcas; purga de cubos vencidos cada 256 claves nuevas y al llenarse; tope `RATE_LIMIT_MAX_KEYS` (10 000) con descarte de los menos usados; el aviso de log tambien esta acotado |
| Costo por peticion | solo memoria (sin BigQuery, red, disco ni Secret Manager) |

### Comparacion de opciones (por que en memoria)

| Opcion | Veredicto |
|---|---|
| En memoria por instancia | **elegida**: sin infraestructura nueva, suficiente como mitigacion de aplicacion mientras no haya despliegue ni trafico real |
| Redis / Memorystore | limite global exacto, pero agrega infraestructura, costo y un punto de fallo; no se justifica todavia |
| Cloud Armor / API Gateway | buena opcion para un limite global en el borde; requiere balanceador/gateway y decisiones de A-26; futura |
| Firestore / BigQuery | **no apropiados**: latencia y costo por peticion; un limitador no debe escribir en BigQuery |

## Donde se aplica y a quien

- **Dependencia por router** (`include_router(..., dependencies=[Depends(enforce_rate_limit)])` en `main.py`): auth,
  organizations, images, catalogs, users y admin. `GET /health` y `GET /` no la llevan (monitoreo).
- Depende de `get_current_user`: primero se valida el token (A-02), despues se cuenta. La **identidad** es el
  `usuario_id` (UUID interno, no es PII). No se usan correo, cuerpo, query ni cabeceras del cliente.
- **SUPER_ADMIN** tambien esta limitado (mismas categorias).
- Los preflight CORS (`OPTIONS`) los responde `CORSMiddleware` antes de llegar: **no consumen cuota**.
- La clave del cubo es `CATEGORIA:usuario_id`. La categoria sale de la **plantilla** de la ruta
  (`/catalogs/{catalog_id}/export`), nunca de la URL con ids ni de la query: cambiar `catalog_id`, `registro_id`,
  `?page=`, `?search=` o `?filters=` no crea cubos nuevos ni evade el limite, y no se multiplica la cuota
  cambiando de organizacion.
- Una ruta nueva que no este en `POLICY_TABLE` cae en `READ` (GET/HEAD) o `WRITE` (el resto); una prueba obliga a
  clasificar explicitamente cualquier ruta cara.

## Politica (valores por defecto)

| Categoria | Endpoints | Limite | Ventana | Clave |
|---|---|---:|---:|---|
| `READ` (defecto GET) | organizaciones, catalogos, esquema, estado de tabla, detalle de registro, `/auth/me` | 120 | 60 s | usuario |
| `EXPENSIVE_READ` | `GET /catalogs/{id}/records` (conteo + pagina), `GET /catalogs/{id}/records/distinct` | 90 | 60 s | usuario |
| `WRITE` (defecto POST/PUT/DELETE) | alta/edicion/baja de registros, campos y catalogos; solicitudes de borrado | 60 | 60 s | usuario |
| `DDL` | `POST /catalogs/{id}/create-table` | 10 | 10 min | usuario |
| `EXPORT` | `GET /catalogs/{id}/export`, `GET /catalogs/{id}/import-template` | 6 | 5 min | usuario |
| `IMPORT` | `POST /catalogs/preview-file`, `POST /catalogs/import-file`, `POST /catalogs/{id}/import-records` (comparten cubo) | 10 | 10 min | usuario |
| `UPLOAD` | `POST /images/catalogs/{id}/records/{id}` | 30 | 5 min | usuario |
| `IMAGE_CHECK` | `GET /images/catalogs/{id}/records/{id}/exists` | 300 | 60 s | usuario |
| `ADMIN` | solo SUPER_ADMIN: roles, auditoria, organizaciones (alta/edicion), solicitudes de borrado, reintento de limpieza de imagenes (A-28) | 30 | 60 s | usuario |
| `AUTH_FAILURES` | fallos de autenticacion (401/403 y cabeceras mal formadas) | 60 | 60 s | **IP** |

Por que estos numeros (no son "100 por minuto para todo"):

- `IMAGE_CHECK` es la categoria mas holgada porque el frontend pide **una comprobacion por fila**: una pagina de 50
  registros con imagen son 50 peticiones en pocos segundos. 300/min deja ~6 paginas por minuto. Cada una abre una
  conexion FTP: la solucion de fondo (una sola peticion por pagina) queda como mejora futura.
- `EXPENSIVE_READ` 90/min: el buscador ya espera 350 ms (debounce) y la paginacion ~1 clic por segundo; cada
  peticion son 1-2 consultas acotadas por A-09 (hasta 1 GiB facturado).
- `EXPORT` 6 por 5 min: un analista puede exportar varios catalogos seguidos, pero no 100 veces. A-09 ya limita filas.
- `IMPORT` 10 por 10 min: preview e importacion suman 2 por archivo; el semaforo de 3 importaciones concurrentes por
  instancia (A-08) se conserva.
- `UPLOAD` 30 por 5 min: edicion normal con fotos; no bloquea una sesion de captura.

## Configuracion

Variables de entorno (o `.env`); **se validan al arrancar** y un valor `<= 0`, no numerico o absurdamente alto
**impide arrancar** (nunca queda "sin limite" por un error de escritura):

| Variable | Defecto | Rango |
|---|---|---|
| `RATE_LIMIT_<CATEGORIA>_REQUESTS` | segun la tabla | 1 – 10 000 |
| `RATE_LIMIT_<CATEGORIA>_WINDOW_SECONDS` | segun la tabla | 1 – 86 400 |
| `RATE_LIMIT_TRUSTED_PROXY_HOPS` | `0` | 0 – 5 |
| `RATE_LIMIT_MAX_KEYS` | `10000` | 100 – 1 000 000 |
| `RATE_LIMIT_ENABLED` | `true` | **`false` solo fuera de produccion** (en produccion impide arrancar) |

`<CATEGORIA>` = `READ`, `EXPENSIVE_READ`, `WRITE`, `DDL`, `EXPORT`, `IMPORT`, `UPLOAD`, `IMAGE_CHECK`, `ADMIN`,
`AUTH_FAILURES` (la categoria `FTP_TEST` se retiro con la ruta, A-19; una variable `RATE_LIMIT_FTP_TEST_*` antigua se ignora). Para ajustar un valor: cambiar la variable del servicio y redesplegar; subir un limite
solo si hay evidencia de uso legitimo bloqueado (los 429 salen en el log con la categoria).

## Respuesta 429

```text
HTTP/1.1 429 Too Many Requests
Retry-After: 200                  <- segundos reales hasta que se libere un hueco (>= 1, redondeado hacia arriba)
X-Request-ID: <uuid>              <- A-10
Access-Control-Allow-Origin: ...  <- CORS conservado
X-Content-Type-Options / X-Frame-Options / Referrer-Policy / Content-Security-Policy  <- A-14
{"detail":"Demasiadas solicitudes. Intenta nuevamente en unos segundos."}
```

El cuerpo no incluye identidad, IP, clave del cubo, contador ni algoritmo. El 429 sale **antes** del trabajo caro:
una exportacion rechazada no consulta BigQuery; una importacion o preview no lee ni parsea el archivo; una subida
no conecta al FTP ni procesa la imagen. Limite conocido: el cuerpo multipart ya fue **recibido** (acotado a 10 MB
de importacion / 5 MB de imagen por A-07/A-08) cuando FastAPI ejecuta la dependencia; un limite previo a la lectura
exigiria validar el token en un middleware.

## Identidad previa a la autenticacion y X-Forwarded-For

- **Cubo de fallos por IP** (`AUTH_FAILURES`): cada 401/403 (token invalido, no registrado, dominio no permitido,
  cabecera mal formada) cuenta contra la IP. Con 60 fallos en 60 s, los tokens **que no estan en la cache de
  validacion (60 s)** reciben 429 **sin gastar** criptografia ni consultas a BigQuery. Los tokens ya validados siguen
  pasando, asi que un NAT compartido solo pierde la *re*validacion mientras dura el abuso. Un token valido pero de
  una cuenta no registrada (que dispararia una consulta a BigQuery por peticion) tambien cuenta como fallo.
- **IP del cliente**: por defecto es la **IP del socket** y `X-Forwarded-For` se **ignora** (nadie puede cambiar su IP
  enviando esa cabecera). Con `RATE_LIMIT_TRUSTED_PROXY_HOPS=N` se toma el N-esimo valor **contando desde la derecha**:
  cada proxy de confianza agrega al final la IP de quien se le conecto, asi que lo que escribio el cliente queda a la
  izquierda y no se usa. Si la cabecera trae menos valores de los esperados o uno no valido, se vuelve a la IP del
  socket.
- **uvicorn** se arranca con `--no-proxy-headers` (Dockerfile): por defecto uvicorn confia en `X-Forwarded-For`
  cuando la conexion viene de `127.0.0.1` y reescribe la IP del cliente (se comprobo en una prueba real: un cliente
  local rotaba de IP con solo cambiar la cabecera).

## Cloud Run (aun sin desplegar)

| Pregunta | Respuesta |
|---|---|
| Limite global | **No** |
| Por instancia | **Si**: cada instancia (un proceso uvicorn, sin `--workers`) lleva sus propios contadores |
| Efecto de varias instancias | el limite efectivo por usuario puede llegar a `N x instancias`; con `--max-instances 3` (runbook, A-26) como maximo 3x |
| IP del cliente | **pendiente de verificar al desplegar**: por defecto el backend ve la IP del proxy de Google (todos los clientes compartirian el cubo de fallos). Con Cloud Run directo suele bastar `RATE_LIMIT_TRUSTED_PROXY_HOPS=1`; con balanceador externo, 2. Verificar con una peticion que envie un `X-Forwarded-For` falso a la izquierda y comprobar que la IP contada es la real. En produccion con 0 saltos el backend registra una advertencia al arrancar |
| Accion futura | si crece el trafico o el riesgo: limite global en el borde con Cloud Armor / API Gateway, o un almacen distribuido (Memorystore). A-26 define `max-instances` y `concurrency`, que acotan cuanto se amplifica el limite por instancia |

## Logging

- Nivel **WARNING**, **una vez** por rechazo "nuevo" de cada cubo (no por cada 429) y, para el cubo previo a
  autenticacion, una vez por ventana por IP: un ataque no puede inundar el log.
- Campos: `request_id` (el de A-10, por contextvar), `categoria`, `ruta` (la plantilla, sin ids) e `id` seudonimizado
  (primeros 10 hex de un SHA-256 de la clave).
- Nunca: token, correo, IP en claro, cuerpo, archivo, query.
- **No** se escribe nada en la tabla de auditoria de BigQuery: un ataque no debe convertirse en mas escrituras.

## Exclusiones

| | Motivo |
|---|---|
| `OPTIONS` (preflight CORS) | lo responde el middleware de CORS antes del limitador; no debe consumir cuota |
| `GET /health` | monitoreo |
| `GET /` | no es una operacion costosa |
| `/docs`, `/redoc`, `/openapi.json` | solo existen fuera de produccion |

## Frontend

- El backend devuelve `detail` legible; los componentes que ya muestran `errorData.detail` (exportar, importar,
  guardar, tabla de registros) muestran el mensaje del 429 sin cambios.
- La pagina de error de una organizacion (`error.tsx`) muestra "Demasiadas solicitudes" para un `Error API: 429`.
- No hay reintentos automaticos: el unico temporizador es el *debounce* de 350 ms del buscador. Los botones de
  exportar, importar y guardar ya se deshabilitan mientras la operacion esta en curso.

## Como probar

```powershell
cd backend; python -m unittest discover -s tests -p "test_rate_limit.py"   # 70 pruebas, sin esperas reales

# Servidor real: 60 tokens invalidos distintos -> 401; el 61.o -> 429 (con Retry-After)
uvicorn app.main:app --port 8000 --no-proxy-headers
```

Las pruebas usan un reloj falso, la app ASGI real y contadores en lugar del trabajo caro (BigQuery/FTP/Pillow/
parseo) para comprobar que un 429 no lo ejecuta.

## Fuera de alcance

- Limite global distribuido (ver arriba) y `max-instances`/`concurrency` (A-26).
- Una sola peticion por pagina para las comprobaciones de imagen (mejora del frontend).
- Mejoras de auditoria (A-16).

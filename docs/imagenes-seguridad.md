# Subida de imágenes: controles de seguridad (A-07)

Qué se publica por FTPS es siempre una imagen **generada de nuevo por el backend**.
La extensión y el `Content-Type` son solo indicios; la autoridad es el contenido.

## Riesgo original

`POST /images/catalogs/{catalogo}/records/{registro}` hacía `await file.read()` (el
archivo entero en memoria) y **después** comparaba con 5 MB (respondiendo 400), no
miraba el contenido (solo la extensión), no limitaba dimensiones ni procesaba la imagen
y `STOR` sobrescribía en silencio. Un `.php` renombrado a `.png`, un polyglot (imagen
válida + código al final), una "bomba" de dimensiones o la foto de otro registro con el
mismo nombre llegaban al FTPS.

## Flujo actual

```
petición → límite del cuerpo (ASGI) → permisos/campo/extensión → nombre y carpeta (A-01)
→ lectura por bloques (≤ 5 MB) → firma real → Pillow abre y decodifica → dimensiones
→ orientación EXIF → recodificación sin metadatos → ≤ 5 MB → colisión → FTPS
```

Todo lo anterior a "colisión" ocurre **antes de abrir ninguna conexión FTP**.

1. **Límite del cuerpo** (`app/utils/body_limit.py`, middleware ASGI). Starlette recibe
   y analiza todo el multipart antes de llamar a la ruta, así que un límite solo en el
   handler llega tarde. El middleware corta durante la recepción: si `Content-Length`
   ya supera el límite (5 MB + 64 KiB de multipart) responde **413** sin leer nada;
   además cuenta los bytes **reales** conforme llegan y, al pasar el límite, deja de
   leer y responde 413 (un cliente que omite o falsea `Content-Length` no lo evita). El
   413 lleva cabeceras CORS. Solo aplica a esta ruta (importaciones: A-08).
2. **Lectura por bloques** (`read_upload_limited`, 64 KiB): nunca `read()` completo; se
   detiene en cuanto supera 5 MB (413). Exactamente 5 MB se acepta, un byte más no.
3. **Validación y recodificación** (`app/services/image_service.py`,
   `process_uploaded_image`), una sola función para todo.

## Límites

| Constante | Valor |
|---|---|
| `MAX_FILE_SIZE` | 5 MB (tanto el archivo recibido como el recodificado) |
| `MAX_WIDTH` / `MAX_HEIGHT` | 10 000 px |
| `MAX_PIXELS` | 30 000 000 (30 MP) |
| `MAX_CONCURRENT_PROCESSING` | 2 imágenes procesándose a la vez |
| `MULTIPART_OVERHEAD` | 64 KiB (cabeceras multipart sobre el archivo) |

Una foto de teléfono (12–24 MP) cabe. 30 MP son ~120 MB decodificados en RGBA; con 2
procesamientos simultáneos entra en una instancia de 512 MiB. Las protecciones de
Pillow (`DecompressionBombWarning/Error`, 89 MP por defecto) **siguen activas**; el
límite propio es más estricto y se comprueba con la cabecera, antes de decodificar.

## Formatos y recodificación

| Formato | Extensiones | Política |
|---|---|---|
| JPEG | `.jpg`, `.jpeg` | firma `FF D8 FF`; se recodifica como JPEG (calidad 90, baja hasta 50 si el resultado superara 5 MB); gris se conserva, CMYK → RGB |
| PNG | `.png` | firma de 8 bytes; se recodifica como PNG (`optimize`); **conserva transparencia** (RGBA, paleta con alfa) |
| WEBP | `.webp` | `RIFF....WEBP`; se recodifica como WEBP (calidad 90; sin pérdida si el original era `VP8L`); conserva alfa |

- La **extensión debe coincidir con el formato real** (`.jpg` y `.jpeg` son ambos JPEG);
  si no, 400. El **Content-Type** solo se rechaza si afirma algo distinto al contenido
  (`text/html`, `image/png` sobre un JPEG…); vacío o `application/octet-stream` se
  aceptan.
- `Image.open(..., formats=[formato esperado])`: el decodificador queda limitado al
  formato esperado (sin TIFF, GIF, PDF, EPS, etc.).
- PNG animado (APNG) y WEBP animado: se conserva solo el primer fotograma (GIF no se admite).
- No se cambian los nombres de archivo ni se relaja A-01.

## Metadatos y polyglots

- **EXIF, GPS, XMP, ICC, comentarios JPEG y texto de PNG se eliminan**: la imagen se
  guarda sin pasar ninguno de esos datos. La **orientación EXIF se aplica a los
  píxeles** antes de eliminarla (la foto no queda girada).
- Como el archivo publicado se genera de nuevo, **cualquier byte agregado** (PHP, JS,
  ZIP tras el fin de la imagen, comentarios) **no aparece** en el resultado. Una imagen
  válida con basura al final se acepta, pero lo que se publica ya no la contiene.

## Sobrescritura

El nombre del archivo sale del campo `campo_nombre_imagen` del registro (A-01), así que
dos registros con el mismo valor (o con valores que normalizan igual, p. ej.
`Juan Perez` y `Juan_Perez`) generan el mismo archivo. Política:

- Un registro **solo puede reemplazar su imagen actual** (el archivo coincide con el valor
  ya guardado en ese campo del registro): se reemplaza como siempre.
- Si el archivo **ya existe y no es la imagen guardada de este registro** (otro registro o
  otro catálogo de la organización), **409** y no se sobrescribe.
- Decisión funcional pendiente: para subir foto a un registro cuyo nombre colisiona hay
  que cambiar el valor del campo que nombra la imagen (renombrar ya devolvía 409 si el
  destino existe). Una opción futura es incorporar el `registro_id` al nombre, pero
  cambiaría las URL existentes. Un archivo "huérfano" (sin registro) también bloquea
  hasta borrarlo. Hay una ventana mínima entre comprobar y subir (el FTP no ofrece
  `STOR` exclusivo).

## Errores HTTP

| Código | Cuándo | Mensaje |
|---|---|---|
| 413 | cuerpo o archivo > 5 MB (o recodificado > 5 MB) | La imagen supera el límite de 5 MB |
| 400 | formato/extensión no permitidos, firma o contenido no válidos, corrupto, truncado, extensión ≠ formato, `Content-Type` incoherente, dimensiones fuera de límite, WEBP no disponible | Archivo de imagen no válido (o el mensaje de formato) |
| 409 | colisión con la imagen de otro registro | Ya existe una imagen con ese nombre que no pertenece a este registro |
| 500 | fallo inesperado (p. ej. FTP) | No se pudo guardar la imagen (el detalle va solo al log) |

Nunca se devuelven trazas, mensajes internos de Pillow ni rutas del FTP.

## Dependencia

`Pillow==13.0.0` (en `backend/requirements.txt`). **No usar 12.3.0 ni anteriores**: tienen
9 vulnerabilidades conocidas corregidas en 13.0.0, entre ellas un desbordamiento de heap
en `ImagingJpegDecode`. `pip check` sin problemas; OSV sin avisos para 13.0.0.

**WEBP en desarrollo Windows:** una directiva de Control de aplicaciones puede bloquear
el binario `_webp` de Pillow 13.0.0 ("DLL load failed … bloqueó este archivo"). En ese caso
los tests de WEBP se omiten y un `.webp` recibe 400 ("El servidor no puede procesar
imágenes WEBP"); con `ENVIRONMENT=production` el servicio **no arranca** si falta WEBP, y
el `Dockerfile` falla al construir la imagen si Pillow no trae el codec. La lógica WEBP se
validó con Pillow 12.3.0 (68 tests, sin omitir); falta ejecutar la suite una vez con 13.0.0
en Linux/CI (A-22).

## Ver la foto guardada

`GET /images/catalogs/{catalog_id}/records/{registro_id}?field_name=…` entrega la foto de un registro a quien tenga `READ` en el catálogo (D6). No recibe ni devuelve el nombre del archivo ni su ruta; el tipo sale del contenido, con un tope de 10 MB, y la respuesta es `private, no-store`. Los catálogos históricos responden 404.

## Alta, reemplazo y renombrado recuperables (E3)

Apagados por omisión. Ver `adr-e3-alta-con-fotografia.md`.

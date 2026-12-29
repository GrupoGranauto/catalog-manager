# Logos por organización

Cada organización puede tener su propio logo. Se muestra arriba a la izquierda (barra lateral) mientras el usuario trabaja **dentro** de esa organización:

| Dónde está el usuario | Logo |
|---|---|
| Inicio, Accesos, Solicitudes de borrado, `/organizations/new`, login | Logo general de Catalog Manager (`DEFAULT_LOGO`) |
| `/organizations/{id}` y cualquier página anidada (catálogos, campos, importar, roles, auditoría…) con logo | Logo de la organización |
| Dentro de una organización **sin** logo, o si el logo no se pudo cargar | Logo general de Catalog Manager |

**La ruta física del archivo nunca llega al navegador.** El navegador solo recibe los *bytes* de la imagen.

## Almacenamiento (FTPS)

```text
{ruta_ftp_base de la organización}/_branding/logo.<ext>      ext = png | jpg | webp
```

- Usa el FTPS actual (`ftp_service`) y la `ruta_ftp_base` **real** de cada organización (no se asume un formato único; si la base es `/public_html/Fotos/Mena/Personal/`, el logo va en `/public_html/Fotos/Mena/Personal/_branding/`).
- No hay Base64 en BigQuery, ni GCS, ni archivos en el filesystem de Railway.
- La carpeta `_branding` se crea la primera vez.
- Se aplican las validaciones de A-01 (`safe_directory`, `OrgFolder`): la carpeta queda confinada a la de la organización y un `ruta_ftp_base` inválido nunca llega al servidor FTP.
- El nombre físico lo genera el servidor: **siempre** `logo.png`, `logo.jpg` o `logo.webp` según el formato real de la imagen. El nombre del archivo subido se descarta (`../../logo.png` o `mi/logo.jpg` no tienen ningún efecto).
- `branding_storage.py` solo usa la API pública de `ftp_service` (`connect`, `remote_path` si existe), igual que `ftp_trash`; no depende de una eventual jaula del hosting (A-05, cancelada; no existe `FTP_CHROOT` en el código).

## Referencia en BigQuery: `organizaciones.logo_ruta`

- Columna existente, clasificada **INTERNAL_ONLY** (`visibility.py`): **nunca** sale del backend, ni para VIEWER/EDITOR ni para ADMIN/SUPER_ADMIN. No se añadió ninguna otra columna.
- Guarda solo la referencia **relativa**: `_branding/logo.webp`. Sin host, usuario FTP, ruta absoluta ni URL pública.
- Al leerla se valida de forma estricta (`^_branding/logo\.(png|jpg|webp)$`); cualquier otro valor (`../`, rutas absolutas, `.php`, `.svg`…) se trata como logo no encontrado y no llega al FTPS.
- Solo `branding_service.py` lee y escribe la columna (hay una prueba que lo exige).

## Autorización

Se reutiliza `authorize_organization` y la matriz de siempre (no hay una tercera implementación). El backend calcula el alcance con los roles que resolvió él; la organización de la URL del navegador no autoriza nada.

| Perfil | Ver el logo (`GET`) | Cambiar / quitar (`PUT` / `DELETE`) |
|---|---|---|
| VIEWER con acceso efectivo (≥ 1 catálogo asignado en la organización) | sí | **no** (403) |
| EDITOR con acceso efectivo | sí | **no** (403) |
| VIEWER/EDITOR sin catálogos asignados | 403 | 403 |
| ADMIN de esa organización | sí | **sí** |
| ADMIN de otra organización | 403 | 403 |
| SUPER_ADMIN | sí | **sí** |

Gestionar el logo usa el permiso `MANAGE_CATALOG` (solo ADMIN y SUPER_ADMIN lo tienen).

## API

| Ruta | Acción |
|---|---|
| `GET /organizations/{id}/logo` | bytes de la imagen con `Content-Type` correcto (`image/png`, `image/jpeg`, `image/webp`) |
| `PUT /organizations/{id}/logo` | sube o reemplaza (multipart, campo `file`). Se usa `PUT` porque CORS solo permite `GET/POST/PUT/DELETE/OPTIONS` |
| `DELETE /organizations/{id}/logo` | quita el logo (`logo_ruta = NULL`) y borra el archivo |

### GET

Cabeceras: `ETag` (hash del contenido), `Cache-Control: private, no-cache` (el navegador siempre revalida con `If-None-Match` y recibe `304` si no cambió; así un logo reemplazado se ve de inmediato), `X-Content-Type-Options: nosniff`. No lleva ninguna ruta.

El servidor guarda en memoria el logo de cada organización (y el «sin logo») durante 10 minutos (PERF-5): la revalidación no vuelve a consultar BigQuery ni a descargar el archivo. Subir o quitar el logo invalida la copia en el proceso; la autorización se comprueba siempre antes de servirla.

| Situación | Respuesta |
|---|---|
| Sin logo configurado | `404 LOGO_NOT_CONFIGURED` |
| `logo_ruta` existe pero el archivo no está en el FTPS | `404 LOGO_NOT_FOUND`. Se registra la inconsistencia en el log; **no** se borra `logo_ruta` desde un GET |
| FTPS caído o error del servidor FTP | `503 LOGO_UNAVAILABLE`, mensaje genérico; detalle solo en el log |
| Sin acceso a la organización | `403` |

Ningún mensaje contiene rutas (`/public_html/...`), host, usuario ni respuestas del FTP (`550 ...`).

### PUT (subir o reemplazar)

Validaciones (las mismas de las fotos de registros, `image_service`, sin duplicar código):

1. permiso (antes de procesar nada);
2. extensión `.png`, `.jpg`, `.jpeg` o `.webp` (**SVG no se admite** en esta fase);
3. lectura por bloques con tope de **2 MB** (el de las fotos de registros sigue en 5 MB; el middleware corta el cuerpo durante la recepción con `413` y el mensaje «supera el límite de 2 MB»);
4. firma real del archivo y coherencia con la extensión, `Content-Type` declarado solo si contradice, Pillow decodifica, dimensiones/píxeles máximos;
5. **recodificación** sin metadatos (EXIF, GPS, ICC, XMP): los bytes publicados los genera el backend.

No hay redimensionado, recorte ni editor. El frontend dibuja con `object-fit: contain`.

Reemplazo seguro, en este orden:

1. se sube el archivo nuevo al FTPS;
2. se actualiza `logo_ruta`;
3. se eliminan los demás `logo.*` de la carpeta (otra extensión). Si esto falla, no se rompe el logo nuevo: queda una limpieza pendiente y **el siguiente alta vuelve a barrer** (los nombres son fijos).

Si falla la subida, la organización conserva su logo. Si falla BigQuery después de subir, se retira el archivo nuevo (salvo que tuviera el mismo nombre que el vigente) y la organización conserva el anterior.

### DELETE (quitar)

1. `logo_ruta = NULL` (el logo general vuelve al instante);
2. se borra el archivo físico; si falla, se registra y el siguiente alta lo barre;
3. quitar un logo que no existe es idempotente (200, `removed: false`, sin auditoría).

## Auditoría

`ORG_LOGO_CHANGED` (con `extension`, `size_bytes` y `replaced`) y `ORG_LOGO_REMOVED`: actor, organización, acción y fecha. **Nunca** ruta FTP, credenciales ni bytes.

## Errores

El cliente solo ve mensajes genéricos, por ejemplo «No fue posible guardar el logo de la organización.» El detalle técnico va al log del servidor. Un fallo del FTPS no convierte el branding en un fallo de la plataforma.

## Frontend

- `GET` necesita `Authorization: Bearer ...`, que una etiqueta `<img src="https://backend/...">` no envía. Por eso el logo se pide con `authFetch`, se recibe como `Blob` y se muestra con una URL de objeto (`URL.createObjectURL`).
- **Cache**: en memoria, por organización y solo durante la sesión de la pestaña (nunca `localStorage`). Se guarda el `Blob` (no la URL de objeto). Cada pantalla crea su URL y la **revoca** al cambiar de organización o al desmontar. Un `404` se recuerda; un fallo transitorio (`403`, `503`, red) no, y se reintenta en la siguiente navegación.
- Al subir, cambiar o quitar el logo se invalida la cache de esa organización y se avisa a los componentes abiertos (evento `organization-logo-changed`).
- La organización actual **se deriva de la URL** (`parseShellPath`); no hay un segundo estado. Cualquier fallo del logo (sin logo, sin acceso, FTPS caído, imagen rota) cae al `DEFAULT_LOGO`: la navegación nunca se bloquea.
- Sección **Logo de la organización** en la página de la organización: solo se dibuja si el backend envió la metadata administrativa (SUPER_ADMIN y ADMIN de esa organización). VIEWER y EDITOR no ven controles. Tiene vista previa del archivo elegido, **Cambiar logo** y **Quitar logo** (con confirmación). El backend vuelve a autorizar cada petición.
- En el menú lateral (fondo oscuro) el logo se dibuja sin pastilla. Si es una figura de **varios colores** sobre fondo transparente (un color junto con gris o negro, o tonos separados por más de 60°, cada parte con al menos 8 %) conserva sus colores sobre una **placa blanca** (en tema oscuro, también en tarjetas y vistas previas), salvo que más del 15 % sea casi blanco. Si es una figura de un solo color sobre fondo transparente se muestra en **blanco** (filtro CSS `brightness-0 invert`); sin transparencia, o si lo visible es un bloque casi macizo (cubre más del 75 % del rectángulo que lo encierra: rectángulo, esquinas redondeadas, círculo), se muestra con sus colores para no convertirlo en una mancha blanca. La decisión la toma el navegador leyendo los píxeles (`lib/logoTransparency.ts`): el archivo no se modifica, no se genera una segunda imagen y no se quita ningún fondo; aplica también a los logos ya subidos, sin volver a cargarlos.
- En cabecera, tarjetas e identidad (superficie `primary-soft`) el logo conserva sus colores en tema claro; en tema oscuro, una figura sobre fondo transparente se muestra también en blanco para que tenga contraste. La sección de administración muestra, además, la vista previa sobre el menú lateral antes de subir el archivo.
- Para la versión blanca se recomienda un PNG (o WEBP) con fondo transparente. Limitación: un detalle opaco de otro color dentro de la figura (p. ej. letras blancas sobre un emblema) queda blanco como el resto.

## Seguridad

- CORS no cambia (sin `*`; sigue limitado al frontend de Railway); la CSP del frontend ya admitía `img-src 'self' blob:`.
- Los VIEWER/EDITOR **no** reciben `logo_ruta` en `GET /organizations` (se mantiene lo de `8ce7fbf`). Tampoco lo recibe el ADMIN: la columna es INTERNAL_ONLY.
- No se tocó la cuenta FTP exclusiva / `FTP_CHROOT` / rotación de secretos (A-05).

## Operación inicial

Ninguna organización tiene logo todavía (`logo_ruta` vacío); todas siguen mostrando el logo general. Los logos se suben desde la interfaz con una cuenta ADMIN/SUPER_ADMIN y autorización explícita para la organización que corresponda. Las pruebas automáticas usan un FTPS y una BigQuery en memoria: nunca escriben en producción.

## Checklist de QA manual antes del push

No ejecutar contra una organización productiva sin autorización.

```text
[ ] Inicio muestra el logo de Catalog Manager
[ ] Entrar a una organización sin logo → sigue el logo de Catalog Manager
[ ] ADMIN (o SUPER_ADMIN) sube un logo PNG/JPG/WEBP
[ ] El logo aparece arriba a la izquierda
[ ] Entrar a un catálogo (y a Campos/Importar) → el logo permanece
[ ] Regresar al inicio → logo de Catalog Manager
[ ] Entrar a otra organización con logo propio → su logo, no el anterior
[ ] Reemplazar el logo (otra extensión) → cambia, y solo queda un logo.* en la carpeta
[ ] Quitar el logo → vuelve el fallback
[ ] VIEWER y EDITOR ven el logo pero no ven la sección ni los controles
[ ] Pestaña Network: nunca aparece una ruta FTP (/public_html, _branding) ni logo_ruta
[ ] GET /organizations (VIEWER/EDITOR) no incluye logo_ruta
[ ] Con el FTPS apagado (si es posible probarlo) la app sigue navegando con el logo general
```

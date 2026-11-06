# Política de exportaciones y exposición de fotografías (A-30)

Fila del plan: *"Decidir política de exportación para VIEWER y clasificación de fotos como públicas"* (responsable: Negocio/Seg). Es una
**decisión de negocio**, no solo un cambio de código. Aquí se aplican todos los controles técnicos posibles y se dejan explícitas las
decisiones que no se pueden inventar. Estado: **PARCIAL**.

## A. Exportación

### Inventario

| Ruta | Rol/permiso | Alcance | Formato | Límite |
|---|---|---|---|---|
| `GET /catalogs/{catalog_id}/export` | `Permission.EXPORT` (VIEWER, EDITOR, ADMIN, SUPER_ADMIN) | catálogo → organización real resuelta en el servidor | CSV o XLSX | `MAX_EXPORT_ROWS` (50 000), filas × columnas ≤ 1 000 000, `maximum_bytes_billed` 2 GiB (operación `export-records`, A-09), rate limit categoría `EXPORT` (A-15) |
| `GET /catalogs/{catalog_id}/import-template` | `Permission.IMPORT_RECORDS` | solo cabeceras del catálogo, sin filas | XLSX | — |

No hay otras rutas de descarga. El frontend (`ExportButton`) manda `format`, `columns`, `filters` y `search` (la vista actual del usuario). Ocultar el botón no es
autorización: el backend es definitivo y verifica `Permission.EXPORT` sobre la organización del catálogo.

### Controles aplicados (A-30)

- **Scope**: `catalog_id` → `authorize_catalog` (organización real) → proyecto/dataset/tabla del catálogo. La ruta no acepta organización, proyecto, dataset ni tabla del cliente. Un usuario de la
  organización A con el `catalog_id` de la B recibe 403 y no se llama a BigQuery.
- **Columnas**: `columns` ∩ esquema del catálogo; `*`, expresiones, alias, funciones o campos inexistentes devuelven 400 antes de BigQuery.
  **Cambio A-30**: la consulta ya no hace `SELECT *`; lee únicamente las columnas que se exportan (citadas, A-29). Las columnas internas
  (`registro_id`, `fecha_creacion`, `fecha_actualizacion`, `creado_por`, `actualizado_por`) no se leen de la tabla ni van al archivo; era ya el comportamiento del archivo, ahora también de la consulta.
- **Filtros/búsqueda**: los mismos de la pantalla (A-09/A-29): campo del esquema, sin operadores libres, valores como parámetros.
- **Límites**: sin límite nuevo; se reutilizan los centrales de A-09. Se pide `max + 1` filas; si no caben, 400 y rechazo auditado. Prueba de que la exportación aplica `LIMIT`, `maximum_bytes_billed` y etiquetas.
- **Auditoría (A-16)**: `EXPORT_RECORDS` con actor del servidor, organización, catálogo, `row_count`, `column_count`, `format`, `filters_applied`, `search_applied`. Nunca filas, valores, SQL ni el texto de búsqueda.
  Un rechazo por límite se audita como `QUERY_REJECTED_LIMIT`. Los errores salen sanitizados (A-10).
- **Fórmulas en CSV/XLSX**: el CSV antepone `'` a los textos que empiezan con `= + @ TAB CR` y, **cambio A-30**, también `-` (solo para texto: un número negativo sigue siendo número). En XLSX las celdas de texto se
  guardan como tipo texto, así que no se evalúan. No es SQL injection: es la apertura del archivo en Excel/Sheets.
- **Nombre del archivo**: fijo `export_<fecha>.<csv|xlsx>`; `format` solo admite esos dos valores. Sin datos ni entrada libre.
- **Archivos temporales**: no hay; el archivo se arma en memoria y se devuelve (sin disco, sin reutilización entre usuarios; compatible con el filesystem efímero de Cloud Run).
- **Datos personales**: el archivo contiene los campos de negocio del catálogo, que pueden incluir datos personales (p. ej. correo, teléfono, nombre en catálogos de asesores). No se mantiene una lista de
  nombres "sensibles" (no es fiable). La protección es: autorización por organización/catálogo, política de rol, límites y auditoría.

### Política de VIEWER (decisión PENDIENTE)

Evidencia revisada: `docs/autorizacion.md` (matriz A-17: VIEWER = `READ` + `EXPORT`), `Permission`/`ROLE_PERMISSIONS`, frontend (el botón Exportar depende de lo que carga la vista, sin una regla de rol propia)
y pruebas. **Ninguna fuente declara que VIEWER deba o no deba descargar el conjunto completo**: el permiso `EXPORT` salió de la migración de A-17, que conservó el comportamiento previo.
No hay evidencia suficiente para restringirlo ni para ratificarlo, así que no se cambió.

Una exportación masiva tiene más riesgo de exfiltración que leer registros paginados (hasta 50 000 filas en una petición, aunque auditada y con el rate limit de la categoría `EXPORT`, 6 por 5 minutos por defecto).

| Opción | Efecto técnico |
|---|---|
| 1. Mantener VIEWER+ (vigente en el código local) | sin cambios; la prueba `test_viewer_puede_exportar_…` documenta la decisión |
| 2. EDITOR+ | quitar `Permission.EXPORT` de `_VIEWER` en `app/utils/authorization.py` (un solo lugar), actualizar `docs/autorizacion.md`, `EXPECTED` de `test_authorization.py`, el manifiesto de `test_route_auth.py` y ocultar el botón a VIEWER en el frontend |
| 3. VIEWER con tope menor | nuevo límite de filas por rol (requiere definir el número) |

## B. Fotografías

### Cómo funcionan (código local; hosting y producción **NOT VERIFIED**)

- Se guardan por FTPS en `/public_html/Fotos/<Organización>/…` (hosting compartido Neubox/cPanel). El backend **no genera URLs de fotos, no las sirve y no tiene un endpoint de listado ni de descarga**
  (se comprobó en el código; hay pruebas que lo vigilan). La CSP del frontend es `img-src 'self' blob:`: la aplicación **no muestra** las fotos remotas; solo consulta si el archivo existe (`…/exists`).
- Quien las consume es otro sistema o el hosting directamente. El FTPS expone `public_html`, así que las fotos quedan al alcance del servidor web del hosting; **si ese servidor las publica y sin
  autenticación es una propiedad del hosting, no de la aplicación, y no se pudo comprobar**.
- **Conocer la URL = poder verla**, si el hosting las sirve. Un nombre difícil de adivinar (UUID o similar) reduce el descubrimiento pero **no es control de acceso**. Tampoco lo son CORS, `Referer`/hotlink,
  `robots.txt` ni `noindex`: ninguno impide que alguien con la URL abra la imagen.
- Los nombres de las fotos de registros salen de un campo de negocio (`campo_nombre_imagen`, p. ej. un nombre de persona), por lo que **los nombres legacy pueden contener datos personales**. No se migran en A-30 (A-07/A-28 ya sanean el nombre; la papelera usa UUID).

### Controles aplicados (A-30)

- **Cambio A-30**: las respuestas de subida y de `…/exists` ya **no devuelven `ftp_path`** (la ruta absoluta del servidor, p. ej. `/public_html/Fotos/…`). El frontend no la usaba y se quitó de su tipo.
- Subir y consultar una foto exige `UPLOAD_IMAGE`/`READ` sobre la organización real del catálogo; con el `catalog_id` de otra organización: 403 antes de abrir el FTPS (probado). La carpeta se confina a la
  de la organización (A-01) y el nombre se valida (A-07).
- No hay endpoint de listado de fotos (A-19 retiró `/images/ftp-test`); `list_directory`/`list_photos_root` no se usan en ninguna ruta. No hay descarga masiva ni ZIP, y A-30 no la agrega.
- Auditoría: `UPLOAD_IMAGE`, borrado/papelera y reintento (A-16/A-28). No se audita cada carga HTTP pública de una imagen (la sirve el hosting).

### Papelera (A-28)

`/public_html/Fotos/<Organización>/_papelera/<UUID><ext>`: ninguna API de Catalog Manager la lista ni la expone (solo `ftp_trash.py` e `image_cleanup_service.py`; prueba de código). Pero está **dentro de `public_html`**:
si el hosting sirve esa ruta, `GET https://<dominio>/Fotos/<Org>/_papelera/<UUID>.<ext>` abriría la foto a quien tenga la URL (el UUID no es autorización) y, si hay listado de directorios, también se vería el contenido.
La URL anterior de la foto deja de funcionar al moverla. **No se verificó** (registro del 2026-10-22): no había un dominio público confirmado para `Fotos/` ni forma segura de subir un archivo sintético a un hosting compartido de producción
con la cuenta FTPS, que entonces tenía alcance amplio (A-05, cancelada después). En esa revisión no se subió ningún `.htaccess` ni se tocó el hosting. El estado actual de los permisos de la cuenta y del dominio queda **NOT VERIFIED**.

Configuración que debe aplicar el responsable del hosting (Owner), probada primero con un archivo sintético:

- Apache (cPanel suele usar Apache/LiteSpeed con `.htaccess`; confirmarlo): en `Fotos/` `Options -Indexes` (sin listado), y en `Fotos/<Org>/_papelera/` (o con un patrón para todas las organizaciones) `Require all denied`
  (o `Deny from all` en versiones antiguas). El FTPS no se ve afectado porque no pasa por el servidor web.
- Compatible con una eventual jaula del hosting (A-05 cancelada; no existe `FTP_CHROOT` en el código).
- Comprobar con un archivo sintético: URL activa (200 o 403 según la política), URL de papelera (403/404), `…/Fotos/` y `…/_papelera/` sin listado.
- Caché: si el hosting o un CDN cachean la foto, una imagen movida a la papelera puede seguir sirviéndose hasta que expire; es un residual del hosting.

### Lo que resolverá A-34

Fotos privadas en Cloud Storage con acceso autenticado (URL firmada o proxy del backend): registro del 2026-10-22: no existía ningún control de acceso por usuario sobre una foto servida por el hosting; estado actual **NOT VERIFIED**. A-30 **no migra** nada ni implementa URLs firmadas.

## POLÍTICA APROBADA / PENDIENTE

| Tema | Estado |
|---|---|
| VIEWER puede exportar | **Permitido en el código local actual para los catálogos asignados; estado en producción NOT VERIFIED; PENDIENTE de decisión de Negocio/Seg.** Sin evidencia para cambiarlo; ver opciones |
| Exportación: scope por catálogo/organización del servidor, columnas ∩ esquema, sin columnas internas, límites A-09, auditoría sin datos, sin temporales, nombre fijo | **Aplicado y probado** |
| Fórmulas CSV/XLSX | **Aplicado** (incluye `-` en textos) |
| Fotografías activas son | **PENDIENTE**: no hay política aprobada. En el código local actual, la aplicación no las sirve ni las muestra; estado en producción **NOT VERIFIED**. El hosting puede publicarlas. No se declaran privadas |
| Papelera es | **No pública por diseño, no verificado**: ninguna API la expone; el bloqueo HTTP (`Require all denied`) y `-Indexes` **requieren al Owner del hosting** y una prueba con archivo sintético. PENDIENTE |
| Validación HTTP real del hosting | **PENDIENTE** (sin archivo sintético ni dominio confirmado; no se improvisó) |
| A-34 requerido para | control de acceso real sobre fotos activas (privadas/autenticadas); mientras tanto, conocer la URL basta |

Fuera de alcance de A-30: A-05 (cuenta FTPS), A-34, migraciones de A-28 y cambios en GCP (ninguno). Registro del 2026-10-22: las migraciones de `borrado_estado` e `imagenes_pendientes` estaban pendientes antes del despliegue. Verificación read-only del 2026-11-06: `catalogos.borrado_estado` e `imagenes_pendientes` están presentes en producción.

# Fotografías privadas en Cloud Storage (A-34)

Fila del plan: *"CA-4: fotos privadas en Cloud Storage con URLs firmadas"* — confidencialidad de fotos; esfuerzo alto; Dev + Negocio; depende de **A-30** (política de fotos públicas, decisión de negocio **pendiente**).
Estado: **PARCIAL**. Se entrega el diseño, la implementación de GCS **sin conectar** (módulo + pruebas), el script de infraestructura en dry-run y el plan de migración. No se creó ningún bucket, IAM ni objeto; no se movieron fotos.

## Riesgo actual

Las fotos se guardan por FTPS en `/public_html/Fotos/<Organización>/…` (hosting compartido). Si el hosting las sirve, **conocer la URL basta para verlas** (A-30); la papelera de A-28 está dentro del mismo árbol. La aplicación no genera URLs ni las muestra,
así que el riesgo es del hosting, no de la API. El destino de A-34 es: la foto solo existe en un bucket privado y cualquier acceso pasa por el backend autorizado.

## Inventario de operaciones (qué usa FTPS hoy)

| Operación | Implementación actual | FTPS requerido | Riesgo |
|---|---|---|---|
| subir foto | `routes/images.py` → `ftp_service.upload_image` + `file_exists` (A-07 valida/recodifica antes) | sí | URL potencialmente pública |
| ¿existe? | `routes/images.py` `…/exists` → `file_exists` (solo estado; sin ruta en la respuesta, A-30) | sí | bajo |
| renombrar al cambiar el campo-nombre | `routes/catalogs.py` (update de registro) → `ftp_service.rename_file` | sí | el nombre lleva datos de negocio |
| borrar registro → papelera | `image_cleanup_service` + `ftp_trash` (rename a `_papelera/<UUID>`), estado durable en `imagenes_pendientes` (A-28) | sí | papelera dentro de `public_html` |
| reintento de limpieza | `POST /admin/image-cleanup/retry` (SUPER_ADMIN) | sí | — |
| importación / exportación | solo validan nombres (`safe_filename`); no mueven bytes | no | — |
| ver / listar / descargar fotos | **no existe** (CSP `img-src 'self' blob:`; sin endpoint) | — | — |
| arranque | (A-05 cancelada) `FTP_CHROOT` no existe en el código | n/a | A-05 |

Sigue siendo cierto lo que encontró A-30: el backend no genera URLs públicas, el frontend no muestra fotos remotas y no hay endpoint de descarga ni listado. Por eso **no se crean URLs firmadas ni un endpoint de visualización**: solo harían falta si negocio decide mostrar fotos (A-30).
Campos: `APV_IMG` y similares guardan el **nombre lógico del archivo** (no una ruta ni URL); `FOTO` es el campo de tipo imagen de catálogos nuevos y su semántica no cambia.

## Arquitectura objetivo

```text
navegador → API (autenticación A-02, autorización A-17, A-07 valida la imagen)
              → GcsImageStorage  → bucket PRIVADO (identidad de runtime, sin llaves)
```

- **Bucket dedicado** `catalog-manager-…` (nombre y **ubicación sin decidir**: el nombre global se debe reservar y comprobar su disponibilidad; la ubicación la aprueba negocio/TI — los servicios actuales corren en `us-central1`, pero no se asume).
  Uniform Bucket-Level Access = ON, Public Access Prevention = **enforced**, sin ACL, sin `allUsers`/`allAuthenticatedUsers`, sin CORS (el navegador no habla con GCS), cifrado administrado por Google (no hay requisito de CMEK).
- **Nombres de objeto opacos y calculados en el servidor** (`app/services/gcs_image_storage.py`): `active/<organización>/<catálogo>/<registro>/<campo><ext>` y `trash/<organización>/<catálogo>/<cleanup_id><ext>`. Ningún componente viene del cliente ni lleva datos personales; como el nombre ya no depende del campo-nombre,
  **desaparece la necesidad de renombrar**. El nombre lógico del registro no cambia (los legacy con datos personales no se tocan).
- **Escrituras con precondición de generación**: crear = `ifGenerationMatch=0` (nunca pisa); reemplazar = la generación actual; copiar a la papelera = `ifSourceGenerationMatch` + destino `ifGenerationMatch=0`; borrar el origen = la generación copiada.
  Evita el caso «el objeto desaparece, aparece otro con el mismo nombre y el reintento borra el nuevo».
- **Papelera privada y recuperable (A-28)**: mover = copiar + verificar (tamaño y crc32c) + borrar el origen. Fallos parciales: si falla la copia, el origen queda intacto; si falla el borrado del origen, el reintento termina sin duplicar ni corromper; si el destino contiene otro contenido, no se pisa
  ni se borra el origen (`ObjectConflict`); origen ausente = `MISSING`. La papelera deja de depender de un UUID difícil de adivinar: no es accesible por HTTP.
- **Tipo de contenido y caché del servidor**: el tipo sale de la extensión validada por A-07 (`jpg/jpeg/png/webp`, ≤ 5 MB, Pillow, dimensiones), nunca del cliente; `Cache-Control: private, no-store`.
- **Sin respaldo a FTPS ni a URL pública**: `IMAGE_STORAGE_BACKEND=ftps` (por defecto) | `gcs`; con `gcs` hace falta `IMAGE_STORAGE_BUCKET` válido y DEV/TEST solo admiten buckets `-dev`/`-test`. Si GCS falla, la operación falla (fail-closed).
- Sin `gs://`, bucket, ruta ni URL en las respuestas (prueba). No se reintroduce un equivalente de `ftp_path`. La atribución/auditoría de A-16 no cambia (sin bytes ni URLs).

## IAM mínimo (no aplicado)

Operaciones reales: crear, leer metadatos/contenido del origen (necesario para copiar) y borrar. **No** hace falta `list`.

| Rol / permiso | Dónde | Notas |
|---|---|---|
| `storage.objects.create`, `storage.objects.get`, `storage.objects.delete` | **solo sobre el bucket**, a `catalog-manager-api@…` | rol personalizado de tres permisos; alternativa si el Owner prefiere un rol predefinido: `roles/storage.objectUser` en el bucket (añade `list` y `update`) |
| administración del bucket (`storage.admin`, `buckets.update`, IAM, retención) | nadie en la aplicación | la runtime no puede borrar el bucket, cambiarlo, hacerlo público ni cambiar retención |
| roles de proyecto nuevos / Token Creator | ninguno | las URLs firmadas no se necesitan; si se necesitaran, preferir proxy del backend antes que dar Token Creator (A-33) |

Hoy `bdccenter` solo tiene `storage.buckets.create` y `storage.buckets.list` en el proyecto: no puede `get`, `update` ni `setIamPolicy`. Podría crear el bucket pero **no verificarlo ni conceder el acceso de la runtime**, así que lo correcto es que lo haga un Owner con la ubicación y el nombre aprobados.

## Organizaciones (A-33)

Un bucket central con prefijos por organización mejora la confidencialidad frente a Internet, pero **el prefijo no es aislamiento IAM**: la misma runtime puede leer todo el bucket. El aislamiento entre organizaciones sigue dependiendo del código (A-17) y de A-33. Un bucket por organización no se justifica hoy (11 organizaciones,
2 con catálogos). El prefijo se resuelve en el servidor a partir del `catalog_id` autorizado; el cliente no elige bucket ni prefijo (prueba).

## Estado real de GCP (2026-10-22, solo lectura con `bdccenter`)

- 26 buckets en `base-maestra-gn`, todos de otros sistemas; **ninguno de Catalog Manager**. Varios tienen Public Access Prevention `inherited` (no impuesto) y algunos UBLA apagado: no son reutilizables y no se tocaron.
- Todos muestran la política de borrado temporal predeterminada de 7 días (soft delete). Es una red de seguridad adicional contra borrados accidentales en el bucket nuevo, **no sustituye** la papelera lógica de A-28; no se definió retención de fotos.
- Cambios en GCP: **ninguno**.

## Script de infraestructura

`scripts/configure_private_image_bucket.py`: dry-run por defecto; solo `bdccenter`; proyecto fijo; el bucket debe llamarse `catalog-manager-…`; `--apply` exige `--environment production`, `--bucket` y `--location` (sin valores por defecto); crea UBLA=ON y PAP=enforced;
si el bucket existe diferente (público, PAP no impuesto, UBLA apagado, otra ubicación) **reporta y no corrige ni toma posesión**; no borra, no cambia IAM, no sube objetos. Si no puede verificar (sin `storage.buckets.get`) lo dice. Pruebas de «no hay `allUsers`» y PAP sobre el bucket real: con metadatos, nunca publicando algo para probar.

## Migración y puesta en marcha (futura)

1. **Decisiones**: A-30 (política), ubicación, nombre y retención/soft delete; un Owner crea el bucket (el script, dry-run → revisión → `--apply`) y concede el rol mínimo.
2. **Metadatos**: `imagenes_pendientes` necesita registrar el backend y el objeto (p. ej. `almacenamiento`, `objeto`, `generacion`). Es una **migración nueva e idempotente aún no creada** (dry-run, `bdccenter`, `--environment production`), distinta de las pendientes de A-28; no se añadieron columnas.
3. **Conexión del código** (no hecha): una interfaz mínima `ImageStorage` (`put`, `stat`, `move_to_trash`) con `FtpsImageStorage` (la actual, sin tocar los cambios de A-05) y `GcsImageStorage`, elegida en el servidor por `IMAGE_STORAGE_BACKEND`; en producción sin respaldo silencioso.
4. **Fotos existentes**: inventario → **copiar** (nunca mover) a GCS → verificar tamaño, extensión y checksum → registrar → ventana de observación. Los reportes usan contadores e identificadores opacos, no nombres de archivo. No se renombra ni se borra nada en el origen.
5. **Despliegue** sin tráfico (A-26), QA con un archivo sintético pequeño (subir → verificar privado → papelera → borrar el sintético), mover tráfico, observar. DEV usa un bucket `-dev` propio; no el de producción (A-21).
6. **Retirar** la dependencia de FTPS solo después, con las fotos originales conservadas hasta que se decida.

**Rollback**: desactivar GCS (`IMAGE_STORAGE_BACKEND=ftps`) y volver a la ruta legacy mientras los originales sigan en el hosting; no hay conmutación automática en producción, no requiere Owner ni llaves JSON.

## Relación con otras acciones

- **A-30**: A-34 puede resolver técnicamente la exposición pública de las fotos *nuevas*; **no** decide la política de negocio ni la exportación de VIEWER (sigue pendiente).
- **A-05**: FTPS sigue necesario mientras haya fotos legacy; el riesgo baja cuando las fotos nuevas dejan de usarlo, pero la cuenta amplia existe hasta su retiro. No se rotaron credenciales ni se tocó `ftp_service.py`.
- **A-20**: el soft delete/versionado del bucket nuevo mejoraría la recuperación de imágenes; no se cambió ninguna política de respaldo.
- **A-28**: se conservan sus garantías (borrado de BigQuery primero, papelera recuperable, estado durable e idempotente). Las migraciones `borrado_estado` e `imagenes_pendientes` siguen pendientes pre-deploy.
- **A-33**: ver arriba; el prefijo no aísla por IAM.

## Límites

- A-34 queda **PARCIAL**: no existe el bucket privado, el IAM de la runtime, la ubicación aprobada, la migración de fotos ni una prueba real contra GCS (el módulo se probó con un doble de la API); el código no está conectado a las rutas.
- Fuera de alcance: A-35, URLs firmadas, endpoint de visualización, cambios de frontend.

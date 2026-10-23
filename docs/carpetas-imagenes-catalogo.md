# Carpeta de imágenes por catálogo

Cada catálogo que **permite imágenes** tiene su **propia carpeta** dentro de la carpeta FTP de su organización. Dos catálogos nunca comparten carpeta y sus imágenes no se mezclan.

```text
Organización  → /public_html/Fotos/DelBravo/                    (raíz de la organización, derivada de organizaciones.ruta_ftp_base)
  Catálogo A  → /public_html/Fotos/DelBravo/APV/
  Catálogo B  → /public_html/Fotos/DelBravo/Gerentes/
  Catálogo C  → /public_html/Fotos/DelBravo/Gerentes generales/
```

## Qué guarda BigQuery

Se reutiliza la columna existente `catalog_manager.catalogos.ruta_imagenes` (no se crea ninguna columna nueva). Guarda **solo el nombre relativo** a la raíz de la organización, con barra final: `Gerentes generales/`. No hay host, usuario, contraseña ni ruta absoluta.

`url_publica_imagenes` (existente) se llena **solo** si la organización tiene `url_publica_base` y esa URL apunta a su raíz (termina en la carpeta de la organización); entonces es `<url_publica_base>/<carpeta>/` con el nombre codificado. Hoy `url_publica_base` es NULL en todas las organizaciones, así que queda NULL: no se inventa una URL.

La ruta completa siempre la arma el backend: **organización autorizada + nombre seguro**. El frontend solo manda `Gerentes generales`; nunca una ruta.

## Alta de catálogo

En **Nuevo catálogo**, al activar *Permite imágenes* aparece el campo obligatorio **Nombre de la carpeta de imágenes** (con *No* el campo no se muestra ni se exige; si llegara en la petición, se ignora). Solo ADMIN de la organización y SUPER_ADMIN pueden crear catálogos y, por tanto, definir la carpeta. VIEWER y EDITOR no ven el nombre de la carpeta, la ruta ni la URL (`ruta_imagenes`, `url_publica_imagenes` y `permite_imagenes` son metadata administrativa: ausentes de sus respuestas).

Orden de la operación (la misma para el alta manual y para «importar desde archivo»):

1. validar organización y permiso (ADMIN/SUPER_ADMIN);
2. validar el nombre de la carpeta;
3. comprobar que ningún otro catálogo de la organización use esa carpeta (**409** `FOLDER_ALREADY_ASSIGNED`);
4. crear la carpeta en el FTPS con el servicio existente (`ftp_service`: TLS, validación y errores sanitizados) o reutilizar la que ya existe;
5. registrar el catálogo en BigQuery con `ruta_imagenes`.

Un catálogo con imágenes nunca queda apuntando a una carpeta que no pudo crearse: si falla el FTPS (**502** `FOLDER_CREATE_FAILED`, mensaje genérico), no se registra el catálogo.

## Validación del nombre

Se acepta una denominación humana razonable: **letras ASCII, números, espacios internos simples, guion (`-`) y guion bajo (`_`)**, máximo **60** caracteres. `Gerentes generales` es válido.

Se rechaza (400 `INVALID_FOLDER`; vacío: 400 `FOLDER_REQUIRED`): `..`, `/`, `\`, `:`, rutas absolutas, puntos, caracteres de control, espacios al inicio, al final o dobles (no se «arreglan» ni se recortan), y cualquier otro carácter (`* ? < > | ; % ~ $ …`). Los nombres que empiezan con `_` están reservados para carpetas del sistema (papelera de imágenes, logos). El mensaje no repite el valor enviado ni revela rutas.

**Acentos y ñ:** no se admiten todavía. `ftplib` usa latin-1 por defecto y el servidor podría crear un nombre distinto al esperado; se habilitarán después de probarlos contra el servidor real.

La validación central de rutas FTP (`safe_directory`) ahora admite espacios internos simples en un segmento (para carpetas reales como `Gerentes generales`); sigue rechazando `..`, `\`, puntos, caracteres de control, espacios al inicio/fin o dobles y todo lo que no sea ASCII.

## Duplicados

Dentro de una organización, **una carpeta pertenece a un solo catálogo**. La comparación es contra la **ruta efectiva completa** y **case-insensitive** (`APV`, `apv`, `Apv` son la misma). Los catálogos anteriores (con `ruta_imagenes` vacía) usan la carpeta base de su organización (p. ej. `/public_html/Fotos/Huerpel/APV/`) y la ocupan: un catálogo nuevo no puede apropiarse esa carpeta. Se incluyen también los catálogos desactivados (pueden reactivarse).

## Carpeta que ya existe en el FTP

- Existe y **no** está asignada a otro catálogo → se reutiliza (si difiere solo en mayúsculas, se usa el nombre físico). No se toca nada.
- Está asignada a otro catálogo → 409.
- **No se borra** ninguna carpeta ni archivo preexistente al crear un catálogo.

## Fallo parcial y compensación

Si la carpeta se creó en esta operación y luego falla el registro en BigQuery, se intenta retirarla **solo si fue creada por esta operación y sigue vacía**; una carpeta preexistente o con archivos nunca se toca. Si la compensación falla, se registra en el log un error sanitizado (sin ruta completa ni credenciales); al usuario nunca se le muestra la ruta FTP.

## Subida de imágenes

La carpeta de una subida se resuelve **organización → catálogo → `ruta_imagenes`** (`catalog_folders.images_folder`), en la subida, la consulta de existencia, el renombrado al editar un registro y la limpieza de imágenes de registros eliminados. Ejemplo: `DelBravo/APV/Pedro_Lopez.webp` y `DelBravo/Gerentes/Juan_Perez.webp`. Las validaciones de A-01 (nombre de archivo seguro, carpeta confinada a la organización) y A-07 (recodificación) no cambian.

## Catálogos existentes

No se migran automáticamente, no se mueven imágenes ni se renombran carpetas. Hoy los 7 catálogos con imágenes tienen `ruta_imagenes` vacía y siguen usando la carpeta base de su organización (casi todas terminan en `/APV/`); el comportamiento no cambia. Una migración controlada (asignar una carpeta propia a cada uno y mover sus imágenes) queda como tarea aparte, con inventario previo y autorización.

## Seguridad y pruebas

- El backend arma la ruta; el cliente solo aporta un nombre validado. Sin rutas absolutas, sin traversal, sin caracteres de control.
- No hay código FTP paralelo: se usa `ftp_service` (TLS verificado, validación central, errores sanitizados).
- Las pruebas usan un FTPS y un BigQuery en memoria; nunca el FTPS real.

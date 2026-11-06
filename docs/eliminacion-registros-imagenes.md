# Eliminación de registros e imágenes (A-28, alcance registros)

Complementa `docs/eliminacion-catalogos.md` (commit `d214526`, intacto). Objetivo: que borrar un registro **nunca pierda la imagen
si falla el borrado del registro**, y que una imagen no se destruya de forma irrecuperable.

## Flujo anterior (inseguro)

```text
DELETE …/records/{id}:  leer nombre de la imagen → BORRAR la imagen en el FTPS → DELETE del registro en BigQuery
```

Si el FTPS salía bien y BigQuery fallaba: el registro seguía existiendo, la imagen ya no. Además la imagen se borraba de forma
definitiva y un fallo del FTPS se tragaba en silencio (`missing_images`).

## Flujo nuevo

```text
1 resolver las imágenes en el servidor     (desde el registro real: catalog_id + registro_id; nada del cliente)
2 registrar la INTENCIÓN en BigQuery       (imagenes_pendientes, AWAITING_DELETE; todavía no se toca el FTPS)
3 DELETE del registro en BigQuery          ← SIEMPRE ANTES de cualquier operación del FTPS
4 confirmar la limpieza                    (AWAITING_DELETE → PENDING)
5 MOVER la imagen a la papelera            (rename; nunca borrar)         → COMPLETED / MISSING / SKIPPED_SHARED / FAILED
6 auditoría                                (DELETE_RECORD, IMAGE_TRASHED / IMAGE_TRASH_PENDING)
```

- **BigQuery falla en el paso 3**: el registro permanece, la imagen queda exactamente donde estaba, el FTPS no se llama y la
  intención se cancela (`CANCELLED`).
- **No se puede dejar constancia durable (paso 2)**: se responde 500 genérico **antes** de borrar nada.
- **Registro sin imagen**: se elimina sin llamar al FTPS ni escribir la tabla de limpieza; un FTPS caído no lo afecta.
- **Hay una regresión** que falla si el FTPS vuelve a ejecutarse antes que BigQuery (orden de llamadas y orden en el código de la ruta).

## Papelera (no hay borrado definitivo)

Ubicación: `/public_html/Fotos/<Organización>/_papelera/<cleanup_id><extensión>`, dentro del árbol permitido y compatible con la
una eventual jaula del hosting (A-05, **cancelada**: no existe `FTP_CHROOT` ni `remote_path` en el código). Se usa `rename` en el mismo sistema de
archivos (nunca descargar-borrar-subir). El nombre es un UUID (sin datos del cliente), así que dos archivos con el mismo nombre no
se sobrescriben; si el destino ya existe, se falla en vez de pisarlo. La papelera es siempre de la **misma organización** que la
imagen.

Accesibilidad: está bajo `public_html` como las imágenes (la política de fotos públicas es A-30); la URL anterior deja de funcionar y
el nuevo nombre no es adivinable.

**No hay** purga, cron de borrado ni retención inventada: solo se mueve de activo a papelera, de forma recuperable.

## Estado durable de la limpieza (`catalog_manager.imagenes_pendientes`)

No se guarda en memoria, ni en logs, ni en la auditoría (A-16 es fail-open): vive en BigQuery y sobrevive al reinicio y a varias
instancias de Cloud Run. Columnas: `cleanup_id`, `registro_id`, `organizacion_id`, `catalogo_id`, `campo`, `archivo`, `carpeta`,
`raiz`, `destino`, `estado`, `intentos`, `creado`, `actualizado` (solo lo necesario para reintentar).

| Estado | Significado |
|---|---|
| `AWAITING_DELETE` | intención registrada antes del DELETE: el registro aún puede existir |
| `PENDING` | el registro ya no existe; falta mover la imagen |
| `FAILED` | falló el FTPS (la imagen sigue en su sitio); se reintenta |
| `COMPLETED` | la imagen está en la papelera |
| `MISSING` | la imagen ya no estaba (estado explícito; **no** se busca otro archivo ni nombres parecidos) |
| `SKIPPED_SHARED` | otro registro vivo referencia ese archivo: no se mueve |
| `CANCELLED` | el DELETE no ocurrió: el registro sigue vivo |

## Reintento e idempotencia

`POST /admin/image-cleanup/retry` (solo SUPER_ADMIN, sin parámetros) ejecuta `process_pending`: primero **reconcilia** las filas
`AWAITING_DELETE` con más de 10 minutos (si el registro ya no existe → `PENDING`; si todavía existe → `CANCELLED`), y luego procesa
`PENDING`/`FAILED`. Funciona desde cualquier instancia porque el estado está en BigQuery. Cada intento es idempotente: imagen en su
sitio → se mueve; ya en la papelera con su nombre → `COMPLETED` sin mover otra vez; ausente → `MISSING`; el destino ya existe →
falla sin sobrescribir. Cuando el FTPS falla, la respuesta del DELETE no induce a repetir el borrado del registro: informa
`pending_images` y el backend completa la limpieza.

## Seguridad

- **Resolución en el servidor**: la imagen, la organización y la carpeta salen del registro y de la configuración del servidor
  (`organizaciones.ruta_ftp_base`); en cada reintento la carpeta guardada se **revalida** (A-01: sin `..`, `/`, `\`, `:`, rutas absolutas) y
  debe pertenecer a la organización actual del registro: una fila manipulada hacia otra organización no mueve nada.
- **Entre organizaciones**: el registro de la organización A con un nombre o ruta manipulados hacia B no toca nada de B.
- **Imagen compartida**: dos registros (o catálogos hermanos de la misma carpeta) pueden apuntar al mismo archivo. Antes de mover se
  comprueba que ningún otro registro vivo lo referencia; si lo hay → `SKIPPED_SHARED`. Un archivo nuevo con el mismo nombre subido
  por otro registro tampoco se mueve en un reintento.
- Errores: A-10 sigue vigente (el cliente nunca ve excepciones, rutas ni credenciales); la auditoría guarda actor, `request_id`,
  resultado y conteos, sin mensajes crudos.

## Recuperar una imagen de la papelera (manual)

1. Buscar la fila en `imagenes_pendientes` por `registro_id` / `archivo` (da `destino`, `carpeta` y el estado).
2. En el FTPS, mover `…/_papelera/<destino>` de vuelta a `<carpeta><archivo>` (rename).
3. El registro **no** se restaura automáticamente: si hace falta, se recupera desde los snapshots de A-20 a una tabla `restore_*`.

## Dependencias y pendientes

- **Migración**: registro del 2026-10-22: sin aplicar. Verificación read-only del 2026-11-06: la tabla `imagenes_pendientes` existe en producción. `scripts/migrate_image_cleanup_table.py` crea `imagenes_pendientes` (dry-run por defecto, `bdccenter`,
  `--environment production`). Es **independiente** de `scripts/migrate_catalog_delete_state.py` (`borrado_estado`, catálogos). Requisito
  pre-deploy: dry-run → revisión → aplicar ambas migraciones → recién después desplegar la versión que las usa. Sin la tabla, borrar un
  registro con imagen falla de forma segura (500) antes de borrar nada.
- **A-05** está **cancelada**. Registro del 2026-10-29: la cuenta FTPS seguía siendo amplia (riesgo residual abierto); estado actual de la cuenta **NOT VERIFIED**.
- Fuera de alcance: vaciar la papelera, retención, restauración automática y el mecanismo que invoque el reintento. En el código local, `POST /admin/image-cleanup/retry` requiere `SUPER_ADMIN`; no consta un cron en el repositorio y la existencia de cualquier invocador externo, así como el estado en producción, quedan **NOT VERIFIED**. A-24 puede alertar sobre `IMAGE_TRASH_PENDING` acumulados.
- Lo ya hecho en `d214526` (catálogos: `borrado_estado`, `DELETING`, `TABLE_DELETED`, propiedad A-06, `delete_table`, reintentos,
  `acknowledge_missing_table`) no cambia.

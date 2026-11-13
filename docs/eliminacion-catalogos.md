# Eliminación definitiva de catálogos (A-28)

Objetivo: que borrar un catálogo sea **seguro, idempotente, reintentable y auditable**, y que un fallo intermedio no deje una
tabla huérfana sin metadata, metadata sin tabla, campos huérfanos ni una tabla ajena borrada.

## Flujo (request → aprobación → eliminación)

| Paso | Quién | Qué hace | Destruye algo |
|---|---|---|---|
| Desactivar | ADMIN+ (`MANAGE_CATALOG`) | `activo = FALSE` | no |
| Solicitar (`POST …/request-deletion`) | ADMIN+ | `borrado_solicitado = TRUE` (solo si está inactivo) y actor | **no** |
| Rechazar (`DELETE …/deletion-request`) | SUPER_ADMIN | limpia la solicitud | **no** (ni BigQuery ni metadata ni archivos) |
| Aprobar (`POST …/approve-deletion`) | SUPER_ADMIN | ejecuta la eliminación | sí, solo tras todas las validaciones |

La autorización de A-17 no cambió: aprobar y rechazar son exclusivos de SUPER_ADMIN (`require_super_admin`, identidad validada
por el servidor); el rol nunca se toma del cuerpo. Solicitar exige `MANAGE_CATALOG` sobre la organización **real** del catálogo.

## Cuatro ojos (A-28)

Extensión opcional de A-28: con ella, **quien solicitó** la eliminación de un catálogo **no puede aprobarla**. Todo lo que sigue sale del código y de las pruebas (`backend/tests/test_catalog_deletion.py`, clase `FourEyes`).

| Aspecto | Comportamiento implementado |
|---|---|
| Interruptor | variable `FOUR_EYES_DELETE_APPROVAL_ENABLED` (`four_eyes_delete_approval_enabled` en `backend/app/config.py`). **Apagada por defecto**: si no se configura, un SUPER_ADMIN puede aprobar también una solicitud propia |
| Quién solicita | un usuario con `MANAGE_CATALOG` sobre la organización real del catálogo (ADMIN de esa organización o SUPER_ADMIN); el catálogo debe estar inactivo. Se guarda su `usuario_id` (de la sesión, nunca del cuerpo) en `borrado_solicitado_por` |
| Quién aprueba | solo SUPER_ADMIN (`require_super_admin`); el aprobador (`usuario_id` y correo) sale solo de la sesión |
| Autoaprobación | con el interruptor encendido, aprobar una solicitud propia responde **409** con el código `self_approval_not_allowed` y el mensaje «Quien solicitó la eliminación no puede aprobarla. Otro SUPER_ADMIN debe aprobar esta solicitud.» |
| Cuándo se comprueba | en la fase `validar_solicitud`, **antes** de marcar `DELETING`, de tocar la metadata o de borrar nada físico |
| Cómo se compara | por `usuario_id`; para valores históricos (guardados como correo) por correo sin distinguir mayúsculas. Un solicitante desconocido o ausente **no** bloquea. Sin identidad del aprobador, la operación falla cerrada |
| Auditoría | el intento bloqueado queda como `APPROVE_DELETE_CATALOG` con resultado `REJECTED` y `metadata.reason = self_approval_not_allowed` (no como `DELETE_CATALOG_FAILED`, porque la fase destructiva no empezó) |
| Qué no restringe | solo limita **aprobar**: rechazar (`DELETE …/deletion-request`) y reactivar no cambian |

**Solicitante inmutable (con o sin el interruptor).** Una solicitud pendiente nunca cambia de solicitante: pedir de nuevo el borrado de un catálogo que ya tiene una solicitud pendiente responde **409** `deletion_request_already_pending` («Este catálogo ya tiene una solicitud de eliminación pendiente. Recházala antes de crear una nueva.»), deja la fila intacta y se audita como `REQUEST_DELETE_CATALOG` rechazada. El solicitante solo cambia si la solicitud se rechaza y se crea otra.

**Riesgo operativo: un solo aprobador posible.** Solo un SUPER_ADMIN aprueba, y un SUPER_ADMIN también puede solicitar. Si la solicitud la hizo el único SUPER_ADMIN efectivo, con el interruptor encendido no existe otra persona válida para aprobarla. Una solicitud hecha por un ADMIN sí puede aprobarla el SUPER_ADMIN. La cifra actual de SUPER_ADMIN efectivos en producción (lista `SUPER_ADMIN_EMAILS`) es **NOT VERIFIED**.

**Estado de activación.** El **código** está desplegado en el SHA `cf97fc1` observado en Coolify (la clave del interruptor existe en la API; su valor no se leyó y es **NOT VERIFIED**). La **funcionalidad** no está validada operativamente: ese ejercicio controlado está previsto no antes del 2026-11-09 (plan operativo, no una condición del código).

Nota de nomenclatura: «A-28» sigue siendo el identificador de la eliminación segura de catálogos, registros e imágenes; los cuatro ojos son una extensión dentro de ese mismo identificador. No se renumera nada.

## Resolución en el servidor y propiedad (A-06)

El destino sale solo de `catalog_id` → fila de `catalogos` → `proyecto.dataset.tabla` (identificadores validados); el cuerpo
**no** puede indicar proyecto, dataset, tabla ni organización (se ignoran). Antes de borrar se verifica **de nuevo en cada
intento** que la tabla lleve `managed_by=catalog-manager` y `catalogo_id` igual al del catálogo (consulta fresca) y se
**revalida inmediatamente antes** del borrado. Tabla sin etiquetas, de otro catálogo o de otro sistema → 409 y no se toca nada
(ni la tabla ni la metadata) y queda `DROP_TABLE_REJECTED_UNMANAGED`. Una tabla recreada con el mismo nombre por otra persona
no se borra. El borrado usa la API estructurada `delete_table(ref)` (no `DROP TABLE` con la referencia incrustada) y pasa por la
guardia de entorno de A-21: en producción no puede borrarse `*_dev`, en DEV no puede borrarse producción y en `test` no hay
BigQuery real.

## Orden seguro

```text
1 resolver el catálogo        (servidor)
2 validar la solicitud        (existe, inactivo, solicitada)
3 validar propiedad           (etiquetas, fresco)
4 marcar DELETING             (borrado_estado; bloquea reactivar y rechazar)
5 revalidar propiedad
6 eliminar la tabla física    (delete_table)
7 marcar TABLE_DELETED        (constancia de la fase física)
8 eliminar catalogos_campos   (hijas antes que el padre)
9 eliminar la fila principal de catalogos   ← SIEMPRE AL FINAL
```

La **metadata principal** (`catalogos`) no se borra mientras haya algo pendiente: así un reintento siempre puede localizar y
validar el recurso. Hay una regresión que falla si alguien vuelve a borrar la fila antes que la tabla. Sin borrar la tabla
(`delete_physical_table` distinto de `true`), se conserva a propósito y solo se limpia la metadata (queda registrado en la auditoría).

## Estados (`catalogos.borrado_estado`)

| Valor | Significado |
|---|---|
| `NULL` | solo solicitada (o sin eliminación en curso) |
| `DELETING` | aprobada y en curso; no se puede reactivar ni rechazar (409) |
| `TABLE_DELETED` | la fase física se confirmó: **evidencia** para continuar si la tabla ya no existe |

Es una columna nueva y nullable; `scripts/migrate_catalog_delete_state.py` la agrega (`ADD COLUMN IF NOT EXISTS`, dry-run por
defecto, solo `bdccenter`, `--environment production` para escribir). Registro del 2026-10-22: **no se había aplicado en GCP**. Verificación read-only del 2026-11-06: `catalogos.borrado_estado` existe en producción (`STRING`). Debe estar disponible antes de aprobar
una eliminación: sin ella, aprobar falla de forma segura (500 genérico) antes de borrar nada; las demás operaciones no cambian.
No hay atomicidad real entre DDL y DML de BigQuery: la consistencia sale de esta máquina de estados e idempotencia, no de una
transacción.

## Fallos parciales y reintentos (idempotencia)

| Fallo | Estado que queda | Reintento |
|---|---|---|
| al marcar `DELETING` | nada tocado | repite completo |
| al borrar la tabla | `DELETING`, tabla y metadata intactas | repite; vuelve a validar la propiedad |
| al marcar `TABLE_DELETED` (tabla ya borrada) | `DELETING`, sin constancia | **409** visible: hay que confirmar la tabla ausente (`acknowledge_missing_table: true`) |
| al borrar campos | `TABLE_DELETED`, fila principal intacta | continúa sin tocar la tabla (ni recrearla) |
| al borrar la fila principal | `TABLE_DELETED`, campos ya borrados | termina |
| propiedad distinta | sin cambios | 409 hasta que se resuelva |
| tabla reemplazada | la tabla nueva no se toca | si hay constancia, solo termina la metadata; si no, aborta |

Una tabla **ausente nunca se asume correcta** sin evidencia: solo se continúa si el estado fresco es `TABLE_DELETED` o si el
SUPER_ADMIN lo confirma expresamente (`acknowledge_missing_table: true` en el cuerpo; cualquier otro valor se ignora) —útil
para un catálogo cuya tabla nunca se creó—. La segunda aprobación del mismo catálogo ya terminado responde 400 («no hay
solicitud pendiente») y no ejecuta nada. Dos aprobaciones simultáneas (o dos instancias) son seguras sin bloqueos en memoria:
cada paso es idempotente, la propiedad se revalida y, ante un conflicto ambiguo, el segundo intento aborta con 409 sin destruir.

## Auditoría y errores

Eventos (A-16, con `request_id` y actor del servidor, sin datos sensibles): `DELETE_CATALOG_STARTED`,
`DELETE_CATALOG_TABLE_DELETED`, `DELETE_CATALOG_FAILED` (con la fase y el estado HTTP) y `APPROVE_DELETE_CATALOG` como evento de
**finalización** exitosa; la solicitud y el rechazo conservan `REQUEST_DELETE_CATALOG` / `REJECT_DELETE_CATALOG`. La auditoría
sigue siendo fail-open (A-16): si no se pudo escribir, queda en el log de texto y como evento `AUDIT_WRITE_FAILED` (A-24); es un
residual conocido. Los errores inesperados salen como 500 genérico (A-10), nunca con SQL ni detalles. Un fallo inesperado
genera además el evento operativo de A-24 (`UNHANDLED_ERROR`/`BIGQUERY_FAILURE`); una solicitud normal no alerta.

## Qué NO hace

- **No borra imágenes ni carpetas del FTPS** (la estructura `Organización/APV/` puede ser compartida; sin borrado recursivo). Los
  archivos asociados son un ciclo de vida separado (A-05 cancelada).
- **No borra snapshots ni respaldos** (A-20): la retención es independiente y permite recuperar durante su ventana. No hay
  restauración automática.
- No relaja permisos, no cambia el frontend ni borra registros sueltos (`DELETE …/records/{id}` es otra operación).

## Interfaz: espera y aviso de pendientes

Desactivar, solicitar, aprobar y rechazar mantienen el diálogo abierto con el loader hasta la respuesta de la API y la recarga de la
lista, bloquean el doble envío y muestran el motivo real si falla (incluido four-eyes). El menú lateral muestra a SUPER_ADMIN cuántas
solicitudes hay pendientes. Detalle en [`ui-feedback-de-carga.md`](ui-feedback-de-carga.md).

## Intervención manual (no editar la metadata a mano como primer paso)

| Situación | Qué hacer |
|---|---|
| La tabla no se borró (500 al aprobar) | revisar el log por `request_id`; reintentar la aprobación |
| La tabla se borró pero la metadata no (`TABLE_DELETED`) | reintentar la aprobación: continúa sin tocar la tabla |
| No se pudo finalizar la fila principal | reintentar; si persiste, revisar permisos/cuotas de BigQuery |
| 409 por tabla ausente sin constancia | confirmar con el responsable del catálogo; reaprobar con `acknowledge_missing_table: true` si se acepta continuar solo con la metadata, o recuperar la tabla con un snapshot (A-20, a una tabla `restore_*`) |
| 409 por propiedad | no es un fallo a forzar: alguien cambió o reemplazó la tabla; investigar quién y por qué |
| Una eliminación en curso que debe cancelarse | no hay botón: se investiga y, si hace falta, se corrige `borrado_estado` con aprobación de dos personas y respaldo previo (A-20) |

Recuperación tras una eliminación completa: desde los snapshots de A-20 (`docs/backups-recuperacion.md`), restaurando a una tabla
temporal; este flujo no restaura nada.

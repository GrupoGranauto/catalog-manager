# Auditoría (A-16)

Objetivo: una auditoría **consistente, trazable, mínima en datos personales y resistente a suplantación**, que
sirva para investigar incidentes sin convertirse en un volcado de peticiones, de filas de clientes o de secretos.

Alcance: qué se audita, cómo y con qué datos. **No** es la auditoría inmutable (A-32), ni alertas (A-24), ni la
matriz de autorización (A-17).

## Cómo funciona

```text
acción sensible → usuario validado por el backend (A-02) → operación → resultado → audit_service.event(...)
```

- **Una sola API**: `audit_service.event(actor, AuditAction.X, outcome=..., ...)` en `app/services/audit_service.py`.
  Ninguna ruta escribe SQL de auditoría (hay una prueba que lo impide).
- **Actor**: solo el diccionario de `get_current_user` (token Firebase verificado, dominio, usuario activo). Nada
  del cuerpo, la query ni las cabeceras decide quién hizo la acción (`usuario_id`, `actualizado_por`, `created_by`,
  `role`… enviados por el cliente se ignoran; hay pruebas). Se guarda el `usuario_id` interno (UUID); el correo se
  obtiene por JOIN al listar.
- **Identificador, fecha y correlación los pone el servidor**: `auditoria_id` (UUID v4), `fecha_evento`
  (`CURRENT_TIMESTAMP()` de BigQuery, UTC) y `request_id` (el de A-10, por contextvar). Ninguno es un parámetro del
  servicio: el cliente no puede fijarlos.
- **Orden**: el evento de éxito se registra *después* de que la operación terminó.

## Esquema de `catalog_manager.auditoria`

Sin particiones ni clustering (66 filas al 2026-10-21). Las columnas antiguas se conservan; las nuevas son
`NULLABLE` y se agregaron con `scripts/migrate_audit_schema.py` (solo `ADD COLUMN IF NOT EXISTS`, `bdccenter`,
idempotente, *dry-run* por defecto).

| Campo | Tipo | Existente/nuevo | Uso |
|---|---|---|---|
| `auditoria_id` | STRING (REQUIRED) | existente | **event_id**: UUID v4 del servidor |
| `usuario_id` | STRING | existente | **actor** (usuario interno validado) |
| `organizacion_id` | STRING | existente | organización afectada |
| `catalogo_id` | STRING | existente | catálogo afectado |
| `registro_id` | STRING | existente | registro afectado |
| `accion` | STRING (REQUIRED) | existente | `AuditAction` (enum central) |
| `campo` | STRING | existente | campo(s) afectado(s) / operación / usuario objetivo enmascarado |
| `valor_anterior`, `valor_nuevo` | STRING | existentes | resumen corto y sanitizado (rol, nombre del catálogo); **nunca** el contenido de una fila |
| `fecha_evento` | TIMESTAMP (REQUIRED) | existente | **timestamp** UTC del servidor |
| `resultado` | STRING | **nuevo** | `SUCCESS` / `REJECTED` / `FAILURE` |
| `codigo_estado` | INT64 | **nuevo** | estado HTTP |
| `request_id` | STRING | **nuevo** | `X-Request-ID` de la petición |
| `tipo_recurso`, `recurso_id` | STRING | **nuevos** | recurso que no es un registro (vínculo usuario-organización) |
| `metadata` | STRING (JSON) | **nuevo** | datos seguros y acotados (conteos, campos cambiados, modo…) |

No se duplican campos: `auditoria_id` es el event_id, `fecha_evento` el timestamp y `accion` la acción. No se
agregó IP: sin conocer la arquitectura de proxies (A-15, A-26) no es un dato fiable, y el `request_id` ya permite
correlacionar con los logs del servidor.

## Resultados

| Resultado | Cuándo | Ejemplos |
|---|---|---|
| `SUCCESS` | la operación terminó | todos los eventos normales |
| `REJECTED` | el sistema la rechazó a propósito | tabla no administrada (409), presupuesto BigQuery (422), exportación demasiado grande (400), importación inválida/413/403 |
| `FAILURE` | fallo inesperado | error interno o de BigQuery/FTP durante una importación (sin el mensaje interno) |

## Eventos auditados (corresponden al código)

| Operación (ruta) | Evento | Actor | Recurso | Metadata | Resultado |
|---|---|---|---|---|---|
| `POST /users/organizations/{id}/roles` (página antigua; solo ADMIN) | `USER_CREATED` (si la persona no existía) y `ORG_ROLE_GRANTED` / `ORG_ROLE_CHANGED` — ya no `ASSIGN_ROLE`, que queda en el historial | usuario autenticado (SUPER_ADMIN) | org; `usuario_organizacion` | `campo` = correo objetivo **enmascarado**; ver las filas de `/access` | SUCCESS |
| `DELETE /users/roles/{id}` (página antigua) | `ORG_ROLE_REVOKED` — ya no `REVOKE_ROLE`, que queda en el historial | idem | org; `usuario_organizacion` | `before` = rol revocado | SUCCESS |
| `PUT/DELETE /organizations/{id}/logo` | `ORG_LOGO_CHANGED` (`extension`, `size_bytes`, `replaced`), `ORG_LOGO_REMOVED` | SUPER_ADMIN / ADMIN de la org | org | sin ruta FTP ni bytes (docs/logos-organizacion.md) | SUCCESS |
| `POST/PUT/DELETE /organizations/{id}/domains` | `ORG_DOMAIN_CREATED`, `ORG_DOMAIN_UPDATED` (con `anterior`), `ORG_DOMAIN_DISABLED`, `ORG_DOMAIN_ENABLED`, `ORG_DOMAIN_PRIMARY_CHANGED` | SUPER_ADMIN | org; `organizacion_dominio` | `after` = dominio; `principal` | SUCCESS |
| `POST /access/users` | `USER_CREATED` | ADMIN o SUPER_ADMIN | `usuario` | `campo` = correo **enmascarado**; `dominio_permitido` | SUCCESS |
| `POST /access/organizations` | `ORG_ROLE_GRANTED` | idem | org; `usuario_organizacion` | `after` = rol; `catalogos`, `cantidad_catalogos` | SUCCESS |
| `PUT /access/organizations/{id}` | `ORG_ROLE_CHANGED` | idem | org; `usuario_organizacion` | `before`/`after` = rol; `rol_anterior`, `rol_nuevo`, `catalogos`, `ultimo_admin_confirmado` | SUCCESS |
| `DELETE /access/organizations/{id}` | `ORG_ROLE_REVOKED` | idem | org; `usuario_organizacion` | `before` = rol; `catalogos_revocados`, `ultimo_admin_confirmado` | SUCCESS |
| `POST /access/organizations/{id}/catalogs` | `CATALOG_ACCESS_GRANTED` | idem | org; catálogo (si es uno) | `catalogos` | SUCCESS |
| `DELETE /access/organizations/{id}/catalogs/{catálogo}` | `CATALOG_ACCESS_REVOKED` | idem | org; catálogo | `restantes`, `ultimo_catalogo` | SUCCESS (FAILURE si falla la compensación de una concesión) |
| `POST /organizations`, `PUT /organizations/{id}` | `CREATE_ORGANIZATION`, `UPDATE_ORGANIZATION` | idem | org | nombre (en `valor_nuevo`) | SUCCESS |
| `POST /catalogs` | `CREATE_CATALOG` | idem | org, catálogo | nombre | SUCCESS |
| `DELETE /catalogs/{id}`, `POST …/reactivate` | `DEACTIVATE_CATALOG`, `REACTIVATE_CATALOG` | idem | org, catálogo | — | SUCCESS |
| `POST …/request-deletion`, `POST …/approve-deletion`, `DELETE …/deletion-request` | `REQUEST_DELETE_CATALOG`, `APPROVE_DELETE_CATALOG`, `REJECT_DELETE_CATALOG` | idem | catálogo | `delete_physical_table` | SUCCESS |
| `POST …/create-table` | `CREATE_OR_UPDATE_TABLE` | idem | org, catálogo | `added_columns` | SUCCESS |
| `POST …/cancel-pending` (el backend decide con el estado real de BigQuery: sin tabla cancela la creación del catálogo; con tabla descarta solo los campos sin columna física; no borra carpetas FTPS) | `CANCEL_CATALOG_CREATION`, `CANCEL_PENDING_FIELDS` | idem | org, catálogo | `removed_fields`, `removed_field_ids` | SUCCESS (un rechazo de integridad: REJECTED 409; «nada que cancelar» no se audita) |
| tabla ajena en `create-table` / `approve-deletion` | `CREATE_TABLE_REJECTED_UNMANAGED`, `DROP_TABLE_REJECTED_UNMANAGED` | idem | catálogo | — | REJECTED 409 |
| `POST/PUT/DELETE …/fields` | `CREATE_FIELD`, `UPDATE_FIELD`, `DELETE_FIELD` | idem | org, catálogo, campo | — | SUCCESS |
| `POST …/fields/batch` (creación por lote; [`catalog-field-batch-and-reorder.md`](catalog-field-batch-and-reorder.md)) | `CREATE_CATALOG_FIELDS_BATCH` — **un evento por lote** | idem | org, catálogo | `batch_id`, `count`, `calculated_count`, `field_ids` (30 como máximo), `field_ids_truncated`, `view_status`; en un rechazo `reason`, `error_count`, `error_codes` | SUCCESS / REJECTED (400/404/409) / FAILURE |
| `PUT …/fields/order` (reordenamiento en bloque) | `REORDER_CATALOG_FIELDS` — **un evento por reordenamiento** | idem | org, catálogo | `count`, `moved`, `moved_field_ids`, `from_positions`, `to_positions` (30 como máximo), `moved_truncated`, `view_status`; en un rechazo `reason`, `error_count`, `error_codes` | SUCCESS / REJECTED (400/404/409) / FAILURE |
| `POST …/records` | `CREATE_RECORD` | idem | registro | — | SUCCESS |
| `PUT …/records/{id}` | `UPDATE_RECORD` — **un evento por actualización** | idem | registro | `changed_fields` (solo nombres; sin valores anteriores ni nuevos) | SUCCESS |
| `DELETE …/records/{id}` | `DELETE_RECORD` | idem | registro | `deleted_images`, `missing_images`, `rejected_images` (conteos) | SUCCESS |
| `POST …/import-records` | `IMPORT_RECORDS` — **un resumen por importación** | idem | org, catálogo | `inserted`, `updated`, `duplicates_skipped`, `rejected_rows`, `key_fields`, `on_duplicate` | SUCCESS / REJECTED / FAILURE |
| `POST /catalogs/import-file` | `IMPORT_CATALOG_FROM_FILE` | idem | org, catálogo | `fields_created`, `inserted`, `row_errors` | SUCCESS / REJECTED / FAILURE |
| `GET …/export` | `EXPORT_RECORDS` | idem | org, catálogo | `row_count`, `column_count`, `format`, `filters_applied`, `search_applied` (sin valores) | SUCCESS |
| consulta rechazada por presupuesto / exportación demasiado grande | `QUERY_REJECTED_LIMIT` | idem | org, catálogo, operación | `motivo` | REJECTED 422 / 400 |
| usuario autenticado sin permiso sobre una organización/catálogo (A-17) | `ACCESS_REJECTED` — como máximo uno cada 5 min por usuario + recurso + permiso | idem | org y catálogo **reales** | `permission` | REJECTED 403 |
| `POST /images/catalogs/{id}/records/{id}` | `UPLOAD_IMAGE` | idem | registro, campo | `extension`, `size_bytes`, `replaced` | SUCCESS |

Las imágenes borradas junto con un registro quedan contadas en `DELETE_RECORD`.

## Qué NO se audita en BigQuery (a propósito)

Para que un ataque no se convierta en consumo de BigQuery, esto queda solo en logs operativos:

- Lecturas normales (listado, paginación, búsqueda, filtros, `distinct`, detalle, esquema, `/auth/me`), `GET /audit`.
- `preview-file` y la descarga de la plantilla (no persisten datos).
- `/health`, `/`, `OPTIONS` (preflight).
- Peticiones anónimas, tokens inválidos (401) y los 429 (A-15: log `WARNING` con `request_id`).
- Un 404 de catálogo inexistente y las rutas solo-SUPER_ADMIN rechazadas por `require_super_admin`. Los rechazos de
  autorización de usuarios autenticados sí se auditan (`ACCESS_REJECTED`, A-17, acotado).
- Un evento por fila de una importación: nunca (50 000 filas = 1 evento).

La **exportación**, aunque es una lectura, sí se audita porque saca datos del sistema.

## Datos que nunca se guardan

Token, `Authorization`, contraseñas (`ftp-password` incluida), claves de API, filas completas, nombres o correos
de clientes, teléfonos, contenido de CSV/XLSX, bytes de imágenes, nombre del archivo subido (puede ser un nombre de
persona), rutas del FTP o locales, SQL, *stack traces*, valores de filtros o de búsqueda, ni el mensaje de una
excepción. Lo aplica el propio servicio (`clean_text`, `clean_metadata`):

- **Claves prohibidas** en `metadata` (`pass`, `secret`, `token`, `authoriz`, `api_key`, `cookie`, `sql`, `query`,
  `stack`, `body`, `content`, `archivo`, `file`, `path`, `ruta`, `filtros`, `search`, `email`, `nombre`,
  `telefono`…) se descartan (los booleanos y números, p. ej. `filters_applied: true`, se aceptan).
- **Valores** que parecen secretos, JWT, `Bearer …`, SQL o rutas se reemplazan por `[redacted]`.
- **Tamaño**: texto ≤ 200 caracteres; listas ≤ 50 elementos; ≤ 20 claves; `metadata` ≤ 2 000 caracteres (si excede,
  se reduce a un resumen). Lo anidado se descarta. JSON estable (`sort_keys`).
- El correo del usuario **objetivo** de un rol se guarda enmascarado (`pe***@dominio`).

Las filas **anteriores a A-16** pueden contener valores de negocio en `valor_anterior`/`valor_nuevo` (actualizaciones
de registros) y filtros de exportación. No se reescribieron: la historia se conserva (no hay `UPDATE`, `DELETE` ni
recreación de la tabla).

## Fallos del servicio de auditoría

| Aspecto | Comportamiento |
|---|---|
| Modo | **fail-open**: si el `INSERT` falla, la operación de negocio **continúa** |
| Registro | `logger.error` con traceback y `request_id`; nunca se muestra al cliente |
| Recursión | ninguna: no se intenta auditar el fallo de la auditoría (un solo intento) |
| Datos inválidos (acción desconocida, actor ausente) | mismo trato: se registra el error y la operación sigue |

**Riesgo residual**: una operación puede completarse sin dejar evento si BigQuery falla en ese instante, y la cuenta
de servicio de Catalog Manager puede escribir en `catalog_manager` (incluida `auditoria`). Endurecerlo (sumidero
*append-only*, cuenta de servicio separada, protección contra modificación/borrado) es **A-32**, pendiente.

## Retención

La tabla no tiene partición ni caducidad: se conserva indefinidamente. No hay política de retención definida.

## Investigar una operación con `request_id`

1. Tomar el `X-Request-ID` de la respuesta (o el `request_id` del cuerpo de un 500/503).
2. Logs del servicio: líneas con ese id (traceback del error, avisos de límite).
3. Auditoría:

```sql
SELECT fecha_evento, accion, resultado, codigo_estado, usuario_id, organizacion_id, catalogo_id,
       registro_id, campo, metadata
FROM `base-maestra-gn.catalog_manager.auditoria`
WHERE request_id = '<uuid>'
ORDER BY fecha_evento;
```

## Fuera de alcance

A-32 (sumidero inmutable), A-24 (alertas), A-17 (matriz de autorización y denegaciones), exportación de la propia
auditoría (no existe).

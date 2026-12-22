# Monitoreo y alertas (A-24)

> **NOTA DE PLATAFORMA:** Las políticas de alertas de este documento se diseñaron originalmente para **Cloud Run** y después se documentaron frente a Railway. **Railway ya no se utiliza y el proyecto fue eliminado.** La producción actual corre en **Coolify**. El origen actual de métricas y logs de infraestructura en Coolify y la adaptación de estas alertas permanecen **NOT VERIFIED**. El registro de eventos `app.ops` del código local sigue vigente.

Objetivo: detectar fallos operativos y eventos de seguridad importantes **sin** alertar por cada 401/403/429, sin
guardar datos personales y sin vigilar recursos de otros sistemas del proyecto compartido (`base-maestra-gn`).

Estado: **PARCIAL**. El registro de eventos está implementado y probado; el script de configuración está listo y probado
con dobles. **No se creó nada en GCP** y las políticas no se han podido validar con tráfico real porque Catalog Manager
aún no está desplegado en Cloud Run (A-26) y no hay un canal de notificación aprobado.

## Arquitectura

```text
aplicación ──► evento operativo (JSON, logger `app.ops`) ──► Cloud Logging (jsonPayload)
                                                                │
                              métrica basada en logs `catalog_manager_*` (contador, sin etiquetas)
                                                                │
                              política de alerta `Catalog Manager - *` ──► canal de notificación aprobado
Cloud Run (nativo): request_count 5xx ──► política «5xx sostenidos»      Uptime /health ──► política «servicio caído»
```

- `backend/app/utils/ops_events.py` define los eventos y **valida cada campo** (lista cerrada, formato estricto).
- `scripts/configure_monitoring_alerts.py` crea métricas y políticas (dry-run por defecto).
- **Un evento registrado no es una alerta.** 401, 403 y 429 sueltos solo quedan en logs; la agregación y el umbral los
  aplica Cloud Monitoring.

## Inventario de GCP (2026-10-22)

| Recurso | Existe | Pertenece a Catalog Manager | Acción |
|---|---|---|---|
| Servicio de Cloud Run de Catalog Manager | no (A-22) | — | A-26 |
| Políticas de alerta / canales / métricas de logs / uptime checks | **no se pudo inventariar**: la sesión de `bdccenter` pidió reautenticación (`gcloud auth login`, no interactivo) y el componente `gcloud alpha` no está instalado | desconocido | volver a inventariar con sesión válida (`--service-name … ` sin `--apply` lo hace) |
| Sinks de logs | no inventariado (idem) | desconocido | — |
| Canal de notificación aprobado | **PENDIENTE** | — | aprobar y pasar su ID |

No se detuvo ni cambió de cuenta: la parte de GCP queda bloqueada hasta que `bdccenter` vuelva a iniciar sesión. Se
respetó la regla de no usar otra identidad. El script **no** usa `gcloud alpha`: llama a las APIs REST de Logging y
Monitoring con el token de `bdccenter`.

## Eventos

| Evento | Severidad | Dónde se emite | Métrica | Alerta |
|---|---|---|---|---|
| `AUDIT_WRITE_FAILED` | CRITICAL | `audit_service.event` (A-16 es fail-open) | `catalog_manager_audit_write_failed` | **sí**, una ocurrencia |
| `STARTUP_REJECTED` | CRITICAL | `config.py` (configuración inválida, A-21) | `catalog_manager_startup_rejected` | **sí**, una ocurrencia |
| `UNHANDLED_ERROR` | ERROR | error no controlado (A-10) que no es de BigQuery/FTP | `catalog_manager_unhandled_error` | sí, sostenido |
| `BIGQUERY_FAILURE` | ERROR | error de `google.*` o de `bigquery_service`/`bq_policy` (no el rechazo por presupuesto de A-09) | `catalog_manager_bigquery_failure` | sí, repetido |
| `FTP_FAILURE` | ERROR | error que pasa por `ftp_service`/`ftplib` (conexión, login, subida, borrado) | `catalog_manager_ftp_failure` | sí, repetido |
| `ACCESS_REJECTED` | WARNING | `_deny` de A-17 (403 autenticado), **acotado** como la auditoría | `catalog_manager_access_rejected` | solo **pico** |
| `RATE_LIMITED` | WARNING | `_log_rejection` de A-15 (un cubo nuevo agotado) | `catalog_manager_rate_limited` | solo **pico** |
| `BACKUP_FAILED`, `BACKUP_MISSING` | — | **reservados**: A-20 aún no tiene job programado | — | no (dependencia A-20/A-26) |
| `VALIDATION_REJECTED` | INFO | `validation_metrics.flush` (DASH-02): 400 agregados por ventana de 60 s, con plantilla de ruta, código estable, ids de catálogo y organización (solo UUID) y conteo; sin valores, cuerpos ni datos personales | — | no |
| 401 / 403 / 429 individuales, `QUERY_REJECTED_LIMIT`, validación de archivos | — | solo logs / auditoría existentes | — | **no** |

Además, políticas sobre métricas nativas de Cloud Run: **5xx sostenidos** (`run.googleapis.com/request_count`,
`response_code_class="5xx"`) y **servicio caído** (uptime check HTTPS a `/health`, solo si se da `--service-url` del
servicio de Catalog Manager; `/health` es público, A-18).

## Campos

Permitidos (`FIELDS`): `event`, `severity`, `environment` (`development`/`test`/`production`), `request_id` (el de
A-10), `route` (**plantilla**, p. ej. `/catalogs/{catalog_id}/export`, nunca la URL real), `method`, `status_code`,
`duration_ms`, `resource_type` (`bigquery`/`ftp`), `error_type` (**solo el nombre de la clase**), `category` (rate
limit), `permission` (A-17), `action` (acción de auditoría).

Prohibidos: `Authorization`, JWT, tokens, contraseñas, credenciales de FTP/Firebase, cuerpos, filas, CSV/XLSX, SQL,
mensajes o *stack traces* de excepciones en el evento, correos, teléfonos, ids de usuario/organización/catálogo/registro.
Cualquier campo fuera de la lista se descarta y un valor con formato inválido se **descarta** (no se «limpia»). El
traceback completo sigue únicamente en el log de texto del error (A-10), no en el evento ni en las métricas.

**Etiquetas de métricas**: ninguna (cardinalidad 1). `request_id`, correos e ids no se usan como etiqueta; el
`request_id` queda en el log para investigar.

## Filtros

Toda métrica se limita a `resource.type="cloud_run_revision"`, `resource.labels.service_name="<servicio>"`,
`jsonPayload.event="<EVENTO>"` y `jsonPayload.environment="production"`. Así los eventos de DEV no disparan alertas de
producción (A-21) y nada de otros servicios del proyecto entra. El nombre del servicio es **obligatorio** y solo se
acepta `catalog-manager-api` o `catalog-manager-api-prod`; no se inventó el nombre definitivo (lo fija A-26).

## Umbrales (todos PROVISIONALES: no hay tráfico de producción para calibrarlos)

| Alerta | Severidad | Ventana | Umbral | Racional |
|---|---|---|---|---|
| Auditoría fallida | CRITICAL | 5 min | > 0 | A-16 es fail-open: una ocurrencia ya es una operación sin rastro |
| Arranque rechazado | ERROR | 5 min | > 0 | el servicio no sube; solo ocurre en producción con configuración errónea |
| 5xx sostenidos | ERROR | 5 min | > 5 respuestas | evita una petición suelta; sin ratio (no hay tráfico base) |
| Errores no controlados | ERROR | 10 min | > 4 eventos | 500 genéricos repetidos |
| BigQuery | ERROR | 10 min | > 2 eventos | descarta un fallo transitorio aislado |
| FTPS | ERROR | 10 min | > 2 eventos | idem; el FTPS de producción depende del hosting (A-05 cancelada) |
| `ACCESS_REJECTED` | WARNING | 10 min | > 20 eventos | cada evento ya está acotado a 1 por usuario/recurso/5 min: 20 son muchos usuarios o recursos |
| `RATE_LIMITED` | WARNING | 10 min | > 30 eventos | cada evento es un cubo nuevo agotado |
| Servicio caído | CRITICAL | 5 min sin pasar `/health` | uptime fallido | solo con servicio real y URL |

Recalibración: tras 2–4 semanas de tráfico real, revisar el conteo de cada métrica y ajustar con la misma herramienta
(el script no modifica políticas existentes: se cambian en la consola o con otra versión del nombre).
Latencia: no se define alerta (no hay SLA empresarial ni línea base); se puede agregar cuando exista una medición.

## Notificación

Se requiere un **canal de notificación aprobado**; el script recibe su **ID** (nunca un correo o webhook). Solo muestra
tipo, nombre y estado del canal. `--apply` sin canal falla (fail-closed). Estado: **PENDIENTE**.

## Aplicar (cuando existan servicio y canal)

```text
python scripts/configure_monitoring_alerts.py --service-name catalog-manager-api                     # dry-run + inventario
python scripts/configure_monitoring_alerts.py --service-name catalog-manager-api \
    --notification-channel <ID> --service-url https://<url-del-servicio> --environment production --apply
```

Requiere `bdccenter` con sesión válida; crea solo lo que no existe (idempotente), nunca modifica ni borra. No toca
presupuestos (A-25) ni hace remediación automática.

## Runbook de incidentes

Todos los eventos llevan `request_id` (el de A-10: cabecera `X-Request-ID` y cuerpo de los 500). Filtro base en Logs:
`resource.type="cloud_run_revision" resource.labels.service_name="<servicio>" jsonPayload.event="<EVENTO>"`.

| Alerta | Qué significa | Revisar primero | Escalar |
|---|---|---|---|
| Auditoría fallida | una operación se completó sin evento en `catalog_manager.auditoria` | el evento (`error_type`, `action`, `request_id`); permisos y estado de BigQuery; la operación afectada en el log de texto por `request_id` | de inmediato si se repite o hay un patrón de acciones sensibles |
| Arranque rechazado | el servicio no arrancó (A-21) | el log de texto del arranque (nombra el recurso incoherente, sin valores secretos): `ENVIRONMENT`, dataset, FTP, CORS | al responsable del despliegue |
| 5xx / no controlados | errores internos | `UNHANDLED_ERROR`/`BIGQUERY_FAILURE` con `route` y `request_id`; el traceback en el log de texto | si afecta rutas de escritura o dura > 15 min |
| BigQuery | fallo inesperado del backend de datos | estado de BigQuery, permisos de `catalog-manager-api`, cuotas; distinguir de `QUERY_REJECTED_LIMIT` (control normal) | si persiste |
| FTPS | conexión/login/subida fallida | disponibilidad del hosting y credenciales (A-05); distinguir de «archivo inválido» (400, no alerta) | si las imágenes no se pueden subir |
| Pico `ACCESS_REJECTED` | muchos 403 de usuarios autenticados | auditoría `ACCESS_REJECTED` (por `organizacion_id`/usuario) para ver si es un usuario o muchos | seguridad, si es sostenido |
| Pico `RATE_LIMITED` | muchos cubos agotados | `categoria` y `route` del evento; ¿un cliente mal configurado o un ataque? | seguridad, si es sostenido |
| Servicio caído | `/health` no responde | Cloud Run (revisión, instancias) y los logs de arranque | de inmediato |

### Ejemplo: `AUDIT_WRITE_FAILED`

```text
alerta → abrir el evento → request_id y action → buscar ese request_id en el log de texto (ruta, resultado)
       → consultar catalog_manager.auditoria por request_id (consulta en docs/auditoria.md): ¿falta el evento?
       → evaluar el impacto (qué operación y quién) → causa (BigQuery, permisos, esquema)
```

Durante la investigación **no se modifica** `catalog_manager.auditoria`; si hay que reconstruir el rastro se registra en
la bitácora del incidente. Ninguna alerta reinicia servicios, cambia IAM, revoca usuarios ni rota secretos.

## Propuesta no implementada: cambios de IAM

Alertar cambios de IAM sobre `catalog-manager-api` (y las futuras cuentas de despliegue/ejecución) con un filtro de
auditoría **preciso** (`protoPayload.methodName` de IAM + el recurso de esa cuenta). No se creó porque el proyecto es
compartido y un filtro amplio de IAM generaría ruido de otros sistemas; se definirá con A-12/A-26.

## Dependencias y limitaciones

| Dependencia | Efecto |
|---|---|
| A-26 (Cloud Run) | nombre y revisión del servicio; sin ellos no hay métricas nativas, uptime ni validación real de las políticas |
| Canal de notificación aprobado | sin él no se aplica nada (fail-closed) |
| A-20 | `BACKUP_FAILED`/`BACKUP_MISSING` quedan reservados hasta que exista el job programado |
| A-21 | el filtro `environment="production"` evita falsos positivos de DEV |
| A-22 / A-23 | GitHub notificará los fallos del CI por su propio mecanismo; no se alerta desde aquí |
| Sesión de `bdccenter` | inventario de GCP y `--apply` requieren `gcloud auth login` |

Límites: los umbrales no están calibrados; las políticas nunca se probaron con notificación real; el clasificador de
errores distingue BigQuery/FTP por el origen del error (clase y traceback), no por su mensaje, así que un error
inesperado de otro origen cae en `UNHANDLED_ERROR`. El hallazgo de `npm audit` (registro del 2026-10-21: 1 crítica y 6 altas;
resultado actual **NOT VERIFIED**) no se trata aquí. Estado posterior: P-BLOCKED-01 fue remediado y cerrado el 2026-11-06; véase `docs/dependencias-frontend.md`.

# Auditoría append-only (A-32)

Fila del plan: *"CA-2: auditoría append-only vía Cloud Logging + sink"* (riesgo: manipulación de la auditoría; responsable: Dev + GCP). Estado: **PARCIAL** — el código, el script
y las pruebas están listos; **no existe todavía el destino real** (bucket + sink) porque `bdccenter` no tiene permiso para crearlos y no hay servicio Cloud Run de Catalog Manager desplegado.

## Amenaza

`catalog_manager.auditoria` (A-16) está en el mismo dataset que usa la aplicación. Inventario de lo que puede hacer hoy la identidad de runtime
`catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com` (solo lectura de IAM, 2026-10-22):

| Componente | Identidad que escribe | ¿Puede modificar/borrar? | Uso |
|---|---|---|---|
| `catalog_manager.auditoria` (66 filas; sin expiración) | la runtime SA, con INSERT desde `audit_service` | **Sí**: la runtime SA es `WRITER` del dataset `catalog_manager` (permite UPDATE, DELETE y DROP de tablas); también `projectWriters` | auditoría consultable (A-16) |
| logs `app.ops` (A-24) | stderr de Cloud Run, ingerido por la plataforma | no desde la app; el bucket `_Default` guarda 30 días y no está bloqueado | métricas y alertas |
| Cloud Logging `_Required` | Google | no (400 días, **bloqueado**), pero solo guarda Cloud Audit Logs de administración, no los eventos de la app | evidencia de la plataforma |
| roles de proyecto de la runtime SA | — | solo `roles/bigquery.jobUser` y `roles/secretmanager.secretAccessor`: **sin** permisos de Logging | — |

Es decir: un bug o una identidad comprometida podría hacer `UPDATE`/`DELETE`/`DROP` sobre `auditoria` y no quedaría una segunda evidencia independiente. A-32 la agrega; no sustituye a A-16.

## Arquitectura

```text
audit_service.event()  (A-16)
   ├─ build_row  → fila sanitizada
   ├─ emit_archive(row)  ← NUEVO, ANTES del INSERT, nunca lanza           logger "app.audit" → stderr de Cloud Run
   └─ INSERT en BigQuery  (si falla: AUDIT_WRITE_FAILED de A-24; la copia ya salió)
                                   ↓ (plataforma, sin credenciales de escritura en la app)
                     Cloud Logging, recurso cloud_run_revision/catalog-manager-api-prod
                                   ↓ sink "catalog-manager-audit-prod" (filtro exacto)
                     bucket dedicado "catalog-manager-audit"  (retención aprobada; bloqueo = decisión aparte)
```

**Por qué Cloud Logging y no otra tabla de BigQuery**: otra tabla en `catalog_manager` o con la misma runtime SA seguiría siendo escribible/borrable por la aplicación. Con Cloud Logging la app solo imprime una línea; la plataforma la ingiere, y el bucket pertenece a una
identidad (el sink) y a roles de Logging que la runtime SA no tiene. El bucket dedicado con retención (y, al final, bloqueo) es lo que lo hace *append-only*.

### Filtro del sink (exacto, solo producción)

```text
resource.type="cloud_run_revision" AND resource.labels.service_name="catalog-manager-api-prod"
AND jsonPayload.application="catalog-manager" AND jsonPayload.audit_append_only=true AND jsonPayload.environment="production"
```

Definido una sola vez en `backend/app/utils/audit_archive.py` (`SINK_FILTER`) y reutilizado por el script. No se usa `severity`, ni se capturan otros servicios del proyecto compartido. El nombre `catalog-manager-api-prod` es la convención de A-26 (`deploy_cloud_run.py`).
`development` y `test` emiten con su propio `environment` y nunca cumplen el filtro.

## Evento archivado

Cada línea JSON: `application`, `audit_append_only`, `schema_version`, `environment`, `event_time_utc`, `event_id` (= `auditoria_id`), `request_id`, `action`, `outcome`, `status_code`, `actor_id` (UUID interno),
`organization_id`, `catalog_id`, `record_id`, `field`, `resource_type`, `resource_id`, `metadata` (reducida), `has_before_after`, `audit_record_hash`, y `synthetic` solo en pruebas de enrutamiento.

- **Excluido**: `valor_anterior` y `valor_nuevo` (solo queda `has_before_after` y el hash), cuerpos, filas, CSV, SQL, tokens, contraseñas, correos, teléfonos, rutas del FTP y secretos. La `metadata` se reduce otra vez a números, booleanos y fichas cortas (`[A-Za-z0-9_.-]`);
  cualquier otro texto se sustituye por `[omitido]`. Limitación: una ficha sin espacios sobrevive; sigue siendo responsabilidad de quien llama a A-16 no poner datos de negocio en la metadata.
- **`event_id` y `request_id`** son los de la fila de BigQuery: permiten emparejar `auditoria` ↔ archivo ↔ logs `app.ops` ↔ la petición HTTP. Una re-emisión repite el mismo `event_id`: es el mismo evento lógico (no se deduplica en el destino).
- **`audit_record_hash`**: SHA-256 (`sha256:v1:`) del JSON canónico de la fila sanitizada de A-16 (las mismas 15 columnas, sin `fecha_evento`). Sin secreto ni HMAC; permite detectar que una fila de BigQuery cambió después de archivada (se recalcula y se compara),
  incluidos `valor_anterior`/`valor_nuevo` aunque no se copien. No es una cadena criptográfica ni prueba de autoría.

## Fallos

| Caso | Comportamiento |
|---|---|
| falla el INSERT de BigQuery | la copia append-only **ya salió** (se emite antes); A-24 emite `AUDIT_WRITE_FAILED`; la operación continúa (A-16 fail-open) |
| falla la copia (logging) | la operación y el INSERT continúan; queda un `ERROR` interno con solo el tipo de la excepción; **no** se genera otro evento de auditoría (sin recursión) |
| Cloud Logging no disponible | la línea se pierde en el origen igual que cualquier log; se detecta comparando `auditoria` con el archivo (runbook) |
| A-16 sigue fail-open | no se cambió a fail-closed |

## Estado real de GCP (2026-10-22, solo lectura con `bdccenter`)

- Buckets de Logging: `_Default` (30 días, sin bloquear) y `_Required` (400 días, bloqueado). **No existe** bucket ni sink de Catalog Manager; los sinks existentes son los dos predeterminados.
- Cloud Run: hay 8 servicios de otros sistemas; **ninguno** de Catalog Manager (A-26 PARCIAL).
- `bdccenter` solo tiene `logging.buckets.get`, `logging.sinks.get/list`, `logging.logEntries.list/create`: **no puede** crear buckets (`logging.buckets.create`), sinks (`logging.sinks.create`) ni cambiar IAM.
  No se cambió de identidad ni se pidió Owner: queda como acción del Owner/administrador de Logging (A-12).
- **Cambios en GCP: ninguno.**

## Pasos pendientes (Owner / administrador de Logging)

1. Aprobar la **retención** (no hay una aprobada; no se inventa 30/90/365 días/7 años). Propuesta a decidir: la que exijan las políticas de la empresa para evidencia de seguridad.
2. Desplegar el servicio `catalog-manager-api-prod` (A-26) con `ENVIRONMENT=production`.
3. Con una cuenta con `logging.buckets.create` y `logging.sinks.create` (p. ej. un administrador de Logging), o dándoselos temporalmente a `bdccenter` por decisión expresa del Owner:

   ```bash
   python scripts/configure_audit_archive.py                       # dry-run: plan e inventario
   python scripts/configure_audit_archive.py --retention-days <aprobado> --environment production --apply
   ```

   El script solo crea lo que falta, nunca sobrescribe (informa diferencias), no borra, no cambia IAM y **no bloquea** el bucket. Muestra la *writer identity* del sink: documentarla.
4. **IAM**: si el destino queda en el mismo proyecto no se requieren roles extra para el sink; si GCP lo pide, conceder a la *writer identity* solo `roles/logging.bucketWriter` sobre ese bucket. **La runtime SA no recibe ningún rol de Logging** (`logging.admin`, `configWriter`, `bucketWriter`…): una prueba revisa que ningún script los conceda.
5. **Verificar el enrutamiento** con un evento sintético marcado `synthetic=true` y `action=AUDIT_ARCHIVE_TEST` (nunca como acción de un usuario real). Una forma sin desplegar datos reales:
   `gcloud logging write <log> '<json>' --payload-type=json --monitored-resource-type=cloud_run_revision --monitored-resource-labels=service_name=catalog-manager-api-prod,revision_name=qa,location=us-central1,configuration_name=qa`
   con el mismo payload que arma `build_archive_record(..., synthetic=True)`; comprobar que aparece en el bucket con el `event_id`, y que no contiene campos sensibles.
6. Solo después de verificar filtro, recepción y retención: evaluar el **bloqueo** del bucket (`locked`). Es **irreversible** (la retención ya no se puede reducir ni borrar el bucket antes de tiempo): requiere aprobación expresa del Owner. Sin bloqueo, quien tenga permisos de administración de Logging en el proyecto compartido puede reducir la retención.
7. (Fuera de A-32) Reducir el permiso de escritura de la runtime SA sobre `catalog_manager.auditoria` en BigQuery (hoy dataset `WRITER`) es un cambio de IAM aparte.

## Pruebas (`backend/tests/test_audit_archive.py`)

Mismo `event_id`/`request_id`, campos de enrutamiento, filtro exacto, `development`/`test` fuera de producción, exclusión de valores antes/después, solo campos permitidos, inyección de token/contraseña FTP/correo/teléfono/SQL/valores de negocio,
hash determinista y *tamper test* (cambiar la fila mutable no cambia el evento archivado y el hash lo detecta), fallo del INSERT con la copia ya emitida, fallo de la copia sin recursión ni fuga, y las propiedades del script (dry-run, `--apply` con `production` y retención explícita,
cuenta y proyecto fijos, un solo servicio, solo-crear, sin borrado/bloqueo/IAM). Sin Cloud Logging ni BigQuery reales.

## Runbook de investigación de un incidente

1. Buscar el `event_id` o el `request_id` en `auditoria` (BigQuery) y en el bucket `catalog-manager-audit` (`jsonPayload.event_id="…"`).
2. Comparar las dos evidencias: `action`, `outcome`, `status_code`, `actor_id`, recurso, `request_id`.
3. Recalcular el hash de la fila de BigQuery (`record_hash` de `audit_archive.py` con las 15 columnas, sin `fecha_evento`) y compararlo con `audit_record_hash` del archivo; si no coincide, la fila fue modificada.
4. Un evento en el archivo sin fila en BigQuery indica borrado o un fallo de A-16 (revisar `AUDIT_WRITE_FAILED`); una fila sin evento archivado indica emisión fallida o un periodo previo al archivo.
5. No modificar registros durante la investigación; preservar copias.
Una herramienta de reconciliación de solo lectura (`compare_audit_archive`) queda como mejora futura.

## Límites

- A-32 queda **PARCIAL** hasta que existan el bucket, el sink, la retención aprobada y el enrutamiento verificado. El bloqueo (`locked`) sigue siendo una decisión separada del Owner.
- El archivo no es un sistema de alertas (A-24) ni cambia A-16 a fail-closed.
- No se archivan valores de negocio; el hash solo prueba integridad comparativa de la fila.
- Fuera de alcance: A-30, A-31, A-33, migraciones de A-28.

# Presupuesto y alertas de costos (A-25)

Objetivo: enterarse a tiempo de un sobrecosto con alertas al **50 %, 90 % y 100 %** de un presupuesto mensual.
Estado: **PARCIAL — preparado y probado, NO aplicado**. No existe ningún presupuesto creado por Catalog Manager y no
se puede crear con la identidad actual.

## Estado actual (verificado con `bdccenter`, solo lectura)

| Aspecto | Resultado |
|---|---|
| Identidad / proyecto | `bdccenter@grupogranauto.mx` / `base-maestra-gn`, token válido |
| Facturación del proyecto | habilitada; cuenta vinculada `******885FEA` (el ID completo no se guarda en el repositorio) |
| Listar cuentas de facturación | `bdccenter` no ve ninguna |
| IAM de la cuenta de facturación | `getIamPolicy` denegado |
| Cloud Billing Budget API | **deshabilitada** en el proyecto |
| Presupuestos existentes | no consultables (sin permiso y con la API apagada) |
| Billing Export a BigQuery | **no verificable** con los permisos actuales; no hay datasets con nombre de facturación en `base-maestra-gn`, pero el export puede estar en otro proyecto. **No se activó** (es una configuración global de Billing que afecta a otros sistemas) |

**Bloqueo**: gestionar presupuestos exige un rol sobre la cuenta de facturación (p. ej. Billing Account Administrator o
uno que incluya `billing.budgets.*`). Eso depende de Finanzas / el Owner y no se resuelve cambiando de identidad
(A-12 sigue PARCIAL). Tampoco se habilitó la API: sin permiso para administrar presupuestos no aporta nada.

## Parámetros pendientes

| Parámetro | Valor |
|---|---|
| Monto mensual | **PENDIENTE DE APROBACIÓN** (sin valor por omisión; `--monthly-amount` obligatorio para aplicar) |
| Moneda | **PENDIENTE**: se lee de la cuenta de facturación al aplicar; no se asume USD ni MXN y no se convierte |
| Canal / destinatario de notificación | **PENDIENTE DE APROBACIÓN** (ni correo personal, ni webhook, ni Pub/Sub, ni el canal de A-24 sin aprobación) |
| Umbrales | **50 %** advertencia temprana · **90 %** advertencia alta · **100 %** presupuesto alcanzado (sobre gasto actual) |

## Proyecto compartido: qué mide y qué no

`base-maestra-gn` es **compartido** por muchos sistemas. Un presupuesto filtrado a ese proyecto mide el **gasto TOTAL del
proyecto**, no el costo exclusivo de Catalog Manager:

```text
Presupuesto del proyecto  ≠  Presupuesto exclusivo de Catalog Manager
```

Una alerta al 90 % puede deberse a otro sistema. Por eso el presupuesto es una protección general, y el costo propio se
investiga con las etiquetas de BigQuery (abajo). **No** se crean presupuestos en otros proyectos que Catalog Manager
consulta (`base-maestra-huerpel`, `base-maestra-mena`, etc.): también son compartidos.

## Atribución de costos

**Qué proyecto paga las consultas.** El cliente de BigQuery se crea con `project=settings.google_cloud_project`
(`base-maestra-gn`): los *jobs* se ejecutan y se facturan en ese proyecto aunque lean tablas de otros proyectos
(`proyecto.dataset.tabla`). El proyecto donde vive un dataset no es quien paga el query; sí paga el almacenamiento.

**Etiquetas de los jobs** (`GovernedClient`, A-09 + A-25): `application=catalog-manager` y
`environment=development|production|test` (nuevas, de baja cardinalidad) más las de A-09 `app=catalog-manager` y
`operation=<operación>`. Nunca correo, `request_id`, ni ids como etiquetas nuevas. Nota: A-09 ya etiquetaba, cuando
el valor es seguro, con `organization=<id>` y `catalog=<id>` (UUID, sin PII); queda como observación revisar su
cardinalidad, no se cambió en A-25.

Consulta de costo propio (jobs de la aplicación, últimos 30 días):

```sql
SELECT
  (SELECT value FROM UNNEST(labels) WHERE key = 'environment') AS entorno,
  (SELECT value FROM UNNEST(labels) WHERE key = 'operation')   AS operacion,
  COUNT(*) AS jobs,
  ROUND(SUM(total_bytes_billed) / POW(1024, 3), 3) AS gib_facturados
FROM `region-us`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
  AND EXISTS (SELECT 1 FROM UNNEST(labels) WHERE key = 'application' AND value = 'catalog-manager')
GROUP BY entorno, operacion
ORDER BY gib_facturados DESC;
```

No se ejecutó ninguna consulta costosa para medir esto. Los jobs anteriores a A-25 solo llevan `app`.

### Clasificación de costos

| Servicio | Atribución | Nota |
|---|---|---|
| Consultas de BigQuery | **ATRIBUIBLE** (jobs con `application`/`app`; presupuesto por consulta de A-09) | solo desde A-25 con `application`/`environment`; antes, por `app` |
| Almacenamiento de BigQuery (tablas de catálogo) | **PARCIALMENTE ATRIBUIBLE** | por dataset/tabla etiquetada (A-06); datasets compartidos con otros sistemas |
| Snapshots de A-20 (`catalog_manager_backups`) | **ATRIBUIBLE** | dataset propio |
| Cloud Run (escenario LEGADO, A-26) | **ATRIBUIBLE** si hubiera existido; el plan nunca se ejecutó | registro del 2026-10-22: el servicio habría sido propio |
| Logging / Monitoring (previsto al 2026-10-22, A-24) | **PARCIALMENTE ATRIBUIBLE** | por filtros de `service_name`; el volumen total es compartido |
| Firebase Auth | **NO ATRIBUIBLE** | proyecto y cuota compartidos con PROD y otros sistemas |
| FTPS / hosting de imágenes | **fuera de GCP Billing** | costo del proveedor de hosting |
| DEV vs PROD | **parcial** | A-21 sigue PARCIAL: comparten proyecto, así que sus costos no se separan por proyecto; solo por la etiqueta `environment` en los jobs |

No hay una cifra total de Catalog Manager porque al 2026-10-22 no podía atribuirse con certeza; el estado actual queda **NOT VERIFIED**.

## Script: `scripts/configure_budget_alerts.py`

Dry-run por defecto, solo `bdccenter`, **proyecto fijo** `base-maestra-gn` (no hay `--project`), solo crea, sin secretos,
sin acciones destructivas. Dry-run real del 2026-10-22 (sin escribir nada):

```text
Project: base-maestra-gn
Billing account: ******885FEA
Budget amount: PENDIENTE
Currency: PENDIENTE
Thresholds: 50 % / 90 % / 100 %
Notification: PENDIENTE
Apply allowed: NO   (insufficient Billing permissions, Budget API deshabilitada, falta monto, falta canal…)
```

`--apply` exige **todo**: identidad correcta; proyecto permitido; cuenta de facturación vinculada = la esperada (se compara
solo el sufijo); permiso `billing.budgets.create/list` (`testIamPermissions`); Budget API **ya** habilitada (nunca la
habilita); moneda leída de la cuenta; `--monthly-amount`; `--notification-channel` (ID aprobado); `--environment production`.
Si falta algo, aborta. Si ya existe un presupuesto equivalente (mismo nombre, o mismo proyecto con los mismos umbrales)
responde `SKIPPED_EXISTS` y no toca nada. No modifica ni borra presupuestos, no apaga el proyecto, no deshabilita
facturación, no borra recursos, no usa Pub/Sub ni funciones.

```text
python scripts/configure_budget_alerts.py                                         # dry-run
python scripts/configure_budget_alerts.py --monthly-amount <N> --notification-channel <ID> \
    --environment production --apply                                              # solo con permiso de Billing
```

## Procedimiento futuro

1. Obtener permiso de Billing aprobado sobre la cuenta (Finanzas / Owner) y que se habilite Cloud Billing Budget API.
2. Validar `bdccenter` (`gcloud auth login` si hace falta; token válido).
3. Verificar la cuenta de facturación (el dry-run la compara con la esperada).
4. Verificar la moneda (el dry-run la muestra).
5. Acordar el monto mensual *(pendiente; no definido al 2026-10-22, estado actual **NOT VERIFIED**)*.
6. Acordar el destinatario/canal de notificación *(pendiente; no definido al 2026-10-22, estado actual **NOT VERIFIED**)*.
7. Ejecutar el dry-run.
8. Revisar el plan (`Apply allowed: SI`).
9. Ejecutar `--apply`.
10. Verificar el presupuesto en Billing (nombre, umbrales 50/90/100, alcance).
11. Probar la notificación de forma segura (sin forzar gasto; p. ej. el aviso de prueba del canal).

## Respuesta ante una alerta

| Umbral | Acción |
|---|---|
| **50 %** | revisar la tendencia del mes y el ritmo de gasto |
| **90 %** | revisar los servicios y *jobs* responsables (consulta de arriba; ¿Catalog Manager u otro sistema?) |
| **100 %** | investigar de inmediato el crecimiento y decidir con Finanzas |

**Nada se hace automáticamente**: no se apaga el proyecto, no se deshabilita la facturación y no se borran recursos.

## Qué NO hace el presupuesto

- No limita ni corta el gasto: solo avisa (el tope real por consulta es `maximum_bytes_billed`, A-09).
- No distingue a Catalog Manager del resto del proyecto compartido.
- No cubre FTPS/hosting ni gastos de otros proyectos.
- No sustituye la revisión de la atribución por etiquetas.

## Dependencias y límites

| Dependencia | Efecto |
|---|---|
| A-12 (Owner/IAM) | sin rol de Billing no se puede aplicar ni verificar nada; A-25 permanece PARCIAL |
| A-21 (PARCIAL) | sin proyecto DEV dedicado, el costo DEV/PROD no se separa por proyecto |
| A-24 (PARCIAL) | las alertas operativas son otra acción; no se intentó completarlas aquí |
| A-26 | LEGADO: el plan de Cloud Run nunca se ejecutó; los costos de la plataforma actual quedan **NOT VERIFIED** en este documento |
| Hallazgo `npm audit` | registro del 2026-10-21: 1 crítica y 6 altas, no tratadas aquí; resultado actual **NOT VERIFIED**. Estado posterior: P-BLOCKED-01 fue remediado y cerrado el 2026-11-06; véase `docs/dependencias-frontend.md` |

Para marcar **CORREGIDO** faltará: permiso de Billing, API disponible, presupuesto real creado, monto aprobado, moneda
validada, notificación aprobada y una alerta real verificada.

# Estado final del plan de seguridad (A-01 a A-36)

Fecha de consolidación: 2026-10-22. Fuente: `docs/plan-seguridad.md` y la documentación de cada acción. **20 acciones CORREGIDAS y 16 PARCIALES.** No se crea una A-37; los pendientes se rastrean en este documento y en `docs/iam-remediation-backlog.md`.
> **Foto histórica, no estado actual:** este documento consolida principalmente el estado al 2026-10-22, con actualizaciones parciales del 2026-10-29. Las expresiones "hoy", "estado real" y "PRE-DEPLOY" se refieren a esas fechas; lo que no se haya confirmado después queda **NOT VERIFIED**. La producción actual observada de Catalog Manager corre en Coolify; Railway es **LEGADO**: fue la plataforma documentada en 2026-10-29, ya no se utiliza y su proyecto fue eliminado. **A-05 está CANCELADA** (no hay autorización para crear otra cuenta FTPS): no queda código ni documentación de A-05 sin commit.

Distinción usada en todo el documento: **pendiente técnico** (código, configuración o infraestructura que se puede ejecutar) frente a **decisión de Owner / Negocio / Host** (que el repositorio no puede tomar ni suplir).

## 1. Acciones CORREGIDAS (20)

| Acción | Resumen | Documento |
|---|---|---|
| A-01 | Rutas y nombres de archivo del FTPS validados de forma central | `docs/imagenes-seguridad.md` |
| A-02 | Identidad: `email_verified`, proveedor Google, dominio, usuario activo, sin autocreación | `docs/autorizacion.md` |
| A-03 | Solo Google en Firebase Auth | `docs/firebase-auth.md` |
| A-04 | `secretAccessor` condicionado a `ftp-*` (**reverificado por A-36**: `ftp-user` y `ftp-password` sí, `credenciales-json` no) | `docs/pendiente-owner.md` |
| A-06 | Solo se opera sobre tablas creadas por Catalog Manager (etiquetas) | `docs/tablas-administradas.md` |
| A-07 | Subidas de imágenes endurecidas | `docs/imagenes-seguridad.md` |
| A-08 | Rol mínimo y límites en importaciones | `docs/importaciones-seguridad.md` |
| A-09 | Presupuesto de bytes, etiquetas y límites en BigQuery | `docs/consultas-bigquery.md` |
| A-10 | Errores genéricos con `request_id` | `docs/manejo-errores.md` |
| A-13 | API key de Firebase restringida | `docs/firebase-auth.md` |
| A-14 | Cabeceras de seguridad y CSP en enforce | `docs/headers-seguridad.md` |
| A-15 | Limitación de frecuencia por usuario y por IP | `docs/rate-limiting.md` |
| A-16 | Auditoría ampliada y normalizada | `docs/auditoria.md` |
| A-17 | Autorización única por organización/catálogo | `docs/autorizacion.md` |
| A-18 | Prueba de autenticación/autorización de todas las rutas | `docs/pruebas-autorizacion-rutas.md` |
| A-19 | `/images/ftp-test` eliminado | `docs/pruebas-autorizacion-rutas.md` |
| A-27 | Versiones fijas de secretos en el despliegue | `docs/cloud-run-seguridad.md` |
| A-28 | Borrado seguro e idempotente de catálogos, registros e imágenes (papelera recuperable) | `docs/eliminacion-catalogos.md`, `docs/eliminacion-registros-imagenes.md` |
| A-29 | Identificadores SQL validados, nombres reservados | `docs/nombres-campos-seguros.md` |
| A-36 | **Proceso** de revisión trimestral de IAM + primera revisión | `docs/revision-trimestral-iam.md` |

Salvedades de las corregidas: A-13 y A-14 necesitan la **URL de producción** (referrer de la API key, HSTS) cuando exista el despliegue; A-36 es un proceso (los hallazgos que produce están abiertos, ver el backlog) y su primera revisión espera la firma del Owner/Seguridad.

## 2. Acciones PARCIALES (16)

Nota: en esta sección y en la sección 4, A-26 (Cloud Run) aparece como dependencia **histórica** de la foto. A-26 está LEGADO y no es un prerrequisito operativo actual; los controles equivalentes en la plataforma actual quedan **NOT VERIFIED**.

| Acción | Bloqueo | Dependencia | Quién debe actuar | Evidencia que falta |
|---|---|---|---|---|
| **A-05** FTPS | **CANCELADA**: no está autorizado crear otra cuenta FTP/FTPS en el hosting. Al 2026-10-29, producción usaba la credencial existente (`FTP_USER` / `FTP_PASSWORD` en Railway); el riesgo de cuenta amplia queda como **riesgo residual abierto** | A-35, A-20, A-34 | Host | solo se reabre si el hosting autoriza una cuenta exclusiva |
| **A-11** 2SV | verificación en 2 pasos de administradores | — | Administrador de Workspace | captura/export de 2SV obligatoria y llaves FIDO |
| **A-12** IAM | `bdccenter` no puede modificar IAM; IAM de la organización invisible; el inventario original omitió las llaves USER_MANAGED (erratas aplicadas) | A-26, A-36 | Owner / organización | decisiones sobre el backlog y aplicación; IAM de la organización |
| **A-20** Backups | imágenes del FTPS sin respaldo verificable; copia externa a GCS y job programado | A-05, A-26, A-34 | Dev + Host | backup de imágenes, job programado al desplegar |
| **A-21** DEV/PROD | proyecto de GCP, Firebase, SA, secretos y FTP DEV dedicados | — | Owner + Dev | entorno DEV real separado de `base-maestra-gn` |
| **A-22** CI/CD | Al 2026-10-22, CI sin ejecutar en GitHub. Verificado el 2026-11-06: el CI se ejecuta en GitHub y sus cuatro jobs (`repo-checks`, `backend`, `frontend`, `images`) terminaron en `success` sobre el SHA desplegado `cf97fc1`, pero **ninguno es check requerido** (`docs/github-protecciones.md`); WIF y cuenta de despliegue (LEGADO); digest; `npm audit` (1 crítica y 6 altas en esa fecha; remediado en el código local el 2026-11-06: 0 críticas, 12 en el árbol completo y 4 en producción, residuales documentados en `docs/dependencias-frontend.md`; aún no desplegado) | A-21, A-23, A-26 | Dev + Owner (WIF/IAM) | WIF + SA de despliegue (LEGADO); checks de CI como requisito real, hoy no disponible en la protección de rama; las dependencias del frontend ya están remediadas con residuales documentados (no es una auditoría en cero) |
| **A-23** GitHub | Al 2026-10-22 no se pudo auditar ni aplicar nada en GitHub: `gh` no estaba instalado y no había sesión de administrador. Auditado el 2026-11-06 (solo lectura): `main` **sin protección** (`protected: false`); la protección de rama clásica y los rulesets no están disponibles en el plan GitHub Free con repositorio privado (`HTTP 403`); sin PR, aprobaciones ni checks obligatorios; el entorno remoto `Catalog Manager / production` tiene 0 reglas y no coincide con el `production` del workflow LEGADO. `CODEOWNERS` no existe (local ni remoto). Clasificación: `UNPROTECTED_OR_UNSAFE`; no se probó ningún push | A-22 | Administrador de GitHub | decisión sobre plan o visibilidad del repositorio (no es una recomendación); mientras tanto un push a `main` puede desplegar producción vía los webhooks de Coolify |
| **A-24** Alertas | nada creado en GCP: sin Cloud Run, canal de notificación aprobado ni umbrales definitivos | A-26 | Dev + Owner (canal) | políticas y métricas creadas, prueba de alerta |
| **A-25** Presupuesto | `bdccenter` sin permiso de facturación, API deshabilitada, monto/moneda/canal pendientes | — | Owner de facturación | presupuesto 50/90/100 % creado |
| **A-26** Cloud Run | **LEGADO**: el plan de Cloud Run nunca se ejecutó. Al 2026-10-29, producción corría en Railway (`docs/runbook-despliegue.md`, marcado LEGADO); la producción actual observada corre en Coolify | — | — | no aplica; los controles equivalentes deben revisarse sobre la plataforma actual |
| **A-30** Exportación/fotos | **dos decisiones de Negocio**: ¿VIEWER puede exportar masivamente? (al 2026-10-22 sí; el código local actual también lo permite para los catálogos asignados; estado en producción **NOT VERIFIED**) y ¿las fotos activas pueden ser públicas?; validación HTTP del hosting | A-34, A-35 | Negocio / Seguridad + Host | decisiones escritas; prueba con archivo sintético en el hosting |
| **A-31** Revocación | implementación y tests preparados; **activación bloqueada** hasta confirmar acceso efectivo a `firebaseauth.users.get` de la identidad runtime (`roles/viewer` ya lo incluye; falta evidencia efectiva) | A-26, A-12 | Owner (IAM) + Dev | confirmación IAM efectiva, `enforce` activo, QA en runtime real |
| **A-32** Auditoría append-only | no existen el bucket de Logging ni el sink; retención sin aprobar; `bdccenter` sin `logging.buckets.create`/`logging.sinks.create` | A-26, A-12 | Owner / admin de Logging | bucket + sink creados, enrutamiento verificado, retención aprobada (y bloqueo, decisión irreversible) |
| **A-33** Identidad por organización | la arquitectura no está aprobada; recomendación: endurecer la SA única primero | A-26, A-12, A-21, A-22 | Owner + Dev | decisión de arquitectura; IAM aplicado |
| **A-34** Fotos privadas (GCS) | sin bucket, ubicación ni IAM; decisión A-30; migración de metadatos y de fotos legacy sin hacer | A-30, A-12, A-05 | Negocio + Owner + Dev | bucket PAP/UBLA, IAM mínimo, migración copiada y verificada |
| **A-35** FTPS/TLS | alias `ftp.bi-grupogranauto.mx` no coincide con el certificado; el servidor acepta `USER` sin TLS | A-05 | Host | TLS obligatorio para autenticación y datos; FTP plano deshabilitado |

## 3. Pendientes PRE-DEPLOY (foto del 2026-10-22, antes del primer despliegue productivo)

Separados del resto; registro de esa fecha, con actualizaciones parciales del 2026-10-29, no estado actual. Sin evidencia posterior, cada estado queda **NOT VERIFIED**:

| # | Requisito | Estado en la foto | Quién |
|---|---|---|---|
| 1 | Migración `scripts/migrate_catalog_delete_state.py` (columna `borrado_estado`, A-28) | **sin aplicar** en la foto (dry-run → revisión → aplicar). Verificación read-only del 2026-11-06: `catalogos.borrado_estado` existe en producción (`STRING`); prerrequisito de esquema de A-28 presente | Dev con `bdccenter` |
| 2 | Migración `scripts/migrate_image_cleanup_table.py` (tabla `imagenes_pendientes`, A-28); sin ella borrar un registro con imagen falla de forma segura (500) | **sin aplicar** en la foto. Verificación read-only del 2026-11-06: `imagenes_pendientes` existe en producción (`TABLE`) | Dev con `bdccenter` |
| 3 | Migración de `imagenes_pendientes` para el backend de almacenamiento (A-34), solo si se decide usar GCS | **no escrita** | Dev |
| 4 | A-26: imagen por digest, servicio `catalog-manager-api-prod` con la runtime SA (nunca la Compute), max instances, versiones fijas de secretos (A-27) | no desplegado | Dev + Owner |
| 5 | A-22: WIF, cuenta de despliegue, CI verde en GitHub; A-23: protecciones de `main` | pendiente | Dev + Owner + admin de GitHub |
| 6 | Configuración PROD (`ENVIRONMENT=production`, `FTP_HOST=svgs422…`, `FTP_SECURITY=tls`, `RATE_LIMIT_TRUSTED_PROXY_HOPS`, dominios) | documentada en `docs/despliegue.md` y `docs/runbook-despliegue.md`; sin aplicar | Dev |
| 7 | URL de producción: `CORS_ORIGINS`, dominio autorizado y referrer de la API key de Firebase (A-13), HSTS (A-14), `NEXT_PUBLIC_API_URL` | pendiente de la URL | Dev + Owner |
| 8 | A-31: demostrar `firebaseauth.users.get` con la identidad de runtime + `TOKEN_REVOCATION_CHECK=enforce` (sin el permiso, `enforce` rechaza todo con 503; no conceder `roles/firebaseauth.viewer` si `roles/viewer` ya lo cubre) | no demostrado / apagado | Owner (IAM) + Dev |
| 9 | A-32: bucket de Logging y sink con retención aprobada | no existen | Owner / admin de Logging |
| 10 | A-24 / A-25: alertas y presupuesto (requieren el servicio y un canal aprobado) | no creados | Dev + Owner |
| 11 | A-35: TLS obligatorio en el hosting (A-05, la cuenta FTPS exclusiva, está **cancelada**) | pendiente | Host |
| 12 | A-34: bucket privado (solo si se decide usar GCS) | no existe | Negocio + Owner |
| 13 | A-30: decisiones de VIEWER y de fotos públicas | pendientes | Negocio / Seguridad |

## 4. Dependencias entre las acciones parciales (foto histórica; A-26 LEGADO)

```text
A-12 (Owner/IAM) ──► A-31 rol Firebase · A-32 Logging · A-33 IAM · A-34 IAM · A-26 invoker (LEGADO)
A-22 (WIF/CI) ─► A-23 (protecciones) ─► A-26 (Cloud Run, LEGADO) ─► A-24 (alertas) · A-31 (QA) · A-32 (archivo) · A-33
A-05 (CANCELADA) ─► A-35 (TLS) · A-20 (imágenes) · A-34 (migración legacy)
A-30 (decisión) ─► A-34 (GCS)
A-21 (DEV real) ─► A-22 · A-33
```

## 5. Decisiones de Owner / Negocio / Host (no son tareas técnicas)

| Quién | Decide / aplica |
|---|---|
| **Owner** | el backlog IAM (`docs/iam-remediation-backlog.md`); demostrar `firebaseauth.users.get` para la runtime (A-31); bucket/sink de Logging, retención y bloqueo; WIF; invoker público; presupuesto y canal; proyecto DEV; arquitectura de A-33 |
| **Negocio / Seguridad** | A-30: exportación masiva por VIEWER y fotos públicas; retención de auditoría y de fotos; ubicación del bucket de A-34 |
| **Host (cPanel/Neubox)** | TLS obligatorio y FTP plano deshabilitado; certificado para el alias; renovación del certificado (vence 2026-12-11); respaldos del hosting |
| **Administrador de Workspace / GitHub** | 2SV (A-11); protecciones del repositorio (A-23) |
| **`bdccenter`** | solo lectura e inventario; puede crear recursos acotados con permisos existentes (bucket, SA, jobs, Cloud Run) pero **no** `setIamPolicy`, ni Logging buckets/sinks, ni facturación |

## 6. Estado del repositorio

- Suite: 1301 pruebas en verde (cifra histórica; la suite actual es mayor). Frontend: 29 pruebas, `tsc`, `eslint` y `next build` en verde.
- `npm audit` (registro del 2026-10-21, repetido en la consolidación del 2026-10-22): 7 vulnerabilidades, 1 crítica en `next` y 6 altas en `firebase` / `@firebase/firestore` / `@grpc/grpc-js` / `sharp` / `source-map-js`; no se usó `npm audit fix --force`. Estado al 2026-11-06 (P-BLOCKED-01 cerrado, remediación solo en la rama local y sin desplegar): `next` 16.3.4 → 16.4.5, 0 vulnerabilidades críticas, 18 → 12 en el árbol completo y 8 → 4 en producción; quedan residuales sin corrección segura (cadena `firebase` / `@grpc/grpc-js` y `minimatch` / `typescript-eslint`). Detalle y decisión sobre los scripts de instalación: `docs/dependencias-frontend.md`.
- Errata aplicadas: A-12 (llaves USER_MANAGED) y A-33 (condición de `secretAccessor`); ningún estado cambió.

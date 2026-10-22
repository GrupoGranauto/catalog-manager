# Backlog de remediación IAM (derivado de A-36)

Fuente: primera revisión trimestral (2026-10-22, `docs/iam-reviews/2026-Q4.json`, `docs/revision-trimestral-iam.md`). **Es una lista de propuestas: nada de esto se ejecutó** (sin cambios de IAM, llaves, secretos, Cloud Run, buckets ni hosting).
Los cambios los decide y ejecuta un Owner; `bdccenter` no tiene `setIamPolicy`. Las personas aparecen enmascaradas. Los conteos son **asignaciones** (un principal con un rol en un proyecto), no personas únicas.

## Lo que está bien (verificado)

La runtime `catalog-manager-api`: 0 llaves USER_MANAGED; `bigquery.jobUser` y `secretAccessor` **condicionado a `ftp-*`** (acceso efectivo: `ftp-user` y `ftp-password` sí, `credenciales-json` no; A-04 vigente); sin acceso a `catalog_manager_backups` ni a los datasets DEV;
sin roles de Logging, Storage ni `firebaseauth.viewer`. El riesgo siguiente es de plataforma compartida, no de la runtime.

## P1 — Llaves USER_MANAGED: 43 llaves en 24 cuentas de servicio, 7 proyectos (Catalog Manager runtime = 0)

Credencial que no caduca (`9999-12-31`). No se registra ni se lista material de llaves. **No borrar ninguna hasta identificar su consumidor.**

| Proyecto | Cuentas con llaves | Llaves | Owner del workload | Último uso |
|---|---|---:|---|---|
| `base-maestra-gn` | Compute por defecto (3), `drive-gpt` (4), `drive-py` (2), `openclaw-chat` (2), `sftp-load` (2), `api-382` (1), `autoinsights` (1), `mcp-bigquery-reader` (1) | 16 | desconocido para todas (sistemas ajenos a Catalog Manager); `sftp-load` y `drive-gpt` aparecen en otros hallazgos | no verificable (se necesitan registros de auditoría de uso de llaves) |
| `base-maestra-sierra` | `depositorio-sierra`, `repositorio-sierra`, `sierra`, Compute por defecto | 7 | desconocido | no verificable |
| `base-maestra-sado` | `gs-abd`, `gsbi-uploader`, `sado-uploader`, Compute por defecto | 5 | desconocido | no verificable |
| `gasme-bi` | `compute-engine-default-service`, `granauto`, `openclaw-gasme` | 5 | desconocido | no verificable |
| `base-maestra-delbravo` | App Engine por defecto, `cliente-delbravo`, `delbravo-py` | 6 | desconocido | no verificable |
| `base-maestra-huerpel` | `cliente`, `huerpelpy` | 4 | desconocido | no verificable |

Proceso propuesto (por cuenta): inventariar consumidor y propietario → verificar si existe una alternativa sin llave (identidad del servicio, WIF, impersonación) → migrar el workload → observar → **deshabilitar** (reversible) → confirmar → revocar. Se puede activar la política `iam.disableServiceAccountKeyCreation` solo después de migrar.
Bloqueo: requiere al Owner de cada sistema; `bdccenter` tiene `iam.serviceAccountKeys.create` (A-12) pero no debe usarlo.

## P2 — Owner / Editor: 14 Owner y 7 Editor a personas, 13 Owner/Editor a cuentas de servicio

| Grupo | Detalle | Clasificación |
|---|---|---|
| Owner de personas (14) | en los 7 proyectos (principales enmascarados en docs/iam-reviews/2026-Q4.json); `aa***` y `dr***` repiten en varios | **requiere revisión del Owner**; un Owner de emergencia con 2SV de llave puede estar justificado, el resto es candidato least privilege |
| Editor de personas (7) | `dr***` (varios proyectos), `bd***`, `ja***`, y dos cuentas del dominio externo `gasme.mx` en `gasme-bi` | los externos: **acceso sin justificar** hasta confirmar |
| Owner/Editor de cuentas de servicio (13) | Compute por defecto, App Engine por defecto y `cloudservices` en los proyectos (Editor); **`gs-abd@base-maestra-sado` con Owner y `secretmanager.admin`** | por defecto = **servicio legado**; `gs-abd` = **desconocido** (cuenta propia con Owner) |

No se quitó ningún rol. Siguiente paso: pedir a los dueños del proyecto el uso real y reemplazar por roles específicos; mantener un único Owner de emergencia.

## P3 — Token Creator y Service Account User (impersonación)

| Rol | Principal (técnico) | Alcance |
|---|---|---|
| `roles/iam.serviceAccountTokenCreator` (8 asignaciones) | `firebase-adminsdk-fbsvc`, `openclaw-chat` (`base-maestra-gn`); `base-maestra-sierra@appspot`; agentes de Pub/Sub de Google en `gn`, `delbravo`, `huerpel`, `sado`, `sierra` | proyecto |
| `roles/iam.serviceAccountUser` (5) | `grupo-sierra-ai`, `sftp-load` (en `gn`, `huerpel`, `sierra`) y `dr***` | proyecto |

- **Token Creator** permite generar tokens de acceso/ID y firmar como la cuenta de servicio *sin* desplegar nada. **Service Account User (`actAs`)** permite adjuntar la cuenta a un recurso (desplegar Cloud Run, funciones, VM) que ejecuta código como ella. Ambos, a nivel proyecto, permiten escalar a **cualquier**
  cuenta del proyecto, incluida `catalog-manager-api` (A-12). Los agentes de Pub/Sub son administrados por Google y el rol suele ser esperado para sus entregas push: no tratarlos como hallazgo sin confirmarlo.
- Propuesta: pasar los demás a nivel de cuenta concreta (previa confirmación del dueño). No se afirma que hayan abusado de ello; se afirma que podrían.

## P4 — Cuenta Compute por defecto (`base-maestra-gn`)

Roles: `run.admin`, `cloudfunctions.admin`, `pubsub.admin`, `dataflow.admin`, `secretAccessor` **sin condición** (lee todos los secretos, incluido `credenciales-json`), `bigquery.dataEditor`, `storage.objectAdmin`, entre otros; ejecuta los 8 servicios de Cloud Run y 4 funciones de otros sistemas.
Es un hallazgo de **plataforma compartida (A-12/A-26)**, no de Catalog Manager. No quitar permisos sin un mapa de consumidores; migrar servicio por servicio a cuentas propias y, antes, pasar `secretAccessor` a bindings por secreto.

## P5 — Acceso de datos entre proyectos

`catalog-manager-api` es WRITER de `catalog_manager` y de `raw_catalogos` en 7 proyectos. Es **necesario hoy** porque la arquitectura usa una sola identidad para metadatos y datos (A-33); no se califica como innecesario. Riesgos: puede modificar la auditoría mutable (**A-32**, hasta que exista el archivo) y borrar tablas
(mitigado por la propiedad de tablas, A-06). Reducción posible: rol de datos menos amplio que WRITER y, más adelante, identidad por proyecto (A-33).

## P6 — Cloud Run públicos

6 de 8 servicios con `allUsers` + `run.invoker`: `auto-version`, `backend-inventario-gemini`, `cloudtalk-allcalls`, `inventario-api`, `kommo-webhook`, `my-flask-app`. Todos **ajenos** a Catalog Manager (que no está desplegado). Responsable: el dueño de cada servicio (¿sigue siendo necesario `allUsers`? ¿autenticación o IAP?). No se tocan.

## P7 — Principales externos y eliminados

- **Dominios externos**: `autoinsights.mx` (`bigquery.user` en `gn`), `gasme.mx` (2 Editor en `gasme-bi`), `gruposado.com` (`storage.objectAdmin`, 2 asignaciones en `sado`). Distinguir legítimo (proveedor o filial con contrato) de sin justificar: **confirmar con el dueño de cada proyecto**.
- **Principales eliminados**: 9 referencias a la cuenta `autoinsights` ya eliminada (`bigquery.admin`, `storage.*`) en 6 proyectos. Candidatas a limpieza por el Owner (no otorgan acceso, pero ensucian el IAM y pueden reaparecer si se recrea la cuenta con el mismo nombre).

## Quién puede ejecutar cada remediación

| Remediación | Requiere Owner | Requiere Negocio | Requiere Host | ¿Puede `bdccenter`? |
|---|:-:|:-:|:-:|---|
| Inventariar consumidores de llaves / último uso | ayuda | — | — | parcial (lectura; registros de auditoría de llaves aún no revisados) |
| Deshabilitar/revocar llaves USER_MANAGED | sí | — | — | no (no debe usar `serviceAccountKeys`; sin `setIamPolicy`) |
| Quitar Owner/Editor, Token Creator, `serviceAccountUser` | sí | — | — | no (`setIamPolicy` ausente) |
| Reducir la cuenta Compute / `secretAccessor` por secreto | sí | — | — | no |
| Retirar WRITER amplios de la runtime | sí | — | — | no (depende de A-33) |
| Revisar `allUsers` en Cloud Run | sí (invoker) | dueños del servicio | — | no |
| Dominios externos / principales eliminados | sí | dueños de proyecto | — | no |
| `roles/firebaseauth.viewer` para la runtime (A-31) | sí | — | — | no |
| Bucket y sink de Logging (A-32) | sí / admin de Logging | retención | — | no (sin `logging.buckets.create` ni `logging.sinks.create`) |
| Bucket de imágenes (A-34) | sí | decisión A-30 | — | solo `storage.buckets.create`; no puede verificar ni dar IAM |
| TLS obligatorio y FTP plano (A-35) / cuenta FTPS (A-05) | — | — | sí | no |
| Inventario de IAM de la organización | sí (administrador de la organización) | — | — | no (invisible) |

## Relación con otras acciones

A-12 (decisiones y aplicación) · A-26 (Compute por defecto, invoker) · A-31 (rol Firebase) · A-32 (Logging y auditoría mutable) · A-33 (WRITER cross-project) · A-34 (bucket) · A-36 (repetir la revisión cada 3 meses y comparar con `docs/iam-reviews/2026-Q4.json`).

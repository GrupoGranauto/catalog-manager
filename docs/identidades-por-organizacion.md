# Identidades separadas por organización (A-33)

Fila del plan: *"CA-1: cuenta de servicio por organización"* — riesgo: aislamiento por IAM; esfuerzo alto; Dev + GCP; depende de A-26. La fila pide **implementar** la separación, no solo evaluarla; depende de un despliegue (A-26) que no existe y
de permisos de IAM que `bdccenter` no tiene. Esta acción entrega inventario, análisis y una decisión fundamentada; **no crea identidades ni cambia IAM**. Estado: **PARCIAL**.

## Estado actual (solo lectura, 2026-10-22)

Una sola identidad de runtime, `catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com` (la ejecutaría el servicio `catalog-manager-api-prod`, aún no desplegado), con un único cliente BigQuery global
(`bigquery_service.client`, proyecto de jobs/facturación `base-maestra-gn`) que usan ~50 llamadas: metadatos (`catalog_manager`: usuarios, roles, organizaciones, catálogos, auditoría) **y** datos de las organizaciones.

| Organización | Proyecto | Dataset | Catálogos (activos/inactivos) | Acceso actual de la runtime SA |
|---|---|---|---:|---|
| Granauto, Infiniti, Mitsubishi, Stellantis, Prueba | `base-maestra-gn` | `raw_catalogos` (compartido por las cinco) | 0 | proyecto: `bigquery.jobUser` + `secretmanager.secretAccessor` **condicionado a `ftp-*`**; dataset `raw_catalogos`: WRITER |
| Del Bravo | `base-maestra-delbravo` | `raw_catalogos` | 0 | dataset: WRITER (sin roles de proyecto) |
| Gasme | `gasme-bi` | `raw_catalogos` | 0 | dataset: WRITER |
| Huerpel | `base-maestra-huerpel` | `raw_catalogos` | 4 / 0 | dataset: WRITER |
| Mena | `base-maestra-mena` | `raw_catalogos` | 1 / 0 | dataset: WRITER |
| Sado | `base-maestra-sado` | `raw_catalogos` | 0 | dataset: WRITER |
| Sierra | `base-maestra-sierra` | `raw_catalogos` | 0 | dataset: WRITER |
| (metadatos de la aplicación) | `base-maestra-gn` | `catalog_manager` | — | dataset: WRITER (puede modificar `auditoria`, ver A-32) |

Hechos adicionales:
- Hay **11 organizaciones**, no la lista histórica; solo **Huerpel y Mena** tienen catálogos hoy (5 en total). Las cinco organizaciones de `base-maestra-gn` comparten **el mismo dataset**: un rol a nivel dataset no las separa (solo habría IAM por tabla).
- `secretmanager.secretAccessor` de la runtime está **condicionado** a los secretos `ftp-*`: lee `ftp-user` y `ftp-password` y **no** `credenciales-json` (corregido por A-36; el texto original decía que lo tenía a nivel proyecto sin condición).
  El exceso de lectura de secretos es el de la cuenta Compute por defecto (`secretAccessor` sin condición), que es de plataforma compartida (A-12/A-26).
- La política de IAM de la propia SA está vacía, pero en el proyecto `roles/iam.serviceAccountTokenCreator` lo tienen `firebase-adminsdk-fbsvc`, `openclaw-chat` y el agente de Pub/Sub: a nivel proyecto equivale a poder emitir tokens de **cualquier** SA, incluida la de runtime. También hay `Editor` en
  usuarios y SAs por defecto. Ya forma parte del alcance de A-12.
- FTPS es **global** (un host y las credenciales `ftp-user`/`ftp-password`, A-05 cancelada): no se duplican por organización.
- `bdccenter` puede crear service accounts y actuar como la runtime SA, pero **no** puede `setIamPolicy` (ni de proyecto, ni de SA, ni de datasets): cualquier binding nuevo exige un Owner.

## Blast radius

| Compromiso | Hoy (SA única) | Con identidades por organización |
|---|---|---|
| bug de autorización (A-17) | el bug decide qué catálogo se toca; la SA puede leer/escribir cualquier dataset | **ninguno**: lo evita el código y A-17; IAM no ve el bug |
| bug de SQL / tabla equivocada (A-29/A-06) | alcanza cualquier dataset de la SA (7 proyectos + `catalog_manager`) | **sí limita** si la consulta usa la identidad de la organización equivocada: BigQuery rechaza (defensa en profundidad) |
| credencial/runtime comprometida (token de metadatos) | todos los datos de las 11 organizaciones + `catalog_manager` + `ftp-user`/`ftp-password` | con **impersonación**: igual (el runtime principal puede emitir tokens de todas las SAs); con **workers separados**: solo la organización del worker comprometido |
| código arbitrario en el contenedor | igual que la fila anterior | igual que la fila anterior según la arquitectura |
| API/router comprometido | — | con workers: llama a cualquier worker (cada uno solo toca lo suyo); no obtiene credenciales de datos de todas |

Las SAs por organización **no** corrigen: autorización de usuarios (A-17), el exceso de `secretAccessor` sin condición de la cuenta Compute por defecto, ni a los demás principales con Token Creator/Editor del proyecto compartido.

## Arquitecturas evaluadas

| Opción | Qué ataque limita | Qué ataque NO limita | Permisos nuevos | Complejidad |
|---|---|---|---|---|
| **A. SA única** (hoy) | — | todos | ninguno | mínima |
| **B. Impersonación por organización** (runtime → `org-X` SA; IAM Credentials API, tokens cortos, un cliente por organización en caché) | bugs de lógica (SQL/tabla/org equivocada); atribución en Cloud Audit Logs por organización | credencial o código arbitrario: la runtime principal necesita `roles/iam.serviceAccountTokenCreator` sobre **todas** las SAs de organización, así que quien la comprometa las usa todas | N SAs + N bindings de Token Creator + N roles de datos | media: refactor del cliente global (~mitad de las 50 llamadas son de datos), caché/renovación de tokens, fallos de IAM Credentials en la ruta crítica |
| **C. Worker/Cloud Run por organización** (API → worker Huerpel → SA Huerpel…) | compromiso de un worker: solo su organización; la API ya no tiene credenciales de datos | compromiso de la API/router (llama a cualquier worker con su autorización de usuario); metadatos y secretos | N servicios, N SAs, invoker API→worker, N despliegues CI/CD (A-22), N revisiones, monitoreo por servicio | alta: proxy de todas las operaciones de datos, latencia, versiones, costos |
| **D. Una SA por proyecto de datos** (6 proyectos propios + 1 grupo `base-maestra-gn`) | acota por proyecto (que ya es la frontera natural de datos y facturación); combinable con B o C | las cinco organizaciones de `base-maestra-gn` siguen mezcladas (mismo dataset) | 7 SAs en lugar de 11 | igual que B o C según cómo se use |
| **E. Endurecer la SA única primero** | el exceso actual: rol mínimo en datasets (en lugar de WRITER), quitar Token Creator/Editor innecesarios | no separa organizaciones | cambios de IAM (Owner) | baja |

Detalle de B: es el patrón menos costoso, pero **no reduce el escenario más grave** (compromiso de la runtime), porque el principal que impersona también es la identidad comprometida. Su valor es atribución y contención de errores de lógica.
Detalle de C: es la única que da aislamiento material frente a compromiso, a costa de operar N servicios para **dos** organizaciones con catálogos hoy.
No se crean SAs «por si acaso»: sin un workload que las use solo aumentan la superficie administrativa.

## Patrón de IAM mínimo (futuro, no concedido)

- Identidad de datos de una organización (o de un proyecto): `roles/bigquery.jobUser` en `base-maestra-gn` (proyecto que ejecuta y factura los jobs, A-25) y, **solo en el dataset de esa organización**, el rol de datos mínimo que necesita
  (el actual WRITER permite DDL y DML; evaluar un rol personalizado). Nunca BigQuery Admin, Editor ni Owner.
- Identidad de metadatos/aplicación (`catalog_manager`): permisos solo sobre ese dataset y los secretos propios (por secreto, no a nivel proyecto).
- Sin llaves JSON, sin `GOOGLE_APPLICATION_CREDENTIALS`, sin `credenciales-json` (A-04/A-27): ADC / identidad del servicio y, en B, `iamcredentials.googleapis.com` con tokens de corta vida.
- Sin permisos de Logging administrativos para ninguna SA de organización: `app.audit` sigue llegando a Cloud Logging por la plataforma (A-32). La atribución por organización saldría de `organization` en el evento y del principal en Cloud Audit Logs de BigQuery, sin almacenar tokens.
- La SA de despliegue (A-22) es otra identidad distinta de las de runtime.

## Reglas de diseño si se implementa (tests a exigir)

1. El mapeo es **del servidor**: `catalog_id → organización real → identidad`; jamás desde `organization_id` del cuerpo, cabeceras o variables arbitrarias (allowlist central, sin emails de SA dispersos en el código).
2. Organización sin identidad configurada → **falla cerrada**; nunca cae a la SA global de producción.
3. `development` no puede usar identidades de producción (A-21; requiere un proyecto DEV real, aún inexistente: no crear SAs DEV dentro del proyecto PROD para fingir aislamiento).
4. `test` no contacta GCP; no hay llaves ni respaldo inseguro; el cliente no puede elegir la identidad (prueba de suplantación: usuario de la organización A con un `catalog_id` de la B queda rechazado por A-17 y, además, no obtiene la identidad de B).
5. Nada de `service_account_email` ni detalles de IAM hacia el frontend.

## Migración futura (si se aprueba D + B o C)

1. Cerrar A-26 (servicio desplegado) y A-12 (Owner revisa IAM, `secretAccessor`, Token Creator).
2. Crear las identidades (una por proyecto de datos con catálogos; empezar solo por las que tienen datos).
3. IAM mínimo (jobUser en el proyecto de jobs + rol de datos en el dataset correspondiente).
4. Organización piloto (Huerpel o Mena) detrás de un interruptor, **sin retirar** la SA global.
5. Pruebas cross-org (suplantación, organización desconocida, DEV vs PROD, sin llaves).
6. Observabilidad: eventos `app.ops`/`app.audit` con la organización; alertas ante fallos de IAM Credentials.
7. Migrar el resto y, solo después, retirar permisos globales (WRITER amplios).

**Rollback**: el interruptor vuelve a la SA global mientras sus permisos sigan vigentes (por eso se retiran al final); no requiere Owner ni llaves JSON.

## Recomendación

| | |
|---|---|
| **Arquitectura** | **E + A ahora**: mantener la SA única y endurecerla; **D + B** como piloto posterior (SA por proyecto de datos, impersonación) solo si el modelo de amenazas incluye errores de lógica entre organizaciones; **C** solo con un requisito de aislamiento ante compromiso o de cumplimiento |
| **Por qué** | hoy solo 2 organizaciones tienen catálogos y 5 comparten dataset; B no protege contra el compromiso de la runtime; C cuesta N servicios para 2 organizaciones; el mayor riesgo **inmediato** son los WRITER amplios y los Token Creator/Editor del proyecto compartido (el exceso de lectura de secretos es de la cuenta Compute por defecto, no de la runtime) |
| **Reduce** | (E) alcance de escritura e impersonación por Token Creator; (D+B) errores de lógica entre proyectos de datos y atribución |
| **No reduce** | autorización de usuarios (A-17); compromiso total de la runtime (B); el mezclado de las 5 organizaciones de `base-maestra-gn` |
| **Prerrequisitos** | A-26 (despliegue), A-12 (Owner/IAM), A-21 (proyecto DEV), A-22 (deploy SA) |

## Límites

- Sin cambios en GCP, sin código ni pruebas nuevas: no existe una arquitectura aprobada que conectar. El cliente BigQuery global (`bigquery_service.client`) se mantiene.
- Hasta que un Owner apruebe y aplique el IAM, A-33 queda **PARCIAL**. Fuera de alcance: A-05, A-30/A-31/A-32, A-34, migraciones de A-28.

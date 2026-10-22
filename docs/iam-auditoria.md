# Auditoría de IAM de `base-maestra-gn` (A-12)

Estado: **PARCIAL**. Inventario completo de lo visible a nivel de proyecto; **no se cambió ningún
permiso** (ver "Cambios realizados"). La reducción real requiere a un Owner del proyecto y, para
varios puntos, mapear dependencias de otros sistemas que comparten el proyecto.

| | |
|---|---|
| Fecha | 2026-10-21 |
| Cuenta usada | `bdccenter@grupogranauto.mx` (únicamente) |
| Proyecto | `base-maestra-gn` (número `573195873234`), organización `754725890456` |
| Modo | solo lectura (`get-iam-policy`, `list`, `describe`, lectura de metadatos de datasets y registros de auditoría) |

## Limitaciones (qué NO se pudo verificar)

| Limitación | Efecto |
|---|---|
| IAM de la **organización** (`754725890456`): `bdccenter` no tiene permiso para leerlo | **IAM heredado: NO VERIFICABLE con `bdccenter`.** Que un usuario no aparezca en el proyecto no prueba que no tenga permisos heredados. `bdccenter` mismo no figura en el IAM del proyecto: su acceso viene de un nivel superior |
| Google Workspace fuera de alcance (ver `docs/mfa-administradores.md`) | membresía de grupos y 2SV no revisadas |
| `bdccenter` solo tiene `getIamPolicy` sobre el proyecto (probado con `testIamPermissions`: no tiene `setIamPolicy` de proyecto, de cuentas de servicio, de secretos, de Cloud Run ni de datasets) | **no puede reducir permisos**; cualquier remediación IAM la ejecuta un Owner |
| `INFORMATION_SCHEMA.JOBS_BY_PROJECT` → Forbidden | no se pudo comprobar el **uso real** de BigQuery por persona |
| IAM Recommender: la API no está habilitada | no se habilitó (no se activan servicios por A-12) |
| Policy Troubleshooter | no se usó |

Lo que sí se pudo usar como evidencia de actividad: registros de auditoría de administración
(`SetIamPolicy`): 16 eventos en 60 días, por `dr***` (proyecto, secretos, datasets), `ja***`
(cuenta de servicio, dataset), `bdccenter` (secretos, 2026-10-17, trabajo de A-04) y agentes de Google.

## Principals humanos (nivel proyecto)

| Principal | Roles sensibles | Riesgo | Acción propuesta |
|---|---|---|---|
| `aa***@grupogranauto.mx` | `owner`, `resourcemanager.organizationAdmin`, `secretmanager.admin`, `secretmanager.secretAccessor` (sin condición) | **CRÍTICO** (Owner redundante con admin de secretos y de organización; lee todos los secretos) | Mantener un Owner de emergencia con 2SV de llave; quitar `secretmanager.admin`/`secretAccessor` personales y usar roles puntuales. **No automatizado** |
| `dr***@grupogranauto.mx` | `editor`, `resourcemanager.organizationAdmin`, `iam.serviceAccountAdmin`, `iam.serviceAccountUser`, `cloudfunctions.admin`, `billing.projectManager`, `bigquery.admin` | **CRÍTICO** (Editor + administración de cuentas de servicio + actor reciente en IAM) | Justificar uso; separar tareas de IAM de las diarias. **No automatizado** |
| `gd***@grupogranauto.mx` (SUPER_ADMIN de CM) | `bigquery.admin`, `storage.admin`; OWNER de los datasets de catálogos | **ALTO** | Evaluar `bigquery.dataEditor` + `jobUser`; `storage.admin` → `objectViewer/objectCreator` si solo sube/lee |
| `mq***@grupogranauto.mx` | `run.admin`, `run.invoker`, `bigquery.admin`, `cloudfunctions.invoker` | **ALTO** (despliega cualquier servicio del proyecto) | Confirmar que despliega; si solo consulta, `run.viewer` |
| `ja***@grupogranauto.mx` | `bigquery.admin` (+`jobUser`, `user`), `storage.admin` + `objectAdmin`, `logging.viewAccessor`, `mapsplatformdatasets.viewer` | **ALTO** (roles redundantes entre sí; hizo `SetIamPolicy` 2026-09/10) | Quitar los redundantes; revisar necesidad de `storage.admin` |
| `mb***@grupogranauto.mx` | `bigquery.admin`, `storage.admin` | **ALTO** | Evaluar roles mínimos |
| `ce***@grupogranauto.mx` | `bigquery.admin`, `storage.objectCreator` | **ALTO** | `bigquery.admin` suele sobrar si solo carga datos |
| `no***@autoinsights.mx` (**dominio externo**) | `bigquery.user` | **MEDIO** — REVISIÓN REQUERIDA | Confirmar si sigue necesario y qué dataset usa; si sí, limitarlo al dataset y no al proyecto |

6 personas con `bigquery.admin` y 3 con `storage.admin`. **No se cambió nada**: falta el uso real
(`JOBS_BY_PROJECT` no es legible para `bdccenter`) y el contexto organizacional. No hay grupos,
dominios, `allUsers`, `allAuthenticatedUsers` ni principals eliminados en el IAM del proyecto.

## Cuentas de servicio con roles sensibles

| Cuenta de servicio | Roles sensibles | Uso conocido | Riesgo | Acción propuesta |
|---|---|---|---|---|
| `573195873234-compute@developer…` (default Compute) | `run.admin`, `cloudfunctions.admin`, `pubsub.admin`, `dataflow.admin`, `secretmanager.secretAccessor` (todo el proyecto), `bigquery.dataEditor`, `storage.objectAdmin`, `chat.owner`… | **8 de 8 servicios de Cloud Run** y 4 funciones gen2 se ejecutan con ella; 6 de los 8 servicios son públicos (`allUsers`) | **CRÍTICO** (a nivel proyecto) | **A-26**: migrar servicio por servicio a cuentas propias; no tocar antes |
| `base-maestra-gn@appspot…` | `editor` | App Engine por defecto | **CRÍTICO** (cuenta de servicio con Editor) | **A-26/A-12 posterior**: confirmar si algo la usa y reemplazar |
| `autoinsights@…` | `bigquery.admin`, `run.admin`, `cloudfunctions.admin`, `dataflow.admin`, `pubsub.admin`, `storage.objectAdmin` | sistema "autoinsights" (no CM) | **ALTO** | Reducir a lo que use ese sistema |
| `firebase-adminsdk-fbsvc@…` | `firebaseauth.admin`, `iam.serviceAccountTokenCreator` (proyecto) | Firebase Admin SDK | **ALTO** (TokenCreator a nivel proyecto = puede impersonar cualquier cuenta de servicio) | Pasar el TokenCreator a nivel de cuenta concreta |
| `openclaw-chat@…` | `iam.serviceAccountTokenCreator` (proyecto), `bigquery.dataViewer`, `jobUser` | sistema ajeno a CM | **ALTO** (idem) | Idem |
| `sftp-load@…`, `grupo-sierra-ai@…` | `compute.admin`, `config.agent`, `iam.serviceAccountUser` (proyecto) | infraestructura (Infrastructure Manager/Compute) | **ALTO/MEDIO** | Confirmar dueños; acotar |
| `drive-gpt@…` | `billing.projectManager`; `serviceAccountAdmin` sobre la cuenta de Compute | ajeno a CM | **MEDIO** | Revisar |
| `mcp-bigquery-reader@…` | `viewer` (básico), `bigquery.jobUser`, `metadataViewer` | lectura | **MEDIO** (`viewer` es amplio) | Quitar `viewer` si no hace falta |
| `api-382@…` | `bigquery.dataEditor`, `dataViewer`, `user` | ajeno a CM | **BAJO/MEDIO** | Revisar |
| `vertex-express@…` | `aiplatform.expressUser` | Vertex | **BAJO** | — |
| Agentes administrados por Google | 33 principals de agentes de servicio | gestionados por Google | **INFORMATIVO** | No tocar |

### Escalada de privilegios por impersonación (hallazgo transversal)

`iam.serviceAccountTokenCreator` a nivel de **proyecto** (`firebase-adminsdk-fbsvc`, `openclaw-chat`)
e `iam.serviceAccountUser` a nivel de proyecto (`sftp-load`, `grupo-sierra-ai`, `dr***`, y Owner)
permiten actuar como **cualquier** cuenta de servicio del proyecto: la de Compute (`run.admin`, lee
todos los secretos), `autoinsights` (`bigquery.admin`) y también `catalog-manager-api`. Reducirlo a
nivel de cuenta concreta cierra ese camino. No se concedió TokenCreator a `bdccenter` (decisión de A-04).

## Cuenta de servicio de Catalog Manager: `catalog-manager-api@base-maestra-gn…`

| Verificación | Resultado |
|---|---|
| Roles de proyecto | `bigquery.jobUser`; `secretmanager.secretAccessor` **condicionado** a `resource.name.startsWith("projects/573195873234/secrets/ftp-")` (`solo-secretos-ftp-catalog-manager`) |
| Roles peligrosos (Owner, Editor, BigQuery Admin, Secret Manager Admin, IAM Admin, Run Admin) | **No** |
| Acceso a secretos | `ftp-user` y `ftp-password` sí (por la condición); `credenciales-json` **no** (solo tiene binding propio la cuenta de Compute) |
| Datasets (8 entradas, **WRITER** directo, sin acceso global) | `base-maestra-gn.catalog_manager`, `base-maestra-gn.raw_catalogos`, `base-maestra-delbravo.raw_catalogos`, `gasme-bi.raw_catalogos`, `base-maestra-huerpel.raw_catalogos`, `base-maestra-mena.raw_catalogos`, `base-maestra-sado.raw_catalogos`, `base-maestra-sierra.raw_catalogos` (los 7 de `raw_catalogos` cubren las 11 organizaciones activas) |
| Claves | 0 claves administradas por el usuario (solo la del sistema de Google) |
| Política de la propia cuenta | sin bindings: nadie tiene un permiso explícito sobre ella; **sí** puede ser impersonada por los TokenCreator/serviceAccountUser **de proyecto** indicados arriba |
| Despliegue | Catalog Manager **aún no está desplegado**; no hay servicio de Cloud Run con su nombre |

Veredicto: **mantiene mínimo privilegio** dentro de lo visible. Riesgo residual conocido: puede
escribir en `catalog_manager`, incluida la auditoría (**A-32**), y WRITER en un dataset permite
borrar tablas (mitigado por la propiedad de tablas, A-06).

### Regla para el despliegue futuro (A-26)

`catalog-manager-api` debe ejecutarse como `catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com`
y **nunca** como la cuenta de Compute por defecto. El frontend usa una identidad propia de mínimo
privilegio, o ninguna capacidad adicional de GCP.

## Secret Manager

| Principal | Alcance | `ftp-user` | `ftp-password` | `credenciales-json` |
|---|---|---|---|---|
| `catalog-manager-api` | `secretAccessor` condicionado a `ftp-*` | Sí | Sí | **No** |
| Cuenta de Compute (default) | `secretAccessor` en todo el proyecto + binding explícito en `credenciales-json` | Sí | Sí | Sí |
| `aa***` | `secretmanager.admin` + `secretAccessor` + Owner | Sí | Sí | Sí |
| `dr***`, cuenta de App Engine | `editor` (básico) | sin confirmar | sin confirmar | sin confirmar |

Ningún servicio de Cloud Run referencia secretos por configuración (variables o volúmenes), así que
si algún servicio usa `credenciales-json` lo lee por API en tiempo de ejecución: hay que revisar su
código antes de retirar el acceso a la cuenta de Compute (**A-26**). No se leyó ningún secreto.

## Claves de cuentas de servicio

| | |
|---|---|
| Cuentas de servicio inspeccionadas | 18 |
| Claves **administradas por el usuario** (USER_MANAGED) | ~~0~~ **16 en 8 cuentas de `base-maestra-gn`** (corregido por A-36; el 0 original era un error de inventario) |
| Claves administradas por Google | 1 por cuenta |
| Desconocidas | 0 |

La conclusión original («0 claves de usuario») **no es válida**. A-12 no inventarió correctamente las llaves USER_MANAGED; A-36 realizó el inventario correcto. Qué hacer con ellas: docs/iam-remediation-backlog.md.

No se creó ni se descargó ninguna clave (nota: `bdccenter` tiene el permiso `iam.serviceAccountKeys.create`;
no se usó y conviene retirárselo en A-12/A-26 si no lo necesita).

## Cloud Run, funciones, Cloud Build y Artifact Registry

| Servicio | Cuenta de servicio | ¿Público? | Catalog Manager |
|---|---|---|---|
| `auto-version`, `backend-inventario-gemini`, `cloudtalk-allcalls`, `inventario-api`, `kommo-webhook`, `my-flask-app` | Compute por defecto | **Sí** (`allUsers`) | no |
| `cloudtalk-tags`, `rcn-historico` | Compute por defecto | No | no |

- 4 funciones gen2 activas (`CloudTalk_AllCalls`, `CloudTalk_Tags`, `Kommo_Webhook`, `rcn-historico`) con la
  cuenta de Compute; 3 en estado `FAILED`/vacío (`responder`, `ask-gemini`, `responder_v1`): candidatas a limpieza.
- Cloud Build: sin triggers. Artifact Registry: 3 repositorios Docker (`cloud-run-source-deploy` en dos
  regiones, `gcf-artifacts`), con el análisis de vulnerabilidades desactivado. Quien puede modificar la
  cadena de suministro: Owner/Editor, `cloudbuild.builds.builder` (cuenta de Cloud Build) y las cuentas con
  `run.admin`/`cloudfunctions.admin` (cubierto por **A-22**).
- No se cambió ninguna cuenta de servicio de otros sistemas.

## Cuentas de servicio candidatas a revisión (sin roles de proyecto, sin Cloud Run)

`drive-py`, `sftp-gateway` ("vm-load"), `jaaron`, y tres `ais-gemini-key-*` ("OpenClaw - alan", "HA NYA",
"ADPC - JDPOWER"). **No** se eliminaron: pueden estar adjuntas a máquinas virtuales o a claves de AI Studio.

## Quién puede qué (resumen)

| Capacidad | Quién (visible en el proyecto) |
|---|---|
| Cambiar IAM | `aa***`, `dr***` (organizationAdmin), Owner; cuentas con `serviceAccountAdmin` (`dr***`, `drive-gpt` sobre Compute) |
| Leer secretos | `aa***`, cuenta de Compute, `catalog-manager-api` (solo `ftp-*`) |
| Desplegar Cloud Run | `mq***`, `autoinsights`, cuenta de Compute, Owner/Editor |
| Alterar Firebase Auth | `firebase-adminsdk-fbsvc` (`firebaseauth.admin`), Owner/Editor |
| Impersonar cuentas de servicio | `firebase-adminsdk-fbsvc`, `openclaw-chat` (TokenCreator); `sftp-load`, `grupo-sierra-ai`, `dr***` (serviceAccountUser) |

## Plan de remediación (propuesto; no ejecutado)

| # | Principal | Permiso actual | Uso comprobado | Propuesto | Riesgo de remover | Decisión |
|---|---|---|---|---|---|---|
| 1 | Cuenta de Compute | `secretAccessor` de proyecto | no (nadie referencia secretos) | acceso por secreto solo a quien lo lea | ruptura de servicios que lean `credenciales-json` por API | **A-26** tras mapear código |
| 2 | Cuenta de Compute | `run.admin`, `pubsub.admin`, `dataflow.admin`, `cloudfunctions.admin` | no | cuentas propias por servicio | alto (8 servicios y 4 funciones) | **A-26** |
| 3 | `firebase-adminsdk-fbsvc`, `openclaw-chat` | TokenCreator de proyecto | no | TokenCreator sobre la cuenta concreta que necesiten | medio | Owner, previa confirmación del dueño |
| 4 | `sftp-load`, `grupo-sierra-ai`, `dr***` | `serviceAccountUser` de proyecto | no | a nivel de cuenta concreta | medio | Owner |
| 5 | `aa***` | `secretmanager.admin` + `secretAccessor` + Owner | no verificable | solo Owner de emergencia + roles puntuales | bajo | Owner/organización |
| 6 | 6 humanos | `bigquery.admin` | no verificable (JOBS_BY_PROJECT prohibido) | `dataEditor`/`jobUser`/`dataViewer` según función | medio | tras pedir uso a cada persona |
| 7 | 3 humanos | `storage.admin` | no | `objectViewer`/`objectCreator` | medio | idem |
| 8 | `mq***` | `run.admin` | no verificable | `run.developer`/`viewer` | medio | validar flujo de despliegue |
| 9 | `no***@autoinsights.mx` | `bigquery.user` (proyecto) | no verificable | dataset concreto o retirar | bajo/medio | preguntar al dueño |
| 10 | `base-maestra-gn@appspot` | `editor` | no | rol específico o retirar | medio | A-26 |
| 11 | `bdccenter` | `iam.serviceAccountKeys.create` | no usado | retirar si no se necesita | bajo | decisión del administrador de la organización |
| 12 | Datasets de catálogos | grupos especiales del proyecto (WRITER/OWNER/READER) | n/d | quitar Editor del proyecto del acceso al dataset | medio | evaluar con BI |
| 13 | Servicios públicos | `allUsers` en 6 servicios | n/d | autenticación o IAP donde aplique | alto | dueños de cada servicio |

## Cambios realizados

**Ninguno — se requiere revisión antes de reducir permisos.** Ninguno de los puntos cumple todas las
condiciones para un cambio automático (permiso claramente innecesario, uso identificado, reemplazo mínimo,
sin afectar a otros sistemas, `bdccenter` con permiso para cambiarlo, forma de validar): `bdccenter` ni
siquiera puede modificar IAM, y nada de lo que afecta a Catalog Manager (su cuenta de servicio) está en
exceso.

## Hallazgos derivados

| Acción | Hallazgo |
|---|---|
| **A-26** | Cuenta de Compute por defecto con permisos amplios y 8 servicios + 4 funciones dependiendo de ella; 6 servicios públicos; `base-maestra-gn@appspot` con Editor |
| **A-32** | `catalog-manager-api` puede escribir en `catalog_manager` (auditoría) |
| **A-33** | Una sola cuenta de servicio para todas las organizaciones (WRITER en 8 datasets) |
| **A-22** | Cadena de suministro: sin triggers de Cloud Build, repositorios sin escaneo de vulnerabilidades |
| Otros | IAM de la organización no visible; TokenCreator/serviceAccountUser a nivel de proyecto; 6 servicios públicos corriendo con la cuenta de Compute; usuario externo; cuentas de servicio candidatas a limpieza |

## Para cerrar A-12

1. Un Owner de la organización/proyecto revisa este documento y decide cada fila del plan de remediación.
2. Pedir a cada persona con `bigquery.admin`/`storage.admin`/`run.admin` el uso real, o habilitar la lectura
   de `JOBS_BY_PROJECT` para quien audite.
3. Documentar el IAM heredado de la organización (lo puede leer un administrador de la organización).
4. Ejecutar las reducciones aprobadas y validar (BigQuery job de Catalog Manager, lectura de `ftp-user` y
   `ftp-password`, `credenciales-json` DENEGADO).

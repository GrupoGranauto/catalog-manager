# Runbook de despliegue (Railway) — LEGADO

> **LEGADO — NO USAR COMO PROCEDIMIENTO DE PRODUCCIÓN ACTUAL.**
>
> Este runbook documenta el despliegue histórico de Catalog Manager en Railway.
> La producción actual observada de Catalog Manager corre en Coolify
> (verificado el 2026-11-06).
>
> Este runbook permanece **LEGACY** y describe el despliegue histórico en Railway. El estado actual verificado de producción en Coolify se documenta en [`docs/coolify-produccion.md`](coolify-produccion.md). Este archivo no debe utilizarse como procedimiento vigente de despliegue.
>
> Todo lo que este documento presenta como "actual", "hoy" o equivalente
> respecto a Railway debe interpretarse como referencia al estado observado
> durante aquella etapa, no como descripción de la producción actual.
>
> Railway ya no se utiliza y su proyecto fue eliminado.

Documento de referencia sobre la liberación de Catalog Manager en Railway. Describe lo que fue verificado en modo de
solo lectura contra Railway durante esa etapa y se conserva como referencia histórica y operativa. Arquitectura, variables y riesgos de la credencial de BigQuery:
`docs/despliegue-railway-completo.md`. El runbook anterior de Google Cloud quedó como **LEGADO**:
`docs/legacy-runbook-cloud-run.md` (nunca se usó en producción).

> Reglas generales: una tarea y un commit selectivo por release; nunca `git add .`, `git add -A` ni `git commit -a`;
> nada de `redeploy`, `restart` ni rollback como respuesta genérica a un fallo; producción es un entorno protegido.

## 1. Producción en Railway (referencia)

| Elemento | Valor |
|---|---|
| Proveedor de ejecución | **Railway** (frontend y backend). BigQuery, Firebase Auth y el FTPS siguen fuera de Railway |
| Proyecto | `Catalog Manager` · `83f28643-e9c5-4819-9380-9daf4d23d272` |
| Environment | `production` · `07c020d1-14d9-44af-8b7b-a71d6d159eee` (no hay otro environment) |
| Backend | `catalog-manager-api-prod` · `d2abbebe-44ee-411f-833d-ea85f4d544f9` · FastAPI / Uvicorn · raíz `/backend` |
| Frontend | `catalog-manager-web-prod` · `861964f9-3512-4c10-bcff-41b145650f84` · Next.js 16 · raíz `/frontend` |
| Código fuente | GitHub `GrupoGranauto/catalog-manager`, rama `main` (ambos servicios) |
| Dominios | `catalog-manager-web-prod-production.up.railway.app` (frontend) y `catalog-manager-api-prod-production.up.railway.app` (backend); sin dominio propio |
| Réplicas | 1 por servicio (los contadores de A-15 y la caché de A-17 son por proceso: **no escalar** sin revisarlo) |
| Región | `us-east4-eqdc4a` |
| Build | Cada servicio se construye con su `Dockerfile` (`backend/Dockerfile`, `frontend/Dockerfile`): Railway lo **autodetecta** en la raíz del directorio fuente (los build logs muestran `load build definition from backend/Dockerfile` y `frontend/Dockerfile`). El panel/API muestra `RAILPACK` como builder por defecto del servicio: ver "Configuración de build y despliegue (IaC)" |
| Healthcheck | Backend `GET /health` y frontend `GET /login`, timeout 60 s en ambos, declarados en `.railway/railway.ts` y validados por Railway en deployments reales (ver "Configuración de build y despliegue (IaC)") |
| Política de reinicio | **No declarada** en la IaC: aplica el valor por defecto de Railway (`ON_FAILURE` con 10 reintentos), que no es configuración versionada propia |
| Cuenta | usar solo la cuenta de trabajo del workspace del proyecto; nunca credenciales personales ni tokens en el repositorio |

### Configuración de build y despliegue (IaC)

| Fuente | Qué dice (estado verificado el 2026-10-29, commit `6a2d7cf`) |
|---|---|
| Panel / API de Railway (configuración del servicio) | builder efectivo `RAILPACK`/por defecto (no se declara `DOCKERFILE`); backend healthcheck `/health` y frontend `/login`, 60 s; política de reinicio no declarada (default de Railway); 1 réplica por servicio |
| Railway Config File de cada servicio | **no configurado**. `railway config migrate status`: "No services in production read Config as Code" |
| Build logs | BuildKit con `backend/Dockerfile` (backend) y `frontend/Dockerfile` (frontend): Railway autodetecta el `Dockerfile` dentro de cada `rootDirectory` (`/backend`, `/frontend`). Verificado en builds de la migración IaC; en el deployment `7952eab6…` (backend, `6a2d7cf`) se vio `load build definition from backend/Dockerfile` |
| `.railway/railway.ts` | fuente de verdad versionada; `railway config plan` contra producción: 0 add / 0 change / 0 destroy (IaC y configuración remota convergen, sin drift conocido) |

**Los `backend/railway.json` y `frontend/railway.json` que existieron en el repositorio no eran la configuración efectiva.** Declaraban builder
`DOCKERFILE`, healthchecks (`/health`, `/login`) y reinicio `ON_FAILURE`, pero Railway no tenía configurado un *Railway Config File* para
ninguno de los dos servicios (esa ruta **no** sigue al Root Directory: hay que indicar la ruta absoluta, p. ej. `/backend/railway.json`) y el
estado de migración reporta 0 servicios leyendo Config as Code. Evidencia adicional: el deployment del backend pasó a `SUCCESS` 2 s después
de arrancar el contenedor, sin ningún sondeo `/health` en los logs. Se retiraron del repositorio.

Railway descontinúa *Config as Code* el 2026-12-01; Catalog Manager no se ve afectado porque ya no depende de esos archivos.

**Healthchecks (activos).** Railway ejecuta el healthcheck **durante el deployment**, antes de hacer live la nueva versión: consulta la ruta
hasta recibir un 2xx dentro de la ventana de 60 s; si no la recibe, el deployment falla y el anterior sigue sirviendo. No es monitoreo continuo
de la aplicación en ejecución. Evidencia en los deployments `7952eab6…` (backend) y `7cc77473…` (frontend), commit `6a2d7cf`:
`Starting Healthcheck`, `Path: /health` y `Path: /login`, `Retry window: 1m0s`, `Healthcheck succeeded!`. `/health` devuelve un JSON estático sin
dependencias externas y `/login` es una página cliente que no llama al backend ni a Firebase.

**Builder y reconciliación de la IaC.** Se intentó declarar `build.builder = "DOCKERFILE"` mediante Railway IaC. Railway aceptó el `apply`, pero el campo
no persistió: la configuración remota siguió en `RAILPACK`/por defecto y `railway config plan` seguía proponiendo el cambio. Se retiró la declaración
explícita y la IaC quedó alineada con la configuración persistida (normalización), manteniendo la autodetección del `Dockerfile`. No volver a declarar
`builder` en `.railway/railway.ts` sin comprobar antes que persiste.

**Política de reinicio.** No se declara en la IaC. El valor por defecto de Railway (`ON_FAILURE`, 10 reintentos) no es configuración versionada propia.

**Cambios de infraestructura de Railway:** se hacen por IaC (`.railway/railway.ts`), nunca por archivos `railway.json` (ya retirados):

```text
editar .railway/railway.ts  →  railway config plan  →  revisar el diff  →  railway config apply (con autorización)  →  verificar deployments  →  smoke  →  plan final 0/0/0
```

- Versión del SDK fijada en `.railway/package.json` (`railway` 3.16.0) y `.railway/package-lock.json`. Para planear desde un clon limpio: `npm install --ignore-scripts`
  dentro de `.railway/` y, desde la raíz del repo, `railway config plan --file .railway/railway.ts` con la CLI ligada al proyecto y environment de producción.
- En Windows el SDK ejecuta `railway` sin shell y puede fallar con el shim de npm: definir en la sesión la variable `_` con la ruta del `railway.exe` nativo (no guardarla en el repo).
- Las **variables no las gestiona la IaC** (`variables.managed: false`): viven en Railway (apartado 7).
- Nunca usar `--show-values` ni `--decrypt-variables`. `apply` es una mutación de producción: solo con autorización explícita y desde un plan fijado (`--out` / `--plan`).
- El baseline IaC fue validado y aplicado sin cambios de recursos; `.railway/railway.ts` es el archivo de configuración IaC versionado del proyecto.

Cuatro cosas distintas que no se deben confundir:

| Concepto | Qué es |
|---|---|
| **Commit fuente** | el hash de Git en `main` |
| **Deployment** | un intento de Railway de construir y publicar un commit en **un** servicio |
| **Servicio de runtime** | `catalog-manager-api-prod` o `catalog-manager-web-prod`: lo que ejecuta el contenedor |
| **Environment** | `production`: agrupa servicios y **sus variables** |

## 2. Flujo de liberación

```text
GitHub main  ──push──►  Railway crea un deployment por servicio
                              │
                              ▼
                        NEEDS_APPROVAL   (todavía NO está desplegado)
                              │  aprobación humana en el panel de Railway
                              ▼
                  QUEUED → BUILDING → DEPLOYING
                              │
                              ▼
                           SUCCESS   ← único estado que significa "desplegado"
                              │
                              ▼
                    logs + smoke público + smoke autenticado
```

Estados que verás (`list-deployments` / panel): `NEEDS_APPROVAL`, `WAITING`, `QUEUED`, `INITIALIZING`, `BUILDING`,
`DEPLOYING` (**intermedios**), `SUCCESS` (terminal bueno), `FAILED`, `CRASHED` (terminales malos), `SKIPPED`, `REMOVING`,
`REMOVED` (un deployment que ya fue reemplazado por uno más nuevo), `SLEEPING`.

- **Aprobación (comportamiento observado).** Los deployments automáticos de producción pueden quedar en `NEEDS_APPROVAL`.
  Mientras permanezcan ahí **no están desplegados**. La aprobación se hace **manualmente en Railway**, y después hay que
  esperar hasta `SUCCESS`. La aprobación no está garantizada ni automatizada: no darla por hecha.
- **Qué no sabemos.** No se pudo verificar en solo lectura *dónde* está configurada la aprobación ni su alcance (ambos
  servicios, environment `production`). Railway documenta que un push de un autor de GitHub **sin cuenta de Railway vinculada**
  (o sin rol Deployer o superior) no se despliega por defecto y genera una solicitud de aprobación; los deployments de este
  proyecto no informan creador. Eso es lo que Railway describe, **no** una causa confirmada aquí. No afirmar en ningún reporte
  en qué ajuste exacto vive el gate.
- **No afirmar éxito antes de `SUCCESS`.** `BUILDING` o `DEPLOYING` no son éxito.
- **Monorepo:** un commit que solo cambia el frontend (o solo el backend) puede generar deployment en **ambos** servicios,
  porque pertenecen al mismo repositorio. Eso no significa que el otro servicio haya cambiado funcionalmente. El criterio
  de un deployment sano es: **commit correcto + build correcto + runtime correcto**.

## 3. Procedimiento de release (en orden)

1. **Pre-check Git.** `git rev-parse HEAD`, `git rev-parse origin/main`, `git status --short`. El árbol debe estar limpio y
   contener solo lo que se va a liberar.
2. **Tests locales.** Backend: `cd backend` → `python -m unittest discover -s tests`. Frontend: `cd frontend` → `npm test`,
   `npx tsc --noEmit`, `npm run lint`, `npm run build`. Un fallo se corrige en el código; nunca se oculta
   (`docs/ci-cd.md`).
3. **Commit selectivo.** Archivos por nombre; revisar `git diff --cached` antes de confirmar. Un commit por tarea.
4. **Migraciones previas, si el release las exige.** Los scripts de esquema (`migrate_*.py`) no forman parte del deployment:
   se ejecutan a mano, primero en simulación y luego `--apply --environment production`, **antes** de aprobar el código que
   las usa (p. ej. `docs/eliminacion-registros-imagenes.md`, `docs/eliminacion-catalogos.md`). Con `bdccenter@grupogranauto.mx`.
5. **Push** a `main` (solo con autorización explícita).
6. **Identificar los deployments del hash exacto.** Listar los deployments recientes del environment `production` y anotar,
   para cada servicio: **hash esperado**, **id del deployment**, **servicio** y **estado**. El hash está en el detalle del
   deployment (`commitHash`).
7. **Verificar el hash antes de aprobar.** Aprobar solo deployments cuyo `commitHash` sea el que se pretende liberar. Un
   deployment de otro hash (p. ej. de un commit anterior que quedó pendiente) **no se aprueba**: se reporta.
8. **Aprobar** (persona autorizada, en el panel de Railway).
9. **Esperar un estado terminal** en ambos servicios: `SUCCESS`. Si alguno termina en `FAILED` o `CRASHED`, ir al
   apartado 8 y no continuar.
10. **Revisar logs** (apartado 6).
11. **Smoke público** y **smoke autenticado** (apartado 5).
12. **Verificar ausencia de regresiones:** el comportamiento que no debía cambiar sigue igual y no hubo escrituras inesperadas.
13. **Cerrar el release:** anotar hash, ids de deployment, hora de `SUCCESS` y resultado del smoke.
14. **Si algo falla:** apartado 8 (rollback).

## 4. Cómo validar cada servicio

**Backend** (`catalog-manager-api-prod`). Build: imagen de `backend/Dockerfile` construida y publicada sin errores. Runtime
esperado en los logs: arranque de FastAPI completo y Uvicorn escuchando. Al arrancar, el log registra
`Catalog Manager starting environment=production …` (sin secretos). Si falta una variable obligatoria o es inválida, el
arranque se rechaza por diseño (`STARTUP_REJECTED`): eso es un `FAILED`/`CRASHED`, no un problema de red.

**Frontend** (`catalog-manager-web-prod`). Build: `next build` compila, pasa TypeScript y genera las rutas; la imagen usa
salida `standalone`. Runtime esperado: Next.js arranca y queda `Ready` escuchando en el puerto que asigna Railway.

## 5. Smoke post-deploy

### 5.1 Smoke mínimo obligatorio

**Público (sin sesión):**

| Petición | Esperado |
|---|---|
| `GET /` del frontend | `200`. El código no hace redirección de servidor en `/` (`app/page.tsx` ni `proxy.ts`); confirmar en el primer smoke |
| `GET /login` del frontend | `200` (página pública; es también la ruta de healthcheck del deployment) |
| `GET /health` del backend | `200` |
| `GET /auth/me` del backend **sin token** | `401` (**es lo esperado**: la API exige JWT) |
| `GET /docs` del backend | `404`: en producción `docs_url`, `redoc_url` y `openapi_url` están en `None` (`backend/app/main.py`). Comprobación de configuración, no un gate de release |

**Autenticado (con una sesión real, nunca con un bypass):**

| Prueba | Esperado |
|---|---|
| `/auth/me` | `200` con la identidad y rol correctos |
| Inicio | carga la lista de organizaciones del usuario |
| Catálogos | abre una organización y un catálogo; carga esquema y registros |
| Accesos (SUPER_ADMIN / ADMIN) | carga la lista de usuarios |

Ampliar según el cambio liberado (p. ej. un formulario tocado → abrirlo y cancelar; un cambio de permisos → probar un rol limitado).

### 5.2 Principio de cero escrituras

Para un release que no cambia datos, el smoke usa **solo** `GET`, `OPTIONS`, navegación y abrir/cancelar modales. Evitar
`POST`, `PUT`, `PATCH` y `DELETE`, salvo que lo liberado exija expresamente una prueba de escritura. Cuando haga falta,
la escritura en producción debe ser **deliberada, mínima, identificable** (nombre claro, organización de prueba) y con
**limpieza** posterior cuando corresponda. Producción no se usa para experimentar.

## 6. Logs

**Backend:** buscar tracebacks, respuestas `5xx` y errores de arranque. **Frontend:** errores de arranque o de runtime,
errores de chunks y de hidratación.

- Railway puede marcar como `error` líneas normales que salen por `stderr` (p. ej. `INFO: Uvicorn running…`). **No
  diagnosticar por la etiqueta visual: evaluar el contenido.**
- Las líneas `AUDIT_EVENT` son eventos de auditoría de la aplicación; los correos salen enmascarados. No copiar valores
  sensibles a reportes.
- Un `401` en una petición de una página que aún no tenía token es normal; un `5xx` no lo es.

### Aviso conocido: A-31 (pendiente separado)

El backend de producción (Coolify) tiene `TOKEN_REVOCATION_CHECK=off` y lo advierte al arrancar. Es el pendiente **A-31** (revocación
de tokens, `docs/revocacion-tokens.md`): **no es un error del deployment** ni se corrige como parte de un release. No
ocultarlo ni tratarlo como fallo. El valor admite `off`, `observe` (consulta no bloqueante con telemetría) y `enforce`; el paso
`off → observe → enforce` es un bloque de rollout aparte y su rollback es `TOKEN_REVOCATION_CHECK=off` + redeploy de la API (sin revertir código).
Con `observe`, el aviso de arranque cambia a «observe… NO se bloquea».

## 7. Variables de entorno

- Pertenecen a **environment + servicio**: las del backend no existen en el frontend y al revés.
- Cambiar una variable genera un **cambio pendiente (staged)** que, al aplicarse, provoca un nuevo deployment. Revisar el
  cambio pendiente antes de aplicarlo. Las variables `NEXT_PUBLIC_*` del frontend se incrustan **al compilar**: cambiar una
  exige un build nuevo.
- Nombres registrados para Railway (sin valores): **backend** `ALLOWED_EMAIL_DOMAINS`, `CATALOG_MANAGER_DATASET`, `CORS_ORIGINS`,
  `ENVIRONMENT`, `FTP_HOST`, `FTP_PASSWORD`, `FTP_PORT`, `FTP_SECURITY`, `FTP_USER`, `GOOGLE_CLOUD_PROJECT`,
  `GOOGLE_SERVICE_ACCOUNT_JSON`, `IMAGE_STORAGE_BACKEND`, `RATE_LIMIT_TRUSTED_PROXY_HOPS`, `SUPER_ADMIN_EMAILS`,
  `TOKEN_REVOCATION_CHECK`; **frontend** `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_APP_ENV` y las seis `NEXT_PUBLIC_FIREBASE_*`.
  El significado de cada una está en `docs/despliegue-railway-completo.md`.
- **Registro de cambios de variables.** Si un release cambia variables, anotar **por separado** (fuera de Git y de estos
  documentos): qué variables cambiaron, dónde guardar el valor anterior y el nuevo de forma protegida (gestor de secretos), y el
  plan explícito para revertirlas. Nunca guardar valores secretos en Git, documentos o chats.
- **No** poner valores reales en documentos, commits, chats ni logs. Las credenciales FTP (`FTP_USER`, `FTP_PASSWORD`)
  viven como variables de Railway del backend; no se rotan ni se cambian por cuenta como parte de un release.

## 8. Rollback

### Qué dice Railway (documentación oficial; no se ejecutó ningún rollback para comprobarlo)

- El rollback se hace desde *Service → Deployments*: menú (⋯) de un deployment **anterior** → confirmar. Revierte al
  deployment exitoso elegido; Railway documenta que se restauran **la imagen Docker y las variables personalizadas**.
- Los deployments más viejos que la retención del plan **no** se pueden restaurar (no aparece la opción). En la API,
  `list-deployments` indica por deployment si `canRollback` es posible.
- `Redeploy` crea un deployment **nuevo** con el mismo código y la misma configuración de build/deploy; `Restart` reinicia
  el contenedor. Ninguno es un rollback.
- Las variables se manejan aparte: editarlas genera cambios **staged** que se aplican con un deploy.

**Regla del runbook:** aunque Railway documente que el rollback restaura variables, **no se da por garantizado** para este
proyecto (no está probado aquí y "variables personalizadas" no detalla variables referenciadas, compartidas ni selladas). Un
rollback de deployment **no** es un rollback garantizado de variables.

### Caso A: regresión de código

Situación: el deployment nuevo llegó a `SUCCESS` pero la funcionalidad está rota. Un deployment que falla **antes** de
activarse (`FAILED` en el build o en el arranque) no requiere rollback: Railway sigue sirviendo el último deployment sano; se
diagnostica con los logs y se corrige con un commit nuevo.

1. Identificar el **deployment sano anterior** y **verificar su commit** (`commitHash`).
2. Anotar el **deployment actual** (id y commit) y el **impacto**: ¿el release incluyó una migración de datos o de esquema?
   Un rollback de código **no** revierte datos (para eso, los snapshots de `docs/backups-recuperacion.md`). ¿El otro servicio
   también debe volver (monorepo)?
3. Ejecutar el **mecanismo de rollback de Railway** (no un revert apresurado ni `redeploy`/`restart`).
4. **Esperar el estado terminal** (`SUCCESS`).
5. Revisar **logs** (apartado 6) y repetir el **smoke** (apartado 5).
6. Corregir el defecto después, con un commit normal por el flujo del apartado 3. El rollback cambia lo que corre, no el
   contenido de `main`: anotar qué hash quedó en producción.

### Caso B: el release también cambió variables o configuración

**No asumir** que el rollback del deployment las restauró. Después del rollback, **verificar explícitamente** el estado de las
variables (nombres y cambios pendientes; los valores solo en el panel, nunca copiados a un documento) contra el registro de
cambios del apartado 7. Si hay que revertir variables, es una **acción independiente y deliberada** (stage → revisar → aplicar
→ `SUCCESS` → smoke), con el valor anterior guardado de forma protegida. Un cambio de configuración de servicio (declarado en
`.railway/railway.ts`) se revierte igual: por separado, con su plan revisado y con verificación.

> **`redeploy` ≠ rollback y `restart` ≠ rollback.** Un `redeploy` vuelve a construir/publicar con el **mismo** código y la
> misma configuración; un `restart` solo reinicia el contenedor actual. Ninguno devuelve a una versión anterior. No usarlos
> como respuesta genérica a un fallo: solo con una causa concreta y entendida (p. ej. un proceso colgado sin cambio de código).

## 9. Entornos: DEV vs PROD

| | DEV / local | PROD (Railway) |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` |
| Dataset de control | `catalog_manager_dev` | `catalog_manager` |
| Catálogos | `raw_catalogos_dev` (sintéticos) | `raw_catalogos` de cada organización |
| FTPS | local o falso | `FTP_HOST` real |
| Backend | `http://127.0.0.1:8000` | dominio de Railway |

Producción es un entorno **protegido**: las pruebas, el QA y los scripts de desarrollo no escriben indistintamente en ambos.
El backend se niega a arrancar si mezcla recursos de DEV y PROD. Los scripts administrativos de `scripts/` operan sobre
producción y solo escriben con `--environment production` (sin él, simulan). Detalle: `docs/entornos-dev-prod.md`.

## 10. Arquitectura híbrida y Secret Manager

El **runtime** de la aplicación es Railway; **no** todo está en Railway. Siguen en Google Cloud: BigQuery (datos y control),
Firebase Auth (identidad) y la cuenta de servicio cuya llave se entrega al backend como `GOOGLE_SERVICE_ACCOUNT_JSON`.
Toda operación de Google Cloud, BigQuery, Firebase, IAM o Secret Manager usa **solo** `bdccenter@grupogranauto.mx`
(proyecto `base-maestra-gn`).

| Función | Estado |
|---|---|
| Credenciales FTP del backend en producción | **Variables de Railway** (`FTP_USER`, `FTP_PASSWORD`). Secret Manager **no** es la fuente de runtime del FTP |
| Credencial de BigQuery en producción | Variable de Railway `GOOGLE_SERVICE_ACCOUNT_JSON` (no Secret Manager) |
| Secretos `ftp-user` / `ftp-password` y versiones fijas (A-27) | **LEGADO** del plan de Cloud Run (`docs/secretos-versiones.md`); el runtime no los lee |
| Revisiones de IAM sobre secretos (A-04, A-36) | siguen siendo válidas como higiene de seguridad del proyecto de GCP |

## 11. Plan de Cloud Run (LEGADO)

`docs/legacy-runbook-cloud-run.md`, `docs/cloud-run-seguridad.md`, `docs/catalog-manager-build-iam.md`,
`docs/secretos-versiones.md`, `scripts/deploy_cloud_run.py`, `backend/cloudbuild.yaml`, `frontend/cloudbuild.yaml` y el
workflow `.github/workflows/deploy.yml` (bloqueado) pertenecen al plan de Cloud Run, que nunca se usó. Se conservan como
historia; **ningún comando `gcloud run` de esos documentos aplica a producción**.

## 12. Procedimientos relacionados

| Tema | Documento |
|---|---|
| Arquitectura, variables, BigQuery y riesgo de la llave compartida | `docs/despliegue-railway-completo.md` |
| CI (qué comprueba cada job) y reproducirlo en local | `docs/ci-cd.md` |
| Entornos DEV / PROD y guardias | `docs/entornos-dev-prod.md` |
| Respaldo y recuperación de datos | `docs/backups-recuperacion.md` |
| Revocación de tokens (A-31, abierto) | `docs/revocacion-tokens.md` |
| Firebase: dominios autorizados y dominios de correo | `docs/firebase-auth.md` |
| Cabeceras de seguridad y CSP | `docs/headers-seguridad.md` |

# Despliegue completo en Railway (frontend y backend)

> **LEGACY / HISTÓRICO — Railway.** Railway ya no se utiliza para Catalog Manager y el proyecto fue eliminado. Este documento conserva únicamente la arquitectura, variables, riesgos y procedimiento del despliegue histórico en Railway documentado hasta octubre de 2026. La producción actual corre en **Coolify**. No usar este documento como procedimiento de despliegue actual.

Decisión: Catalog Manager corre en **Railway** (frontend Next.js y backend FastAPI). **BigQuery, Firebase Auth y el FTPS no cambian.** Cloud Run y Cloud Build dejan de ser necesarios para ejecutar la aplicación.
Estado: **DESPLEGADO en producción** (verificado en solo lectura contra Railway: ambos servicios `SUCCESS` sobre `main`). Este documento describe la **arquitectura, las variables y los riesgos**; el procedimiento operativo de cada release (push, aprobación, `SUCCESS`, smoke, rollback) está en `docs/runbook-despliegue.md`. Reemplaza el plan de Cloud Run (`docs/cloud-run-seguridad.md`, `docs/catalog-manager-build-iam.md`), que es **LEGADO** y nunca se usó.

Identificadores: proyecto `Catalog Manager` `83f28643-e9c5-4819-9380-9daf4d23d272` · environment `production` `07c020d1-14d9-44af-8b7b-a71d6d159eee` · backend `catalog-manager-api-prod` `d2abbebe-44ee-411f-833d-ea85f4d544f9` · frontend `catalog-manager-web-prod` `861964f9-3512-4c10-bcff-41b145650f84`. Ambos servicios despliegan desde `GrupoGranauto/catalog-manager`, rama `main`, con raíz `/backend` y `/frontend`.

> Las secciones "Puerta antes de desplegar", "QA en Railway", "Rollback" y "Pendientes" fueron escritas **antes** del primer despliegue y se conservan como registro de esa puesta en marcha. Para operar hoy, usar el runbook.

## Arquitectura

```text
navegador ──► Railway: catalog-manager-web-prod  (Next.js, público)
    │  Authorization: Bearer <ID token de Firebase>
    └──────► Railway: catalog-manager-api-prod   (FastAPI, dominio público; protegido por JWT + A-02 + A-17)
                 ├─► BigQuery (Google Cloud, proyecto de jobs base-maestra-gn)   ← cuenta de servicio compartida aprobada + llave en variable secreta
                 ├─► FTPS (hosting, svgs422…, TLS verificado A-35)               ← FTP_USER / FTP_PASSWORD en variables de Railway
                 └─► Firebase Auth: verificación del ID token (certificados públicos de Google; sin credenciales)
```

- Dominio público del backend: el navegador lo consume directamente. **Una URL pública no es una API sin autenticación**: toda ruta salvo `/health` y `/` exige el JWT de Firebase.
- **No** se usan: Artifact Registry `catalog-manager-prod`, `catalog-manager-build`, el bucket de fuente, `scripts/deploy_cloud_run.py`, `credenciales-json`, la cuenta de Cloud Run ni la de Compute por defecto. Siguen existiendo (no se borran todavía).
- Un solo réplica por servicio (`numReplicas: 1`): los contadores de A-15 y la caché de A-17 son por proceso.

## BigQuery: autenticación

Fuera de Google Cloud no hay identidad de plataforma, así que el backend recibe **la llave de una cuenta de servicio que ya existe y ya usa otro proyecto de Railway** como variable secreta. Decisión aprobada: se reutiliza esa identidad en lugar de crear una exclusiva (`catalog-manager-railway` queda sin uso y sin tocar, y el código la rechaza).

- Cuenta aprobada (lista cerrada en `app/services/gcp_credentials.py`, `ALLOWED_SERVICE_ACCOUNTS`): `autoinsights@base-maestra-gn.iam.gserviceaccount.com`, proyecto propietario `base-maestra-gn`. Cualquier otra cuenta, aunque el JSON sea válido, se rechaza. Cambiar de cuenta exige cambiar el código.
- Variable: `GOOGLE_SERVICE_ACCOUNT_JSON` (el JSON completo; único nombre, sin alias). Se carga **solo en `catalog-manager-api-prod`**, nunca en el frontend. Se parsea **en memoria** con `service_account.Credentials.from_service_account_info`; no se escribe a disco, no entra en la imagen, ni en `.env`, ni en logs, auditoría, respuestas HTTP ni en el frontend (pruebas).
- Cliente: `bigquery.Client(project="base-maestra-gn", credentials=…)`. El proyecto de jobs sigue siendo `GOOGLE_CLOUD_PROJECT` (`base-maestra-gn`) y es independiente del `project_id` de la llave, que se valida contra el proyecto propietario de la cuenta. No cambia ninguna consulta, dataset, tabla ni la autorización A-17.
- **Falla cerrada**: con `ENVIRONMENT=production`, sin llave, con JSON mal formado, de otro tipo, sin llave privada, de una cuenta fuera de la lista, con `project_id` distinto del esperado o con otro `token_uri`, el **arranque se rechaza** (evento `STARTUP_REJECTED`, A-24). No hay respaldo a ADC ni a otra identidad. En desarrollo sin llave se sigue usando ADC del desarrollador; la suite de pruebas usa dobles.
- A-31 (revocación de sesiones, hoy apagada) usaría esta misma credencial si se activa (necesita `firebaseauth.users.get`: la cuenta ya tiene `roles/viewer`, que lo incluye, pero el permiso efectivo no está demostrado con su identidad real; ver `docs/revocacion-tokens.md`).

**Riesgo de credencial compartida (aceptado explícitamente):**

| Propiedad | ¿Se cumple? |
|---|---|
| Aislamiento de credencial entre aplicaciones | **No**: la misma llave vive en dos proyectos de Railway |
| Radio de impacto acotado a Catalog Manager | **No**: si se filtra desde cualquiera de las dos apps, ambas quedan comprometidas |
| Revocación independiente | **No**: revocar la llave corta también a la otra aplicación (rotar exige actualizar ambos proyectos a la vez) |
| Atribución por aplicación en logs de GCP | **No**: ambas actúan como la misma cuenta |
| Mínimo privilegio | **No**: la cuenta es EXCESIVA (ver auditoría) |

**Llave en uso (2026-10-23):** Catalog Manager usa una llave propia de `autoinsights`, ID `0f65b243a91a6b34baddeaf2aaed8c8edd3604f1`, creada el 2026-10-23 y cargada en `catalog-manager-api-prod` sin pasar por el chat ni el repositorio. La llave `f23b61c8a64e0d120ae34642c10d476a30d168d2` (2026-10-22) pertenece al otro proyecto y no se tocó. Con la copia de esa llave que se pegó primero, BigQuery respondió `Invalid JWT Signature`, así que se creó una llave nueva en lugar de reutilizarla. La cuenta queda con 2 llaves USER_MANAGED: A-36 las debe esperar. Rotar `0f65b243…` a más tardar el 2027-01-21 (90 días): crear la nueva, actualizar la variable, comprobar y borrar solo esta llave, nunca la del otro proyecto.
Mitigaciones: la llave solo se pega a mano en la variable del servicio backend (quien la pega borra cualquier copia local); rotación periódica coordinada con el otro proyecto (propuesta: cada 90 días); A-36 revisa las llaves de la cuenta cada trimestre; las operaciones de Catalog Manager quedan identificables por su propia auditoría de aplicación (A-24/A-32), no por la cuenta de GCP. Cuando se pueda, migrar a una cuenta exclusiva (`catalog-manager-railway`) con permisos mínimos y retirar la dependencia. Railway recibe además `FTP_USER`/`FTP_PASSWORD`: tratarlo como un proveedor con acceso a esos secretos.

## Variables de Railway

**Backend (`catalog-manager-api-prod`, raíz `backend/`)** — nombres reales de `app/config.py` y módulos:

| Variable | Valor | Notas |
|---|---|---|
| `ENVIRONMENT` | `production` | obligatoria; la imagen ya lo trae por defecto |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | JSON de la llave (**secreta**) | sin ella, el arranque se rechaza |
| `GOOGLE_CLOUD_PROJECT` | `base-maestra-gn` (por defecto) | proyecto de jobs |
| `CATALOG_MANAGER_DATASET` | `catalog_manager` (por defecto) | |
| `FTP_HOST` | `svgs422.serverneubox.com.mx` | host que pasó la validación TLS (A-35); **no** el alias `ftp.bi-grupogranauto.mx` |
| `FTP_PORT` / `FTP_SECURITY` | `21` / `tls` | `plain` se rechaza en producción |
| `FTP_USER` / `FTP_PASSWORD` | **secretas** | ya no vienen de Secret Manager; no se imprimen |
| `ALLOWED_EMAIL_DOMAINS` | `grupogranauto.mx` | |
| `SUPER_ADMIN_EMAILS` | `gduran@grupogranauto.mx` | |
| `CORS_ORIGINS` | URL real del frontend en Railway (sin `*`) | https obligatorio en producción |
| `IMAGE_STORAGE_BACKEND` | `ftps` | GCS no está conectado (A-34) |
| `TOKEN_REVOCATION_CHECK` | `off` | A-31: el valor que activa es `enforce`; activar solo tras demostrar `firebaseauth.users.get` con la identidad real (`docs/revocacion-tokens.md`) |
| `RATE_LIMIT_TRUSTED_PROXY_HOPS` | `1` (**PROVISIONAL**) | producción exige ≥ 1; **validar en Railway** que la IP del cliente llega bien en `X-Forwarded-For` (A-15) antes de abrir a usuarios |
| `PORT` | lo define Railway | la imagen escucha en `0.0.0.0:${PORT}` |

**Frontend (`catalog-manager-web-prod`, raíz `frontend/`)** — se incrustan al compilar (el Dockerfile los recibe como `ARG`):

| Variable | Valor |
|---|---|
| `NEXT_PUBLIC_APP_ENV` | `production` |
| `NEXT_PUBLIC_API_URL` | URL **real** del backend (`https://<api-real>.up.railway.app`) |
| `NEXT_PUBLIC_FIREBASE_API_KEY`, `…_AUTH_DOMAIN`, `…_PROJECT_ID`, `…_STORAGE_BUCKET`, `…_MESSAGING_SENDER_ID`, `…_APP_ID` | la configuración web de Firebase existente |

Nada de BigQuery, FTP ni llaves en el frontend. **No hardcodear URLs calculadas:** tras crear los servicios en Railway se copian los dominios reales (`https://<web-real>.up.railway.app` y `https://<api-real>.up.railway.app`), y después se ajustan `CORS_ORIGINS` y `NEXT_PUBLIC_API_URL`
(el segundo exige reconstruir el frontend).

## Backend

Se construye con `backend/Dockerfile` (Railway lo autodetecta en `/backend`; builder efectivo `RAILPACK`/por defecto), con healthcheck `GET /health` (60 s), política de reinicio no declarada (default de Railway) y una réplica; la configuración versionada está en `.railway/railway.ts` (ver `docs/runbook-despliegue.md`, "Configuración de build y despliegue (IaC)"). El `Dockerfile` copia solo `requirements.txt` y `app/`, corre sin root y arranca `uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --no-proxy-headers` (un solo proceso). `.dockerignore` excluye `.env`, `.venv` y `tests`.
`GET /health` no depende de BigQuery, FTP, Firebase ni GCS.

## Frontend

Se construye con `frontend/Dockerfile` (autodetectado en `/frontend`; builder efectivo `RAILPACK`/por defecto), con healthcheck `GET /login` (60 s), política de reinicio no declarada (default de Railway) y una réplica. Next.js en modo `standalone`, `PORT` de Railway y `HOSTNAME=0.0.0.0`. La CSP (A-14) toma el origen del backend de `NEXT_PUBLIC_API_URL`.

## Firebase, CORS y sesión

- **Después del primer deploy**: añadir el dominio real del frontend de Railway en Firebase → *Authorized domains* y en las restricciones de *HTTP referrer* de la API key (A-13: `https://<web-real>.up.railway.app/*`). Los proveedores no cambian: Google es el único.
- **CORS**: `CORS_ORIGINS` = origen exacto del frontend. El backend solo permite `Authorization` y `Content-Type`, sin cookies entre dominios.
- **Auth/cookies (revisado)**: el navegador llama al backend con `Authorization: Bearer <ID token>` (`authFetch`, `AuthContext`): sin cambios, funciona entre dominios distintos. La cookie `session` (httpOnly, `SameSite=Lax`, `Secure` en producción, 1 h) la pone el propio frontend (`/api/session`) y solo la usa el
  servidor de Next.js, que llama al backend con el Bearer: es de primer nivel para el dominio del frontend y no cruza al backend. Un 401 cierra la sesión local (A-31). Los tokens no se registran en logs.
- Hay que comprobar el CORS con el origen real antes de probar el login; un origen distinto bloquea todas las llamadas del navegador.

## FTPS

Sin cambios funcionales: `FTP_SECURITY=tls`, validación de certificado y nombre, `AUTH TLS` antes del login y `PROT P` (A-35). El servidor del hosting sigue aceptando `USER` sin TLS (pendiente del Host); Catalog Manager no lo usa. Verificar que Railway puede alcanzar el puerto 21 del hosting
(el hosting restringe por IP en algunos casos: ver `docs/despliegue.md`); si filtra por IP, pedir al Host que permita la salida de Railway o usar un plan con IP estática.

## Auditoría IAM de la cuenta compartida y puerta de despliegue (solo lectura, sin cambios)

Cuenta `autoinsights@base-maestra-gn.iam.gserviceaccount.com`, evaluada el 2026-10-22 con `bdccenter` (sin usar la llave). El acceso llega por rol de proyecto (`roles/bigquery.admin`), sin ACL directa en los datasets (los datasets lo heredan).

| Recurso | Requerido | Real | Estado |
|---|---|---|---|
| jobs en `base-maestra-gn` | `bigquery.jobs.create` | `bigquery.admin` + `bigquery.jobUser` | OK |
| `base-maestra-gn.catalog_manager` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-gn.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-delbravo.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `gasme-bi.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-huerpel.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-mena.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-sado.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |
| `base-maestra-sierra.raw_catalogos` | lectura/escritura | `bigquery.admin` (proyecto) | EXCESSIVE |

Ningún recurso queda en MISSING: la cuenta cubre todo lo necesario, pero con más permisos de los requeridos. Roles adicionales no necesarios en `base-maestra-gn`: `run.admin`, `cloudfunctions.admin`, `dataflow.admin`, `pubsub.admin`, `storage.objectAdmin`, `viewer` (más invoker/creator/viewer asociados); en `base-maestra-mena`/`-sado`/`-sierra`: roles de Storage (`objectAdmin`/`objectCreator`). Sin Owner/Editor, sin Secret Manager, sin IAM admin, sin Cloud Build. La cuenta tiene 1 llave USER_MANAGED. **No se cambió ningún permiso.**

Puerta antes de desplegar (todas necesarias):

- [ ] La llave pegada en `GOOGLE_SERVICE_ACCOUNT_JSON` corresponde exactamente a `autoinsights@base-maestra-gn.iam.gserviceaccount.com` (si no, el arranque se rechaza por diseño).
- [ ] La variable existe solo en `catalog-manager-api-prod` (no en el frontend ni en `.env`/repositorio).
- [ ] Se aceptó el riesgo de credencial compartida (tabla anterior) y el exceso de permisos.
- [ ] El otro proyecto de Railway conoce que la rotación o revocación de la llave lo afecta.
- [ ] `ENVIRONMENT=production`, `CORS_ORIGINS` y `FTP_*` configurados (tabla de variables).
- [ ] `/health` responde y una consulta real a BigQuery (organización `Prueba`) funciona tras el despliegue.

## QA en Railway

- [ ] frontend abre
- [ ] backend `/health` responde
- [ ] Google login
- [ ] usuario registrado entra
- [ ] usuario desconocido no entra
- [ ] VIEWER
- [ ] EDITOR
- [ ] cross-org bloqueado
- [ ] listar registros BigQuery
- [ ] crear registro
- [ ] editar registro
- [ ] borrar registro (A-28)
- [ ] importar
- [ ] exportar
- [ ] subir imagen FTPS
- [ ] auditoría
- [ ] logout
- [ ] 401 handling
- [ ] IP del cliente correcta con `RATE_LIMIT_TRUSTED_PROXY_HOPS` (A-15)

Las pruebas con escritura se hacen sobre una organización de prueba (`Prueba`), nunca sobre datos reales.

## Rollback

**Rollback de un release:** ver `docs/runbook-despliegue.md` (apartado 8; mecanismo de rollback de Railway a un deployment anterior sano, sin `redeploy`/`restart` a ciegas).

**Emergencia de credencial (no es un rollback de código):** si la llave de `GOOGLE_SERVICE_ACCOUNT_JSON` se compromete, retirarla de la variable del backend y revocarla en GCP avisando antes al otro proyecto de Railway que la comparte (rotar exige actualizar ambos proyectos a la vez). Cloud Run **no** es un plan de respaldo vigente: es LEGADO.

## Cleanup de GCP (futuro, separado)

Solo después de que Railway pase el QA completo se evalúa retirar: repositorio `catalog-manager-prod`, cuenta `catalog-manager-build`, bucket `catalog-manager-build-source-573195873234`, y cuentas de Cloud Run no usadas (`catalog-manager-api` con sus permisos). **Nada se borra ahora.**

## Costos de Google Cloud

| Concepto | Estado |
|---|---|
| Cloud Run (cómputo) | no se usa → 0 |
| Cloud Build | no se usa → 0 |
| Artifact Registry | no se usa para Railway (el repositorio vacío cuesta ≈ 0) |
| BigQuery | **sigue facturándose según el uso** (A-25 sigue pendiente) |
| Firebase Auth | sigue en Google/Firebase |

Esto elimina los costos de hosting de Google Cloud, **no** toda la facturación de Google Cloud. Railway se factura aparte.

## Pendientes

La puesta en marcha en Railway ya se realizó. Siguen abiertos, por separado: **A-31** (`TOKEN_REVOCATION_CHECK=off`, `docs/revocacion-tokens.md`), la validación de `RATE_LIMIT_TRUSTED_PROXY_HOPS` (A-15) y los pendientes de A-30 a A-35. **A-05** (cuenta FTPS exclusiva) está **CANCELADA**: no hay autorización para crear otra cuenta en el hosting, así que producción sigue usando las credenciales actuales (`FTP_USER` / `FTP_PASSWORD`).

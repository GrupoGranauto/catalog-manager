# Despliegue completo en Railway (frontend y backend)

Decisión: Catalog Manager corre en **Railway** (frontend Next.js y backend FastAPI). **BigQuery, Firebase Auth y el FTPS no cambian.** Cloud Run y Cloud Build dejan de ser necesarios para ejecutar la aplicación.
Estado: **preparado, NO desplegado** (nada se subió a Railway; no se creó ninguna cuenta ni llave en GCP; sin push). Este documento reemplaza el plan de Cloud Run (`docs/cloud-run-seguridad.md`, `docs/catalog-manager-build-iam.md`), que queda como respaldo sin uso.

## Arquitectura

```text
navegador ──► Railway: catalog-manager-web-prod  (Next.js, público)
    │  Authorization: Bearer <ID token de Firebase>
    └──────► Railway: catalog-manager-api-prod   (FastAPI, dominio público; protegido por JWT + A-02 + A-17)
                 ├─► BigQuery (Google Cloud, proyecto de jobs base-maestra-gn)   ← cuenta de servicio exclusiva + llave en variable secreta
                 ├─► FTPS (hosting, svgs422…, TLS verificado A-35)               ← FTP_USER / FTP_PASSWORD en variables de Railway
                 └─► Firebase Auth: verificación del ID token (certificados públicos de Google; sin credenciales)
```

- Dominio público del backend: el navegador lo consume directamente. **Una URL pública no es una API sin autenticación**: toda ruta salvo `/health` y `/` exige el JWT de Firebase.
- **No** se usan: Artifact Registry `catalog-manager-prod`, `catalog-manager-build`, el bucket de fuente, `scripts/deploy_cloud_run.py`, `credenciales-json`, la cuenta de Cloud Run ni la de Compute por defecto. Siguen existiendo (no se borran todavía).
- Un solo réplica por servicio (`numReplicas: 1`): los contadores de A-15 y la caché de A-17 son por proceso.

## BigQuery: autenticación

Fuera de Google Cloud no hay identidad de plataforma, así que el backend recibe **la llave de una cuenta de servicio exclusiva** como variable secreta:

- Cuenta: `catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com` (**aún no existe**; ver «Handoff del Owner»).
- Variable: `GOOGLE_SERVICE_ACCOUNT_JSON` (el JSON completo). Se parsea **en memoria** con `service_account.Credentials.from_service_account_info`; no se escribe a disco, no entra en la imagen, ni en `.env`, ni en logs, auditoría, respuestas HTTP ni en el frontend (pruebas).
- Cliente: `bigquery.Client(project="base-maestra-gn", credentials=…)`. El proyecto de jobs sigue siendo `base-maestra-gn`; no cambia ninguna consulta, dataset, tabla ni la autorización A-17.
- **Falla cerrada** (`app/services/gcp_credentials.py`): con `ENVIRONMENT=production`, sin llave, con JSON mal formado, con una cuenta distinta de `catalog-manager-railway`, de otro proyecto o con otro `token_uri`, el **arranque se rechaza** (evento `STARTUP_REJECTED`, A-24). No hay respaldo a ADC ni a otra identidad. En desarrollo sin llave se sigue usando ADC del desarrollador; la suite de pruebas usa dobles.
- A-31 (revocación de sesiones, hoy apagada) usará esta misma credencial si se activa.

**Compromiso asumido:** es una llave de larga vida (hasta ahora el proyecto no tenía llaves de runtime). Mitigaciones: cuenta exclusiva con permisos mínimos; la llave solo existe en la variable de Railway (quien la crea la pega allí y borra cualquier copia local); rotación periódica (propuesta: cada 90 días);
la revisión trimestral de IAM (A-36) registra esta llave como esperada (1 USER_MANAGED) y alerta si hay más; ante un incidente en Railway, revocar la llave de inmediato. Railway recibe además `FTP_USER`/`FTP_PASSWORD`: tratarlo como un proveedor con acceso a esos secretos.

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
| `TOKEN_REVOCATION_CHECK` | `off` | A-31: activar solo con `roles/firebaseauth.viewer` para la cuenta de Railway |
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

`backend/railway.json`: `builder: DOCKERFILE`, `healthcheckPath: /health`, un réplica, reinicio `ON_FAILURE`. El `Dockerfile` copia solo `requirements.txt` y `app/`, corre sin root y arranca `uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --no-proxy-headers` (un solo proceso). `.dockerignore` excluye `.env`, `.venv` y `tests`.
`GET /health` no depende de BigQuery, FTP, Firebase ni GCS.

## Frontend

`frontend/railway.json`: `builder: DOCKERFILE`, `healthcheckPath: /login` (página pública), un réplica. Next.js en modo `standalone`, `PORT` de Railway y `HOSTNAME=0.0.0.0`. La CSP (A-14) toma el origen del backend de `NEXT_PUBLIC_API_URL`.

## Firebase, CORS y sesión

- **Después del primer deploy**: añadir el dominio real del frontend de Railway en Firebase → *Authorized domains* y en las restricciones de *HTTP referrer* de la API key (A-13: `https://<web-real>.up.railway.app/*`). Los proveedores no cambian: Google es el único.
- **CORS**: `CORS_ORIGINS` = origen exacto del frontend. El backend solo permite `Authorization` y `Content-Type`, sin cookies entre dominios.
- **Auth/cookies (revisado)**: el navegador llama al backend con `Authorization: Bearer <ID token>` (`authFetch`, `AuthContext`): sin cambios, funciona entre dominios distintos. La cookie `session` (httpOnly, `SameSite=Lax`, `Secure` en producción, 1 h) la pone el propio frontend (`/api/session`) y solo la usa el
  servidor de Next.js, que llama al backend con el Bearer: es de primer nivel para el dominio del frontend y no cruza al backend. Un 401 cierra la sesión local (A-31). Los tokens no se registran en logs.
- Hay que comprobar el CORS con el origen real antes de probar el login; un origen distinto bloquea todas las llamadas del navegador.

## FTPS

Sin cambios funcionales: `FTP_SECURITY=tls`, validación de certificado y nombre, `AUTH TLS` antes del login y `PROT P` (A-35). El servidor del hosting sigue aceptando `USER` sin TLS (pendiente del Host); Catalog Manager no lo usa. Verificar que Railway puede alcanzar el puerto 21 del hosting
(el hosting restringe por IP en algunos casos: ver `docs/despliegue.md`); si filtra por IP, pedir al Host que permita la salida de Railway o usar un plan con IP estática.

## Handoff del Owner: cuenta `catalog-manager-railway` (no ejecutado)

`bdccenter` puede crear cuentas de servicio y llaves pero **no puede conceder IAM**, así que no se creó nada. Permisos actuales de la runtime de Cloud Run (`catalog-manager-api`) sobre BigQuery, que es lo que se replica:

| Recurso | Rol actual | Para la cuenta nueva |
|---|---|---|
| proyecto `base-maestra-gn` | `roles/bigquery.jobUser` | **sí**: ejecutar jobs |
| dataset `base-maestra-gn.catalog_manager` | WRITER | `roles/bigquery.dataEditor` solo en ese dataset |
| datasets `raw_catalogos` de `base-maestra-gn`, `-delbravo`, `gasme-bi`, `-huerpel`, `-mena`, `-sado`, `-sierra` | WRITER | `roles/bigquery.dataEditor` en cada uno |
| Secret Manager (`ftp-*`, condicionado) | `secretAccessor` | **no**: FTP_USER/FTP_PASSWORD van en variables de Railway |

Sin Owner, Editor, Storage, Run, Token Creator ni `credenciales-json`. Pasos (propuestos, sin ejecutar):

```bash
gcloud iam service-accounts create catalog-manager-railway --project base-maestra-gn --display-name "Catalog Manager - Railway"
gcloud projects add-iam-policy-binding base-maestra-gn --member serviceAccount:catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com --role roles/bigquery.jobUser --condition=None
# por cada dataset (catalog_manager y los 7 raw_catalogos):
bq add-iam-policy-binding --member=serviceAccount:catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com --role=roles/bigquery.dataEditor <proyecto>:<dataset>
# la llave se crea una vez y se pega directamente en la variable de Railway; no se guarda en el repositorio ni en el chat
gcloud iam service-accounts keys create /dev/stdout --iam-account catalog-manager-railway@base-maestra-gn.iam.gserviceaccount.com
```

Después, comprobar que la cuenta lee y escribe solo lo necesario (BigQuery job de Catalog Manager). Para A-31 se podrá conceder `roles/firebaseauth.viewer` y activar `TOKEN_REVOCATION_CHECK=enforce`.
Mientras esa cuenta no exista, el backend de producción no arranca por diseño.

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

No hay despliegue previo que restaurar. Si algo falla: detener los servicios en Railway, **revocar la llave** de `catalog-manager-railway` y dejar el acceso solo en desarrollo local (DEV). El plan de Cloud Run sigue preparado como respaldo
(depende de los bindings pendientes de `docs/catalog-manager-build-iam.md`).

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

Crear la cuenta/llave y sus permisos (Owner); crear los servicios y variables en Railway; dominios reales → CORS, `NEXT_PUBLIC_API_URL` y Firebase; validar `RATE_LIMIT_TRUSTED_PROXY_HOPS` y el acceso al FTP desde Railway; QA completo. A-05, A-30 a A-35 siguen como estaban.

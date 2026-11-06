> **LEGACY / HISTÓRICO — NO USAR PARA PRODUCCIÓN ACTUAL.** Este es el runbook original de despliegue en Google Cloud (Cloud Run, Cloud Build, Artifact Registry, Secret Manager).
> **Nunca se usó en producción** (plan Cloud Run). Railway fue posteriormente la plataforma de producción, pero ya no se utiliza y su proyecto fue eliminado. La producción actual corre en **Coolify**. `docs/runbook-despliegue.md` es LEGACY y no debe usarse como procedimiento vigente.
> Se conserva solo como historia y referencia de pasos de GCP (IAM, datasets, migraciones previas). Los comandos `gcloud run` y `--set-secrets` de este documento **no describen el runtime real**.

# Runbook de despliegue en Google Cloud (Cloud Run)

Proyecto: **base-maestra-gn** · Región: **us-central1** (todos los datasets de
BigQuery están en `US`; misma región = menos latencia por consulta).

> Nada de esto se ha ejecutado. Cada paso que crea recursos o cambia permisos se
> hace solo con aprobación. Los comandos son PowerShell (Windows).
>
> **Cuenta de GCP:** todos los comandos `gcloud` de este runbook se ejecutan con
> `bdccenter@grupogranauto.mx` (sesión activa, o `--account=bdccenter@grupogranauto.mx`).
> No usar ADC personales ni otras cuentas como alternativa; si falta un permiso,
> detenerse y reportarlo.

## 0. Recursos y cambios que se harán

| Qué | Dónde | Efecto |
|---|---|---|
| Habilitar APIs: Cloud Run, Cloud Build, Artifact Registry, Secret Manager | `base-maestra-gn` | Sin costo por sí solas |
| Cuenta de servicio `catalog-manager-api` | `base-maestra-gn` | Identidad del backend (sin llaves descargables) |
| Rol `bigquery.jobUser` a esa cuenta | proyecto `base-maestra-gn` | Poder ejecutar consultas |
| Acceso `WRITER` (dataEditor) a esa cuenta | 8 datasets: `base-maestra-gn.catalog_manager`, `base-maestra-gn.raw_catalogos` y `raw_catalogos` de delbravo, huerpel, mena, sado, sierra, y `gasme-bi` | Cambia permisos de esos datasets, **no sus datos** (lo hace `scripts/grant_bigquery_access.py`; primero en simulación) |
| Secretos `ftp-user`, `ftp-password` | Secret Manager | Credenciales FTP fuera del código |
| Servicio `catalog-manager-api` | Cloud Run | Backend público (la API exige token de Firebase) |
| Repositorio `catalog-manager` | Artifact Registry | Imagen del frontend |
| Servicio `catalog-manager-web` | Cloud Run | Frontend |

Costos: Cloud Run cobra por uso (con tráfico bajo suele quedar en el nivel
gratuito); Cloud Build y Artifact Registry, centavos por compilación. Con
`--min-instances 1` el backend evita arranques en frío (cuesta algo más cada mes).

## 1. Sesión y APIs
```powershell
gcloud auth login
gcloud config set project base-maestra-gn
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
```

## 2. Cuenta de servicio y permisos
```powershell
gcloud iam service-accounts create catalog-manager-api --display-name "Catalog Manager API"
gcloud projects add-iam-policy-binding base-maestra-gn --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/bigquery.jobUser

# Simulación (no cambia nada) y luego aplicar:
backend\.venv\Scripts\python scripts\grant_bigquery_access.py --service-account catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com
backend\.venv\Scripts\python scripts\grant_bigquery_access.py --service-account catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com --apply
```
Si el script reporta `ERROR` en algún proyecto, quien sea propietario de ese
proyecto debe ejecutarlo o dar el acceso a mano.

Con `--apply` el script guarda antes una copia de los accesos originales de cada
dataset en `scripts/backups/` (no se sube a git) y escribe con el etag leído, de
modo que no pisa cambios hechos en paralelo. Para deshacerlo: el mismo comando con
`--revoke --apply` (simulación probada: 8 datasets).

## 3. Secretos del FTP
```powershell
"USUARIO_FTP" | gcloud secrets create ftp-user --data-file=-
"CONTRASENA_FTP" | gcloud secrets create ftp-password --data-file=-
gcloud secrets add-iam-policy-binding ftp-user --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/secretmanager.secretAccessor
gcloud secrets add-iam-policy-binding ftp-password --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/secretmanager.secretAccessor
```
(Sustituye los valores; no los pegues en el repositorio ni en el chat.)

## 4. Backend
> **A-26 (reemplaza este paso):** el despliegue de producción ya no usa `--source` ni `--allow-unauthenticated`. Se hace con `python scripts/deploy_cloud_run.py` (dry-run por defecto): servicio `catalog-manager-api-prod`, runtime SA `catalog-manager-api` (nunca la cuenta de Compute por defecto), imagen **por digest** de Artifact Registry, `--max-instances` explícito, secretos con versión fija y revisión sin tráfico hasta hacer QA. Faltan: imagen por digest, WIF/deploy SA, URL de producción y la decisión del invoker público. Detalle, rollback y residuales (A-15 por instancia, A-17 TTL 60 s) en `docs/cloud-run-seguridad.md`. Los comandos de abajo quedan solo como referencia histórica.
```powershell
gcloud run deploy catalog-manager-api --source backend --region us-central1 `
  --service-account catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com `
  --allow-unauthenticated --memory 512Mi --max-instances 3 `
  --set-env-vars "^|^ENVIRONMENT=production|GOOGLE_CLOUD_PROJECT=base-maestra-gn|CATALOG_MANAGER_DATASET=catalog_manager|FTP_HOST=svgs422.serverneubox.com.mx|FTP_PORT=21|FTP_SECURITY=tls|SUPER_ADMIN_EMAILS=gduran@grupogranauto.mx|ALLOWED_EMAIL_DOMAINS=grupogranauto.mx|CORS_ORIGINS=https://pendiente.invalid" `
  --set-secrets "FTP_USER=ftp-user:<VERSION>,FTP_PASSWORD=ftp-password:<VERSION>"
```
El prefijo `^|^` cambia el separador de variables de `,` a `|` (no `@`: los correos de `SUPER_ADMIN_EMAILS` lo llevan y se partirian), porque
`ALLOWED_EMAIL_DOMAINS` (y `SUPER_ADMIN_EMAILS`, `CORS_ORIGINS`) pueden llevar
varios valores separados por coma; con `,` como separador gcloud los partiría.

**`ALLOWED_EMAIL_DOMAINS`** (no es secreto) lista los dominios de **correo** que
pueden entrar, separados por coma, sin `@` ni `*`. Ejemplo con varios:
`ALLOWED_EMAIL_DOMAINS=grupogranauto.mx,huerpel.com,mena.com.mx`. Con
`ENVIRONMENT=production` el servicio **no arranca** si queda vacío o si algún
valor no es un dominio válido. Un `SUPER_ADMIN_EMAILS` solo entra si su dominio
también está en esta lista. Para agregar un dominio sin recompilar:
```powershell
gcloud run services update catalog-manager-api --region us-central1 --update-env-vars "^|^ALLOWED_EMAIL_DOMAINS=grupogranauto.mx,huerpel.com"
```
(Es la lista completa, no un añadido. Y es distinto de los "Dominios autorizados"
de Firebase, que son dominios **web** del frontend; ver `docs/firebase-auth.md`.)
`--allow-unauthenticated` solo abre la puerta de red: toda ruta (salvo `/health`
y `/`) exige el token de Firebase.
Anota la URL que imprime (`https://catalog-manager-api-…run.app`).

### Límite de frecuencia (A-15) — revisar antes de abrir a usuarios
1. Revisar los límites por defecto (`docs/rate-limiting.md`). Si se ajustan, se definen como variables
   `RATE_LIMIT_<CATEGORIA>_REQUESTS` / `_WINDOW_SECONDS` del servicio. Con `ENVIRONMENT=production`,
   `RATE_LIMIT_ENABLED=false` y cualquier valor inválido **impiden arrancar**.
2. Definir `RATE_LIMIT_TRUSTED_PROXY_HOPS` con los saltos de proxy reales (Cloud Run directo suele ser `1`) y
   **verificarlo**: enviar una petición con un `X-Forwarded-For` falso a la izquierda y comprobar que no cambia la
   IP contada. Con `0` en producción el backend avisa al arrancar (todos compartirían la IP del proxy).
3. Probar el 429 contra el servicio desplegado (p. ej. 61 tokens inválidos seguidos: del 61.º en adelante `429` con
   `Retry-After`).
4. El límite es **por instancia**: con `--max-instances 3` el efecto máximo por usuario es 3×. Revisar
   `max-instances` y `concurrency` cuando se implemente A-26.

## 5. Frontend
> **ANTES DE PUBLICAR EL FRONTEND EN PRODUCCIÓN (A-13):** la API key web de Firebase está restringida
> a `localhost:3000` y al `authDomain`; con la URL nueva el login falla si no se agrega.
> 1. Conocer la URL productiva real del frontend (aún no existe; no inventarla).
> 2. Agregarla a Firebase **Authorized domains** (si corresponde).
> 3. Agregarla a los **HTTP referrers** de la API key conservando los existentes
>    (comando y detalle en `docs/firebase-api-key.md`).
> 4. Reconstruir el frontend con `NEXT_PUBLIC_API_URL` del backend real: la CSP (A-14) toma de ahí su
>    `connect-src` (`docs/headers-seguridad.md`).
> 5. Desplegar.
> 6. Probar el login con Google, revisar la consola del navegador (sin violaciones de CSP) y las
>    cabeceras con `curl -I`; verificar HSTS sobre HTTPS.

Los valores `NEXT_PUBLIC_*` salen de `frontend/.env.local`.
```powershell
gcloud artifacts repositories create catalog-manager --repository-format docker --location us-central1

$img = "us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager/web:latest"
gcloud builds submit frontend --config frontend/cloudbuild.yaml --substitutions "_IMAGE=$img,_APP_ENV=production,_API_URL=URL_DEL_BACKEND,_FIREBASE_API_KEY=...,_FIREBASE_AUTH_DOMAIN=...,_FIREBASE_PROJECT_ID=...,_FIREBASE_STORAGE_BUCKET=...,_FIREBASE_MESSAGING_SENDER_ID=...,_FIREBASE_APP_ID=..."

gcloud run deploy catalog-manager-web --image $img --region us-central1 --allow-unauthenticated --memory 512Mi --max-instances 3
```
Anota la URL del frontend.

## 6. Conectar frontend y backend
```powershell
gcloud run services update catalog-manager-api --region us-central1 --update-env-vars "CORS_ORIGINS=URL_DEL_FRONTEND"
```
Y en la consola de Firebase (Authentication → Configuración → Dominios
autorizados) agrega el dominio **web** del frontend (nunca dominios de correo).
Revisión completa de Firebase Auth en `docs/firebase-auth.md`. Si luego se usa un dominio propio,
hay que **recompilar el frontend** (la URL del backend se incrusta al compilar) y
repetir este paso.

## 7. Prueba de humo
1. Abrir la URL del frontend → login con Google.
2. Con una cuenta SUPER_ADMIN: ver organizaciones, abrir un catálogo, ver una foto.
3. Con una cuenta ADMIN/EDITOR/VIEWER de una sola organización: solo ve la suya.
4. `GET <backend>/docs` debe dar 404 (producción).
5. Revisar los logs en Cloud Run por errores.

## Investigar una operación (A-16)
Con el `X-Request-ID` de la respuesta: buscarlo en los logs del servicio y en
`catalog_manager.auditoria` (`WHERE request_id = '…'`; consulta completa en `docs/auditoria.md`). Antes del
primer despliegue, comprobar que `scripts/migrate_audit_schema.py` no tiene nada pendiente (columnas nuevas de la
tabla de auditoría).

## Eliminación de registros e imágenes (A-28)
Detalle en `docs/eliminacion-registros-imagenes.md`. Borrar un registro elimina primero la fila en BigQuery y solo después MUEVE la imagen a `_papelera` (nunca la borra). El estado de la limpieza vive en `catalog_manager.imagenes_pendientes`; si el FTPS falla, la imagen queda en su sitio y un SUPER_ADMIN puede reintentar con `POST /admin/image-cleanup/retry`. **Pre-deploy**: aplicar `scripts/migrate_image_cleanup_table.py` y `scripts/migrate_catalog_delete_state.py` (dry-run → revisión → `--apply --environment production`) y solo entonces desplegar la versión que las usa. No hay purga de la papelera.

## Eliminación definitiva de catálogos (A-28)
Detalle en `docs/eliminacion-catalogos.md`. Antes del primer despliegue aplicar la columna de estado: `python scripts/migrate_catalog_delete_state.py` (dry-run) y luego `--apply --environment production`. Aprobar (solo SUPER_ADMIN) elimina en orden seguro: valida propiedad (A-06) → marca `DELETING` → borra la tabla → `TABLE_DELETED` → campos → fila principal AL FINAL. Si falla a la mitad, reintentar la aprobación (continúa donde quedó). Una tabla ausente sin constancia da 409; solo se continúa confirmando `acknowledge_missing_table: true`. No borra imágenes del FTPS ni respaldos.

## Versiones fijas de secretos (A-27)
Detalle en `docs/secretos-versiones.md`. Producción nunca usa el alias `latest`: cada revisión referencia `ftp-user:<n>` y `ftp-password:<m>` (números fijos, existentes y ENABLED; pueden ser distintos). Procedimiento: `gcloud secrets versions list <secreto>` → elegir una ENABLED (`gcloud secrets versions describe <n> --secret=<secreto>`) → dry-run de `scripts/deploy_cloud_run.py` con `--ftp-user-secret-version` y `--ftp-password-secret-version` (muestra `exists/enabled/payload accessed: no`) → desplegar → QA → mover tráfico. Rollback: volver a la revisión anterior (conserva sus versiones). Deshabilitar versiones antiguas solo tras la ventana de rollback y revisar consumidores. Nunca leer el valor del secreto para validar.

## Presupuesto y alertas de costos (A-25)
Detalle en `docs/presupuesto-costos.md`. El presupuesto (50 % / 90 % / 100 %) **no está aplicado**: falta permiso de Billing sobre la cuenta de facturación, habilitar Cloud Billing Budget API, el monto mensual y el canal de notificación aprobados. Mide el gasto TOTAL del proyecto compartido `base-maestra-gn`. Para revisar: `python scripts/configure_budget_alerts.py` (dry-run). Aplicar solo con permiso, monto y canal aprobados: `--monthly-amount <N> --notification-channel <ID> --environment production --apply`.

## Monitoreo y alertas (A-24)
Detalle en `docs/monitoreo-alertas.md`. Los eventos alertables salen como JSON por el logger `app.ops` (campos fijos, sin datos sensibles, con `request_id`). Antes de abrir a usuarios: aprobar un canal de notificación y, con el servicio de Cloud Run ya creado (A-26), ejecutar `python scripts/configure_monitoring_alerts.py --service-name <servicio>` (dry-run) y luego con `--notification-channel <ID> --environment production --apply`. Requiere sesión válida de `bdccenter`. Los umbrales son provisionales hasta tener tráfico real.

## CI/CD (A-22)
Detalle en `docs/ci-cd.md`. El CI (`.github/workflows/ci.yml`) corre en cada PR y en cada push a `main` sin secretos ni recursos de producción; el despliegue (`deploy.yml`) está **bloqueado** hasta tener WIF, cuenta de despliegue, proyecto DEV (A-21) y Cloud Run (A-26).
- Reproducir el CI en local: `cd backend` y `python -m unittest discover -s tests`; en `frontend`: `npm ci`, `npm test`, `npm run lint`, `npm run build`, `npx tsc --noEmit`; en la raíz: `python scripts/ci_secret_scan.py` y `python scripts/check_workflows.py`.
- Un fallo de CI se corrige en el código; nunca se oculta con `continue-on-error` ni `|| true`. Un secreto hallado se retira del repositorio y, si era real, se rota.
- Despliegue: hoy no existe. Cuando exista irá solo desde `main`, tras el CI del mismo commit, por OIDC/WIF (sin llaves JSON). Si falla, el rollback es volver a la revisión anterior de Cloud Run o a la imagen del SHA anterior (por digest). Las migraciones no forman parte del despliegue.

## Entornos DEV / PROD (A-21)
Detalle en `docs/entornos-dev-prod.md`. `ENVIRONMENT` es `development` | `test` | `production` (desconocido = no arranca; ausente = development).
- Arrancar DEV: `backend/.env` desde `.env.example` (`catalog_manager_dev`, `FTP_HOST=localhost`) y `frontend/.env.local` con `NEXT_PUBLIC_APP_ENV=development`. Comprobar en el log `Catalog Manager starting environment=development …`.
- Arrancar PROD (Cloud Run): `ENVIRONMENT=production`, `catalog_manager`, FTP real y secretos de Secret Manager, `CORS_ORIGINS` https. Usar `https://pendiente.invalid` hasta conocer la URL del frontend (paso 6): `localhost` o `http` impiden arrancar.
- Validar el entorno: la primera línea del log al iniciar. DEV con recursos de PROD (o PROD con recursos DEV) aborta con `Configuracion de entorno no valida`.
- Migraciones y scripts administrativos (auditoría, etiquetas, permisos, backups) operan sobre PRODUCCIÓN: escribir exige `--environment production` (sin él, solo dry-run). No tienen modo DEV.

## Respaldo y recuperación de datos (A-20)
Detalle, inventario y límites en `docs/backups-recuperacion.md`. Siempre con `bdccenter@grupogranauto.mx`.
- Respaldo manual: `backend\.venv\Scripts\python scripts\backup_catalog_manager.py backup` (plan) y luego
  `… backup --apply --environment production`. Es idempotente: no sobrescribe snapshots existentes. Antes del primer despliegue y antes de
  operaciones destructivas, ejecutar un `--apply`.
- Validar: `… list`; los snapshots llevan vencimiento (diario 30 días, semanal 12 semanas, mensual 12 meses).
- Restaurar a tabla temporal: `… restore --snapshot <nombre> --target restore_<algo> --apply --environment production`, luego
  `… verify --snapshot <nombre> --target restore_<algo>` y, al terminar, `… drop-restore --target restore_<algo> --apply --environment production`.
- Restore productivo: decisión humana, con un snapshot `manual` previo de la tabla actual; nunca con este script.
- Las imágenes del FTPS **no** tienen respaldo verificable todavía (depende de A-05 / hosting).


- FTPS: ya implementado (FTP_SECURITY=tls, valida el certificado; FTP_HOST debe ser svgs422.serverneubox.com.mx). FTP_SECURITY=plain vuelve al FTP sin cifrar si hiciera falta.
- ¿El servidor FTP restringe por IP? Si sí, hace falta IP de salida fija
  (conector VPC + Cloud NAT) o permitir el rango de Cloud Run.
- Dominio definitivo de la app.

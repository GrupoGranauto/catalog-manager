# Cloud Run seguro para Catalog Manager (A-26)

> **LEGADO / NOTA DE DESPLIEGUE:** Este documento describe el plan de **Cloud Run**, que **nunca se ejecutó** (A-26 marcada LEGADO). Al 2026-10-29 la documentación daba por producción a **Railway** (`docs/runbook-despliegue.md`, marcado LEGADO, y `docs/despliegue-railway-completo.md`); la producción actual observada corre en **Coolify** y su flujo exacto de despliegue es **NOT VERIFIED**. No usar sus comandos `gcloud run` para producción. Las expresiones en presente («hoy», «todavía», «pendiente», «no hay») y el inventario de este documento se refieren al 2026-10-22; el repositorio de imágenes `catalog-manager-prod`, que `docs/catalog-manager-build-iam.md` da por existente más tarde ese mismo día, no figura en ese inventario, y su estado actual es **NOT VERIFIED**.

Objetivo: que el backend, cuando se despliegue, tenga una configuración explícita y mínima: identidad de runtime,
entorno, ingress, imagen inmutable, límites de instancias y secretos. Estado: **PARCIAL — Catalog Manager NO DESPLEGADO**.
Quedan listos la política, el script `scripts/deploy_cloud_run.py` (dry-run por defecto) y las pruebas; falta una imagen
por digest, WIF/deploy SA, la URL de producción y la validación en un Cloud Run real.

## Inventario (2026-10-22, solo lectura, `bdccenter`)

| Servicio | Región | Runtime SA | Público | Max instances | Catalog Manager |
|---|---|---|---|---|---|
| auto-version | us-central1 | Compute por defecto | sí | 100 | no |
| backend-inventario-gemini | us-central1 | Compute por defecto | sí | 100 | no |
| cloudtalk-allcalls | us-central1 | Compute por defecto | sí | 100 | no |
| cloudtalk-tags | us-central1 | Compute por defecto | no | 100 | no |
| inventario-api | us-central1 | Compute por defecto | sí | 100 | no |
| kommo-webhook | us-central1 | Compute por defecto | sí | 100 | no |
| my-flask-app | us-central1 | Compute por defecto | sí | 100 | no |
| rcn-historico | us-central1 | Compute por defecto | no | 100 | no |

Los 8 servicios son de **otros sistemas**: no se tocaron (sus riesgos —cuenta de Compute por defecto, 100 instancias,
invocación pública— siguen documentados en A-12). **Cloud Run de Catalog Manager: NO DESPLEGADO** (no existe ningún servicio
`catalog-manager*`). Artifact Registry: solo `cloud-run-source-deploy` y `gcf-artifacts` de otros sistemas; **no hay repositorio
ni imagen de Catalog Manager, ni digest**: bloqueo para un despliegue real.

## Identidades

| Rol | Identidad |
|---|---|
| **Runtime SA** | `catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com` (existe, **0 llaves USER_MANAGED**; a nivel proyecto solo `bigquery.jobUser` y `secretmanager.secretAccessor`; permisos sin modificar) |
| Default Compute Service Account / App Engine | **prohibidas** para Catalog Manager (el script las rechaza y la runtime SA no es un parámetro) |
| Identidad de despliegue hoy | `bdccenter`, manual. Verificado: puede actuar como la runtime SA (`iam.serviceAccounts.actAs`) y crear/actualizar servicios; **no** puede modificar IAM de Cloud Run (`run.services.setIamPolicy`) |
| Identidad de despliegue futura | una SA de despliegue distinta de la runtime, vía **GitHub OIDC → Workload Identity Federation** (A-22); nunca una llave JSON ni la runtime SA |

Si Cloud Run necesitara un permiso que falta, se **reporta**: no se agregan `editor`, `owner`, `run.admin` ni acceso a todos
los secretos. A-12 sigue PARCIAL.

## Configuración definida

| Parámetro | Valor | Estado |
|---|---|---|
| Proyecto | `base-maestra-gn` (fijo; no hay `--project`) | definitivo |
| Servicio | `catalog-manager-api-prod` (el nombre ya aceptado por A-24). `catalog-manager-api-dev` está **bloqueado** | convención definitiva |
| Región | **parámetro obligatorio** (`--region`), no se asume. Los 8 servicios existentes y el runbook usan `us-central1` y los datasets están en `US`: es la opción coherente, pendiente de aprobación | pendiente de aprobar |
| Imagen | `…-docker.pkg.dev/base-maestra-gn/<repo>/<imagen>@sha256:<digest>`; se rechazan `:latest`, tags y `--source` | obligatorio |
| `ENVIRONMENT` | `production`, explícito (nunca el default); A-21 aborta el arranque si hay recursos DEV | obligatorio |
| Ingress | `all` | definitivo (ver abajo) |
| Invocación | `--no-allow-unauthenticated` en el deploy; el invoker público (`allUsers`) es un paso explícito con `--allow-public-invoker` | decisión pendiente |
| Max instances | **explícito, 1–10**; propuesta provisional **3** | PROVISIONAL |
| Min instances | 0 (escala a cero; el costo importa más que la latencia de arranque en frío) | provisional |
| Concurrencia | 10 (1–40) | PROVISIONAL |
| Timeout | 300 s (30–600) | PROVISIONAL |
| CPU / memoria | 1 vCPU / 1 GiB | PROVISIONAL |
| Startup probe | HTTP `GET /health` en el puerto 8080 cada 5 s, 6 fallos | provisional |
| Variables | `ENVIRONMENT`, `GOOGLE_CLOUD_PROJECT`, `CATALOG_MANAGER_DATASET=catalog_manager`, `FTP_HOST`, `FTP_PORT`, `FTP_SECURITY=tls`, `CORS_ORIGINS` (https), `ALLOWED_EMAIL_DOMAINS`, `SUPER_ADMIN_EMAILS`, `RATE_LIMIT_TRUSTED_PROXY_HOPS` | sin secretos |
| Secretos | solo `ftp-user` y `ftp-password` por Secret Manager, **versión fija** (A-27); nunca `credenciales-json` ni texto plano | pendiente A-27 |

**Por qué estos valores** (todos PROVISIONALES: no hay tráfico real ni mediciones). *Max 3*: limita el costo y la superficie
(A-25) y el efecto de A-15 (abajo); con concurrencia 10 son ≤ 30 peticiones simultáneas. *Concurrencia 10 y 1 GiB*: las
importaciones aceptan hasta 10 MB y se parsean en memoria (openpyxl), las imágenes hasta 5 MB y Pillow decodifica detrás de
un semáforo (A-07); una concurrencia alta multiplicaría ese pico. *Timeout 300 s*: el valor por defecto de Cloud Run; las
importaciones por lotes son el caso largo y no hay medición que justifique más. Recalibrar con tráfico real.

### Ingress e invocación pública

El navegador llama **directamente** al backend (`NEXT_PUBLIC_API_URL`, CORS, CSP `connect-src`), así que el servicio debe ser
alcanzable desde Internet: ingress `all` y, para que el navegador llegue, invocación pública (`allUsers → roles/run.invoker`,
solo en **este** servicio). **Invocación pública de Cloud Run ≠ rutas privadas públicas**: la API sigue exigiendo el JWT de
Google en todas las rutas salvo `GET /` y `GET /health` (A-02, A-17, A-18). `bdccenter` hoy no puede aplicar ese IAM
(`run.services.setIamPolicy`), así que sin una decisión y un permiso del Owner el servicio quedaría privado. No se cambió
ningún IAM.

## Artefacto (construir una vez, desplegar el mismo digest)

```text
CI (A-22) → build → Artifact Registry → digest sha256 → MISMO digest → Cloud Run
```

Nunca `gcloud run deploy --source` en producción (reconstruiría un artefacto distinto del probado) ni `:latest` ni un tag
mutable: el digest es la identidad del artefacto. Requiere un repositorio en Artifact Registry y que A-22 publique la imagen
(al 2026-10-22 el CI construía la imagen pero no la publicaba en un registro).

## Proxy y límite de frecuencia (A-15)

`backend/Dockerfile` escucha en `0.0.0.0:$PORT`, un solo proceso (los contadores de A-15 son por proceso) y arranca uvicorn con
`--no-proxy-headers`: la IP del cliente la decide A-15, no uvicorn. Con `RATE_LIMIT_TRUSTED_PROXY_HOPS=N` A-15 toma el N-ésimo
valor **contando desde la derecha** de `X-Forwarded-For`: lo que el cliente escriba queda a la izquierda y no se usa; con 0
la cabecera se ignora. Cloud Run (frontal de Google) agrega al final la IP que le llegó, por lo que con acceso directo a
`*.run.app` el valor esperado es **1** (con un balanceador HTTPS delante serían 2). **PROVISIONAL**: esa cadena se probó con
cabeceras simuladas (spoof con 1, 2 o más valores previos; basura; ausente), pero **no contra un Cloud Run real**: validación
pendiente tras el primer despliegue (enviar un `X-Forwarded-For` falso y comprobar que no cambia la IP contada). No se debilitó
A-15 ni se cambió a `--proxy-headers`.

### Residuales multi-instancia

- **A-15**: el límite es **en memoria y por instancia**; con N instancias el límite efectivo por usuario puede llegar a N×. No es
  un límite global. No se introduce Redis ni Cloud Armor en A-26 (residual aceptado; `max-instances` lo acota).
- **A-17**: la caché de roles tiene un TTL de hasta **60 s** por instancia: tras revocar un rol, otra instancia puede aceptar el
  token hasta 60 s. No hay revocación instantánea global.
- Cold start / escala a cero: las cachés (certificados de Firebase, metadatos, límites) se reconstruyen sin problema; nada
  depende de memoria entre instancias.
- El sistema de archivos de Cloud Run es efímero: el backend no escribe archivos locales (una prueba lo verifica) y los temporales
  son en memoria.

## Salud y logs

`GET /health` es público, barato y **no** consulta BigQuery ni FTP (una caída de un proveedor no provoca reinicios en cadena;
una prueba lo verifica). Los logs salen por stdout/stderr hacia Cloud Logging sin agentes; los eventos operativos de A-24
(`app.ops`) se emiten como JSON. El nombre del servicio es compatible con `scripts/configure_monitoring_alerts.py`.

## Procedimiento (cuando existan imagen, WIF y permisos)

1. Dry-run: `python scripts/deploy_cloud_run.py --region <R> [--image …@sha256:…]` (valida y muestra el plan sin secretos).
2. Con todo definido: `… --region <R> --image <digest> --max-instances <N> --cors-origins https://<frontend> --allowed-email-domains <d>
   --super-admin-emails <e> --ftp-user-secret-version <V> --ftp-password-secret-version <V> --environment production --apply`.
   `--apply` verifica `actAs`, que la runtime SA no tenga llaves, que la imagen exista por digest, y que un servicio existente use la
   misma SA. Si el servicio ya existe crea la revisión **sin tráfico**.
3. Verificar con `gcloud run services describe` (SA, digest, `ENVIRONMENT`, ingress, max/min, concurrencia, timeout, recursos,
   secretos) y hacer el QA contra la URL de la revisión.
4. Mover el tráfico: `gcloud run services update-traffic catalog-manager-api-prod --to-latest`.
5. **Rollback**: `gcloud run services update-traffic catalog-manager-api-prod --to-revisions=<revisión-anterior>=100`, o redesplegar el
   digest anterior. No probado (no hubo despliegue).

### QA runtime (NO PROBADO: no hay despliegue)

`/health` y `/`; ruta protegida sin token → 401; ruta con token válido; permisos VIEWER/EDITOR/ADMIN (A-17); CORS de
producción; cabeceras de A-14; `/docs`, `/redoc` y `/openapi.json` ausentes; límite de frecuencia y spoof de `X-Forwarded-For`
(A-15); `X-Request-ID`; auditoría (A-16). Sin crear ni borrar catálogos productivos: solo lecturas o un catálogo de prueba explícito.

## Dependencias

| Dependencia | Efecto |
|---|---|
| Imagen por digest en Artifact Registry | sin ella no hay despliegue (hoy no existe) |
| A-22 | WIF + SA de despliegue + publicación del digest (al 2026-10-22 el CI no publicaba la imagen en un registro); un despliegue manual no corrige A-22 |
| URL de producción | CORS, referrer de la API key de Firebase (A-13, sin comodines ni `*.run.app`), uptime de A-24 |
| A-21 | sin proyecto DEV, el despliegue `development` está bloqueado |
| A-24 | las alertas necesitan el servicio real y un canal aprobado |
| A-25 | `max-instances` limita el sobrecosto pero no sustituye al presupuesto |
| A-27 | versiones fijas de los secretos; el script exige versiones y rechaza `latest` |
| A-12 | invoker público y cualquier permiso faltante |

Para marcar **CORREGIDO** faltará: servicio desplegado con la runtime SA, digest inmutable, `ENVIRONMENT=production`, invoker
definido, límites aplicados, secretos por Secret Manager, proxy/IP y cabeceras probados en Cloud Run real, rollback posible y la
configuración inspeccionada después del despliegue.

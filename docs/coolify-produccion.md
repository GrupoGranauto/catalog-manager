# Producción en Coolify

> **Estado verificado por metadata de Coolify — 2026-11-06.**
>
> Catalog Manager corre actualmente en **Coolify 4.6.0**. Railway ya no se utiliza y su proyecto fue eliminado; sus documentos se conservan únicamente como historial LEGACY.
>
> Esta página documenta únicamente hechos observados mediante el MCP de Coolify. No se leyeron valores de secretos y no se realizaron escrituras, deploys, reinicios ni cambios de configuración.

## Proyecto

- Proyecto: `Catalog Manager`
- Project UUID: `aljz9ci58ueb7cren7da2jr7`
- Entorno: `production`
- Environment UUID: `s8js4hgxtlcjy9jhgq5hi6xy`
- Repositorio configurado: `GrupoGranauto/catalog-manager`
- Rama configurada: `main`

## Servicios oficiales

### API

- Nombre: `catalog-manager-api`
- UUID: `wn0vu66tfnhiacptzviurrva`
- Base directory: `/backend`
- Build pack: `dockerfile`
- Puerto configurado: `8080`
- Dominio: `https://catalogo-api.apps.autoinsights.mx`
- Réplicas configuradas: `swarm_replicas=1`

### WEB

- Nombre: `catalog-manager-web`
- UUID: `t74zmeoiobf113zopcykjfio`
- Base directory: `/frontend`
- Build pack: `dockerfile`
- Dominio: `https://catalogo.apps.autoinsights.mx`
- Réplicas configuradas: `swarm_replicas=1`

`swarm_replicas=1` describe la configuración observada. El número real de contenedores activos no fue expuesto por el MCP y permanece **NOT VERIFIED**.

## Versión desplegada observada

Al momento de la inspección, tanto API como WEB mostraban:

`cf97fc100eb4fedfa4a0723fe29e839289b0747a`

Mensaje asociado observado:

`feat: add guarded four-eyes deletion approval`

Este SHA es el despliegue observado en Coolify. No demuestra cuál sea actualmente el HEAD remoto de GitHub.

## Build e imágenes

Los dos servicios oficiales se construyen por separado mediante Dockerfile:

- API: `/backend`
- WEB: `/frontend`

Coolify construye imágenes locales para ambos servicios.

No se observó un registry Docker externo configurado (`docker_registry_image_name` nulo).

Durante la inspección había tres imágenes locales disponibles por servicio. Esto aporta metadata útil para rollback, pero el procedimiento real de rollback no fue ejecutado ni probado y permanece **NOT VERIFIED**.

## Deployments y riesgo de push a `main`

Se observaron deployments con:

`is_webhook=true`

sobre la rama:

`main`

Por tanto:

> **Todo push a `main` debe tratarse como riesgo de despliegue a producción.**

El MCP no expone un flag inequívoco de `auto_deploy`, por lo que no debe documentarse que absolutamente todos los pushes despliegan automáticamente. La evidencia sí confirma que existen deployments disparados mediante webhook sobre `main`.

La auditoría remota de GitHub confirmó además que `main` reporta `protected: false`: no existe PR obligatorio ni required checks que impidan un push directo antes de que los webhooks de Coolify puedan reaccionar. El detalle se mantiene en [`github-protecciones.md`](github-protecciones.md).

## Estado y health

Metadata observada para los servicios oficiales:

- estado: `running:unknown`
- `container_present=true`
- `server_status=true`
- `restart_count=0`
- health checks configurados pero deshabilitados (`health_check_enabled=false`); ver la actualización de 2026-12-18 abajo

Esto no equivale a una comprobación funcional del servicio.

Estado real de health:

**NOT VERIFIED**

### Actualización 2026-12-18 (PERF-5)

- **Web:** healthcheck HTTP activado: `GET http://127.0.0.1:8080/login` cada 30 s (timeout 5 s, 3 reintentos, inicio 15 s). Límite de memoria 512 MB. Verificado: contenedor `healthy` y `HostConfig.Memory=536870912`. El host es `127.0.0.1` y no `localhost`: con `localhost`, el `wget` de la imagen Alpine fue a IPv6, Next.js escucha en IPv4, y Coolify revirtió el despliegue (rollback automático, sin corte).
- **API:** límite de memoria 1 GB, verificado (`HostConfig.Memory=1073741824`). El healthcheck HTTP de Coolify no sirve aquí: la imagen `python:3.14-slim` no trae `curl` ni `wget`, y Coolify rechaza comandos con comillas. Por eso la imagen trae su propio `HEALTHCHECK` en Python en el `backend/Dockerfile`, que Coolify detecta y usa. Queda activo al publicar el PR #32.
- El uso observado antes de los límites fue de ≈ 140 MB (API) y ≈ 116 MB (Web).

## Variables de la API

Se verificó la existencia de estas claves, sin leer sus valores:

- `ENVIRONMENT`
- `GOOGLE_SERVICE_ACCOUNT_JSON`
- `FTP_USER`
- `FTP_PASSWORD`
- `ALLOWED_EMAIL_DOMAINS`
- `TOKEN_REVOCATION_CHECK`
- `CATALOG_MANAGER_DATASET`
- `CORS_ORIGINS`
- `FTP_HOST`
- `FTP_PORT`
- `FTP_SECURITY`
- `GOOGLE_CLOUD_PROJECT`
- `IMAGE_STORAGE_BACKEND`
- `RATE_LIMIT_TRUSTED_PROXY_HOPS`
- `SUPER_ADMIN_EMAILS`
- `CALCULATED_FIELDS_ENABLED`
- `FOUR_EYES_DELETE_APPROVAL_ENABLED`

## Variables de la WEB

Se verificó la existencia de:

- `NEXT_PUBLIC_API_URL`
- `NEXT_PUBLIC_APP_ENV`
- `NEXT_PUBLIC_FIREBASE_API_KEY`
- `NEXT_PUBLIC_FIREBASE_APP_ID`
- `NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN`
- `NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID`
- `NEXT_PUBLIC_FIREBASE_PROJECT_ID`
- `NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET`
- `NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED`

Los valores no fueron inspeccionados.

## Secretos y alcance build/runtime

En Coolify existen actualmente:

- `GOOGLE_SERVICE_ACCOUNT_JSON`
- `FTP_USER`
- `FTP_PASSWORD`

con:

- `is_runtime=true`
- `is_buildtime=true`

`GOOGLE_SERVICE_ACCOUNT_JSON` también tiene una entrada de preview con los mismos flags.

El análisis del código y los Dockerfiles determinó que estas tres credenciales:

- no son necesarias durante el build;
- sí son necesarias durante runtime.

La configuración recomendada es:

`runtime=true`
`buildtime=false`

Sin embargo, **NO se aplicó el cambio**.

El MCP de Coolify no documenta de forma suficiente que una actualización únicamente de flags preserve el valor secreto existente, ni permite distinguir de forma segura todas las variantes production/preview durante una escritura.

Por ello la remediación permanece:

**BLOCKED por semántica segura de escritura del MCP.**

No se leyeron valores de secretos.

## Identidad de runtime

`GOOGLE_SERVICE_ACCOUNT_JSON` está configurada, pero su contenido no fue leído.

Coolify no expone por metadata una cuenta de servicio de runtime independiente.

Por tanto:

**runtime identity: NOT VERIFIED**

## TOKEN_REVOCATION_CHECK

La clave existe actualmente en Coolify.

> **Actualización (registro operativo, 18-12-2026):** el modo en producción es `observe` (eventos `observe/ok` en los registros de la API). `enforce` requiere una decisión aparte. El valor `off` del párrafo siguiente es el que se verificó el 2026-11-21.

Su valor efectivo es `off` (**VERIFIED el 2026-11-21**): el aviso de arranque del contenedor desplegado («TOKEN_REVOCATION_CHECK=off en produccion…») solo se emite en producción con la revocación apagada. El valor no se lee de Coolify (la herramienta devuelve todas las variables). Valores válidos: `off`, `observe`, `enforce`.

## Firebase

Dominio frontend configurado en Coolify:

`catalogo.apps.autoinsights.mx`

La presencia de ese dominio en Coolify no demuestra que esté autorizado actualmente en Firebase.

Estado de Authorized Domains en Firebase:

**NOT VERIFIED**

## Persistencia

En los dos servicios oficiales se observaron:

- volúmenes: `0`
- archivos montados: `0`

Esto significa únicamente que no se observaron volúmenes o mounted files administrados por Coolify. No implica ausencia de dependencias externas.

## Recurso adicional `kcpz`

Existe otro recurso llamado `catalog-manager-api`:

- UUID: `kcpzkuyrbakzvaxbmps4vhqb`
- Proyecto: `Sitios web`
- Repositorio: `GrupoGranauto/catalog-manager`
- Rama: `main`
- Base directory: `/backend`
- Build pack: `railpack`
- Puerto: `3000`
- Variables de aplicación: `0`
- Volúmenes: `0`
- Mounted files: `0`
- Estado observado: `restarting:unknown`
- Restart count observado: `5807`

Comparte repositorio, rama y base directory con la API oficial, pero no pertenece al proyecto oficial de Catalog Manager y su configuración diverge sustancialmente.

Clasificación actual:

**LIKELY DUPLICATE**

No está clasificado como `SAFE TO DELETE`.

## Webhooks de `kcpz`

Se revisaron sus 12 deployments disponibles y los 12 mostraron:

`is_webhook=true`

sobre commits de `main`.

Los deployments más recientes coinciden con los commits desplegados en los servicios oficiales.

Por tanto:

**push-to-main risk for kcpz: CONFIRMED**

No debe hacerse push a `main` mientras este riesgo siga vigente sin una estrategia controlada de despliegue.

## Limitaciones actuales del MCP

No se pudo verificar ni modificar de forma segura:

- flag explícito de auto-deploy;
- alcance exacto del webhook;
- aislamiento del webhook de `kcpz`;
- cambio buildtime → runtime-only de secretos;
- borrado seguro de `kcpz`;
- identidad de runtime;
- health funcional;
- valor de `TOKEN_REVOCATION_CHECK`;
- autorización de dominio en Firebase;
- procedimiento real de rollback.

Estas limitaciones deben conservarse como `NOT VERIFIED`, `BLOCKED` o `PARTIAL` según corresponda.

## Estado de P-BLOCKED-10

`P-BLOCKED-10` permanece **PARTIAL**.

### Resuelto / verificado

- plataforma actual;
- proyecto y entorno;
- servicios oficiales;
- repositorio y rama configurados;
- dominios;
- mecanismo de build;
- SHA desplegado observado;
- nombres de variables;
- persistencia administrada por Coolify;
- réplicas configuradas;
- necesidad runtime-only de las credenciales;
- riesgo de deployments webhook sobre `main`;
- existencia y características principales de `kcpz`.

### Aún pendiente o bloqueado

- identidad de runtime;
- health real;
- número efectivo de contenedores;
- flag explícito de auto-deploy;
- alcance exacto del webhook;
- `TOKEN_REVOCATION_CHECK` actual;
- autorización Firebase;
- rollback probado;
- remediación runtime-only de secretos;
- aislamiento o eliminación segura de `kcpz`.

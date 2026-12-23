# CI/CD seguro (A-22)

Objetivo: que cada cambio se pruebe y construya **sin tocar secretos ni recursos de producción**, y que un futuro
despliegue solo pueda hacerse desde una ref autorizada, con el mismo commit ya probado y sin llaves descargables.

> **La producción actual observada de Catalog Manager corre en Coolify.**
>
> **Un push a `main` puede tener efectos de despliegue:** se verificaron en Coolify deployments con `is_webhook=true` sobre
> `main`, por lo que todo push a `main` se trata como riesgo de despliegue a producción. El flag explícito de auto-deploy sigue
> **NOT VERIFIED**, así como los posibles gates de aprobación. No asumir el comportamiento histórico de Railway como
> comportamiento actual. Estado verificado de Coolify: [`docs/coolify-produccion.md`](coolify-produccion.md).
>
> **GitHub `main` — estado remoto verificado:** `main` reporta `protected: false`; no hay PR, aprobaciones ni required checks obligatorios. Los cuatro jobs de CI existen y fueron observados en `success`, pero no son requisitos de merge/push. Un push directo a `main` es un **riesgo de producción** por los webhooks de Coolify. Véase `docs/github-protecciones.md`.
>
> El workflow `deploy.yml`
> (Workload Identity Federation → Cloud Run) **nunca se usó** y está bloqueado a propósito: es **LEGADO**. Las secciones de
> este documento sobre despliegue, WIF y Cloud Run son LEGADO; el CI (pruebas, escaneo, build de imágenes) sigue vigente.

Estado: **PARCIAL**. El CI está completo y validado **localmente**; el workflow de despliegue (LEGADO) existe pero está
**bloqueado (fail-closed)** porque faltan Workload Identity Federation, la cuenta de despliegue, el proyecto DEV
(A-21) y el servicio/configuración de Cloud Run (A-26). Registro de la implementación inicial (2026-10-21): en ese
momento los commits que introducen el CI todavía no se habían publicado en el remoto, por lo que el CI no se había
ejecutado en GitHub. Ya existen commits posteriores en `origin/main`;
el 2026-11-06 se observó que el CI se ejecuta en GitHub (34 ejecuciones; las últimas tres por `push` sobre `main`, en `success`). Un push a `main` puede tener efectos de despliegue (ver el aviso inicial).

## Arquitectura

```text
Pull Request / push a main
        ↓
       CI  (.github/workflows/ci.yml; permisos: contents: read; sin secretos; ENVIRONMENT=test)
 ├── repo-checks : escaneo de secretos + reglas de seguridad de los workflows
 ├── backend     : pip install + python -m unittest discover -s tests   (desde backend/)
 ├── frontend    : npm ci + npm test + npm run lint + npm run build + tsc
 └── images      : docker build backend y frontend (etiqueta = SHA del commit; SIN push)
        ↓
Commit SHA  →  imágenes catalog-manager-api:<sha> / catalog-manager-web:<sha>   (ID en el resumen del job)

Ref autorizada (main) + disparo MANUAL
        ↓
Deploy (.github/workflows/deploy.yml)  ──  BLOQUEADO
 ├── guard  : ambiente válido · production solo desde refs/heads/main · development bloqueado ·
 │            exige variables GCP_WORKLOAD_IDENTITY_PROVIDER, GCP_DEPLOY_SERVICE_ACCOUNT, CLOUD_RUN_SERVICE
 ├── ci     : el MISMO CI sobre el mismo commit (sin tests no hay despliegue)
 └── deploy : hoy siempre falla (A-26). Futuro: OIDC → Workload Identity Federation → cuenta de servicio → Cloud Run
```

## Inventario previo

| Componente | Test | Lint / tipos | Build | Deploy |
|---|---|---|---|---|
| Backend (FastAPI, Python 3.14, `unittest`) | `python -m unittest discover -s tests` | — (sin linter configurado) | `backend/Dockerfile` (`python:3.14-slim`) | Coolify (API): Dockerfile, base `/backend`; el runbook de Railway es LEGADO y no debe usarse como procedimiento actual |
| Frontend (Next.js, Node 24, npm) | `npm test` (`node --test`) | `npm run lint` (ESLint) + `tsc` | `npm run build` + `frontend/Dockerfile` | Coolify (WEB): Dockerfile, base `/frontend`; `frontend/cloudbuild.yaml` es LEGADO del plan de Cloud Run (solo construye y publica la imagen) y no debe usarse como procedimiento actual |

Antes de A-22 **no existía** `.github/` (ni CI ni CD). Rama principal real: `main`. Remoto: `origin`
(`GrupoGranauto/catalog-manager`). Gestor de paquetes: npm con `package-lock.json`. La suite es `unittest` (no `pytest`).

## Qué comprueba cada job

| Job | Trigger | Credenciales | Qué falla |
|---|---|---|---|
| `repo-checks` | PR, push a main, `workflow_call` | ninguna | un secreto versionado; un workflow que incumple las reglas |
| `backend` | idem | ninguna (`ENVIRONMENT=test`) | cualquier prueba (771 registradas en la revisión del 2026-10-21; aisladas de BigQuery/FTP reales por A-21) |
| `frontend` | idem | ninguna (valores ficticios y locales) | pruebas, ESLint, `next build`, `tsc` |
| `images` | idem; necesita los tres anteriores | ninguna | el `docker build` del backend o del frontend |

Estos cuatro jobs son los checks candidatos de **A-23**; el contexto de cada check es el `name:` del job (ver `docs/github-protecciones.md`). Al 2026-11-06 existen y terminaron en `success` sobre el SHA desplegado, pero **no son obligatorios** (no hay protección de rama ni ruleset).

- **Aislamiento (A-21)**: el backend corre como `test`: no lee `.env`, y los clientes reales de BigQuery y FTP fallan
  antes de la red. El frontend se compila con `NEXT_PUBLIC_APP_ENV=development`, backend `http://127.0.0.1:8000` y
  Firebase ficticio; nunca apunta a PROD. No se carga `backend/.env` ni `frontend/.env.local`.
- **Sin ocultar fallos**: prohibidos `continue-on-error: true` y `|| true`. `npm ci` (lockfile exacto), nunca
  `npm install`. Prohibido `curl | bash`.
- Las dependencias del backend son las de `backend/requirements.txt` (versiones fijadas, sin actualizar por A-22);
  PyYAML (ya fijado ahí, `6.0.3`) valida los workflows.

## Escaneo de secretos (`scripts/ci_secret_scan.py`)

Biblioteca estándar, sin servicios externos. Revisa los archivos versionados y falla ante: archivos que no deben
subirse (`.env` reales, `.env.local`, `*.pem`, `*.key`, ADC, JSON de cuenta de servicio, `credenciales*.json`,
`*.tfstate`…) y contenido con llaves privadas, JSON `service_account`, llaves de API de Google (`AIza…`), tokens de
acceso/refresco de Google, JWT, tokens de GitHub/AWS/Slack, `Bearer` con token real y asignaciones literales de
contraseñas/secretos/tokens (`FTP_PASSWORD=valor`, `password = "valor"`). Ignora valores obviamente ficticios
(`example`, `invalid`, `test`, `fake`, `placeholder`…) y referencias (`${{ … }}`, `$VAR`, `os.environ`). Nunca
imprime el valor hallado. Solo se excluyen el propio escáner y su prueba (contienen los patrones). **Límites**: revisa
el árbol actual, no el historial de git; es heurístico, no sustituye la rotación de un secreto filtrado.

## Reglas de seguridad de los workflows (`scripts/check_workflows.py`)

Se ejecutan en CI y en `backend/tests/test_ci_security.py` (con pruebas negativas por cada regla):

- nunca `pull_request_target`; `permissions` explícito (`contents: read`), sin `write-all`, `contents/packages/id-token: write`;
- ningún secreto salvo `GITHUB_TOKEN` y ninguna autenticación por llave JSON;
- solo actions oficiales (`actions/*`) con versión fija; sin `@main`/`@latest`;
- el CI solo se dispara por `pull_request`, `push` a `main` y `workflow_call`; nunca como `production`; sin comandos de
  despliegue ni `docker push`;
- el despliegue solo por `workflow_dispatch`, con `environment` de tipo `choice` y **sin entradas libres** de proyecto,
  cuenta de servicio, servicio o región; production exige `refs/heads/main`; development bloqueado; sin `id-token` ni
  comandos de despliegue reales; no se cancela por otro despliegue; ejecuta antes el CI del mismo commit.

Las actions se fijan por **SHA de commit** (el tag queda como comentario); `test_ci_security.py` lo exige. Para actualizar
una se resuelve el SHA del tag nuevo y se cambia en `ci.yml`. Dependabot para actualizarlas sigue pendiente.

## Artefactos trazables

El artefacto se identifica por el **SHA del commit**: `catalog-manager-api:<sha>` y `catalog-manager-web:<sha>` (nunca
`latest`). El resumen del job `images` registra commit, etiquetas e ID local de cada imagen. Este job no hace push de imágenes
a un registro, así que no genera digest de registro. Diseño para A-26: **construir una vez y promover el mismo digest** (CI construye y publica
`…/api@sha256:…`; el despliegue usa ese digest, no reconstruye). Para el frontend, `NEXT_PUBLIC_*` se incrustan al
compilar, así que cada ambiente necesita su propia imagen (PROD con `_APP_ENV=production`).

## Autenticación con GCP: OIDC / Workload Identity Federation (diseño; no creado)

Estado verificado en solo lectura con `bdccenter` (2026-10-22): **no existen** un pool de WIF, un proveedor de GitHub ni
una cuenta de despliegue; tampoco un servicio de Cloud Run de Catalog Manager. No se creó nada ni se tocó IAM
(A-12 sigue PARCIAL). Prohibido: llaves JSON de cuenta de servicio (`credentials_json`, base64, `GOOGLE_APPLICATION_CREDENTIALS`).

Cuando exista (A-26, con Owner/IAM): GitHub OIDC → pool + proveedor de WIF **restringido por condición de atributo** a
`repository == GrupoGranauto/catalog-manager` y a la ref/entorno de producción → suplantación de una cuenta de despliegue
dedicada, con roles mínimos (publicar la imagen y desplegar el servicio; sin `Owner`, `Editor` ni `Storage Admin`). Solo
el job `deploy` llevará `permissions: id-token: write`; los PR no. Los identificadores se guardan como **variables** de
GitHub (`GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`, `CLOUD_RUN_SERVICE`), que el `guard` exige.

## CD (LEGADO: workflow de Cloud Run, bloqueado)

> No es el despliegue de producción (ver el aviso al inicio). Se conserva porque el workflow sigue en el repositorio.

- **development**: **bloqueado**. No existe un proyecto de GCP DEV dedicado (A-21 PARCIAL) y `base-maestra-gn` no se
  usa como DEV aunque tenga datasets `_dev`.
- **production**: solo desde `refs/heads/main`, tras el CI completo del mismo commit y con los prerrequisitos de WIF.
  Hoy el job `deploy` falla a propósito. Un `workflow_dispatch` desde una rama de feature falla en el `guard`.
- **Fail-closed**: falta de ambiente válido, ref autorizada, variables de WIF/cuenta/servicio o artefacto → no hay despliegue.
- Los `GitHub Environments` (`development`, `production`) los referencia el job `deploy`. Observado el 2026-11-06: en GitHub
  solo existe `Catalog Manager / production`, con 0 reglas de protección; el `deploy.yml` LEGADO espera `production`:
  coincidencia exacta NO. No se modificó el workflow.
- Las migraciones (`migrate_audit_schema.py`, `label_managed_tables.py`, `grant_bigquery_access.py`,
  `backup_catalog_manager.py`) **no** forman parte del despliegue; conservan las guardias de A-21 (`--environment
  production`) y se ejecutan a mano.
- No se imprimen tokens (OIDC, `gcloud`), credenciales de FTP/Firebase ni ADC en los logs.

## Rollback

**Actual (Coolify):** Coolify mostraba tres imágenes locales por servicio durante la inspección; existe metadata utilizable para rollback, pero el procedimiento de rollback no se ejecutó y permanece **NOT VERIFIED**. Véase [`docs/coolify-produccion.md`](coolify-produccion.md).

**LEGADO / referencia histórica (Railway):** `docs/runbook-despliegue.md`, apartado 8 (rollback de Railway a un deployment anterior sano; `redeploy` y
`restart` no son rollback). Los datos no se revierten con un rollback de código: para eso, los snapshots de A-20. Cambios de
esquema irreversibles no deben ir en el mismo despliegue.

**LEGADO (Cloud Run, nunca usado):** volver a la revisión anterior redirigiendo el 100 % del tráfico
(`gcloud run services update-traffic … --to-revisions=<revision>=100`) o redesplegar la imagen anterior por digest.

## Reproducir el CI en local

Desde la raíz del repositorio (Windows o Linux):

```text
cd backend  &&  python -m unittest discover -s tests          # entorno test automático (sin .env)
cd frontend &&  npm ci && npm test && npm run lint && npm run build && npx tsc --noEmit
python scripts/ci_secret_scan.py
python scripts/check_workflows.py
```

El `build` del frontend toma `NEXT_PUBLIC_APP_ENV` y `NEXT_PUBLIC_API_URL` de `frontend/.env.local`; un valor que mezcle
entornos hace fallar el build (A-21).

### Qué significa cada fallo

| Job | Fallo | Qué hacer |
|---|---|---|
| `repo-checks` | `SECRETO? archivo:línea` | quitar el secreto del repositorio; si era real, rotarlo |
| `repo-checks` | `WORKFLOW: …` | corregir el workflow (la regla está en `scripts/check_workflows.py`) |
| `backend` | prueba fallida | reproducir con el comando de arriba; no tocar `ENVIRONMENT` |
| `frontend` | build "Configuracion de entorno del frontend no valida" | revisar `NEXT_PUBLIC_APP_ENV` / `NEXT_PUBLIC_API_URL` |
| `images` | `docker build` falla | reproducir con `docker build backend` / `frontend` (args en `ci.yml`) |
| `guard` (deploy) | ambiente, ref o variables | es el comportamiento esperado hoy: falta infraestructura (WIF, cuenta, DEV, Cloud Run) |

## Qué se necesitaría para desplegar por GitHub Actions + Cloud Run (LEGADO)

1. Proyecto DEV, Firebase DEV y cuenta de servicio DEV (A-21) si se quiere el ambiente `development`.
2. Pool/proveedor de WIF restringido al repositorio y cuenta de despliegue con roles mínimos (Owner/IAM, A-12).
3. Servicio de Cloud Run y su configuración segura: cuenta de ejecución, ingreso, instancias máximas, proxies de
   confianza, secretos montados (A-26).
4. Repositorio de Artifact Registry y publicación por digest (A-26).
5. Reglas de la rama `main`, checks obligatorios, revisores y `GitHub Environments` protegidos (A-23).

Si un despliegue falla: el job `deploy` no cambia nada antes de tener éxito; revisar el log del `guard`, y si ya hubo un
despliegue parcial, aplicar el rollback de arriba.

## Dependencias y límites

| Pendiente | Efecto |
|---|---|
| A-21 (PARCIAL) | sin proyecto/Firebase/cuenta DEV no hay despliegue `development` |
| A-23 | En la revisión inicial (2026-10-21) no se pudo auditar la configuración de GitHub. Auditada el 2026-11-06 (solo lectura): `main` no tiene protección de rama ni ruleset (plan GitHub Free, repositorio privado), sin PR, aprobaciones ni checks obligatorios; `CODEOWNERS` no existe. Véase `docs/github-protecciones.md`. |
| A-26 | despliegue real, publicación por digest y configuración de Cloud Run |
| Auditoría de dependencias | **no incluida en el CI**. Registro de 2026-10-21: `npm audit --omit=dev` reportó 7 vulnerabilidades (1 crítica en `next`, altas en `firebase` / `@firebase/firestore` / `@grpc/grpc-js` / `sharp` / `source-map-js`) y `pip-audit` no se había ejecutado. Estado del frontend al 2026-11-06 (remediación solo en la rama local, sin desplegar): 0 críticas, 12 en el árbol completo y 4 en producción, con residuales sin corrección segura (véase `docs/dependencias-frontend.md`). La salida de `npm audit` no está versionada y depende de los avisos publicados. En esa fecha no se hizo obligatoria porque habría puesto el CI en rojo; ocultarla con `continue-on-error` está prohibido y actualizar dependencias queda fuera de A-22. Pendiente: `pip-audit` (no ejecutado) y decidir si activar `npm audit` / `pip-audit` como checks, lo que hoy fallaría por los residuales sin corrección. |
| Validación inicial del CI (2026-10-21) | El YAML se validó con PyYAML y las reglas propias; **no** con `actionlint` (no instalado) ni en un runner de GitHub. Linux y `docker build` no se probaron localmente (sin Docker). El 2026-11-06 se observó la ejecución del CI en runners de GitHub (`success`). |

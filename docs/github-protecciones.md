# Protecciones del repositorio GitHub (A-23)

Repositorio: `GrupoGranauto/catalog-manager` · rama principal: `main` · remoto `origin`.
Estado: **PARCIAL — al 2026-10-22, ninguna protección se pudo aplicar ni auditar en GitHub; el estado actual queda NOT VERIFIED**. Este documento fija la política
objetivo, la secuencia para aplicarla sin quedarse fuera del repositorio y lo que depende de otras acciones.

> Estado remoto actual: **NOT VERIFIED**. Los workflows y jobs están definidos localmente, pero no se ha verificado en GitHub su ejecución remota ni que `main` tenga ruleset / branch protection, checks obligatorios o revisores obligatorios.

## Por qué no se aplicó nada

| Comprobación (2026-10-22) | Resultado |
|---|---|
| `gh` (GitHub CLI) | no está instalado |
| Sesión de GitHub en el navegador del asistente | no hay sesión: `…/settings` responde 404 |
| API de GitHub sin autenticación | 404: el repositorio es **privado** |
| Credencial de Git guardada | solo sirve para `git`; no se extrajo ni se usó para llamar a la API (no se leen ni se piden tokens) |
| Remoto de solo lectura | `git ls-remote`: `main` = `3f828f8`, **ancestro** del `HEAD` local; el local lleva 23 commits sin publicar |

Sin una sesión autenticada con permiso de administrador no hay forma legítima de leer ni cambiar Rulesets, Actions,
Environments ni características de seguridad. **Cambios remotos realizados: ninguno** (por esta auditoría del 2026-10-22; la referencia local `origin/main` avanzó después y su estado remoto actual queda **NOT VERIFIED**). Para continuar, quien
administre el repositorio debe iniciar sesión (`gh auth login` con su cuenta, o abrir el navegador del asistente ya
autenticado) y confirmar que tiene permiso `admin` sobre `GrupoGranauto/catalog-manager`.

## Estado registrado el 2026-10-22 (lo que se pudo saber)

| Protección | Estado en esa fecha | Riesgo |
|---|---|---|
| Ruleset / branch protection de `main` | **no auditado** (sin acceso) | push directo, force push y borrado posibles hasta verificarlo |
| Permisos de Actions, forks, actions permitidas | **no auditado** | un workflow podría recibir escritura por defecto |
| GitHub Environments | **no auditado**; el job `deploy` referencia `development` y `production` | un nombre referenciado se crea sin protección en el primer uso (al 2026-10-22, el `guard` fallaba antes) |
| Secret scanning, push protection, Dependabot, code scanning | **no auditado** | disponibilidad depende del plan |
| `CODEOWNERS` | **no existe** (`.github/`, raíz ni `docs/`) | cambios a workflows y a archivos sensibles sin dueño |
| `SECURITY.md` | no existe (no obligatorio en A-23) | — |
| Revisores posibles | el historial tiene **un solo autor** (Antonio Duran); no hay otra persona verificable | una regla de aprobación obligatoria bloquearía el repositorio |

## Política objetivo

### Ruleset de `main` (preferido sobre branch protection legacy; no duplicar ambos)

Objetivo `refs/heads/main` (sin comodines que alcancen ramas de trabajo).

| Regla | Valor | Cuándo |
|---|---|---|
| Borrado de `main` | bloqueado | **ahora** |
| Force push (no fast-forward) | bloqueado, también para administradores | **ahora** |
| Pull Request obligatorio | sí | **ahora** (ver secuencia) |
| Descartar aprobaciones al haber commits nuevos | sí | **ahora** |
| Resolver conversaciones antes de mergear | sí | **ahora** |
| Aprobaciones requeridas | 0 en la fase 1 → **1** cuando exista un revisor independiente real | **pendiente: revisor** |
| Aprobación del último push (`require_last_push_approval`) | sí cuando haya ≥ 2 personas con capacidad de revisar | pendiente: revisor |
| Checks de estado obligatorios | los cuatro jobs de `ci.yml` (contextos en la tabla de abajo) | estado actual **NOT VERIFIED**; pendiente de auditar y, si falta, aplicar |
| Rama actualizada antes de mergear (`strict`) | sí, junto con los checks | estado actual **NOT VERIFIED**; se aplica junto con los checks |
| Revisión de dueños de código | sí, junto con `CODEOWNERS` | pendiente: dueños verificables |
| Commits firmados / historial lineal | **no** se exigen | no se comprobó que el equipo pueda firmar; el método de merge no está decidido |
| Restringir quién actualiza `main` | solo vía PR (sin lista de usuarios) | ahora, implícito en la regla de PR |
| Bypass | **ninguno permanente**; como mucho el rol de administrador del repositorio en modo "solo vía PR" como vía de recuperación | decidir al aplicar |

Los cambios en `.github/workflows/**` entran por el mismo PR y las mismas reglas que cualquier otro archivo (no hay
flujo especial). Con `CODEOWNERS` además requerirán dueño.

### Checks obligatorios: no inventar contextos

Registro del 2026-10-22: los workflows de A-22 aún no estaban publicados, así que GitHub no conocía ningún check.
Al 2026-11-06, la referencia local `origin/main` incluye `ci.yml`; su ejecución remota, los checks obligatorios y la
protección de `main` quedan **NOT VERIFIED**. El contexto de un check es el `name:` del job, **no** su identificador.
Al auditar, comprobar los nombres exactos en GitHub; los esperados según `ci.yml` son:

| Job (id) | Nombre del check esperado | Estado remoto actual |
|---|---|---|
| `repo-checks` | `Secretos y workflows` | **NOT VERIFIED** (registro del 2026-10-22: pendiente post-push) |
| `backend` | `Backend (unittest)` | **NOT VERIFIED** (registro del 2026-10-22: pendiente post-push) |
| `frontend` | `Frontend (tests, lint, tipos, build)` | **NOT VERIFIED** (registro del 2026-10-22: pendiente post-push) |
| `images` | `Imágenes (build sin push)` | **NOT VERIFIED** (registro del 2026-10-22: pendiente post-push) |

Si se renombra un job hay que actualizar la regla (un check requerido que ya no existe bloquea todos los merges).

### CODEOWNERS

No se creó: no hay un propietario verificable distinto de la persona que escribe los cambios, y un archivo con usuarios
inventados o inexistentes es peor que no tenerlo. Cuando existan dueños reales, proteger como mínimo
`.github/workflows/**`, `backend/app/config.py`, `backend/app/environments.py`, `backend/app/utils/authorization.py`,
`backend/app/services/audit_service.py`, `scripts/**` y `docs/ci-cd.md`, y activar "Require review from Code Owners" solo
entonces.

### Actions

| Ajuste | Valor objetivo |
|---|---|
| Permisos por defecto del `GITHUB_TOKEN` | **solo lectura** (el CI solo necesita `contents: read`) |
| Permitir que Actions apruebe PR | no |
| Actions permitidas | las de GitHub (`actions/*`) — suficiente para `checkout`, `setup-python`, `setup-node`; no cerrar más sin revisar `ci.yml` |
| PR desde forks | requerir aprobación antes de ejecutar workflows de colaboradores externos; sin secretos para forks |
| `pull_request_target` | no se usa (lo impide `scripts/check_workflows.py`) |

Residual (A-22): las actions se fijan por **tag** (`@v4`, `@v5`), no por SHA; no se inventan hashes.

### Environments

| Ambiente | Objetivo | Registro del 2026-10-22 |
|---|---|---|
| `production` | ramas de despliegue = solo `main`; revisor requerido cuando exista uno independiente | no auditado; el workflow de despliegue (LEGADO) está bloqueado |
| `development` | puede existir como estructura, **sin** recursos de PROD y con despliegue bloqueado hasta tener proyecto DEV (A-21) | no auditado |

No se crean ni se guardan secretos ni variables de despliegue (WIF, cuenta de servicio, proyecto, FTP, Firebase). Jamás se
guardan JSON de cuenta de servicio, ADC ni llaves privadas en GitHub Secrets.

### Características de seguridad de GitHub

Auditar y, si el plan lo permite, activar: secret scanning y push protection, alertas de Dependabot, actualizaciones de
seguridad de Dependabot y code scanning. Estado real: **no auditado**. Hallazgo de A-22, no remediado aquí (registro del 2026-10-21): `npm audit --omit=dev` reportó 7 vulnerabilidades, 1 crítica
en `next` y 6 altas en `firebase` / `@firebase/firestore` / `@grpc/grpc-js` / `sharp` / `source-map-js`; `pip-audit` no se
había ejecutado. Resultado actual **NOT VERIFIED**; sigue pendiente revisarlo y tratar los hallazgos vigentes.

## Secuencia segura para aplicar (evita el bloqueo)

Registro del 2026-10-22: el remoto estaba 23 commits detrás del local. La referencia local `origin/main` ya incluye esos
commits; el estado remoto actual queda **NOT VERIFIED**. **Si la regla de PR está activa, un `git push origin main` directo
será rechazado**, así que el orden importa:

1. Alguien con permiso `admin` inicia sesión (ver arriba).
2. Aplicar el ruleset de la fase 1 (borrado, no fast-forward, PR con 0 aprobaciones, aprobaciones obsoletas descartadas,
   conversaciones resueltas, sin bypass permanente) y los ajustes de Actions.
3. Con autorización explícita, publicar una **rama de trabajo** (p. ej. `security/baseline`) y abrir un PR a `main`
   (comprobar antes que el historial siga siendo fast-forward desde `origin/main`).
4. Confirmar en el PR que el CI corre y pasa, y anotar los nombres exactos de los checks.
5. Agregar los cuatro checks como obligatorios (y `strict`), y mergear el PR.
6. Cuando haya un segundo revisor: subir las aprobaciones a 1, activar la aprobación del último push, crear `CODEOWNERS`
   y exigir revisión de dueños; proteger `production`.

Antes de cada paso se verifica: hay un revisor válido (aprobaciones), el check existe realmente (checks) y queda una vía
administrativa de recuperación (restricción de pushes).

### Comandos de referencia (no ejecutados; requieren `gh` autenticado como administrador)

```text
gh api repos/GrupoGranauto/catalog-manager --jq '{full_name,default_branch,permissions}'      # confirmar repo y permiso admin
gh api repos/GrupoGranauto/catalog-manager/rulesets                                             # auditar rulesets
gh api repos/GrupoGranauto/catalog-manager/branches/main/protection                             # auditar protección legacy
gh api repos/GrupoGranauto/catalog-manager/actions/permissions/workflow                         # permisos de Actions
gh api repos/GrupoGranauto/catalog-manager/environments                                          # environments
```

## Pendientes

| Pendiente | Depende de |
|---|---|
| Sesión de administrador en GitHub y auditoría real | persona con permiso `admin` |
| Ruleset de `main` (fase 1) y ajustes de Actions | lo anterior |
| Checks obligatorios y `strict` | auditoría real (estado actual **NOT VERIFIED**) y confirmación de los nombres exactos en GitHub |
| Aprobaciones ≥ 1, aprobación del último push, `CODEOWNERS` | un revisor independiente real |
| Protección del ambiente `production` | revisor + A-22/A-26 |
| Seguridad de GitHub (secret scanning, Dependabot, code scanning) y remediar `npm audit` | auditoría y plan de GitHub |

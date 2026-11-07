# Protecciones del repositorio GitHub (A-23)

Repositorio: `GrupoGranauto/catalog-manager` · rama principal: `main` · remoto `origin`.
Estado: **VERIFICADO el 2026-11-06 — `main` no tiene protección de rama**. Al 2026-10-22 ninguna protección se pudo aplicar ni auditar en GitHub (registro histórico más abajo). Este documento conserva la política
objetivo, la secuencia para aplicarla sin quedarse fuera del repositorio y lo que depende de otras acciones.

> **Estado remoto verificado — 2026-11-06.**
>
> El repositorio `GrupoGranauto/catalog-manager` es privado y la organización usa actualmente el plan GitHub Free. La rama `main` reporta `protected: false`. Las APIs de classic branch protection y repository rulesets responden `HTTP 403` indicando que esta capacidad requiere actualizar el plan o hacer público el repositorio.
>
> Por tanto, `main` no tiene actualmente protección de rama o ruleset aplicable. No se modificó ninguna configuración durante la auditoría.

## Estado remoto verificado (2026-11-06)

Auditoría de **solo lectura** (peticiones `GET` con GitHub CLI autenticado por el propietario del repositorio). Cambios remotos realizados por esta auditoría: ninguno.

| Aspecto | Resultado verificado |
|---|---|
| Visibilidad / plan | repositorio privado; organización en el plan GitHub Free |
| Rama por defecto | `main` (`protected: false`) |
| Classic branch protection y rulesets | no disponibles: `HTTP 403` ("Upgrade to GitHub Pro or make this repository public to enable this feature") |
| Pull Request | sin PR obligatorio |
| Aprobaciones | sin aprobaciones requeridas |
| Checks de estado | sin checks requeridos (los cuatro jobs de CI existen y corren, pero no son requisito) |
| Descartar aprobaciones obsoletas / aprobación del último push / revisión de dueños | sin regla |
| `CODEOWNERS` | **ausente** (`.github/`, raíz y `docs/`, en el repositorio local y en el remoto) |
| Push directo | GitHub no exige PR ni checks antes de actualizar `main`: un usuario con permiso de escritura representa un riesgo de push directo. No se realizó un push para probarlo |
| Force push y borrado de `main` | no existe actualmente una protección de GitHub que los bloquee. No fueron probados durante la auditoría |
| Firmas / historial lineal / merge queue | no exigidos |
| Entornos de GitHub | existe un único entorno, `Catalog Manager / production`, con 0 reglas de protección |
| Workflows | `CI` y `Deploy (bloqueado)` activos; el CI tiene 34 ejecuciones, las últimas tres por `push` sobre `main` en `success` |

El push directo a `main` es además un **riesgo de producción**: Coolify tiene deployments disparados por webhook sobre `main` (ver `docs/coolify-produccion.md`).

Limitación del plan: con la configuración observada (repositorio privado en GitHub Free), la protección real de rama no puede configurarse por estas vías. Esto solo registra el hecho; no es una recomendación.

### Entorno de GitHub frente al workflow LEGADO

| Observado en GitHub | Espera `deploy.yml` (LEGADO) | Coincide |
|---|---|---|
| `Catalog Manager / production` (0 reglas de protección) | `production` | NO |

El entorno exacto `production` no existe en la metadata inspeccionada: hay un desajuste entre el workflow LEGADO y el entorno. No se modificó `deploy.yml`.

## Registro del 2026-10-22: por qué no se aplicó nada

Registro histórico, superado por el estado verificado del 2026-11-06.

| Comprobación (2026-10-22) | Resultado |
|---|---|
| `gh` (GitHub CLI) | no está instalado |
| Sesión de GitHub en el navegador del asistente | no hay sesión: `…/settings` responde 404 |
| API de GitHub sin autenticación | 404: el repositorio es **privado** |
| Credencial de Git guardada | solo sirve para `git`; no se extrajo ni se usó para llamar a la API (no se leen ni se piden tokens) |
| Remoto de solo lectura | `git ls-remote`: `main` = `3f828f8`, **ancestro** del `HEAD` local; el local lleva 23 commits sin publicar |

Sin una sesión autenticada con permiso de administrador no hay forma legítima de leer ni cambiar Rulesets, Actions,
Environments ni características de seguridad. **Cambios remotos realizados: ninguno** (por esta auditoría del 2026-10-22; la referencia local `origin/main` avanzó después, y el 2026-11-06 el remoto mostró `main` en `cf97fc1`). Para continuar, quien
administre el repositorio debía iniciar sesión (`gh auth login` con su cuenta) y confirmar que tenía permiso `admin` sobre `GrupoGranauto/catalog-manager`; eso se hizo el 2026-11-06 (ver el estado verificado).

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

> Política **objetivo**, no estado actual: con el plan observado (GitHub Free, repositorio privado) esta capacidad no está disponible (ver el estado remoto verificado).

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
| Checks de estado obligatorios | los cuatro jobs de `ci.yml` (contextos en la tabla de abajo) | estado actual: ninguno requerido (verificado el 2026-11-06); pendiente de aplicar si el plan lo permite |
| Rama actualizada antes de mergear (`strict`) | sí, junto con los checks | estado actual: sin regla; se aplicaría junto con los checks |
| Revisión de dueños de código | sí, junto con `CODEOWNERS` | pendiente: dueños verificables |
| Commits firmados / historial lineal | **no** se exigen | no se comprobó que el equipo pueda firmar; el método de merge no está decidido |
| Restringir quién actualiza `main` | solo vía PR (sin lista de usuarios) | ahora, implícito en la regla de PR |
| Bypass | **ninguno permanente**; como mucho el rol de administrador del repositorio en modo "solo vía PR" como vía de recuperación | decidir al aplicar |

Los cambios en `.github/workflows/**` entran por el mismo PR y las mismas reglas que cualquier otro archivo (no hay
flujo especial). Con `CODEOWNERS` además requerirán dueño.

### Checks obligatorios: no inventar contextos

Registro del 2026-10-22: los workflows de A-22 aún no estaban publicados, así que GitHub no conocía ningún check.
Al 2026-11-06 los cuatro jobs de `ci.yml` existen en GitHub y terminaron en `completed / success` sobre el SHA
desplegado `cf97fc100eb4fedfa4a0723fe29e839289b0747a`, pero **ninguno es un check requerido**: haber corrido con éxito no
equivale a ser requisito antes de un merge o push. El contexto de un check es el `name:` del job, **no** su identificador.
Estado actual, con los nombres observados en GitHub:

| Job (id) | Nombre observado | Se ejecuta (`cf97fc1`) | Requerido |
|---|---|---|---|
| `repo-checks` | `Secretos y workflows` | sí, `success` | **NO REQUERIDO** |
| `backend` | `Backend (unittest)` | sí, `success` | **NO REQUERIDO** |
| `frontend` | `Frontend (tests, lint, tipos, build)` | sí, `success` | **NO REQUERIDO** |
| `images` | `Imágenes (build sin push)` | sí, `success` | **NO REQUERIDO** |

Si algún día se exigen estos checks y se renombra un job, hay que actualizar la regla (un check requerido que ya no existe bloquea todos los merges).

### CODEOWNERS

`CODEOWNERS`: **ausente / no configurado** (sin archivo y sin regla de revisión de dueños, verificado el 2026-11-06).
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
| `production` | ramas de despliegue = solo `main`; revisor requerido cuando exista uno independiente | registro del 2026-10-22: no auditado; el 2026-11-06 solo existe `Catalog Manager / production` (0 reglas) y no coincide con el `production` del workflow de despliegue (LEGADO, bloqueado) |
| `development` | puede existir como estructura, **sin** recursos de PROD y con despliegue bloqueado hasta tener proyecto DEV (A-21) | no auditado |

No se crean ni se guardan secretos ni variables de despliegue (WIF, cuenta de servicio, proyecto, FTP, Firebase). Jamás se
guardan JSON de cuenta de servicio, ADC ni llaves privadas en GitHub Secrets.

### Características de seguridad de GitHub

Auditar y, si el plan lo permite, activar: secret scanning y push protection, alertas de Dependabot, actualizaciones de
seguridad de Dependabot y code scanning. Estado real: **no auditado**. Hallazgo de A-22, no remediado aquí (registro del 2026-10-21): `npm audit --omit=dev` reportó 7 vulnerabilidades, 1 crítica
en `next` y 6 altas en `firebase` / `@firebase/firestore` / `@grpc/grpc-js` / `sharp` / `source-map-js`; `pip-audit` no se
había ejecutado. Resultado actual **NOT VERIFIED**; sigue pendiente revisarlo y tratar los hallazgos vigentes.
Estado posterior: P-BLOCKED-01 fue remediado y cerrado el 2026-11-06 (**RESUELTO — remediado con riesgo residual documentado**); véase `docs/dependencias-frontend.md`. Las características de seguridad de GitHub (secret scanning, Dependabot, code scanning) siguen **no auditadas**.

## Secuencia segura para aplicar (evita el bloqueo)

Registro del 2026-10-22: el remoto estaba 23 commits detrás del local. La referencia local `origin/main` ya incluye esos
commits. **Si se llegara a aplicar una regla de PR, un `git push origin main` directo será rechazado**, así que el orden
importaría. Hoy no hay ninguna regla, y un push directo a `main` **no está bloqueado** y puede desplegar producción vía
webhooks de Coolify (`docs/coolify-produccion.md`):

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
| Sesión de administrador en GitHub y auditoría real | hecha el 2026-11-06 (solo lectura): `main` sin protección |
| Ruleset de `main` (fase 1) y ajustes de Actions | decisión sobre el plan/visibilidad del repositorio (hoy no disponible); no es una recomendación automática |
| Checks obligatorios y `strict` | lo anterior; los nombres exactos ya están confirmados (cuatro jobs, hoy no requeridos) |
| Aprobaciones ≥ 1, aprobación del último push, `CODEOWNERS` | un revisor independiente real |
| Protección del ambiente `production` | revisor + A-22/A-26 |
| Seguridad de GitHub (secret scanning, Dependabot, code scanning) | auditoría y plan de GitHub (no auditado); la remediación de `npm audit` ya está cerrada (P-BLOCKED-01, `docs/dependencias-frontend.md`) |

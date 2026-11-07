# Versiones fijas de secretos (A-27)

> **LEGACY / NOTA DE DESPLIEGUE:** Este documento describe las versiones fijas de **Secret Manager** previstas para revisiones de **Cloud Run**, plan que nunca se ejecutó, y conserva referencias al despliegue posterior en Railway. Railway ya no se utiliza y su proyecto fue eliminado. La producción actual corre en **Coolify** (véase [`docs/coolify-produccion.md`](coolify-produccion.md)). Coolify almacena actualmente `GOOGLE_SERVICE_ACCOUNT_JSON`, `FTP_USER` y `FTP_PASSWORD` como variables de la aplicación; sus valores no fueron leídos. Las tres están marcadas `runtime=true` y `buildtime=true`. El análisis del código confirma que solo necesitan runtime, y runtime-only es la configuración recomendada, pero la remediación **NO fue aplicada**: permanece **BLOCKED** porque el MCP de Coolify no garantiza que una actualización de flags conserve el valor existente.

Objetivo: que producción nunca dependa del alias mutable `latest` de Secret Manager. Cada revisión de Cloud Run queda atada a
**secreto + versión numérica**; crear una versión nueva no cambia ninguna revisión ya desplegada.

Estado: **CORREGIDO** en lo que se puede cumplir antes de desplegar: toda ruta de despliegue de producción pasa por
`scripts/deploy_cloud_run.py` (A-26), que exige versiones numéricas existentes y ENABLED, valida solo metadata y no tiene forma
de usar `latest`. Catalog Manager sigue **sin desplegarse** (A-26 PARCIAL).

## Por qué `latest` está prohibido

Con el alias `latest`, una rotación (o una versión creada por error) cambia lo que usa la **siguiente instancia** de una revisión
existente, sin desplegar nada: no es reproducible, no se puede revertir con un rollback y no deja rastro de qué credencial usó
cada revisión. Con una versión numérica la revisión es inmutable: rollback = volver a la revisión anterior, que sigue usando
exactamente las mismas versiones.

## Qué se permite

| Elemento | Regla |
|---|---|
| Secretos | allowlist cerrada: `ftp-user` y `ftp-password`. Nunca `credenciales-json` ni otro secreto del proyecto (el script aborta; tampoco hay parámetro para elegir otro) |
| Versión | número entero fijo `^[1-9][0-9]{0,5}$`. Se rechazan `latest` (en cualquier capitalización), `0`, negativos, texto, decimales, `01` y rutas como `…/versions/latest` |
| Estado | la versión debe **existir** y estar **ENABLED**; `DISABLED`, `DESTROYED` o inexistente → ABORT |
| Entradas | `--ftp-user-secret-version` y `--ftp-password-secret-version` (explícitas; si falta una, `--apply` aborta, sin fallback) |
| Pareja | `ftp-user` y `ftp-password` forman una credencial lógica pero **sus números no tienen que coincidir** (p. ej. usuario `3` + contraseña `8` es válido): la pareja se aprueba como par |
| Entorno | solo producción: `development` está bloqueado (A-21) y el nombre de las variables es el que lee el backend (`FTP_USER`, `FTP_PASSWORD`) |

Sintaxis generada para Cloud Run (`gcloud run deploy --set-secrets VAR=SECRETO:VERSION`):

```text
FTP_USER=ftp-user:<versión>,FTP_PASSWORD=ftp-password:<versión>
```

Nunca `--set-env-vars FTP_PASSWORD=<valor>`: los valores no pasan por la línea de comandos, ni por YAML, ni por Dockerfiles, ni por
el CI. Las imágenes y los workflows no contienen `FTP_USER`/`FTP_PASSWORD` (una prueba lo verifica).

## Validación solo con metadata

El despliegue consulta `GET …/secrets/<secreto>/versions/<n>` (nombre y `state`). **No** usa `versions access` / `:access` ni
`access_secret_version`: no hace falta leer el valor para saber si la versión existe y está habilitada, y el script ni
siquiera contiene esa llamada (una prueba lo verifica, y otra usa una API que falla de inmediato si se intenta leer un payload).
El dry-run muestra, por secreto: versión, `exists`, `enabled` y `payload accessed: no`.

## Procedimiento (despliegue)

1. Listar versiones (metadata): `gcloud secrets versions list ftp-user` y `… ftp-password`.
2. Elegir una versión **ENABLED** de cada secreto y confirmar con `gcloud secrets versions describe <n> --secret=<secreto>`.
3. Dry-run: `python scripts/deploy_cloud_run.py --region <R> --image <digest> --max-instances <N> … --ftp-user-secret-version <a> --ftp-password-secret-version <b>`;
   comprobar `exists: yes | enabled: yes`.
4. Desplegar con `--apply` (nueva revisión, sin tráfico si el servicio ya existe), hacer QA y mover tráfico (`docs/cloud-run-seguridad.md`).
5. Verificar con `gcloud run services describe` que la revisión referencia exactamente esos números.

## Rollback

```text
Revisión N   : ftp-user:3  + ftp-password:7
Revisión N+1 : ftp-user:3  + ftp-password:8      (si falla…)
Rollback     : tráfico → revisión N  (sigue usando 3 + 7; no se resuelve ningún alias otra vez)
```

El rollback reutiliza la configuración de la revisión anterior (o su digest), nunca resuelve `latest`. Por eso la versión anterior
debe **seguir ENABLED** durante la ventana de rollback.

## Rotación futura (no se ejecuta en A-27)

1. Crear la versión nueva del secreto.
2. **No** usar `latest` como mecanismo de despliegue.
3. Validar por metadata que la nueva versión está ENABLED.
4. Desplegar una revisión nueva apuntando al número.
5. QA.
6. Mover tráfico.
7. Mantener la versión anterior durante la ventana de rollback.
8. Solo después, evaluar `disable` (y mucho más tarde `destroy`), tras revisar consumidores.

Cloud Run crea revisiones inmutables de configuración: cambiar una versión de secreto implica una **revisión nueva**; no se
actualiza una existente.

## Estado verificado (metadata, 2026-10-22)

| Secreto | Versiones | ENABLED | Usado por Catalog Manager |
|---|---|---|---|
| `ftp-user` | 1 (2026-10-17) | 1 | sí (futuro runtime) |
| `ftp-password` | 1 (2026-10-17) | 1 | sí (futuro runtime) |
| `credenciales-json` | 1 (2024-09-21) | 1 | **no**: ninguna referencia en scripts, workflows, Dockerfiles, backend ni plantillas |

Consumidores revisados (solo metadata): ningún servicio de Cloud Run del proyecto referencia secretos de Secret Manager ni
las funciones de Cloud Functions listadas; no se observaron otros consumidores de `ftp-*`, pero la credencial FTPS puede ser
compartida fuera de GCP (A-05) y no se asumió que Catalog Manager sea el único consumidor. No se modificó ningún servicio ajeno.
Referencias operativas a `latest` en el repositorio: 3 (plantillas del runbook y del plan, y verificaciones de acceso del Owner),
corregidas a versión numérica; ya no queda ninguna (una prueba recorre scripts, workflows, Dockerfiles y docs).

## IAM de la runtime SA

`catalog-manager-api@…` tiene `roles/secretmanager.secretAccessor` con la condición
`resource.name.startsWith("projects/<número>/secrets/ftp-")` (sigue presente; A-27 no la modifica) y **ningún** binding directo
sobre `credenciales-json`. Solo lectura del valor en runtime: no puede crear, deshabilitar ni destruir versiones ni administrar
secretos. No se tocó IAM (A-04 sigue CORREGIDO; cualquier permiso que falte se reporta a A-12/A-04, nunca se amplía).

## Dependencias

| Dependencia | Efecto |
|---|---|
| A-05 | la credencial FTPS actual sigue siendo la amplia; la cuenta exclusiva y su contraseña única se crearán allí. A-27 solo define cómo consumir la versión creada; **no se rotó ni se creó ninguna versión** |
| A-22 | el CD (bloqueado) recibirá los números de versión como variables del entorno de despliegue (no son secretos); no se creó ninguna configuración de GitHub |
| A-26 | todo despliegue pasa por `deploy_cloud_run.py`; sin Cloud Run real no hay QA de runtime |
| A-21 | DEV no consume estos secretos |

## Qué NO hace A-27

No rota ni crea secretos o versiones, no deshabilita ni destruye versiones antiguas (pueden hacer falta para rollback), no cambia
IAM, no cambia otros servicios y no lee valores.

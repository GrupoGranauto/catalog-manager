# Revocación de tokens (A-31)

Fila del plan: *"Revocación inmediata de tokens (`check_revoked`) — CA-5"*; riesgo: ventana de 1 h tras una baja. Estado: **permiso efectivo de la identidad de runtime NO demostrado** (el allow de `roles/viewer` está observado). El código tiene tres modos (`off`, `observe`, `enforce`); producción está en `off`. `observe` permite demostrar el permiso y medir la latencia sin bloquear a nadie; la activación de `enforce` espera esa evidencia.

> **Registro del 2026-10-29 (Railway): `TOKEN_REVOCATION_CHECK=off`.** Railway ya no se utiliza y el proyecto fue eliminado. La producción actual corre en **Coolify**; el valor actual de `TOKEN_REVOCATION_CHECK` en producción permanece **NOT VERIFIED** en este documento. En ese registro el backend lo advertía al arrancar. Es el pendiente **A-31**: no es un error de deployment y **no se activó al desplegar** (el permiso `firebaseauth.users.get` de la cuenta de runtime no está demostrado con su identidad real; ver «Evidencia IAM»). Se trata como tarea separada; ver `docs/runbook-despliegue.md`, apartado 6.

> **Actualización (registro operativo, 18-12-2026): producción está en `TOKEN_REVOCATION_CHECK=observe`;** `enforce` sigue sin autorizar. El párrafo siguiente es el registro anterior.
>
> **Estado al 2026-11-21 (Coolify): `TOKEN_REVOCATION_CHECK=off`.** Verificado por el aviso de arranque del contenedor desplegado («TOKEN_REVOCATION_CHECK=off en produccion…»), que solo se emite en producción con la revocación apagada. La producción corre en Coolify; las referencias a Railway de este documento son registros históricos del 2026-10-29.

## Flujo real

```text
Google (cuenta @grupogranauto.mx)
  ↓ signInWithPopup (único proveedor permitido, A-03)
Firebase Auth en el navegador  → ID token (JWT, 1 h) + refresh token (se queda en el SDK de Firebase del navegador)
  ↓ authFetch / AuthContext: Authorization: Bearer <ID token>        (el refresh token NO se envía al backend ni se guarda)
  ↓ además, cookie httpOnly "session" (1 h) con el mismo ID token para las páginas de servidor (Next.js)
Backend: get_current_user
  1. forma del bearer y tamaño                                  → 401
  2. A-15: bloqueo por IP con muchos fallos (429)
  3. user_cache (60 s por token): si hay acierto, se salta lo siguiente
  4. verify_token  (OFFLINE): firma contra los certificados de Google, exp/iat, aud = proyecto, iss = securetoken.google.com/<proyecto>, sub
  5. validate_identity: proveedor google.com, email_verified, dominio permitido
  6. check_revocation (ONLINE, A-31): usuario existe, no está deshabilitado, iat ≥ validSince      ← nuevo
  7. usuario registrado y activo en `usuarios` (BigQuery)       → 403 si no
  8. roles (`usuario_organizacion`) → A-17 autoriza cada ruta
```

Claims usados (nombres, sin valores): `iss`, `aud`, `sub` (uid), `iat`, `auth_time`, `exp`, `email`, `email_verified`, `firebase.sign_in_provider`. Vida del ID token: 1 hora.
Nunca se imprimen ni se guardan tokens (logs, auditoría A-16, errores A-10).

## Validación offline y online

| Control | Dónde | Red | Qué detecta |
|---|---|---|---|
| firma, `exp`, `aud`, `iss`, `sub` | `verify_token` | no (certificados con caché HTTP) | token falso, vencido o de otro proyecto → 401 |
| proveedor, `email_verified`, dominio | `validate_identity` | no | 401 / 403 |
| revocación de sesión, cuenta deshabilitada, cuenta eliminada | `check_revocation` | **sí** (Identity Toolkit `accounts:lookup`) | un token **bueno** de una sesión dada de baja |
| usuario local inactivo, roles | BigQuery | sí | baja local; A-17 |

Un ID token es un JWT sin estado: sin la consulta online, un token robado o de una cuenta dada de baja sigue siendo válido hasta `exp` (hasta 1 h).

## Modos de `TOKEN_REVOCATION_CHECK`

| Modo | Consulta a Identity Toolkit | Efecto sobre la autenticación | Uso |
|---|---|---|---|
| `off` (por defecto) | **No** (ninguna llamada, ninguna latencia añadida) | Solo validación offline | Estado actual de producción |
| `observe` | **Sí**, la misma que `enforce` (misma URL, cuerpo, timeout y reglas) | **Nunca bloquea**: continúa siempre; registra una línea JSON con `mode`, `result` y `latency_ms` | Demostrar el permiso efectivo y medir la latencia reales antes de `enforce` |
| `enforce` | **Sí** | Bloqueante: 401 uniforme si revocada, deshabilitada o eliminada; 503 si el proveedor no responde (falla cerrada) | Protección efectiva |

Cualquier otro valor (`on`, `true`, `1`, `0`, `OBSERVE`, `ENFORCE`, `shadow`, vacío...) hace que el backend **no arranque**: nunca queda «desactivado» en silencio.

**`observe` solo vuelve no bloqueante la comprobación remota.** Los controles locales siguen igual: firma, `exp`, `aud`, `iss`, proveedor Google, correo verificado, dominio, usuario registrado y `activo = true`, roles y autorización por ruta. Un error de la propia comprobación (timeout, permisos, red, credenciales, respuesta ilegible, error inesperado) jamás produce 401, 403 ni 503: la identidad se resuelve igual que con `off`.

### Telemetría de `observe`

Una línea JSON por consulta, en el logger `app.services.token_revocation` (INFO si `ok`, WARNING en cualquier otro resultado):

```json
{"event":"token_revocation_observe","latency_ms":212.4,"mode":"observe","result":"ok"}
```

`http_status` se añade solo cuando el proveedor respondió con un código distinto de 200. Nunca se registra el token, el correo, el uid, credenciales ni cabeceras. La latencia usa reloj monotónico y cubre la consulta completa.

| `result` | Significado (categoría estable) | Qué habría hecho `enforce` |
|---|---|---|
| `ok` | Sesión vigente | permitir |
| `would_reject_revoked` | `iat` < `validSince` (sesión revocada) | 401 |
| `would_reject_disabled` | Cuenta de Firebase deshabilitada | 401 |
| `would_reject_not_found` | Cuenta de Firebase inexistente | 401 |
| `would_reject_invalid_claims` | Sin `sub` o `iat` utilizables | 401 |
| `timeout` | `requests.Timeout` (por defecto 3 s) | 503 |
| `credentials_error` | Credenciales ausentes o no refrescables (`GoogleAuthError`, llave inválida) | 503 (500 si la llave es inválida: ver nota) |
| `network_error` | Otro error de red o de E/S | 503 |
| `permission_error` | El proveedor respondió 401 o 403 (permiso insuficiente) | 503 |
| `remote_error` | El proveedor respondió otro código distinto de 200 | 503 |
| `invalid_response` | Respuesta o `validSince` ilegibles | 503 |
| `unexpected_error` | Excepción no prevista (solo el tipo queda en el log) | (no aplica) |

Nota: con `enforce`, una llave de cuenta de servicio inválida (`CredentialsError`) no se traduce a 503 sino a un error interno 500; sigue siendo falla cerrada (no hay acceso) y no se modificó en este bloque.

Para agregar después: cuántas verificaciones (líneas), cuántas `ok`, cuántas `would_reject_*`, cuántos errores por categoría y la distribución de `latency_ms`.

### Caché y costo (idéntico para `observe` y `enforce`)

La consulta ocurre en el camino de «cache miss» de `resolve_current_user`: clave = SHA-256 del token, TTL = 60 s (nunca más allá de `exp`), por instancia. Con `observe` el resultado de la identidad se cachea igual que con `off` (incluso si la comprobación remota falló), por lo que hay como máximo **una consulta por token cada 60 s por instancia**, no por petición. La consulta es **síncrona** (sin hilos ni tareas en segundo plano): en un fallo del proveedor, la petición cuyo token no estaba en caché espera como máximo el timeout (3 s). La latencia real de Identity Toolkit sigue **NOT VERIFIED** hasta el rollout.

### Rollout futuro (NO ejecutado; se decide en un bloque posterior)

1. Publicar el código con `TOKEN_REVOCATION_CHECK=off` (comportamiento actual intacto).
2. Pasar a `observe` (cambio de variable en Coolify y nuevo deployment de la API) y revisar la telemetría durante una ventana suficiente para cubrir el uso normal y las renovaciones de token. La duración la decide el bloque de rollout; no es un requisito técnico fijo.
3. Si `permission_error`, `credentials_error`, `timeout` y `remote_error` son cero o aceptables y la latencia es razonable, pasar a `enforce` y hacer un QA con una cuenta de pruebas no privilegiada (revocar sus sesiones y comprobar 401 en ≤ 60 s).

**Rollback:** poner `TOKEN_REVOCATION_CHECK=off` y redesplegar la API. No hace falta revertir código. Aplica igual desde `observe` o `enforce`.

## Mecanismo de revocación (A-31)

Reproduce `verify_id_token(check_revoked=True)` del Admin SDK de Firebase (semántica verificada en su código fuente):

1. `accounts:lookup` por `localId` = `sub` del token.
2. Sin usuario (cuenta eliminada) → rechazo. `disabled` → rechazo.
3. `iat` del token < `validSince` (`tokensValidAfterTime`, que fija `revokeRefreshTokens`) → rechazo. Un token emitido **después** (nueva autenticación) pasa: no hay lista negra por uid.

No se agrega `firebase-admin`: la consulta usa `google-auth` (ya fijado) con la **misma credencial que BigQuery** (`load_credentials`): en producción (Coolify), la llave de `GOOGLE_SERVICE_ACCOUNT_JSON`;
en desarrollo, ADC. El módulo no lee ni parsea llaves por sí mismo, no usa `GOOGLE_APPLICATION_CREDENTIALS` a un archivo ni `credenciales-json` de Secret Manager. El módulo es `app/services/token_revocation.py`.

### Activación

- Variables: `TOKEN_REVOCATION_CHECK` = `off` (por defecto) | `observe` | `enforce` (otro valor impide arrancar) y `TOKEN_REVOCATION_TIMEOUT_SECONDS` (3 por defecto, máximo 10).
  **Los valores que consultan al proveedor son `observe` y `enforce`**: `on`, `true`, `1`, `0`, `ENFORCE`, `OBSERVE` o vacío **no existen** y hacen que el backend no arranque (probado), nunca quedan como "apagado" en silencio.
- Permiso: la identidad que consulta necesita `firebaseauth.users.get`. En producción es la cuenta de servicio de la llave de `GOOGLE_SERVICE_ACCOUNT_JSON` (`autoinsights@base-maestra-gn.iam.gserviceaccount.com`), que **ya tiene un allow a nivel
  proyecto mediante el rol básico `roles/viewer`, el cual incluye `firebaseauth.users.get`** (sin condición IAM; ver «Evidencia IAM»). **No se debe conceder `roles/firebaseauth.viewer` automáticamente** mientras el permiso ya esté cubierto por `roles/viewer`;
  nunca Editor/Owner/Firebase Admin. En desarrollo local se usan las credenciales de usuario ADC (`gcloud auth application-default login` con una cuenta que tenga el permiso).
- Orden recomendado al desplegar: demostrar el permiso con la identidad real → probar con `enforce` en DEV → activar en producción. Sin el permiso, `enforce` rechaza **todo** acceso protegido con 503 (falla cerrada); `off` mantiene el comportamiento anterior.
- Con `off` en producción el arranque deja una advertencia en el log.

### Comportamiento ante fallos (falla cerrada)

Credenciales ausentes, permiso denegado, timeout, error de red, 4xx/5xx del proveedor, respuesta ilegible o `validSince` ilegible → **503** `Servicio de autenticacion no disponible`, sin detalles. El fallo no se
cachea (el siguiente intento vuelve a consultar). `/health` y `/` no usan este camino y siguen respondiendo.

### Costo, caché y retraso máximo

- La consulta ocurre en el camino de «cache miss» de `resolve_current_user`: **una vez por token cada 60 s por instancia**, no por dependencia ni por petición (probado: 5 resoluciones → 1 consulta).
- No hay caché nueva. La clave del caché de identidad es el SHA-256 del token (nunca el token en claro).
- Los tokens inválidos (firma, `exp`, `aud`, `iss`, dominio, proveedor) se rechazan **antes** de consultar al proveedor, y A-15 bloquea por IP los fallos repetidos: un atacante sin un token firmado por Google no puede provocar consultas.
  Un token válido genera como máximo una consulta por minuto y por instancia (puede haber varias en paralelo si llegan peticiones simultáneas con un token sin caché).
- **Retraso máximo de revocación: 60 s** (TTL del caché de identidad) en cada instancia; tras una baja, una instancia sin ese token en caché la ve de inmediato, y una que lo tenga la ve a más tardar 60 s después. No requiere invalidación
  entre instancias (probado con dos cachés). El cliente de Firebase además deja de poder renovar el token al revocar.

## Validación local (2026-10-29) y plan de activación (NO ejecutado)

**Estado: A-31 BLOQUEADO (no fallido): la implementación funciona localmente; falta evidencia IAM efectiva. Producción sigue en `off`.**

| `TOKEN_REVOCATION_CHECK` | Valor |
|---|---|
| Tipo | `Literal["off", "enforce"]` |
| Por defecto | `off` |
| Producción hoy | `off` |
| Valor que activa | `enforce` |

- **Semántica contrastada** con el código del Admin SDK (`firebase-admin-python`, `_check_jwt_revoked_or_disabled`): consulta el usuario; `disabled` → `UserDisabledError`; `iat * 1000 < tokens_valid_after_timestamp` →
  `RevokedIdTokenError`. `token_revocation.py` aplica lo mismo (más: cuenta inexistente → rechazo). Expirado, firma inválida y malformado ya se rechazan **offline** con `off` y con `enforce` (401); el fallo al traer los certificados
  de Google es 503; un fallo del proveedor de revocación es 503 (falla cerrada, sin ruta de "reintentar sin revisar").
- **Cobertura** (`tests/test_token_revocation.py`): la matriz de 10 casos con `off` y `enforce` a nivel servicio y a nivel `GET /auth/me` por ASGI (200, 401 uniforme, 503 genérico, nunca 500, sin detalles de Firebase),
  el parseo de `TOKEN_REVOCATION_CHECK` desde el entorno y que el aviso de producción aparece con `off` y desaparece con `enforce`.
- **Latencia y costo**: con `enforce`, una consulta a Identity Toolkit (timeout 3 s) por token y por 60 s y por instancia; no hay caché nueva. Retraso máximo de revocación: 60 s.

### Evidencia IAM (2026-10-29, solo lectura, con `bdccenter@grupogranauto.mx`)

| Comprobación | Resultado |
|---|---|
| Service account del runtime | `autoinsights@base-maestra-gn.iam.gserviceaccount.com` (única cuenta aceptada por `gcp_credentials.ALLOWED_SERVICE_ACCOUNTS`) |
| Bindings a nivel proyecto de esa cuenta | 12 roles, **ninguno con condición IAM**; entre ellos `roles/viewer` |
| `roles/viewer` incluye `firebaseauth.users.get` | **SÍ** (`gcloud iam roles describe`); los otros 11 roles no incluyen ningún permiso `firebaseauth.*` |
| Deny policies visibles (proyecto y organización) | ninguna |
| Policy Troubleshooter | **no se ejecutó**: `policytroubleshooter.googleapis.com` está deshabilitado en `base-maestra-gn` y no se habilitó (decisión: no cambiar el proyecto compartido) |
| Política IAM de la organización (`754725890456`) | **no visible** para `bdccenter` (herencia, grupos y Principal Access Boundary sin analizar) |
| Impersonación de la cuenta desde `bdccenter` | `PERMISSION_DENIED` (no se concedió ningún permiso para forzarlo) |
| Sonda `accounts:lookup` dentro del contenedor de producción (registro histórico de Railway) | **No ejecutada**: Railway SSH exige confiar en la huella de `ssh.railway.com` y Railway no publica una huella verificable por un canal oficial |

Estado del permiso efectivo: **UNKNOWN** — el allow a nivel proyecto está **observado**, pero el acceso **efectivo** de la identidad de runtime **no está demostrado**. Ninguna consulta llegó a Identity Toolkit.

**Evidencia externa pendiente (única):** un administrador con visibilidad suficiente de IAM debe confirmar que `autoinsights@base-maestra-gn.iam.gserviceaccount.com` tiene acceso **efectivo** a `firebaseauth.users.get` en `base-maestra-gn`. Basta una de estas:
(1) Policy Troubleshooter efectivo, (2) revisión completa de allow + deny + herencia de la organización, o (3) un `accounts:lookup` de solo lectura ejecutado directamente con esa identidad por un administrador autorizado. No se pide conceder permisos: primero se confirma el acceso efectivo.
Mientras tanto **no activar `enforce`**.

**Requisitos antes de activar (pendientes, no se hicieron):**

1. **Permiso IAM efectivo, aún NO demostrado**: `firebaseauth.users.get` para la cuenta de servicio de la llave de `GOOGLE_SERVICE_ACCOUNT_JSON`. Hay evidencia de un allow (ver «Evidencia IAM»), pero la evaluación efectiva con la identidad real sigue
   **INCONCLUSA**. Sin el permiso efectivo, `enforce` deja a **todos** los usuarios con 503. Es la misma cuenta que usa BigQuery en producción (Coolify): cualquier concesión la afecta también y se decide por separado.
2. **Valor correcto**: `TOKEN_REVOCATION_CHECK=enforce` (no `on`).
3. **QA controlado** con una cuenta de pruebas explícita (nunca `bdccenter`, `gduran` ni un SUPER_ADMIN): revocar sus sesiones y comprobar 401 en ≤ 60 s. Fase aparte.
4. **Activación** por el flujo del runbook (`docs/runbook-despliegue.md`): cambio de variable staged → revisar → aplicar → un deployment → esperar `SUCCESS` → smoke autenticado.

**Rollback de la activación:** volver `TOKEN_REVOCATION_CHECK` a `off` (cambio de variable independiente, un deployment nuevo, `SUCCESS` y smoke). No depender del rollback de deployment para esta variable
(ver `docs/runbook-despliegue.md`, apartado 8, caso B). Señal de que hay que revertir: 503 `Servicio de autenticacion no disponible` generalizados tras activar (permiso o credencial) o latencia anómala en `/auth/me`.

## Casos

| Caso | Resultado | Detalle |
|---|---|---|
| Token vencido / firma inválida / `aud` o `iss` incorrectos | 401 | offline, sin consulta al proveedor ni a BigQuery (A-02, `test_auth_security.py`) |
| Proveedor distinto de Google, correo no verificado | 401 | A-02 |
| Dominio no permitido | 403 | A-02; el dominio se vuelve a comprobar con cada token nuevo, no solo en Firebase |
| Usuario local `activo = false` | 403 | efecto inmediato en instancias sin caché; **máx. 60 s** en las que ya lo tengan; el rechazo no se cachea |
| Rol revocado (A-17) | autorización del lado del servidor | misma ventana de 60 s entre instancias; en la instancia que hace el cambio se invalida el caché |
| Sesión revocada (`revokeRefreshTokens`) | 401 con `enforce` | máx. 60 s; sin `enforce`, hasta `exp` (≤ 1 h) |
| Cuenta de Firebase deshabilitada | 401 con `enforce` | el JWT sigue siendo válido offline; solo la consulta lo detecta |
| Cuenta eliminada en Firebase | 401 con `enforce` | no se crea ningún usuario (A-02) |
| Proveedor no responde | 503 | falla cerrada |
| Nueva autenticación tras revocar | acepta | `iat` ≥ `validSince` |

Semántica HTTP: token inválido, vencido, revocado, deshabilitado o eliminado → **401** `Token de autenticacion no valido` (igual para todos, sin decir cuál); autenticado sin permiso o fuera del dominio → **403**; proveedor caído → **503**.
Los 401 siguen contando para el bloqueo por IP de A-15 y no se auditan (no se llena BigQuery con tokens inválidos).

## Logout ≠ revocación

`signOut()` del navegador (botón de `UserBadge`) cierra la sesión **de ese navegador**: borra el estado local del SDK y, vía `onIdTokenChanged(null)`, la cookie `session`. **No revoca el ID token**
(sigue siendo válido hasta `exp`, p. ej. si se copió antes) **ni los refresh tokens**, ni cierra otras sesiones del usuario. La invalidación real de un token robado es la consulta de revocación (con `enforce`) o la baja local.
No se agrega «cerrar todas las sesiones» ni un endpoint nuevo de revocación: A-31 solo exige detectar la revocación; iniciarla se hace desde Firebase (ver runbook).

Frontend (cambio A-31): si el backend responde **401**, `AuthContext` (`/auth/me`) y `authFetch` cierran la sesión local con `signOut`, lo que limpia la cookie y envía a `/login`. `signOut` no vuelve a llamar al backend: no hay bucle de refresco.
El refresh token nunca se envía al backend.

## Runbook: cuenta comprometida

1. **Desactivar al usuario en Catalog Manager** (`usuarios.activo = false`): bloquea de inmediato en las instancias sin caché y a más tardar en 60 s en las demás, aunque su token siga siendo válido. Quitar también sus roles si procede.
2. **Revocar las sesiones en el proveedor** (Admin SDK `revoke_refresh_tokens(uid)` o consola de Firebase/Identity Platform; si hace falta, deshabilitar la cuenta de Firebase). Con `enforce` activo los tokens ya emitidos se rechazan en ≤ 60 s;
   sin `enforce`, la baja local del paso 1 es la única barrera efectiva. Quién lo ejecuta: un administrador con permisos de Firebase Auth (no se automatiza ni se expone una ruta).
3. **Verificar**: una petición con la sesión comprometida debe dar 401/403; la persona legítima, tras volver a iniciar sesión, accede si sigue activa.
4. **Revisar auditoría** (A-16): acciones recientes del usuario, exportaciones y subidas.
5. **Reactivar** (`activo = true`, roles) solo cuando sea seguro y tras una nueva autenticación.
No incluir credenciales ni tokens en tickets o chats.

## Límites

- `TOKEN_REVOCATION_CHECK` está en `off` (ni `observe` ni `enforce` aplicados) y el permiso `firebaseauth.users.get` no está demostrado con la identidad real: sin `enforce` solo hay validación offline + baja local (≤ 60 s). **Por eso A-31 queda PARCIAL (bloqueado hasta demostrar el permiso).**
- No se probó contra cuentas reales (no se revocó ni deshabilitó ninguna): las pruebas usan dobles del proveedor y siguen la semántica del Admin SDK.
- La consulta no es instantánea: hasta 60 s por instancia (decisión de costo y disponibilidad; una consulta por petición añadiría latencia y una dependencia externa en cada endpoint).
- El ID token también viaja en la cookie `session` (httpOnly, 1 h) para las páginas de servidor; revocar el token invalida también esa cookie.
- Fuera de alcance: A-32 (auditoría append-only), A-30 (políticas de negocio), A-05.

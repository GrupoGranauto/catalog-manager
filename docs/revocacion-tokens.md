# Revocación de tokens (A-31)

Fila del plan: *"Revocación inmediata de tokens (`check_revoked`) — CA-5"*; riesgo: ventana de 1 h tras una baja. Estado: **PARCIAL**: el código está listo,
probado y apagado por defecto; falta activarlo (permiso IAM para la cuenta de runtime + `TOKEN_REVOCATION_CHECK=enforce`).

> **Producción (Railway) hoy: `TOKEN_REVOCATION_CHECK=off`.** El backend lo advierte al arrancar. Es el pendiente **A-31**: no es un error de deployment y **no se activó al desplegar** (la cuenta de runtime de Railway no tiene `roles/firebaseauth.viewer`). Se trata como tarea separada; ver `docs/runbook-despliegue.md`, apartado 6.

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

## Mecanismo de revocación (A-31)

Reproduce `verify_id_token(check_revoked=True)` del Admin SDK de Firebase (semántica verificada en su código fuente):

1. `accounts:lookup` por `localId` = `sub` del token.
2. Sin usuario (cuenta eliminada) → rechazo. `disabled` → rechazo.
3. `iat` del token < `validSince` (`tokensValidAfterTime`, que fija `revokeRefreshTokens`) → rechazo. Un token emitido **después** (nueva autenticación) pasa: no hay lista negra por uid.

No se agrega `firebase-admin`: la consulta usa `google-auth` (ya fijado) con ADC. **Sin llaves JSON**: ni `GOOGLE_APPLICATION_CREDENTIALS` a un archivo, ni `credenciales-json`
(A-04/A-26/A-27). El módulo es `app/services/token_revocation.py`.

### Activación

- Variables: `TOKEN_REVOCATION_CHECK` = `off` (por defecto) | `enforce` (otro valor impide arrancar) y `TOKEN_REVOCATION_TIMEOUT_SECONDS` (3 por defecto, máximo 10).
- Permiso: la identidad ADC necesita `firebaseauth.users.get` → rol predefinido **`roles/firebaseauth.viewer`** (solo lectura de usuarios de Firebase Auth). **No se concedió** en A-31 (cero cambios IAM). Hacerlo con
  `bdccenter@grupogranauto.mx`, sobre el proyecto, a la **cuenta de servicio de runtime de Catalog Manager** (A-26) y nunca a Editor/Owner/Firebase Admin.
  En desarrollo local usa las credenciales de usuario ADC (`gcloud auth application-default login` con una cuenta que tenga el permiso).
- Orden recomendado al desplegar: conceder el rol → probar con `enforce` en DEV → activar en producción. Sin el permiso, `enforce` rechaza **todo** acceso protegido con 503 (falla cerrada); `off` mantiene el comportamiento anterior.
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

- `TOKEN_REVOCATION_CHECK=enforce` y el rol `roles/firebaseauth.viewer` no están aplicados: sin ellos solo hay validación offline + baja local (≤ 60 s). **Por eso A-31 queda PARCIAL.**
- No se probó contra cuentas reales (no se revocó ni deshabilitó ninguna): las pruebas usan dobles del proveedor y siguen la semántica del Admin SDK.
- La consulta no es instantánea: hasta 60 s por instancia (decisión de costo y disponibilidad; una consulta por petición añadiría latencia y una dependencia externa en cada endpoint).
- El ID token también viaja en la cookie `session` (httpOnly, 1 h) para las páginas de servidor; revocar el token invalida también esa cookie.
- Fuera de alcance: A-32 (auditoría append-only), A-30 (políticas de negocio), A-05.

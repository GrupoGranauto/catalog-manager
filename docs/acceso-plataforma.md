# Acceso efectivo a la plataforma

Una identidad correcta **no basta** para entrar a Catalog Manager. El dominio de correo solo dice que la cuenta es *elegible para autenticarse*; la autorización viene de Catalog Manager.

```text
Firebase válido (firma, exp, aud, iss, proveedor google.com, correo verificado)
  + dominio permitido
  + usuario registrado en catalog_manager.usuarios
  + usuario activo
  + acceso efectivo (SUPER_ADMIN; ADMIN en una organización activa; o VIEWER/EDITOR en una organización activa con ≥ 1 catálogo asignado)
  = ENTRA
```

Si cualquier condición falla, **no entra**. No se crean usuarios automáticamente (solo la fila de un SUPER_ADMIN de `SUPER_ADMIN_EMAILS`, como hasta ahora).

## Regla vigente

| Caso | Resultado |
|---|---|
| Token inválido, vencido, de otro proveedor o con correo no verificado | **401** |
| Dominio no permitido | 403 `ACCESS_NOT_AUTHORIZED` |
| Usuario inexistente | 403 `ACCESS_NOT_AUTHORIZED` (no se crea) |
| Usuario inactivo | 403 `ACCESS_NOT_AUTHORIZED` |
| Usuario activo con 0 organizaciones activas | 403 `ACCESS_NOT_AUTHORIZED` |
| Usuario activo con ADMIN en ≥ 1 organización activa | entra |
| Usuario activo con VIEWER/EDITOR en una organización activa **y** ≥ 1 catálogo activo asignado en ella | entra |
| Usuario activo con VIEWER/EDITOR pero **0 catálogos** efectivos | 403 `ACCESS_NOT_AUTHORIZED` |
| SUPER_ADMIN (lista `SUPER_ADMIN_EMAILS`) activo | entra, sin filas en `usuario_organizacion` |

Una organización dada de baja (`organizaciones.activo = FALSE`) **no** cuenta como acceso efectivo, aunque el vínculo del usuario siga activo. Por eso la consulta de roles (`AuthService.get_user_roles`) une `usuario_organizacion` con `organizaciones` y exige ambos `activo = TRUE`.

## Punto de control único

- Regla: `has_platform_access(user)` en `backend/app/services/platform_access.py`.
- Aplicación: `AuthService.resolve_current_user` (la dependencia `get_current_user` de **todas** las rutas protegidas) llama a `require_platform_access` **antes de cachear** al usuario. Ninguna ruta repite su propio `if not organizaciones`.
- `usuario_catalogo` ya se consulta (`AuthService.get_user_catalog_grants`): VIEWER/EDITOR necesitan además ≥ 1 catálogo efectivo en la organización; ADMIN y SUPER_ADMIN no. La condición vive solo en `_role_grants_access`. Ver `docs/acceso-catalogos.md`.

## Respuesta 403

```json
{ "detail": { "code": "ACCESS_NOT_AUTHORIZED", "message": "Tu cuenta no tiene acceso autorizado a Catalog Manager." } }
```

Es idéntica para dominio no permitido, usuario inexistente, inactivo, sin organizaciones o VIEWER/EDITOR sin catálogos: no revela cuál falló, ni proyecto, dataset, roles, SQL, FTP ni trazas. Un `403` de **recurso** conserva su propio formato y **no** lleva ese código (un catálogo no asignado responde `CATALOG_ACCESS_DENIED`; otra organización o un rol insuficiente, el texto `No tienes permiso para esta accion…`): el frontend solo saca al usuario de la aplicación ante `ACCESS_NOT_AUTHORIZED`.

## Frontend

- `AuthContext` espera la respuesta de `/auth/me` antes de montar nada. Con `ACCESS_NOT_AUTHORIZED` marca el acceso como denegado, cierra la sesión de Firebase (lo que limpia la cookie `session`) y deja al usuario en `/login` con el mensaje.
- `RequireAuth` solo monta `AppShell` (barra lateral, organizaciones, contenido) cuando el usuario está **autorizado**, no solo autenticado por Firebase.
- Las páginas renderizadas en el servidor (`apiGet`) redirigen a `/login?acceso=denegado` ante ese 403; así una URL directa (`/`, `/organizations/...`, `/roles`, auditoría) no carga datos antes del rechazo.
- `/login` solo redirige a `/` cuando el usuario está **autorizado**; un usuario autenticado por Firebase pero rechazado no provoca bucle `login → / → 403 → login`.
- Un 403 de recurso dentro de una sesión válida **no** cierra la sesión: las páginas del servidor redirigen a `/acceso-denegado`.

## Caché de identidad y revocación

- `user_cache` guarda el usuario resuelto **60 s** (nunca más allá del `exp` del token). Un usuario sin acceso efectivo **no se cachea**.
- `@invalidates_users` vacía esa caché al asignar o revocar roles. Con una sola réplica (al 2026-10-29 Railway corría con 1 réplica; Railway ya no se utiliza y el número de réplicas de la producción actual en Coolify es **NOT VERIFIED**), revocar la última organización de alguien surte efecto en su **siguiente petición** (probado: `test_revocar_la_ultima_organizacion_corta_el_acceso_en_la_siguiente_peticion`).
- **Limitación multi-réplica:** si el servicio pasa a varias réplicas, la invalidación es local a la instancia que atendió la revocación; las demás conservarían la identidad hasta 60 s. No se resuelve aquí una arquitectura distribuida: antes de escalar a más de una réplica hay que revisar este punto (los contadores de A-15 y la caché de A-17 ya exigen una sola réplica; `numReplicas: 1` era la configuración histórica de Railway).

## Usuarios actuales (2026-10-23)

6 usuarios activos con 1 vínculo ADMIN activo cada uno (6 organizaciones distintas): siguen entrando. 2 usuarios activos sin organización (`an***@gmail.com`, `bd***@gruponissauto.com.mx`) quedan bloqueados por autorización; además ninguno tiene un dominio hoy permitido.

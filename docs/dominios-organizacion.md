# Dominios de correo por organización

**Un dominio permitido nunca concede acceso automáticamente a Catalog Manager.**

Un dominio solo decide que una identidad de correo es **elegible** para autenticarse. La autorización sigue siendo la de siempre: usuario registrado y activo + organización + rol + catálogos asignados (VIEWER/EDITOR) + `has_platform_access` (ver `docs/acceso-plataforma.md` y `docs/acceso-catalogos.md`).

## Qué dominios se aceptan

```text
dominios elegibles = ALLOWED_EMAIL_DOMAINS (lista global, variable de entorno)
                     UNION
                     organizacion_dominios activos (de organizaciones activas)
```

- **Dominios globales:** `ALLOWED_EMAIL_DOMAINS` no cambia. Un correo de un dominio global no consulta la base.
- **Dominios de organización:** tabla existente `catalog_manager.organizacion_dominios` (sin cambios de esquema): `organizacion_dominio_id`, `organizacion_id`, `dominio`, `activo`, `principal`, `creado_por`, `fecha_creacion`, `fecha_actualizacion`.
- Un dominio puede estar a la vez en la lista global y en una organización (p. ej. como dominio principal de una organización): no se rompe nada ni se duplican efectos.
- Una organización **sin dominio** es válida: puede depender solo de la lista global. No se obliga a crear una fila por organización.
- La comparación es **exacta** del dominio completo: `sub.empresa.mx` o `malvadoempresa.mx` no coinciden con `empresa.mx`.
- **No** son los «Authorized domains» de Firebase: esos son dominios web del frontend (para el login con ventana emergente); estos son dominios de **correo**. Registrar un dominio aquí no cambia Firebase.

## Qué NO hace un dominio

- No asigna organización, rol ni catálogo.
- No crea usuarios (A-02: el inicio de sesión no auto-crea usuarios; la única excepción es la ya existente del SUPER_ADMIN de `SUPER_ADMIN_EMAILS`, sin cambios).
- No limita a qué organización puede pertenecer una persona: alguien de `@empresa.mx` puede recibir acceso a otra organización si un administrador se lo concede.
- No se infiere por el nombre de una organización: la configuración es explícita. Hoy `organizacion_dominios` está **vacía** y los tests nunca escriben en producción.

| Caso | Resultado |
|---|---|
| dominio global + acceso válido | entra |
| dominio de organización activo + acceso válido | entra |
| dominio de organización activo + usuario inexistente | 403 `ACCESS_NOT_AUTHORIZED` (no se crea) |
| dominio de organización activo + usuario activo sin organizaciones | 403 |
| dominio de organización activo + VIEWER/EDITOR sin catálogos | 403 |
| dominio desactivado (y no global) | 403 en la puerta del dominio, sin buscar al usuario |
| token inválido / correo no verificado | 401 (antes de mirar el dominio) |

Orden: token de Firebase → correo verificado → dominio elegible (global u organización) → usuario registrado → usuario activo → roles y catálogos → `has_platform_access`. Es `AuthService.validate_identity` quien llama a la función central `is_email_domain_allowed` (`backend/app/services/email_domains.py`); no hay otra copia de la regla. Si la consulta de dominios falla, el acceso no se concede (el error se propaga).

## Normalización y formato

`normalize_email_domain`: `trim`, minúsculas y sin `@` inicial. `@GrupoHuerpel.mx` y ` GRUPOHUERPEL.MX ` se guardan como `grupohuerpel.mx`. Nunca se almacena `@`, `http://`, `https://`, `/` ni espacios.

`validate_email_domain` acepta dominios con al menos un punto, etiquetas de letras, dígitos y guion (sin empezar ni terminar con guion), y TLD de letras (`empresa.mx`, `sub.empresa.com.mx`, `xn--…`); rechaza `usuario@empresa.mx`, `https://empresa.mx`, `empresa.mx/ruta`, `empresa`, `@`, vacío, espacios, IP y caracteres no ASCII (los dominios internacionalizados se guardan en punycode). **No hay consulta DNS.**

## Unicidad y principal

- Un mismo dominio **puede estar en varias organizaciones** (decisión del Owner, 30-12-2026); lo habitual es que cada una tenga uno solo, a menudo el mismo. Repetirlo en la misma organización: `409 DOMAIN_EXISTS`. Un dominio dado de baja se **reactiva** (no se crea una segunda fila). La comprobación es del backend (BigQuery no tiene restricciones): verificar y luego escribir; no es atómica entre peticiones simultáneas, pero solo SUPER_ADMIN escribe.
- Una organización puede tener varios dominios activos y **como máximo un principal**. El primer dominio queda como principal; al marcar otro, primero se quita el anterior y después se marca el nuevo (un fallo a medias deja cero principales, nunca dos). Un dominio inactivo no puede ser principal, y desactivar el principal lo deja de ser.

## Quién puede qué

| Perfil | Leer dominios | Crear / modificar / desactivar |
|---|---|---|
| SUPER_ADMIN | todos (activos e inactivos) | sí |
| ADMIN de esa organización | solo los **activos**, solo lectura | **no** (403) |
| ADMIN de otra organización | 403 | 403 |
| VIEWER / EDITOR | 403 | 403 |

Un ADMIN no puede agregar `otrodominio.com`: el dominio afecta al perímetro de autenticación, por eso solo lo administra SUPER_ADMIN.

## API

| Ruta | Acción |
|---|---|
| `GET /organizations/{id}/domains` | lista (`domain_id`, `dominio`, `activo`, `principal`; sin infraestructura) |
| `POST /organizations/{id}/domains` | crea (`dominio`, `principal` opcional); reactiva uno dado de baja |
| `PUT /organizations/{id}/domains/{domain_id}` | cambia `dominio`, `activo` y/o `principal` |
| `DELETE /organizations/{id}/domains/{domain_id}` | **baja lógica** (`activo = FALSE`; nunca borrado físico) |

Desactivar un dominio **no** borra usuarios, roles ni catálogos: las personas con ese dominio dejan de poder autenticarse (si no existe otra regla global que lo permita) y reactivar el dominio restaura la elegibilidad sin reconstruir permisos.

## Caché

La lista de dominios **no se cachea** (se consulta solo cuando el dominio del correo no está en la lista global y la identidad no está en la caché de 60 s). Aun así, cada alta, cambio, activación, desactivación o cambio de principal vacía la caché de identidad (`invalidate_user_access`), para que un dominio desactivado deje de aceptarse en el siguiente request y no hasta 60 s después. Es local a la instancia (al 2026-10-29 Railway corría con 1 réplica; Railway ya no se utiliza y el número de réplicas de la producción actual en Coolify es **NOT VERIFIED**); misma limitación que `docs/acceso-catalogos.md`.

## Auditoría

`ORG_DOMAIN_CREATED`, `ORG_DOMAIN_UPDATED` (con el dominio anterior), `ORG_DOMAIN_DISABLED`, `ORG_DOMAIN_ENABLED` y `ORG_DOMAIN_PRIMARY_CHANGED`: actor, organización, dominio, acción y fecha. Nunca tokens.

## Interfaz

La página de organización tiene la sección **Dominio de correo** (solo para quien recibe la metadata administrativa de esa organización): el ADMIN ve `@dominio` en solo lectura; SUPER_ADMIN ve además la lista con estado y principal, y puede agregar, editar, marcar como principal y desactivar. VIEWER y EDITOR no la ven ni tienen controles. La autorización real es siempre del backend.

## Operación inicial

El primer dominio (por ejemplo, el de Huerpel) **no se configura automáticamente**: se hará a mano, con autorización explícita, después de desplegar. Las pruebas automáticas nunca escriben en producción.

# Acceso por catálogo

Segundo nivel de autorización de Catalog Manager (sobre A-17, que decide por organización):

```text
USUARIO  →  ORGANIZACIÓN (rol)  →  CATÁLOGO
```

**Un permiso de catálogo nunca sustituye un rol de organización.** Una asignación de catálogo por sí sola no concede nada: primero debe existir el vínculo activo del usuario con la organización, con rol VIEWER o EDITOR.

## Quién ve qué

| Perfil | Organizaciones | Catálogos | Operaciones |
|---|---|---|---|
| SUPER_ADMIN | todas | todos | todas (modelo especial: `SUPER_ADMIN_EMAILS`, sin filas en las tablas de acceso) |
| ADMIN | solo donde es ADMIN (activo) | **todos** los de esas organizaciones, sin asignaciones | los de su rol (leer, escribir, importar, campos, gestión del catálogo) |
| VIEWER | donde tiene vínculo activo **y** ≥ 1 catálogo asignado | **solo** los asignados | solo lectura y exportación |
| EDITOR | donde tiene vínculo activo **y** ≥ 1 catálogo asignado | **solo** los asignados | las de EDITOR (leer, crear, editar, borrar registros, importar, imágenes) |

La matriz de permisos por rol (`ROLE_PERMISSIONS`) **no cambió**; el catálogo solo la limita.

## Tablas

- `usuario_organizacion`: organización + rol (VIEWER, EDITOR, ADMIN) de cada usuario.
- `usuario_catalogo`: catálogos asignados a un VIEWER/EDITOR dentro de una organización (`usuario_id`, `organizacion_id`, `catalogo_id`, `activo`). No guarda rol. La combinación usuario + organización + catálogo es **única lógicamente**: los duplicados no amplían permisos (la consulta usa `DISTINCT`).
- Hoy `usuario_catalogo` está **vacía** a propósito: todos los accesos productivos son ADMIN/SUPER_ADMIN, que no la necesitan. Las asignaciones se crean y revocan desde la pantalla **Accesos** (`/accesos`, API `/access`; ver `docs/administracion-accesos.md`).

## Asignación efectiva

`AuthService.get_user_catalog_grants` entrega solo las asignaciones que cumplen **todo** a la vez:

1. la asignación está activa (`usuario_catalogo.activo`);
2. el usuario tiene un vínculo activo VIEWER/EDITOR en **esa** organización (`usuario_organizacion`);
3. la organización está activa;
4. el catálogo está activo y **pertenece realmente** a esa organización (una fila con una combinación manipulada no autoriza nada).

Un ADMIN no pasa por esta consulta. El resultado se guarda con el usuario en la caché de identidad (60 s) y no se envía al frontend (`/auth/me` lo omite).

## Dónde se aplica

- **Gate de plataforma** (`has_platform_access`, único): SUPER_ADMIN entra; ADMIN con una organización activa entra; VIEWER/EDITOR entran solo con una organización activa **y** al menos un catálogo efectivo en ella. Si no, **403 `ACCESS_NOT_AUTHORIZED`** y el frontend cierra la sesión (ver `docs/acceso-plataforma.md`).
- **`authorize_catalog`** (`backend/app/utils/authorization.py`) es el punto central de toda operación con un catálogo: registros (listar, ver, crear, editar, borrar), esquema y campos, importación (plantilla, previsualización, ejecución), exportación, imágenes (subir, leer, borrar) y metadatos del catálogo. Resuelve la organización **real** del catálogo en el servidor, valida el rol en ella y, para VIEWER/EDITOR, exige que el catálogo esté asignado. Ninguna ruta repite esa condición.
- **`GET /catalogs`**: el backend excluye de la respuesta los catálogos no asignados (nunca se envían para que el frontend los filtre). SUPER_ADMIN y ADMIN reciben todos los de la organización.
- **`GET /organizations`**: para VIEWER/EDITOR solo aparecen las organizaciones con ≥ 1 catálogo asignado (nunca una organización vacía); ADMIN ve las suyas aunque no existan asignaciones.
- Un VIEWER/EDITOR sin ningún catálogo en una organización recibe 403 también al pedir su listado.

## Respuestas 403

| Código | Cuándo | Qué hace el frontend |
|---|---|---|
| `ACCESS_NOT_AUTHORIZED` | La cuenta no tiene acceso a **Catalog Manager** (sin organización, o VIEWER/EDITOR sin catálogos, usuario inexistente o inactivo, dominio no permitido) | Cierra la sesión y deja al usuario en `/login` con el mensaje |
| `CATALOG_ACCESS_DENIED` | La cuenta sigue dentro de la plataforma pero **no tiene ese catálogo** (`{"code": "CATALOG_ACCESS_DENIED", "message": "No tienes acceso a este catalogo"}`) | Mantiene la sesión y muestra «Acceso denegado» (`/acceso-denegado`); nunca redirige a otro catálogo |
| (texto) `No tienes permiso para esta accion en esta organizacion` | Rol insuficiente u otra organización | Mantiene la sesión; «Acceso denegado» |

Un catálogo inexistente sigue respondiendo 404.

## Excepciones y límites conocidos

- **Catálogos inactivos para ADMIN:** un ADMIN conserva acceso a los catálogos inactivos de su organización porque los necesita para reactivarlos o solicitar su borrado. VIEWER/EDITOR nunca los reciben (la asignación efectiva exige catálogo activo).
- **Caché:** la identidad (incluidos los catálogos efectivos) se conserva hasta 60 s. `invalidate_user_access()` (usada por `@invalidates_users`) la vacía; también se invalida al desactivar, reactivar o borrar definitivamente un catálogo. La invalidación es **local a la instancia** (al 2026-10-29 Railway corría con 1 réplica; Railway ya no se utiliza y el número de réplicas de la producción actual en Coolify es **NOT VERIFIED**). Con varias réplicas, las demás conservarían la identidad hasta 60 s: antes de escalar hay que revisarlo. Cualquier futura operación de conceder o revocar catálogo debe invocarla.
- Quitar el **último** catálogo de un VIEWER/EDITOR (sin acceso válido en otra organización) hace que su siguiente petición sea 403 `ACCESS_NOT_AUTHORIZED`.
- Los accesos productivos actuales (4 personas, 6 asignaciones ADMIN) no cambian.

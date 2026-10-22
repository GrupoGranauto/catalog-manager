# Autorización (A-17)

Objetivo: que **saber un identificador no conceda acceso**. Toda operación sobre un recurso organizacional se
autoriza en el backend con la organización **real** del recurso y el rol del usuario **en esa organización**.

```text
JWT Google válido → usuario activo → rol real (servidor) → recurso → organización REAL del recurso → matriz → ALLOW / DENY
```

## Modelo (`backend/app/utils/authorization.py`)

| Pieza | Qué hace |
|---|---|
| `Role` | `VIEWER`, `EDITOR`, `ADMIN` (rol por organización). `SUPER_ADMIN` no es un rol de organización: es `is_super_admin` (alcance global) |
| `Permission` | `READ`, `EXPORT`, `WRITE_RECORDS`, `IMPORT_RECORDS`, `UPLOAD_IMAGE`, `IMPORT_FILE`, `MANAGE_FIELDS`, `MANAGE_CATALOG` |
| `ROLE_PERMISSIONS` | **la única matriz** rol → permisos del backend |
| `authorize_organization(user, org, permission)` | para rutas que ya conocen la organización (listar catálogos, alta de catálogo, preview/import de archivo) |
| `authorize_catalog(user, catalog_id, permission, load_catalog=False)` | resuelve la organización **real** del catálogo en el servidor y decide con el rol del usuario en **esa** organización |
| `AuthorizedContext` | lo ya validado (`organization_id`, `role`, `permission`, `catalog_id`, y `catalog` si se pidió): la ruta lo usa y no vuelve a confiar en cuerpo, query ni cabeceras |
| `require_super_admin` | rutas solo SUPER_ADMIN (roles, auditoría, organizaciones, aprobar/rechazar borrado, solicitudes de borrado) |

Las rutas no contienen `if rol in (...)`: declaran el permiso que requieren (p. ej.
`authorize_catalog(user, catalog_id, Permission.EXPORT)`). El antiguo `check_org_permission` y las constantes de
roles sueltas de las rutas se eliminaron (una prueba impide reintroducirlos).

### Fuente de `organization_id`

Para un `catalog_id`, la organización sale de `catalogos` en BigQuery (`get_catalog` /
`get_catalog_organization_id`, con la caché de metadatos de 30 s), **nunca** de la query, del cuerpo ni del
frontend. `authorize_catalog(..., organization_id=X)` existe para rutas que reciban ambos y exige coherencia: si
`X` no es la organización real, 403. Una consulta (cacheada) por petición: el contexto se resuelve una vez.

Las rutas donde la organización **sí** viene del cliente (`GET /catalogs?organization_id=`, `POST /catalogs`,
`preview-file`, `import-file`) no tienen un catálogo del que derivarla: se autoriza el permiso sobre **esa**
organización (cambiarla por otra a la que no se pertenece da 403).

## Matriz de permisos (coincide con el código y con `tests/test_authorization.py`)

| Acción (rutas) | VIEWER | EDITOR | ADMIN | SUPER_ADMIN |
|---|:-:|:-:|:-:|:-:|
| Ver organización / listar sus catálogos (`GET /organizations`, `GET /catalogs`) | ✔ | ✔ | ✔ | ✔ |
| Ver catálogo, esquema y estado de tabla | ✔ | ✔ | ✔ | ✔ |
| Listar registros, valores distintos, ver un registro | ✔ | ✔ | ✔ | ✔ |
| Comprobar una imagen (`…/exists`) | ✔ | ✔ | ✔ | ✔ |
| Exportar (`…/export`) | ✔ | ✔ | ✔ | ✔ |
| Crear / editar / borrar registro | ✘ | ✔ | ✔ | ✔ |
| Plantilla de importación, `preview-file`, `import-records` | ✘ | ✔ | ✔ | ✔ |
| Subir imagen (`POST /images/…`) | ✘ | ✔ | ✔ | ✔ |
| `import-file` (crear catálogo desde archivo) | ✘ | ✘ | ✔ | ✔ |
| Crear / editar / desactivar campos | ✘ | ✘ | ✔ | ✔ |
| Crear catálogo, crear tabla, desactivar, reactivar, solicitar borrado | ✘ | ✘ | ✔ | ✔ |
| Aprobar / rechazar borrado permanente, ver solicitudes de borrado | ✘ | ✘ | ✘ | ✔ |
| Roles (listar, asignar, cambiar, revocar) | ✘ | ✘ | ✘ | ✔ |
| Auditoría de una organización | ✘ | ✘ | ✘ | ✔ |
| Crear / editar organizaciones | ✘ | ✘ | ✘ | ✔ |

- Reglas históricas confirmadas vigentes: `preview-file` e `import-records` = EDITOR+; `import-file` = ADMIN+.
- Un **ADMIN no puede gestionar roles** (ni de su organización): es solo SUPER_ADMIN. Eso impide la escalada por
  `organization_id` en las rutas de roles.
- Un usuario **sin asignación** en la organización, con un rol desconocido en la base o de **otra** organización:
  todo denegado.

## Protección contra IDOR

| Ataque | Resultado | Cómo |
|---|---|---|
| Rol válido en la org A + catálogo de la org B (cualquier permiso) | 403 | la organización sale del catálogo, no del cliente |
| Cambiar solo `catalog_id` / solo `organization_id` en una petición legítima | 403 | idem; probado en todas las rutas con `catalog_id` |
| Cuerpo con `organization_id`, `catalog_id`, `role`, `is_super_admin`… | ignorado (403 si no hay permiso real) | el rol sale de `get_current_user` (A-02) |
| `record_id` de otro catálogo con el `catalog_id` autorizado | 404 | el SQL siempre va sobre la tabla del catálogo de la ruta (y A-06 verifica que sea suya) |
| `campo_id` de otro catálogo | sin efecto | `WHERE campo_id = … AND catalogo_id = …` |

## Política 404 / 403 / 401

| Situación | Código |
|---|---|
| Sin token, token inválido, identidad no válida | **401** (`WWW-Authenticate`) |
| Usuario inactivo / no registrado / dominio no permitido | **403** genérico (capa de identidad, A-02) |
| Catálogo inexistente | **404** `Catalogo no encontrado` |
| Catálogo existente sin permiso (otra organización o rol insuficiente) | **403** `No tienes permiso para esta accion en esta organizacion` (mensaje único: no nombra la organización, el catálogo ni el rol) |

Decisión: se conserva la semántica existente (404 solo para inexistentes). Los ids son UUID no enumerables.

## Orden de seguridad

```text
límite de frecuencia pre-auth (A-15) → get_current_user (A-02) → límite por usuario (A-15) → AUTORIZACIÓN → lectura de archivo / BigQuery / FTP / Pillow
```

Un 403 ocurre **antes** de consultar BigQuery, leer o parsear el archivo, procesar la imagen o abrir el FTP
(probado con un doble que falla si algo de eso se toca). Después viene A-06 (`assert_managed_table`) dentro de las
operaciones de tabla: ambas capas son obligatorias (¿puede este usuario operar este catálogo? y ¿la tabla es de
Catalog Manager?). Límite conocido (igual que en A-15): FastAPI ya recibió el cuerpo multipart (≤ 10 MB importación
/ 5 MB imagen, A-07/A-08) cuando corre la ruta.

## SUPER_ADMIN

Alcance global, pero solo llega a la autorización con la identidad ya validada (token, `google.com`,
`email_verified`, dominio, usuario activo). Sin token válido, un SUPER_ADMIN recibe 401.

## Caché e invalidación (revocación)

La identidad (usuario + roles) se cachea 60 s por token (`user_cache`). `assign_role` y `revoke_role` vacían esa
caché (`@invalidates_users`), así que en la instancia que atiende el cambio el efecto es **inmediato** (probado). Con
varias instancias (Cloud Run) cada una tiene su caché: en otra instancia el cambio puede tardar **hasta 60 s**
(TTL). Es un riesgo residual conocido; reducir el TTL o un almacén compartido queda para cuando se defina A-26.

## Catálogos inactivos

La autorización **no depende de `activo`**: el rol manda igual. Qué se puede hacer con un catálogo inactivo lo
decide el servicio: `get_catalog` solo devuelve catálogos activos (las rutas que lo usan responden 404), mientras
que las que solo necesitan la organización (listar registros, reactivar, crear tabla, campos…) siguen operando.
Se documenta tal cual está; no se cambió.

## Auditoría de rechazos (A-16)

Un usuario **autenticado** sin permiso deja un evento `ACCESS_REJECTED` (`resultado=REJECTED`, `codigo_estado=403`,
organización y catálogo **reales**, `metadata = {"permission": …}`; sin URL, cuerpo, token ni datos). Se registra
**como máximo uno cada 5 minutos** por usuario + recurso + permiso, para que insistir no genere escrituras
ilimitadas en BigQuery. No se auditan: 404 de catálogo inexistente, identidades inválidas (401/403 de identidad),
429 ni las rutas solo-SUPER_ADMIN (esas las rechaza `require_super_admin`, sin organización).

## Frontera frontend / backend

El frontend oculta botones por UX, **no es un control de seguridad**: todas las pruebas llaman al API directamente
(ASGI) con tokens de cada rol. Una copia de la matriz en el frontend, si existe, es solo de presentación.

## Qué prueba `tests/test_authorization.py`

Matriz esperada escrita a mano (independiente del código) × 7 actores (VIEWER, EDITOR, ADMIN, SUPER_ADMIN, sin
rol, ADMIN de otra organización, rol desconocido) × 25 rutas reales; rutas solo-SUPER_ADMIN; cross-org en todas las
rutas con catálogo; intercambio de `catalog_id`/`organization_id`; suplantación por cuerpo; 404/403 con mensajes
idénticos; identidad inválida (401/403) sin llegar a la autorización; revocación; auditoría acotada de rechazos;
cobertura de rutas (toda ruta de recursos usa `authorize_*` o `require_super_admin`) y orden autorización → trabajo
caro. Una mutación del código (dar a EDITOR un permiso de ADMIN) hace fallar la matriz.

## Fuera de alcance

A-18 (pruebas de todas las rutas, incluidas públicas; `/images/ftp-test` se eliminó en A-19), A-26 (instancias/caché),
reescritura del frontend.

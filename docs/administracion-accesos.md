# Administración global de accesos

Pantalla **`/accesos`** (API **`/access`**) para que **ADMIN** y **SUPER_ADMIN** gestionen quién entra a Catalog Manager, con qué rol y a qué catálogos, sin entrar antes a una organización. Es el lugar principal de administración de accesos; la página por organización (`/organizations/[organizationId]/roles`, solo SUPER_ADMIN) sigue existiendo, pero sus acciones pasan por este mismo servicio: solo concede ADMIN (VIEWER y EDITOR se conceden aquí, porque necesitan catálogos) y revocar usa la misma lógica.

Complementa `docs/acceso-plataforma.md` (quién entra) y `docs/acceso-catalogos.md` (qué catálogos ve cada rol).

## Quién puede qué

| Perfil | `/accesos` y `/access` | Alcance |
|---|---|---|
| VIEWER, EDITOR | **403** `ACCESS_ADMIN_REQUIRED` (en todas las rutas; el menú solo es una pista) | — |
| ADMIN | sí | únicamente las organizaciones donde tiene un vínculo ADMIN **activo** |
| SUPER_ADMIN | sí | todas las organizaciones, usuarios y catálogos (modelo especial `SUPER_ADMIN_EMAILS`; no se convierte en fila de `usuario_organizacion`) |

El alcance lo calcula siempre el backend a partir del usuario autenticado (`administrable_organization_ids`). Un `organizacion_id` o un id de vínculo enviado por el cliente que quede fuera del alcance responde **403** `ACCESS_SCOPE_DENIED` y no escribe nada.

**Un ADMIN no puede conceder SUPER_ADMIN** ni otro rol fuera de VIEWER, EDITOR y ADMIN (`INVALID_ROLE`), ni administrar una organización ajena. Los cuerpos rechazan campos extra (`is_super_admin`, `role`…).

Privacidad: el listado de un ADMIN solo incluye asignaciones de las organizaciones que administra, más los usuarios **sin ninguna organización** (para poder darles acceso). Si una persona también pertenece a otra organización, el ADMIN no recibe esos roles ni esos catálogos; SUPER_ADMIN sí ve el panorama completo. La pantalla no muestra proyecto, dataset ni rutas FTP.

## Operaciones

| Operación | Ruta | Reglas |
|---|---|---|
| Opciones (organizaciones administrables y sus catálogos activos) | `GET /access/options` | sin datos de infraestructura |
| Listar usuarios y accesos | `GET /access/users?search&organization_id&rol&estado&page&page_size` | filtros por nombre/correo, organización, rol y estado (`activo`, `inactivo`, `sin_organizacion`); paginado en el servidor (25 por página, máx. 100); el frontend usa *debounce* |
| Agregar usuario | `POST /access/users` | reutiliza `create_pending_user` (usuario activo, nombre = correo hasta su primer inicio de sesión). **No concede entrada.** Avisa si el dominio no está permitido |
| Conceder acceso | `POST /access/organizations` | usuario + organización + rol; VIEWER/EDITOR exigen ≥ 1 catálogo activo de esa organización; ADMIN no lleva catálogos |
| Cambiar rol | `PUT /access/organizations/{vínculo}` | ver abajo |
| Revocar organización | `DELETE /access/organizations/{vínculo}` | baja lógica del vínculo **y** de sus asignaciones de catálogo |
| Agregar catálogos | `POST /access/organizations/{vínculo}/catalogs` | solo VIEWER/EDITOR; crea únicamente las filas que faltan (no duplica activas) |
| Revocar un catálogo | `DELETE /access/organizations/{vínculo}/catalogs/{catálogo}` | ver «Último catálogo» |

Todo es **baja lógica** (`activo = FALSE`); nunca hay `DELETE` físico.

### Cambio de rol

- VIEWER ↔ EDITOR: conserva los catálogos.
- VIEWER/EDITOR → ADMIN: ADMIN ya tiene todos los catálogos de su organización; las asignaciones individuales se dan de baja para evitar ambigüedad.
- ADMIN → VIEWER/EDITOR: **no** hereda «todos»; hay que elegir explícitamente ≥ 1 catálogo (`CATALOGS_REQUIRED`) antes de aplicar el cambio.
- Mismo rol: no hace nada.

### Último catálogo

Si se revoca el **último** catálogo de un VIEWER/EDITOR, **se conserva** el vínculo de organización pero el usuario queda **sin acceso efectivo** («Sin catálogos asignados» en la pantalla). Si no tiene otro acceso válido, su siguiente petición es `ACCESS_NOT_AUTHORIZED` y el frontend lo envía a `/login`. Volver a conceder un catálogo restaura el acceso.

### Último ADMIN (`LAST_ADMIN`)

Una organización debe conservar al menos un administrador activo (usuario y vínculo activos). Revocar o cambiar el rol del último ADMIN —el propio o el de otra persona— responde **409** `LAST_ADMIN` («La organización debe conservar al menos un administrador.») para un ADMIN. SUPER_ADMIN recibe el mismo 409 con `requires_confirmation: true` y puede repetir la operación con `confirm_last_admin` (el frontend pide una confirmación adicional); queda registrado en la auditoría.

## Atomicidad

BigQuery no ofrece aquí una transacción entre sentencias, así que cada operación compuesta se ordena para que un fallo a medias **nunca conceda acceso ni deje un estado ambiguo**, y se compensa:

- **Conceder VIEWER/EDITOR:** primero las filas de catálogo (sin vínculo no autorizan nada), **por último** el vínculo, que es lo que activa el acceso. Si el vínculo falla, las filas recién creadas se desactivan (compensación) y el error se informa. Si ni la compensación se logra, queda registro (log + evento `CATALOG_ACCESS_REVOKED` con resultado `FAILURE`) y las filas son inertes.
- **ADMIN → VIEWER/EDITOR:** primero los catálogos, luego el rol (mientras tanto sigue siendo ADMIN); si el cambio falla, se compensan.
- **VIEWER/EDITOR → ADMIN:** primero el rol, después la baja de asignaciones individuales (si esa limpieza fallara quedan filas inertes: ADMIN no las usa).
- **Revocar organización:** primero el vínculo (el acceso se corta de inmediato), después los catálogos.

## Caché y revocación inmediata

Todas las operaciones que cambian accesos usan `@invalidates_users` (`invalidate_user_access`): la siguiente petición del usuario afectado recalcula su identidad. Es **local a la instancia** (al 2026-10-29 Railway corría con 1 **réplica**; Railway ya no se utiliza y el número de réplicas de la producción actual en Coolify es **NOT VERIFIED**). Con varias réplicas, las demás conservarían la identidad hasta 60 s: antes de escalar hay que revisarlo (igual que A-15 y A-17).

## Auditoría

Cada operación registra actor, organización, rol anterior y nuevo, catálogo (cuando corresponde), fecha y el usuario afectado **enmascarado** (`an***@dominio`); nunca tokens ni secretos.

| Acción | Evento |
|---|---|
| Agregar usuario | `USER_CREATED` |
| Conceder acceso a una organización | `ORG_ROLE_GRANTED` (con los catálogos iniciales en `metadata.catalogos`) |
| Cambiar rol | `ORG_ROLE_CHANGED` |
| Revocar organización | `ORG_ROLE_REVOKED` |
| Agregar catálogos | `CATALOG_ACCESS_GRANTED` |
| Revocar un catálogo | `CATALOG_ACCESS_REVOKED` (`metadata.ultimo_catalogo`) |

## Frontend

- Menú **Accesos** solo si `/auth/me` informa `can_manage_access` (ADMIN o SUPER_ADMIN); VIEWER y EDITOR no lo ven y, por URL manual, la pantalla muestra «Acceso denegado» y el backend responde 403.
- Los selectores de rol ofrecen únicamente VIEWER, EDITOR y ADMIN (nunca SUPER_ADMIN). Los catálogos mostrados son los que el backend devuelve para la organización elegida.
- Revocar (organización o catálogo) y confirmar al último ADMIN usan diálogos de confirmación.

## QA

**Verificado automáticamente (sin tocar datos productivos):** las reglas de alcance, concesión, cambio de rol, revocación, catálogos, último ADMIN, atomicidad con compensación, caché y auditoría se prueban contra un repositorio en memoria que refleja el SQL, y el flujo «revocar el último catálogo → `ACCESS_NOT_AUTHORIZED` → volver a conceder → recupera el acceso» contra la misma resolución de identidad que usa la app. La forma del SQL (parametrizado, solo bajas lógicas, filtros de actividad) se prueba aparte. Las consultas de **lectura** se ejecutaron además contra BigQuery real (solo SELECT): 11 organizaciones, 7 catálogos, 6 usuarios; un ADMIN de una sola organización solo ve su organización y a los usuarios sin organización.

**Pendiente (requiere despliegue y una cuenta Google de QA con dominio permitido):** el QA manual con un VIEWER y un EDITOR reales. No se hizo contra datos productivos. Guion, usando únicamente la organización **Prueba** (hoy sin catálogos: un SUPER_ADMIN debe crear primero uno de prueba):

1. SUPER_ADMIN en `/accesos` → *Agregar usuario* (correo de QA) → *Conceder acceso*: organización Prueba, rol VIEWER, 1 catálogo.
2. Con la cuenta de QA: [ ] inicia sesión · [ ] ve solo la organización Prueba · [ ] ve solo ese catálogo · [ ] puede leer · [ ] no puede editar · [ ] la URL de otro catálogo → «Acceso denegado» (403) · [ ] no ve *Accesos* y `/accesos` → «Acceso denegado».
3. Cambiar a EDITOR conservando el catálogo: [ ] ve solo el catálogo permitido · [ ] crear, editar, importar (y borrar según las reglas existentes) funcionan · [ ] un catálogo no asignado → 403.
4. Un ADMIN quita el último catálogo: [ ] la siguiente petición de la cuenta de QA → `ACCESS_NOT_AUTHORIZED` y vuelve a `/login`; luego se vuelve a conceder el catálogo: [ ] recupera el acceso.
5. Limpieza: revocar el acceso a la organización Prueba de la cuenta de QA.
## Sin cambios en esta fase

No se tocó la redacción de metadata técnica para VIEWER/EDITOR, los límites de datos (120 / 15), los dominios por organización, los logos ni el diseño general. La página por organización sigue existiendo; en el rediseño se decidirá si desaparece.

## Usuarios, puestos y perfil (local, sin desplegar)

Decisiones, controles nuevos, configuración y límites: [ADR de usuarios e identidad](adr-usuarios-identidad.md). Casos de validación: [matriz DEV](matriz-dev-usuarios.md).

- **Rol único por persona.** `PUT /access/organizations/{id}` aplica el rol a todas sus organizaciones activas; un ADMIN puede cambiarlo en personas compartidas con sus organizaciones, salvo otro ADMIN con organizaciones que no administra (403 `SHARED_USER_ROLE_SCOPE`). Conceder un rol distinto al vigente responde 409 `SINGLE_ROLE`. Revocar la última organización responde 409 `LAST_ORGANIZATION`.
- **Datos globales** (`PUT /access/users/{usuario_id}`: nombre, usuario, puesto, foto): quien administra alguna de las organizaciones de la persona; nunca sobre SUPER_ADMIN.
- **Desactivar y eliminar:** `POST /access/users/{id}/deactivate` y `/deletion-request`; aprobación en `GET /admin/user-deletion-requests` y `POST .../{id}/approve|reject` (solo SUPER_ADMIN).
- **Puestos** (`GET/POST/PUT /access/job-titles`): catálogo global, baja lógica.
- **Alta** (`POST /access/users`): acepta `nombre`, `nombre_usuario`, `puesto_id`, `telefono`, `foto` (PNG ≤ 1024 KB), `password` (solo con el método encendido) y `accesos`. Todo se valida antes de escribir; los pasos recuperables que fallen se informan en `avisos`.
- **Perfil propio** (`/me/profile`, `/me/photo`, `/me/email-change`): sin `usuario_id`; no devuelve el rol. La fotografía vive en FTPS privado.
- **Almacenamiento:** tablas `usuario_perfil` y `puestos` (`python scripts/migrate_user_profile.py`, dry-run por omisión).

### Jerarquía y reactivación

- Solo SUPER_ADMIN cambia el rol de un ADMIN o le quita organizaciones (403 `ADMIN_ROLE_PROTECTED`). `permissions()` expone `editable`, `revocable`, `puede_desactivar`, `puede_reactivar` y `puede_eliminar`.
- `POST /access/users/{usuario_id}/reactivate`: global, conserva accesos y catálogos, audita `USER_REACTIVATED`. 409 `DELETION_PENDING` / `ALREADY_ACTIVE`.
- Migraciones: `--environment development` escribe en `catalog_manager_dev`; `--environment production` en `catalog_manager`. Validación: `docs/matriz-dev-usuarios.md`.
- Validación DEV 2026-12-10: 100 comprobaciones sin fallos, 360 jobs, 2.57 GiB, sin residuos. En DEV ya existen `usuario_perfil`, `puestos`, `usuario_vista` y `filtros_guardados`; en producción no.
- Cierre complementario DEV 2026-12-10: pantallas, fotografías de terceros, importación y borrado aprobados; un defecto de cambio de cuenta corregido. Autenticación aprobada en el emulador local de Firebase (E1–E8, `docs/firebase-qa.md`). Pendientes los proveedores reales y el FTPS real.

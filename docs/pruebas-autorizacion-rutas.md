# Pruebas de autenticación y autorización de rutas (A-18)

Objetivo: que **ninguna ruta HTTP quede sin clasificar ni sin protección por descuido**. La matriz de roles es la de
A-17 (`docs/autorizacion.md`, `EXPECTED` en `tests/test_authorization.py`); aquí no se copia.

Archivo: `backend/tests/test_route_auth.py`. Ejecutar desde `backend/`:

```text
python -m unittest discover -s tests -v
```

## Manifiesto y guardia

`ROUTE_SECURITY` clasifica cada par **(método HTTP, plantilla de ruta)** (nunca por nombre de función):

| Clase | Significado |
|---|---|
| `PUBLIC` | sin autenticación |
| `AUTHENTICATED` | cualquier usuario válido; el resultado se filtra por sus roles |
| permiso (`READ`, `EXPORT`, `WRITE_RECORDS`, `IMPORT_RECORDS`, `UPLOAD_IMAGE`, `IMPORT_FILE`, `MANAGE_FIELDS`, `MANAGE_CATALOG`) | permiso mínimo A-17 sobre la organización real |
| `SUPER_ADMIN` | solo SUPER_ADMIN (`require_super_admin`) |

La guardia enumera las rutas **reales** (incluidos los `_IncludedRouter` de FastAPI 0.141) y falla con
`Route POST /… has no security classification` si hay una ruta o un **método nuevo en una ruta existente** sin
clasificar, o si el manifiesto conserva una entrada que ya no existe. Una prueba añade rutas falsas para demostrarlo.
Otra comprueba que la clase declarada coincide con el código (`require_super_admin`, `get_current_user`,
`Permission.X` en el endpoint).

Exclusiones automáticas (`AUTOMATIC_ROUTES`, con motivo): `/openapi.json`, `/docs`, `/docs/oauth2-redirect`,
`/redoc`. Solo existen fuera de producción (`ENVIRONMENT=production` las deshabilita). `HEAD` automático se ignora;
`OPTIONS` lo atiende CORS antes de las rutas.

## Rutas públicas

| Método | Ruta | Motivo |
|---|---|---|
| GET | `/health` | sonda de salud (Cloud Run); sin datos |
| GET | `/` | información básica. Expone nombre, versión y entorno: se documenta, **no se cambió** (reducirlo queda pendiente) |

Las 37 restantes exigen identidad válida. `GET /images/ftp-test` se eliminó en A-19: el manifiesto ya no la lista
y una prueba exige 404 (incluso con SUPER_ADMIN o sin token) sin conectar al FTP; tampoco aparece en OpenAPI.

## Qué se prueba

- **Sin token / token inválido** en las 37 rutas protegidas: 401 con `WWW-Authenticate: Bearer`, `X-Request-ID`,
  cabeceras A-14 y CORS, sin detalles del parser JWT; esquemas incorrectos (`Basic`, `Bearer` vacío) también 401.
- **Identidad no válida** (usuario inactivo, dominio no permitido): 403 genérico, sin `WWW-Authenticate`, antes de
  cualquier autorización y sin auditoría. SUPER_ADMIN sin token válido: 401; inactivo: 403 (el correo no es bypass).
- **Matriz rol × ruta × método** sobre las rutas reales: VIEWER, EDITOR, ADMIN, SUPER_ADMIN, sin rol y ADMIN de otra
  organización (222 casos, cada fallo nombra rol, método, ruta, clase y estado). Rutas permitidas por rol: VIEWER 11,
  EDITOR 18, ADMIN 27, SUPER_ADMIN 37. DELETE (registro, campo, catálogo, solicitud de borrado, rol) con su rol mínimo.
- **IDOR**: catálogo de otra organización en todas las rutas con `catalog_id`; cambiar solo `organization_id`;
  campos de suplantación en el cuerpo (`role`, `usuario_id`, `actualizado_por`…) no escalan.
- **404 / 403**: catálogo inexistente 404; sin permiso 403 con mensaje único (sin organización, rol, tabla, dataset,
  SQL ni correo).
- **Trabajo caro**: exportación, importación, preview e imagen rechazadas con 403 antes de BigQuery, parser o Pillow/FTP.
- **Frecuencia (A-15)**: cubo pre-auth agotado → 429 antes que 401/403; límite por usuario → 429, no 403; `/health` y
  `/` no se limitan; el preflight no consume cuota.
- **Auditoría (A-16)**: 403 autenticado → `ACCESS_REJECTED`; 401 anónimo, token inválido y 429 → sin evento.
- **Preflight**: `OPTIONS` con CORS de toda ruta protegida responde sin JWT.

## 401 frente a validación del cuerpo

La dependencia de autenticación se resuelve antes que la validación de forma del cuerpo: cuerpo ausente o con forma
incorrecta sin token da 401. **Límite documentado**: un JSON sintácticamente roto lo rechaza FastAPI con 422 *antes*
de resolver dependencias. No procesa datos ni toca BigQuery/FTP, y no filtra información interna (probado).

## Límites

- Pruebas por ASGI con identidad simulada (`dependency_overrides`) salvo las de 401/403 de identidad; la verificación
  real del JWT de Firebase se prueba en `test_auth_*` (A-02).
- Sin rutas nuevas: añadirlas exige clasificarlas en `ROUTE_SECURITY` (la suite falla si no).
- Fuera de alcance: reducir `/` (pendiente), instancias múltiples (A-26).

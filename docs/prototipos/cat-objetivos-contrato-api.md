# CAT-OBJETIVOS · Contrato de API y destino (F28 / OBJ-01) · propuesta

Estado: **implementado en local, sin ejecutar** (`app/routes/objective_plans.py`). Sin migración aplicada ni acceso a BigQuery. Apagado por omisión.

## 1. Reglas comunes

- Prefijo `/objective-plans`, separado de `/catalogs`. «Objetivos simple» no cambia.
- Identidad y organización salen de la sesión autorizada; `usuario`, `proyecto`, `capturistas` y `aprobado_por` nunca se aceptan del cuerpo.
- Un plan de otra organización responde 404, igual que uno inexistente.
- Errores: `detail = {"code", "message"}`, más los datos que entrega el modelo (`current_version`, `issues`).
- Importes y porcentajes viajan como texto decimal (29 enteros, 9 decimales), nunca como número de coma flotante.
- Publicar y anular exigen la cabecera `Idempotency-Key`; sin ella, 428. Misma clave y misma operación devuelven el mismo lote.
- Apagado por defecto con `OBJECTIVE_PLANS_ENABLED`: todas las rutas responden 404.

## 2. Operaciones

| Método y ruta (bajo `/objective-plans`) | Quién | Cuerpo principal |
| --- | --- | --- |
| `GET /destinations?organizacion_id=` | configurar | — |
| `PUT /approvers` | configurar | organización, usuarios |
| `PUT /permissions` | configurar | organización, usuario, plan opcional, capacidades |
| `GET ?organizacion_id=` · `POST` | ver · configurar | nombre, dataset, configuración |
| `GET /{plan}` | ver | — |
| `PUT /{plan}/configuration` | configurar | configuración con `version` = vigente + 1 |
| `GET /{plan}/dimensions/{dimension}/members` | ver | — (llaves vigentes y su presentación; sin lista completa, 409) |
| `GET /{plan}/pending-approvals` | aprobador | — |
| `GET /{plan}/history` | ver | periodo, bloque, `as_of`, página; cada fila trae `publicado_por_nombre` |
| `GET /{plan}/users` | configurar | — (personas agregadas al plan: `usuario_id`, `todos`) |
| `GET /{plan}/periods/{p}/blocks/{b}` · `.../checks` | ver | — |
| `GET /people?organizacion_id` | configurar | personas activas de la organización: `usuario_id` y `nombre` |
| `PUT .../draft` | capturar; en periodo cerrado, además corregir_cerrado | `base_version`, cambios, motivos; con `Idempotency-Key` guarda y publica en la misma escritura |
| `POST .../approval` | aprobador que no capturó | `draft_version` y `digest` revisados |
| `POST .../publish` | publicar (sin aprobación previa) | `Idempotency-Key`; `draft_version` y `digest` revisados |
| `POST /{plan}/periods/{p}/reopen-approval` | aprobador | motivo |
| `POST /{plan}/periods/{p}/reopen` | corregir_cerrado | motivo |
| `POST /{plan}/void-approvals` · `/voids` | aprobador · anular | celda, motivo; anular exige `Idempotency-Key` |

Desde el 29-12 (decisión del Owner) nada necesita aprobación y «Guardar» publica directo: faltantes solo avisan; una diferencia de cuadre sin motivo o una celda inválida no guardan nada. Responde `{draft_version, publicado, celdas}`; con la publicación apagada queda como borrador. Las rutas `approval`, `publish`, `pending-approvals`, `reopen-approval` y `void-approvals` se conservan sin uso en la web.

Autorización en dos capas: la central por rol en la organización real del plan (`authorize_organization`: configurar exige MANAGE_CATALOG, el resto READ; un plan de otra organización es 403) y, en el servicio, el rol: ADMIN o superior ve, captura, configura, anula y corrige periodos cerrados sin agregarse; un EDITOR necesita estar agregado al plan y solo ve, captura y consulta el historial; un VIEWER no se agrega.

Solo se agrega a quien tiene rol de editor o superior con acceso activo a la organización, y un ADMIN no cambia los permisos de un SUPER_ADMIN.

**Publicar y anular están bloqueados** (`PLAN_PUBLICATION_BLOCKED`) mientras `OBJECTIVE_PLANS_PUBLICATION_ENABLED` siga apagado.

**Dimensiones:** cada una declara `catalog_id` y `label_field_id`; las llaves se leen con el núcleo de CAT-LOOKUP (`objective_plan_members.py`) y, si no se pueden verificar completas, 409.

## 3. Códigos

400 validación (`PLAN_*_INVALID`, `PLAN_PERIOD_OVERLAP`, `PLAN_PERIOD_UNKNOWN`, `PLAN_DESTINATION_NOT_ALLOWED`, `PLAN_REASON_REQUIRED`) · 403 `ACCESS_NOT_AUTHORIZED`, `PLAN_FORBIDDEN`, `PLAN_SELF_GRANT`, `PLAN_APPROVER_*`, `PLAN_PUBLISHER_REVOKED` (quien publica o anula perdió acceso o concesión antes de confirmar) · 404 `PLAN_NOT_FOUND`, `OBJECTIVE_PLANS_DISABLED` · 409 conflictos (`PLAN_DRAFT_CONFLICT`, `PLAN_APPROVAL_STALE`, `PLAN_NOT_APPROVED`, `PLAN_CHECKS_FAILED`, `PLAN_CONCURRENT_UPDATE`, `PLAN_NAME_DUPLICATE`, `PLAN_DIMENSIONS_UNAVAILABLE`, `PLAN_CONTROL_MISSING`, `PLAN_PUBLICATION_BLOCKED`) · 428 `PLAN_IDEMPOTENCY_REQUIRED`.

## 4. Destino y persistencia

- Lista exclusiva por entorno (`plan_destinations`): producción `base-maestra-gn.int_objetivos`; DEV sin destino (falla cerrada). La barrera de catálogos normales no cambia.
- Además, cada organización necesita su fila en `objective_plan_destinations`. Hoy ninguna la tiene.
- Borradores, permisos, aprobadores y eventos viven en la metadata de la aplicación; en el destino solo la bitácora publicada y sus vistas.
- Cada escritura es una transacción condicionada a la revisión del plan; ante un cambio concurrente se vuelve a leer y decidir.

## 5. Límites conocidos

- La concurrencia solo está probada con dobles; ver `cat-objetivos-destino-dev.md`.
- El nombre es único por organización sin distinguir mayúsculas, espacios ni formas Unicode; los acentos sí distinguen.
- Retirar a un superadministrador (lista de entorno) no queda cubierto por la transacción.
- Si quien publica pierde su **rol** (no su concesión) durante la operación, la publicación en curso puede confirmarse.
- RF-17 (sustituido el 29-12): agregar a un editor le permite capturar y publicar; no hay concesiones separadas.
- CAT-LOOKUP sigue apagado: capturar y publicar dependen de F09.

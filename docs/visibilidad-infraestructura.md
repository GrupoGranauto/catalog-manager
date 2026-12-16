# Visibilidad de la infraestructura

VIEWER y EDITOR **no reciben, no ven y no pueden descubrir** la infraestructura interna de Catalog Manager: proyectos y datasets de BigQuery, tablas físicas, rutas y hosts del FTPS, almacenamiento de imágenes e identificadores técnicos. La protección es del **backend**: los datos técnicos nunca salen en la respuesta; no se ocultan después en React.

## Matriz

| Metadata | VIEWER | EDITOR | ADMIN | SUPER_ADMIN |
|---|---:|---:|---:|---:|
| BigQuery project | NO | NO | SÍ (su organización) | SÍ |
| Dataset | NO | NO | SÍ (su organización) | SÍ |
| Physical table | NO | NO | SÍ (su organización) | SÍ |
| FTP path | NO | NO | SÍ (su organización) | SÍ |
| Internal logo path (`logo_ruta`) | NO | NO | NO (según necesidad; hoy no se envía) | NO (según necesidad; hoy no se envía) |
| Functional catalog fields | SÍ | SÍ | SÍ | SÍ |

«Su organización»: `can_view_infrastructure_metadata(user, organization_id)` es verdadero solo para **SUPER_ADMIN** o para un **ADMIN activo de esa organización**. Ser ADMIN de Huerpel no da metadata de Mena (de hecho Mena ni se le devuelve). Un usuario ADMIN en una organización y VIEWER en otra recibe la metadata técnica solo de la primera.

## Cómo se aplica

`backend/app/services/visibility.py` es la **única capa** que decide qué campos salen:

- `serialize_organization(user, organization)` y `serialize_catalog(user, catalog)` (y sus versiones de lista).
- Funcionan con **listas blancas**: solo salen los campos clasificados. Un campo nuevo de la base **no sale** hasta que alguien lo clasifique, y un campo ausente está **ausente** del JSON (no `null`).
- Las rutas no quitan campos a mano: `GET /organizations`, `GET /catalogs`, `GET /catalogs/{id}` y `GET /catalogs/{id}/schema` pasan por esa capa (hay una prueba que lo exige y otra que prohíbe `.pop(...)` en las rutas). El backend sigue usando internamente proyecto, dataset y tabla para sus consultas.

## Clasificación

| Clase | Qué es | Quién lo recibe |
|---|---|---|
| `PUBLIC_FUNCTIONAL` | nombre y código de la organización, nombre/descripción/estado del catálogo, `permite_imagenes`, `campo_nombre_imagen`, fechas; en el esquema: nombre de campo, etiqueta, tipo lógico, obligatorio, orden, estado | cualquier usuario autorizado sobre el recurso |
| `ADMIN_TECHNICAL` | proyecto BigQuery, dataset, tabla física, ruta FTP base, URL pública base, ruta y URL de imágenes del catálogo, estado y solicitante del borrado | SUPER_ADMIN y el ADMIN de esa organización |
| `INTERNAL_ONLY` | `logo_ruta` (referencia interna al logo; el frontend recibirá una URL lógica de un endpoint), `storage_id`, `storage_config`, credenciales y contraseñas del FTPS | nadie (solo el servidor) |

## Inventario encontrado

| Campo | Origen | Endpoint | Consumidor en el frontend | Clase |
|---|---|---|---|---|
| `proyecto_bigquery` (organización) | `organizaciones` | `GET /organizations` | tarjeta de organización, cabecera de organización, formulario de organización | ADMIN_TECHNICAL |
| `dataset_catalogos` | `organizaciones` | `GET /organizations` | cabecera de organización, formulario | ADMIN_TECHNICAL |
| `ruta_ftp_base` | `organizaciones` | `GET /organizations` | cabecera de organización, formulario | ADMIN_TECHNICAL |
| `url_publica_base` | `organizaciones` | `GET /organizations` | formulario de organización | ADMIN_TECHNICAL |
| `logo_ruta` | `organizaciones` (columna nueva) | ninguno (no se selecciona) | ninguno | INTERNAL_ONLY |
| `proyecto_bigquery`, `dataset_bigquery`, `tabla_bigquery` (catálogo) | `catalogos` | `GET /catalogs`, `/catalogs/{id}`, `/catalogs/{id}/schema` | tarjetas de catálogo, cabecera de registros, catálogos inactivos, solicitudes de borrado | ADMIN_TECHNICAL |
| `ruta_imagenes`, `url_publica_imagenes` | `catalogos` | las mismas | ninguno (solo tipos) | ADMIN_TECHNICAL |
| `storage_id` | `catalogos` | las mismas (antes) | ninguno | INTERNAL_ONLY (ya no se envía a nadie) |
| `borrado_solicitado`, `borrado_solicitado_por` | `catalogos` | `GET /catalogs` | catálogos inactivos | ADMIN_TECHNICAL |
| `FTP_HOST`, `FTP_PORT`, `FTP_SECURITY`, `FTP_USER`, `FTP_PASSWORD` | variables de entorno | ninguno | ninguno | INTERNAL_ONLY |
| campos del esquema (`nombre_campo`, `tipo`…) | `catalogos_campos` | `GET /catalogs/{id}/schema` | formularios, filtros, importación | PUBLIC_FUNCTIONAL (sin metadata técnica) |
| auditoría y solicitudes de borrado | `auditoria`, `catalogos` | `/users/organizations/{id}/audit`, `/admin/deletion-requests` | solo SUPER_ADMIN | (ruta solo SUPER_ADMIN) |
| exportación | datos del catálogo | `GET /catalogs/{id}/export` | descarga | solo las columnas del catálogo |
| importación | validación del archivo | `POST /catalogs/{id}/import-records` | formulario de importación | mensajes funcionales (campo, fila, tipo) |

Otras exposiciones revisadas: `/auth/me` (solo ids funcionales y roles), imágenes (`exists` devuelve estado y nombre del archivo; los errores no citan rutas) y los textos de la interfaz (se quitó la mención del FTP de las pistas de la imagen y la de BigQuery del aviso de «catálogo sin inicializar»).

## Errores

Los errores de BigQuery, FTPS o almacenamiento **no llegan al cliente**: un error no controlado responde `500 {"detail": "Ocurrió un error interno", "request_id": …}` (o 503 genérico si Google informa indisponibilidad) y el detalle técnico queda **solo** en el log del servidor. Los mensajes de la importación son funcionales (campo, fila, tipo; un lote fallido dice «no se pudo guardar»). La comprobación de imágenes sin almacenamiento configurado responde «La organizacion no tiene almacenamiento de imagenes configurado». Hay pruebas que simulan errores con nombres de proyecto, dataset, tabla y rutas FTP y comprueban que no aparecen en la respuesta a VIEWER/EDITOR.

## Frontend

La interfaz **no comprueba roles** para esto: dibuja lo que llegó. Para VIEWER/EDITOR los campos no existen, así que la tarjeta de organización muestra solo código y nombre, la cabecera de organización solo «Código» (sin «Proyecto BigQuery», «Dataset» ni «Ruta FTP», ni huecos con «—») y las tarjetas de catálogo no muestran «Tabla». Nada se oculta con CSS. `/accesos` solo trabaja con usuario, organización, rol y catálogo.

La subida de imágenes sigue siendo frontend → backend → FTPS: el cliente no recibe ni envía datos del FTPS.

## Página antigua de roles

`/organizations/[organizationId]/roles` (solo SUPER_ADMIN) sigue existiendo, pero sus acciones pasan por el servicio central de `/access`: solo concede **ADMIN** (VIEWER y EDITOR responden `USE_ACCESS_ADMIN`; la página enlaza a **Administrar desde Accesos**), y revocar usa la misma lógica (baja de vínculo y catálogos, último ADMIN, caché, auditoría). Así la página antigua ya no puede crear un VIEWER/EDITOR activo sin catálogos. Los métodos antiguos de `AuthService` (`assign_role`, `revoke_role`, `get_role_assignment`) se eliminaron.

## QA manual pendiente

Cuando se pueda crear un VIEWER real desde `/accesos` (ver `docs/administracion-accesos.md`), abrir la pestaña Network y comprobar en `/organizations`, `/catalogs`, el esquema y los registros que no aparece nada de: `base-maestra`, `raw_catalogos`, `/public_html`, `ftp`, `dataset`, `project`. Esperado: 0 coincidencias técnicas.

## Fuera de esta fase

Dominios por organización, logos (el endpoint de logo y su URL lógica), límites de datos (120 / 15) y rediseño visual.

## Nombres físicos de campos (2026-12-11)

VIEWER y EDITOR reciben cada campo con un alias estable `c_<campo_id>` y su etiqueta; nunca el nombre físico de la columna, y los errores sustituyen las columnas por etiquetas. ADMIN y SUPER_ADMIN reciben los nombres reales. Los campos con función especial (`ESTATUS`, `FECHA_BAJA`, `FOTO`) se identifican por `funcion`. Detalle en `docs/dashboard-analisis.md` (`backend/app/services/field_names.py`).

# Dataset configurable por catálogo

> **Estado: F-A (metadata/allowlist, migración, política pura, barrera), F-B (backend de opciones y selección), F-B.1 (D13: configuración BigQuery de organizaciones), F-C (frontend) y la parte de script IAM de F-D IMPLEMENTADOS. **La selección real entre varios datasets en DEV NO está verificada (bloqueada por el entorno DEV, que solo tiene un dataset destino): la tarea NO está lista para cerrar.**
> Tarea de Notion: «Dataset configurable por catálogo» (Estado: En curso).

## 1. Arquitectura y principio de seguridad

El usuario **nunca** envía libremente `proyecto.dataset`. El backend es la autoridad: el proyecto es siempre el de la organización y el dataset solo puede ser uno de la **allowlist híbrida** (D7):

1. **Metadata por organización**: tabla `organization_catalog_datasets` (qué datasets puede usar cada organización).
2. **Barrera explícita por entorno** (`app/environments.py`): lista de pares `(proyecto, dataset)` admitidos como destino + lista de datasets que **nunca** son destino.

Un nombre de dataset **no** es un control de seguridad: `raw_*`, `int_*`, `bi_*` no autorizan nada. Solo cuenta lo que está listado de forma explícita.

## 2. Metadata vs. destino

| Concepto | Qué es | Dónde se decide |
|---|---|---|
| Acceso técnico interno | El servicio lee/escribe sus propios metadatos (`catalog_manager`, `catalog_manager_dev`). | `environments._allowed_pair` (sin cambios) |
| Destino válido de catálogo | Dataset donde se crean tablas de catálogo. | `environments.is_catalog_destination` / `catalog_barrier` |

El dataset de metadatos es accesible para el servicio pero **no es destino**: no hay una sola función booleana que permita ambos usos.

### Datasets prohibidos como destino (lista explícita real)

`FORBIDDEN_CATALOG_DATASETS = {catalog_manager, catalog_manager_dev, catalog_manager_backups}` (metadatos PROD, metadatos DEV, respaldos de `scripts/backup_catalog_manager.py`). La comparación ignora mayúsculas. Cualquier dataset interno nuevo (auditoría, infraestructura) debe añadirse **ahí**, a mano. Ojo con la ambigüedad de nombres: `catalog_manager*` (metadatos) ≠ `raw_catalogos*` (destino de catálogos).

Destinos admitidos hoy: PROD `raw_catalogos` en los 7 proyectos de `PROD_CATALOG_DESTINATIONS`; DEV `base-maestra-gn.raw_catalogos_dev`. Una prueba verifica que los destinos de cada perfil no intersecten la lista prohibida.

## 3. Tabla `organization_catalog_datasets`

| Columna | Tipo |
|---|---|
| `organizacion_id` | STRING NOT NULL |
| `proyecto_bigquery` | STRING NOT NULL |
| `dataset_bigquery` | STRING NOT NULL |
| `es_default` | BOOL NOT NULL |
| `activo` | BOOL NOT NULL |
| `created_at`, `updated_at` | TIMESTAMP NOT NULL |

Sin `id`: la clave lógica compuesta `(organizacion_id, proyecto_bigquery, dataset_bigquery)` basta. BigQuery no tiene restricciones, así que los invariantes los hacen cumplir `catalog_dataset_policy.allowlist_problems`, la migración y las pruebas: varios datasets activos por organización; **como máximo un default y debe estar activo**; el proyecto es el de la organización; no vacío; sin duplicados; ningún dataset prohibido ni fuera del entorno.

## 4. Política pura (`backend/app/services/catalog_dataset_policy.py`)

Solo biblioteca estándar (sin BigQuery, FastAPI, red ni credenciales; una prueba lo verifica). Recibe la barrera como datos (`Barrier`).

- `evaluate_catalog_dataset(org, proyecto_org, allowlist, dataset|None, barrier)` → `DatasetDecision(allowed, project, dataset, reason, is_default)`. `None` = usar el default. Orden: formato → proyecto de la organización → allowlist organizacional → activo → prohibido → barrera del entorno. **No** consulta BigQuery.
- `evaluate_organization_config(proyecto, dataset, barrier)`: validación **estricta para escribir** `proyecto_bigquery`/`dataset_catalogos` de una organización (D13). Helper listo; **no está cableado** (F-B).
- `allowlist_problems`, `plan_backfill`: usados por la migración.
- Formato: dataset `[A-Za-z0-9_]{1,1024}` (reglas reales de BigQuery; sin guion); proyecto GCP 6–30 caracteres, minúsculas, dígitos y guion.
- Motivos: `invalid_format`, `no_default`, `not_in_organization_allowlist`, `inactive`, `forbidden_dataset`, `not_in_environment`. F-B los traducirá a `CATALOG_DATASET_INVALID` / `_NOT_ALLOWED` / `_NOT_FOUND` (400) y `_IMMUTABLE` (409) (D15).

## 5. Endurecimiento del cliente

`GovernedClient` (`bq_policy.py`):
- `get_dataset` ahora pasa por `dataset_guard` (`environments.check_dataset_ref`) **antes** de salir; sin guardia o sin referencia `proyecto.dataset` → `PermissionError` (falla cerrada).
- `list_datasets` queda **bloqueado** (las opciones saldrán de la allowlist, no de BigQuery; F-B).
- `install_test_guards` también bloquea `Client.list_datasets`.
Ningún uso interno existente cambia (no había llamadas a `get_dataset`/`list_datasets` en `app/`).

Orden de validación para quien cablee (D11): formato → organización → allowlist → barrera → **solo entonces** `get_dataset`, fallando cerrado. Nunca se consulta primero un dataset arbitrario.

## 6. Migración `scripts/migrate_catalog_dataset_allowlist.py`

`--environment development|production` obligatorio; dry-run por defecto; `--apply` escribe; producción exige `--allow-production` (incluso para el dry-run). Solo `bdccenter@grupogranauto.mx`. Idempotente (`CREATE TABLE IF NOT EXISTS` + INSERT parametrizado con `WHERE NOT EXISTS`).

Backfill: cada organización conserva `(proyecto_bigquery, dataset_catalogos)` como opción activa y default. **No** toca `catalogos.proyecto_bigquery/dataset_bigquery` ni `organizaciones`. Las anomalías (vacío, formato inválido, dataset prohibido, fuera del entorno) se **reportan** y esa organización no se migra. Una allowlist existente inconsistente (p. ej. duplicados) aborta `--apply` sin escribir. El dry-run muestra organizaciones inspeccionadas, filas a insertar, existentes, anomalías, rechazados y lo NO ejecutado; no imprime secretos.

### Orden de migraciones y despliegue productivos (NO ejecutados)

1. `scripts/migrate_field_structure_control.py`
2. `scripts/migrate_catalog_type.py`
3. `scripts/migrate_catalog_dataset_allowlist.py` (solo metadata: la allowlist puede migrarse antes de tener IAM)
4. **Grants IAM** con `scripts/grant_bigquery_access.py` (simulacro primero; solo si aplica, ver §15)
5. deploy

Los grants deben estar listos **antes del despliegue que permita elegir esos destinos**, no necesariamente antes de la migración de la allowlist: la allowlist solo dice qué está *permitido*; el IAM dice qué *puede hacer el runtime*. Con el backfill actual (cada organización conserva su dataset) no aparece ningún destino nuevo, así que el simulacro de hoy da 0 accesos faltantes.

## 7. Decisiones aprobadas (D7–D16)

D7 allowlist híbrida · D8 dataset **inmutable** tras crear el catálogo · D9 import-file puede elegir dataset con la misma validación · D10 un solo dataset → el frontend lo mostrará fijo/deshabilitado · D11 orden de validación (arriba) · D12 `MANAGE_CATALOG` crea, `IMPORT_FILE` importa, `SUPER_ADMIN` administra la allowlist, sin roles nuevos · D13 estricto al escribir, compatible al leer · D14 allowlist administrada por migración/script/SQL auditado, sin UI · D15 errores `detail={code,message}` · D16 extender `scripts/grant_bigquery_access.py` sin conceder IAM; la concesión real requiere Owner y autorización aparte.

## 8. Compatibilidad

Los catálogos existentes conservan su destino persistido; nada cambia para ellos. `create_catalog`, `import-file` y las rutas de organizaciones **no** están modificados en F-A.

## 9. IAM futuro

Un nuevo dataset destino requiere permisos del servicio sobre él. F-D extenderá `grant_bigquery_access.py` para **informar** lo que falta; no concede IAM ni usa `bdccenter` para elevar permisos.

## 10. Pasos

| Paso | Contenido | Estado |
|---|---|---|
| F-A | Metadata, migración, política pura, barrera, cliente | **Implementado** |
| F-B | Backend: endpoint de opciones, `create_catalog`, `import-file`, existencia real (`get_dataset`), auditoría | **Implementado** (la validación estricta de organizaciones queda como sub-bloque, ver §13) |
| F-C | Frontend: selector de dataset | Pendiente |
| F-D | DEV/E2E, extensión del script IAM | Pendiente |

## 11. Validación en DEV (F-A)

Con `bdccenter` en `base-maestra-gn` / `catalog_manager_dev`: dry-run (tabla inexistente, 1 fila a insertar), primera ejecución (tabla creada, 1 fila, default activo), segunda ejecución sin cambios; con organizaciones sintéticas: dataset prohibido y dataset vacío reportados como anomalía y no insertados, organización válida insertada; fila duplicada sintética → `--apply` abortado sin escribir; sintéticos eliminados. La fila de la organización real de DEV (`dev-org-demo`) queda en la allowlist.

## 12. F-B — backend de opciones y selección (implementado)

**Un solo punto de validación**: `app/services/catalog_dataset_service.py` (`catalog_dataset_service`). Las rutas, `create_catalog` e `import-file` no repiten reglas; las reglas puras siguen en `catalog_dataset_policy`. Secuencia, sin omitir pasos:
organización autorizada (la ruta) → dataset pedido o default → allowlist organizacional → barrera de entorno → existencia real (`get_dataset` por el cliente gobernado, falla cerrada) → persistir.

### Endpoint de opciones

`GET /organizations/{organization_id}/catalog-datasets` → `{"project": "...", "datasets": [{"dataset": "...", "is_default": true}]}` (el default primero).
- **Permiso**: `MANAGE_CATALOG` sobre ESA organización (ADMIN de la organización y SUPER_ADMIN; los mismos que crean e importan catálogos). VIEWER, EDITOR, sin rol y ADMIN de otra organización reciben 403 y no se toca BigQuery. No se amplían privilegios.
- La lista sale de `organization_catalog_datasets`, **no** de BigQuery (no se usa `list_datasets`). BigQuery solo confirma existencia. Solo filas **activas** que pasan la política (proyecto de la organización, no prohibido, dentro de la barrera) y existen.
- Una fila permitida cuyo dataset no existe o no se puede verificar **no se ofrece** (aviso interno en el log, sin datos sensibles) y no rompe la lista. Sin ninguna opción válida → `CATALOG_DATASET_NOT_AVAILABLE` (409); nunca un fallback a otro dataset.
- No devuelve IAM, secretos, datasets técnicos ni no permitidos. Sin caché en v1.

### Default y transición

Si la solicitud no envía dataset se usa la fila `es_default` activa. **Transición**: una organización **sin ninguna fila** en la allowlist (tabla aún no migrada u organización creada después de la migración) usa su propia configuración (`proyecto_bigquery`, `dataset_catalogos`) como única opción, y esa configuración **también** pasa por la barrera. En cuanto la organización tiene filas, la allowlist es la **única** autoridad: una allowlist con todo inactivo o rota no se esconde con el fallback. El fallback desaparece cuando la creación de organizaciones escriba su fila (sub-bloque de §13).

### `POST /catalogs`

Acepta `dataset_bigquery` (opcional). El proyecto **nunca** se selecciona: se deriva de la organización (un `proyecto_bigquery` enviado se ignora). `create_catalog` resuelve el destino **antes** de cualquier consulta de nombres, carpeta FTP, inserción, fila de control o campo: un dataset inválido deja 0 estado parcial (solo un rechazo auditado). Persiste `catalogos.proyecto_bigquery/dataset_bigquery`. La respuesta no incluye proyecto ni dataset. Normal y Objetivos se validan igual; el dataset no cambia las reglas de imágenes (Objetivos sigue sin imágenes) ni el tipo.

### `POST /catalogs/import-file`

El formulario acepta `dataset_bigquery` (vacío = default) y lo pasa a `create_catalog`: **misma** validación, ninguna lógica paralela. Objetivos sigue rechazado (`CATALOG_TYPE_IMPORT_NOT_SUPPORTED`). Sin dataset mantiene la compatibilidad (default de la organización).

### Errores (`detail = {code, message}`; nadie parsea mensajes)

| Código | HTTP | Cuándo |
|---|---|---|
| `CATALOG_DATASET_INVALID` | 400 | Formato inválido (vacío, espacios, puntos, tipo no texto…) |
| `CATALOG_DATASET_NOT_ALLOWED` | 400 | No está en la allowlist de la organización, inactivo, prohibido (metadata/backups) o fuera de la barrera del entorno |
| `CATALOG_DATASET_NOT_FOUND` | 400 | Permitido pero no existe o no se pudo verificar |
| `CATALOG_DATASET_NOT_AVAILABLE` | 409 | La organización no tiene ningún dataset válido (sin default o lista vacía) |
| `CATALOG_DATASET_IMMUTABLE` | 409 | Definido; ninguna ruta lo dispara hoy porque no existe forma de cambiar el dataset |

Si no se puede decidir por política, se prefiere `NOT_ALLOWED` antes de `NOT_FOUND` (la existencia solo se consulta después de la política).

### Auditoría

- Éxito (`CREATE_CATALOG`): `metadata = {tipo_catalogo, project, dataset}` (las claves no pueden llamarse `*_bigquery`: el saneador de auditoría descarta cualquier clave que contenga «query»). Actor y catálogo van en el evento.
- Rechazo por dataset (`CREATE_CATALOG` e `IMPORT_CATALOG_FROM_FILE`): `outcome = REJECTED`, `status_code` y `metadata.code` estable; sin listas de datasets ni mensajes de BigQuery.

### Inmutabilidad (D8)

No existe endpoint de cambio ni PUT/PATCH sobre `/catalogs/{id}`; solo el alta y la importación aceptan `dataset_bigquery` (una prueba lo vigila leyendo las rutas). Modificar otros campos no toca el dataset.

### Validación en DEV (F-B)

Con `bdccenter` en `base-maestra-gn` / `catalog_manager_dev`, backend real (usuario SINTÉTICO SUPER_ADMIN): opciones → un dataset (`raw_catalogos_dev`, default); crear sin dataset y explícito (Normal y Objetivos) → persisten `raw_catalogos_dev`; rechazados con 400 y sin filas nuevas: `catalog_manager_dev`, `catalog_manager`, `catalog_manager_backups`, `raw_catalogos` (nombre de PROD), `raw_catalogos_dev_zz`, `a b`, vacío; import-file sin dataset y explícito → OK; import-file con dataset prohibido → 400 sin catálogo; import-file Objetivos → rechazado. Los auditados quedan `REJECTED` con código. Sintéticos eliminados (filas y las 2 tablas físicas creadas por la importación). **No hay segundo dataset en DEV** (la barrera solo admite `raw_catalogos_dev`): probar selección real entre varias opciones queda para F-D, que necesita autorización específica para crear/usar un segundo dataset DEV, ampliar la barrera y preparar IAM si aplica. Un dataset inexistente permitido por la barrera no es alcanzable en DEV; se cubre con pruebas.

## 13. F-B.1 — D13: configuración BigQuery de organizaciones (implementado)

**Estricto al escribir, compatible al leer** para `proyecto_bigquery` y `dataset_catalogos`. Código: `catalog_dataset_service.validate_organization_write` (reutiliza `catalog_dataset_policy`; ni regex, ni lista de prohibidos, ni barrera duplicados), invocado solo desde `organization_service.create_organization` / `update_organization`.

### Arquitectura encontrada

`POST /organizations` y `PUT /organizations/{id}` (solo SUPER_ADMIN, `require_super_admin`, sin cambios). El PUT reemplaza **todos** los campos (nombre, código, proyecto, dataset, FTP, URL, colores): no hay PATCH. Antes de D13 no se validaba nada; un campo ausente era un 500 (`KeyError`). La lectura (`GET /organizations`, `get_organization`) no se toca.

### Reglas

- **Alta**: pareja obligatoria. Orden: formato (proyecto, dataset) → dataset no prohibido → barrera del entorno → [coherencia con allowlist, solo edición] → existencia real (`get_dataset`, solo si lo anterior pasó). Un rechazo no inserta nada.
- **Edición**: se valida el **estado final**. Un valor ausente (`None`) conserva el actual (solo dataset → `proyecto_actual + dataset_nuevo`; solo proyecto → `proyecto_nuevo + dataset_actual`; ambos → la pareja nueva). Los campos ausentes de la ruta ahora dan `CATALOG_DATASET_INVALID` (alta) o conservan el valor (edición) en vez de un 500.
- **Compatible al leer**: ninguna lectura valida. Una organización heredada fuera de la política sigue legible.
- **Configuración histórica**: si la edición deja la pareja **igual** a la guardada no se revalida (se puede renombrar, cambiar colores, FTP… sin una migración accidental, ni se consulta BigQuery). Cualquier **cambio** de la pareja debe terminar válido; así nunca se escribe una configuración nueva inválida.
- **Errores**: se reutilizan `CATALOG_DATASET_INVALID`, `_NOT_ALLOWED`, `_NOT_FOUND` (sin códigos nuevos). Auditoría: `CREATE_ORGANIZATION` / `UPDATE_ORGANIZATION` con `outcome=REJECTED`, `status_code`, `metadata.code`, actor y la organización si ya existe; sin dataset ni listas.

### Relación organización ↔ allowlist (casos A–D)

Fuente de verdad: **antes de migrar, `organizaciones`; después, `organization_catalog_datasets`** (se administra por script/SQL, D14). `organizaciones.dataset_catalogos` queda como espejo del default. El endpoint **no sincroniza ni escribe** la allowlist (cero operaciones atómicas entre tablas): solo **impide que la divergencia nazca por esta ruta**.

| Caso | Comportamiento |
|---|---|
| A. Sin filas (o tabla sin migrar) | La organización es la fuente: el cambio se valida por política/barrera/existencia y se acepta. |
| B. Migrada, default = dataset actual | Misma pareja: se acepta (sin cambios). Otro dataset: `NOT_ALLOWED`. |
| C. Varios datasets, cambio de default | `dataset_catalogos` debe ser el default activo; elegir otro dataset aunque esté en la allowlist se rechaza. Para cambiar el default: primero la allowlist (script/SQL) y luego alinear la organización. |
| D. Dataset válido por entorno pero fuera de la allowlist | Con filas: `NOT_ALLOWED`; sin filas: se acepta. |
| Cambiar el proyecto con filas activas | `NOT_ALLOWED` (las filas están atadas al proyecto de la organización; cambiarlo bloquearía la creación de catálogos). |

Las filas inactivas no cuentan. Una organización nueva no escribe fila: usa el fallback de transición de F-B (§12) y se incorpora re-ejecutando la migración idempotente. **Riesgo aceptado (v1)**: la comprobación contra la allowlist y el UPDATE de la organización no son atómicos. Se acepta porque la allowlist solo cambia mediante script (operación administrativa poco frecuente) y cualquier inconsistencia se rechaza en la siguiente escritura. No se resuelve con una transacción adicional. **Regla cerrada**: antes de migrar, `organizaciones.dataset_catalogos` es la fuente efectiva; con filas activas en la allowlist, esta es la autoridad y `dataset_catalogos` debe reflejar la fila `es_default = true`; si divergen, la escritura se rechaza (nunca una divergencia silenciosa).

### Validación en DEV

Con `bdccenter` en `base-maestra-gn` / `catalog_manager_dev` y organizaciones sintéticas `ZZ_ORG_DATASET_POLICY_*`: alta válida persiste; 10 altas inválidas (prohibido, `a b`, vacío, ausente, nombre de PROD, inexistente en la barrera, proyecto ajeno) → 400 con código y sin filas nuevas; edición con pareja igual, omitiendo campos y solo dataset → 200; dataset prohibido y proyecto fuera de barrera → 400 sin cambiar nada; organización histórica con dataset `catalog_manager_dev`: listada y legible, renombrable con la misma pareja, cambio a otro inválido rechazado, corrección a válida aceptada; con una fila de allowlist, misma pareja OK y cambio de proyecto rechazado, sin tocar la fila. Sintéticos eliminados.

## 14. F-C — frontend (implementado)

Solo frontend (el backend no cambió). Código: `src/lib/catalogDataset.ts` (lógica pura), `src/lib/useCatalogDatasets.ts` (hook), `src/components/CatalogDatasetSelector.tsx` (componente), cableado en `NewCatalogForm` (alta manual **e** importación, un solo selector).

- **Contrato leído del backend**: `GET /organizations/{id}/catalog-datasets` → `200 {project, datasets:[{dataset,is_default}]}` (default primero), `403` sin permiso, `409 CATALOG_DATASET_NOT_AVAILABLE`. `POST /catalogs` (JSON) e `import-file` (FormData) envían `dataset_bigquery`; **nunca el proyecto**.
- **Sección «Destino»**: `Proyecto` de solo lectura (viene de `project` de la respuesta; sin `name`, no forma parte del formulario) y `Dataset` elegido solo entre las opciones cargadas. Sin entrada libre: el reductor ignora cualquier valor que no esté en las opciones.
- **Un dataset**: se selecciona solo y queda fijo/deshabilitado con «Dataset asignado a esta organización». **Varios**: selector con el `is_default` del backend; si no llega default (o hay dos) no se elige ninguno («Selecciona un dataset») y no se puede crear. El default nunca se deduce por nombre.
- **Carga**: `AutoInsightsLoader` con «Cargando destinos disponibles...» (`role="status"`). Sin caché: una petición por organización y por recarga. Al cambiar de organización se limpia el dataset, se piden las opciones nuevas, el envío queda bloqueado durante la transición y una respuesta tardía de la organización anterior se ignora.
- **Estados**: error de carga (alerta + Reintentar, sin fallback del cliente a `raw_catalogos`); 403 («No tienes permiso para ver los destinos de esta organización.», sin datasets parciales); sin opciones («No hay datasets disponibles para esta organización.» + «Contacta a un administrador para configurar un destino.»). El botón «Crear catálogo» y el submit se bloquean sin un dataset válido.
- **Rechazos del servidor** (por **código**, nunca por el texto): `NOT_ALLOWED` → «El dataset seleccionado ya no está permitido.»; `NOT_FOUND` → «El dataset seleccionado ya no está disponible.»; `NOT_AVAILABLE` → mensaje de sin opciones. Los tres se muestran junto al selector, **recargan** las opciones y **no** reintentan ni eligen otro dataset en silencio (con varios opciones queda sin selección). `INVALID` → error general de configuración, sin corregir el valor.
- **Importación**: mismo selector; al adjuntar archivo el tipo sigue forzado a Normal; `dataset_bigquery` viaja explícito en el FormData (se envía el default cargado, no se deja vacío).
- **Normal y Objetivos** usan la misma sección; el dataset no cambia las reglas de imágenes ni toca el FTP.
- **Inmutabilidad**: el selector solo existe en el alta (una prueba lo verifica); ninguna pantalla de edición ofrece dataset.
- **Diseño y accesibilidad**: componentes existentes (`SectionCard`, `FormField`, `inputClass`, botones, `AutoInsightsLoader`, Lucide), solo tokens; etiquetas asociadas, `aria-invalid` + `aria-describedby` hacia el error, loader y alertas anunciados, texto e icono (no solo color). Sin scroll horizontal a 1440, 1024, 768 y 375 px.

### Evidencia

| Evidencia | Qué |
|---|---|
| **REAL DEV** (backend real, `bdccenter`, `base-maestra-gn`/`catalog_manager_dev`, usuario sintético SUPER_ADMIN) | Opciones: un dataset (`raw_catalogos_dev`), proyecto de solo lectura y dataset fijo; crear Normal y Objetivos con `dataset_bigquery` en el payload (sin proyecto) → 200; importar un CSV (tipo Normal, `dataset_bigquery` en el FormData) → 200. Sintéticos y la tabla física importada eliminados. |
| **SIMULATED RESPONSE** (respuestas simuladas en el navegador) | Varios datasets con default; varios sin default; sin opciones (409); 403; error 500 + Reintentar; rechazos `NOT_ALLOWED`, `NOT_FOUND` e `INVALID` al crear (una sola petición, recarga, sin selección automática). |
| **UNIT TEST** | `tests/catalogDataset.test.mjs` (35): reductor, selección, cambio de organización, errores por código, payloads, render del selector, inmutabilidad; ajustes en `catalogFolder` e `infrastructureVisibility`. |

El acceso de DEV se hizo con un arnés **temporal local** que omitía la pantalla de login de Firebase; se revirtió (`git checkout`) y no forma parte del código.

### Pendiente

- **Selección real entre varios datasets** en DEV: solo existe `raw_catalogos_dev` y la barrera solo admite ese. Queda para F-D (requiere autorización específica para crear/usar un segundo dataset DEV, ampliar la barrera y preparar IAM si aplica).
- F-D: E2E multi-dataset, extensión de `scripts/grant_bigquery_access.py` (sin conceder IAM), auditoría final y cierre.
- Escribir la fila de allowlist al crear una organización (retiraría el fallback de transición): decisión aparte.
- Producción: migraciones en el orden de §6 y deploy, sin autorización aún.

## 15. F-D — multi-dataset real, IAM y auditoría final

### Inventario DEV (solo lectura, `bdccenter`, `base-maestra-gn`)

62 datasets. Los únicos marcados como DEV de Catalog Manager (`environment=development`, `managed_by=catalog-manager`) son `catalog_manager_dev` (metadata, **prohibido** como destino) y `raw_catalogos_dev` (el destino actual, 0 tablas). Todo lo demás es producción/BI (`raw_*`, `int_*`, `bi_*`, `Catalogos`, `backup`, `catalog_manager`, `catalog_manager_backups`…) o de propósito desconocido (`prueba0`, `ai_tests`, `pruebas_bdc`): **no se asume por el nombre** y ninguno es un segundo destino DEV seguro. Conclusión: **no existe un segundo dataset DEV apropiado**; no se creó ninguno.

**Qué se necesitaría (requiere autorización separada)**: dataset `base-maestra-gn.raw_catalogos_dev_b`, ubicación `US` (igual que `raw_catalogos_dev`), etiquetas `environment=development` y `managed_by=catalog-manager`, solo para pruebas sintéticas; acceso OWNER de `bdccenter` (creador, igual que `raw_catalogos_dev`; DEV corre con la identidad ADC, no con la cuenta de servicio); añadir `("base-maestra-gn", "raw_catalogos_dev_b")` a `DEV_CATALOG_DESTINATIONS` en `environments.py` (cambio de código + prueba, que mantiene la barrera explícita); una fila no default en `organization_catalog_datasets` para `dev-org-demo` (por SQL auditado, D14); limpieza posterior (catálogos y tablas sintéticos, la fila y, si se decide, el dataset y su entrada de barrera).

### IAM actual (solo lectura)

- DEV: `raw_catalogos_dev` y `catalog_manager_dev` tienen OWNER para `projectOwners` y `bdccenter`; no hay cuenta de servicio (DEV usa ADC).
- PRODUCCIÓN: el simulacro de `grant_bigquery_access.py` (solo lectura) muestra que `catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com` **ya** tiene WRITER en los 8 datasets que usa (metadata + `raw_catalogos` de las 7 organizaciones). Con el backfill actual no falta ningún acceso.
- Un destino nuevo requeriría WRITER a nivel de dataset para esa cuenta, concedido por un Owner con autorización aparte. No se ejecutó ni se pidió ningún grant.

### Script `scripts/grant_bigquery_access.py` (extendido, sin ejecutar grants)

- Destinos = metadata (acceso técnico) + `dataset_catalogos` de las organizaciones activas + **todos los datasets activos de `organization_catalog_datasets`** (si la tabla aún no existe se omite; cualquier otro error de lectura aborta: falla cerrada).
- Cada destino pasa por la **barrera de producción** (`catalog_dataset_policy` + `environments`): un dataset prohibido, inválido o fuera de los destinos del entorno se informa como `OMITIDO` y **nunca** se lee ni se concede.
- Distingue *permitido en metadata* de *el runtime tiene IAM*: cada línea indica el origen (`[metadata]`, `[organizacion]`, `[allowlist]`) y `YA TIENE` / `AGREGARIA`; el resumen cuenta los faltantes y avisa que estar en la allowlist no implica IAM.
- Seguridad: simulacro por defecto; `--apply` exige `--environment production`; acceso solo WRITER a nivel de dataset (sin roles de proyecto ni administrativos); copia previa de los accesos; sin secretos. 17 pruebas nuevas (`test_grant_bigquery_access.py`).

### Orden y criterio

Ver §6 (orden final). Antes del despliegue: simulacro de `grant_bigquery_access.py` sin faltantes (o grants aplicados por un Owner).

### Costo adicional medido (DEV, aproximado, sin optimizar)

| Operación | Mediana |
|---|---|
| `get_dataset` de un dataset | ~340 ms |
| `SELECT` de la allowlist de una organización | ~1.0 s |
| `SELECT` de la organización (ya existía) | ~1.0 s |

Endpoint de opciones ≈ 1 s (organización) + 1 s (allowlist) + N × 0.34 s. `create_catalog`/`import-file` añaden ≈ 1 s (allowlist) + 0.34 s (`get_dataset`) a lo que ya hacían. Sin caché por decisión de v1; con una o pocas opciones es aceptable.

### Auditoría

Verificado en DEV real: los eventos `CREATE_CATALOG` llevan `tipo_catalogo`, `project`, `dataset` y el actor; los rechazos `REJECTED` llevan solo el código estable. No se registran listas de datasets, SQL ni mensajes de BigQuery; la respuesta de la API no expone proyecto/dataset al crear.

### Matriz de criterios

| Criterio | Estado | Evidencia | Acción |
|---|---|---|---|
| Allowlist por organización, invariantes, backfill idempotente | PASS | 33+13 pruebas; DEV real (dry-run, 1.ª/2.ª ejecución, anomalías, duplicado) | — |
| Política pura y barrera explícita por entorno; metadata ≠ destino | PASS | pruebas de política y `environments`; DEV | — |
| `get_dataset` gobernado, `list_datasets` bloqueado | PASS | pruebas de cliente | — |
| Validación estricta de organizaciones (D13), lectura compatible | PASS | 30 pruebas; DEV con organizaciones sintéticas e histórica | — |
| Endpoint de opciones y permisos | PASS | 52 pruebas; DEV real con un dataset | — |
| `POST /catalogs` e `import-file` con dataset (Normal/Objetivos), 0 estado parcial | PASS | pruebas; DEV real (create Normal/Objetivos, import CSV) | — |
| Errores estables, auditoría, inmutabilidad | PASS | pruebas; auditoría en DEV real | — |
| Frontend con un dataset (fijo, proyecto de solo lectura, create, import) | PASS | 35 pruebas; REAL DEV | — |
| Frontend con varios/default/sin default/loading/error/403/sin opciones | PARTIAL | UNIT TEST + SIMULATED RESPONSE (no REAL DEV) | Cerrar con el E2E multi-dataset |
| Responsive y accesibilidad | PASS | 1440/1024/768/375 sin scroll horizontal; etiquetas, aria, loader | — |
| **Selección real entre múltiples datasets (A y B, tabla física y vista `__calc` en el elegido, importación en A y B)** | **NOT VERIFIED / BLOCKED BY DEV ENVIRONMENT** | No existe un segundo dataset DEV seguro | Autorizar la creación de `raw_catalogos_dev_b` y la barrera DEV |
| Cambio de organización con destinos reales | NOT VERIFIED | Solo hay una organización DEV; cubierto por pruebas unitarias | Cerrar con el E2E multi-dataset |
| Script IAM consciente de la allowlist (sin conceder) | PASS | 17 pruebas; simulacro PROD de solo lectura: 8 destinos, 0 faltantes | — |
| Grants IAM reales / migraciones productivas / deploy | OUT OF SCOPE | Requieren Owner y autorización aparte | Ver orden en §6 |
| Costo adicional documentado | PASS | Medición DEV | — |

### Estado final

**NO LISTO PARA CERRAR**: el criterio de selección real entre múltiples datasets queda *NOT VERIFIED / BLOCKED BY DEV ENVIRONMENT* y es obligatorio. Desbloqueo: autorización para crear `raw_catalogos_dev_b`, ampliar la barrera DEV y ejecutar el E2E multi-dataset (con el arnés local temporal de login).

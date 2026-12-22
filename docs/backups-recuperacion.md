# Respaldos y recuperación (A-20)

Objetivo: poder responder **qué** se respalda, **cada cuánto**, **dónde**, **por cuánto tiempo**, **cómo** se restaura,
**cómo** se valida y **quién** puede hacerlo. Estado: **PARCIAL** — datos de BigQuery con backup y restore
verificados; las **imágenes del FTPS no tienen recuperación verificable** (ver "Imágenes").

## Dominios de datos

| Dominio | Dónde vive | Cómo se recupera |
|---|---|---|
| Código | Git | clonar el repositorio |
| Secretos | Secret Manager | versiones propias del secreto (no se respaldan en A-20) |
| Datos (BigQuery) | `catalog_manager` + tablas de catálogo | **este documento** |
| Imágenes | FTPS `/public_html/Fotos/{Organizacion}/APV/` | **pendiente** (hosting; A-05 cancelada) |

A-20 no copia `.env`, ADC, JSON de cuentas de servicio, contraseñas, tokens ni claves de API.

## Inventario (verificado 2026-10-22, solo lectura)

| Recurso | Clase | Crítico | Cambia | Filas | Respaldo | Restore verificado |
|---|---|:-:|---|--:|---|---|
| `catalog_manager.organizaciones` | CONTROL | sí | poco | 11 | snapshot | sí |
| `catalog_manager.storage_config` | CONFIGURACIÓN | sí | casi nunca | 1 | snapshot | sí |
| `catalog_manager.usuarios` | CONTROL | sí | poco | 3 | snapshot | sí |
| `catalog_manager.usuario_organizacion` | CONTROL (roles) | sí | poco | 5 | snapshot | sí |
| `catalog_manager.catalogos` | CONTROL | sí | poco | 5 | snapshot | sí |
| `catalog_manager.catalogos_campos` | CONTROL | sí | poco | 26 | snapshot | sí |
| `catalog_manager.auditoria` | AUDITORÍA | sí | cada operación | 66 | snapshot | sí |
| `catalog_manager.usuario_catalogo`, `organizacion_dominios`, `filtros_guardados`, `preferencias_catalogo` | CONTROL (acceso, dominios, preferencias) | sí | poco / según uso | — | snapshot (D1, local; pendiente de ejecutar en producción) | por verificar |
| `catalog_manager.usuario_perfil`, `puestos`, `usuario_vista` | CONTROL (Usuarios; **aún no existen en producción**) | sí | según uso | — | snapshot opcional: se omiten si no existen y se respaldan solas al migrarse | por verificar |
| `catalog_manager.organization_catalog_datasets`, `catalog_identity_control`, `catalog_field_structure_control`, `imagenes_pendientes` | CONTROL (datasets por organización, controles de catálogo, imágenes pendientes) | sí | poco / según uso | — | snapshot (D1.2, local; pendiente de ejecutar en producción) | por verificar |
| `catalog_manager.catalog_reference_reservations`, `operaciones_registro_imagen` | CONTROL (funcionalidades **aún no activadas**) | sí | según uso | — | snapshot opcional (D1.2) | por verificar |
| `catalog_manager.ref_ctl_c_<32 hex>` / `ref_ctl_o_<32 hex>` | CONTROL de llaves de referencia (**hoy no hay ninguna**) | sí | según uso | — | snapshot dinámico (D1.2: se descubren por patrón exacto) | por verificar |
| 4 tablas de catálogo administradas (2 proyectos) | CATÁLOGOS | sí | según uso | 0–5 | snapshot | sí (una por clase) |
| Imágenes `Fotos/<Org>/APV/` | IMÁGENES | sí | según uso | — | **ninguno verificable** | no |

- Las tablas de control suman unos 0,02 MB; las de catálogo, menos de 1 KB. El costo de un respaldo diario es despreciable.
- Los catálogos salen de `catalog_manager.catalogos` (proyecto, dataset, tabla), **no** de una lista manual, y solo se
  respaldan si la tabla existe y lleva las etiquetas `managed_by=catalog-manager` y `catalogo_id=<id>` (A-06). Hoy: 5
  catálogos registrados, 4 con tabla (`nis_fandi` está registrado pero su tabla aún no se creó), repartidos en
  `base-maestra-huerpel` y `base-maestra-mena`.
- Las organizaciones actuales usan los proyectos `base-maestra-delbravo`, `-gn`, `-huerpel`, `-mena`, `-sado`,
  `-sierra` y `gasme-bi` (dataset `raw_catalogos`). No hay otras tablas administradas hoy; el script recalcula la lista
  en cada ejecución. **No se respalda nada más** de esos proyectos (son compartidos).

### Cobertura (D1 + D1.2) y tablas ausentes

Clases: **E** = esperada (`CONTROL_TABLES`; si falta ⇒ `MISSING_REQUIRED`, código 2), **O** = opcional
(`OPTIONAL_CONTROL_TABLES`; si falta ⇒ `SKIPPED_MISSING_OPTIONAL`, código 0; si existe se respalda **siempre**),
**D** = dinámica (descubierta en cada ejecución). La clase se decide **por el nombre de la tabla**, no por etiquetas.

| Tabla | Clase | Datos personales / sensibilidad | Pasa a esperada cuando… |
|---|:-:|---|---|
| `organizaciones`, `storage_config`, `organizacion_dominios`, `organization_catalog_datasets` | E | no | — |
| `usuarios`, `usuario_organizacion`, `usuario_catalogo`, `filtros_guardados`, `preferencias_catalogo`, `auditoria` | E | `backup_pii=true` | — |
| `catalogos`, `catalogos_campos`, `catalog_identity_control`, `catalog_field_structure_control` | E | no | — |
| `imagenes_pendientes` | E | `backup_sensitivity=files` (rutas de archivo) | — |
| `puestos` | O | no | migración de Usuarios aplicada |
| `usuario_perfil`, `usuario_vista` | O | `backup_pii=true` | migración de Usuarios aplicada |
| `catalog_reference_reservations` | O | no | migración CAT-LOOKUP aplicada y llaves de referencia habilitadas |
| `operaciones_registro_imagen` | O | `backup_pii=true` y `backup_sensitivity=files` (E3.2 guarda en `datos` el JSON del registro recibido, hasta 24 h) | `IMAGE_OPERATIONS` distinto de `off` |
| `ref_ctl_c_<32 hex>`, `ref_ctl_o_<32 hex>` | D | no | (se respalda en cuanto aparece) |

Resultado: **15 E, 5 O y las D que existan**. El respaldo de una tabla que falla no detiene las demás.

**Descubrimiento de `ref_ctl_*` (D):** un listado paginado de tablas (sin SQL) **solo** del dataset de control de
origen (`catalog_manager`; en la prueba aislada, el dataset de prueba). Solo se aceptan los nombres que cumplen
exactamente `ref_ctl_[co]_[0-9a-f]{32}` (la misma expresión que usa la aplicación); cualquier otro nombre desconocido
se **ignora** y se informa en `unclassified_tables` (aviso, no se respalda ni cambia el código de salida). Nunca se
respalda por prefijo. `--max-dynamic` (por defecto 200): si se supera, código 2 y **ningún** snapshot dinámico.
Completitud: si `catalogos` tiene catálogos con `proteccion_estado` no nulo y falta su `ref_ctl_c_*`, se avisa en
`missing_reference_controls` y el código es 2 (si la columna no existe, no cuenta como fallo). Cada catálogo protegido
exige además el control de su organización (`ref_ctl_o_*`). Si no se puede leer el esquema de `catalogos`, no se sabe
qué catálogos exigen control y el respaldo queda incompleto.

**Catálogos sin copia:** `catalogs_skipped` del manifiesto los enumera con su motivo. Solo `NOT_INITIALIZED` deja el
respaldo completo; los demás dan código 2 y no permiten certificar una recuperación integral.

| Motivo | Cuándo |
|---|---|
| `NOT_INITIALIZED` | El operador lo declaró con `--uninitialized <catalogo_id>` y la auditoría no tiene ninguna operación correcta que pruebe que la tabla existió. |
| `EXPECTED` | La auditoría muestra que la tabla existió (creación o eliminación de la tabla, importación, exportación, alta, edición, baja, historial o imagen), se declare o no. |
| `UNDETERMINED` | Sin declaración, o no se pudo leer la auditoría. |
| `UNMANAGED` | La tabla existe sin las etiquetas: tiene datos que no se copian. |

La declaración no se guarda: se repite en cada respaldo, y queda en `uninitialized_declared`. La auditoría solo sirve
de contraprueba; que no tenga eventos no basta para eximir (puede haber huecos).

**Regla de dos capas para pasar una opcional a esperada:**
1. *Puerta de activación (runbook):* antes de activar la funcionalidad (aplicar la migración de Usuarios; aplicar la
   migración CAT-LOOKUP y habilitar las llaves de referencia; poner `IMAGE_OPERATIONS` distinto de `off`) deben
   cumplirse: (a) la tabla existe y está verificada por metadatos; (b) un respaldo cuyo manifiesto la muestra `CREATED`;
   (c) el commit que la mueve de `OPTIONAL_CONTROL_TABLES` a `CONTROL_TABLES` (con `RESTORE_ORDER` y pruebas) está
   integrado **antes** de activar. Sin las tres, no se activa.
2. *Parámetro explícito:* `backup --require <tabla>` (repetible) vuelve esperada una opcional **solo en esa ejecución**
   (si falta ⇒ código 2) y el manifiesto la registra en `required_by_flag`. Solo acepta opcionales conocidas.
   Útil para el respaldo previo a una activación sin tocar el código.

**Códigos de salida de `backup`:**

| Código | Significado |
|:-:|---|
| 0 | Respaldo completo (las opcionales ausentes, las tablas no clasificadas y los catálogos `NOT_INITIALIZED` no cuentan). |
| 2 | Incompleto: falta una esperada (`MISSING_REQUIRED`), permisos insuficientes (`FORBIDDEN`, nunca se trata como «no existe»), fallo de una tabla (`FAILED`), descubrimiento incompleto (`discovery_complete=false`, p. ej. error a mitad de la paginación), tope de dinámicas superado, catálogo protegido sin su control, error al leer `catalogos` o su esquema, tabla de catálogo sin administrar, catálogo sin tabla no exento (`catalogos_sin_tabla`) o respaldo interrumpido. El motivo queda en `problems`. |
| mensaje | Error de uso (p. ej. `--require` con un nombre no opcional, `--test-dataset` no válido, `--apply` sin `--environment production`): no se hace nada. |

`verify` sale con 1 si no coincide. Los errores se registran solo por clase (`Forbidden`, `NotFound`…), nunca con el
mensaje de la API.

**Manifiesto v2 (aditivo):** además de lo anterior, `schema_version: 2`, `required_by_flag`, `dynamic_discovered`,
`dynamic_over_limit`, `unclassified_tables`, `discovery_complete`, `discovery_error`, `missing_reference_controls`,
`forbidden`, `failed`, `problems`, `complete`, `exit_code`, `interrupted`, `completed_items` y, por tabla, `class`,
`required_by_flag`, `snapshot_time` (de `snapshotDefinition.snapshotTime`, cuando BigQuery lo informa) y, si falló, el
tipo de error. Con `--manifest` se guarda tras cada tabla y siempre al final (también si una excepción corta el
proceso: `interrupted=true`, tablas no procesadas como `PENDING`), con su `.sha256`. Repetir el mismo tier y día
completa lo que faltó (`SKIPPED_EXISTS` para lo ya creado).

**Compatibilidad histórica:** los nombres de snapshot no cambian (`<tier>_<YYYYMMDD>_<ctl|cat>_<id>`; las dinámicas,
`<tier>_<YYYYMMDD>_ctl_ref_ctl_c_<32 hex>`), así que los snapshots ya creados (p. ej. `daily_20261217_*`) siguen pasando
los guardias y se restauran igual; el destino `restore_ref_ctl_c_<32 hex>_1` cabe en el límite del guardia.
`load_manifest` y `verify --manifest` aceptan manifiestos v1 (sin campos nuevos ni `.sha256`). Los snapshots históricos
no llevan `backup_pii`/`backup_sensitivity`; por eso la clasificación es por nombre.

## Estrategia por capas

| Capa | Qué da | Estado |
|---|---|---|
| 1. Time Travel | volver atrás hasta **7 días** (`maxTimeTravelHours=168`, valor real, el máximo) + 7 días de fail-safe solo recuperables por Google | activo (nativo); no se cambió |
| 2. **Snapshots** | copia inmutable de solo lectura, con esquema, particiones y clustering; vence sola | **implementada y probada** |
| 3. Export a GCS (Parquet) | copia fuera de BigQuery | **no implementada** (ver motivo) |

Por qué snapshots y no export: las tablas son diminutas, un snapshot es instantáneo, no duplica almacenamiento hasta que
la base cambia, conserva el esquema exacto y se restaura con una sentencia (`CREATE TABLE … CLONE`). Un export a CSV
perdería tipos (NULL, JSON, TIMESTAMP); Parquet los conserva, pero exige un bucket adecuado y el único conocido,
`gs://base_maestra_data`, **no es adecuado**: lo usan otros sistemas (decenas de CSV de cargas), no tiene bloqueo de
acceso público documentado y su política es compartida. Propuesta si se quiere la capa 3: un bucket nuevo, ubicación
`US`, `uniform bucket-level access`, *public access prevention* **enforced**, cifrado por defecto de Google
(suficiente), prefijo `catalog-manager-backups/{control|catalogs/<catalog_id>}/YYYY-MM-DD/`, Parquet.

Limitación asumida: los snapshots están en el mismo proyecto (`base-maestra-gn`). Protegen contra borrado accidental,
errores de la app y corrupción; **no** contra la pérdida total del proyecto. Para eso sirve la capa 3.

## Dónde, cómo se nombra y cuánto dura

- Dataset `base-maestra-gn.catalog_manager_backups` (ubicación `US`, igual que las tablas de origen; creado en A-20).
  Acceso: **solo** `projectOwners` y `bdccenter`; se quitaron `projectReaders` y `projectWriters` (los respaldos
  contienen usuarios y roles) y **la cuenta de servicio de la app no tiene acceso**, de modo que una app comprometida
  (R-06) no puede borrar sus respaldos. Nada de esto es público.
- Nombre: `<tier>_<YYYYMMDD>_<ctl|cat>_<tabla | catalogo_id>`, p. ej. `daily_20261022_ctl_usuarios`. Sin correos ni datos.
- Un snapshot por tabla y día. Si existe, **se omite** (nunca `CREATE OR REPLACE`, no se sobrescribe historia).
- Cifrado en reposo: el de Google por defecto (sin KMS propio).

| Tier | Cuándo (`--tier auto`) | Retención (vencimiento nativo del snapshot) |
|---|---|---|
| `daily` | todos los días | 30 días |
| `weekly` | domingos | 12 semanas (84 días) |
| `monthly` | día 1 | 12 meses (365 días) |
| `manual` | a demanda | 30 días |

No hay limpieza que mantener: cada snapshot lleva `expiration_timestamp`.

Opciones sin efecto si no se indican (ninguna alarga la retención):

- `backup --pii-retention-days N` (1–365) acorta el vencimiento de los snapshots con datos personales (propuesta P13: 90 días,
  **sin decidir**). Solo vale para los snapshots que se crean en esa ejecución: uno que ya existía (`SKIPPED_EXISTS`) **no se
  modifica**. Con la opción, el manifiesto registra `pii_retention_days`, el `expires` de un snapshot existente es el leído de
  sus metadatos (`null` si no se puede comprobar) y el de una tabla sin snapshot creado es `null`.
- `restore --expire-days N` (1–30) hace que la copia restaurada venza sola; sin ella vive hasta `drop-restore`, porque un clon no
  hereda el vencimiento del snapshot. Con la opción, la copia **nunca vence después que su snapshot**: si al snapshot le queda
  menos, se recorta y el log lo dice (en dry-run no se consulta el snapshot). En la prueba aislada (`--test-dataset`), donde las
  tablas vencen a las 24 h, solo se admite `--expire-days 1` y, sin la opción, la copia vence igualmente a las 24 h.

## RPO y RTO (objetivos técnicos propuestos; no son un SLA corporativo)

- **RPO: 24 h** con el respaldo diario (menos con Time Travel dentro de los 7 días: hasta el segundo exacto).
- **RTO medido**: restaurar las 7 tablas de control + 1 catálogo y verificarlas tomó del orden de **1–2 minutos en
  total** (cada `CREATE TABLE … CLONE` tarda segundos). Un catálogo grande escalaría con su tamaño; hoy no hay ninguno.
  Un restore productivo suma el tiempo de decisión y de cambio de puntero (ver abajo).

## Inicialización del dataset (`init`)

`init` crea el dataset con sus accesos definitivos en la misma petición (propietarios del proyecto y la cuenta que lo
crea): no hay un momento con lectores o editores del proyecto. La petición lleva además la marca `cm_init=pending`, que
se retira al confirmar los accesos. Si el proceso se corta, repetir `init --apply` retira solo `projectReaders` y
`projectWriters` de un dataset **con esa marca**. Un dataset sin marca que tenga esos accesos no se modifica: `init`
termina con error para revisarlo a mano. Comportamiento real de BigQuery pendiente de validar en DEV.

## Procedimiento de backup (manual)

Requiere sesión de `bdccenter@grupogranauto.mx` (el script aborta con otra cuenta). Todo `--apply` exige además `--environment production` (A-21: la identidad no decide dónde se escribe; estos respaldos son de PROD y el script no tiene modo DEV). Desde la raíz del repositorio:

```powershell
backend\.venv\Scripts\python scripts\backup_catalog_manager.py backup                 # dry-run: muestra tablas y SQL
backend\.venv\Scripts\python scripts\backup_catalog_manager.py backup --apply --environment production   # crea los snapshots (A-21: explícito)
backend\.venv\Scripts\python scripts\backup_catalog_manager.py list
```

`--manifest <ruta>` con `--apply` guarda un JSON (backup_id, fecha, tier, tabla origen/destino, filas, estado, huella del
esquema; sin datos) y su huella `<ruta>.sha256`. `--with-hash` añade el hash lógico de cada snapshot (lee las tablas; costo
despreciable con los tamaños actuales). **No lo guardes dentro del repositorio** (`backup-manifest-*.json` está en `.gitignore`).

**Datos personales:** los snapshots de las tablas con correos, nombres, teléfonos o referencias de fotografía (`PII_TABLES`) llevan la
etiqueta `backup_pii=true`; los de tablas con rutas de archivo (`imagenes_pendientes`, `operaciones_registro_imagen`) llevan
`backup_sensitivity=files`. Las dos etiquetas son independientes: `operaciones_registro_imagen` lleva ambas, porque con E3.2 su columna
`datos` puede contener datos personales del registro recibido; sigue siendo una tabla opcional (se omite mientras no exista). El dataset `catalog_manager_backups` no tiene acceso de la cuenta de servicio de la app; el log y el manifiesto
nunca contienen datos (solo nombres, conteos, hashes y huellas). Limitación: un usuario eliminado sigue en los snapshots hasta que vencen (30 días diario, 365 mensual).

**Prueba aislada (`--test-dataset`, preparada; no ejecutada):** `--test-dataset catalog_manager_recovery_test_<sufijo>` hace que
origen, snapshots y restauraciones vivan en ese dataset (prueba de recuperación con datos sintéticos); no se respaldan tablas
de catálogo y `init` lo crearía con vencimiento de tablas de 24 h. Cualquier otro nombre se rechaza (en particular
`catalog_manager`, `catalog_manager_backups`, `catalog_manager_dev` y `raw_catalogos*`). Escribir sigue exigiendo
`--apply --environment production`. Su ejecución requiere una autorización propia.

**Límite de 24 h de la prueba aislada (verificable).** Ninguna tabla *nueva* de la prueba (snapshot o restauración) vence más allá
de `ahora + 24 h`, sea cual sea el nivel (`daily`, `weekly`, `monthly`, `manual`, `auto`), `--pii-retention-days` o `--expire-days`:
un `expiration_timestamp` explícito sustituye al vencimiento por defecto del dataset, así que el script lo fija siempre y lo
recorta a ese límite.
- `backup`: el plan, el DDL y el manifiesto llevan el vencimiento recortado; el manifiesto añade `test_retention_limit` (el
  límite, `null` fuera de la prueba) y, con `--apply`, el log y el manifiesto dejan constancia si BigQuery informa un
  vencimiento mayor tras crear (`retention_exceeds_limit`). Una protección final aborta antes de crear si algo superara el límite.
- `restore`: la copia lleva **siempre** un vencimiento explícito (con o sin `--expire-days`; por defecto 24 h) y nunca vence
  después que su snapshot. `--expire-days` mayor que 1 se rechaza.
- Snapshots que ya existían (`SKIPPED_EXISTS`): **no se modifican**. Ahora, con o sin `--pii-retention-days`, el manifiesto y el log
  informan su vencimiento **real** (metadatos; `null` si no se puede comprobar): el manifiesto siempre, y el log en la
  prueba aislada o con `--pii-retention-days` en los snapshots con datos personales. En la prueba, si vence después del límite o no vence,
  se marca `retention_exceeds_limit`, el log dice «INCUMPLE», el manifiesto añade el problema `retencion_de_prueba_excedida` y el
  respaldo termina con código 2 (no se oculta). Se resuelve esperando su vencimiento o retirándolo a mano con una autorización específica
  (`drop-restore` solo borra copias `restore_*`, no snapshots).
- Días fuera de rango (0, negativos, `--expire-days` > 30, `--pii-retention-days` > 365, no enteros) se rechazan antes de enviar nada,
  también al usar la clase directamente.

**Decisión de política pendiente (no se aplicó):** con vencimiento (`--expire-days` o prueba aislada), la copia restaurada no
vive más que su snapshot (decisión técnica de la corrección anterior). **Sin `--expire-days`, fuera de la prueba aislada,
la copia no vence sola**, tampoco si tiene datos personales: retirarla con `drop-restore`. Además, fuera de la prueba aislada el nivel sigue definiendo la retención (30/84/365 días). Si el Owner quiere un
máximo distinto para restauraciones de producción, es una decisión aparte; esta corrección no toca la política productiva.

**Etiqueta de consumo (`--qa-activity`, K04):** con `--qa-activity <actividad>` (o la variable `CATALOG_BACKUP_QA_ACTIVITY`;
la opción manda) cada trabajo de BigQuery que envía el script lleva la etiqueta de trabajo `qa=<actividad>`, para atribuir y
conciliar su consumo por etiqueta. La actividad admite solo `[a-z0-9_-]`, de 1 a 63 caracteres y debe empezar con letra o
dígito; cualquier otro valor aborta antes de abrir el cliente y el mensaje no lo repite (no usar correos, nombres, rutas ni
credenciales). Sin actividad no se envía configuración de trabajo: el comportamiento es el anterior. La etiqueta no cambia el SQL,
las etiquetas de las tablas, el manifiesto, el hash ni el número de trabajos o de solicitudes de metadatos.

## Procedimiento de restore

1. **Restaurar a una tabla temporal, nunca encima de producción.**

```powershell
backend\.venv\Scripts\python scripts\backup_catalog_manager.py restore --snapshot daily_20261022_ctl_usuarios --target restore_usuarios_1 --apply --environment production
backend\.venv\Scripts\python scripts\backup_catalog_manager.py verify  --snapshot daily_20261022_ctl_usuarios --target restore_usuarios_1
```

   `restore` crea la tabla **nueva** `catalog_manager_backups.restore_*` (falla si ya existe). `verify` compara
   esquema, particiones/clustering, número de filas y un hash lógico (`FARM_FINGERPRINT` de cada fila) contra el
   snapshot, sin sacar datos; con `--manifest <ruta>` (cuya huella SHA256 se comprueba antes) compara además filas, esquema y
   hash lógico contra lo registrado al respaldar. El destino no puede estar en `catalog_manager` ni en un dataset de catálogos.
2. Inspeccionar la tabla restaurada (solo `bdccenter`).
3. **Escalar a restore productivo** (decisión humana, con respaldo previo de la tabla actual):
   - Primero un snapshot `manual` de la tabla actual. **Si ya hubo un `manual` ese día (UTC), no se crea otro**
     (`SKIPPED_EXISTS`, con código 0): comprobar en el manifiesto que `snapshot_time` de la tabla es de ahora. Si no lo
     es, el estado actual no está respaldado; no continuar sin una copia aparte, autorizada para ese caso.
   - Para recuperar filas concretas: `INSERT … SELECT` desde la tabla `restore_*` filtrando por clave.
   - Para reemplazar la tabla completa: renombrar/copiar con una sentencia revisada por dos personas, fuera de este script.
4. Limpiar: `drop-restore --target restore_usuarios_1 --apply --environment production` (solo borra tablas `restore_*` del dataset de respaldos).

**Orden recomendado de restauración de tablas de control** (de padres a hijos, del modelo real):
`organizaciones` → `storage_config` → `organizacion_dominios` → `organization_catalog_datasets` → `puestos`* → `usuarios` →
`catalogos` → `catalogos_campos` → `catalog_identity_control` → `catalog_field_structure_control` →
`catalog_reference_reservations`* → `ref_ctl_o_*`* → `ref_ctl_c_*`* → `usuario_organizacion` → `usuario_catalogo` →
`usuario_perfil`* → `usuario_vista`* → `filtros_guardados` → `preferencias_catalogo` → `imagenes_pendientes` →
`operaciones_registro_imagen`* → `auditoria` (última, siempre a tabla paralela) (\* opcional o dinámica: solo si existe el snapshot).
`restore-plan --snapshot-date YYYYMMDD` imprime los comandos en ese orden sin conectarse; con `--snapshot-list <archivo>`
(salida de `list`, uno por línea) marca como **NO DISPONIBLE** los snapshots que no existen, en vez de fallar, e incorpora
las `ref_ctl_*` de ese tier y día.
Los snapshots de un mismo respaldo se crean uno tras otro (segundos): no hay un punto en el tiempo común entre tablas
(`snapshot_time` por tabla en el manifiesto). Si una restauración exige coherencia entre tablas, hacer el respaldo previo
con las escrituras en pausa. Si `catalog_identity_control` o `catalog_field_structure_control` restauradas son más
antiguas que `catalogos`, se reparan con su script idempotente de backfill (no a mano); las `ref_ctl_*` se restauran
desde su snapshot (no se recrean en silencio).
`usuario_perfil` conserva **referencias** a fotografías: restaurar la tabla no restaura los archivos (ver "Imágenes").

**Auditoría**: restaurar siempre a una tabla paralela (`restore_*`) para investigar; no mezclar filas históricas con la
tabla viva (duplicaría eventos). La arquitectura inmutable/append-only es A-32.

Propiedades al restaurar con `CLONE` desde un snapshot: se recuperan **esquema, tipos (NUMERIC, JSON, TIMESTAMP, NULL),
particiones, clustering y las etiquetas de la tabla original** (`managed_by`, `catalogo_id`). No se restauran
permisos IAM de la tabla ni vistas/rutinas que dependan de ella (se recrean aparte). El snapshot lleva además las
etiquetas `backup_tier`, `backup_of`, `backup_kind`, `backup_pii` y, en las tablas con rutas de archivo, `backup_sensitivity`.

## Prueba realizada (2026-10-22)

1. **Controlada, con datos sintéticos** (tabla `a20_test_src`, particionada por fecha y con clustering, con INT64, STRING,
   NUMERIC, BOOL, TIMESTAMP, DATE, JSON, NULL, cadena vacía y acentos): snapshot → se modificó una fila y se borraron
   dos → `restore` a tabla temporal → `verify`: 3 filas, esquema, partición, clustering y hash lógico **idénticos al
   snapshot** (el origen modificado tenía 1 fila y hash distinto). Etiquetas originales recuperadas. Limpieza: tabla
   restaurada, snapshot y tabla de prueba eliminados.
2. **Real**: `backup --apply` creó 11 snapshots (7 de control y 4 de catálogo; vencen 2026-11-21). Segunda ejecución:
   11 `SKIPPED_EXISTS` (idempotente). Se restauraron a tablas temporales las 7 tablas de control y un catálogo
   (`nis_apv_app_prueba_2`): `verify` OK en las 8 (filas 11, 1, 3, 5, 26, 5, 66 y 5; esquema, hash lógico). Producción
   no se tocó (mismos conteos antes y después). Las tablas `restore_*` se eliminaron; se conservan los 11 snapshots
   reales como primer respaldo (vencen solos).

## Imágenes (FTPS) — PENDIENTE

Las imágenes están en `/public_html/Fotos/{Organizacion}/APV/` del hosting. **No hay recuperación verificable**:

- No se pudo comprobar desde aquí si el hosting (Neubox/cPanel) hace copias, con qué frecuencia ni si se pueden restaurar.
- **No se creó un respaldo por FTPS**: la cuenta actual ve todo el hosting (`.env`, `.cpanel`, `public_html`, otros
  sitios; A-05 está cancelada) y automatizar una copia con ella ampliaría el riesgo; además copiaría contenido ajeno.
- Camino si el hosting autoriza algún día una cuenta exclusiva (A-05 está cancelada): con una cuenta FTP enjaulada en `Fotos/`, copiar solo `Fotos/<Org>/APV/` a un
  bucket nuevo (prefijo `catalog-manager-backups/images/`) y probar la restauración de un archivo. Mientras tanto,
  pedir al responsable del hosting la política de backups de cPanel y una prueba de restauración de `Fotos/`.

Los registros de BigQuery conservan los nombres de imagen; la pérdida de los archivos no se recupera con estos snapshots.

**Fotografías privadas de usuario (PROPUESTA, no implementada ni autorizada).** Viven en el FTPS privado, no en GCS (A-34 cancelada):
`FotosPrivadas/<Org>/Usuarios/<usuario_id>/<aleatorio>.png`; la referencia está en `usuario_perfil.foto` y `foto_anterior`.
Fases propuestas, cada una con autorización propia: (1) inventario de solo lectura por MLSD/NLST (nombre, tamaño, fecha; sin contenido) y
conciliación contra las referencias del snapshot de `usuario_perfil` (huérfanas y faltantes), con huella SHA256 del inventario;
(2) si el hosting permite una cuenta enjaulada a `FotosPrivadas/`, copia cifrada a un destino privado con retención y acceso
restringidos (datos personales) y restauración probada con un archivo sintético; (3) hasta entonces, la restauración de la
tabla no garantiza las imágenes. Sin cuenta enjaulada no se automatiza (A-05 cancelada).

## Permisos mínimos propuestos para producción (no otorgados)

Cuenta de servicio dedicada a respaldos (p. ej. `catalog-manager-backup`), separada de `catalog-manager-api`:

| Dónde | Rol | Para |
|---|---|---|
| proyecto `base-maestra-gn` | `roles/bigquery.jobUser` | ejecutar las sentencias |
| dataset `catalog_manager` y datasets `raw_catalogos` de las organizaciones | lectura de tablas con permiso de crear snapshots (`roles/bigquery.dataViewer`; confirmar que incluye `bigquery.tables.createSnapshot`, si no, rol personalizado) | clonar |
| dataset `catalog_manager_backups` | `roles/bigquery.dataEditor` (solo ese dataset) | crear snapshots y tablas `restore_*` |

Sin `Owner`, `BigQuery Admin` ni `Storage Admin`. El restore productivo lo hace una persona con `bdccenter`.
Modificar IAM sigue siendo A-12 (Owner).

## Automatización (documentada, no desplegada)

Railway fue la plataforma documentada anteriormente, pero ya no se utiliza y su proyecto fue eliminado. La producción actual corre en **Coolify**. El respaldo programado figuraba **sin automatizar** y el diseño basado en Cloud Run Job + Cloud Scheduler es **LEGACY**. El mecanismo actual de automatización y recuperación específico de Coolify permanece **NOT VERIFIED** hasta documentarlo. Plan original (A-22/A-26): un **Cloud Run job** con la cuenta de respaldos que
ejecute `backup --apply --tier auto`, disparado por **Cloud Scheduler** una vez al día (p. ej. 02:00 UTC), con alerta si
falla (A-24). Mientras tanto el backup es manual.

## Antes de operaciones destructivas (recomendado, no automático)

Antes de `DROP` de un catálogo, cambios destructivos de esquema o una importación masiva destructiva, ejecutar un
`backup --apply --tier manual`. A-28 (orden seguro de borrado) usará este mecanismo; no hay hooks automáticos.
Revisar `snapshot_time` en el manifiesto: un segundo `manual` el mismo día no vuelve a copiar lo ya copiado.

## Limitaciones

- Imágenes sin respaldo verificable (arriba).
- Snapshots en el mismo proyecto (sin copia externa hasta la capa 3).
- Respaldo manual hasta que se despliegue el job; el RPO real depende de que alguien lo ejecute.
- Time Travel (7 días) no sustituye al respaldo: un error descubierto tarde ya no se recupera con él.
- La auditoría respaldada es la misma tabla mutable por la app (A-32 pendiente).
- Los nombres de snapshot incluyen el `catalogo_id` (UUID, sin datos personales).

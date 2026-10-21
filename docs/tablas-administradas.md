# Tablas BigQuery administradas por Catalog Manager (A-06)

Regla: **Catalog Manager solo opera sobre tablas que él mismo creó.** Una fila en
`catalog_manager.catalogos` no basta para confiar en una tabla.

## Riesgo original

Un ADMIN de una organización podía crear un catálogo indicando el nombre de una
tabla que **ya existía** en el dataset de su organización (p. ej. una tabla de BI).
`create_physical_table` la encontraba, le agregaba columnas con `ALTER TABLE`, y a
partir de ahí la aplicación hacía `SELECT/INSERT/UPDATE/DELETE` sobre ella (y un
SUPER_ADMIN podía acabar ejecutando `DROP TABLE` al aprobar el borrado del catálogo).
La tabla quedaba "adoptada" sin que nadie lo hubiera decidido.

## Diseño

**Prueba de propiedad = dos etiquetas (labels) de la tabla en BigQuery:**

| Etiqueta | Valor |
|---|---|
| `managed_by` | `catalog-manager` |
| `catalogo_id` | el `catalogo_id` del catálogo (uuid en minúsculas) |

- Al crear una tabla nueva (`create_physical_table`), el mismo `CREATE TABLE` fija
  las etiquetas (`OPTIONS (labels=[...])`). **No** se usa `IF NOT EXISTS`: si la
  tabla ya existe o alguien la crea en medio, falla en lugar de adoptarla.
- **Verificación central:** `catalog_service.assert_managed_table(catalog)`. Exige
  que la tabla exista (si no, 404 "aún no ha sido creada") y que **ambas** etiquetas
  coincidan con el catálogo. Si no, **409** con un mensaje genérico
  (`La tabla no está administrada por Catalog Manager`), sin revelar etiquetas,
  rutas ni configuración.
- El `catalogo_id` debe coincidir: un catálogo B no puede usar la tabla del
  catálogo A aunque ambas sean de la aplicación.

**Dónde se aplica** (siempre justo antes de tocar la tabla, y después de validar la
entrada, para no gastar una llamada en peticiones inválidas):

| Operación | Punto de control |
|---|---|
| `SELECT` (listar, detalle, exportar) | `get_records`, `get_record` (la exportación usa `get_records`) |
| `INSERT` | `create_record` |
| `UPDATE` | `update_record`, `update_image_field` |
| `DELETE` (registro) | `delete_record` — **siempre consulta BigQuery** (sin caché) |
| `ALTER TABLE ADD COLUMN` | `create_physical_table` — siempre consulta BigQuery |
| `DROP TABLE` | `approve_permanent_deletion` — siempre consulta BigQuery; si la tabla es ajena se rechaza **todo** (ni DROP ni borrado de metadata) |
| Importar registros | `table_exists`, que es la compuerta de `import_records_into_catalog` (409 si es ajena) |
| Estado de la tabla | `table_exists` (ruta `table-status`) |
| Catálogo nuevo | `create_catalog` rechaza (409) un nombre de tabla que ya existe en el dataset |

Un resultado **positivo** de la verificación se reutiliza hasta 30 s (caché de
metadatos, que se vacía con cualquier escritura); un rechazo nunca se cachea. Las
operaciones destructivas (DELETE, ALTER, DROP) consultan siempre.

**Auditoría:** un `create-table` o un `approve-deletion` rechazados por tabla ajena
quedan en `auditoria` como `CREATE_TABLE_REJECTED_UNMANAGED` /
`DROP_TABLE_REJECTED_UNMANAGED`.

### Decisión: prefijo `cm_`

**No se impone** en A-06. Las etiquetas son la autoridad; un prefijo sería solo
defensa en profundidad y obligaría a cambiar los formularios de alta de catálogo y a
renombrar (o convivir con) los nombres actuales (`nis_*`, `catalogo_*`). Queda como
mejora opcional para catálogos nuevos; no es una migración.

## Estado de las tablas actuales

Situación antes de la migración (2026-10-19, solo lectura con `bdccenter`) y resultado
(2026-10-20):

| Organización | Catálogo | Tabla | Antes | Después |
|---|---|---|---|---|
| HUERPEL | Asesores | `catalogo_asesores` | sin etiquetas | **etiquetada** (`managed_by` + `catalogo_id`) |
| HUERPEL | Catálogo de capturistas | `nis_capturistas` | sin etiquetas | **etiquetada** |
| HUERPEL | F&I | `nis_fandi` | no existe | **no existe**; cuando la cree Catalog Manager nacerá con las etiquetas |
| HUERPEL | Vendedores | `catalogo_vendedores` | sin etiquetas | **etiquetada** |
| MENA | vendedores prueba fotos | `nis_apv_app_prueba_2` | sin etiquetas | **etiquetada** (canary) |

Las cuatro tablas existentes contienen las cinco columnas de sistema que crea la
aplicación y se crearon **después** de la fila de su catálogo (no son tablas de BI
preexistentes). Todos los `catalogo_id` son válidos como valor de etiqueta.

## Resultado de la migración (2026-10-20, `bdccenter`)

1. Dry-run: 4 elegibles, 1 sin tabla, 0 conflictos.
2. **Canary** con `nis_apv_app_prueba_2` (`--catalog-id`): solo cambió la metadata de
   etiquetas (esquema, filas, expiración, fecha de creación y tipo idénticos). El
   control de propiedad pasó con consulta fresca, `get_records` funcionó y un registro
   temporal se creó, se leyó y se eliminó. No se escribió nada en HUERPEL.
3. Antes de migrar el resto, una tabla de HUERPEL sin etiquetas siguió siendo
   **rechazada con 409**.
4. Las otras tres se etiquetaron una a una por `--catalog-id`.
5. Verificación final: 4 tablas legítimas etiquetadas, **0 tablas ajenas etiquetadas**
   (datasets de HUERPEL: 7 tablas, 3 etiquetadas; MENA: 14 tablas, 1 etiquetada) y
   `nis_fandi` sigue sin existir. Smoke test real: las tablas ajenas
   (externas, p. ej. las de Google Sheets) son rechazadas con 409 y las 4 propias pasan.

## Procedimiento de migración (para futuras tablas heredadas)

Ya aplicado a las tablas actuales. Si alguna vez aparece otra tabla legítima sin
etiquetas (el script solo considera las referenciadas por `catalogos`), sus
catálogos responden 409 hasta etiquetarla. Script:

```powershell
# 1) Dry-run (por defecto; solo muestra el plan, no modifica nada)
backend\.venv\Scripts\python scripts\label_managed_tables.py

# 2) Prueba con UNA tabla
backend\.venv\Scripts\python scripts\label_managed_tables.py --catalog-id <catalogo_id> --apply   # o --table <nombre>

# 3) El resto de las elegibles
backend\.venv\Scripts\python scripts\label_managed_tables.py --apply
```

- Usa **solo** `bdccenter@grupogranauto.mx` (necesita `bigquery.tables.update` en
  cada dataset; si recibe 403 lo reporta y no cambia nada).
- Solo considera las tablas referenciadas por `catalogos`; nunca recorre
  `raw_catalogos`. Una tabla es elegible únicamente si es `TABLE`, no tiene
  etiquetas de Catalog Manager, tiene las 5 columnas de sistema, es posterior a su
  catálogo y ningún otro catálogo apunta a ella. Cualquier otra se reporta y **no se
  toca**; una tabla etiquetada para otro catálogo es un conflicto.
- Solo agrega las dos etiquetas (conserva las demás) con el `etag` leído como
  precondición.
- Verificación posterior: volver a ejecutar el dry-run; deben aparecer como
  `YA ETIQUETADA`.

## Riesgos residuales (fuera de A-06)

- Es protección **de la aplicación**: quien tenga escritura directa en el dataset
  (o el rol `dataEditor` de la cuenta de servicio) puede cambiar etiquetas o tocar
  tablas sin pasar por la app. El aislamiento por IAM (cuentas/datasets por
  organización) es un cambio aparte.
- Entre la comprobación y el DDL hay una ventana mínima (no hay transacción entre
  `get_table` y `DROP`/`ALTER`).
- No existe un flujo de "adopción" de una tabla existente; si algún día hace falta
  deberá ser explícito, por SUPER_ADMIN y auditado.

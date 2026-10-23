# Campos: administración y tabla física pendiente

## Quién entra a Campos

Solo **ADMIN** (de esa organización) y **SUPER_ADMIN**. VIEWER y EDITOR no ven el botón «Campos», no ven el enlace del menú lateral y, si abren a mano `/organizations/{org}/catalogs/{catalog}/fields` (o `…/fields/new`, `…/fields/{id}/edit`), ven «No tienes acceso a esta sección». El backend lo hace cumplir: `GET /catalogs/{id}/table-status` exige `MANAGE_FIELDS` (403 para VIEWER y EDITOR). EDITOR conserva crear, editar, eliminar e importar registros; para eso recibe el esquema funcional (columna, etiqueta, orden, tipo y `obligatorio`), nunca la configuración completa de campos.

## Metadata lógica vs. estructura física

Lo que define la **estructura física** de la tabla en BigQuery es solo el **nombre** y el **tipo** de cada columna. `etiqueta`, `orden` y `obligatoriedad` son **metadata lógica** de Catalog Manager: la obligatoriedad se valida en la aplicación (las columnas se crean siempre *nullable*), así que cambiarlas **no** deja la tabla pendiente. Desactivar un campo tampoco quita su columna física.

## `GET /catalogs/{id}/table-status`

```json
{
  "exists": true,
  "synchronized": false,
  "pending": true,
  "missing_columns": ["FECHA_NACIMIENTO"],
  "type_mismatches": [{ "field": "EDAD", "expected": "INT64", "actual": "STRING" }],
  "physical_fields": ["GERENTE", "EDAD"]
}
```

Siempre consulta BigQuery (sin caché). Solo ADMIN y SUPER_ADMIN.

- `missing_columns`: columnas de la definición actual (campos activos + columnas internas) que la tabla física aún no tiene. **Crear/Actualizar tabla** las agrega.
- `type_mismatches`: campos cuya columna física existe con **otro tipo** (`expected` = tipo SQL de la definición, `actual` = tipo en BigQuery; se normalizan los nombres heredados `INTEGER`/`BOOLEAN`). **Actualizar tabla no puede resolverlo** (la aplicación solo agrega columnas, no altera tipos); se corrige devolviendo el campo al tipo de su columna.
- `physical_fields`: campos activos que ya tienen columna física; su tipo ya no se puede cambiar.
- `pending`: la tabla no existe y hay campos configurados, o faltan columnas, o hay tipos que no coinciden. Un catálogo sin campos y sin tabla no está pendiente.
- `synchronized`: la tabla existe, no le falta ninguna columna y los tipos coinciden.

Funciona también para catálogos inactivos (lo usa el diálogo de borrado). Una tabla que existe pero no es de ese catálogo responde 409.

## El tipo no cambia después de crear la tabla física

Antes, el tipo de un campo se podía editar aun con la columna ya creada (la interfaz avisaba que «no altera la columna»), lo que dejaba `metadata = INT64` y `BigQuery = STRING`. Ahora **el backend lo impide**, no solo la interfaz:

- `PUT /catalogs/{id}/fields/{campo}` con otro tipo y el campo con columna física → **409** «El tipo de dato no puede modificarse después de crear la tabla física.» Sin tabla, o con el campo aún sin columna, el tipo sigue siendo editable. Mantener el mismo tipo, y cambiar etiqueta, orden u obligatoriedad, siempre se puede.
- **Reparación:** un campo que ya quedó con otro tipo que su columna (datos anteriores) puede volver a un tipo compatible con ella (misma columna física); cualquier otro cambio, 409.
- `POST /catalogs/{id}/fields`: no se puede crear un campo con el nombre de una columna física existente y **otro** tipo (p. ej. recrear `EDAD` como `INT64` tras desactivar `EDAD` `STRING`): 409. Con el mismo tipo sí.
- En la pantalla de edición el tipo aparece de solo lectura con esa explicación; en reparación solo se ofrecen los tipos compatibles con la columna.

## Bloqueo de salida

La sección Campos (lista, nuevo y editar) está envuelta por `TableSyncGuard` (`fields/layout.tsx`). Mientras `pending` sea verdadero:

- alerta ámbar «Cambios pendientes en la tabla» con la acción **Crear tabla** o **Actualizar tabla** (si solo hay tipos desalineados se explica que hay que corregir esos campos);
- los enlaces internos que sacan de Campos (menú lateral, migas, volver, cambio de organización o catálogo) se cancelan con el diálogo «Cambios pendientes» y un único botón **Volver a Campos** (no hay «salir de todos modos»);
- `beforeunload` (recargar, cerrar la pestaña, ir a otro sitio) con el aviso nativo del navegador, registrado solo mientras haya algo pendiente.

El estado sale del backend al entrar, en cada cambio de ruta dentro de Campos y cuando se crea/actualiza la tabla o se borra un campo; un refresh sigue sabiendo que la tabla está pendiente. Al sincronizar, los oyentes se retiran y aparece «✓ Tabla actualizada». Visitar Campos sin cambios pendientes no bloquea nada. No afecta a registros, importación ni exportación.

### Botón Atrás / Adelante (`backGuard.ts`)

Next.js App Router no ofrece una API para interceptar el botón Atrás; solo documenta `window.history.pushState`/`replaceState` nativos, integrados con su router. La guarda usa `popstate` con una **entrada «piso» + una entrada «centinela»** con la misma URL de Campos:

- Al activarse (`pending = true`): `replaceState` marca la entrada actual como piso y `pushState` agrega el centinela encima.
- Atrás desde el centinela cae en el piso: intento de salir → se vuelve a empujar un centinela (el historial **no crece**: `pushState` descarta la entrada «adelante»), se permanece en `/fields` y se muestra el diálogo. No hay bucle ni doble navegación.
- Atrás/Adelante que caen en otra entrada **de la sección** (p. ej. de `/fields/new` al centinela de `/fields`) son navegación legítima y no se bloquean. Adelante no puede sacar de Campos: tras el bloqueo no hay entradas adelante.
- Un salto múltiple desde el menú de historial del navegador que aterriza fuera de Campos se revierte con `history.forward()`; no se puede impedir antes de que ocurra.
- Al sincronizar (`pending = false`) se retira el oyente y, si el usuario sigue sobre el centinela, se baja un paso (misma URL) con `history.back()`: el botón Atrás vuelve a ser normal desde la primera pulsación.
- «Cancelar» en nuevo/editar campo navega por ruta a la lista de Campos (ya no usa `history.back()`).

**Límite conocido:** `router.push`/`router.replace` a una ruta fuera de Campos no se pueden interceptar de forma segura en el App Router (la URL cambia después de montar el árbol nuevo). Ningún componente de la sección lo hace —una prueba lo comprueba—; los enlaces (`<a>`/`Link`) sí se cancelan.

## Aprobación de borrado definitivo (A-28)

Si el SUPER_ADMIN aprueba con «borrar la tabla física» y esa tabla no existe, el backend responde 409 (sin tocar nada). La interfaz reconoce **solo ese** 409 (por su mensaje, verificado por una prueba contra el texto del backend) y pide confirmar: «La tabla física no existe… no eliminará ninguna tabla física». **Continuar y eliminar metadata** reenvía con `{"delete_physical_table": true, "acknowledge_missing_table": true}`; **Cancelar** no envía nada. Cualquier otro 409 se muestra como error. Antes de aprobar, el diálogo consulta `table-status`: si la tabla no existe muestra una advertencia en lugar de la casilla de borrar la tabla (la comprobación es solo una ayuda; el manejo del 409 sigue siendo obligatorio por posibles carreras).

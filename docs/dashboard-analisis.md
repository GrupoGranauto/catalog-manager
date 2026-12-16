# Dashboard por organización, análisis y experiencia de usuario

Estado (2026-12-15): cierre técnico en DEV con datos sintéticos (ver «Matriz final en DEV» y «Corrección de V6»); migración aditiva aplicada **solo en DEV**; sin push, merge ni despliegue; producción sin tocar.

**Diseño aprobado como primera versión funcional, sujeto a modificaciones posteriores a su evaluación en producción.**

Base: checkpoint local `346df68`. Requisitos: actividad «Dashboard por organización, análisis y experiencia de usuario» (11/12/2026).

## Qué hace

| Pieza | Resultado |
|---|---|
| Ingreso | Una organización: entra a `/organizations/{id}/dashboard`. Varias: selector (la última usada se marca, nunca entra sola). SUPER_ADMIN conserva el inicio general |
| Sidebar | «Inicio» arriba; por organización «Catálogos» y «Análisis y estadísticas»; «Resumen» solo si hay varias organizaciones |
| Inicio | Indicadores compactos, favoritos y frecuentes, últimas modificaciones y acceso a todos los catálogos. Sin gráficas |
| Análisis | Sección independiente con gráficas contraíbles (inicialmente desplegadas) y periodos |
| Favoritos | Estrella en Inicio y en el listado de catálogos; se guardan por usuario y organización en BigQuery (entre dispositivos) |
| Frecuentes | Se deducen del uso: ≥ 3 aperturas en 60 días, máximo 4; una apertura cuenta como mucho cada 30 min. Un favorito nunca se repite como frecuente |
| Mensajes | Mensajes amigables en errores, confirmaciones y validaciones; el detalle técnico queda en los logs |
| Descripciones | Campo `descripcion` (máx. 300) separado de lo técnico; icono de información junto al campo |

## Indicadores y gráficas por rol

| Elemento | VIEWER | EDITOR | ADMIN | SUPER_ADMIN |
|---|---|---|---|---|
| Catálogos disponibles / activos, registros autorizados, últimas modificaciones | Sí | Sí | Sí | Sí |
| Catálogos inactivos, usuarios activos/inactivos, solicitudes de eliminación, actividad reciente, errores operativos | No | No | Sí | Sí |
| Análisis: registros por catálogo autorizado | Sí | Sí | Sí | Sí |
| Análisis: actividad de registros, distribución de usuarios, actividad administrativa, errores operativos | No | No | Sí | Sí |
| Selector de periodo | No (no tiene métricas temporales) | No | Sí | Sí |

Un indicador que no puede calcularse (tabla ausente, error) se devuelve `null` y la interfaz muestra «No disponible»; nunca se inventa un 0. Los contadores solo incluyen catálogos autorizados al usuario; los favoritos y frecuentes de un catálogo sin acceso se excluyen en la misma petición.

Periodos: mes actual (predeterminado), últimos 7 días, últimos 30 días y personalizado (máx. 366 días; el servidor valida). Aplican solo a métricas temporales; la distribución de registros siempre es la actual. **Inicio no ejecuta consultas analíticas**: las gráficas se piden al entrar en Análisis.

## Visibilidad de infraestructura (EDITOR y VIEWER)

EDITOR y VIEWER no reciben proyectos, datasets, tablas, nombres físicos de campos ni esquemas de BigQuery, tampoco en las respuestas del backend.

- `backend/app/services/field_names.py`: para VIEWER/EDITOR cada campo viaja con un alias estable `c_<campo_id sin guiones>`; las peticiones con alias se traducen al nombre físico en el servidor. ADMIN y SUPER_ADMIN reciben los nombres reales.
- Los campos de función especial (`ESTATUS`, `FECHA_BAJA`, `FOTO`) se identifican con `funcion`, no con el nombre.
- Los errores sustituyen los nombres de columna por la etiqueta visible (`names.errors()` / `names.text()`).
- Exportar e importar muestran etiquetas a estos roles; los nombres técnicos solo a quien tiene `VIEW_ADMIN_METADATA`.
- `visibility.py`: `descripcion` es campo funcional (lo ven todos los roles).

## Backend

| Ruta | Rol mínimo | Notas |
|---|---|---|
| `GET /organizations/{org}/dashboard` | VIEWER | Indicadores, favoritos, frecuentes, últimas modificaciones; los bloques de administración solo para ADMIN/SUPER_ADMIN |
| `GET /organizations/{org}/analytics?period&start&end` | VIEWER | Limitada por rol; `EXPENSIVE_READ` en el límite de tasa |
| `GET /organizations/{org}/favorites` | VIEWER | `{disponible, favoritos}` solo con catálogos autorizados |
| `POST` / `DELETE /organizations/{org}/favorites/{catalog_id}` | VIEWER | Sin cuerpo; idempotentes; exigen acceso al catálogo |
| `POST /organizations/{org}/catalogs/{catalog_id}/usage` | VIEWER | Registra una apertura (máx. una cada 30 min) |
| `PUT /catalogs/{id}/fields/{campo_id}/description` | MANAGE_FIELDS | Descripción de un campo; máx. 300 caracteres |

Tabla nueva `preferencias_catalogo` (nombre elegido para no contener `usuario_catalogo`, que la guarda de migración de accesos prohíbe) y columna `catalogos_campos.descripcion`, ambas aditivas (`CREATE TABLE IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS`). Si aún no existen, favoritos devuelve `disponible: false` y las descripciones quedan vacías; no hay error para el usuario. La eliminación de un usuario purga también sus preferencias.

Rutas totales: 106 (VIEWER 31, EDITOR 45, ADMIN 70, SUPER_ADMIN 87), cubiertas por la matriz de `test_route_auth.py`.

## Frontend

`src/lib/{dashboard,favorites,friendlyMessages,fieldFunction,fieldDescription}.ts`, `src/services/dashboard.ts`, `src/components/dashboard/*`, `src/components/analytics/*` (gráficas SVG/HTML sin estilos en línea, tabla accesible oculta por gráfica, contraíbles), `src/components/ui/InfoHint.tsx`, páginas `dashboard` y `analytics` de la organización.

Interfaz nueva autorizada por la actividad: opción «Inicio», estrella de favoritos, sección «Análisis y estadísticas», gráficas contraíbles, selector de periodo, icono de información y acceso al listado completo. **Confirmado por el Owner (11/12/2026):** el campo «Descripción» se mantiene en la configuración de campos, editable por ADMIN y SUPER_ADMIN; «Resumen» se mantiene con la finalidad descrita abajo, sin dashboard global.

## Pruebas locales

Backend 4378 (alias, dashboard, rutas), frontend 1201, `tsc`, lint y `next build --webpack` en verde. Navegador con el arnés `scripts/qa-harness` (datos sintéticos, sin red real): VIEWER, EDITOR, ADMIN y SUPER_ADMIN; ingreso directo y con varias organizaciones; favoritos y frecuentes sin duplicados; favoritos no disponibles; periodos incluido el personalizado; descripción (icono y edición); gráficas contraíbles; accesos del sidebar.

## Matriz DEV (ejecutada el 2026-12-11)

Datos sintéticos (`qa26-*`, correos `@qa.invalid`, emulador de autenticación, API local contra los datasets de DEV). Migración con `migrate_dashboard_schema.run(...)` (mismo código del script).

| ID | Resultado | Evidencia |
|---|---|---|
| D1 | APROBADO | Simulacro: solo `CREATE TABLE IF NOT EXISTS preferencias_catalogo` y `ADD COLUMN IF NOT EXISTS catalogos_campos.descripcion`; aplicado; segunda pasada «Nada que hacer»; datos previos intactos |
| D2 | APROBADO (VIEWER y EDITOR) | Esquema, detalle, registros, filtros (alias y nombre real antiguo), captura y edición con alias (se guardan en la columna real), exportación con etiquetas, importación, filtro guardado antes con nombres reales (se lee con alias), 403 en catálogos sin asignación; ninguna respuesta con proyecto/dataset/tabla/nombres físicos |
| D3 | PARCIAL | VIEWER y EDITOR por API sin bloques de administración (aprobado). Bloque de administración probado con la consulta real (3 usuarios activos, actividad reciente); no se llamó por HTTP como ADMIN |
| D4 | PARCIAL | VIEWER: favoritos y frecuentes sin duplicados; 403 al fijar favorito de catálogo ajeno o de otra organización. `MERGE` de favorito y de uso verificados en BigQuery real (fila nueva, 1 uso, otras personas intactas). No ejecutado: dos sesiones por HTTP, revocación de acceso |
| D5 | PARCIAL | VIEWER: periodo sin efecto sobre trabajos, rango inválido → 400 amable. Periodo personalizado en BigQuery real: 4 días sin huecos, solo hoy con actividad (2 altas, 1 cambio). No ejecutado por HTTP: mes/7 d/30 d como ADMIN |
| D6 | APROBADO | Inicio: 2 trabajos (preferencias + catálogos), ninguno temporal |
| D7 | NO EJECUTADO | Sin presupuesto. Por diseño el número de consultas no depende del número de catálogos (1 conteo `UNION ALL` por dataset); solo se verificó con 3 catálogos |
| D8 | PARCIAL | VIEWER ve la descripción; VIEWER no puede editarla (403). `UPDATE` de descripción (ADMIN) verificado: texto normalizado, otros campos intactos. Límite de 300: solo pruebas unitarias |
| D9 | APROBADO | 13 tablas sintéticas eliminadas; 9 `DELETE` (filas `qa26-*`); foto antes/después: 0 filas preexistentes perdidas; `auditoria` +10 eventos (solo anexa; no se borra) |

**Defecto hallado y corregido:** la lectura de campos (`catalog_service._field_columns`) usaba `TO_JSON_STRING(catalogos_campos)` sin alias; BigQuery real respondía 400 «Unrecognized name» y los catálogos devolvían 500. Los simuladores no lo detectaban. Corregido con el alias `cf` en ambas consultas y prueba de regresión sobre el texto SQL; el resto de SQL nuevo se validó con `dry_run`.

**Consumo:** 80 trabajos listados; con las sentencias internas de los 2 scripts, **96 trabajos (excede 90 en 6)** y **520 MiB (de 1 GiB)**; 7 trabajos fallidos (6 por el defecto anterior). Recomendación: la matriz restante (D3/D4/D5/D7/D8 vía HTTP) requiere un nuevo presupuesto.

## Limitaciones conocidas

- Matriz DEV parcial (D3, D4, D5, D7, D8 sin completar por HTTP; ver tabla). Alias en campos calculados, referencias e históricos: solo pruebas unitarias.
- ~~Un número inválido en un campo entero responde 500~~. **Corregido y validado en DEV:** alta y edición responden 400 con «El campo "X" debe ser un número entero.» (o «un número») antes de llamar a BigQuery; en la importación, «inf», «Infinity» y «NaN» quedan vacíos (importación tolerante) o como error de fila (estricta). Ver «Continuación en copia aislada».
- Colores de las gráficas: se mantiene la paleta estándar y se añadieron texturas (rayado, puntos, cruz) y un orden de series que pasa el validador de daltonismo y de visión normal. El validador marca «banda de luminosidad» y «croma mínimo» por la propia paleta de marca; no se cambió. Citron en modo claro tiene contraste 1,82:1, mitigado con textura, leyenda y tablas accesibles.
- Teclado y etiquetas semánticas verificados en navegador (arnés): 0 tabindex positivos, controles con nombre, regiones y encabezados, tablas con título, Enter/Espacio en las gráficas contraíbles, Escape cierra la descripción. Lector de pantalla real sin verificar.
- Un 404 de `/me/profile` y del logo aparece solo en el arnés (la maqueta no los sirve).

## Continuación en copia aislada (2026-12-11)

Trabajo reconstruido fuera del equipo local: `fc9a5fc` + los 38 archivos sin commit, recuperados del respaldo verificado. **El árbol de trabajo original no se modificó**; las correcciones viajan en un paquete incremental.

### Funcionalidad del cierre integral (en los 38 archivos)

- Resumen general (`GET /dashboard/overview`): indicadores consolidados de todas las organizaciones autorizadas y una tarjeta por organización (catálogos y registros). Cada persona se cuenta una vez en una sola consulta; bloque administrativo solo para ADMIN y SUPER_ADMIN.
- Indicadores interactivos: cada uno enlaza a la sección donde se ve su detalle (catálogos, inactivos, Accesos con `?estado=`, solicitudes, Análisis con `?period=30d`); sin enlace cuando el rol no tiene destino.
- Actualización: «Última actualización», botón «Actualizar» (`?refresh=true` recalcula) y actualización automática cada hora con la pestaña visible. Caché de 5 minutos por organización, rol y alcance de catálogos (resumen general: por persona); nunca se comparte entre alcances.
- Favoritos con límite de 5 por organización (el sexto: 409 con mensaje amable, no se guarda). Frecuentes: al menos 3 accesos en los últimos 30 días (columna `accesos`). Últimas modificaciones: las 5 operaciones de registros terminadas con éxito, con operación y responsable. Errores operativos: solo fallas con catálogo, sin rechazos de acceso.

### Correcciones de esta continuación

1. **Frecuentes al migrar `accesos`:** las filas anteriores a la migración tienen `accesos` NULL y contaban 0, así que los frecuentes se vaciaban al migrar. Ahora la lectura devuelve NULL y se aplica el criterio previo (acumulado con último uso dentro de 30 días). Tras el primer acceso posterior, el historial empieza en 1 y el catálogo vuelve a frecuentes al reunir 3 accesos en 30 días.
2. **Importación con «inf», «Infinity» o «NaN»:** en un campo entero lanzaba `OverflowError` (500) y en uno numérico llegaba a BigQuery. Ahora se rechazan antes de escribir.
3. **Prueba de ruta del error 500 en enteros:** `POST` y `PUT` de registros con texto, decimales o booleano en un entero responden 400 sin escribir.

### Pruebas (copia aislada, servicios simulados)

Backend 4417 OK (4411 previas + 6 nuevas). Frontend sin cambios: se conserva el resultado previo (1207 OK, `tsc`, lint y build). Navegador (arnés `scripts/qa-harness`, build de producción, datos sintéticos): 29/29 escenarios. Cubren resumen general por rol, tarjetas, actualización manual y automática (reloj simulado: nada a los 30 min, una a los 61), enlaces de indicadores con su filtro, entrada directa con una organización, últimas modificaciones, actividad reciente solo ADMIN, VIEWER sin bloque administrativo ni enlaces prohibidos, sin datos técnicos, límite de favoritos con el mensaje del servidor, frecuentes tras 3 accesos, SUPER_ADMIN y teclado.

### Integración y conciliación (2026-12-15)

- Las correcciones están integradas en el árbol de trabajo original, sin commit. Pruebas dirigidas: `test_dashboard` 53, `test_field_limits` 69 y `test_import*` 137, todas OK (servicios simulados).
- La actividad interrumpida sí había trabajado en DEV el 11/12: aplicó `accesos` y ejecutó 209 trabajos (11 sentencias internas incluidas) y 1570 MiB, sin trabajos fallidos, de un tope de 300 y 3 GiB. Quedan 91 trabajos y 1502 MiB.
- **Validado en DEV el 11/12, antes de las correcciones:** D3, D4, D5, D7, D8, resumen general, caché y actualización manual, límite de favoritos, 400 en enteros (alta y edición) y nombres visibles al importar y exportar.
- Los datos sintéticos de esa corrida se eliminaron el 15/12 (57 filas y 13 tablas). Ninguna fila previa cambió.

### Matriz final en DEV (2026-12-15)

BigQuery real con datos sintéticos `qa29`, API local e inicio de sesión con el emulador. Complementa lo validado el 11/12; no lo repite.

| ID | Resultado | Evidencia |
|---|---|---|
| L0 | APROBADO | Residuos `qa26` en cero; auditoría conservada |
| M1 | APROBADO | Segunda pasada de la migración: «Nada que hacer» |
| V1 | APROBADO | Con `accesos` vacío y 5 usos el catálogo sigue siendo frecuente; una apertura inicia el historial y conserva el contador |
| V2 | APROBADO | VIEWER: solo operaciones exitosas de sus catálogos; sin datos técnicos ni bloque administrativo |
| V3 | APROBADO | Dos ingresos de la misma persona ven lo mismo; otra persona no cambia |
| V4 | APROBADO | Catálogo existente: 1 fila válida y 6 errores de fila. Conversión tolerante: «inf», «Infinity» y «NaN» quedan vacíos (INSERT real; se sustituyó la creación del catálogo) |
| V5 | APROBADO | Mapeo por alias; el único nombre físico es el encabezado del propio archivo |
| V6 | FALLA PARCIAL, corregida después | Esquema, valor calculado, resolución de la referencia y exportación correctos. El listado entregaba `_referencias` con el nombre físico del campo como clave |
| L1 | APROBADO | 0 residuos y 0 filas previas perdidas o modificadas |

**Falla (V6):** `AliasNames.record` no traducía las claves de `_referencias`. VIEWER y EDITOR recibían el nombre físico y la interfaz, que busca por alias, mostraba «-» en lugar del valor.

**Comportamiento conocido (V1):** un frecuente anterior a la migración deja de mostrarse tras la primera apertura y vuelve al reunir 3 accesos en 30 días.

**Consumo:** 79 trabajos (27 sentencias internas incluidas) y 650 MiB, sin trabajos fallidos, de un tope de 90 y 1024 MiB.

### Corrección de V6 (2026-12-15)

`AliasNames.record` traduce también las claves de `_referencias`. Las referencias siguen apagadas por omisión (`reference_keys_enabled = False`).

| Comprobación | Dónde | Resultado |
|---|---|---|
| Listado, detalle e historial por alias para VIEWER y EDITOR; nombres reales para ADMIN y SUPER_ADMIN | Pruebas de ruta con servicios simulados | APROBADO |
| Celdas con presentación, «No encontrada», «Inactiva» y vacía en los cuatro roles; formulario de edición del EDITOR | Navegador local con datos simulados; sin la corrección las celdas salían «-» | APROBADO |
| Listado y detalle de VIEWER y EDITOR: alias, `OK` y `NO_ENCONTRADA`, sin nombres físicos | BigQuery DEV con datos sintéticos `qa30` | APROBADO (8 de 8) |
| Limpieza: 0 residuos, 0 filas previas perdidas o modificadas, auditoría conservada | BigQuery DEV | APROBADO |

El historial de versiones no se ejecutó en DEV: solo con servicios simulados. **Consumo:** 33 trabajos y 310 MiB, sin fallidos, de un tope de 35 y 350 MiB.

## Opción «Resumen» del sidebar

Con varias organizaciones, «Inicio» (arriba) lleva al selector de organizaciones; el «Resumen» de cada organización abre el Inicio de esa organización (su dashboard). Con una sola organización «Inicio» entra directo al dashboard y «Resumen» no se muestra. Cuando se escribió esta sección no existía un dashboard global; ver la actualización siguiente.

**Actualización:** el Owner pidió después, en el alcance del cierre integral (11/12/2026), el resumen general consolidado para quien tiene varias organizaciones, y lo mantuvo en la validación final (15/12/2026). Sustituye a «sin dashboard global».

## Diseño visual

Provisional hasta su evaluación en producción.

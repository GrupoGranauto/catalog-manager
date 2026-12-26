# CAT-OBJETIVOS — Interfaz de planes (F30, F32): matriz y casos de prueba

Estado: **implementación local, sin validar en integración**. F30 y F32 siguen abiertos. Publicar y anular siguen bloqueados.

## Cómo se activa

`NEXT_PUBLIC_OBJECTIVE_PLANS_UI=1`. Sin la variable no existen el selector «Simple | Plan de objetivos» ni las rutas `/organizations/{org}/objective-plans/new` y `/{plan}`; Objetivos Simple no cambia. El backend tiene su propia bandera (`OBJECTIVE_PLANS_ENABLED`).

## Matriz

Estado: **Local** = implementado y visto con datos sintéticos · **Parcial** · **Pendiente**.

| Requisito | Estado | Dónde | Límite o dependencia |
| --- | --- | --- | --- |
| F30 modalidad Simple/Plan | Local | `NewCatalogForm.tsx` | Selector sin captura visual (necesita la aplicación completa) |
| F30 configuración versionada | Local | `PlanConfigForm.tsx` | La versión la valida el backend |
| F30 dimensiones, indicadores, tipos, bloques | Local | `PlanConfigForm.tsx` | |
| F30 calendario, periodicidad, zona horaria | Parcial | `PlanConfigForm.tsx` | La periodicidad solo genera periodos: el contrato guarda la lista |
| F30 cierre | Parcial | texto informativo | El cierre es automático; el contrato no tiene parámetros de cierre |
| F30 rangos, tolerancias, cuadre, variación | Local | `PlanConfigForm.tsx` | |
| F30 aprobadores del plan | Local | `PlanConfigForm.tsx` | Aprobadores de la organización sin pantalla: la API no permite leerlos |
| F30 permisos | Parcial | `PlanConfigForm.tsx` | La API no permite leer los permisos vigentes; guardar reemplaza |
| F30 catálogos / CAT-LOOKUP | Parcial | `ObjectivePlansPort.members` | La API entrega las llaves; sin CAT-LOOKUP encendido falla cerrada. Falta probarlo con llaves reales |
| F32 captura por periodo, bloque, dimensión, indicador | Local | `PlanWorkspace.tsx` | Sin navegación con flechas ni pegado desde hoja de cálculo |
| F32 estados de celda | Local | `cellView` | |
| F32 totales y subtotales | Local | `total` | Subtotales con dos dimensiones; un porcentaje no se suma |
| F32 cuadre, motivos, lista previa | Local | `PlanWorkspace.tsx` | Las comprobaciones son del borrador guardado |
| F32 borrador compartido y 409 | Local | `PlanWorkspace.tsx` | |
| F32 aprobación | Local | `blockActions` | El contrato no tiene rechazo |
| F32 publicación y anulación | Bloqueado | `publicationEnabled: false` | Falta validar la concurrencia real |
| F32 anulación de periodo cerrado y reapertura | Parcial | `PlanWorkspace.tsx` | La API no informa si ya hay una aprobación previa |
| F32 historial | Local | `Modal` | Solo ADMIN/SUPER_ADMIN. No reutiliza `EntityHistoryDrawer` (es de registros): desviación de V6 |
| RF-17 separación de funciones | Local | `blockActions` | La decide el backend |
| S12 sin autoconcesión | Local | `PlanConfigForm.tsx` | |
| V1–V5 | Local | | Ver «Decisiones» |
| CA-13 responsivo y temas | Parcial | capturas 1440/1280/1024/768/375 claro y oscuro | Sin el marco de la aplicación; teclado y contraste AA sin validar |
| Acceso a planes existentes | Pendiente | | No se añadió entrada de menú ni listado (requiere autorización) |

## Decisiones

Las dos primeras, **aprobadas por el Owner el 23-12-2026**.

1. **«Referencia»**: celda de solo lectura con el valor **publicado** del bloque de referencia (`against_block`) de la regla de cuadre, misma dimensión e indicador. Solo aparece si el bloque tiene regla. El cuadre usa lo mismo que el modelo para el otro lado: lo publicado.
2. En periodo cerrado capturar exige `capturar` **y** `corregir_cerrado`. Lo cumplen la pantalla y `save_draft` (también al retirar un valor); probado con dobles.
3. Por confirmar: en móvil, «Publicado» y «Referencia» pasan bajo el nombre de la fila para dejar «Nuevo» visible.

## Casos

Automatizados en `frontend/tests/objectivePlans.test.mjs` (12): decimales exactos, ausencia frente a cero, validación por tipo y rango, estados de celda, conflicto, cuadre, RF-17, bloqueo de publicación, periodo cerrado, periodicidad, configuración, apagado por omisión y dobles fuera del producto.

Para la validación posterior (integración y regresión, **sin ejecutar**):

| Caso | Esperado |
| --- | --- |
| Sin la variable, alta de un catálogo Objetivos | Pantalla idéntica a la actual; las rutas de planes dan 404 |
| Con la variable, elegir «Plan de objetivos» con datos capturados | Aviso de cambios sin guardar |
| Alta con datos incompletos | Lista de problemas; no se envía |
| Guardar versión sobre una versión antigua | 409 con mensaje; no se sobrescribe |
| Dos sesiones guardan la misma celda | Aviso, «Revisar versión actual», celda en conflicto, edición conservada |
| Quien capturó intenta aprobar | Botón deshabilitado y 403 en el backend |
| Sin permiso | La acción no se dibuja |
| EDITOR o VIEWER busca el historial | No hay botón; 403 en el backend |
| Publicar o anular | Deshabilitado; `PLAN_PUBLICATION_BLOCKED` en el backend |
| Salir con cambios sin guardar (periodo, bloque, enlace, Atrás) | Confirmación |
| Recorrido solo con teclado y lector de pantalla | Todo alcanzable, con nombre y estado |
| Regresión completa (`npm test`, lint, build) y backend | En verde |

## Evidencia visual

`node tests/harness/objective-plans/build.mjs <salida> <woff2 de Maven Pro>` (desde `frontend/`) genera un HTML que se abre como archivo, sin servidor ni red, con los componentes reales y el doble sintético `tests/doubles/objectivePlanDouble.ts`. Parámetros: `vista=grid|config`, `sesion=ana|beto|pau`, `escenario=captura|revision|aprobado|conflicto|cerrado`, `accion=celdas|conflicto|historial|anulacion`, `tema=dark`.

## Huella

`python scripts/dev_objective_plans_manifest.py` desde la raíz de esta copia (incluye el candidato DEV más la interfaz).

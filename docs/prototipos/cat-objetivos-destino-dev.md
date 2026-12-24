# CAT-OBJETIVOS · Propuesta de destino DEV para planes (23-12-2026)

Estado: **configuración local preparada, nada aplicado** (la constante, el modo DEV de la migración y el arnés ya están en el código; ver el expediente DEV, que manda sobre este documento). No se creó ningún recurso ni se cambió ningún permiso. DEV sigue sin destino de planes y falla cerrado.

## Propuesta

| Qué | Valor |
| --- | --- |
| Bitácora y vistas | `base-maestra-gn.int_objetivos_dev` (dataset nuevo) |
| Metadata de planes | `base-maestra-gn.catalog_manager_dev` (la de control de DEV) |
| Organizaciones | solo una de prueba, con su fila en `objective_plan_destinations` y en `objective_plan_control` |
| Datos | solo sintéticos |

## Aislamiento

- `DEV_PLAN_DESTINATIONS = {("base-maestra-gn", "int_objetivos_dev")}` en `app/environments.py`, solo en el perfil de desarrollo.
- No entra en `catalog_destinations`: ningún catálogo normal puede usarlo.
- Producción no lo admite, y DEV no admite `int_objetivos`.

## Qué falta para aplicarlo (cada punto con autorización aparte)

1. Crear el dataset, en la misma región que la metadata de DEV.
2. Sin cambios de IAM: la ventana usa la ADC de `bdccenter@grupogranauto.mx` y el aislamiento lo imponen las guardas (ver el expediente).
3. Añadir la constante anterior y adaptar `scripts/migrate_objective_plans.py`, que hoy solo admite producción.
4. Ejecutar la migración en DEV.

## Qué debe acreditar DEV antes de desbloquear la publicación

`OBJECTIVE_PLANS_PUBLICATION_ENABLED` sigue apagado hasta comprobar en BigQuery:

1. Dos altas simultáneas con el mismo nombre dejan un solo plan.
2. Retirar a un aprobador mientras se publica: nunca confirman las dos operaciones.
3. Desactivar, quitar la organización o retirar la concesión a quien publica o al aprobador mientras se publica: la revocación efectiva antes de confirmar rechaza la publicación.
4. La publicación no hace fallar la operación de accesos. La guarda modifica `usuarios` y `usuario_organizacion` sin cambiar valores; si aborta la revocación, hay que añadir reintento o cambiar de diseño.
5. Dos publicaciones de bloques dependientes: solo gana una (CA-08).

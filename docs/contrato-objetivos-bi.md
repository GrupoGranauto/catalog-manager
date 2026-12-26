# CAT-OBJETIVOS · Contrato con BI (F34)

Lo que BI puede leer de los planes de objetivos. Se define en `backend/app/services/objective_plan_schema.py`.

**Estado:** probado en DEV con filas inventadas. En producción las vistas no existen todavía: se crean con la migración (F35), y ahí se decide quién de BI puede leerlas. La comparación contra las hojas y las vistas puente de panel-gran es parte del piloto y corte (F36).

## Qué leer

Todo está en el dataset de planes (`base-maestra-gn.int_objetivos`; en DEV `int_objetivos_dev`). Los borradores nunca llegan aquí. **BI lee las vistas, no la tabla.**

| Vista | Una fila es |
| --- | --- |
| `objetivos_plan_bitacora__vigente` | el valor vigente de una celda |
| `objetivos_plan_bitacora__historial` | cada publicación y cada anulación |
| `objetivos_plan_bitacora__periodos` | un periodo con al menos una publicación |
| `objetivos_plan_bitacora__vigente_nissan` | el vigente, con el formato de la guía Nissan |

## Columnas de `__vigente` y `__historial`

| Columna | Significado |
| --- | --- |
| `organizacion_id`, `plan_id` | de quién es el valor. **Filtrar siempre por plan** |
| `periodo`, `periodo_desde`, `periodo_hasta` | clave y fechas del periodo tal como estaban al publicar |
| `version_calendario`, `zona_calendario` | calendario usado |
| `bloque`, `indicador` | claves internas. No usarlas para filtrar |
| `bloque_nombre`, `indicador_nombre` | nombres al publicar. Vacíos en filas de DEV anteriores a F34 |
| `miembro_1`, `miembro_2` | llave de cada dimensión (`miembro_2` vacío con una sola) |
| `nombre_1`, `nombre_2` | nombre visible de cada llave al publicar |
| `instantanea_1`, `instantanea_2` | JSON con catálogo, campo llave y campo de presentación de origen |
| `valor` | NUMERIC. Vacío solo en anulaciones |
| `version` | sube de uno en uno por celda |
| `estado` | `PUBLICADA` o `ANULADA` |
| `motivo` | descuadre, corrección de periodo cerrado o anulación |
| `lote_id`, `publicado_por`, `aprobado_por`, `fecha_publicacion` | quién y cuándo |

Para traer otros datos de una llave (por ejemplo, a qué CVE pertenece una agencia), cruzar `miembro_n` con el campo llave del catálogo de origen.

## Reglas

- Una celda es plan + periodo + bloque + llaves + indicador.
- Vigente: la versión más alta. Si es `ANULADA`, la celda no tiene valor; nunca reaparece una versión anterior. Ausencia no es cero.
- Nada se actualiza ni se borra: corregir agrega una versión.
- Renombrar un bloque, indicador o registro no cambia lo ya publicado.
- El avance contra ventas, demos, AFD y ritmo lo calcula BI.

## Formato Nissan

`__vigente_nissan` entrega `mes_nissan`, `tipo`, `cve`, `agencia_id`, `nombre`, `periodo`, `desde`, `hasta`, `indicador`, `valor`, `version`, `motivo`, `publicado_por`, `aprobado_por` y `fecha_publicacion`.

Solo incluye filas que siguen esta convención al configurar el plan:

| Qué se escribe en el plan | Cómo |
| --- | --- |
| Clave del periodo | `2026-11`, `2026-11 SEMANA 1` … `SEMANA 6`, o `2026-11 CIERRE` |
| Nombre del bloque | empieza con `Oficial` o `Interno` |
| Nombre del indicador | `CSA` (o `PMA`), `HI`, `EPOWER` (o `H60`, `E-Power`), `FLOTAS`, `VENTAS` |
| Llave de la dimensión | oficial: la CVE (número); interno: el identificador de la agencia |

## Límites conocidos (revisar antes del piloto)

- Los periodos de un plan no pueden compartir fechas: el reparto del mes y las semanas van en planes distintos.
- Todos los bloques de un plan usan las mismas dimensiones: oficiales (por CVE) y reparto (por agencia) van en planes distintos, así que el cuadre entre ambos no se revisa en la pantalla.
- Dos planes pueden publicar la misma combinación Nissan; la vista no elige entre ellos.
- Si se borra el último bloque o indicador y se agrega otro, la clave interna se repite y sus versiones continúan las del anterior.

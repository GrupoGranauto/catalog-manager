# CAT-OBJETIVOS · Modelo y prototipo local

Estado: **modelo con pruebas unitarias en local (`backend/tests/test_objective_plan.py`); prototipo estático pendiente de aprobación visual**. No hay rutas, interfaz de producción, migración ni acceso a BigQuery. Datos sintéticos.

| Pieza | Archivo |
| --- | --- |
| Modelo puro (reglas y estados) | `backend/app/services/objective_plan.py` |
| Tablas y vistas (solo texto) | `backend/app/services/objective_plan_schema.py` |
| Prototipo de controles (abrir el archivo en un navegador) | `docs/prototipos/cat-objetivos.html` |

## Cobertura

«Modelo» = la regla existe en el modelo puro. «Prototipo» = se ve en la maqueta. El modelo tiene pruebas unitarias; nada está verificado en DEV ni contra BigQuery.

| Requisito | Criterio | Modelo | Prototipo | Falta |
| --- | --- | --- | --- | --- |
| RF-01 modalidad | CA-01 | no toca el tipo Simple | sí | alta real e inmutabilidad en backend |
| RF-02 destino | CA-03 | sí (`base-maestra-gn` y allowlist) | sí | cablear la allowlist |
| RF-03 configuración | CA-02 | sí, versionada | pantalla estática | formulario real y persistencia |
| RF-04 calendario y cierre | — | cierre automático al terminar el periodo; correcciones con motivo y aprobación | sí | calendario de negocio real (zona por omisión `America/Hermosillo`, configurable) |
| RF-05 instantánea | CA-07 | sí | encabezado | — |
| RF-06 reglas | — | rango, completitud, cuadre, variación, cierre | cuadre y lista | confirmar reglas frente a la demo |
| RF-07 borradores | CA-09 | sí | conflicto simulado | persistencia transaccional |
| RF-08 publicación | CA-04 | sí | sí | atomicidad en BigQuery y patrón E2 |
| RF-09 versionado | CA-05 | sí | parcial | — |
| RF-10 concurrencia | CA-08 | sí (huella con versiones de bloques) | no | prueba de concurrencia en DEV |
| RF-11 anulación | CA-06 | sí | sí | — |
| RF-12 aprobación | CA-10 | sí: aprobadores por organización y plan, distintos de quien captura, sobre una versión exacta | sí | asignación real y persistencia |
| RF-13 historial | CA-11 | sí (`current(as_of=…)`) | lista simple | pruebas por propiedades |
| RF-14 vistas | CA-12 | sentencias | no | cotejar con las vistas puente |
| RF-15 auditoría | — | eventos con clave | no | integrar con `keyed_audit` |
| RF-16 cuadrícula | CA-13 | — | maqueta | DS real, teclado, AA y anchos |
| RF-17 permisos | — | capacidades por actor y lista de aprobadores | selector de sesión | asignación real por organización y plan |
| — | CA-14 | ninguna referencia a panel-gran | — | — |

## Diferencia con el diseño

RF-12 permite configurar la separación capturista/aprobador (obligatoria por defecto). La decisión vigente del Owner es que el aprobador sea distinto, y el modelo no permite desactivarlo.

## Controles del diseño §4 presentados en el prototipo

1. Opción Simple / Plan. 2. Configuración (destino, dimensiones, indicadores, bloques, calendario y aprobadores). 3. Celda editable con estados. 4. Totales y subtotales. 5. Cuadre con motivo.
6. «Antes de publicar». 7. Borrador compartido y conflicto. 8. Enviar a aprobación, aprobar y publicar. 9. Anular celda con motivo (con aprobación si el periodo está cerrado). 10. Encabezado de periodo (abierto o cerrado). 11. Historial de celda y de bloque.

Ninguno está integrado en la aplicación. Escenarios para revisión: `?escenario=config|cerrado|conflicto|anular` y `?tema=dark`.

## Decisiones aplicadas (21-12-2026)

- El periodo se cierra solo al terminar su último día según el calendario; sin días de gracia. Zona por omisión `America/Hermosillo`, configurable.
- Una aprobación dada con el periodo abierto no autoriza correcciones ni anulaciones después del cierre (22-12-2026).
- Cambiar fechas, zona o calendario nunca reabre un periodo cerrado. Uno **sin publicaciones** solo se reabre con una acción explícita, el permiso `corregir_cerrado` y un motivo; el calendario debe cubrir la fecha actual y el periodo vuelve a cerrarse solo. Con publicaciones no se reabre (22-12-2026). La acción existe solo en el modelo: no tiene control en el prototipo.
- Corregir o anular en un periodo cerrado exige motivo, permiso y aprobación de otra persona.
- Aprobadores configurables por organización y por plan; los del plan sustituyen a los de la organización.
- Destino **propuesto** `base-maestra-gn.int_objetivos`: falta confirmar su compatibilidad y autorizar su creación.
- Objetivos Simple no se modifica.

## Actualización 23-12-2026

Aprobadas por el Owner: destino `base-maestra-gn.int_objetivos` para GranAuto, «Pendiente de cuadre», periodos sin traslapes, enteros salvo indicador decimal, aviso de variación mayor a 50 % configurable y reapertura con aprobación independiente. «Enviar a aprobación» se retiró. Hay persistencia, rutas y script de migración en local, sin ejecutar; contrato en `cat-objetivos-contrato-api.md`. Falta la aprobación visual.

## Decisiones que faltan

1. Aprobación visual de los controles.
2. Confirmar `int_objetivos` (allowlist, permisos de la cuenta de servicio y vistas puente).
3. Calendario comercial de cada plan (la zona por omisión es `America/Hermosillo`, configurable).
4. Quién puede corregir periodos cerrados y quiénes son los aprobadores iniciales.
5. Guía frente a demo: negativos y decimales, aviso de variación, versionado por publicación o por celda.

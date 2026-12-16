# ADR E3: alta con fotografía en una sola operación

Estado: **implementado en el servidor, apagado; NO aprobado para activarse** (2026-12-16). E3.1 redujo el alta y conservó la transacción única: seis altas simultáneas en un proceso tardan 11,7 s (antes 37,3 s). El límite de 15 s **se cumple en catálogos normales con un solo proceso** y **no se cumple** entre dos procesos ni en catálogos con llave o referencias. Falta decidir la estrategia definitiva y el formulario.

## Contexto

El alta crea el registro y después sube la foto por separado. Un fallo intermedio deja un registro sin foto, y por eso una foto no podía ser obligatoria (D8). El reemplazo con otra extensión dejaba la foto anterior suelta, y un renombrado podía fallar con los datos ya guardados.

## Decisión

- Interruptor `IMAGE_OPERATIONS=off|drain|on`, `off` por omisión; un valor inválido equivale a `off`. `drain` no admite operaciones nuevas, pero consulta, retoma, limpia y protege los nombres de las existentes.
- Solo catálogos no históricos, en el mismo proyecto de BigQuery que la metadata, con **una** imagen activa y campo que la nombra (D3). Los demás conservan el flujo de siempre.
- Registro durable `operaciones_registro_imagen` (migración aditiva `scripts/migrate_image_operations_table.py`) con una fila de bloqueo.
- E2 no cambia; solo se reutiliza el formato de su clave.

### Orden de un alta

1. Validar y recodificar la imagen, autorizar (`WRITE_RECORDS` y `UPLOAD_IMAGE`), validar los datos y comprobar que no hay un archivo con ese nombre en la carpeta.
2. **Reservar**: un solo `MERGE` que actualiza la fila de bloqueo e inserta si ni la operación ni el nombre están tomados.
3. **Publicar**: subir con nombre temporal propio, comprobar el tamaño, exigir que ningún otro registro use el nombre (la consulta se lanza antes y corre a la vez que la reserva), volver a comprobar que el nombre final no existe y renombrar.
4. **Confirmar**: una transacción con el fin de la operación (exige su `fence`), el registro y su auditoría.

Estados: `RESERVED` pasa a `COMMITTED`, o a `ABORTING` y `ABORTED` (`CLEANUP_FAILED` si la retirada falla cinco veces). `CLEANUP_PENDING` es un reemplazo confirmado con la foto anterior por retirar. El plan separaba además «preparado», «publicando» y «publicado»; se unieron en `RESERVED` porque el contenido (SHA-256) y el nombre temporal ya dicen hasta dónde se llegó, y cada estado añadía una escritura.

### Garantías

- Una clave crea como máximo un registro, con uno o varios procesos.
- Ningún registro queda confirmado sin su foto publicada.
- Nada se borra: lo retirado va a la papelera de la organización. Un archivo que no se puede probar como propio no se toca.
- Riesgo residual: FTP no ofrece «renombrar solo si no existe». Entre la última comprobación y el renombrado queda una ventana muy corta frente a un programa **ajeno** a la aplicación. Dentro de la aplicación la cierra la reserva.

### Recuperación

| Situación | Qué ocurre |
| --- | --- |
| Fallo del almacenamiento | 503; la misma clave retoma la operación |
| Respuesta perdida al confirmar | Se lee el registro de operaciones; repetir no duplica |
| Corte de conexión sin clasificar al confirmar | Se responde 503 y la misma clave lo resuelve leyendo el registro |
| Proceso detenido | El plazo vence a los 3 minutos; otra ejecución toma el relevo con un `fence` mayor |
| Operación abandonada | Se deshace tras 15 minutos más, en un barrido acotado o en `POST /admin/image-cleanup/retry` |
| Renombrado interrumpido | El dato ya está guardado; la respuesta lleva `image_rename: "pending"` y se completa después |

## Validación

- **P1 (simulada)**: 40 pruebas. Se provoca un fallo antes y después de **cada** paso externo en alta, reemplazo, renombrado y limpieza.
- **P2 (FTPS local)**: 7 pruebas con TLS verificado y canal de datos cifrado, con cortes en cada orden que escribe.
- **P3 (BigQuery DEV real, FTPS local con latencia simulada de 0.8 s por conexión y 0.08 s por orden)**: **no aprobada**.

| Operaciones | Tiempo total | Transacción de confirmación |
| --- | --- | --- |
| 1, proceso recién iniciado | 23.1 s | 7.1 s |
| 1, primera de otro proceso | 21.3 s | 6.9 s |
| 6 simultáneas | 37.3 s de mediana y de máximo; la más rápida, 18.5 s | 6.6 s (una) y 17.9 s (cinco agrupadas) |

Las ocho operaciones terminaron bien, sin abortos. El tiempo de una sola ya supera el límite, así que la cola no es la causa principal. En la operación de 21.3 s: unos 4 s de lecturas previas, entre 4 y 5 s de comprobación del nombre y validación, 2 s de reserva, 3 s de publicación y 7 s de confirmación.

La tabla es la medición anterior a E3.1. Siguen sin probar el FTPS real y el navegador.

## Optimización E3.1 (2026-12-16)

**Causa medida.** Cada sentencia de una transacción de BigQuery tarda casi lo mismo con una fila que con diez: `UPDATE` 1,6 s, `INSERT` 1 s. Cada `ASSERT` crea un trabajo interno de unos 0,5 s. La confirmación agrupada de cinco altas repetía dos `INSERT` por alta y tardaba 17,9 s; no era contención.

**Cambios.**

- La confirmación de un grupo usa un `INSERT` por tabla con todas las filas y uno de auditoría. Las comprobaciones son `IF @@row_count … RAISE`, que no crea trabajos internos. Sigue siendo **una sola transacción**.
- Cada alta en curso se anuncia y el grupo la espera como mucho 1 s al reservar y 2 s al confirmar. Sin otras altas en curso no hay espera.
- Una conexión FTPS por alta: la que comprueba el nombre también publica. Si lleva más de 20 s abierta o no responde a `NOOP`, se abre otra.
- Las validaciones, la lectura de la carpeta, la de la operación y la de referencias a la foto corren a la vez.
- La existencia del archivo se comprueba antes de reservar y justo antes del renombrado.

**Caché de metadata.** No se amplió: se conserva la de 30 s que se vacía con cada escritura. La propiedad de la tabla, la huella de llaves y las referencias a la foto se leen como antes.

**Medición en BigQuery DEV** (FTPS local con la misma latencia simulada que en P3):

| Altas simultáneas | Antes | E3.1 |
| --- | --- | --- |
| 1, proceso recién iniciado | 23,1 s | 14,6 s |
| 3, un proceso, metadata sin leer, antes del último ajuste | no medido | 16,1 s |
| 6, un proceso, metadata ya leída | 37,3 s (sin leer) | 11,7 s de mediana y de máximo |
| 6 en dos procesos (3 y 3), metadata ya leída | no medido | 12,1 s y 19,8 s; mediana 15,9 s |

Etapas del grupo de seis: lecturas y apertura del FTPS 2,6 s; reserva 1,6 s; publicación 1,5 s; confirmación 5,7 s. Las 17 altas terminaron con un registro, su foto, una auditoría y la operación confirmada. Seis altas con metadata sin leer no se midieron; por las etapas se estiman entre 14 y 15 s.

Entre procesos BigQuery no admite dos transacciones a la vez sobre el registro de operaciones: la segunda aborta y se reintenta. Es la garantía de fencing y no se puede quitar sin debilitarla.

**Catálogos con llave o referencias** (validado en BigQuery DEV, 8 de 8 casos: llave nueva, repetida y repetida a la vez desde dos ejecuciones; referencia válida e inexistente; `fence` ajeno con y sin guardas). Un rechazo o un `fence` ajeno revierten registro, reserva de llave y auditoría. La confirmación tarda entre 10 y 16 s porque toma los controles de cada catálogo, y **no se agrupa**: el alta completa se estima en 17 a 22 s, y seis a la vez superarían 60 s.

**Reemplazo**: correcto en BigQuery DEV, pero tardó 37,8 s; sus pasos siguen en serie y no se optimizaron. El renombrado no se probó en BigQuery.

Los tiempos no incluyen FTPS real ni fotos grandes.

## Alternativas

Los tiempos de A y B son estimaciones, no mediciones.

- **A. Menos pasos en BigQuery (RECHAZADA por el Owner el 2026-12-16; no implementar).** Escribir el registro con un solo `MERGE` por `registro_id`, agrupando todas las altas en una sentencia; cerrar la operación y auditar después, con recuperación desde el registro de operaciones; y lecturas previas en paralelo. Estimado: de 9 a 12 s una operación y de 12 a 16 s seis. Se pierde la transacción única: la unicidad pasa a depender del `MERGE` y la auditoría puede llegar unos segundos después. Exige repetir P1 y P3.
- **B. Respuesta diferida.** Responder al reservar y mostrar «Guardando…» mientras termina. La petición ya no depende del límite del proxy, pero el total sigue entre 20 y 40 s y un reinicio obliga a enviar la foto de nuevo. Puede sumarse a A.
- **C. Registro de operaciones en una base transaccional.** Es la más rápida y la más costosa: infraestructura nueva, y el registro de datos seguiría en BigQuery sin transacción común.
- **D. No activar E3.** Se conservan el flujo actual y D8. Ver la foto, quitar la selección y rechazar importaciones con foto obligatoria no dependen de E3.

## Decisiones del Owner (2026-12-16)

D3 (una foto por registro), D4 (rechazar la importación completa si la foto es obligatoria), D5 (FTPS local primero, prueba real corta en carpeta sintética, presupuesto DEV) y D6 (foto guardada visible y botón «Quitar selección») aprobadas. Alternativa A rechazada. E3.1 autorizada y ejecutada sin la alternativa A. Para E3.2 (guardado diferido) aprobó estos límites: respuesta inicial con recepción persistente 15 s; una alta 25 s; mediana de seis 40 s; máximo con seis 60 s; cero duplicados y cero registros confirmados sin foto o sin auditoría. Pendiente: continuar con el flujo síncrono o pasar a E3.2.

## Activación y retirada

No encender `on` hasta aprobar la medición y terminar el formulario, que todavía no usa esta ruta. Orden: migrar la tabla, `drain`, `on`. Para retirar: `drain` hasta no tener pendientes, y `off`.

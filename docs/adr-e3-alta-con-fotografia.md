# ADR E3: alta con fotografía en una sola operación

Estado: **implementado en el servidor, apagado; NO aprobado para activarse** (2026-12-16). E3.1 redujo el alta y conservó la transacción única: seis altas simultáneas en un proceso tardan 11,7 s (antes 37,3 s). El límite de 15 s **se cumple en catálogos normales con un solo proceso** y **no se cumple** entre dos procesos ni en catálogos con llave o referencias. La estrategia definitiva es E3.2 (diseño consolidado, sin implementar); falta el formulario.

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

## Diseño E3.2: guardado diferido con recepción persistente (consolidado, sin implementar)

Estado: diseño consolidado con las nueve decisiones del Owner (2026-12-16), a la espera de autorización para implementar. No hay código funcional, migración, consulta a BigQuery ni conexión FTPS real. E3 sigue apagado; E2 y producción no cambian. Dictamen al final: **GO CONDICIONADO**.

### Idea

Responder cuando la **recepción** es durable, no cuando el registro está confirmado. Después, cualquier instancia termina el alta con los pasos de E3.1 (publicar y confirmar en **una transacción única** de registro, operación y auditoría), sin memoria del proceso ni reenviar la foto.

### Decisiones incorporadas

| # | Decisión | Dónde se refleja |
| --- | --- | --- |
| 1 | Catálogos con llave o referencias fuera de E3.2 v1; su activación en E3.1 sigue pendiente | Banderas y casos |
| 2 | Revalidar permisos al recibir, recuperar y confirmar | Permisos |
| 3 | Solo avisos existentes, sin panel nuevo | Formulario |
| 4 | 10 minutos de reintentos y 24 h desde la recepción; recuperación tras reinicio sin consultas periódicas | Estados y descubrimiento |
| 5 | Migración aditiva DEV: columna `datos` y estado `RECEIVED` | Migración |
| 6 | `IMAGE_OPERATIONS_DEFERRED`, apagado; nuevas solo con E3 en `on`; las pendientes terminan al apagarlo | Banderas |
| 7 | 1000 trabajos y 5 GiB acumulados; 80 % global y por fase | Presupuesto |
| 8 | FTPS real desde el equipo local: 60 conexiones, 30 archivos, 20 MB, cero trabajos BigQuery | FTPS real |
| 9 | Recuperar datos y foto solo el usuario autorizado y dentro de la vigencia; fallos recuperables y cancelaciones definitivas; datos temporales fuera al confirmar, cancelar, revocar o vencer | Recuperación |

### Banderas

| `IMAGE_OPERATIONS` | `IMAGE_OPERATIONS_DEFERRED` | Altas nuevas | Pendientes |
| --- | --- | --- | --- |
| `off` | cualquiera | flujo de siempre | **no avanzan** |
| `drain` | cualquiera | no se admiten | terminan |
| `on` | `off` (omisión) | síncronas (E3.1) | terminan |
| `on` | `on` | diferidas, solo catálogos compatibles **sin llave ni referencias** | terminan |

Un valor inválido equivale a `off`. Procedimiento para retirar: apagar `IMAGE_OPERATIONS_DEFERRED`, pasar a `drain` hasta no tener pendientes y solo entonces `off`. Con pendientes y `off`, vencerán a las 24 h y se cancelarán con su dato eliminado. Un catálogo con llave o referencias recibe `409 IMAGE_DEFERRED_UNAVAILABLE`; conserva el camino de E3.1, que no cumple los 15 s (estimado 20 s) y por eso su activación sigue pendiente.

### Qué es «recibida»

Las tres cosas, y solo entonces la operación pasa a `RECEIVED`:

1. La fila de operación con los datos validados del registro y el contexto de auditoría en `datos` (JSON, sin secretos).
2. La foto recodificada, subida con nombre temporal propio, con tamaño y SHA-256 comprobados.
3. El nombre reservado.

El instante de recepción y el vencimiento (`recibido_en`, `vence_en` = +24 h) los fija **BigQuery** en la misma sentencia que marca `RECEIVED`, no el reloj de un proceso.

### Máquina de estados

Se añade un único estado, `RECEIVED`. «Recuperable» y «sin dueño» se distinguen con `error_code` y `lease_hasta`, sin estados extra.

| Estado y condición | Significado |
| --- | --- |
| `RESERVED` | Recibiendo; aún no hay recepción durable |
| `RECEIVED`, plazo vivo | Una ejecución la está terminando |
| `RECEIVED`, plazo vencido, sin código | Sin dueño: espera relevo |
| `RECEIVED`, plazo vencido, con código recuperable | Falló; conserva datos y foto hasta `vence_en` |
| `ABORTING`, `ABORTED`, `CLEANUP_FAILED` | Cancelación definitiva y retirada |
| `COMMITTED` | Confirmada |

| T | Origen y destino | Disparo y guarda | Escritura |
| --- | --- | --- | --- |
| T1 | nada a `RESERVED` | reserva (`MERGE`) | incluye `datos` |
| T2 | `RESERVED` a `RECEIVED` | foto verificada; mismo `fence` | `UPDATE` con `recibido_en`, `vence_en` y SHA; agrupable; conserva el plazo |
| T3 | `RECEIVED` sin dueño a plazo vivo | relevo; `fence` +1; plazo vencido | `take_over` ya existente |
| T4 | `RECEIVED` a `COMMITTED` | revalida permisos; `fence` y estado `RECEIVED` y `vence_en` futuro | transacción única; deja `datos` en NULL |
| T5 | `RECEIVED` a `RECEIVED` con código | fallo recuperable; libera el plazo | `move` |
| T6 | `RECEIVED` con código a plazo vivo | la misma clave, misma huella, usuario autorizado, dentro de la vigencia | relevo; nueva ventana de 10 min, **no** nueva vigencia |
| T7 | `RECEIVED` a `ABORTING` | cancelación definitiva (tabla siguiente) | `datos` en NULL en la misma sentencia |
| T8 | `ABORTING` a `ABORTED` | retirada del temporal | existente |
| T9 | `RESERVED` abandonada a `ABORTING` | 15 min sin plazo | existente; no cubre `RECEIVED` |

| Fallo | Clase | Acción para la persona |
| --- | --- | --- |
| Almacenamiento no disponible, BigQuery sin respuesta, reintentos agotados (10 min), nombre en uso por otra operación | Recuperable, `retry` | Reanudar con la misma clave |
| Nombre ocupado por un archivo ajeno, datos que ya no cumplen el catálogo | Recuperable, `edit` | Corregir y enviar con otra clave; la anterior se cancela al recibirse la nueva |
| Permiso retirado, usuario inactivo, catálogo desactivado, incompatible o ahora protegido, vigencia vencida | **Definitiva** | Ninguna: se cancela y se elimina el dato |

### Concurrencia, idempotencia y confirmaciones duplicadas

- Identificadores estables: operación y registro derivan de catálogo, usuario y clave. Misma clave y huella: devuelve el estado. Otra huella: conflicto.
- Una sola ejecución escribe: relevo condicionado a plazo vencido y `fence`; el perdedor sale como «omitida».
- La transacción de confirmación exige `fence` **y** estado `RECEIVED` **y** vigencia. Una segunda confirmación falla antes de insertar y la transacción se revierte, así que no hay registro ni auditoría duplicados. Un corte sin respuesta se resuelve leyendo el registro (existente).
- Dentro del proceso, un conjunto de operaciones en curso evita que el segundo plano y la consulta de estado terminen la misma a la vez.
- La confirmación agrupa como en E3.1; los controles de permiso del grupo se leen una vez por usuario y catálogo.

### Descubrimiento tras reinicios, sin consultas periódicas

Se **elimina** el barrido cada 30 s de la propuesta anterior.

1. **Al arrancar**, una sola lectura de las `RECEIVED` sin dueño vivo (con retraso aleatorio de 5 a 15 s para varias instancias); cada una se toma por relevo condicionado. En régimen estable: **cero lecturas**.
2. Si esa lectura ve una `RECEIVED` con plazo vivo de otra instancia, se programa **un** aviso en el instante en que vence, no un ciclo.
3. La instancia que recibió termina de inmediato y reintenta en memoria durante 10 minutos. Los reintentos son las propias operaciones, no consultas.
4. La consulta de estado se atiende desde la memoria si el proceso conoce la operación (cero BigQuery). Si no, una lectura por consulta; si encuentra una `RECEIVED` sin dueño, toma el relevo. El formulario consulta con espera creciente de 2 a 5 s durante ~90 s.
5. El barrido oportunista actual (como mucho uno cada 10 min por proceso, tras una operación) incluye ahora las `RECEIVED` vencidas.

Límite conocido: si una instancia muere sin reiniciarse, hay otras vivas y nadie consulta, la alta espera al siguiente arranque, consulta o barrido, y como tope vence a las 24 h y se cancela. Con una sola instancia, la caída implica reinicio y lo cubre el punto 1.

### Recuperar datos y foto

Solo para el usuario autor, con permisos revalidados, estado `RECEIVED` con código recuperable y vigencia vigente.

- `GET .../image-operations/{clave}` devuelve estado, `action` (`retry`, `edit`, `none`) y, si hay algo recuperable, `recover: true`.
- `GET .../image-operations/{clave}/recover` devuelve los datos; `.../photo` entrega la foto temporal desde el almacenamiento.
- Cualquiera de esas llamadas con permiso retirado cancela la operación (T7) y elimina el dato.
- **Se eliminan** los datos temporales (`datos` en NULL) al confirmar, al cancelar definitivamente, al revocar permisos y al vencer. La foto temporal no se borra: sigue la regla vigente de que lo retirado va a la papelera de la organización (pregunta pendiente 2).

### Permisos

Se revalidan con lectura fresca, sin la caché de metadata de 30 s, al recibir, al recuperar o reanudar y justo antes de confirmar: usuario activo y `WRITE_RECORDS` y `UPLOAD_IMAGE` sobre el catálogo, y catálogo todavía compatible y sin llave ni referencias. La terminación no necesita sesión abierta: usa el usuario guardado. Costo: una lectura por usuario y catálogo en cada terminación, en paralelo con la publicación. Si se retira el permiso y nadie vuelve a tocar la operación, el dato permanece hasta el siguiente paso de terminación o hasta `vence_en`; es un límite aceptado y documentado.

### Formulario y avisos (sin controles nuevos)

- Al enviar: la espera actual hasta `202` (límite 15 s). Con `202`: el mismo aviso pasa a «Guardando…» y no admite otro envío del mismo formulario.
- Consulta con espera creciente; a los ~90 s: «Sigue guardándose; puedes salir».
- Al volver al catálogo o iniciar sesión de nuevo, la clave pendiente se consulta una vez y el resultado sale con el aviso existente. Cerrar sesión no afecta la operación.
- Fallo recuperable `retry`: el aviso lo dice y el botón de guardar existente reanuda con la misma clave. Fallo `edit`: el formulario existente se rellena con los datos y la foto recuperados y el guardado existente envía una operación nueva. Definitiva: solo el mensaje.
- La clave se genera como hoy (commit 8443484); hay que comprobar al implementar que cambiar los datos genera una clave nueva.
- No hay panel, lista de pendientes ni botón nuevo. Si hiciera falta uno, se presenta primero.

### Casos

| Caso | Recepción | Terminación |
| --- | --- | --- |
| Catálogo normal | Igual | Publicar y confirmar; agrupable |
| Con llave o referencias | **Fuera de v1** (409) | Camino de E3.1; activación pendiente |
| Reemplazo | Foto nueva temporal y `datos` | Publicar, confirmar y retirar la anterior (`CLEANUP_PENDING`). Hoy 37,8 s: hay que paralelizar sus lecturas como el alta |
| Renombrado | No cambia: datos primero y `image_rename: pending` | Comparte el relevo y el barrido |

### Rendimiento esperado (estimado con las etapas medidas de E3.1; no medido)

| Alta (catálogo normal) | Recepción | Hasta confirmar | Límite |
| --- | --- | --- | --- |
| Una | 7 a 9 s | 14 a 17 s | 15 y 25 s |
| Seis simultáneas, un proceso | 9 a 12 s | 17 a 25 s; mediana ≈ 21 s | 40 s de mediana y 60 s de máximo |
| Seis en dos procesos | 9 a 12 s | hasta ≈ 32 s | 60 s de máximo |

Recepción: lecturas y apertura FTPS 2,6 s, reserva 1,6 s, subida 1,5 s, marca 1,6 s. Todo depende de una latencia FTPS real que no se ha medido.

### Migración aditiva (solo DEV, sin ejecutar)

`ALTER TABLE operaciones_registro_imagen ADD COLUMN IF NOT EXISTS datos STRING` y `... ADD COLUMN IF NOT EXISTS vence_en TIMESTAMP` (implementado: `datos` es texto JSON, no tipo JSON, y la vigencia tiene su propia columna; ampliación menor de la decisión 5, pendiente de confirmar). Script: `scripts/migrate_image_operations_deferred.py` (dry-run por defecto, no ejecutado). `RECEIVED` es un valor nuevo de una columna de texto: no necesita otro cambio. Sin relleno ni borrado. Idempotente. Verificación con una lectura. El arnés solo admite este `ALTER` en la fase M, sobre esa tabla y con `IF NOT EXISTS`.

### Presupuesto

Acumulado: 1000 trabajos y 5 GiB. Previo: **519 trabajos y 2230 MiB**. Control preventivo: **80 % global = 800 trabajos y 4096 MiB** (281 trabajos y 1866 MiB disponibles) y 80 % por fase. Se cuentan el trabajo principal, las sentencias internas, los fallos y la limpieza. Los topes parciales previos de P3 y P4 quedan sustituidos por este plan.

| Fase | Contenido | Tope (trabajos / MiB) | Parada al 80 % |
| --- | --- | --- | --- |
| M | Migración y verificación | 6 / 30 | 4 / 24 |
| F1 | Normal: una en frío y seis simultáneas, un proceso | 90 / 450 | 72 / 360 |
| F2 | Reinicio: dos procesos; el primero cae tras `RECEIVED` y el segundo termina | 35 / 200 | 28 / 160 |
| F3 | Cancelaciones y recuperación: permiso retirado, fallo recuperable con datos y foto, vencimiento acelerado | 50 / 300 | 40 / 240 |
| F4 | Reemplazo diferido, uno | 30 / 150 | 24 / 120 |
| F5 | Limpieza y verificación (**reservada desde el inicio**; nadie más la gasta) | 25 / 120 | usa su tope completo |
| | **Total del plan** | **236 / 1250** | |

Sin asignar: 45 trabajos y 616 MiB antes del 80 %. **No se reasignan solos.** Pasar del 80 % exige nueva autorización (quedarían 245 trabajos hasta el 100 %). FTPS real: 0 trabajos BigQuery.

### Arnés validado localmente

`.claude/entregables/continuidad_e3_2026-12-16/arnes_e32/` (`e32_guard.py`, `test_e32_guard.py`). **31 de 31 pruebas** con un cliente simulado, sin BigQuery ni FTPS. Al alterar el 80 % o el disparo por error inesperado, las pruebas fallan (7 y 1 fallos), así que muerden. Cubre: cobro antes de enviar con sentencias internas estimadas; parada por fase y global sin cobrar; reserva de limpieza; límite del 100 %; concurrencia; libro ilegible; lista blanca de tablas, verbos y `ALTER`; el comentario JSON que bloqueó confirmaciones legítimas en P4 sin que un comentario pueda ocultar una escritura; error inesperado que bloquea todo salvo limpieza; modo de ensayo que imprime y no ejecuta; **puerta que impide una corrida DEV si las pruebas locales no pasaron con ese mismo código** (el encadenado a una prueba fallida de E3.1); límites de FTPS y ruta aislada.

### Pruebas dirigidas a E3.2

No se repiten P1, P2, las 59 de E3.1 ni las pruebas de llaves y referencias.

Local, antes de cualquier DEV:
- L1: estados y recuperación: fallo antes y después de T1, la subida, T2, el relevo, la publicación y la confirmación; después, **proceso nuevo que termina solo con el diario y el temporal**.
- L2: FTPS local: el temporal sobrevive a un corte; una subida parcial no llega a `RECEIVED`; lectura de la foto para recuperar.
- L3: concurrencia: dos instancias que se disputan el relevo, segundo plano contra consulta, doble confirmación; exactamente un registro y una auditoría; consulta de estado sin trabajos BigQuery.
- L4: permisos retirados al recibir, al recuperar y al confirmar; `datos` en NULL en cada salida.
- L5: vigencia y ventanas con reloj simulado; clasificación recuperable y definitiva.
- L6: matriz de banderas; catálogos protegidos rechazados; apagar `IMAGE_OPERATIONS_DEFERRED` no frena a las pendientes.
- L7: descubrimiento: una lectura al arrancar, cero en régimen estable, un aviso para un plazo vivo.
- L8: frontend: espera creciente, recuperación, sesión cerrada y vuelta, y que no aparezca ningún control nuevo.
- L9: arnés (hecha: 31 de 31).

DEV, solo con autorización por fase y deteniéndose al primer fallo: M, F1, F2, F3, F4 y F5 según el presupuesto. Criterio común: cero duplicados, cero registros confirmados sin foto o sin auditoría, `datos` en NULL en todo estado terminal, y los tiempos aprobados. Para probar la vigencia y las ventanas, un reemplazo de sus valores **solo con `ENVIRONMENT=development`** (pregunta pendiente 4).

### FTPS real (equipo local; 60 conexiones, 30 archivos, 20 MB, cero BigQuery)

El arnés valida primero la ruta (`isolated_path`): bajo una raíz sintética que el Owner nombre, un solo nivel `qa_e32_AAAAMMDD`, sin `..` y sin coincidir ni anidarse con una carpeta de organización.

1. **Sin conexión**: validar ruta, límites y que las credenciales vengan de la configuración local existente. No se leen ni se imprimen.
2. **Una conexión de solo lectura**: TLS verificado, `PWD` y listado de la raíz sintética. Se detiene si la ruta existe, si falta la raíz o si coincide con una carpeta de organización. Aún sin escribir.
3. **Escrituras en la ruta aislada**: 10 ciclos de conexión (con TLS e inicio de sesión), 20 `NOOP` en una conexión, 5 archivos de 0,1 MB, 5 de 1 MB y 5 de 2 MB (una conexión cada uno), 10 renombrados, tamaños y listado. Total aproximado: 28 conexiones, 15 archivos y 15,5 MB.
4. **Limpieza**: solo los archivos que la propia prueba creó y su carpeta, comprobando la ruta antes de cada orden.
5. **Resultado**: mediana y percentil 90 por operación, que alimentan el simulador local. Si la conexión supera 2 s, un `NOOP` 0,3 s o la subida cae de 0,5 MB/s, se vuelven a estimar los tiempos antes de implementar.

Ruta propuesta, a confirmar por el Owner: `<raíz sintética>/qa_e32_AAAAMMDD/`. Aún no hay carpeta sintética nombrada ni verificada (D5).

### Riesgos

- La latencia FTPS real y los tiempos de recepción son estimaciones.
- `datos` guarda datos de usuario un máximo de 24 h: limitar quién lo lee y vaciarlo en cada salida.
- El nombre queda retenido mientras haya una `RECEIVED` o una recuperable.
- Un permiso retirado se detecta solo en el siguiente paso de terminación, de recuperación o al vencer.
- Una instancia que muere sin reiniciarse puede dejar una alta esperando hasta una consulta, un arranque, un barrido o las 24 h.
- El reemplazo mide 37,8 s hoy y debe paralelizarse para cumplir 25 s.
- Los catálogos protegidos quedan sin una ruta que cumpla los tiempos.

### Preguntas pendientes

1. Confirmar la vigencia de 24 h desde `RECEIVED` y la ventana de 10 min con renovación al reanudar, sin renovar la vigencia.
2. La foto temporal de una cancelación: ¿papelera (regla actual) o borrado físico?
3. Aceptar el campo `reemplaza_clave` en la alta (cancela la operación anterior al recibirse la nueva).
4. Aceptar un reemplazo de las ventanas solo en desarrollo para probar vigencia y reintentos.
5. Nombrar la raíz sintética del FTPS y autorizar su primera conexión de solo lectura.
6. Confirmar el presupuesto por fase y que los 45 trabajos sin asignar no se reasignan solos.
7. Confirmar que el frontend regenera la clave al cambiar los datos.

### Dictamen: GO CONDICIONADO

Implementar es viable: los estados no se contradicen, las garantías de E3.1 se conservan y el presupuesto y el arnés están definidos y probados localmente. Condiciones: respuestas a las preguntas 1 a 4 antes de codificar; implementar por bloques con las pruebas locales L1 a L8 en verde antes de cualquier DEV; cada fase DEV, la migración y el FTPS real con autorización propia. Producción: NO-GO.

## Alternativas

Los tiempos de A y B son estimaciones, no mediciones.

- **A. Menos pasos en BigQuery (RECHAZADA por el Owner el 2026-12-16; no implementar).** Escribir el registro con un solo `MERGE` por `registro_id`, agrupando todas las altas en una sentencia; cerrar la operación y auditar después, con recuperación desde el registro de operaciones; y lecturas previas en paralelo. Estimado: de 9 a 12 s una operación y de 12 a 16 s seis. Se pierde la transacción única: la unicidad pasa a depender del `MERGE` y la auditoría puede llegar unos segundos después. Exige repetir P1 y P3.
- **B. Respuesta diferida.** Responder al reservar y mostrar «Guardando…» mientras termina. La petición ya no depende del límite del proxy, pero el total sigue entre 20 y 40 s y un reinicio obliga a enviar la foto de nuevo. Puede sumarse a A.
- **C. Registro de operaciones en una base transaccional.** Es la más rápida y la más costosa: infraestructura nueva, y el registro de datos seguiría en BigQuery sin transacción común.
- **D. No activar E3.** Se conservan el flujo actual y D8. Ver la foto, quitar la selección y rechazar importaciones con foto obligatoria no dependen de E3.

## Decisiones del Owner (2026-12-16)

D3 (una foto por registro), D4 (rechazar la importación completa si la foto es obligatoria), D5 (FTPS local primero, prueba real corta en carpeta sintética, presupuesto DEV) y D6 (foto guardada visible y botón «Quitar selección») aprobadas. Alternativa A rechazada. E3.1 autorizada y ejecutada sin la alternativa A. Para E3.2 (guardado diferido) aprobó estos límites: respuesta inicial con recepción persistente 15 s; una alta 25 s; mediana de seis 40 s; máximo con seis 60 s; cero duplicados y cero registros confirmados sin foto o sin auditoría. Diseño de E3.2 consolidado con las nueve decisiones (sección «Diseño E3.2»); falta autorización para implementarlo.

## Activación y retirada

No encender `on` hasta aprobar la medición y terminar el formulario, que todavía no usa esta ruta. Orden: migrar la tabla, `drain`, `on`. Para retirar: `drain` hasta no tener pendientes, y `off`.

## Implementación local de E3.2 (16-12-2026, sin commit)

Estado: implementado y probado en local; sin migración, sin BigQuery, sin FTPS real. Apagado por omisión (`IMAGE_OPERATIONS_DEFERRED=off`).

| Pieza | Dónde |
|---|---|
| Estado `RECEIVED`, `datos`, `vence_en`, recepción agrupada, sustitución atómica, cancelación sin dueño, lecturas de pendientes | `backend/app/services/image_journal.py` |
| Foto recibida con nombre temporal estable (`stage`, `finalize`, `read_staged`) | `backend/app/services/image_operation_storage.py` |
| Recepción, terminación con reintentos de 10 min, reanudación, recuperación, `reemplaza_clave`, cancelaciones, descubrimiento al arrancar | `backend/app/services/image_deferred.py` (nuevo) |
| Permisos actuales sin caché de sesión | `auth_service.resolve_fresh_user` |
| Rutas: 202 `received`; lista, `resume`, `recover`, `photo`; capacidad `image_create_deferred`; cabecera `Replaces-Key` | `backend/app/routes/catalogs.py` |
| Banderas y plazos de desarrollo | `backend/app/config.py`, arranque en `main.py` |
| Claves en memoria, espera y resultados | `frontend/src/lib/imageCreate.ts`, `services/imageOperations.ts`, rama en `DynamicRecordForm.tsx` |

Decisiones de implementación: (1) los plazos propios (`IMAGE_DEFERRED_*_SECONDS`) solo se aceptan con `ENVIRONMENT=development`; fuera de él la aplicación no arranca. (2) Descubrimiento: una lectura al arrancar con retraso aleatorio de 5 a 15 s, un único aviso para el plazo vivo más próximo y el sondeo de estado; no hay barrido periódico. (3) El estado se sirve desde memoria cuando este proceso la está terminando (cero consultas). (4) La sustitución es una sola transacción: la nueva queda `RECEIVED` con la vigencia de la anterior y la anterior pasa a cancelada; si la anterior se confirmó antes, la transacción falla y no se crea nada. Lo retirado de la anterior son solo temporales, nunca el archivo final que la nueva pudo reutilizar. (5) Tras un reinicio, quien retoma da su propia ventana de 10 min; solo lo recuperable (`RETRIES_EXHAUSTED`, `NAME_BUSY`, `NAME_CONFLICT`, `DATA_INVALID`) espera a la persona.

Pendiente en el formulario (no implementado, requiere decisión de interfaz): al abrir el alta no se listan ni se rellenan envíos pendientes de otro dispositivo; los servicios `listImageOperations` y `recoverImageOperation` existen pero ninguna pantalla los usa, y no se añadió ningún control nuevo. Reanudar tampoco tiene botón: hoy se reanuda al volver a guardar.

## Criterio F16 y medición en DEV (2026-12-23)

Decisión del Owner: **el límite de 15 s aplica a la recepción durable**, desde que inicia el envío hasta su aceptación segura (`202 received`). La **confirmación definitiva se mide aparte**, con los límites ya aprobados (un alta 25 s; mediana de seis 40 s; máximo 60 s). F16 sigue abierto; E3 y E3.2 siguen apagados. Las cifras anteriores de este documento se conservan.

Condiciones de la medición: DEV desde un equipo local contra BigQuery (no desde Coolify), FTPS local, fotos sintéticas pequeñas. El arnés conectaba a `localhost` con el servidor en `127.0.0.1`: cada conexión FTPS nueva pagó unos 2 s ajenos a la aplicación (comprobado en local: 2,1 s frente a 0,0 s). La latencia del FTPS real no está medida.

| Caso | Recepción | Confirmación (desde el envío) |
| --- | --- | --- |
| Alta suelta | 6,2 a 9,6 s | sin tiempo registrado por separado |
| Primera tras reiniciar la instancia (una muestra) | **19,2 s** | n/d |
| 3 simultáneas, 2 procesos | 10,0 a 14,2 s | 26,5 a 32,2 s |
| 6 simultáneas, 2 procesos | 12,0 a 14,9 s | 27,4 a 35,5 s |
| Sustitución (V3c) | **20,3 s** | 35,8 s |
| Reanudación | no aplica | 22,6 s |
| Caída de la instancia receptora | (la de su alta) | 236 s |

**Sustitución (20,3 s):** BigQuery 18,2 s, almacenamiento 4,1 s en 2 conexiones, 19 consultas (un alta normal: unas 15). Por código, hace en serie lo que el alta normal no hace: dos lecturas previas de la anterior, una transacción de dos actualizaciones en lugar de una, y la retirada de la anterior **antes** de responder. No se midió cada tramo por separado.

**Reinicio (19,2 s):** no quedó el desglose de esa petición. Se envió cerca de 1 s después de arrancar. Otras primeras peticiones de un proceso tardaron 9 a 10 s, así que el arranque en frío por sí solo no lo explica. La coincidencia con el descubrimiento de arranque (5 a 15 s después) es una hipótesis sin comprobar.

### Optimizaciones propuestas (ver F16-OPT-01: las tres implementadas en local)

1. Sustitución: retirar la anterior después de aceptar, en segundo plano. La anterior ya queda `ABORTING` en la misma transacción y la limpieza ya retoma los fallos; no se borra nada.
2. Sustitución: leer la anterior en una sola consulta y en paralelo con las demás lecturas; la transacción sigue comprobando todas las condiciones.
3. Reinicio: primero registrar el tiempo por tramo de la recepción; después decidir sobre precalentar el cliente de BigQuery o aplazar el descubrimiento.

No se propone tocar el `fence`, la transacción única de confirmación ni la auditoría. Estimación no medida de 1 y 2: la sustitución quedaría cerca de 13 a 15 s.

## F16-OPT-01: recepción de E3.2 (2026-12-23; local, sin commit, sin medir en DEV)

Sin cambios de esquema. La reserva, la sustitución y la confirmación conservan sus sentencias y condiciones.

**Qué cambia**

1. **La limpieza de la sustituida se difiere.** La transacción de siempre acepta el envío nuevo e invalida el anterior (`ABORTING`, `fence` nuevo, sin `datos`, `SUPERSEDED`). La retirada de su temporal corre después, en segundo plano.
   - Tras una caída la retoman el descubrimiento de arranque (la misma lectura única), el barrido y la reserva que encuentre su nombre ocupado.
   - Entre instancias solo limpia quien toma el turno (`take_over`). Repetirla no hace nada.
   - Nunca toca el archivo final, y la marca `SUPERSEDED` se conserva si la limpieza falla.
2. **Lecturas.** La anterior se lee en una consulta (antes dos) y en paralelo con las demás. En las pruebas, una sustitución ejecuta 4 sentencias antes de responder (antes 8) y una conexión de almacenamiento menos. La limpieza sigue costando 3 sentencias, fuera de la petición.
3. **Tiempos por tramo.** `image_deferred_reception` (`outcome`, `replacement`, `first`, `uptime_s`, `total_ms` y milisegundos de `authorize`, `fields`, `image`, `reads`, `reserve`, `stage`, `mark`) y `image_deferred_discover`. Sin datos, claves, personas, catálogos ni rutas. No incluye lo anterior a la función de la ruta (autenticación y lectura del formulario): para eso, `request_timing`.

**Defectos de `69b016e` encontrados con las pruebas nuevas y corregidos** (solo se alcanzan con E3.2 encendido)

- Reintentar una sustitución que quedó a medias no invalidaba el envío anterior: seguía vivo junto al nuevo.
- Repetir una sustitución ya aceptada respondía 409 en lugar de su estado.
- Si la retirada inmediata fallaba, su recuperación podía mandar a la papelera la foto final del envío nuevo, si tenía el mismo nombre y contenido y aún no estaba confirmada.
- Si la anterior se sustituía justo después de nombrar su foto, quedaba una foto suelta. Ahora la retira la ejecución que la nombró.

**Límites conocidos**

- Hasta que corre la limpieza, la sustituida retiene su nombre unos segundos: otra alta o subida con ese nombre recibe «ocupado». Una nueva sustitución de la cadena la recupera dentro de su petición.
- Queda una foto suelta si la anterior ya había nombrado su archivo con la confirmación en duda y se sustituye antes del reintento, o si el proceso muere entre nombrarlo y detectar la sustitución (ya ocurría).
- Si la nueva intenta usar el nombre en el instante entre que la anterior lo toma y lo retira, queda en conflicto de nombre y la persona reintenta.
- El reinicio (19,2 s) **no está optimizado**: solo queda instrumentado.

**Pruebas locales:** 15 nuevas en `test_image_deferred_supersede.py` (contra `69b016e` fallan 8). En `test_image_deferred.py` una afirmación cambia a propósito: al aceptar, la anterior está `ABORTING` y pasa a `ABORTED` al correr la limpieza. Los dobles no validan SQL de BigQuery ni miden latencia.

**Validación propuesta en DEV (requiere autorización)**

- Sustitución 3 veces, primera recepción tras reiniciar 3 veces y 6 simultáneas 1 vez (regresión), con `FTP_HOST=127.0.0.1` en el arnés.
- Recepción y confirmación medidas aparte, con las líneas por tramo y `request_timing`.
- Cumple si cada recepción es ≤ 15 s y la confirmación respeta 25/40/60 s.
- Invariantes: un registro, una auditoría y una foto por alta aceptada; ningún temporal; sustituidas en `ABORTED`.
- Comprobar en BigQuery real las dos consultas nuevas: lectura de la anterior y descubrimiento con limpiezas pendientes.

## Medición en DEV de F16-OPT-01 (2026-12-23, autorizada por el Owner)

Candidata: `69b016e` más los cambios locales sin commit. DEV desde un equipo local contra BigQuery, FTPS local en `127.0.0.1`, datos sintéticos.

| Caso | Recepción (≤ 15 s) | Confirmación desde el envío |
| --- | --- | --- |
| Primera tras reiniciar (5 muestras) | 7,9 a 9,7 s | 22,6 a 26,8 s (4 válidas; **2 superan 25 s**) |
| Sustitución, muestra 1 | **51,1 s** | **66,4 s** (supera 60 s) |
| Sustitución, muestra 2 | **41,1 s** | 57,0 s |
| Sustitución, muestra 3 | 9,2 s | 23,9 s |
| 6 simultáneas, 2 procesos | 5,6 a 10,7 s | 22,4 a 30,3 s; mediana 26,4 s |

**F16 no cierra.** Dos sustituciones exceden los 15 s y dos altas sueltas exceden los 25 s de confirmación.

**Dónde se fue el tiempo en las lentas.** Metadatos de los 320 trabajos propios: ninguno duró más de 6,6 s (mediana 0,19 s). En las recepciones de 51,1, 41,1 y 29,4 s (la última, un alta normal) hay un hueco de 34, 29 y 20 s en el que BigQuery no tenía ningún trabajo de la instancia; en las demás el mayor hueco es de 0,9 s, salvo un alta de 12,2 s con uno de 5,4 s. El tiempo se pierde antes de que la consulta llegue a BigQuery. La causa **no está determinada**: una conexión reutilizada que murió tras la espera de 30 s del procedimiento es una hipótesis sin comprobar. No hay registro de consultas de la medición anterior (20,3 s), así que no puede saberse si tuvo lo mismo.

**Comparación con la medición anterior.** No es directa: el arnés anterior pagaba unos 2 s por conexión FTPS. La mejora de la primera recepción tras reiniciar (19,2 s antes) no puede atribuirse a esta optimización, que no cambia ese camino.

**Invariantes.** 13 altas confirmadas = 13 registros = 13 auditorías = 13 filas; 3 sustituidas en `ABORTED`; `datos` nulo en todas; ningún temporal al final. Una operación más terminó `PHOTO_MISSING` porque mi arnés perdió su FTPS en memoria al detener la primera corrida: se canceló sin crear registro. Las dos consultas nuevas corrieron en BigQuery real. Una limpieza diferida tardó, chocó con la falla inyectada del caso siguiente, se retomó sola y terminó.

**Incidencia del arnés.** La primera corrida se detuvo en el segundo caso porque el arnés leía el libro de gasto mientras el nodo lo reescribía. Corregido; se repitió completa.

**Consumo y limpieza.** 369 sentencias y unos 1,6 GiB (tope 700 / 6 GiB). DEV quedó igual al inventario inicial.

## Repetición de la sustitución con traza de cada llamada (2026-12-23, autorizada por el Owner)

Misma candidata, cinco sustituciones: tres con la espera previa de 30 s y dos sin ella.

| Muestra | Espera previa | Recepción (≤ 15 s) | Confirmación desde el envío |
| --- | --- | --- | --- |
| 1 | 30 s | 8,0 s | 21,3 s |
| 2 | no | 11,1 s | 23,8 s |
| 3 | 30 s | **30,7 s** | 43,8 s |
| 4 | no | **36,2 s** | 50,0 s |
| 5 | 30 s | **50,4 s** | **63,6 s** |

- **La espera previa no lo explica:** también hay una lenta sin ella. Tampoco hubo conexiones reiniciadas ni reintentos.
- **Dónde está el tiempo:** las recepciones lentas transcurren enteras dentro de llamadas HTTP a BigQuery. En las tres mayores esperas de envío, BigQuery creó el trabajo 9, 10 y 18 s después de que saliera la petición y el trabajo corrió en 1,5 s. En 8 de 302 consultas de resultados de trabajos ya terminados la respuesta tardó 4 s o más (casi siempre unos 5 s). Los hilos detenidos esperaban la primera línea de la respuesta.
- **Sonda de red:** 706 peticiones sin credenciales a la misma dirección, desde el mismo equipo y sin la aplicación, durante 4 minutos: ninguna pasó de 0,29 s. Se corrió después, sin autenticación y en serie, así que no descarta demoras intermitentes.
- **Conclusión:** la demora ocurre entre el envío y la respuesta, fuera del código de la aplicación. No está determinado si es la red de este equipo o el servicio de Google, ni si ocurre en producción. **F16 no cierra.**
- Invariantes: 5 confirmadas = 5 registros = 5 auditorías = 5 filas; 5 sustituidas en `ABORTED`; sin temporales. 222 sentencias y 1,0 GiB (tope 300 / 3 GiB). DEV quedó igual al inventario inicial.

## Sonda sin la aplicación (2026-12-23, autorizada por el Owner)

400 consultas `SELECT 1` desde el mismo equipo, con la misma credencial y librería, sin la aplicación ni datos (0 bytes facturados, 0 errores). La mitad de las peticiones llevaba unos 8 KB.

- Reapareció la demora de unos 5 s: 5 de 800 llamadas (5,0 a 5,2 s), en peticiones pequeñas y en lecturas de resultado; una consulta completa llegó a 10,3 s (mediana 0,52 s). Sin reconexiones ni reintentos.
- **La aplicación no es necesaria para que ocurra.** Queda entre este equipo y BigQuery. No se distingue la red local del servicio de Google, y producción sigue sin medir.
- En la sonda fue menos frecuente que en la corrida de la aplicación (0,6 % frente a 3,3 % de las llamadas) y las esperas de 11 a 20 s no se reprodujeron.

# Pruebas controladas en DEV: concurrencia de las altas de campos

> **Estado: EJECUTADA (2026-11-09/10), cuatro rondas.** Ronda 1 **refutó** el bloqueo `DELETE ... WHERE FALSE`; ronda 2 **validó** la tabla de control `catalog_field_structure_control` para las altas y destapó que el reorden no la usaba; ronda 3 **validó** el reorden con la misma fila de control; ronda 4 **validó** el `PUT` de un campo cuando cambia su orden. Todo en `base-maestra-gn.catalog_manager_dev`, con la identidad
> `bdccenter@grupogranauto.mx` (verificada con `SESSION_USER` antes de cada ejecución), tablas temporales sintéticas con expiración de 1 día, ya eliminadas. Producción (`catalog_manager`) no se tocó.
> Diseño y contrato: [`catalog-field-batch-and-reorder.md`](catalog-field-batch-and-reorder.md) §2.4 y §6.

Los scripts de la prueba **no forman parte del repositorio** (son desechables). El SQL probado es el **exacto** que genera el servicio: se capturó sin red con el doble de pruebas (`backend/tests/fields_world.py`, `ENVIRONMENT=test`), se sustituyeron las dos tablas por las
temporales y se verificó por código que el script no mencionaba `catalog_manager.` (producción) antes de enviarlo. Los casos que necesitan entrelazar sentencias (instantánea antigua) ejecutan los **fragmentos exactos** del script dentro de una sesión de BigQuery.

## 1. Reglas de seguridad (siguen vigentes para repetir la prueba)

- Solo DEV (proyecto compartido `base-maestra-gn`, dataset `catalog_manager_dev`); prohibido tocar `catalog_manager`.
- Identidad `bdccenter@grupogranauto.mx`; si la identidad o el proyecto no coinciden, se detiene todo.
- Tablas temporales propias (`zz_campos_ctl_<aaaammddhhmm>` y `zz_control_ctl_<aaaammddhhmm>`), esquema copiado de `catalogos_campos` sin filas, expiración ≤ 1 día, etiqueta `purpose`. Datos sintéticos (`ZZ_`), `catalogo_id` sintéticos.
- `maximum_bytes_billed` de 100 MiB por job; sin API de Catalog Manager, sin auditoría, sin Firebase/FTP/Coolify.
- Limpieza al final y verificación de que no queda ningún `zz_*`.

## 2. Ronda 1 (2026-11-09/10): bloqueo `DELETE ... WHERE FALSE` — **REFUTADO**

| Caso | Resultado |
|---|---|
| Sintaxis del script (transacción, `RAISE`, `@@row_count`, parámetros `ARRAY<STRUCT>`, JSON) | **PASS** |
| Rollback tras el bloqueo / durante el `INSERT` / antes del `COMMIT` / `@@row_count` inesperado | **PASS** (0 filas; el bloqueo se libera) |
| Mismo nombre en paralelo (×20) | **FAIL**: 11 de 20 iteraciones confirmaron **ambas** (2 filas activas) |
| Nombres distintos en paralelo (×10) | 7 de 10 con un aborto |
| `INSERT` suelto durante el bloqueo | **No se bloquea**; el alta individual atravesaba el mecanismo |
| `UPDATE` suelto durante el bloqueo | Espera hasta el `COMMIT` |
| Otro lote confirma entre el `BEGIN` y el bloqueo | El bloqueo se obtiene **sin abortar** y la lectura de la transacción **no ve** lo confirmado (instantánea del `BEGIN`): duplicado |
| `MERGE` de una sola sentencia que solo inserta | **FAIL**: 20 de 20 con duplicado |

Causa: un `DELETE ... WHERE FALSE` no modifica filas, así que BigQuery no lo trata como conflicto con una transacción que ya confirmó; la comprobación posterior lee una instantánea anterior.

## 3. Ronda 2 (2026-11-10): fila de control — **VALIDADA**

Tablas temporales: la equivalente de `catalogos_campos` y la de control (`catalogo_id`, `version`, `updated_at`) con una fila por catálogo sintético (`...000a`, `...000b`); un tercer catálogo sintético `...000c` **sin** fila.

| Caso | Procedimiento | Esperado | Resultado |
|---|---|---|---|
| **A** batch vs batch, mismo nombre | 2 hilos con barrera, 20 iteraciones | nunca duplicado | **0 duplicados**: 19 «aborto + éxito», 1 «éxito + `FIELD_STRUCTURE_CONFLICT`» (empezó después de la confirmación del ganador) |
| **B** batch vs individual | 20 iteraciones | nunca duplicado | **0 duplicados**: 20 de 20 «aborto + éxito» |
| **C** individual vs individual | 20 iteraciones | nunca duplicado | **0 duplicados**: 20 de 20 «aborto + éxito» |
| **D** catálogos distintos | 2 `catalogo_id`, nombres distintos, 15 iteraciones | medir | **GLOBAL TABLE LOCK CONFIRMED**: 15 de 15 con un aborto aunque eran catálogos distintos; mediana ~5,5 s |
| **E** snapshot crítico | B `BEGIN` + lectura; A (script completo) confirma; B ejecuta el `UPDATE` de control exacto, ×10 | B no continúa con la instantánea vieja | **B aborta siempre** (10 de 10): `Transaction is aborted due to concurrent update against table ...control...` |
| **F** ambos empiezan antes | 2 sesiones `BEGIN`; ambas `UPDATE` de control; ×12 | registrar | 8 de 12 ambos toman el control; en esos 8 el segundo **aborta en el `COMMIT`**; 4 de 12 uno aborta al tomar el control; **0 duplicados** |
| **G** rollback | error tras el control / durante el `INSERT` / antes del `COMMIT` | `version` y filas intactas, control liberado | `version` 94→94 en las tres; 0 filas; el siguiente alta funcionó (95) |
| **H** rendimiento | 5 repeticiones | medir | individual 5,0 s (máx. 5,6); lote de 1 5,1 s; de 10 5,1 s; de 100 5,6 s; conflicto lógico ~3,6–3,9 s |
| **I** reorden vs alta | `UPDATE` de orden confirmado entre el `BEGIN` y el control del alta, ×6 | (sin hipótesis) | **DEFECTO**: el alta continúa con la instantánea vieja y confirma: **2 campos activos con el mismo orden** (6 de 6). El reorden no toma el control |
| **K** sin fila de control | lote e individual sobre `...000c` | no inserta nada | `FIELD_CONTROL_MISSING`, 0 filas, la fila no se crea sola |
| **J** limpieza | `DROP` de las dos tablas | sin residuos | `residuos_zz = []` |

Notas de honestidad sobre la prueba:

- Dos corridas intermedias (B y C la primera vez; E la primera vez; H parcialmente) dieron resultados **no válidos por errores de la propia prueba** (se reutilizaron números de orden o nombres de rondas anteriores, que el script trata como conflicto legítimo; y un fragmento SQL mal extraído). Se corrigieron y se repitieron; solo se
  informan los resultados de las corridas válidas.
- En el caso F la tabla de control permite que dos transacciones lleguen a tener el `UPDATE` concedido a la vez: la protección en ese caso es el aborto en el `COMMIT`, no el bloqueo inmediato. Por eso el doble de pruebas modela las dos rutas (aborto al tomar el control y aborto en el `COMMIT`).
- Sin reintentos automáticos en ningún caso: se midió el comportamiento crudo.

## 3b. Ronda 3 (2026-11-10): el reorden toma la fila de control — **VALIDADA**

SQL exacto del servicio capturado sin red (`reorder_catalog_fields`). Las tablas temporales (campos y control) se crearon de nuevo y se eliminaron al final. Antes de cada iteración se restablecía el catálogo sintético; los casos A y B usan un catálogo **con huecos**
(A1, B2, C3, D6) para que el orden 4 esté libre para el alta y el reorden (permutación 1..4) lo ocupe.

| Caso | Esperado | Resultado |
|---|---|---|
| **A** reorden vs alta individual ×20 | 0 órdenes duplicados | **0**; 11 «reorden aborta + alta OK», 9 «reorden OK + alta aborta» |
| **B** reorden vs batch ×20 | 0 órdenes duplicados | **0**; 16 «reorden aborta + alta OK», 4 «reorden OK + alta aborta» |
| **C** reorden vs reorden (estados finales distintos) ×20 | un estado íntegro | **0 mezclas**: 12 veces `FLIP` completo, 8 veces `REV` completo; el otro abortó |
| **D1** snapshot: reorden empieza, alta confirma, reorden toma el control ×10 | no continúa con la instantánea vieja | **El reorden aborta (10/10)** |
| **D2** snapshot: alta empieza, reorden confirma, alta toma el control ×10 (el defecto de la ronda 2) | no continúa | **La alta aborta (10/10)** |
| **E** el reorden tiene el control y entra un alta ×6 | la alta no atraviesa el control | **La alta aborta (6/6)** |
| **F** rollback (tras el control / durante el `UPDATE` / antes del `COMMIT`) | `version` y órdenes intactos, control libre | **versión 0→0 y órdenes iguales en las tres**; el siguiente reorden funcionó (versión 1) |
| **G** script con `moved = 0` | registrar | Confirma sin cambios y **sí incrementa** la versión de control (81→82); el servicio no lo envía (no-op en memoria) |
| **H** reorden en A vs alta en B ×10 | medir | **GLOBAL TABLE LOCK CONFIRMED**: 10/10 con un aborto; mediana ~5,6 s |
| **I** `expected` desactualizado | 409 de orden, nada escrito | `RAISE FIELD_ORDER_CONFLICT`; versión y órdenes intactos |
| **P** rendimiento (5 repeticiones) | medir | reorden normal ~6,0 s (5,3–9,1); con conflicto ~5,7 s (5,4–10,4) |
| **J** limpieza | sin residuos | `residuos_zz = []` |

## 3c. Ronda 4 (2026-11-11): `PUT` de un campo con cambio de orden — **VALIDADA**

SQL exacto capturado sin red (`update_catalog_field`, con y sin cambio de orden). Catálogo sintético con huecos (A1, B2, C3, D6) para los casos B–D: el orden 4 está libre para el `PUT` y para la otra operación.

| Caso | Esperado | Resultado |
|---|---|---|
| **A** `PUT` vs `PUT` (mismo orden destino) ×20 | 0 duplicados | **0**: 20/20 con exactamente un campo en el orden disputado (11 / 9) |
| **B** `PUT` vs reorden ×20 | 0 duplicados | **0** (15 / 5) |
| **C** `PUT` vs batch ×20 | 0 duplicados | **0** (14 / 6) |
| **D** `PUT` vs alta individual ×20 | 0 duplicados | **0** (16 / 4) |
| **E1** snapshot: el `PUT` empieza, un alta confirma ×10 | el `PUT` aborta | **10/10** |
| **E2** snapshot: la alta empieza, un `PUT` confirma ×10 | la alta aborta | **10/10** |
| **F** rollback (tras el control / durante el `UPDATE` / antes del `COMMIT`) | todo intacto | versión 0→0, órdenes y etiqueta iguales en las tres; el siguiente `PUT` funcionó |
| **G** mismo orden | evita la transacción | validado **localmente** (no requiere BigQuery real) |
| **H** rendimiento | medir | sin cambio de orden ~1,9 s; con cambio ~6,3 s; orden ocupado ~3,7 s |
| **J** limpieza | sin residuos | `residuos_zz = []` |

## 4. Criterios de aceptación — resultado

| Criterio | Resultado |
|---|---|
| Batch/Batch, Batch/Individual, Individual/Individual: cero duplicados | **PASS** (60 pares) |
| Snapshot antiguo seguro | **PASS** (10 de 10) |
| Rollback correcto (incluida la `version`) | **PASS** |
| Fila de control consistente / ausente no inserta | **PASS** |
| No quedan bloqueos colgados | **PASS** (el siguiente alta siempre funcionó) |
| Impacto global entre catálogos entendido | **LIMITATION CONFIRMED** (serialización por tabla; 409 espurios posibles) |
| Rendimiento aceptable para administración | ~5 s por alta; el Paso E debe usar el batch |
| Auditoría de conflictos nunca como éxito | **PASS** en pruebas locales (REJECTED con `FIELD_STRUCTURE_CONFLICT`); no aplica a DEV |
| Reorden vs alta / batch / reorden | **PASS** (ronda 3) tras hacer que el reorden tome la fila de control |
| `PUT` con cambio de orden vs alta / batch / reorden / `PUT` | **PASS** (ronda 4) |

## 5. Cómo repetir la prueba

1. Capturar el SQL exacto (sin red) con `fields_world.install(...)` y `create_catalog_fields_batch` / `create_catalog_field`, leyendo `client.scripts[0]` y los parámetros de `client.calls[0][2]`.
2. Crear las dos tablas temporales y sembrar una fila de control por catálogo sintético.
3. Sustituir las referencias de producción por las temporales y verificar por código que no queda ninguna referencia a `catalog_manager.`.
4. Ejecutar los casos A–K con un `bigquery.Client` por hilo, `threading.Barrier`, `create_session=True` para los casos que entrelazan sentencias y **sin reintentos**.
5. Eliminar las tablas y verificar con `SELECT table_name FROM catalog_manager_dev.INFORMATION_SCHEMA.TABLES WHERE table_name LIKE 'zz_%'` (vacío).
6. Cuidado con los números de orden y los nombres: reutilizarlos entre casos produce conflictos legítimos que parecen fallos del mecanismo.

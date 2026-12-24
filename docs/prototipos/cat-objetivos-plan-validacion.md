# CAT-OBJETIVOS — Plan de validación focalizada de F30 y F32

Estado: **V0 ejecutado el 23-12-2026 (resultado abajo); V1, V2 y V3.1–V3.3 ejecutados el mismo día; V3.5 aprobado por el Owner. V3.2–V3.4 (accesibilidad) retirados como requisito.** Cada bloque necesita autorización. Candidato: copia `reg-obj-ui` (base `73c6e91`); la huella vigente está en la bitácora de la tarea.

## Alcance y reglas

- Local, con datos sintéticos y red bloqueada. Sin BigQuery, DEV, migraciones, activaciones, commits ni despliegues.
- Publicar y anular siguen bloqueados: se valida el bloqueo, no la publicación.
- Se detiene ante el primer fallo de seguridad (V0.6, V1.3, V2.4) y ante cualquier intento de salida a la red.
- No cierra F30, F32 ni S12: la lectura real de llaves y la prueba con sesión real quedan fuera.

## Hallazgos vistos al preparar el plan (corregidos en local el 23-12)

| # | Hallazgo | Corrección |
| --- | --- | --- |
| H1 | La configuración pedía las personas a `/users/organizations/{org}/roles`, solo `SUPER_ADMIN` | Ruta `GET /objective-plans/people`, para quien configura: identificador y nombre |
| H2 | Se anotó que faltaban quienes solo tienen acceso por catálogo | **No era cierto**: tienen vínculo de organización y la consulta los incluye |
| H3 | La cuadrícula mostraba identificadores | Nombres para quien configura y para uno mismo; el resto ve «otra persona» |

V1.2 comprueba H1 contra las rutas reales.

## Bloques

| Bloque | Qué acredita | Necesita escribir código de prueba |
| --- | --- | --- |
| V0 Estático y regresión | No se rompió lo existente | No |
| V1 Contrato interfaz ↔ API | El adaptador real habla con las rutas reales | Sí |
| V2 Comportamiento en navegador | F30 y F32 funcionan al usarse | Sí (ampliar el arnés) |
| V3 CA-13 | Accesibilidad y diseño | No |

Orden: V0 → V1 → V2 → V3. Un cambio de código repite V0 y los casos afectados.

### V0 — Estático y regresión (pasos de CI, sin `docker build`)

| Caso | Acción | Aprueba si |
| --- | --- | --- |
| V0.1 | Backend: `python -m unittest discover -s tests` en la copia y en la base `73c6e91` | Ninguna falla nueva, comparando por nombre de prueba |
| V0.2 | `npm test` en la copia y en la base | Igual criterio |
| V0.3 | `npm run lint`, `npx tsc --noEmit` | Sin errores nuevos |
| V0.4 | `npm run build` sin la variable | Compila; `tsc` posterior ya sin el aviso de `LayoutProps` |
| V0.5 | `npm run build` con `NEXT_PUBLIC_OBJECTIVE_PLANS_UI=1` | Compila |
| V0.6 | `python scripts/ci_secret_scan.py`, `python scripts/check_workflows.py`; búsqueda de `objectivePlanDouble` en `.next` | Limpio; el doble no está en el paquete |

La base se prueba en una copia desechable propia; no se usa la de otra sesión. El build se hace con valores ficticios, sin leer archivos de entorno reales.

**Resultado de V0 (23-12-2026), base `73c6e91` y copia en carpetas desechables, red bloqueada**

| Caso | Resultado |
| --- | --- |
| V0.1 | Sin fallas nuevas por nombre: 4573 pruebas en la base y 4683 en la copia; en ambas fallan las mismas 2 pruebas (todas sus aserciones son 503 en vez de 401, sin proveedor de identidad alcanzable). Las rutas de planes solo suman casos a una de ellas; su 401 se comprobó en la corrida focalizada con red |
| V0.2 | 1243/1243 en la base; 1256/1256 en la copia tras corregir 2 fallas propias |
| V0.3 | Lint y `tsc` sin errores (`tsc` después del build) |
| V0.4, V0.5 | Build correcto con la función apagada y encendida, con un sustituto local de Google Fonts |
| V0.6 | Sin secretos ni incumplimientos en los flujos; el doble no está en el paquete |

Correcciones: la prueba de controles de «Nuevo catálogo» admite el selector aprobado en D06; el botón «Revisar versión actual» se movió fuera del `Alert` (falso positivo de la regla de iconos). Para encender la función en un despliegue, `frontend/Dockerfile` todavía no declara `NEXT_PUBLIC_OBJECTIVE_PLANS_UI`.

### V1 — Contrato interfaz ↔ API (cliente de pruebas de FastAPI, repositorio y llaves ficticios)

| Caso | Recorrido | Aprueba si |
| --- | --- | --- |
| V1.1 | Cada método de `objectivePlansApi`: ruta, verbo, cuerpo y cabeceras | Coinciden con la ruta; ningún 404, 405 ni 422 |
| V1.2 | Formas de respuesta de planes, `/catalogs`, `/catalogs/{id}/schema` y personas, como ADMIN de organización | El adaptador obtiene todos los campos que usa |
| V1.3 | Matriz por rol: SUPER_ADMIN, ADMIN, EDITOR, VIEWER, otra organización | 403 donde la interfaz oculta; nunca un 200 que la interfaz no ofrezca |
| V1.4 | Errores: 404 apagado, 409 de borrador, 428 sin clave, `PLAN_PUBLICATION_BLOCKED` | El mensaje llega a la pantalla |
| V1.5 | Sin proveedor de llaves | Falla cerrada con `PLAN_DIMENSIONS_UNAVAILABLE` |

**Resultado de V1 (23-12-2026), dobles y sin red**

| Caso | Resultado |
| --- | --- |
| V1.1 | Las 19 peticiones del adaptador coinciden con una ruta (sin 405, 422 ni ruta inexistente). `members` no tiene ruta y falla cerrada |
| V1.2 | Las respuestas traen los campos que usa la interfaz (planes, catálogos, personas, captura, historial) |
| V1.3 | 8 actores: lo ofrecido no responde 403 y lo no ofrecido no se concede. Las rutas de catálogos quedan en la matriz de `test_route_auth`. Con la publicación apagada, publicar y anular responden 409 antes de mirar permisos: esa parte no la cubre esta matriz |
| V1.4 | 404 apagado, 409 de borrador, 428 sin clave y publicación bloqueada llegan con código y mensaje |
| V1.5 | Sin proveedor de llaves, guardar y revisar responden `PLAN_DIMENSIONS_UNAVAILABLE` |

Pruebas: `frontend/tests/objectivePlanContract.test.mjs` y `backend/tests/test_objective_plan_contract.py`, unidas por `backend/tests/fixtures/objective_plan_ui_requests.json` (regenerar con `UPDATE_CONTRACT=1`).

Observaciones, sin corregir:
- El 403 de la autorización central llega como texto y el adaptador lo sustituye por «No se pudo completar la operación».
- Una persona EDITOR o VIEWER sin catálogo asignado recibe 403 aunque tenga un permiso de plan, y la lista de personas de la configuración la ofrece igualmente.

### V2 — Comportamiento (Chrome sin interfaz, arnés sintético)

| Caso | Requisito | Recorrido | Aprueba si |
| --- | --- | --- | --- |
| V2.1 | F30 | Alta vacía, luego completa con dos dimensiones, periodos generados y un cuadre | Lista de problemas; después se envía la configuración esperada |
| V2.2 | F30 | Editar y guardar versión; versión vieja | `version + 1`; 409 sin sobrescribir |
| V2.3 | F30 | Aprobadores y permisos | No puede añadirse a sí mismo (S12) |
| V2.4 | RF-17 | Quien capturó, aprobador, publicador, sin permisos | Acciones ocultas o deshabilitadas según `blockActions` |
| V2.5 | F32 | Capturar, retirar, inválido, guardar | Totales e «incompleto» correctos; solo viajan las celdas cambiadas |
| V2.6 | F32 | 409 con dos sesiones | Se conserva la edición y se marca el conflicto |
| V2.7 | F32 | Periodo cerrado con y sin `corregir_cerrado` | Editable solo con el permiso; motivo de corrección enviado |
| V2.8 | F32 | Salir con cambios: periodo, bloque, «Revisar», enlace | Confirmación |
| V2.9 | F32 | Historial y reapertura | Historial solo ADMIN/SUPER_ADMIN |
| V2.10 | Alta de catálogo | Selector con y sin la variable | Sin ella, Objetivos Simple idéntico |

V2.10 requiere montar `NewCatalogForm` en el arnés.

**Resultado de V2 (23-12-2026), Chrome sin interfaz, doble sintético y sin red: 27 de 28 recorridos; 31 de 31 tras la corrección**

| Caso | Resultado |
| --- | --- |
| V2.1–V2.7 | Cumplen. V2.2 simula el 409 de versión en el doble |
| V2.8 | Cumple tras la corrección: periodo, bloque, «Revisar», enlace y el cambio entre «Captura» y «Configuración» en ambos sentidos confirman |
| V2.9, V2.10 | Cumplen. Sin la variable, el HTML del alta de Objetivos es idéntico al de la base |

Comando: `node tests/harness/objective-plans/build.mjs <carpeta>` y `node tests/harness/objective-plans/run.mjs <carpeta> <perfil>` (casos en `cases.mjs`; `BASE_FORM` apunta al `NewCatalogForm.tsx` de la base).

Observaciones:
- El formulario de «Configuración» avisa al cambiar de vista, pero no ante un enlace, «Atrás» o recargar (fuera de lo autorizado).
- Tras la corrección se repitieron recorridos, pruebas de interfaz, lint y tipos; la compilación de V0 queda por repetir.
- En el alta, elegir el tipo Objetivos ya cuenta como cambio, así que «Plan de objetivos» pide confirmación aunque no se haya escrito nada.

### V3 — CA-13

**Cambio del 23-12-2026** (orden del Owner, transmitida por el chat coordinador): teclado (V3.2), contraste AA (V3.3) y lector de pantalla (V3.4) dejan de ser requisito de F30/F32 y de CA-13. Se mantienen el diseño adaptable y el tema claro/oscuro (V3.1) y la revisión visual (V3.5). Lo ya implementado y sus resultados se conservan.

| Caso | Acción | Aprueba si | Quién |
| --- | --- | --- | --- |
| V3.1 | Capturas 1440/1280/1024/768/375, claro y oscuro, con el selector y los diálogos | Sin recortes ni desplazamiento horizontal de página | Code |
| V3.2 | Recorrido solo con teclado | Todo alcanzable, foco visible, diálogos retienen y devuelven el foco | Code |
| V3.3 | Contraste de texto y estados | AA | Code |
| V3.4 | Lector de pantalla en configuración y cuadrícula | Nombres, estados y errores anunciados | Owner u otra persona |
| V3.5 | Revisión visual frente al prototipo D06 | Visto bueno, incluida la desviación de V6 en historial | Owner |

**Resultado de V3 (23-12-2026), Chrome sin interfaz, doble sintético y sin red**

| Caso | Resultado |
| --- | --- |
| V3.1 | 90 capturas (9 pantallas, cinco anchos, claro y oscuro): sin desplazamiento horizontal ni recortes de página, medido y revisado por muestra |
| V3.2 | Todo control alcanzable con teclado y con indicador de foco; los cuatro diálogos retienen el foco, cierran con Escape y lo devuelven |
| V3.3 | 1516 textos medidos en 1280 y 375, claro y oscuro: ninguno bajo AA. No mide controles deshabilitados ni contraste de bordes o anillos de foco |
| V3.4 | Retirado: no se hizo ni se hará |
| V3.5 | Visto bueno visual del Owner el 23-12-2026, sobre las capturas entregadas |

Comando: `node tests/harness/objective-plans/v3.mjs <carpeta compilada> <perfil> <capturas>`. Las capturas no incluyen el marco de la aplicación.

Observación corregida el mismo día: un indicador sin nombre aparecía con su clave interna (`ind1`); ahora dice «Indicador 1».

**V0 repetido sobre `main` `abf8af2` (23-12-2026)**, en copia desechable con `73c6e91` y los cambios locales aplicados sin conflictos:

| Comprobación | Resultado |
| --- | --- |
| Interfaz: pruebas, lint | 1301/1301; lint correcto |
| Compilación con la pantalla activada y desactivada, y tipos | Correctas; el doble no entra en el paquete |
| Backend | 4723 pruebas; 221 aserciones fallidas, todas en `test_route_auth` (503 en lugar de 401 con la red bloqueada). `main` solo: 183 en las mismas dos pruebas; las 38 de diferencia son de las rutas de planes |
| Secretos y workflows | Sin hallazgos |

Límite: se usaron las dependencias ya instaladas, no una instalación nueva; `main` actualizó algunas versiones transitivas (npm y Python) que no quedan probadas aquí.

**Acceso a los planes (23-12-2026, autorizado por el Owner).** Pestaña «Planes» en la página de la organización, con la lista y «Abrir»; solo con la función activada y al menos un plan visible (un fallo de la consulta oculta la pestaña). Sobre `main` `c23426a`: interfaz 1304/1304, compilación con la pantalla activada y desactivada y tipos correctos; recorridos 31/31. Capturas en 1280 claro y 375 oscuro sin desbordes, con los componentes reales y datos inventados; la página completa con servidor y sesión no se probó.

## Fuera de alcance

Llaves reales y CAT-LOOKUP, sesión real de Google, el marco completo de la aplicación con datos, concurrencia real, publicación y anulación. Van con las ventanas DEV y su propia autorización.

## Evidencia a entregar

Por caso: resultado, comando y salida resumida o captura; fallas con identidad y causa; huella de la copia antes y después.

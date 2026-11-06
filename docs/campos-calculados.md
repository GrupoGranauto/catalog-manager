# Campos calculados en catálogos

Registro del 2026-10-30: solo LOCAL + BigQuery DEV, sin commit ni push, sin cambios en Railway/Coolify ni en PROD.

Posteriormente, este documento y el código aparecen en la referencia local `origin/main`, y las banderas
`CALCULATED_FIELDS_ENABLED` y `NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED` se observaron activas en producción durante la
revisión de seguridad. La fecha de activación no está registrada aquí.

Última validación documentada: 2026-10-30 (Fase 5, QA integral).

## 1. Qué es

Un catálogo puede tener campos **calculados**: su valor no se captura ni se guarda; se calcula en BigQuery al consultar,
a partir de otros campos *normales* del mismo catálogo. Cambiar la fecha de nacimiento de un registro cambia su edad
sin ningún `UPDATE` de la columna calculada.

## 2. Arquitectura

```
tabla física  <tabla>            -> única fuente de escritura (INSERT/UPDATE/DELETE)
vista lógica  <tabla>__calc      -> SELECT explícito: campos normales + calculados + columnas internas
```

- La vista vive en el mismo dataset que la tabla, con etiquetas `managed_by=catalog-manager`, `catalogo_id`,
  `resource_type=calculated-view` y `calc_signature` (SHA-256[:40] del SELECT generado; BigQuery compacta `view_query`,
  por eso la deriva se detecta con la firma y no comparando texto).
- Un catálogo **sin** calculados sigue leyendo la tabla física (comportamiento histórico).
- Un catálogo **con** calculados lee siempre de la vista; si la vista no existe o no coincide con la metadata
  responde **409** (nunca sirve datos con una fórmula vieja).
- Un objeto ajeno con el nombre `<tabla>__calc` (sin etiquetas de Catalog Manager) **nunca** se sobrescribe ni se borra
  (`view_name_taken` / `view_blocked`).
- Las columnas físicas que ya no tienen campo activo (campos desactivados, columnas añadidas fuera de la app) no se
  exponen y no cambian la firma.
- **Sincronización automática.** La vista se regenera sola al crear, editar o eliminar un campo calculado y también al
  cambiar el orden o desactivar un campo **normal** de un catálogo con calculados (el SELECT depende del orden y de los
  campos activos). El sincronizador compara la firma: si no cambia nada, no ejecuta DDL. Si la metadata se guardó pero la
  regeneración falla, la metadata **no** se revierte: la vista queda pendiente y las lecturas responden 409 hasta que un
  administrador pulse «Actualizar tabla». Desactivar un campo no borra su columna física, y un campo normal usado por una
  fórmula sigue sin poder eliminarse (409).

## 3. Modelo de fórmula (v1, JSON estructurado, sin parser)

```json
{"v":1,"op":"AGE|DATE_DIFF|CONCAT|ADD|SUBTRACT|MULTIPLY|DIVIDE",
 "args":[{"field":"<campo_id>"},{"sep":" "},{"number":"1.16"}],
 "timezone":"America/Hermosillo","null_as_empty":false}
```

| Operación | Entradas | Resultado |
|---|---|---|
| `AGE` | fecha de nacimiento (DATE/DATETIME/TIMESTAMP) + referencia opcional (por defecto hoy) | INT64, años cumplidos exactos (no `DATE_DIFF(YEAR)`) |
| `DATE_DIFF` | fecha inicial + final opcional (por defecto hoy) | INT64, días = final − inicial (negativo si la inicial es posterior) |
| `CONCAT` | 2–5 partes: campos y separadores de una lista cerrada (`" "`, `"-"`, `"/"`, `", "`, `""`) | STRING; NULL si alguna parte es NULL, salvo `null_as_empty` |
| `ADD`/`SUBTRACT`/`MULTIPLY` | 2 operandos (≥1 campo; el otro puede ser literal) | INT64 si todo es estrictamente INT64; si no, NUMERIC |
| `DIVIDE` | 2 operandos (divisor literal 0 rechazado al definir) | NUMERIC; divisor 0 desde un campo → NULL |

**AGE y el 29 de febrero.** La edad se calcula con `DATE_DIFF(YEAR)` menos 1 si `DATE_ADD(nacimiento, INTERVAL n YEAR)`
supera la referencia. En un año no bisiesto BigQuery ajusta el 29 de febrero al 28 de febrero, así que para una persona
nacida un 29 de febrero el aniversario cuenta como **cumplido el 28 de febrero** (27 feb → un año menos; 28 feb → cumplido).
En año bisiesto cumple el 29. Es la convención vigente; no se cambió el algoritmo (hay una prueba que la fija con fechas
fijas, comprobada en BigQuery).

Reglas: tamaño máximo 2 KB; máx. 20 calculados por catálogo; NULL se propaga; la aritmética usa `SAFE_*` (desborde o
división por cero → NULL sin romper la vista); zona horaria por defecto `America/Hermosillo` (lista cerrada, no libre);
el tipo del campo lo determina la operación (si se envía otro, 400). Las dependencias deben ser campos **normales,
activos y de tipo compatible**: no `IMAGEN`, no `BOOL`, no otro calculado (sin encadenar) y no uno mismo.

## 4. Metadatos y auditoría

- `catalogos_campos.calculo JSON NULL` (registro del 2026-10-30: solo en DEV; verificación read-only del 2026-11-06: la columna `calculo` existe en producción con tipo `JSON`; migración: `scripts/migrate_calculated_fields_schema.py`).
  Se lee con `TO_JSON_STRING(calculo)` y se escribe con `PARSE_JSON(@calculo)`.
- La auditoría de campos calculados guarda **solo** `{calculated, operation, dependencies}`; los rechazos guardan
  `{calculated, reason}`. Nunca la fórmula completa, SQL ni datos.

## 5. Banderas

| Bandera | Dónde | Valor por defecto | Efecto apagada |
|---|---|---|---|
| `CALCULATED_FIELDS_ENABLED` | backend | `false` | Catálogos sin calculados: comportamiento histórico. Catálogo que **ya tiene** calculados: **409** en todas sus rutas (lectura, esquema, escritura y administración de campos); nunca se trata como normal ni se convierten en normales. Crear un campo con `calculo`: 400. **Apagarla no es un rollback transparente** (ver «Retirar la funcionalidad»). |
| `NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED` | frontend (se incrusta en el build) | apagada | No se ofrece crear/editar fórmulas; los calculados existentes siguen viéndose como solo lectura. |

## 6. Permisos

Sin permisos nuevos. Crear/editar/eliminar campos (calculados o no) es `MANAGE_FIELDS` (ADMIN y SUPER_ADMIN; EDITOR y
VIEWER reciben 403). VIEWER y EDITOR ven el campo como calculado (`calculado=true`) pero **no** la fórmula; ADMIN y
SUPER_ADMIN ven ambos.

## 7. Registros, importación y exportación

- Alta/edición de registros: un valor para un campo calculado → 400.
- La plantilla de importación **excluye** los calculados y la hoja «Guía» lo explica.
- Importar un archivo con una columna calculada (por nombre o etiqueta) o usar un calculado como clave de duplicados → 400.
- Exportar CSV/XLSX incluye el valor calculado, nunca la fórmula ni SQL. El archivo exportado es de consulta, no de reimportación.

## 8. Errores y mensajes

| Situación | HTTP | Mensaje al usuario |
|---|---|---|
| Tipo incompatible / dependencia inexistente, inactiva o calculada | 400 | indica el campo y el motivo, sin SQL |
| Eliminar o cambiar el tipo de una dependencia | 409 | «lo usan los campos calculados X, Y. Elimine primero esos campos calculados.» |
| Vista inexistente o desactualizada | 409 | pantalla «Los campos calculados no están al día» con el botón **Actualizar tabla** |
| Bandera apagada con calculados | 409 | «Este catálogo contiene campos calculados, pero la funcionalidad está deshabilitada. Vuelva a habilitar CALCULATED_FIELDS_ENABLED para acceder al catálogo o administrar y eliminar sus campos calculados.» Con la bandera apagada esos campos no se pueden administrar ni eliminar. |
| Importación con calculado | 400 | pide usar la plantilla (sin columnas calculadas) |
| Divisor literal 0, campo origen vacío (editor) | validación en cliente | «El divisor no puede ser cero.», «Campo origen: elige un campo.» |

## 9. Pruebas en DEV

```powershell
cd backend ; .\.venv\Scripts\python.exe -m unittest discover -s tests
cd frontend ; npm test ; npx tsc --noEmit ; npm run lint ; npm run build
```

QA integral (2026-10-30): 68 comprobaciones en BigQuery DEV (bordes de AGE, DATE_DIFF, CONCAT y aritmética; rechazos e
inyección; permisos por rol y API; banderas; vista desactualizada y objeto ajeno; huérfanas; importación/exportación;
idempotencia; concurrencia; caché; auditoría; costo). Latencia vista/normal 1.09×–1.34×; bytes procesados 12 KB–275 KB;
todas las consultas con `maximum_bytes_billed` y etiquetas.
QA visual: 375/768/1024/1440 px sin desbordes; teclado, foco y etiquetas; indicador `fx` + texto «Calculado».

## 10. Promoción (procedimiento registrado el 2026-10-30; no ejecutar sin autorización explícita)

1. Revisar el diff acumulado.
2. Escaneo de secretos del árbol de trabajo.
3. Pruebas de backend completas.
4. Pruebas de frontend (`npm test`, `tsc`, lint, build).
5. Migrar el esquema de PROD (`catalogos_campos.calculo`). El script `scripts/migrate_calculated_fields_schema.py` admite
   producción **solo** con `--environment production --allow-production` (sin el flag se niega incluso el dry-run), con
   destino fijo `base-maestra-gn.catalog_manager.catalogos_campos` y un único ALTER aditivo
   (`ADD COLUMN IF NOT EXISTS calculo JSON`). Es dry-run por defecto; aplicar exige además `--apply`. Ejecutar primero el
   dry-run y solo después el apply, con autorización de promoción.
6. Verificar la migración.
7. Publicar el código.
8. Desplegar backend y frontend.
9. Healthchecks.
10. Smoke de solo lectura.
11. Activar la bandera del backend.
12. Activar la bandera del frontend.
13. Prueba controlada con un catálogo real.
14. Revisar logs.
15. Plan de Railway/hosting en 0/0/0 (sin cambios de plan).
16. Criterios de rollback: ver la sección siguiente. Apagar la bandera por sí sola **no** revierte la funcionalidad.

## 11. Retirar la funcionalidad (rollback)

Apagar `CALCULATED_FIELDS_ENABLED` **no es un rollback transparente** para los catálogos que ya tienen campos calculados:

- Catálogo **sin** calculados: sigue funcionando exactamente como antes.
- Catálogo **con** calculados: queda bloqueado con **409** en todas sus rutas, y con la bandera apagada sus campos
  calculados no se pueden administrar ni eliminar. No se convierten en campos normales y no hay pérdida de datos.

Para retirar los calculados de un catálogo:

1. Mantener o reactivar temporalmente la funcionalidad (backend y, si hace falta, frontend).
2. Eliminar (o migrar a campos normales nuevos) los campos calculados de cada catálogo.
3. Verificar que ningún catálogo tenga calculados activos (`calculo` no nulo en `catalogos_campos` con `activo = TRUE`).
4. Entonces apagar la bandera.

Borrar una vista `__calc` es seguro (no guarda datos; «Actualizar tabla» la regenera mientras la bandera esté encendida).
La columna `catalogos_campos.calculo` puede quedar en el esquema.

> Nota: la migración Railway → Coolify es una tarea aparte y no forma parte de esta funcionalidad.

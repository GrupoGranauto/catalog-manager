# Campos calculados en catálogos

Estado: **solo LOCAL + BigQuery DEV. Sin commit, sin push, sin cambios en Railway/Coolify ni en PROD.**
Última validación: 2026-10-30 (Fase 5, QA integral).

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

Reglas: tamaño máximo 2 KB; máx. 20 calculados por catálogo; NULL se propaga; la aritmética usa `SAFE_*` (desborde o
división por cero → NULL sin romper la vista); zona horaria por defecto `America/Hermosillo` (lista cerrada, no libre);
el tipo del campo lo determina la operación (si se envía otro, 400). Las dependencias deben ser campos **normales,
activos y de tipo compatible**: no `IMAGEN`, no `BOOL`, no otro calculado (sin encadenar) y no uno mismo.

## 4. Metadatos y auditoría

- `catalogos_campos.calculo JSON NULL` (hoy solo en DEV; migración: `scripts/migrate_calculated_fields_schema.py`).
  Se lee con `TO_JSON_STRING(calculo)` y se escribe con `PARSE_JSON(@calculo)`.
- La auditoría de campos calculados guarda **solo** `{calculated, operation, dependencies}`; los rechazos guardan
  `{calculated, reason}`. Nunca la fórmula completa, SQL ni datos.

## 5. Banderas

| Bandera | Dónde | Valor por defecto | Efecto apagada |
|---|---|---|---|
| `CALCULATED_FIELDS_ENABLED` | backend | `false` | Catálogos normales: comportamiento histórico. Catálogo con calculados: **409** seguro (nunca se trata como normal). Crear un campo con `calculo`: 400. |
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
| Bandera apagada con calculados | 409 | pide habilitar la función o eliminar los calculados |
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

## 10. Promoción futura (NO ejecutar sin autorización explícita)

1. Revisar el diff acumulado.
2. Escaneo de secretos del árbol de trabajo.
3. Pruebas de backend completas.
4. Pruebas de frontend (`npm test`, `tsc`, lint, build).
5. Migrar el esquema de PROD (`catalogos_campos.calculo`).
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
16. Criterios de rollback: apagar las banderas (los calculados pasan a 409 seguro, sin pérdida de datos), borrar la vista
    `__calc` es seguro porque no guarda datos; la columna `calculo` puede quedar.

> Nota: la migración Railway → Coolify es una tarea aparte y no forma parte de esta funcionalidad.

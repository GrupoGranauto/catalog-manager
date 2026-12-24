# CAT-OBJETIVOS · Expediente DEV sin CAT-LOOKUP: controles comunes (23-12-2026, tercera versión)

Estado: **PROPUESTA NO APROBADA**. Nada se ha ejecutado, creado ni consultado. Los consumos son **simulados con un cliente ficticio**.

Cada ventana tiene expediente, presupuesto y autorización propios:

| Ventana | Expediente | Dictamen |
| --- | --- | --- |
| 1: altas, publicación y revocación | [ventana 1](cat-objetivos-expediente-dev-ventana-1.md) | Preparación **GO** · ejecución **NO-GO** |
| 2: anulación, integridad y accesos | [ventana 2](cat-objetivos-expediente-dev-ventana-2.md) | Preparación **GO** · ejecución **NO-GO** |

Publicar y anular siguen **bloqueados** en todos los ambientes. CAT-LOOKUP apagado, F09 aparte, D06 pendiente de aprobación visual.

## 1. Candidato

| Qué | Valor |
| --- | --- |
| Base | `73c6e91`, worktree `reg-obj`, sin commit (atrasada respecto de `main`) |
| Huella SHA-256 | `e35582c75f0ac65556e1d167f19505423374a90c0abcf2eae06b2560309cceac` sobre 25 rutas (todo salvo los tres expedientes) |
| Método | `python scripts/dev_objective_plans_manifest.py` |
| Huella anterior, verificada antes de modificar | `8993525df71851883e4d372401fcda9306596b2f205a0507fdef4e57b14f0249` |
| Manifiesto y parche | `.claude/entregables/cat_objetivos_1223/` |

Pruebas: 48 autopruebas del arnés (`backend/tests/test_objective_plans_dev.py`). Las 165 funcionales son de la ronda anterior a estos cambios del arnés y no se repitieron: la aplicación no cambió.

## 2. Identidad, allowlist y guardas

- Solo `bdccenter@grupogranauto.mx`. Sin claves ni cambios de IAM: la cuenta tiene permisos amplios, así que el aislamiento lo dan las guardas.
- Datasets `base-maestra-gn.int_objetivos_dev` y `catalog_manager_dev` (`objective_plan_*`, `usuarios`, `usuario_organizacion`, `organizaciones`, `auditoria`).
- En tablas compartidas solo filas sintéticas (prefijo `0b1ec710-`). La auditoría solo admite altas de actores sintéticos.
- Sin `DROP`, `ALTER`, `TRUNCATE`, `MERGE` ni permisos. Se borra por API y solo lo creado por la ventana.

## 3. Bytes, concurrencia y atomicidad

- Consulta suelta: `maximum_bytes_billed` 64 MiB (20 MiB en limpieza).
- **Transacciones bloqueadas** hasta que la sonda de la propia ventana confirme que `statement_byte_budget` se aplica (dos scripts con 1 MiB que BigQuery debe rechazar). La documentación oficial no lo acredita para transacciones. Si no se rechazan, solo corre la limpieza.
- Cada prueba concurrente junta las dos escrituras y compara las horas del servidor. **OK** exige resultado correcto y solape; **FALLO**, resultado incorrecto o confirmación posterior a la revocación; **INCONCLUSA**, sin solape demostrado.
- La atomicidad **no está acreditada**. Ni una ventana con todo OK desbloquea publicar o anular sin decisión aparte.

## 4. Limpieza y recuperación

- Cada paso se anota en el libro **antes** de enviarse y después con su resultado. Los contadores no se reinician.
- Un paso `hecho` no se repite. Uno cortado o ambiguo se reconcilia leyendo el estado real (recuento de filas o existencia del objeto) antes de volver a borrar. Dentro de la ventana hay una sola pasada de reconciliación.
- Solo se borra un objeto cuya hora de creación cae dentro de la ventana; un dataset, además, con la misma hora que se anotó al crearlo. Si no, queda `ajeno`. El margen de reloj es de 30 s: un equipo desajustado dejaría objetos propios como `ajeno` (no borra de más).
- Lo que no cabe en la reserva queda `manual`, con la instrucción en `recuperacion_manual`. **Nada de eso se ejecuta solo.**
- Tras un corte: `--recover` con el mismo libro (antes, borrar su `.lock` con el proceso terminado). Recuperar también es operar DEV: **requiere autorización**.

## 5. Retención de auditoría (excepción pendiente de aprobación)

- Alcance: **solo** las filas que la ventana inserta, todas de actores u organizaciones `0b1ec710-…`.
- Aisladas y contadas: el libro guarda `auditoria_id`, actor, organización, acción y si se confirmó (`escrita`) o quedó `incierto`.
- Se conservan. El arnés rechaza cualquier `UPDATE` o `DELETE` sobre `auditoria`; no se toca auditoría legítima.
- Sin fecha de purga propuesta: cualquier borrado posterior sería otra decisión.

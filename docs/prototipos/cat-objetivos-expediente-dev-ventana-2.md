# CAT-OBJETIVOS · Ventana DEV 2: anulación, integridad y accesos

Estado: **PROPUESTA NO APROBADA**. Sin ejecutar. **No se solicita todavía.**
Controles, guardas, limpieza y auditoría: [expediente común](cat-objetivos-expediente-dev.md). Candidato: base `73c6e91`, huella `e35582c75f0ac65556e1d167f19505423374a90c0abcf2eae06b2560309cceac`.

## Dictamen
**Preparación local: GO. Ejecución: NO-GO.** Condicionada a (a) cierre satisfactorio de la ventana 1 y (b) autorización propia, posterior a ese cierre. El guion exige `--previous <libro-v1.json>` y no arranca si ese libro no acredita código 0 y limpieza completa. Ese control es una traba contra errores, no sustituye la autorización.

## Casos (11)
- Anular frente a revocación (concesión y baja).
- Misma clave dos veces; anular lo publicado; un borrador con dos claves; CA-08 bloques dependientes; anular frente a publicar un bloque dependiente.
- Acceso: otra organización, autoasignación, capturar no publica, historial sin rol.

## Presupuesto

| Bloque | Simulado sent. / MiB / meta | Techo |
| --- | --- | --- |
| P0 | 0 / 0 / 14 | 0 / 0 / 20 |
| M | 63 / 440 / 4 | 110 / 1,300 / 10 |
| R (anular) | 155 / 1,640 / 4 | 260 / 3,000 / 35 |
| I | 372 / 3,890 / 7 | 760 / 8,900 / 20 |
| A | 49 / 500 / 0 | 100 / 1,800 / 10 |
| G (limpieza reservada) | 17 / 170 / 24 | 60 / 600 / 40 |
| **Total** | **656 / 6,640 / 53** | **1,290 / 15,600 / 135** |

- Límite normal **1,032 / 12,480 / 95** (simulado sin limpieza: 639 / 6,470 / 29). Reserva **60 / 600 / 40**. El saldo de la ventana 1 **no** se transfiere.
- Sondeos: tope 8,000; simulados 952.
- Costo: simulado ≈ US$0.04; techo ≈ US$0.09. **Tope US$0.25. Máximo 2 h.**

## Orden
```
python scripts/dev_objective_plans_run.py --execute --environment development --window-authorized <hoy> --phase 2 --previous <libro-v1.json> --ledger <libro-v2.json>
```

## Qué autorizaría el Owner (después de la ventana 1)
Este presupuesto; las mismas operaciones de creación, migración, filas sintéticas y borrado; la retención de ≈44 filas de auditoría y la sonda de bytes. DEV liberada y comprobada de nuevo.

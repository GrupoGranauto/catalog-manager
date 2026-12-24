# CAT-OBJETIVOS · Ventana DEV 1: altas, publicación y revocación

Estado: **PROPUESTA NO APROBADA**. Sin ejecutar.
Controles, guardas, limpieza y auditoría: [expediente común](cat-objetivos-expediente-dev.md). Candidato: base `73c6e91`, huella `e35582c75f0ac65556e1d167f19505423374a90c0abcf2eae06b2560309cceac`.

## Dictamen
**Preparación local: GO. Ejecución: NO-GO** hasta que haya autorización, DEV esté liberada (V2 y USR-04) y la sonda de bytes pase dentro de la ventana.

## Casos (17)
- 3 pares de altas simultáneas con el mismo nombre.
- 7 formas de revocación, cada una antes y durante la publicación: aprobador (lista, baja, organización) y publicador (concesión, baja, organización, borrado transaccional).

## Presupuesto

| Bloque | Simulado sent. / MiB / meta | Techo |
| --- | --- | --- |
| P0 | 0 / 0 / 14 | 0 / 0 / 20 |
| M | 63 / 440 / 4 | 110 / 1,300 / 10 |
| N | 75 / 750 / 9 | 120 / 1,400 / 20 |
| R | 548 / 5,770 / 12 | 1,000 / 12,300 / 45 |
| G (limpieza reservada) | 17 / 170 / 24 | 60 / 600 / 40 |
| **Total** | **703 / 7,130 / 63** | **1,290 / 15,600 / 135** |

- Límite normal **1,032 / 12,480 / 95** (lo simulado sin limpieza: 686 / 6,960 / 39). Reserva **60 / 600 / 40**. Sin transferencias ni ampliaciones.
- P0 y una llamada de metadatos de M no salen de la simulación: se cuentan del guion.
- Sondeos: tope 8,000 (600 para la limpieza); simulados 1,050 sin esperas reales.
- Costo: simulado ≈ US$0.04; techo de MiB ≈ US$0.09. **Tope US$0.25. Máximo 2 h.**

## Orden
```
python scripts/dev_objective_plans_run.py --execute --environment development --window-authorized <hoy> --phase 1 --ledger <libro-v1.json>
```

## Cierre satisfactorio
Código de salida 0: todos los casos OK, ninguno inconcluso y limpieza sin pendientes. Cualquier otro resultado deja la ventana 2 cerrada.

## Qué autorizaría el Owner
1. Este presupuesto, para una sola ejecución.
2. Crear y borrar `int_objetivos_dev`, migrar, sembrar y borrar filas sintéticas en tablas compartidas de `catalog_manager_dev`.
3. La excepción de retención de auditoría sintética (≈46 filas).
4. La sonda de bytes (≈30 MiB si el límite no rigiera).

Antes: huella verificada, V2 y USR-04 liberaron DEV (comprobado a mano) y sesión de gcloud de `bdccenter`.

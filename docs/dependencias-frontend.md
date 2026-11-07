# Seguridad de dependencias del frontend

> **Revisión cerrada el 2026-11-06 (P-BLOCKED-01): remediada con riesgo residual documentado.**
>
> La remediación está en la rama local `docs/firebase-auth-safe-inspection` (commit `00027c0a46ccd426b153a8477c92c8c020a7ad6b`, `fix(frontend): remediate dependency vulnerabilities`). **No se ha desplegado**: producción en Coolify sigue en el SHA `cf97fc100eb4fedfa4a0723fe29e839289b0747a`, anterior a este cambio. Un push a `main` se trata como riesgo de despliegue de producción (véase [`coolify-produccion.md`](coolify-produccion.md) y [`github-protecciones.md`](github-protecciones.md)).

Alcance: `frontend/package.json` y `frontend/package-lock.json` (npm, `lockfileVersion` 3). Herramientas locales: Node v24.20.0 y npm 11.19.0. La auditoría usó `npm audit` (metadata de avisos del registro de npm); no se consultó GitHub ni Coolify.

## Línea base y resultado

Cifras del `npm audit` del 2026-11-06. npm cuenta paquetes vulnerables del árbol, no avisos individuales.

| Alcance | Antes de remediar | Después |
|---|---|---|
| Árbol completo | crítica 1 · alta 9 · moderada 8 · baja 0 · **total 18** | crítica 0 · alta 4 · moderada 8 · baja 0 · **total 12** |
| Solo producción | crítica 1 · alta 7 · moderada 0 · baja 0 · **total 8** | crítica 0 · alta 4 · moderada 0 · baja 0 · **total 4** |

La auditoría no queda en cero y no debe presentarse como limpia: lo que queda no tiene corrección segura (véanse los residuales).

Registro anterior: el 2026-10-21 el `npm audit --omit=dev` reportó 7 vulnerabilidades (1 crítica). Ese registro se conserva como historia en `docs/ci-cd.md` y `docs/estado-final-seguridad.md`.

## Remediación aplicada

Dependencias directas (versión exacta, como ya estaban):

| Paquete | Antes | Después |
|---|---|---|
| `next` | 16.3.4 | 16.4.5 |
| `eslint-config-next` | 16.3.4 | 16.4.5 |

Transitivas (resoluciones compatibles del lockfile):

| Paquete | Antes | Después |
|---|---|---|
| `sharp` | 0.35.4 | 0.35.5 (llegó con `next` 16.4.5) |
| `re2js` | 2.8.6 | 2.9.1 |
| `source-map-js` | 1.2.1 | 1.2.2 |
| `brace-expansion` | 5.0.9 | 5.0.12 |
| `brace-expansion` | 1.1.18 | 1.1.21 |
| `zod` | 4.5.4 | 4.6.7 |

El advisory crítico de `next` quedó eliminado. No hubo retroceso de `firebase` ni retroceso mayor de ningún framework, ni `overrides`, ni `resolutions`, ni `npm audit fix`, ni `npm audit fix --force`. Las dos correcciones que sugiere npm (`firebase@9.14.0` y `eslint-config-next@15.5.29`) son retrocesos mayores y se rechazaron.

Alcance del cambio: solo `frontend/package.json` y `frontend/package-lock.json`.

## Validación local

| Comprobación | Resultado |
|---|---|
| `npm ci` | PASS (no modificó los archivos de paquetes) |
| `npm test` | PASS, 487 de 487 |
| `npm run lint` | PASS |
| `tsc --noEmit` | PASS |
| `npm run build` | PASS |

Todo se ejecutó en el equipo de desarrollo (Windows). La validación del nuevo conjunto de dependencias en Coolify es **NOT VERIFIED**: ocurrirá, si procede, en un despliegue futuro controlado. No debe afirmarse que el build de Coolify pasará.

## Residual 1: Firebase / gRPC (producción, riesgo alto)

- Ruta: `firebase` 12.19.0 → `@firebase/firestore` 4.17.2 (y `@firebase/firestore-compat` 0.4.14) → `@grpc/grpc-js` 1.9.16.
- Severidad: **alta** (GHSA-m9gg-hp2v-232j y un aviso bajo). Está en el árbol de dependencias de producción según npm.
- Corrección segura: **ninguna identificada**. La última versión de `firebase` observada, 13.2.0, sigue dependiendo de una versión de `@grpc/grpc-js` dentro del rango vulnerable, y la sugerencia de npm es un retroceso mayor.
- Alcanzabilidad: el código del frontend importa Firebase únicamente mediante `firebase/app` y `firebase/auth`; no hay importaciones de Firestore ni de gRPC. Exposición práctica: **baja**.
- No existe actualmente una ruta de uso de Firestore/gRPC en el código de la aplicación; el paquete permanece, sin embargo, dentro del árbol de dependencias de producción de Firebase. Esto no equivale a riesgo nulo.
- No se fuerza una versión de `@grpc/grpc-js` ni se cambia de librería: no se ha demostrado una corrección compatible con Firebase.
- Clasificación: **RESIDUAL DE UPSTREAM**.

## Residual 2: minimatch / typescript-eslint (solo desarrollo, riesgo moderado)

- Ruta: `eslint-config-next` → `typescript-eslint` → `@typescript-eslint/typescript-estree` → `minimatch` 10.2.6 (GHSA-g3hv-75wg-m249).
- Severidad: **moderada**. No es dependencia de runtime; solo interviene en el linter.
- Corrección segura: ninguna identificada; la sugerencia de npm (`eslint-config-next@15.5.29`) es un retroceso mayor.
- Clasificación: **RESIDUAL SOLO DE DESARROLLO**.

## Scripts de instalación (install-scripts)

npm 11.19 reportó tres paquetes con un script `postinstall` no cubiertos por una política `allowScripts`:

| Paquete | Versión | Uso |
|---|---|---|
| `@firebase/util` | 1.15.3 | producción |
| `protobufjs` | 7.6.6 | producción |
| `unrs-resolver` | 1.12.2 | solo desarrollo |

Estado: `allowScripts` está ausente en `frontend/package.json`, no hay `.npmrc` en el proyecto y no existen aprobaciones ni denegaciones explícitas.

npm reportó los tres paquetes como no cubiertos por una política `allowScripts`. No se verificó si sus scripts lifecycle se ejecutaron o fueron bloqueados durante `npm ci`.

**Decisión: no añadir `allowScripts`, no aprobar y no denegar.** `npm ci`, las pruebas, el lint, `tsc` y el build pasan sin ningún cambio de política, y no se demostró necesidad funcional de esos scripts. Se aplica el principio de mínimo privilegio y no se añade configuración solo para quitar una advertencia. Esto no garantiza que no hagan falta en otra plataforma.

Contexto de producción: el `frontend/Dockerfile` instala con `npm ci` y compila con `npm run build`, en un contenedor Linux sobre `node:24-alpine` cuya versión de npm puede diferir de la local. El comportamiento de los scripts en ese build requiere revisión cuando se valide el nuevo lockfile; no se afirma que falle.

## Seguimiento

Sin automatizar y sin fecha comprometida:

- Volver a ejecutar `npm audit` cuando Firebase publique una cadena de dependencias que ya no fije una ruta vulnerable de `@grpc/grpc-js`.
- Reevaluar el aviso de `minimatch` / `typescript-eslint` cuando `eslint-config-next` ofrezca una cadena compatible y sin retrocesos.

P-BLOCKED-01 **no se reabre solo porque `npm audit` tenga un total distinto de cero**. Se reabre si ocurre alguno de estos:

- aparece una corrección segura nueva;
- aparece un aviso crítico nuevo;
- la aplicación empieza a usar la ruta afectada de Firestore o gRPC;
- se demuestra que un script de instalación es necesario.

## Estado de P-BLOCKED-01

**P-BLOCKED-01: RESUELTO — REMEDIADO CON RIESGO RESIDUAL DOCUMENTADO.**

- críticas restantes: 0
- correcciones seguras pendientes: 0
- vulnerabilidad de `next`: eliminada
- validaciones del frontend: PASS (local)
- residual en producción: de upstream
- residual en desarrollo: solo de desarrollo
- despliegue del nuevo lockfile en Coolify: NOT VERIFIED

Este cierre no acepta el riesgo para siempre: significa que se completó toda la remediación segura disponible y que lo restante depende de cambios upstream o de una decisión de política aparte. `pip-audit` (dependencias de Python) no forma parte de esta revisión y no se ejecutó.

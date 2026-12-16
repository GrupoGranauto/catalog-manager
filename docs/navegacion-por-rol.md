# Navegación por rol y organización

Estado (2026-12-11): cierre técnico en local y en BigQuery DEV (N1–N7 aprobados). Sin push ni despliegue; producción sin cambios.

Requisitos aprobados: bitácora «UX-OPERATIVA» (25/11/2026) de la tarea «Experiencia RH, navegación y resumen de organización». Los `.md` adjuntos de esa tarea no se pudieron descargar el 10/12 (servicio de Notion no disponible); se usaron la tarea y su bitácora.

## Qué hace

| Situación | Resultado |
|---|---|
| Abrir la aplicación en `/` con una organización y un catálogo | Entra a los registros |
| Una organización, varios o ningún catálogo | Entra al listado de la organización |
| Varias organizaciones | Selector, con la última usada primero; no entra sola |
| SUPER_ADMIN | Conserva el inicio general |
| Enlace directo o «Inicio» pulsado después | Se respeta; no redirige |
| Menú con una organización | Sus catálogos visibles desde el inicio |
| Menú con varias | Acordeón por organización, una abierta a la vez (menú contraído: como antes) |
| Listado de catálogos | Abrir, Nuevo registro (solo con permiso de captura y tabla válida) y Exportar |
| URL directa del alta sin permiso o sin tabla | Vuelve al catálogo, que explica su estado |

## Navegación y permisos por rol

| Elemento | VIEWER | EDITOR | ADMIN | SUPER_ADMIN |
|---|---|---|---|---|
| Organizaciones y catálogos del menú | Solo los asignados | Solo los asignados | Los de sus organizaciones | Todos |
| Abrir y exportar | Sí | Sí | Sí | Sí |
| Nuevo registro e importar | No | Sí | Sí | Sí |
| Campos, nuevo catálogo, inactivos, configurar | No | No | Sí | Sí |
| Datos técnicos (tabla, dataset, rutas) | No | No | Sí | Sí |
| Accesos | No | No | Sí | Sí |
| Roles, auditoría, solicitudes de borrado, editar organización | No | No | No | Sí |

El rol es de la persona y se aplica a todas sus organizaciones; los catálogos se asignan por organización. Ocultar no autoriza: cada petición la decide el backend.

## Captura

`GET /catalogs?...&capture=true` añade `puede_capturar`: rol con captura, catálogo activo y tabla existente y propia (la misma compuerta de cada alta). Solo lee metadata de tablas, sin jobs; ante un error no se ofrece. No compara columnas: con la tabla desactualizada el botón aparece y el guardado responde 409. El alta se rechaza igualmente en el backend (403 sin permiso, 404 sin tabla).

## Caché de autenticación

| Cambio | Backend | Interfaz |
|---|---|---|
| Rol, catálogos, desactivación, reactivación, eliminación, dominios, estado de un catálogo | Inmediato (se vacía la caché de identidad) | Al navegar o volver a la pestaña, como mucho 60 s después |
| Cambio de correo ya verificado | **Corregido:** inmediato; antes la sesión con el correo anterior seguía respondiendo hasta 60 s | Igual |
| Persona distinta en la misma pestaña | Cada token se resuelve por separado | Las páginas del servidor se vuelven a pedir |
| Escritura directa en BigQuery u otra réplica | Hasta 60 s (identidad) o 30 s (metadatos) | Igual |
| Revocación en Firebase | A-31 en `observe`: no corta el acceso; la desactivación en la aplicación sí | — |

«Atrás» y «Adelante» vuelven a pedir la página al servidor. **Corregido:** antes mostraban la copia del navegador de un catálogo ya retirado. Un catálogo retirado puede seguir nombrado en el menú hasta la siguiente comprobación (60 s); abrirlo da «Acceso denegado».

La comprobación de fondo no expulsa a nadie ante un error de red o 503; un 401 o la pérdida de acceso se aplican siempre. Al repetirla se releen las listas de catálogos del menú y, ante 403/404, se vacían.

## Pruebas locales

Backend 4329, frontend 1189, `tsc`, lint y `next build --webpack` en verde. Navegador (arnés `scripts/qa-harness`, datos sintéticos): acceso directo, acordeón, cambio de rol a media sesión, accesos rápidos, catálogo sin tabla (botón y URL directa), retirada de un catálogo a media sesión (menú y «Atrás») y cambio de cuenta ADMIN → VIEWER en la misma pestaña, incluido «Atrás».

## Matriz DEV (ejecutada 2026-12-11)

API local contra `catalog_manager_dev` y `raw_catalogos_dev`, emulador de Firebase y datos sintéticos.

| ID | Escenario | Resultado |
|---|---|---|
| N1 | VIEWER con un catálogo asignado de varios | PASS |
| N2 | EDITOR en dos organizaciones; con y sin tabla | PASS (alta 200 con tabla, 404 sin tabla) |
| N3 | Revocar un catálogo con la sesión abierta | PASS (403 en la siguiente petición) |
| N4 | EDITOR a VIEWER con la sesión abierta | PASS (alta 403; cambia en las dos organizaciones) |
| N5 | Desactivar con la sesión abierta | PASS (403) |
| N6 | Cambiar el correo | PASS (el token anterior responde 403 al instante) |
| N7 | URL directa a otra organización o catálogo | PASS (403) |

N4 se repitió: la primera petición del arnés enviaba catálogos que la API no admite en ese cambio, y su expectativa suponía rol por organización.

Consumo: 102 trabajos y 830 MiB facturados, con preparación y limpieza. Contando además las sentencias internas de los scripts son 123 trabajos, 3 por encima del tope de 120. Limpieza verificada por foto antes y después de 27 tablas: solo quedan 14 eventos nuevos en `auditoria`, que no se borra.

## Decisiones pendientes del Owner

Resueltas el 11/12/2026: el dashboard por organización y los textos amigables están implementados en local (ver `docs/dashboard-analisis.md`).

## Dashboard y análisis (2026-12-11)

Con una sola organización, la aplicación entra a su dashboard (`/organizations/{id}/dashboard`) en lugar del listado; con varias sigue el selector. El menú añade «Inicio» y, por organización, «Análisis y estadísticas» (y «Resumen» si hay varias). Los indicadores, favoritos y gráficas por rol están en `docs/dashboard-analisis.md`. Diseño aprobado como primera versión funcional, sujeto a modificaciones tras su evaluación en producción.

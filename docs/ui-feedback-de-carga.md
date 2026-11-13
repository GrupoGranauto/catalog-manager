# Feedback de carga y solicitudes de borrado pendientes (UI-LOADERS-1)

> Solo frontend. Sin cambios de backend, de contratos ni de datos.

## Regla global

**Toda operación asíncrona con espera perceptible debe mostrar feedback de loading y bloquear envíos duplicados.**

- El indicador refleja trabajo **real** (una solicitud en curso o una navegación real). No hay temporizadores que simulen progreso.
- Mientras dura: el disparador queda deshabilitado, los controles del diálogo/formulario se bloquean, el diálogo **no se cierra** (ni con Escape, ni con el fondo, ni con Cancelar) y no se muestra éxito antes de la respuesta 2xx.
- Termina **siempre**: 400, 401, 403, 404, 409, 500, red caída o tiempo agotado quitan el loader, habilitan de nuevo los controles y muestran el motivo real. Nunca queda un botón, un overlay o una pantalla bloqueados.
- Un solo sistema visual: el loader institucional (`AutoInsightsLoader`) y los componentes existentes. No hay spinners propios por módulo.

## Qué componente usar

| Situación | Componente |
|---|---|
| Acción dentro de un botón (guardar, crear, reingresar, aprobar…) | `LoadingButton` (`loading`, `loadingLabel`) |
| Confirmación destructiva o con espera | `ConfirmDialog` con `loading` / `loadingLabel` (se queda abierto hasta la respuesta) |
| La espera afecta a un panel, formulario o tabla | `LoadingOverlay` |
| Carga de página / navegación | `app/loading.tsx` → `PageLoading` (Suspense nativo del App Router) |
| Enlace pulsado cuya navegación aún no responde | `LinkPendingHint` (`useLinkStatus`) |
| Carga inicial de sesión, listas y menús | `AutoInsightsLoader` |

## Doble envío

`lib/asyncAction.ts` (lógica pura) y `lib/useGuardedAction.ts` (hooks):

- `useGuardedAction()`: una sola solicitud activa (`run`), `busy` real, resultado explícito (`done` / `failed` / `ignored`). El turno se libera siempre.
- `useRefreshPending()`: `router.refresh()` dentro de una transición; el loader sigue hasta que la lista nueva llega del servidor (no se apaga entre la respuesta de la API y la recarga).
- `useSubmitGuard()`: guarda **síncrona** para formularios con su propio estado `saving`. El `disabled` de React solo se aplica tras el siguiente render; sin esta guarda, dos envíos en el mismo instante arrancaban dos solicitudes. Se observó en DEV: dos envíos seguidos del formulario de catálogo crearon dos catálogos iguales. Con la guarda, tres envíos en el mismo instante generan una sola petición.

## Borrado y aprobación de catálogos

- Desactivar, solicitar el borrado definitivo, **aprobar** y rechazar: el diálogo sigue abierto con el loader («Desactivando catálogo...», «Solicitando borrado...», «Eliminando catálogo...», «Rechazando...») desde que se confirma hasta que responde la API **y** la lista se recarga. Solo entonces se cierra.
- Al aprobar se bloquean la casilla «También borrar la tabla física», el nombre y los botones, y se avisa «Puede tardar varios segundos. No cierres esta ventana.» (la eliminación física + vistas + metadata puede tardar varios segundos). No se afirman detalles que aún no terminaron.
- Si el backend responde error (incluido four-eyes `409 self_approval_not_allowed`), se quita el loader, todo se habilita y el motivo real queda visible en el propio diálogo.
- El `409` de «tabla física ausente» (A-28) sigue pidiendo confirmación **después** de la respuesta; el reenvío con confirmación tiene su propio loader.

## Navegación

- `app/loading.tsx` cubre todas las rutas: el menú y la barra superior siguen en pantalla y el área de contenido muestra el loader mientras el servidor entrega la página. El fundido de entrada (`.ai-delayed-appear`, 200 ms de retraso en CSS) evita el destello en navegaciones instantáneas; no simula progreso.
- `LinkPendingHint` (`useLinkStatus`) cubre el tramo entre el clic en el menú y la primera respuesta de la ruta (p. ej. sin prefetch, o con la compilación bajo demanda de desarrollo). Contenedor de tamaño fijo (sin saltos de layout) y anuncio «Cargando…» solo mientras dura.
- Con `prefers-reduced-motion` el loader queda fijo (isotipo completo) y los fundidos son inmediatos.

## Indicador de solicitudes de borrado pendientes

- **Dónde:** badge junto al icono de «Solicitudes de borrado» en el menú lateral (esquina del icono, expandido, contraído y cajón móvil). No quita espacio a la etiqueta.
- **Contrato (sin cambios de backend):** `GET /admin/deletion-requests` → `{ total, data }`, solo SUPER_ADMIN. Cuenta los catálogos **inactivos** con `borrado_solicitado = TRUE` que no se aprobaron ni rechazaron: exactamente la lista de `/deletion-requests`. Una aprobada se elimina del catálogo y una rechazada limpia la solicitud, así que ninguna se cuenta. Una eliminación aprobada que quedó a medias (`DELETING`) sigue en esa lista hasta que termine; el endpoint no devuelve ese estado.
- **Permisos:** solo `is_super_admin`. Para el resto no hay enlace, ni badge, ni llamada.
- **Estado cero / error:** con 0 o sin dato no se dibuja nada. Un error al leer el conteo no rompe el menú: conserva el último valor o no muestra nada.
- **Actualización:** una lectura al entrar a la app y en cada entrada o salida de `/deletion-requests`; tras solicitar, aprobar o rechazar (evento `catalog-manager-deletion-requests-changed`); y al volver a la pestaña, con un mínimo de 30 s entre lecturas. Sin sondeo periódico. Una única lectura compartida (contexto del shell) para el menú fijo y el cajón.
- **Accesibilidad:** el número es solo visual (`aria-hidden`); el nombre accesible del enlace dice «Solicitudes de borrado, N solicitudes de borrado pendientes» (singular para 1). Más de 99 se muestra «99+». Colores solo de tokens del sistema (citron sobre el menú oscuro).

## Pruebas

`tests/uiLoadersGlobal.test.mjs` (guard y doble envío, orden de las operaciones de borrado, loaders de botones, conteo y permisos del badge, navegación, accesibilidad). `helpers/loadTsx.mjs` escribe su caché de forma atómica para que los archivos de prueba en paralelo no se pisen.

## Observaciones

- En operaciones históricas muy largas (p. ej. un reingreso observado en producción de ~2 min) el loader dura toda la solicitud real y el reenvío queda bloqueado. Si la solicitud expira, hay que recargar y leer el estado real antes de reintentar (nunca se reintenta solo).
- Backend: el endpoint de creación de catálogos no rechaza un segundo catálogo con la misma tabla en la misma organización; la guarda de la interfaz evita el caso de doble envío, pero la restricción en servidor sería un tema aparte (no se tocó en este bloque).

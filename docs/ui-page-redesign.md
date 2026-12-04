# UI-PAGE-REDESIGN — rediseño de páginas (2026-11-21)

Alcance: solo frontend (presentación). Backend, CSP (`csp.ts`, `proxy.ts`), auth, rutas, permisos, handlers, payloads y validaciones intactos. Sobre el sistema vigente (AI DS v1.0: Maven Pro, Lucide, paleta por tokens, claro/oscuro, Alert y botones ya estandarizados).

## 1. Patrón de página

Cada pantalla se compone igual, de arriba abajo:

1. **Cabecera plana** (`PageHeader`): título (h1) + **estado** junto al título (insignias), descripción, **datos de contexto** en una línea (`PageMeta`: tabla, nº de registros...) y **acciones** a la derecha (la principal al final). Un filete la separa del contenido; si hay navegación contextual, ese filete lo dibuja la propia navegación.
2. **Navegación contextual** (`SubNav` / `CatalogSubNav`): Registros · Campos · Importar dentro de un catálogo. Enlaces reales a las mismas rutas, con `aria-current`. Misma visibilidad por rol que el menú lateral (el backend sigue autorizando cada petición).
3. **Contenido**: una tabla en su único recuadro, con **barra de herramientas** (`Toolbar`: filtros a la izquierda, acciones a la derecha), o secciones **planas** (`SectionCard`: dos columnas «explicación | contenido» separadas por filetes; sin tarjeta dentro de tarjeta).
4. **Cierre de formulario** (`FormActions`): Cancelar y la acción principal, a la derecha, bajo un filete; en móvil se apilan a todo el ancho. Las acciones destructivas van aparte.

Navegación global (menú lateral + migas de pan en la Topbar) sin cambios: ya orienta a organización y catálogo. Lo nuevo es la navegación contextual dentro del catálogo.

> **Actualización 2026-12-04 (encabezado compacto global):** ruta, título, estado y descripción del `PageHeader` se dibujan en la Topbar de 64 px; en el contenido solo quedan datos, acciones y navegación contextual. Detalle en `ui-design-standardization.md` §Encabezado compacto global.

## 2. Componentes nuevos o modificados

| Componente | Cambio |
|---|---|
| `ui/PageHeader` | Plano: `status`, `meta`, `nav`; filete inferior; título más compacto |
| `ui/PageMeta` (nuevo) | Datos de contexto con icono decorativo y etiqueta solo para lectores; omite datos vacíos |
| `ui/SubNav` + `CatalogSubNav` (nuevos) | Navegación contextual por enlaces |
| `ui/Toolbar` (nuevo) | `role="toolbar"`, izquierda/derecha, se parte en líneas |
| `ui/SectionCard` | Plana de dos columnas (`split`, por omisión), `stack`, o recuadro solo con `flush` |
| `ui/FormActions` (nuevo) | Fila de acciones de formulario |
| `ui/EmptyState` | Más compacto: icono en recuadro, título de 16 px, acciones en línea |
| `RecordsTable` | Barra de herramientas con `toolbarActions` (exportar y nuevo registro) |

## 3. Antes / después

| Pantalla | Antes | Después | Mejora |
|---|---|---|---|
| Inicio | Rejilla de 4 columnas de tarjetas | Tabla compacta (organización, código, proyecto) con buscador + conteo y Abrir/Editar por fila | Se escanea y compara; una acción principal por fila |
| Organización | Cabecera ad hoc + tarjetas de catálogos | `PageHeader` con estado y «Configurar»; tabla de catálogos (nombre, tabla, imágenes, Abrir) y **Desactivar separado** por un filete | Información, estado y acciones separadas |
| Datos generales | Tres tarjetas con borde | Secciones planas con listas de definición | Menos recuadros |
| Catálogo / Registros | Botones sueltos en la cabecera + Card | Cabecera con estado/tipo/vigencia y datos; pestañas Registros·Campos·Importar; toolbar con búsqueda a la izquierda y **Exportar + Nuevo registro** a la derecha | Orientación y acción principal únicas |
| Campos | Tarjeta dentro de tarjeta | Mismo patrón de cabecera + pestañas; datos (tabla, nº de campos, tabla física); tabla sin tarjeta anidada; «Nuevo campo» como primaria | Configurador legible |
| Formularios | Tarjetas apiladas, botones a mano | Secciones planas «título + explicación \| campos» y `FormActions` | Jerarquía y cierre consistente |
| Importar | Tarjetas azules y títulos sueltos | Pestañas, Alert para la plantilla y pasos numerados 1·2·3 | Flujo por etapas |
| Catálogos inactivos | Tabla con acciones juntas | Explica «Reactivar (inmediato)» vs «Borrar definitivamente (solicitud)» y separa ambas acciones; `Reactivar` sigue sin confirmación | La acción real es evidente |
| Solicitudes Four-Eyes | Tabla simple | Contador y reglas de Aprobar/Rechazar, columna Estado «Pendiente», acciones destructivas diferenciadas | Menos riesgo de error |
| Estados vacíos | Círculo grande, mucho aire | Compactos, icono en recuadro, acción en línea | Parte del producto |

## 4. QA

- **Pruebas:** 864/864 (846 previas + 18 nuevas en `pageRedesign.test.mjs`); `tsc --noEmit` y ESLint sin errores; `next build` correcto.
- **Pruebas actualizadas (16 aserciones):** dependían del marcado anterior (clases y posición); se reescribieron conservando la intención de permisos/visibilidad (p. ej. Importar y Campos siguen condicionados por `canImportRecords` / `canViewFieldConfiguration`, Desactivar sigue bajo `MANAGE_CATALOG`, la columna Tabla solo existe si el backend la envió).
- **QA visual:** arnés estático con los componentes reales y el CSS del build (10 pantallas × 1440/1024/768/375 × claro/oscuro = 80 combinaciones): 0 desbordes horizontales, fondos correctos por tema; revisión visual de catálogo, organización, campos, formulario (oscuro), inactivos (oscuro, 375) y móvil.
- **No verificado:** las páginas reales autenticadas (son componentes de servidor con sesión) con datos reales, el lector de pantalla, `prefers-reduced-motion` (no se añadieron animaciones) y las pantallas sin tocar (login, accesos, auditoría, roles; el menú lateral y la Topbar no cambiaron).

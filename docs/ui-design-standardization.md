# UI-DESIGN-STANDARDIZATION — auditoría y matriz (2026-11-20)

Alcance: solo frontend (presentación). Backend, CSP (`csp.ts`, `proxy.ts`), auth y permisos intactos. Sistema vigente: **AI DS v1.0** (Maven Pro, Lucide, paleta corporativa por tokens `--ai-*`, bordes de 1 px, elevación `shadow-ai-1/2`, modo claro/oscuro real con `data-theme`, `prefers-reduced-motion` en loaders).

## 1. Hallazgos de la auditoría (antes de editar)

| Medida | Resultado |
|---|---|
| Estilos en línea (`style=`) | 2, ambos posicionamiento dinámico de menús flotantes (`ColumnHeaderFilter`, `ExportButton`); se conservan. Ningún componente base los usa |
| Colores hex sueltos | Solo el logo de Google (login, 4 SVG fills) y los colores por defecto de organización (`orgColors.ts`, dato de negocio); se conservan |
| Valores arbitrarios (`text-[13px]`, `max-w-[12rem]`…) | 14 tipos, ya acotados (anchos de menús/tooltips y 4 tamaños tipográficos de píldoras); sin cambio |
| Sombras | Solo tokens `shadow-ai-1/2` (+4 `shadow-` de utilidades base) |
| Radios | `rounded-lg` (cards, inputs, avisos), `rounded-md` (botones), `rounded-full` (píldoras), `rounded-ai-lg` (modales): jerarquía coherente del AI DS |
| Iconos | Lucide en todo el producto; únicos `<svg>` propios: marca de Google y `AutoInsightsLoader` |
| **Avisos hechos a mano** | **~45 cajas** con 5 variantes de padding/radio (`p-3`, `p-4`, `px-3 py-2`, `rounded-lg`/`rounded-md`) y bordes con opacidad (`border-danger/30`, 19 usos) que no siguen los tokens `-border` ni el modo oscuro |
| **Acciones de fila duplicadas** | 7 cadenas idénticas `inline-flex h-8 … rounded-lg border border-line px-2 text-xs font-semibold text-{primary,success,danger} … hover:border-*/40` (+ 1 botón de icono repetido de `btnIconDanger`) |
| Botones sin `btn*` | 61 `<button>`: en su mayoría controles de menú/pestaña/ítems con semántica propia; los de acción de fila se consolidaron |
| Inputs | `inputClass` (71 usos) como patrón único; los 78 `<input>` restantes son checkbox/radio/file/hidden o ya heredan de `FormField` |

## 2. Matriz de pantallas (ruta → componentes principales)

| Pantalla | Ruta | Componentes principales | Estado |
|---|---|---|---|
| Login | `/login` | brand, botón Google, aviso | Alert adoptado |
| Inicio / organizaciones | `/`, `/organizations/new`, `/organizations/[id]/edit` | `OrganizationsGrid`, `OrganizationForm`, `PageHeader` | Alert adoptado |
| Organización / catálogos activos | `/organizations/[id]` | `PageHeader`, `OrganizationTabs`, `Badge`, `EmptyState` | Ya estandarizado |
| Catálogos inactivos | `/organizations/[id]/catalogs/inactive` | tabla, `DeletionRequestControls`, `ReactivateCatalogButton` | Alert + btnRow* |
| Crear catálogo | `/organizations/[id]/catalogs/new` | `NewCatalogForm`, `CatalogDatasetSelector`, `CatalogCreationBusyNotice` | Alert adoptado |
| Catálogo raíz / registros | `/organizations/[id]/catalogs/[id]` | `RecordsTable`, `ColumnHeaderFilter`, `ExportButton`, `Pagination` | btnRow* + Alert |
| Registro nuevo / edición, importación | `…/new`, `…/records/[id]/edit`, `…/import` | `DynamicRecordForm`, `ImportRecordsForm` | Alert adoptado |
| Campos (lista/nuevo/edición) | `…/fields`, `…/fields/new`, `…/fields/[id]/edit` | `CatalogFieldsTable`, `NewCatalogFieldForm`, `EditCatalogFieldForm`, `TableSyncGuard` | Alert + btnRow* |
| Solicitudes de eliminación (Four-Eyes) | `/deletion-requests` | `DeletionRequestControls` | Alert adoptado (lógica intacta) |
| Accesos / usuarios / roles | `/accesos`, `/accesos/[id]`, `…/roles`, `…/audit` | `AccessManager`, `GrantAccessDialog`, `EditAccessDialog`, `AddUserDialog`, `AuditLog` | Alert adoptado |
| Errores / 404 / inactivo / acceso denegado | `error.tsx`, `not-found.tsx`, `CatalogUnavailable`, `/acceso-denegado` | `EmptyState`, `PageHeader` | Ya estandarizado |
| Loaders / vacíos | global | `AutoInsightsLoader`, `LoadingButton`, `EmptyState` | Ya estandarizado (sin cambios, CSP intacta) |

## 3. Matriz de componentes

| Componente | Estado antes | Acción |
|---|---|---|
| Button (`buttons.ts`, `LoadingButton`) | Estandarizado salvo acciones de fila | + `btnRowPrimary/Success/Danger`; `btnIconDanger` reutilizado |
| Input / Select / Textarea / FormField | Estandarizado (`inputClass`, AI DS 12) | Sin cambio |
| Checkbox / Switch / SegmentedControl | Estandarizado | Sin cambio |
| Card / SectionCard / StatCard | Estandarizado | Sin cambio |
| Table (`table.ts`) | Estandarizado (AI DS 14/17/18) | Sin cambio |
| Modal / ConfirmDialog | Estandarizado (AI DS 24) | Sin cambio |
| **Alert** | **Inexistente (ad-hoc, ~45 duplicados)** | **Nuevo `ui/Alert.tsx`: 4 tonos, icono Lucide, rol por tono, `title`, `actions`** |
| EmptyState | Estandarizado | Sin cambio |
| Badge / VigenciaBadge / CatalogTypeBadge | Estandarizado | Sin cambio |
| Loader (`AutoInsightsLoader`) | Estandarizado, CSP-safe | Sin cambio |
| PageHeader / Breadcrumb / Sidebar / AppShell | Estandarizado | **Actualizado (2026-12-04): encabezado compacto global**: ruta, título, estado y descripción en la Topbar (ver §Encabezado compacto global) |
| Pagination / SearchInput / UploadZone / MultiSelect | Estandarizado | Sin cambio |
| Toast / Tabs genérico | No existen (no se crean) | — |

## 4. Matriz before/after

| Área | Estado actual | Problema | Objetivo | Acción |
|---|---|---|---|---|
| Avisos de error/éxito/advertencia | 45 cajas manuales | 5 densidades, opacidad en bordes, sin icono, sin modo oscuro fiable | `Alert` | 42 sitios migrados (incluye BUSY, dataset, tabla pendiente, historial, importación, Four-Eyes) |
| Acciones de fila | 7 cadenas repetidas | Radio/borde/hover distintos a `btn*` | `btnRow*` | Migradas (`RecordsTable`, `CatalogFieldsTable`, `VendorStatusToggle`) |
| Botón de eliminar registro | Clases propias | Duplicaba `btnIconDanger` | `btnIconDanger` | Migrado |
| Tipografía, spacing, tokens de color, sombras | Coherentes (AI DS) | — | — | Sin cambio (sin churn) |
| Estilos en línea / CSP | 2 dinámicos | Legítimos | — | Sin cambio; guardas de prueba |
| Dark mode / reduced motion | Soportados | — | — | Verificado en `Alert` y botones; sin toggle nuevo |

## 5. Pendientes visuales residuales
- Avisos de campo en línea (`<p role="alert" className="mt-1 text-xs text-danger">`) se conservan: son ayuda de campo, no avisos en bloque.
- QA visual con arnés estático (CSS del build) en 1440/1024/768/375 claro y oscuro; no se recorrió cada pantalla autenticada.
- Lector de pantalla NOT VERIFIED.

## Encabezado compacto global (2026-12-04) — actualización de la decisión de la Fase 2 del AI DS

Prioridad pedida y propuesta aprobada por el Owner. En la Fase 2 las migas pasaron de la Topbar al `PageHeader` del contenido. Esta actualización conserva al `PageHeader` como **única fuente** de ruta, título, estado y descripción, pero los **dibuja en la barra superior** para recuperar alto vertical y no repetirlos en el contenido.

- **Topbar (64 px, sin cambio de alto):** control del menú; hueco del título (`ShellContext.pageTitleSlot`). `PageTitleBar` lo llena por portal: migas (13 px; en < 768 px solo «← Nivel anterior»), **único h1** (18 px semibold, truncado con el texto completo en el tooltip), estado (insignias, ≥ 640 px) y descripción de texto truncada (≥ 1280 px; cede espacio antes que el título). El isotipo móvil solo se ve cuando la página no publica título.
- **Contenido:** sin bloque de título. Estado (< 640 px) y descripción (< 1280 px, o siempre si no es texto simple) en una línea pequeña; fila con `leading` + `PageMeta` a la izquierda y acciones a la derecha; debajo la navegación contextual (SubNav / pestañas). Sin contenido no se dibuja nada. `PageContainer` reduce el relleno superior (`py-4 sm:py-5`).
- **API sin cambios:** las 18 páginas con `PageHeader` no se modificaron. Fuera del App Shell (pruebas estáticas) el bloque se dibuja en su lugar.
- **Transiciones:** el portal vive y muere con la página: al navegar nunca queda el título anterior (durante la carga la barra queda sin título).
- **Control del menú lateral (ajuste del Owner):** icono `PanelLeft` sin flechas (ya no parece «regresar»), tooltip y nombre accesible dinámicos «Colapsar menú lateral» / «Expandir menú lateral»; mismo `<button>`, `aria-expanded`, `aria-controls` y teclado.
- **Sin controles nuevos:** solo componentes existentes del AI DS (Breadcrumb, Badge, PageMeta, SubNav, tabs, buttons).
- **Limitaciones vigentes:** sin prueba con lector de pantalla real ni con datos reales; el build local se verificó con webpack (Turbopack no compila con `node_modules` enlazado) y la compilación por defecto queda pendiente de CI. QA simulado con Maven Pro desde un archivo local, sin red externa.

## Regla visual permanente: formularios dentro de un recuadro blanco (2026-12-18)
- **Regla:** los campos de captura de todo formulario de página se agrupan dentro de un contenedor blanco (`bg-surface`, #FFFFFF en tema claro) con borde `border-line`, esquinas `rounded-lg` y relleno uniforme (`p-5 sm:p-6`), sin sombras. Los campos no van directamente sobre el fondo gris de la página. Se reutilizan los tokens y componentes de tarjeta del sistema (`Card`, `FormActions`); no se crean estilos nuevos.
- **Contenido del recuadro:** título («Información del registro»), secciones y subsecciones, etiquetas, campos, mensajes de validación y fotografías. El pie de acciones va dentro de la misma tarjeta, integrado con un filete horizontal (`FormActions card`: fondo `bg-surface-alt`, `border-t`, esquinas inferiores redondeadas) y accesible (`sticky` al pie de la ventana en formularios largos).
- **Distribución:** hasta 3 columnas en escritorio (contenedor ≥ 62 rem), 2 cuando el espacio lo exige, 1 en móvil.
- **Modales:** conservan su superficie blanca; el formulario no se envuelve en otra tarjeta (sin tarjetas anidadas) y usa `stacked`.
- **Aplicación:** `DynamicRecordForm` (alta y edición por ruta directa). Referencia: prototipo `Catalog-Manager.html` (tarjeta blanca, borde fino, radio 12 px, pie integrado). Los formularios futuros deben seguir esta regla. No es un rediseño general de otras pantallas.

## Superficies de trabajo en tarjeta blanca (18/12/2026)

La regla «formularios dentro de un recuadro blanco» se extiende a toda superficie principal de trabajo en tema claro (el fondo gris sigue siendo el de la aplicación):

- Una sola tarjeta por superficie (`rounded-lg border border-line bg-surface`), con el encabezado de sección, el contenido y los controles dentro; relleno interior `p-5 sm:p-6` (`sm:p-8` solo en pantallas de 880 px de alto o más).
- El pie de acciones va integrado con `FormActions card` (separador, fondo suave y esquinas inferiores redondeadas). Sin sombras, sin tarjeta por campo y sin tarjetas anidadas innecesarias (las secciones internas son planas, con filetes).
- Aplicado a: alta de registros, Nuevo catálogo, importación (pasos, plantilla, avisos, carga, mapeo, vista previa, duplicados y pantalla de resultado), Nuevo campo, Editar campo y Nueva organización. Los demás formularios ya cumplían el estándar.
- Alta de registros: con 4 campos o menos se usan dos columnas; con más, hasta tres según el ancho. Los campos nunca se estiran ni el pie se lleva al borde inferior.

// Inicio, Analisis y estadisticas, favoritos y mensajes (`npm test`). Evidencia: UNIT TEST (logica pura, render estatico y guardas sobre el codigo fuente). Nada de esto autoriza: lo decide el backend.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  NOT_AVAILABLE,
  actionLabel,
  analyticsQuery,
  barPercent,
  customRangeProblem,
  dayLabel,
  dedupeFrequent,
  formatCount,
  generalIndicatorHref,
  indicatorHref,
  lastUpdateLabel,
  niceMax,
  operationLabel,
  periodFromQuery,
  REFRESH_INTERVAL_MS,
  todayInZone,
} from "../src/lib/dashboard.ts";
import { fieldFunction, technicalName } from "../src/lib/fieldFunction.ts";
import { descriptionChanged, descriptionPath } from "../src/lib/fieldDescription.ts";
import { favoriteLabel, favoriteMethod, favoritePath, usagePath } from "../src/lib/favorites.ts";
import { friendlyMessage, isTechnicalText, userDetail } from "../src/lib/friendlyMessages.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

test("un total que no se pudo calcular se dice «No disponible» y nunca se dibuja como cero", () => {
  assert.equal(formatCount(null), NOT_AVAILABLE);
  assert.equal(formatCount(undefined), NOT_AVAILABLE);
  assert.equal(formatCount(0), "0");
  assert.equal(formatCount(12345), (12345).toLocaleString("es-MX"));
  assert.equal(barPercent(null, 100), 0);
});

test("periodos: el mes actual es el predeterminado y personalizado exige fechas validas", () => {
  assert.equal(analyticsQuery("month", "", ""), "period=month");
  assert.equal(analyticsQuery("7d", "", ""), "period=7d");
  assert.equal(analyticsQuery("custom", "", ""), null);
  assert.equal(analyticsQuery("custom", "2026-11-01", "2026-11-30"), "period=custom&start=2026-11-01&end=2026-11-30");
  assert.equal(customRangeProblem("2026-11-01", "2026-11-30", "2026-12-11"), null);
  assert.match(customRangeProblem("", "", "2026-12-11"), /fecha inicial y la final/);
  assert.match(customRangeProblem("2026-11-30", "2026-11-01", "2026-12-11"), /no puede ser posterior/);
  assert.match(customRangeProblem("2026-12-01", "2026-12-12", "2026-12-11"), /futura/);
  assert.match(customRangeProblem("2025-01-01", "2026-12-11", "2026-12-11"), /un año/);
  assert.match(todayInZone(new Date("2026-12-11T05:00:00Z")), /^2026-12-10$/);                      // Hermosillo (UTC-7) todavia es el dia anterior
});

test("graficas: escala redonda, barras proporcionales, etiquetas de dia y acciones con nombre entendible", () => {
  assert.equal(niceMax(0), 1);
  assert.equal(niceMax(7), 10);
  assert.equal(niceMax(120), 200);
  assert.equal(niceMax(3), 5);
  assert.equal(barPercent(50, 200), 25);
  assert.equal(barPercent(500, 200), 100);
  assert.equal(dayLabel("2026-12-05"), "5 dic");
  assert.equal(actionLabel("CREATE_RECORD"), "Alta de registro");
  assert.equal(actionLabel("ALGO_INTERNO_NUEVO"), "Otra actividad");
});

test("favoritos y frecuentes no se duplican y las rutas usan POST/DELETE sin cuerpo", () => {
  const favorites = [{ catalogo_id: "a" }];

  assert.deepEqual(dedupeFrequent(favorites, [{ catalogo_id: "a" }, { catalogo_id: "b" }]), [{ catalogo_id: "b" }]);
  assert.equal(favoritePath("o 1", "c/1"), "/organizations/o%201/favorites/c%2F1");
  assert.equal(usagePath("o1", "c1"), "/organizations/o1/catalogs/c1/usage");
  assert.equal(favoriteMethod(true), "POST");
  assert.equal(favoriteMethod(false), "DELETE");
  assert.equal(favoriteLabel("Agencias", false), "Marcar Agencias como favorito");
  assert.equal(favoriteLabel("Agencias", true), "Quitar Agencias de favoritos");
});

test("la funcion de un campo sale de `funcion` (alias) o, para ADMIN, del nombre real; el nombre fisico solo lo ve quien puede", () => {
  assert.equal(fieldFunction({ nombre_campo: "c_aaaa1111", funcion: "estatus" }), "estatus");
  assert.equal(fieldFunction({ nombre_campo: "ESTATUS" }), "estatus");
  assert.equal(fieldFunction({ nombre_campo: "FECHA_BAJA" }), "fecha_baja");
  assert.equal(fieldFunction({ nombre_campo: "c_bbbb2222" }), null);
  assert.equal(technicalName({ nombre_campo: "NOMBRE" }, false), null);
  assert.equal(technicalName({ nombre_campo: "NOMBRE" }, true), "NOMBRE");
  assert.equal(descriptionChanged(null, "  "), false);
  assert.equal(descriptionChanged("a", "b"), true);
  assert.equal(descriptionPath("c1", "f 1"), "/catalogs/c1/fields/f%201/description");
});

test("mensajes amigables: nunca un rastro tecnico, y un texto ya redactado para personas se conserva", () => {
  assert.equal(isTechnicalText("Traceback (most recent call last): File x.py"), true);
  assert.equal(isTechnicalText("400 POST https://bigquery.googleapis.com/x"), true);
  assert.equal(isTechnicalText("Ya existe un catalogo usando esa tabla en el dataset de destino"), false);
  assert.equal(userDetail("Campo obligatorio faltante: Nombre", "x"), "Campo obligatorio faltante: Nombre");
  assert.equal(userDetail("google.api_core.exceptions.BadRequest: 400 Syntax error", "No se pudo guardar"), "No se pudo guardar");
  assert.match(friendlyMessage(0), /conectar con el servidor/);
  assert.match(friendlyMessage(500, "NoneType has no attribute x"), /problema de nuestro lado/);
  assert.match(friendlyMessage(429), /muchas solicitudes/);
  assert.match(friendlyMessage(401), /sesión terminó/);
  assert.match(friendlyMessage(422, [{ loc: ["body"], msg: "x" }]), /Revisa los datos/);
  assert.equal(friendlyMessage(409, "El registro ya cambió."), "El registro ya cambió.");
});

test("entrada, menu e Inicio: una organizacion abre su Inicio; el menu incorpora Inicio y Analisis; Inicio no pide analitica", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const gate = source("components/shell/EntryGate.tsx");
  const home = source("app/organizations/[organizationId]/dashboard/page.tsx");
  const analytics = source("app/organizations/[organizationId]/analytics/page.tsx");

  assert.match(sidebar, /label: "Inicio",\s*href: homeHref/);
  assert.match(sidebar, /label: "Análisis y estadísticas"/);
  assert.match(sidebar, /organizationAnalytics\(organizationId\)/);
  assert.doesNotMatch(gate, /\/catalogs\?organization_id/);

  // Inicio: sin graficas y sin la llamada de analitica; Analisis: la pagina solo monta la vista (las consultas las pide la vista).
  assert.doesNotMatch(home, /analytics\/Charts|ChartCard|AnalyticsView|\/analytics\?/);
  assert.match(home, /getDashboard\(organizationId\)/);
  assert.match(analytics, /<AnalyticsView organizationId=\{organizationId\} initialPeriod=\{periodFromQuery\(period\)\} \/>/);
  assert.doesNotMatch(analytics, /getDashboard|apiGet/);
});

test("favoritos: la estrella esta en Inicio y en el listado de catalogos, y el uso se cuenta al abrir un catalogo", () => {
  const list = source("app/organizations/[organizationId]/page.tsx");
  const star = source("components/dashboard/FavoriteStar.tsx");
  const catalogPage = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.equal((list.match(/<FavoriteStar /g) ?? []).length, 2);                         // tarjeta movil y tabla
  assert.match(source("components/dashboard/CatalogsBox.tsx"), /<RefreshingFavoriteStar/);
  assert.match(source("components/dashboard/RefreshingFavoriteStar.tsx"), /<FavoriteStar \{\.\.\.props\} onChange=\{\(\) => router\.refresh\(\)\}/);
  assert.match(star, /aria-pressed=\{favorite\}/);
  assert.match(star, /setFavorite\(!next\)/);                                          // se revierte si el servidor no lo confirma
  assert.match(catalogPage, /<CatalogUsagePing organizationId=\{organizationId\} catalogId=\{catalogId\} \/>/);
});

test("ChartCard inicia desplegada y se contrae sola; las graficas llevan tabla para lectores de pantalla y sin estilos en linea", async () => {
  const { default: ChartCard } = await loadTsx("@/components/analytics/ChartCard");
  const { BarList, ColumnChart, StackedBars } = await loadTsx("@/components/analytics/Charts");

  const card = renderToStaticMarkup(createElement(ChartCard, { title: "Registros", description: "d" }, createElement("p", null, "contenido")));

  assert.match(card, /aria-expanded="true"/);
  assert.doesNotMatch(card, /<div id="[^"]+" hidden=""/);
  assert.match(card, /contenido/);

  const bars = renderToStaticMarkup(createElement(BarList, { caption: "Registros por catálogo", items: [{ key: "a", label: "Agencias", value: 120 }, { key: "b", label: "Sin dato", value: null }] }));

  assert.match(bars, /No disponible/);
  assert.match(bars, /<caption>Registros por catálogo<\/caption>/);
  assert.doesNotMatch(bars, /style=/);

  const columns = renderToStaticMarkup(
    createElement(ColumnChart, {
      caption: "Actividad",
      series: [{ key: "altas", label: "Altas", tone: "primary" }],
      days: [{ dia: "2026-12-01", values: { altas: 0 } }, { dia: "2026-12-02", values: { altas: 3 } }],
    }),
  );

  assert.match(columns, /<svg[^>]*role="img"/);
  assert.match(columns, /1 dic/);
  assert.doesNotMatch(columns, /style=/);

  const stacked = renderToStaticMarkup(createElement(StackedBars, { caption: "Usuarios", series: [{ key: "activos", label: "Activos", tone: "primary" }], rows: [{ key: "ADMIN", label: "Administrador", values: { activos: 2 } }] }));

  assert.doesNotMatch(stacked, /style=/);
});

test("InfoHint: el texto queda enlazado al icono y el nombre fisico no se muestra a VIEWER ni EDITOR", async () => {
  const { default: InfoHint } = await loadTsx("@/components/ui/InfoHint");
  const html = renderToStaticMarkup(createElement(InfoHint, { text: "Fecha en que ingresó" }));

  assert.match(html, /aria-describedby="[^"]+"/);
  assert.match(html, /role="tooltip"[^>]*>Fecha en que ingresó</);
  assert.match(source("components/ExportButton.tsx"), /seesTechnical && \(/);
  assert.match(source("components/ImportRecordsForm.tsx"), /seesTechnical \? field\.nombre_campo : field\.etiqueta/);
});

test("graficas: cada serie ademas de su color lleva una textura propia y el orden separa colores parecidos", async () => {
  const { Legend, ChartPatterns, ColumnChart } = await loadTsx("@/components/analytics/Charts");
  const series = [
    { key: "altas", label: "Altas", tone: "primary" },
    { key: "importaciones", label: "Importaciones", tone: "accent" },
    { key: "cambios", label: "Cambios", tone: "info" },
    { key: "bajas", label: "Bajas", tone: "warning" },
  ];
  const patterns = renderToStaticMarkup(createElement(ChartPatterns));

  for (const tone of ["accent", "info", "warning", "muted"]) {
    assert.match(patterns, new RegExp(`id="ai-chart-pattern-${tone}"`));
  }

  const legend = renderToStaticMarkup(createElement(Legend, { series }));

  assert.equal((legend.match(/url\(#ai-chart-pattern-/g) ?? []).length, 3, "Altas va lisa; las otras tres, con textura");

  const columns = renderToStaticMarkup(createElement(ColumnChart, { caption: "Actividad", series, days: [{ dia: "2026-12-01", values: { altas: 1, importaciones: 1, cambios: 1, bajas: 1 } }] }));

  assert.equal((columns.match(/fill="url\(#ai-chart-pattern-/g) ?? []).length, 3);
  assert.doesNotMatch(columns, /style=/);

  // El azul (cambios) no queda junto al morado (altas): la paleta estandar se conserva y solo cambia el orden y se agrega el naranja (bajas).
  const view = source("components/analytics/AnalyticsView.tsx");

  assert.match(view, /tone: "primary" \},\s*\{ key: "importaciones"[^}]*tone: "accent" \},\s*\{ key: "cambios"[^}]*tone: "info" \},\s*\{ key: "bajas"[^}]*tone: "warning" \}/);
});

// --- Cierre del dashboard: resumen general, indicadores interactivos, actualizacion y ultimas modificaciones ------------------------------------

test("cada indicador de una organizacion lleva a su seccion con el filtro aplicable; las solicitudes dependen del rol", () => {
  assert.equal(indicatorHref("activos", "o1", false), "/organizations/o1");
  assert.equal(indicatorHref("inactivos", "o1", false), "/organizations/o1/catalogs/inactive");
  assert.equal(indicatorHref("usuariosActivos", "o1", false), "/accesos?estado=activo");
  assert.equal(indicatorHref("usuariosInactivos", "o1", false), "/accesos?estado=inactivo");
  assert.equal(indicatorHref("errores", "o1", false), "/organizations/o1/analytics?period=30d");
  assert.equal(indicatorHref("solicitudes", "o1", true), "/deletion-requests");                      // la vista global es solo de SUPER_ADMIN
  assert.equal(indicatorHref("solicitudes", "o1", false), "/organizations/o1/catalogs/inactive");   // ADMIN: las solicitudes de su organizacion estan en Catalogos inactivos
});

test("en el resumen general solo son enlaces los indicadores con una seccion global a la que el rol puede entrar", () => {
  assert.equal(generalIndicatorHref("registros", false), "#organizaciones");
  assert.equal(generalIndicatorHref("usuariosActivos", false), "/accesos?estado=activo");
  assert.equal(generalIndicatorHref("solicitudes", true), "/deletion-requests");
  assert.equal(generalIndicatorHref("solicitudes", false), null);
  assert.equal(generalIndicatorHref("errores", true), null);
  assert.equal(generalIndicatorHref("inactivos", true), null);
});

test("el periodo de Analisis acepta solo los valores conocidos de ?period= (nunca uno personalizado sin fechas)", () => {
  assert.equal(periodFromQuery("30d"), "30d");
  assert.equal(periodFromQuery("7d"), "7d");
  assert.equal(periodFromQuery(["month", "7d"]), "month");
  assert.equal(periodFromQuery("custom"), "month");
  assert.equal(periodFromQuery("../x"), "month");
  assert.equal(periodFromQuery(undefined), "month");
});

test("operaciones de las ultimas modificaciones, hora de actualizacion y ciclo de actualizacion automatica", () => {
  assert.equal(operationLabel("altas"), "Alta de registro");
  assert.equal(operationLabel("importaciones"), "Importación de registros");
  assert.equal(operationLabel("DELETE_RECORD"), "Modificación");                                      // nunca se muestra el codigo interno
  assert.match(lastUpdateLabel("2026-12-11T17:32:00Z"), /^Última actualización: /);
  assert.equal(lastUpdateLabel(null), `Última actualización: ${NOT_AVAILABLE}`);
  assert.equal(REFRESH_INTERVAL_MS, 3_600_000);
});

test("Inicio: «Resumen de organización» solo con varias organizaciones; los indicadores enlazan, se actualizan cada hora y muestran la ultima actualizacion", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const refresh = source("components/dashboard/RefreshControl.tsx");
  const card = source("components/ui/StatCard.tsx");

  assert.match(sidebar, /if \(organizationId !== singleOrgId\) \{\s*items\.push\(\{\s*label: "Resumen de organización"/);
  assert.match(refresh, /refresh=true/);
  assert.match(refresh, /REFRESH_INTERVAL_MS/);
  assert.match(refresh, /visibilityState === "visible"/);                                            // sin consultas con la pestaña oculta
  assert.match(refresh, /lastUpdateLabel\(updatedAt\)/);
  assert.match(refresh, /<LoadingButton variant="secondary" loading=\{busy\}/);
  assert.match(card, /href\?: string \| null/);
  assert.match(card, /focus-visible:ring-2/);                                                         // un indicador enlazado se alcanza y se ve con el teclado
  assert.match(source("app/page.tsx"), /getGeneralOverview\(\)/);
  assert.match(source("app/page.tsx"), /<OrganizationsGrid organizations=\{response\.data\} stats=\{stats\} \/>/);
  assert.match(source("app/accesos/page.tsx"), /ESTADOS\.some\(\(item\) => item\.value === requested\)/);   // `?estado=` desconocido se ignora
});

test("favoritos: al llegar al limite se muestra el mensaje del servidor y la estrella vuelve a su estado", () => {
  const star = source("components/dashboard/FavoriteStar.tsx");

  assert.match(star, /response\.status === 409 \? await limitMessage\(response\)/);
  assert.match(star, /setFavorite\(!next\)/);
  assert.match(source("lib/favorites.ts"), /FAVORITE_LIMIT_REACHED = "Puedes fijar hasta 5 catálogos favoritos/);
});

test("teclado: el aviso de un campo se descarta con Escape y la estrella conserva el foco mientras guarda", () => {
  assert.match(source("components/ui/InfoHint.tsx"), /event\.key === "Escape"/);

  const star = source("components/dashboard/FavoriteStar.tsx");

  assert.match(star, /aria-disabled=\{busy \|\| undefined\}/);
  assert.doesNotMatch(star, /(?<!-)\bdisabled=\{/);
});

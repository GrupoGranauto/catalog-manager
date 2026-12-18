// Presentacion de Inicio y de Analisis y estadisticas (modulo puro, sin React, para probarlo con `npm test`). No decide permisos: el backend ya entrega solo lo que el rol puede ver.

export const NOT_AVAILABLE = "No disponible";

// Un indicador que no se pudo calcular llega como null y se dice asi; nunca se dibuja como 0.
export function formatCount(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("es-MX") : NOT_AVAILABLE;
}

const ACTION_LABELS: Record<string, string> = {
  CREATE_RECORD: "Alta de registro",
  UPDATE_RECORD: "Cambio de registro",
  DELETE_RECORD: "Eliminación de registro",
  DEACTIVATE_RECORD: "Baja de registro",
  REACTIVATE_RECORD: "Reactivación de registro",
  IMPORT_RECORDS: "Importación de registros",
  EXPORT_RECORDS: "Exportación de registros",
  UPLOAD_IMAGE: "Carga de imagen",
  CREATE_CATALOG: "Catálogo creado",
  DEACTIVATE_CATALOG: "Catálogo desactivado",
  REACTIVATE_CATALOG: "Catálogo reactivado",
  REQUEST_DELETE_CATALOG: "Eliminación de catálogo solicitada",
  APPROVE_DELETE_CATALOG: "Eliminación de catálogo aprobada",
  REJECT_DELETE_CATALOG: "Eliminación de catálogo rechazada",
  DELETE_CATALOG_FAILED: "No se pudo eliminar un catálogo",
  IMAGE_TRASH_PENDING: "Fotos pendientes de retirar",
  CREATE_FIELD: "Campo creado",
  UPDATE_FIELD: "Campo actualizado",
  DELETE_FIELD: "Campo eliminado",
  ORG_ROLE_GRANTED: "Acceso concedido",
  ORG_ROLE_CHANGED: "Rol cambiado",
  ORG_ROLE_REVOKED: "Acceso retirado",
  CATALOG_ACCESS_GRANTED: "Catálogo asignado",
  CATALOG_ACCESS_REVOKED: "Catálogo retirado",
  USER_CREATED: "Usuario creado",
  USER_DEACTIVATED: "Usuario desactivado",
  USER_REACTIVATED: "Usuario reactivado",
};

// Nombre entendible de una accion registrada; una accion que no se conoce se muestra con un texto neutro (nunca el codigo interno).
export function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? "Otra actividad";
}

const OPERATION_LABELS: Record<string, string> = {
  altas: "Alta de registro",
  cambios: "Cambio de registro",
  bajas: "Baja de registro",
  importaciones: "Importación de registros",
};

// Operacion de «Últimas modificaciones»; una que no se conoce se dice con un texto neutro (nunca el codigo interno).
export function operationLabel(operation: string): string {
  return OPERATION_LABELS[operation] ?? "Modificación";
}

// Los indicadores se vuelven a calcular solos cada hora; el boton de actualizar pide el calculo al momento.
export const REFRESH_INTERVAL_MS = 60 * 60 * 1000;

// «Última actualización: 11 dic 2026, 10:32»; sin fecha valida, «No disponible».
export function lastUpdateLabel(iso: string | null | undefined): string {
  return `Última actualización: ${dateTimeLabel(iso ?? null)}`;
}

// Destino de un indicador: la seccion donde se ve el detalle con el filtro que le corresponde. `null` = no hay una seccion a la que el rol pueda ir (el indicador no es un enlace).
// El backend vuelve a autorizar cada pantalla; esto solo evita ofrecer enlaces que terminarian en «acceso denegado».
export type IndicatorKey = "disponibles" | "activos" | "registros" | "inactivos" | "usuariosActivos" | "usuariosInactivos" | "solicitudes" | "errores";

export function indicatorHref(key: IndicatorKey, organizationId: string, isSuperAdmin: boolean): string | null {
  const base = `/organizations/${encodeURIComponent(organizationId)}`;

  switch (key) {
    case "disponibles":
    case "activos":
    case "registros":
      return base;
    case "inactivos":
      return `${base}/catalogs/inactive`;
    case "usuariosActivos":
      return "/accesos?estado=activo";
    case "usuariosInactivos":
      return "/accesos?estado=inactivo";
    case "solicitudes":
      return isSuperAdmin ? "/deletion-requests" : `${base}/catalogs/inactive`;
    case "errores":
      return `${base}/analytics?period=30d`;
  }
}

// Resumen general: no hay una organizacion unica. Solo los indicadores con una seccion global a la que el rol puede entrar son enlaces.
export function generalIndicatorHref(key: IndicatorKey, isSuperAdmin: boolean): string | null {
  switch (key) {
    case "disponibles":
    case "activos":
    case "registros":
      return "#organizaciones";
    case "usuariosActivos":
      return "/accesos?estado=activo";
    case "usuariosInactivos":
      return "/accesos?estado=inactivo";
    case "solicitudes":
      return isSuperAdmin ? "/deletion-requests" : null;
    default:
      return null;
  }
}

// Periodos que acepta el enlace de un indicador (`?period=`); cualquier otro valor vuelve al predeterminado.
export function periodFromQuery(value: string | string[] | undefined): PeriodKind {
  const text = Array.isArray(value) ? value[0] : value;

  return PERIOD_OPTIONS.some((option) => option.value === text && option.value !== "custom") ? (text as PeriodKind) : DEFAULT_PERIOD;
}

export function outcomeLabel(outcome: string): string {
  return outcome === "FAILURE" ? "Con error" : outcome === "SUCCESS" ? "Correcta" : "Pendiente";
}

const CATEGORY_LABELS: Record<string, string> = {
  accesos: "Accesos",
  catalogos: "Catálogos",
  campos: "Campos",
  configuracion: "Configuración",
};

export function categoryLabel(category: string): string {
  return CATEGORY_LABELS[category] ?? "Otra";
}

const ROLE_LABELS: Record<string, string> = { SUPER_ADMIN: "Super administrador", ADMIN: "Administrador", EDITOR: "Editor", VIEWER: "Lector" };

export function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? role;
}

export type PeriodKind = "month" | "7d" | "30d" | "custom";

export const PERIOD_OPTIONS: readonly { value: PeriodKind; label: string }[] = [
  { value: "month", label: "Mes actual" },
  { value: "7d", label: "Últimos 7 días" },
  { value: "30d", label: "Últimos 30 días" },
  { value: "custom", label: "Personalizado" },
];

export const DEFAULT_PERIOD: PeriodKind = "month";

// Consulta de /analytics. Personalizado sin las dos fechas no se envia (el selector avisa antes de pedir).
export function analyticsQuery(kind: PeriodKind, start: string, end: string): string | null {
  if (kind !== "custom") {
    return `period=${kind}`;
  }

  return start && end ? `period=custom&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}` : null;
}

export function customRangeProblem(start: string, end: string, today: string): string | null {
  if (!start || !end) {
    return "Elige la fecha inicial y la final.";
  }

  if (start > end) {
    return "La fecha inicial no puede ser posterior a la final.";
  }

  if (end > today) {
    return "La fecha final no puede ser futura.";
  }

  const days = (Date.parse(end) - Date.parse(start)) / 86_400_000 + 1;

  return days > 366 ? "El periodo no puede superar un año." : null;
}

// «2026-12-05» -> «5 dic». Sin pasar por Date local: la fecha ya es del calendario de la organizacion.
const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

export function dayLabel(iso: string): string {
  const [, month, day] = iso.split("-");
  const name = MONTHS[Number(month) - 1];

  return name ? `${Number(day)} ${name}` : iso;
}

export function dateTimeLabel(iso: string | null): string {
  if (!iso) {
    return NOT_AVAILABLE;
  }

  const date = new Date(iso);

  return Number.isNaN(date.getTime()) ? NOT_AVAILABLE : date.toLocaleString("es-MX", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

// Limite superior «redondo» del eje (1, 2, 5 x 10^n): las barras comparan contra una escala legible. Sin datos, 1 (nunca division entre cero).
export function niceMax(value: number): number {
  if (!(value > 0)) {
    return 1;
  }

  const magnitude = 10 ** Math.floor(Math.log10(value));
  const fraction = value / magnitude;
  const step = fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 5 ? 5 : 10;

  return step * magnitude;
}

// Ancho porcentual de una barra; un total no calculable no tiene barra.
export function barPercent(value: number | null, max: number): number {
  if (value === null || max <= 0) {
    return 0;
  }

  return Math.max(0, Math.min(100, (value / max) * 100));
}

// Catalogo favorito o frecuente sin repetirse: el favorito gana. Defensa del cliente; el backend ya los entrega separados.
export function dedupeFrequent<T extends { catalogo_id: string }>(favorites: readonly T[], frequent: readonly T[]): T[] {
  const taken = new Set(favorites.map((item) => item.catalogo_id));

  return frequent.filter((item) => !taken.has(item.catalogo_id));
}

// Fecha de hoy en el calendario de la organizacion (America/Hermosillo): el limite de un periodo personalizado.
export function todayInZone(now: Date = new Date(), zone = "America/Hermosillo"): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

// Resumen de organizacion: el recuadro de catalogos muestra los primeros cinco del listado, en SU orden (sin reordenar ni volver a consultar); el total sale del mismo listado.
export const SUMMARY_CATALOG_LIMIT = 5;

export function catalogsToShow<T>(catalogs: readonly T[]): T[] {
  return catalogs.slice(0, SUMMARY_CATALOG_LIMIT);
}

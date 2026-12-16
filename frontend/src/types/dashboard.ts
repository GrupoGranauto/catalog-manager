// Respuestas de GET /organizations/{id}/dashboard, /analytics y /favorites. Un valor `null` significa «no se pudo calcular»: nunca se sustituye por 0.

export interface DashboardCard {
  catalogo_id: string;
  nombre: string;
  descripcion: string | null;
  registros: number | null;
  modificado: string | null;
  disponible: boolean;
}

// Ultima modificacion efectivamente completada (nunca un intento fallido). `operacion`: altas | cambios | bajas | importaciones.
export interface DashboardModification {
  catalogo_id: string;
  catalogo: string;
  operacion: string;
  responsable: string | null;
  fecha: string | null;
}

export interface DashboardActivityItem {
  accion: string;
  resultado: string;
  fecha: string | null;
  catalogo: string | null;
  usuario: string | null;
}

export interface DashboardAdministration {
  catalogos_inactivos: number;
  usuarios: { activos: number | null; inactivos: number | null };
  solicitudes: { catalogos: number | null; usuarios: number | null };
  errores: { total: number | null; dias: number };
  actividad: DashboardActivityItem[];
}

export interface DashboardOverview {
  organizacion_id: string;
  rol: string;
  // Momento (ISO, UTC) en que se calcularon los indicadores.
  actualizado: string;
  indicadores: {
    catalogos_disponibles: number;
    catalogos_activos: number;
    registros: number | null;
  };
  favoritos: DashboardCard[];
  frecuentes: DashboardCard[];
  ultimas_modificaciones: DashboardModification[];
  favoritos_disponibles: boolean;
  administracion?: DashboardAdministration;
}

export interface GeneralOrganization {
  organizacion_id: string;
  nombre: string;
  catalogos: number;
  registros: number | null;
}

export interface GeneralAdministration {
  catalogos_inactivos: number;
  usuarios: { activos: number | null; inactivos: number | null };
  solicitudes: { catalogos: number | null; usuarios: number | null };
  errores: { total: number | null; dias: number };
}

// GET /dashboard/overview: indicadores consolidados de todas las organizaciones autorizadas. `administracion` solo llega a ADMIN y SUPER_ADMIN.
export interface GeneralOverview {
  actualizado: string;
  indicadores: {
    organizaciones: number;
    catalogos_disponibles: number;
    catalogos_activos: number;
    registros: number | null;
  };
  organizaciones: GeneralOrganization[];
  administracion?: GeneralAdministration;
}

export interface AnalyticsPeriod {
  tipo: "month" | "7d" | "30d" | "custom";
  desde: string;
  hasta: string;
  zona: string;
}

export interface RecordsDay {
  dia: string;
  altas: number;
  cambios: number;
  bajas: number;
  importaciones: number;
  total: number;
}

export interface AnalyticsAdministration {
  actividad_registros: RecordsDay[];
  actividad_administrativa: {
    por_dia: { dia: string; total: number }[];
    por_categoria: { categoria: string; total: number }[];
  };
  errores: {
    total: number;
    por_dia: { dia: string; total: number }[];
    por_accion: { accion: string; total: number }[];
  };
  usuarios: { rol: string; activos: number; inactivos: number }[];
}

export interface Analytics {
  periodo: AnalyticsPeriod;
  tiene_metricas_temporales: boolean;
  distribucion_registros: { catalogo_id: string; nombre: string; registros: number | null }[];
  administracion?: AnalyticsAdministration;
}

export interface FavoritesResponse {
  disponible: boolean;
  favoritos: string[];
}

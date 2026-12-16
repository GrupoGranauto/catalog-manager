// Tipo de catalogo (normal | objetivos). Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/services/catalog_type.py: el backend es la autoridad (valida el tipo, rechaza objetivos con imagenes y objetivos desde un archivo); aqui solo se decide que mostrar.
// El tipo se elige al CREAR el catalogo y es inmutable en la v1: ninguna pantalla ofrece cambiarlo despues, solo lo muestra como informacion.

export const CATALOG_TYPES = ["normal", "objetivos"] as const;

export type CatalogType = (typeof CATALOG_TYPES)[number];

export const DEFAULT_CATALOG_TYPE: CatalogType = "normal";

export const CATALOG_TYPE_LABELS: Record<CatalogType, string> = {
  normal: "Normal",
  objetivos: "Objetivos",
};

// Ayuda breve de cada tipo. Nombres amigables (Texto, Fecha, Decimal): el tipo de BigQuery no es el texto principal.
export const CATALOG_TYPE_HELP: Record<CatalogType, string> = {
  normal: "Catálogo general sin requisitos estructurales mínimos.",
  objetivos: "Requiere al menos un campo de Texto, uno de Fecha y uno Decimal antes de crear la tabla.",
};

export const MSG_OBJECTIVES_NO_IMAGES = "Los catálogos de objetivos no admiten imágenes.";
export const MSG_IMPORT_ONLY_NORMAL = "Crear un catálogo desde un archivo siempre genera un catálogo normal.";
export const MSG_TYPE_IMMUTABLE = "El tipo de catálogo se elige al crearlo y no se puede cambiar.";

// Tipo EFECTIVO de una fila de metadata: un catalogo sin valor (metadata anterior) o con un valor desconocido es normal.
export function catalogTypeOf(catalog: { tipo_catalogo?: string | null } | null | undefined): CatalogType {
  const value = typeof catalog?.tipo_catalogo === "string" ? catalog.tipo_catalogo.trim().toLowerCase() : "";

  return (CATALOG_TYPES as readonly string[]).includes(value) ? (value as CatalogType) : DEFAULT_CATALOG_TYPE;
}

export function isObjectivesCatalog(catalog: { tipo_catalogo?: string | null } | null | undefined): boolean {
  return catalogTypeOf(catalog) === "objetivos";
}

// Crear desde un archivo es SIEMPRE un catalogo normal (D6): con un archivo adjunto el tipo efectivo es normal aunque se hubiera elegido objetivos antes.
export function effectiveCreationType(selected: CatalogType, hasFile: boolean): CatalogType {
  return hasFile ? "normal" : selected;
}

// Los catalogos de objetivos no admiten imagenes (D4).
export function imagesAllowed(type: CatalogType): boolean {
  return type !== "objetivos";
}

// Cuerpo de POST /catalogs. El tipo viaja siempre (normal por omision) y un catalogo de objetivos nunca lleva imagenes ni carpeta.
export function buildCreateCatalogPayload(input: {
  organizationId: string;
  nombre: string;
  descripcion: string;
  tablaBigquery: string;
  type: CatalogType;
  permiteImagenes: boolean;
  campoNombreImagen: string | null;
  carpetaImagenes: string;
  // Dataset destino elegido entre las opciones del backend (nunca el proyecto: lo deriva el servidor de la organizacion). Ausente = el servidor usa el default de la organizacion.
  datasetBigquery?: string | null;
  // Modo de vigencia (dimension independiente del tipo): solo viaja cuando es historico; un catalogo actual se crea exactamente como antes.
  modoVigencia?: "actual" | "historico";
  // «Conservar registros dados de baja» (solo normal con vigencia actual) e historico automatico (ambos nombres de campo). Solo viajan cuando aplican.
  conservaBajas?: boolean;
  historicoAuto?: { campoFechaInicio: string; campoDisparador: string };
}): Record<string, unknown> {
  const images = imagesAllowed(input.type) && input.permiteImagenes;

  return {
    organizacion_id: input.organizationId,
    nombre: input.nombre,
    descripcion: input.descripcion,
    tabla_bigquery: input.tablaBigquery,
    tipo_catalogo: input.type,
    permite_imagenes: images,
    campo_nombre_imagen: images ? input.campoNombreImagen : null,
    ...(images ? { carpeta_imagenes: input.carpetaImagenes } : {}),
    ...(input.datasetBigquery ? { dataset_bigquery: input.datasetBigquery } : {}),
    ...(input.modoVigencia === "historico" ? { modo_vigencia: "historico" } : {}),
    ...(input.conservaBajas && input.type === "normal" && input.modoVigencia !== "historico" ? { conserva_bajas: true } : {}),
    ...(input.modoVigencia === "historico" && input.historicoAuto?.campoFechaInicio && input.historicoAuto.campoDisparador
      ? { historico_auto: { campo_fecha_inicio: input.historicoAuto.campoFechaInicio, campo_disparador: input.historicoAuto.campoDisparador } }
      : {}),
  };
}

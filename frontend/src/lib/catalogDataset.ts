// Dataset destino de un catalogo (Paso F-C de "Dataset configurable por catalogo"; ver docs/catalog-datasets.md). Modulo puro (sin React ni imports con alias) para probarlo con `npm test`.
//
// El backend es la autoridad. Contrato real (backend/app/routes/organizations.py `list_catalog_datasets`, catalog_dataset_service.py):
//   GET /organizations/{id}/catalog-datasets -> 200 { project: string, datasets: [{ dataset: string, is_default: boolean }] }   (el default primero)
//                                             -> 403 sin permiso (detail texto) | 409 { detail: { code: "CATALOG_DATASET_NOT_AVAILABLE", message } } sin opciones validas
//   POST /catalogs  (JSON `dataset_bigquery`)  y  POST /catalogs/import-file (FormData `dataset_bigquery`)  -> 400 CATALOG_DATASET_INVALID | _NOT_ALLOWED | _NOT_FOUND, 409 _NOT_AVAILABLE.
// El PROYECTO nunca se envia: se deriva de la organizacion en el servidor. El usuario nunca escribe un dataset: solo elige uno de las opciones cargadas.
// El dataset es inmutable despues de crear el catalogo: ninguna pantalla lo edita.

export const CODE_DATASET_INVALID = "CATALOG_DATASET_INVALID";
export const CODE_DATASET_NOT_ALLOWED = "CATALOG_DATASET_NOT_ALLOWED";
export const CODE_DATASET_NOT_FOUND = "CATALOG_DATASET_NOT_FOUND";
export const CODE_DATASET_NOT_AVAILABLE = "CATALOG_DATASET_NOT_AVAILABLE";
export const CODE_DATASET_IMMUTABLE = "CATALOG_DATASET_IMMUTABLE";

export const MSG_DATASET_LOADING = "Cargando destinos disponibles...";
export const MSG_DATASET_NOT_AVAILABLE = "No hay datasets disponibles para esta organización.";
export const MSG_DATASET_NOT_AVAILABLE_HINT = "Contacta a un administrador para configurar un destino.";
export const MSG_DATASET_NOT_ALLOWED = "El dataset seleccionado ya no está permitido.";
export const MSG_DATASET_NOT_FOUND = "El dataset seleccionado ya no está disponible.";
export const MSG_DATASET_INVALID = "No se pudo usar el dataset por un problema de configuración. Recarga los destinos e inténtalo de nuevo.";
export const MSG_DATASET_FORBIDDEN = "No tienes permiso para ver los destinos de esta organización.";
export const MSG_DATASET_LOAD_FAILED = "No se pudieron cargar los destinos disponibles.";
export const MSG_DATASET_ASSIGNED = "Dataset asignado a esta organización";
export const MSG_DATASET_CHOOSE = "Selecciona el dataset donde se creará la tabla.";
export const MSG_DATASET_IMMUTABLE = "El dataset se elige al crear el catálogo y no se puede cambiar.";

export interface DatasetOption {
  dataset: string;
  is_default: boolean;
}

export type DatasetStatus = "loading" | "ready" | "empty" | "forbidden" | "error";

export interface DatasetState {
  // Organizacion a la que pertenece este estado: una respuesta de OTRA organizacion (peticion vieja) se ignora.
  organizationId: string;
  status: DatasetStatus;
  project: string;
  options: DatasetOption[];
  // Dataset elegido; siempre sale de `options` (o null). Nunca un valor libre.
  selected: string | null;
  message: string | null;
}

export type DatasetAction =
  | { type: "load"; organizationId: string; requireChoice?: boolean }
  | { type: "loaded"; organizationId: string; status: number; body: unknown; requireChoice?: boolean }
  | { type: "failed"; organizationId: string; message?: string }
  | { type: "select"; organizationId: string; dataset: string };

export function initialDatasetState(organizationId: string): DatasetState {
  return { organizationId, status: "loading", project: "", options: [], selected: null, message: null };
}

function detailOf(body: unknown): unknown {
  return typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;
}

export function errorCodeOf(body: unknown): string | null {
  const detail = detailOf(body);

  if (typeof detail === "object" && detail !== null && !Array.isArray(detail)) {
    const code = (detail as { code?: unknown }).code;

    return typeof code === "string" ? code : null;
  }

  return null;
}

// Seleccion inicial. Un solo dataset: ese. Varios: el que el backend marca `is_default` (no se deduce por nombre); si no llega ninguno NO se elige uno arbitrario.
// `requireChoice` (tras un rechazo del servidor) no vuelve a elegir por el usuario cuando hay varios.
export function initialSelection(options: DatasetOption[], requireChoice = false): string | null {
  if (options.length === 1) {
    return options[0].dataset;
  }

  if (requireChoice) {
    return null;
  }

  const defaults = options.filter((option) => option.is_default);

  return defaults.length === 1 ? defaults[0].dataset : null;
}

function validOptions(value: unknown): DatasetOption[] | null {
  if (!Array.isArray(value)) {
    return null;
  }

  const options: DatasetOption[] = [];

  for (const item of value) {
    const dataset = typeof item === "object" && item !== null ? (item as { dataset?: unknown }).dataset : undefined;

    if (typeof dataset !== "string" || dataset === "") {
      return null;
    }

    options.push({ dataset, is_default: (item as { is_default?: unknown }).is_default === true });
  }

  return options;
}

// Estado resultante de la respuesta de GET /organizations/{id}/catalog-datasets. Cualquier forma inesperada es un error (nunca un dataset inventado ni un fallback del cliente).
export function stateFromResponse(organizationId: string, status: number, body: unknown, requireChoice = false): DatasetState {
  const base = initialDatasetState(organizationId);

  if (status === 403) {
    return { ...base, status: "forbidden", message: MSG_DATASET_FORBIDDEN };
  }

  if (errorCodeOf(body) === CODE_DATASET_NOT_AVAILABLE) {
    return { ...base, status: "empty", message: MSG_DATASET_NOT_AVAILABLE };
  }

  if (status !== 200 || typeof body !== "object" || body === null) {
    return { ...base, status: "error", message: MSG_DATASET_LOAD_FAILED };
  }

  const options = validOptions((body as { datasets?: unknown }).datasets);
  const project = (body as { project?: unknown }).project;

  if (options === null || typeof project !== "string" || project === "") {
    return { ...base, status: "error", message: MSG_DATASET_LOAD_FAILED };
  }

  if (options.length === 0) {
    return { ...base, status: "empty", message: MSG_DATASET_NOT_AVAILABLE };
  }

  return { ...base, status: "ready", project, options, selected: initialSelection(options, requireChoice) };
}

// Reductor puro del estado de opciones. Una accion de OTRA organizacion (peticion vieja o cambio de organizacion) se ignora: nunca se conserva un dataset de otra organizacion.
export function datasetReducer(state: DatasetState, action: DatasetAction): DatasetState {
  if (action.type === "load") {
    return initialDatasetState(action.organizationId);
  }

  if (action.organizationId !== state.organizationId) {
    return state;
  }

  if (action.type === "loaded") {
    return stateFromResponse(action.organizationId, action.status, action.body, action.requireChoice);
  }

  if (action.type === "failed") {
    return { ...initialDatasetState(action.organizationId), status: "error", message: action.message ?? MSG_DATASET_LOAD_FAILED };
  }

  // select: solo un dataset que venga de las opciones cargadas.
  if (state.status !== "ready" || !state.options.some((option) => option.dataset === action.dataset)) {
    return state;
  }

  return { ...state, selected: action.dataset };
}

// Puede enviarse el formulario: opciones listas Y un dataset elegido que pertenece a ellas.
export function canSubmitDataset(state: DatasetState): boolean {
  return state.status === "ready" && state.selected !== null && state.options.some((option) => option.dataset === state.selected);
}

// Un solo dataset se muestra fijo/deshabilitado (D10).
export function isFixedDataset(state: DatasetState): boolean {
  return state.status === "ready" && state.options.length === 1;
}

export interface DatasetFailure {
  code: string;
  message: string;
  // true = recargar las opciones (el destino cambio en el servidor); no se reintenta la creacion ni se elige otro dataset en silencio.
  reload: boolean;
  // true = se muestra junto al selector; false = error general de configuracion.
  atSelector: boolean;
}

// Rechazo del servidor al crear/importar por el dataset. `null` si no es un error de dataset (se maneja como siempre). Se mapea por CODIGO, nunca por el texto.
export function datasetFailure(body: unknown): DatasetFailure | null {
  const code = errorCodeOf(body);

  switch (code) {
    case CODE_DATASET_NOT_ALLOWED:
      return { code, message: MSG_DATASET_NOT_ALLOWED, reload: true, atSelector: true };
    case CODE_DATASET_NOT_FOUND:
      return { code, message: MSG_DATASET_NOT_FOUND, reload: true, atSelector: true };
    case CODE_DATASET_NOT_AVAILABLE:
      return { code, message: MSG_DATASET_NOT_AVAILABLE, reload: true, atSelector: true };
    case CODE_DATASET_INVALID:
      return { code, message: MSG_DATASET_INVALID, reload: false, atSelector: false };
    case CODE_DATASET_IMMUTABLE:
      return { code, message: MSG_DATASET_IMMUTABLE, reload: false, atSelector: false };
    default:
      return null;
  }
}

export function datasetOptionsPath(organizationId: string): string {
  return `/organizations/${encodeURIComponent(organizationId)}/catalog-datasets`;
}

// FormData de import-file: el dataset elegido viaja explicito (el default cargado se envia, no se deja al servidor). Nunca el proyecto.
export function appendDataset(form: FormData, selected: string | null): void {
  if (selected) {
    form.append("dataset_bigquery", selected);
  }
}

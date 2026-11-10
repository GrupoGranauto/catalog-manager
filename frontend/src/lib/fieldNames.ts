// Nombres de campos NUEVOS: la regla del frontend. Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/utils/sql_identifiers.py (A-29, docs/nombres-campos-seguros.md): el BACKEND es la fuente de verdad y rechaza igual una peticion directa. Aqui solo se repite
// la regla para avisar antes de enviar. Una prueba (fieldNames.test.mjs) lee el codigo del backend y compara la expresion y las listas, para detectar si alguna vez divergen.
//
//   - ASCII, empieza con una letra, luego letras, digitos o guion bajo, maximo 64 caracteres (sin espacios, guiones, acentos ni simbolos: no se "sanean", se rechazan);
//   - duplicados y reservados se comparan SIN distinguir mayusculas (BigQuery tampoco las distingue);
//   - no pueden coincidir con las columnas internas de Catalog Manager ni con pseudocolumnas de BigQuery.
// Los campos LEGACY ya existentes (que pueden llevar guion) se listan y se editan, pero ese patron no se puede volver a crear.

export const FIELD_NAME_MAX_LENGTH = 64;

// Misma expresion que `FIELD_NAME` del backend (se compara con fullmatch).
export const FIELD_NAME_SOURCE = "[A-Za-z][A-Za-z0-9_]{0,63}";

const FIELD_NAME = new RegExp(`^(?:${FIELD_NAME_SOURCE})$`);

// Columnas fisicas que Catalog Manager crea en TODA tabla de catalogo y pseudocolumnas de BigQuery. En mayusculas (la comparacion es sin distinguir mayusculas).
export const INTERNAL_COLUMNS = ["REGISTRO_ID", "FECHA_CREACION", "FECHA_ACTUALIZACION", "CREADO_POR", "ACTUALIZADO_POR"] as const;

export const BIGQUERY_PSEUDOCOLUMNS = [
  "_PARTITIONTIME",
  "_PARTITIONDATE",
  "_TABLE_SUFFIX",
  "_FILE_NAME",
  "_ROW_TIMESTAMP",
  "_CHANGE_TYPE",
  "_CHANGE_SEQUENCE_NUMBER",
  "_CHANGE_TIMESTAMP",
] as const;

const RESERVED: ReadonlySet<string> = new Set([...INTERNAL_COLUMNS, ...BIGQUERY_PSEUDOCOLUMNS]);

export const MSG_NAME_REQUIRED = "Escribe el nombre del campo.";
export const MSG_NAME_SPACES = "El nombre interno no puede contener espacios.";
export const MSG_NAME_START = "El nombre interno debe empezar con una letra.";
export const MSG_NAME_LENGTH = `El nombre interno no puede pasar de ${FIELD_NAME_MAX_LENGTH} caracteres.`;
export const MSG_NAME_CHARS = "Usa solo letras sin acentos, números y guion bajo.";
export const MSG_NAME_RESERVED = "Este nombre está reservado por el sistema. Elige otro.";
export const MSG_NAME_DUPLICATE_DRAFT = "Este nombre se repite en otro campo de la lista.";
export const MSG_NAME_DUPLICATE_EXISTING = "Ya existe un campo con este nombre en el catálogo.";

// Forma de comparar duplicados y reservados (sin distinguir mayusculas, como BigQuery).
export const canonicalName = (name: string): string => name.trim().toUpperCase();

export const isReservedName = (name: string): boolean => RESERVED.has(canonicalName(name));

// Lo que el formulario manda es el nombre sin espacios en los extremos; la regla se evalua sobre ese valor. null = el nombre es valido (formato y no reservado).
export function nameProblem(raw: string): string | null {
  const name = raw.trim();

  if (name === "") {
    return MSG_NAME_REQUIRED;
  }

  if (!FIELD_NAME.test(name)) {
    if (/\s/.test(name)) {
      return MSG_NAME_SPACES;
    }

    if (/^[0-9_-]/.test(name)) {
      return MSG_NAME_START;
    }

    if (name.length > FIELD_NAME_MAX_LENGTH && /^[A-Za-z][A-Za-z0-9_]*$/.test(name)) {
      return MSG_NAME_LENGTH;
    }

    return MSG_NAME_CHARS;
  }

  return isReservedName(name) ? MSG_NAME_RESERVED : null;
}

// --- errores del servidor asociados a un control --------------------------------------------------------------------------

export type ServerErrorField = "nombre" | "tipo";

export interface MappedServerError {
  error: string;
  errorField?: ServerErrorField;
}

// Mensajes con los que el backend rechaza el NOMBRE (400/409): formato, reservado, duplicado y columna fisica existente. Se reconocen por su texto (el cuerpo solo trae `detail`).
const NAME_ERRORS = [
  /el nombre del campo no es v[aá]lido/i,
  /nombre del campo est[aá] reservado/i,
  /ya existe un campo con el nombre/i,
  /columna con ese nombre/i,
];

const TYPE_ERRORS = [/tipo no soportado/i];

// Asocia un 400/409 del backend al control que lo causa. Lo que no se puede asociar claramente queda como error del campo (se muestra completo, sin ocultar el mensaje real).
export function mapServerError(status: number | undefined, detail: string): MappedServerError {
  if (status === 400 || status === 409) {
    if (NAME_ERRORS.some((pattern) => pattern.test(detail))) {
      return { error: detail, errorField: "nombre" };
    }

    if (TYPE_ERRORS.some((pattern) => pattern.test(detail))) {
      return { error: detail, errorField: "tipo" };
    }
  }

  return { error: detail };
}

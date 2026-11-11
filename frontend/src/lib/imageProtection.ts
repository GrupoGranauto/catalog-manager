// Campos de un catalogo con imagenes que NO se pueden eliminar. Espejo de `check_field_removal` del backend (image_integrity.py), que sigue siendo la autoridad: aqui solo se decide
// si se dibuja la accion Eliminar; una llamada directa al endpoint sigue recibiendo 409.
//
//   - ultimo campo IMAGEN activo           -> image_field_required
//   - campo configurado como nombre de imagen -> image_name_field_required
//
// Con varios campos IMAGEN activos se puede eliminar uno (menos el de nombre de imagen). Sin `permite_imagenes` no se protege nada.

// Catalogo de OBJETIVOS: el unico STRING / DATE / NUMERIC normal y activo tambien esta protegido (`objective_required_field`). Esa regla vive en lib/objectiveProtection.ts (espejo de
// objective_integrity.py), que combina ambos motivos; este modulo solo conoce las imagenes y NO importa nada con alias (lo carga node directamente en las pruebas).

export type ImageProtection = "image_field_required" | "image_name_field_required";

export type DeleteProtection = ImageProtection | "objective_required_field";

interface CatalogImageConfig {
  permite_imagenes?: boolean | null;
  campo_nombre_imagen?: string | null;
  tipo_catalogo?: string | null;
}

interface ProtectableField {
  campo_id: string;
  nombre_campo: string;
  tipo: string;
  activo?: boolean;
  calculado?: boolean;
  calculo?: unknown;
}

const isImage = (field: ProtectableField) => field.tipo.toUpperCase() === "IMAGEN";

export function deleteProtection(catalog: CatalogImageConfig | null | undefined, fields: ProtectableField[], field: ProtectableField): ImageProtection | null {
  if (!catalog?.permite_imagenes) {
    return null;
  }

  const active = fields.filter((item) => item.activo !== false);
  const target = active.find((item) => item.campo_id === field.campo_id);

  if (!target) {
    return null;
  }

  if (isImage(target) && !active.some((item) => item.campo_id !== target.campo_id && isImage(item))) {
    return "image_field_required";
  }

  const naming = (catalog.campo_nombre_imagen ?? "").trim().toUpperCase();

  if (naming && target.nombre_campo.trim().toUpperCase() === naming) {
    return "image_name_field_required";
  }

  return null;
}

export function isDeleteProtected(catalog: CatalogImageConfig | null | undefined, fields: ProtectableField[], field: ProtectableField): boolean {
  return deleteProtection(catalog, fields, field) !== null;
}

// --- representacion visual de la proteccion ---------------------------------------------------------------------------------------

// Lo que la interfaz necesita para SENALAR un campo protegido. `requiredType` es opcional: hoy solo el campo de imagen lo tiene; otros requisitos del catalogo (objetivos) podran usarlo
// sin cambiar el componente. No agrega ninguna regla: solo describe la proteccion que `deleteProtection` ya calcula.
export interface FieldProtection {
  reason: DeleteProtection;
  message: string;
  requiredType?: string;
}

export const PROTECTION_MESSAGES: Record<ImageProtection, string> = {
  image_field_required: "Es el único campo de imagen del catálogo: se necesita mientras el catálogo permita imágenes.",
  image_name_field_required: "Es el campo que da nombre a las imágenes del catálogo.",
};

// Proteccion por IMAGENES (el comportamiento de siempre). Para la proteccion completa de una pantalla (imagenes + objetivos) usa `combinedFieldProtection` de lib/objectiveProtection.ts.
export function fieldProtection(catalog: CatalogImageConfig | null | undefined, fields: ProtectableField[], field: ProtectableField): FieldProtection | null {
  const reason = deleteProtection(catalog, fields, field);

  if (reason === null) {
    return null;
  }

  return { reason, message: PROTECTION_MESSAGES[reason], ...(reason === "image_field_required" ? { requiredType: "IMAGEN" } : {}) };
}

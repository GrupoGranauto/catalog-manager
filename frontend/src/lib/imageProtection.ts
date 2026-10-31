// Campos de un catalogo con imagenes que NO se pueden eliminar. Espejo de `check_field_removal` del backend (image_integrity.py), que sigue siendo la autoridad: aqui solo se decide
// si se dibuja la accion Eliminar; una llamada directa al endpoint sigue recibiendo 409.
//
//   - ultimo campo IMAGEN activo           -> image_field_required
//   - campo configurado como nombre de imagen -> image_name_field_required
//
// Con varios campos IMAGEN activos se puede eliminar uno (menos el de nombre de imagen). Sin `permite_imagenes` no se protege nada.

export type DeleteProtection = "image_field_required" | "image_name_field_required";

interface CatalogImageConfig {
  permite_imagenes?: boolean | null;
  campo_nombre_imagen?: string | null;
}

interface ProtectableField {
  campo_id: string;
  nombre_campo: string;
  tipo: string;
  activo?: boolean;
}

const isImage = (field: ProtectableField) => field.tipo.toUpperCase() === "IMAGEN";

export function deleteProtection(catalog: CatalogImageConfig | null | undefined, fields: ProtectableField[], field: ProtectableField): DeleteProtection | null {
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

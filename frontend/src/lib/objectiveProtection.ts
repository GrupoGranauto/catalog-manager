// Proteccion de un campo en la pantalla: imagenes (imageProtection.ts) + catalogo de OBJETIVOS. Modulo puro (sin React) para probarlo con `npm test`.
//
// En un catalogo de objetivos el UNICO STRING / DATE / NUMERIC normal y activo esta protegido: no se puede eliminar ni cambiar a un tipo que deje el requisito en cero. Es una condicion DERIVADA
// del estado actual (no una bandera del campo): con dos DATE ninguno lo esta; al quedar uno, ese pasa a estarlo. Los calculados, los inactivos y los demas tipos no cuentan. El backend
// (objective_integrity.py / objective_rules.py) es la autoridad y rechaza igual con 409 OBJECTIVE_REQUIRED_FIELD; aqui solo se anticipa para la interfaz.
import { isObjectivesCatalog } from "@/lib/catalogType";
import { deleteProtection, PROTECTION_MESSAGES, type FieldProtection } from "@/lib/imageProtection";
import { uniqueRequiredFields } from "@/lib/objectiveRequirements";
import { requiredTypeName } from "@/lib/structureErrors";

interface ProtectionCatalog {
  permite_imagenes?: boolean | null;
  campo_nombre_imagen?: string | null;
  tipo_catalogo?: string | null;
}

interface ProtectionField {
  campo_id: string;
  nombre_campo: string;
  tipo: string;
  activo?: boolean;
  calculado?: boolean;
  calculo?: unknown;
}

// Tipo requerido (STRING / DATE / NUMERIC) que este campo sostiene HOY en un catalogo de objetivos, o null.
export function objectiveRequiredType(catalog: ProtectionCatalog | null | undefined, fields: ProtectionField[], field: ProtectionField): string | null {
  if (!isObjectivesCatalog(catalog)) {
    return null;
  }

  return uniqueRequiredFields(fields).get(field.campo_id) ?? null;
}

export const objectiveProtectionMessage = (requiredType: string) => `Es el único campo ${requiredTypeName(requiredType)} requerido por un catálogo de objetivos.`;

// Proteccion con TODOS los motivos que coincidan (hoy imagenes y objetivos no pueden coincidir: objetivos no admite imagenes; si algun dia coincidieran, los mensajes se unen).
export function combinedFieldProtection(catalog: ProtectionCatalog | null | undefined, fields: ProtectionField[], field: ProtectionField): FieldProtection | null {
  const image = deleteProtection(catalog, fields, field);
  const objective = objectiveRequiredType(catalog, fields, field);

  if (image === null && objective === null) {
    return null;
  }

  const messages = [...(image !== null ? [PROTECTION_MESSAGES[image]] : []), ...(objective !== null ? [objectiveProtectionMessage(objective)] : [])];
  const requiredType = image === "image_field_required" ? "IMAGEN" : objective ?? undefined;

  return { reason: image ?? "objective_required_field", message: messages.join(" "), ...(requiredType ? { requiredType } : {}) };
}

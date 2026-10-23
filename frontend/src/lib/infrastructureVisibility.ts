// Metadata de infraestructura (proyecto/dataset/tabla de BigQuery, rutas del FTPS, almacenamiento de imagenes).
//
// El BACKEND decide quien la recibe (docs/visibilidad-infraestructura.md): para VIEWER y EDITOR esos campos estan AUSENTES de la respuesta. Este modulo NO
// comprueba roles: la interfaz solo dibuja lo que llego (presencia del campo). Un campo ausente no se renderiza (ni siquiera oculto con CSS).
//
// Modulo puro (sin React) para probarlo con `npm test`.

export const TECHNICAL_FIELDS = [
  "proyecto_bigquery",
  "dataset_catalogos",
  "dataset_bigquery",
  "tabla_bigquery",
  "ruta_ftp_base",
  "url_publica_base",
  "ruta_imagenes",
  "url_publica_imagenes",
  "storage_id",
  "storage_config",
  "logo_ruta",
  "borrado_solicitado_por",
] as const;

// Campos tecnicos presentes (en cualquier nivel) de una respuesta de la API.
export function technicalFieldsIn(value: unknown): string[] {
  const found = new Set<string>();

  const visit = (node: unknown) => {
    if (Array.isArray(node)) {
      node.forEach(visit);
    } else if (typeof node === "object" && node !== null) {
      for (const [key, child] of Object.entries(node)) {
        if ((TECHNICAL_FIELDS as readonly string[]).includes(key)) {
          found.add(key);
        }

        visit(child);
      }
    }
  };

  visit(value);

  return [...found].sort();
}

// Hay metadata tecnica si el backend la envio. No es una comprobacion de rol: es la presencia del dato.
export function hasTechnicalMetadata(value: object): boolean {
  return technicalFieldsIn(value).length > 0;
}

export function isPresent<T>(value: T | undefined): value is T {
  return value !== undefined;
}

// Perfil propio: logica pura (sin red ni React). La validacion que manda es la del backend; esto solo evita envios inutiles.

export interface MyProfile {
  available: boolean;
  email: string;
  nombre: string;
  nombre_usuario: string | null;
  telefono: string | null;
  puesto: string | null;
  organizaciones: string[];
  // Identificador de la fotografia actual (cambia con cada una). La imagen se pide aparte, con el token.
  foto_version: string | null;
  foto_restaurable_hasta: string | null;
  ultima_organizacion_id: string | null;
  opciones: { cambio_correo: boolean; cambio_telefono: boolean; cambio_contrasena: boolean };
  // Solo en el navegador: `blob:` de la fotografia actual.
  foto?: string | null;
}

export const PHOTO_ACCEPT = "image/png";
export const MAX_PHOTO_BYTES = 1024 * 1024;
export const MSG_INVALID_PHOTO = "La fotografía debe ser PNG de máximo 1024 KB.";
export const PHOTO_HINT = "PNG de máximo 1024 KB";

export function photoProblem(file: { type: string; size: number }): string | null {
  return file.type === PHOTO_ACCEPT && file.size > 0 && file.size <= MAX_PHOTO_BYTES ? null : MSG_INVALID_PHOTO;
}

// La CSP solo admite `'self'` y `blob:` en imagenes: la vista previa `data:` se convierte a Blob en el navegador (sin peticiones).
export function dataUrlToBlob(dataUrl: string): Blob | null {
  const match = /^data:image\/png;base64,([A-Za-z0-9+/]+={0,2})$/.exec(dataUrl);

  if (!match) {
    return null;
  }

  const binary = atob(match[1]);
  const bytes = new Uint8Array(binary.length);

  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }

  return new Blob([bytes], { type: "image/png" });
}

const urls = new Map<string, string>();
const KEPT_URLS = 4;

// Un `blob:` ya creado (la foto guardada) se usa tal cual; una vista previa `data:` se convierte.
export function photoUrl(value: string | null | undefined): string | null {
  if (!value) {
    return null;
  }

  if (value.startsWith("blob:")) {
    return value;
  }

  const known = urls.get(value);

  if (known) {
    return known;
  }

  const blob = dataUrlToBlob(value);

  if (!blob) {
    return null;
  }

  const url = URL.createObjectURL(blob);
  urls.set(value, url);

  // Solo se conservan las ultimas: las anteriores se liberan.
  for (const [key, stored] of urls) {
    if (urls.size <= KEPT_URLS) {
      break;
    }

    URL.revokeObjectURL(stored);
    urls.delete(key);
  }

  return url;
}

export function readAsDataUrl(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();

    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error(MSG_INVALID_PHOTO));
    reader.readAsDataURL(file);
  });
}

// La ultima organizacion utilizada va primero; el resto conserva su orden. Nunca agrega organizaciones que no vinieran en la lista.
export function lastOrganizationFirst<T extends { organizacion_id: string }>(organizations: readonly T[], lastId: string | null | undefined): T[] {
  const last = organizations.filter((organization) => organization.organizacion_id === lastId);

  return last.length === 0 ? [...organizations] : [...last, ...organizations.filter((organization) => organization.organizacion_id !== lastId)];
}

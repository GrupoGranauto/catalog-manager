// Logo por organizacion (docs/logos-organizacion.md). Modulo puro (sin React) para probarlo con `npm test`.
//
// El navegador NUNCA recibe la ruta del archivo: pide GET /organizations/{id}/logo con el token (authFetch) y obtiene los BYTES de la imagen. Una etiqueta <img src="https://backend/...">
// no enviaria el Bearer token, asi que el logo se descarga como Blob y se muestra con una URL de objeto (URL.createObjectURL), que se revoca al dejar de usarla.
//
// Cache: en memoria, por organizacion y solo durante la sesion de la pestana (nunca en almacenamiento persistente del navegador). Se guarda el Blob, no la URL de objeto: cada pantalla crea la suya y la revoca. Al
// cambiar o quitar el logo se invalida. Un fallo del logo NUNCA es un fallo de la plataforma: cualquier error devuelve null y la interfaz usa el logo general.

export const DEFAULT_LOGO_ALT = "Catalog Manager";

export const LOGO_MAX_BYTES = 2 * 1024 * 1024;
export const LOGO_ACCEPT = ".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp";
export const LOGO_EXTENSIONS = [".png", ".jpg", ".jpeg", ".webp"] as const;

// Evento de ventana: el logo de una organizacion cambio (subido o quitado). Los componentes que lo muestran vuelven a pedirlo.
export const LOGO_CHANGED_EVENT = "organization-logo-changed";

export const MSG_LOGO_FORMAT = "Formato no permitido. Usa PNG, JPG o WEBP.";
export const MSG_LOGO_SIZE = "El logo supera el límite de 2 MB.";

export type LogoFetcher = (url: string) => Promise<Pick<Response, "ok" | "status" | "blob">>;

export function logoUrl(apiUrl: string, organizationId: string): string {
  return `${apiUrl}/organizations/${encodeURIComponent(organizationId)}/logo`;
}

// Validacion previa al envio (la del backend sigue siendo la que manda: firma real, dimensiones, 2 MB).
export function validateLogoFile(file: { name: string; size: number }): string | null {
  const name = file.name.toLowerCase();

  if (!LOGO_EXTENSIONS.some((extension) => name.endsWith(extension))) {
    return MSG_LOGO_FORMAT;
  }

  return file.size > LOGO_MAX_BYTES ? MSG_LOGO_SIZE : null;
}

// --- Cache de sesion (Blob por organizacion) -----------------------------------------------------------------------------------------------

const cache = new Map<string, Promise<Blob | null>>();

async function download(apiUrl: string, organizationId: string, fetcher: LogoFetcher): Promise<{ blob: Blob | null; cacheable: boolean }> {
  try {
    const response = await fetcher(logoUrl(apiUrl, organizationId));

    if (response.ok) {
      const blob = await response.blob();

      return blob.size > 0 && blob.type.startsWith("image/") ? { blob, cacheable: true } : { blob: null, cacheable: false };
    }

    // 404 (sin logo o archivo ausente) es un resultado estable; 403/503/5xx pueden ser transitorios y se reintentan en la siguiente navegacion.
    return { blob: null, cacheable: response.status === 404 };
  } catch {
    return { blob: null, cacheable: false };
  }
}

// Blob del logo de la organizacion, o null (sin logo, sin acceso, FTPS caido, red caida...). Nunca lanza.
export function loadOrganizationLogo(apiUrl: string, organizationId: string, fetcher: LogoFetcher): Promise<Blob | null> {
  const known = cache.get(organizationId);

  if (known) {
    return known;
  }

  const pending = download(apiUrl, organizationId, fetcher).then(({ blob, cacheable }) => {
    if (!cacheable && cache.get(organizationId) === pending) {
      cache.delete(organizationId);
    }

    return blob;
  });

  cache.set(organizationId, pending);

  return pending;
}

export function invalidateOrganizationLogo(organizationId: string): void {
  cache.delete(organizationId);
}

export function clearOrganizationLogos(): void {
  cache.clear();
  changed.clear();
}

// --- ¿Hay algo que pedir? ----------------------------------------------------------------------------------------------------------------

// Altas y bajas hechas en esta pestaña: mandan sobre el `tiene_logo` de una lista leída antes del cambio.
const changed = new Map<string, boolean>();

export function rememberLogoState(organizationId: string, hasLogo: boolean): void {
  changed.set(organizationId, hasLogo);
}

// `hasLogo` es el `tiene_logo` de GET /organizations: false = no se pide; ausente (API anterior) = se pide como siempre; null = la lista aún no llega, se espera.
export function shouldRequestLogo(organizationId: string, hasLogo?: boolean | null): boolean {
  const known = changed.get(organizationId) ?? hasLogo;

  return known !== false && known !== null;
}

export function hasCachedLogo(organizationId: string): boolean {
  return cache.has(organizationId);
}

// --- URL de objeto con liberacion explicita --------------------------------------------------------------------------------------------------

export interface ObjectUrlApi {
  createObjectURL: (blob: Blob) => string;
  revokeObjectURL: (url: string) => void;
}

export interface BoundLogo {
  url: string;
  release: () => void;
}

// Crea la URL de objeto de un Blob; `release()` la revoca (una sola vez, aunque se llame varias).
export function bindLogoObjectUrl(blob: Blob, api: ObjectUrlApi = URL): BoundLogo {
  const url = api.createObjectURL(blob);
  let released = false;

  return {
    url,
    release: () => {
      if (!released) {
        released = true;
        api.revokeObjectURL(url);
      }
    },
  };
}

export type BrandLogo = { kind: "default" } | { kind: "organization"; organizationId: string; url: string };

// Que logo se dibuja: sin organizacion o sin logo (o con error) -> el general; organizacion con logo -> el suyo.
export function resolveBrandLogo(organizationId: string | null, logo: { organizationId: string; url: string } | null): BrandLogo {
  if (!organizationId || !logo || logo.organizationId !== organizationId) {
    return { kind: "default" };
  }

  return { kind: "organization", organizationId, url: logo.url };
}

// Avisa a los componentes abiertos de que el logo de una organizacion cambio (invalida antes la cache).
export function announceLogoChanged(organizationId: string, target?: { dispatchEvent: (event: Event) => boolean }): void {
  invalidateOrganizationLogo(organizationId);
  (target ?? window).dispatchEvent(new CustomEvent(LOGO_CHANGED_EVENT, { detail: { organizationId } }));
}

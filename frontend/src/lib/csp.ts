// A-14: Content Security Policy y cabeceras de seguridad del frontend.
//
// Modulo puro (sin imports) para poder probarlo con `node --test` (ver tests/csp.test.mjs) y
// usarlo desde `src/proxy.ts` (CSP con nonce por peticion) y `next.config.ts` (cabeceras fijas).
// Detalle y justificacion de cada origen: docs/headers-seguridad.md.

export type CspOptions = {
  nonce: string;
  isDev: boolean;
  // NEXT_PUBLIC_API_URL: origen del backend FastAPI (se incrusta al compilar).
  apiUrl?: string;
  // NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: dominio del iframe/popup de Firebase Auth.
  authDomain?: string;
  // Acceso por telefono encendido (NEXT_PUBLIC_AUTH_METHODS): Firebase exige el widget reCAPTCHA.
  phoneAuth?: boolean;
  // NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL: solo se admite con isDev y si es de este equipo.
  authEmulatorUrl?: string;
};

// Origenes del widget reCAPTCHA (solo con phoneAuth). El script lo carga la app y 'strict-dynamic' lo cubre.
export const RECAPTCHA_FRAMES = ["https://www.google.com/recaptcha/", "https://recaptcha.google.com/recaptcha/"];
export const RECAPTCHA_CONNECT = ["https://www.google.com/recaptcha/"];

export const DEFAULT_API_URL = "http://127.0.0.1:8000";

// sha256 (base64) de la cadena exacta `color:transparent`; tests/csp.test.mjs lo recalcula.
export const NEXT_IMAGE_STYLE_ATTR_HASH = "sha256-zlqnbDt84zf1iSefLU/ImC54isoprH/MRiVZGskwexk=";

// Firebase Auth (signInWithPopup + renovacion de token) solo usa estas dos APIs; son las mismas
// a las que se restringio la API key en A-13.
export const FIREBASE_AUTH_APIS = [
  "https://identitytoolkit.googleapis.com",
  "https://securetoken.googleapis.com",
];

/** Origen (esquema + host + puerto) de una URL, o null si no es http(s) valida. */
export function originOf(value: string | undefined): string | null {
  if (!value) return null;

  try {
    const url = new URL(value);

    return url.protocol === "http:" || url.protocol === "https:" ? url.origin : null;
  } catch {
    return null;
  }
}

export function buildCsp({ nonce, isDev, apiUrl, authDomain, phoneAuth, authEmulatorUrl }: CspOptions): string {
  // Una URL ausente o invalida cae al valor local (nunca a un comodin).
  const api = originOf(apiUrl) ?? originOf(DEFAULT_API_URL);
  const authOrigin = authDomain ? originOf(`https://${authDomain}`) : null;

  const emulator = isDev && /^http:\/\/(127\.0\.0\.1|localhost):\d{2,5}$/.test(authEmulatorUrl ?? "") ? [authEmulatorUrl as string] : [];
  const connect = ["'self'", ...emulator, ...(api ? [api] : []), ...FIREBASE_AUTH_APIS, ...(phoneAuth ? RECAPTCHA_CONNECT : [])];
  const frames = [...emulator, ...(authOrigin ? [authOrigin] : []), ...(phoneAuth ? RECAPTCHA_FRAMES : [])];

  const directives: string[] = [
    "default-src 'self'",
    // Scripts: solo los de la app (con nonce) y los que ellos carguen ('strict-dynamic', p. ej.
    // el cargador de Firebase Auth). Nunca 'unsafe-inline'. 'unsafe-eval' SOLO en desarrollo:
    // React lo usa para reconstruir pilas de error en `next dev`; no se usa en produccion.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${isDev ? " 'unsafe-eval'" : ""}`,
    // Estilos: Tailwind se compila a archivos .css propios. En desarrollo, Next inyecta <style>
    // en linea (HMR), por eso solo ahi se permite 'unsafe-inline'.
    `style-src 'self' ${isDev ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    // next/image escribe style="color:transparent" en el HTML de cada <Image>. Un nonce no aplica a
    // atributos, asi que se permite SOLO ese valor exacto por hash (no 'unsafe-inline').
    ...(isDev ? [] : [`style-src-attr 'unsafe-hashes' '${NEXT_IMAGE_STYLE_ATTR_HASH}'`]),
    // blob: = vista previa local de la imagen elegida (UploadZone).
    "img-src 'self' blob:",
    "font-src 'self'",
    `connect-src ${connect.join(" ")}${isDev ? " ws://localhost:* ws://127.0.0.1:*" : ""}`,
    // Iframe de Firebase Auth en el authDomain (signInWithPopup). Sin comodines.
    frames.length > 0 ? `frame-src ${frames.join(" ")}` : "frame-src 'none'",
    "object-src 'none'",
    "media-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ];

  // Solo cuando el backend tambien es https (despliegue real). En local el backend es http y
  // `upgrade-insecure-requests` romperia las llamadas a http://127.0.0.1.
  if (!isDev && api?.startsWith("https://")) {
    directives.push("upgrade-insecure-requests");
  }

  return directives.join("; ");
}

export type Header = { key: string; value: string };

// Permisos del navegador que Catalog Manager no usa: se desactivan para la pagina y sus iframes.
export const PERMISSIONS_POLICY = [
  "accelerometer=()",
  "bluetooth=()",
  "camera=()",
  "geolocation=()",
  "gyroscope=()",
  "magnetometer=()",
  "microphone=()",
  "midi=()",
  "payment=()",
  "serial=()",
  "usb=()",
].join(", ");

// HSTS: solo produccion y sin includeSubDomains/preload (dominio definitivo aun desconocido).
// Valor inicial corto (1 semana); subirlo cuando el despliegue HTTPS este validado.
export const HSTS_MAX_AGE_SECONDS = 604800;

/** Cabeceras fijas (next.config.ts). La CSP va aparte (proxy.ts) porque lleva nonce. */
export function staticSecurityHeaders({ isProd }: { isProd: boolean }): Header[] {
  const headers: Header[] = [
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    { key: "Permissions-Policy", value: PERMISSIONS_POLICY },
    // Redundante con frame-ancestors 'none'; se conserva por navegadores antiguos.
    { key: "X-Frame-Options", value: "DENY" },
  ];

  if (isProd) {
    headers.push({
      key: "Strict-Transport-Security",
      value: `max-age=${HSTS_MAX_AGE_SECONDS}`,
    });
  }

  return headers;
}

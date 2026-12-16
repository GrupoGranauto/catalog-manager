// A-21: valida que el frontend no mezcle entornos (p. ej. un frontend DEV apuntando al backend de PROD).
// Es una ayuda contra errores de configuracion, NO una barrera de seguridad: la seguridad real esta en el
// backend (entorno + guardias de recursos) y en GCP. Modulo puro (sin dependencias) para poder probarlo
// con `npm test`; next.config.ts lo ejecuta al compilar / arrancar.

export type AppEnvironment = "development" | "production";

// Mismos valores que lib/authEmulator.ts (este modulo lo carga next.config.ts y se mantiene sin imports; tests/authEmulator.test.mjs los compara).
const DEMO_FIREBASE_PROJECT = "demo-catalog-manager-qa";
const LOCAL_EMULATOR = /^http:\/\/(127\.0\.0\.1|localhost):\d{2,5}$/;

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1", "0.0.0.0"]);

// URLs de backend DEV desplegadas (Cloud Run DEV). Hoy no existe ninguna: DEV usa el backend local.
// Cuando exista, se agrega aqui su origen exacto (no se infiere por el nombre).
export const DEV_API_ORIGINS: readonly string[] = [];

function parseUrl(raw: string | undefined): URL | null {
  try {
    return raw ? new URL(raw) : null;
  } catch {
    return null;
  }
}

function isLocal(url: URL): boolean {
  return LOCAL_HOSTS.has(url.hostname.toLowerCase());
}

export function checkAppEnvironment(env: Record<string, string | undefined>): string[] {
  const problems: string[] = [];
  const api = parseUrl(env.NEXT_PUBLIC_API_URL);
  const declared = env.NEXT_PUBLIC_APP_ENV?.trim().toLowerCase();

  if (declared !== undefined && declared !== "development" && declared !== "production") {
    problems.push("NEXT_PUBLIC_APP_ENV debe ser 'development' o 'production'");
  }

  if (!api) {
    problems.push("NEXT_PUBLIC_API_URL no es una URL valida");
  }

  // Sin NEXT_PUBLIC_APP_ENV solo se admite el backend local (se asume development); jamas se asume production.
  const appEnv: AppEnvironment | undefined =
    declared === "development" || declared === "production"
      ? declared
      : api && isLocal(api)
        ? "development"
        : undefined;

  if (!appEnv && api) {
    problems.push("NEXT_PUBLIC_APP_ENV es obligatorio cuando NEXT_PUBLIC_API_URL no es local");
  }

  if (api && appEnv === "development" && !isLocal(api) && !DEV_API_ORIGINS.includes(api.origin)) {
    problems.push(`development no puede apuntar a un backend que no sea local ni DEV (${api.origin})`);
  }

  if (api && appEnv === "production") {
    if (isLocal(api)) problems.push("production no puede apuntar a un backend local");
    if (api.protocol !== "https:") problems.push("production exige un backend https");
    if (DEV_API_ORIGINS.includes(api.origin)) problems.push("production no puede apuntar a un backend DEV");
  }

  const projectId = env.NEXT_PUBLIC_FIREBASE_PROJECT_ID?.trim();
  const authDomain = env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN?.trim();

  // Proyecto de Firebase exclusivo de QA (mismo patron que el backend): jamas en production.
  if (appEnv === "production" && projectId && /^catalog-manager-qa(-[a-z0-9]{1,10})?$/.test(projectId)) {
    problems.push("production no puede usar el proyecto Firebase de QA");
  }

  // Emulador de Firebase: solo development, proyecto demo-catalog-manager-qa y servidor local; y un proyecto demo-* no funciona sin el.
  const emulatorUrl = env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL?.trim();
  const demoProject = projectId?.startsWith("demo-") ?? false;

  if (emulatorUrl || demoProject) {
    if (appEnv !== "development") problems.push("el emulador de Firebase solo es valido en development");
    else if (!emulatorUrl || !LOCAL_EMULATOR.test(emulatorUrl) || projectId !== DEMO_FIREBASE_PROJECT) {
      problems.push(`el emulador de Firebase exige NEXT_PUBLIC_FIREBASE_PROJECT_ID=${DEMO_FIREBASE_PROJECT} y una URL local (http://127.0.0.1:puerto)`);
    }
  }

  if (projectId && authDomain && !authDomain.toLowerCase().startsWith(`${projectId.toLowerCase()}.`)) {
    problems.push("NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN no corresponde a NEXT_PUBLIC_FIREBASE_PROJECT_ID");
  }

  return problems;
}

export function assertAppEnvironment(env: Record<string, string | undefined>): void {
  const problems = checkAppEnvironment(env);

  if (problems.length > 0) {
    throw new Error(`Configuracion de entorno del frontend no valida: ${problems.join("; ")}`);
  }
}

// Metodos de acceso que la pantalla OFRECE. Google es el principal y el unico por omision; los demas se encienden con NEXT_PUBLIC_AUTH_METHODS
// ("google,microsoft,password,phone") despues de habilitarlos en Firebase y en el backend (AUTH_SIGN_IN_PROVIDERS). El backend es quien decide.

export type AuthMethods = { microsoft: boolean; password: boolean; phone: boolean };

export function parseAuthMethods(value: string | undefined): AuthMethods {
  const items = new Set((value ?? "").split(",").map((item) => item.trim().toLowerCase()));

  return { microsoft: items.has("microsoft"), password: items.has("password"), phone: items.has("phone") };
}

export const AUTH_METHODS = parseAuthMethods(process.env.NEXT_PUBLIC_AUTH_METHODS);

export const MSG_BAD_LOGIN = "Usuario o contraseña incorrectos.";

// Formato internacional que pide Firebase para SMS; sin lada de pais se asume Mexico (+52).
export function toE164(value: string): string | null {
  const digits = value.replace(/[^\d+]/g, "");
  const full = digits.startsWith("+") ? digits : digits.length === 10 ? `+52${digits}` : "";

  return /^\+\d{8,15}$/.test(full) ? full : null;
}

// Mensajes propios para los errores de Firebase mas comunes (nunca se muestra el texto crudo del proveedor).
export function authErrorMessage(error: unknown): string {
  const code = typeof error === "object" && error !== null && "code" in error ? String((error as { code: unknown }).code) : "";
  const known: Record<string, string> = {
    "auth/invalid-credential": MSG_BAD_LOGIN,
    "auth/wrong-password": MSG_BAD_LOGIN,
    "auth/user-not-found": MSG_BAD_LOGIN,
    "auth/too-many-requests": "Demasiados intentos. Espera unos minutos.",
    "auth/account-exists-with-different-credential": "Esa cuenta ya entra con otro método. Inicia sesión con él y vincula el nuevo desde «Mi perfil».",
    "auth/credential-already-in-use": "Ese método ya pertenece a otra cuenta.",
    "auth/provider-already-linked": "Ese método ya está vinculado.",
    "auth/invalid-verification-code": "El código no es correcto.",
    "auth/code-expired": "El código venció. Solicita otro.",
    "auth/invalid-phone-number": "El teléfono no es válido.",
    "auth/requires-recent-login": "Por seguridad, cierra sesión, vuelve a entrar e inténtalo de nuevo.",
    "auth/operation-not-allowed": "Este método de acceso todavía no está habilitado.",
    "auth/popup-closed-by-user": "Se cerró la ventana antes de terminar.",
  };

  return known[code] ?? "No se pudo completar la operación. Inténtalo de nuevo.";
}

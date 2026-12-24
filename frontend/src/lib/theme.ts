// Tema de la interfaz (claro/oscuro/sistema). Módulo puro (sin React) para probarlo con `npm test`.
//
// Es una preferencia de cada PERSONA en este navegador: vive en localStorage (una clave por usuario) y en el atributo data-theme de <html>. No es de la organización, no va a BigQuery ni a
// ningún endpoint; conservarla entre dispositivos necesita una columna y su migración (pendiente). El claro es el predeterminado: prefers-color-scheme solo cuenta si se elige «Sistema».

export const THEME_KEY = "catalog-manager-theme";            // ultima preferencia aplicada en este navegador: la lee el arranque, antes de saber quien entra
export const THEME_CHANGED_EVENT = "catalog-manager-theme-changed";
export const PREFERENCE_ATTRIBUTE = "data-theme-preference";
export const DARK_QUERY = "(prefers-color-scheme: dark)";

export type Theme = "light" | "dark" | "system";

export const THEMES: readonly Theme[] = ["light", "dark", "system"];

export const userThemeKey = (userId: string) => `${THEME_KEY}:${userId}`;

export function parseTheme(value: string | null | undefined): Theme {
  return value === "dark" || value === "system" ? value : "light";
}

// Preferencia con la que entra una persona. La suya manda. Sin ninguna guardada solo hereda la que ya se ve si en este navegador todavía nadie tiene preferencia propia (la anterior a
// «una clave por persona»); si ya la tiene alguien, empieza en claro: lo que eligió otra persona no se le asigna.
export function initialPreference(saved: string | null, someoneHasOne: boolean, visible: Theme): Theme {
  if (saved !== null) {
    return parseTheme(saved);
  }

  return someoneHasOne ? "light" : visible;
}

export function resolveTheme(preference: Theme, prefersDark: boolean): "light" | "dark" {
  return preference === "system" ? (prefersDark ? "dark" : "light") : preference;
}

export interface ThemeEnv {
  root: { setAttribute: (name: string, value: string) => void };
  storage: { setItem: (key: string, value: string) => void } | null;
  notify: () => void;
  prefersDark?: boolean;
  userId?: string | null;
}

// Cambia el tema: atributos de <html> (lo que se ve y lo elegido), localStorage (lo que se recuerda) y aviso a quien lo muestra. Nada de red ni de la organización.
export function applyTheme(next: Theme, env: ThemeEnv): void {
  env.root.setAttribute("data-theme", resolveTheme(next, env.prefersDark === true));
  env.root.setAttribute(PREFERENCE_ATTRIBUTE, next);

  try {
    env.storage?.setItem(THEME_KEY, next);

    if (env.userId) {
      env.storage?.setItem(userThemeKey(env.userId), next);
    }
  } catch {
    // Sin almacenamiento el tema vale para esta sesión.
  }

  env.notify();
}

// Se ejecuta en <head> ANTES de pintar (con el nonce de la CSP): aplica el tema guardado para que al recargar en oscuro no haya un destello blanco.
// Cualquier fallo (almacenamiento bloqueado) deja el claro.
export const THEME_BOOTSTRAP_SCRIPT = `try{var p=localStorage.getItem(${JSON.stringify(THEME_KEY)});if(p!=="dark"&&p!=="system")p="light";var d=p==="system"?window.matchMedia(${JSON.stringify(DARK_QUERY)}).matches:p==="dark";document.documentElement.setAttribute("data-theme",d?"dark":"light");document.documentElement.setAttribute(${JSON.stringify(PREFERENCE_ATTRIBUTE)},p)}catch(e){document.documentElement.setAttribute("data-theme","light")}`;

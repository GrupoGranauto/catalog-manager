// Tema de la interfaz (claro/oscuro). Módulo puro (sin React) para probarlo con `npm test`.
//
// Es una preferencia del NAVEGADOR/usuario: vive solo en localStorage y en el atributo data-theme de <html>. No es de la organización, no va a BigQuery ni a ningún endpoint.
// El claro es el predeterminado: no se consulta prefers-color-scheme.

export const THEME_KEY = "catalog-manager-theme";
export const THEME_CHANGED_EVENT = "catalog-manager-theme-changed";

export type Theme = "light" | "dark";

export const THEMES: readonly Theme[] = ["light", "dark"];

export function parseTheme(value: string | null | undefined): Theme {
  return value === "dark" ? "dark" : "light";
}

export interface ThemeEnv {
  root: { setAttribute: (name: string, value: string) => void };
  storage: { setItem: (key: string, value: string) => void } | null;
  notify: () => void;
}

// Cambia el tema: atributo de <html> (lo que se ve), localStorage (lo que se recuerda) y aviso a quien lo muestra. Nada de red ni de la organización.
export function applyTheme(next: Theme, env: ThemeEnv): void {
  env.root.setAttribute("data-theme", next);

  try {
    env.storage?.setItem(THEME_KEY, next);
  } catch {
    // Sin almacenamiento el tema vale para esta sesión.
  }

  env.notify();
}

// Se ejecuta en <head> ANTES de pintar (con el nonce de la CSP): aplica el tema guardado para que al recargar en oscuro no haya un destello blanco.
// Cualquier fallo (almacenamiento bloqueado) deja el claro.
export const THEME_BOOTSTRAP_SCRIPT = `try{var t=localStorage.getItem(${JSON.stringify(THEME_KEY)});document.documentElement.setAttribute("data-theme",t==="dark"?"dark":"light")}catch(e){document.documentElement.setAttribute("data-theme","light")}`;

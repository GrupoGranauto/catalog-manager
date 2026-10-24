"use client";

import { useCallback, useSyncExternalStore } from "react";

import { THEME_CHANGED_EVENT, applyTheme, parseTheme, type Theme } from "@/lib/theme";

function subscribe(onChange: () => void) {
  window.addEventListener(THEME_CHANGED_EVENT, onChange);
  window.addEventListener("storage", onChange);

  return () => {
    window.removeEventListener(THEME_CHANGED_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

// La fuente de verdad en pantalla es el atributo de <html> (lo pone el script de arranque antes de pintar); el servidor siempre asume «claro».
function readTheme(): Theme {
  return parseTheme(document.documentElement.getAttribute("data-theme"));
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function useTheme(): { theme: Theme; setTheme: (theme: Theme) => void } {
  const theme = useSyncExternalStore(subscribe, readTheme, () => "light" as Theme);

  const setTheme = useCallback((next: Theme) => {
    applyTheme(next, {
      root: document.documentElement,
      storage: storage(),
      notify: () => window.dispatchEvent(new Event(THEME_CHANGED_EVENT)),
    });
  }, []);

  return { theme, setTheme };
}

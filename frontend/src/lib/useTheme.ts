"use client";

import { useCallback, useEffect, useSyncExternalStore } from "react";

import { useAuth } from "@/context/AuthContext";
import { DARK_QUERY, PREFERENCE_ATTRIBUTE, THEME_CHANGED_EVENT, applyTheme, initialPreference, parseTheme, resolveTheme, userThemeKey, type Theme } from "@/lib/theme";

function subscribe(onChange: () => void) {
  window.addEventListener(THEME_CHANGED_EVENT, onChange);
  window.addEventListener("storage", onChange);

  return () => {
    window.removeEventListener(THEME_CHANGED_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

// La fuente de verdad en pantalla son los atributos de <html> (los pone el script de arranque antes de pintar); el servidor siempre asume «claro».
function readPreference(): Theme {
  return parseTheme(document.documentElement.getAttribute(PREFERENCE_ATTRIBUTE));
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function apply(next: Theme, userId: string | null) {
  applyTheme(next, {
    root: document.documentElement,
    storage: storage(),
    prefersDark: window.matchMedia(DARK_QUERY).matches,
    userId,
    notify: () => window.dispatchEvent(new Event(THEME_CHANGED_EVENT)),
  });
}

export function useTheme(): { theme: Theme; setTheme: (theme: Theme) => void } {
  const theme = useSyncExternalStore(subscribe, readPreference, () => "light" as Theme);
  const { user } = useAuth();
  const userId = user?.uid ?? null;

  const setTheme = useCallback((next: Theme) => apply(next, userId), [userId]);

  return { theme, setTheme };
}

// Al entrar una persona se aplica SU preferencia (ver initialPreference en lib/theme); con «Sistema» se sigue el cambio del sistema operativo.
export function useThemeSync(): void {
  const { user } = useAuth();
  const userId = user?.uid ?? null;

  useEffect(() => {
    if (!userId) {
      return;
    }

    let saved: string | null = null;
    let someoneHasOne = false;

    try {
      const store = storage();

      saved = store?.getItem(userThemeKey(userId)) ?? null;
      someoneHasOne = store !== null && Object.keys(store).some((key) => key.startsWith(userThemeKey("")));
    } catch {
      // Sin almacenamiento se conserva lo que ya se ve.
    }

    apply(initialPreference(saved, someoneHasOne, readPreference()), userId);
  }, [userId]);

  useEffect(() => {
    const query = window.matchMedia(DARK_QUERY);

    function follow() {
      if (readPreference() === "system") {
        document.documentElement.setAttribute("data-theme", resolveTheme("system", query.matches));
      }
    }

    query.addEventListener("change", follow);

    return () => query.removeEventListener("change", follow);
  }, []);
}

"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface ShellContextValue {
  // organizacion_id -> nombre, tomado de GET /organizations (ya existente)
  organizationNames: Record<string, string>;
  // Nombres que las páginas ya conocen (p. ej. el catálogo) para las migas.
  labels: Record<string, string>;
  setLabel: (key: string, label: string) => void;
}

const ShellContext = createContext<ShellContextValue>({
  organizationNames: {},
  labels: {},
  setLabel: () => {},
});

export function ShellProvider({
  children,
  needsOrganizations,
}: {
  children: ReactNode;
  needsOrganizations: boolean;
}) {
  const { user } = useAuth();

  const [organizationNames, setOrganizationNames] = useState<
    Record<string, string>
  >({});
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [loaded, setLoaded] = useState(false);

  // Una sola lectura del endpoint existente GET /organizations, solo cuando
  // se está dentro de una organización, para poder mostrar su nombre real.
  useEffect(() => {
    if (!user || !needsOrganizations || loaded) {
      return;
    }

    let cancelled = false;

    (async () => {
      try {
        const response = await authFetch(`${API_URL}/organizations`);

        if (!response.ok) {
          return;
        }

        const body = (await response.json()) as {
          data: { organizacion_id: string; nombre: string }[];
        };

        if (!cancelled) {
          setOrganizationNames(
            Object.fromEntries(
              body.data.map((o) => [o.organizacion_id, o.nombre])
            )
          );
          setLoaded(true);
        }
      } catch {
        // Sin nombre se muestra el texto genérico; no es un error de usuario.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [user, needsOrganizations, loaded]);

  const setLabel = useCallback((key: string, label: string) => {
    setLabels((current) =>
      current[key] === label ? current : { ...current, [key]: label }
    );
  }, []);

  const value = useMemo(
    () => ({ organizationNames, labels, setLabel }),
    [organizationNames, labels, setLabel]
  );

  return <ShellContext.Provider value={value}>{children}</ShellContext.Provider>;
}

export function useShell() {
  return useContext(ShellContext);
}

// Las páginas que ya conocen un nombre (p. ej. el catálogo) lo registran aquí
// para que aparezca en las migas de pan, sin pedirlo otra vez al backend.
export function BreadcrumbLabel({
  labelKey,
  label,
}: {
  labelKey: string;
  label: string;
}) {
  const { setLabel } = useShell();

  useEffect(() => {
    setLabel(labelKey, label);
  }, [labelKey, label, setLabel]);

  return null;
}

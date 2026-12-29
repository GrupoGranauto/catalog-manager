"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";
import { canSeeDeletionRequests } from "@/lib/deletionRequestsBadge";
import { sessionSignature } from "@/lib/navigation";
import type { OrganizationColors } from "@/lib/orgColors";
import {
  ORGANIZATIONS_CHANGED_EVENT,
  toSidebarCatalogs,
  type SidebarCatalog,
} from "@/lib/sidebarMenu";
import { useDeletionRequestsCount } from "@/lib/useDeletionRequestsCount";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

function sameCatalogs(
  a: SidebarCatalog[] | undefined,
  b: SidebarCatalog[]
): boolean {
  return (
    a !== undefined &&
    a.length === b.length &&
    a.every(
      (item, index) =>
        item.catalogo_id === b[index].catalogo_id &&
        item.nombre === b[index].nombre
    )
  );
}

interface ShellContextValue {
  // organizacion_id -> nombre, tomado de GET /organizations (ya existente)
  organizationNames: Record<string, string>;
  // organizacion_id -> colores del icono (del mismo GET /organizations); el menú contraído los usa para su avatar.
  organizationColors: Record<string, OrganizationColors>;
  // organizacion_id -> tiene_logo (del mismo GET /organizations; undefined con una API anterior). null = la lectura aún no termina.
  organizationLogos: Record<string, boolean | undefined> | null;
  // Nombres que las páginas ya conocen (p. ej. el catálogo) para las migas.
  labels: Record<string, string>;
  setLabel: (key: string, label: string) => void;
  // Catálogos activos por organización para el submenú del Sidebar (los publica la página de la organización o, si no, una lectura del mismo endpoint existente).
  catalogs: Record<string, SidebarCatalog[]>;
  setCatalogs: (organizationId: string, list: SidebarCatalog[]) => void;
  // Vuelve a leer los catálogos activos del MISMO endpoint existente y actualiza el submenú. Nunca lanza: un fallo deja la lista como estaba.
  refreshCatalogs: (organizationId: string) => Promise<void>;
  // Organizaciones con al menos un plan de objetivos visible para la persona: solo ellas muestran «Objetivos» en el menú.
  organizationPlans: Record<string, boolean>;
  // Lee la lista de planes (endpoint existente, ya filtrado por permisos). Nunca lanza: un fallo deja el menú como estaba.
  refreshPlans: (organizationId: string) => Promise<void>;
  // Solicitudes de borrado pendientes (solo SUPER_ADMIN; null = sin permiso o sin dato). UNA sola lectura compartida por el menu fijo y el cajon del menu.
  deletionRequestsCount: number | null;
  // Hueco de la barra superior donde el PageHeader de la página actual dibuja ruta, título, estado y descripción (encabezado compacto global). Vive mientras la página está montada.
  pageTitleSlot: HTMLElement | null;
  setPageTitleSlot: (element: HTMLElement | null) => void;
}

const ShellContext = createContext<ShellContextValue>({
  organizationNames: {},
  organizationColors: {},
  organizationLogos: null,
  labels: {},
  setLabel: () => {},
  catalogs: {},
  setCatalogs: () => {},
  refreshCatalogs: async () => {},
  organizationPlans: {},
  refreshPlans: async () => {},
  deletionRequestsCount: null,
  pageTitleSlot: null,
  setPageTitleSlot: () => {},
});

export function ShellProvider({ children }: { children: ReactNode }) {
  const { user, appUser } = useAuth();
  const deletionRequestsCount = useDeletionRequestsCount(canSeeDeletionRequests(appUser));

  const [organizationNames, setOrganizationNames] = useState<
    Record<string, string>
  >({});
  const [organizationColors, setOrganizationColors] = useState<
    Record<string, OrganizationColors>
  >({});
  const [organizationLogos, setOrganizationLogos] = useState<
    Record<string, boolean | undefined> | null
  >(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [loaded, setLoaded] = useState(false);

  // Una organización se creó o editó (colores, nombre...): se vuelve a leer GET /organizations una vez.
  useEffect(() => {
    function handleChanged() {
      setLoaded(false);
    }

    window.addEventListener(ORGANIZATIONS_CHANGED_EVENT, handleChanged);

    return () =>
      window.removeEventListener(ORGANIZATIONS_CHANGED_EVENT, handleChanged);
  }, []);

  // Cambiaron la persona o sus roles: las organizaciones autorizadas se vuelven a leer.
  const signature = sessionSignature(appUser);
  const [seenSignature, setSeenSignature] = useState(signature);

  if (signature !== seenSignature) {
    setSeenSignature(signature);
    setLoaded(false);
  }

  // Una sola lectura del endpoint existente GET /organizations: el menú muestra desde el inicio las organizaciones autorizadas.
  useEffect(() => {
    if (!user || loaded) {
      return;
    }

    let cancelled = false;

    (async () => {
      try {
        const response = await authFetch(`${API_URL}/organizations`);

        if (!response.ok) {
          // Sin lista no se sabe quién tiene logo: se pide como siempre.
          if (!cancelled) {
            setOrganizationLogos((current) => current ?? {});
          }

          return;
        }

        const body = (await response.json()) as {
          data: ({ organizacion_id: string; nombre: string; tiene_logo?: boolean } & OrganizationColors)[];
        };

        if (!cancelled) {
          setOrganizationNames(
            Object.fromEntries(
              body.data.map((o) => [o.organizacion_id, o.nombre])
            )
          );
          setOrganizationColors(
            Object.fromEntries(
              body.data.map((o) => [
                o.organizacion_id,
                {
                  color_icono_fondo: o.color_icono_fondo,
                  color_icono_texto: o.color_icono_texto,
                },
              ])
            )
          );
          setOrganizationLogos(
            Object.fromEntries(
              body.data.map((o) => [o.organizacion_id, o.tiene_logo])
            )
          );
          setLoaded(true);
        }
      } catch {
        // Sin nombre se muestra el texto genérico; no es un error de usuario.
        if (!cancelled) {
          setOrganizationLogos((current) => current ?? {});
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [user, loaded, seenSignature]);

  const setLabel = useCallback((key: string, label: string) => {
    setLabels((current) =>
      current[key] === label ? current : { ...current, [key]: label }
    );
  }, []);

  const [pageTitleSlot, setPageTitleSlot] = useState<HTMLElement | null>(null);

  const [catalogs, setCatalogsState] = useState<Record<string, SidebarCatalog[]>>({});

  const listedOrganizations = useRef(new Set<string>());

  const [organizationPlans, setOrganizationPlans] = useState<Record<string, boolean>>({});

  const refreshPlans = useCallback(async (organizationId: string) => {
    try {
      const response = await authFetch(`${API_URL}/objective-plans?organizacion_id=${encodeURIComponent(organizationId)}`);

      if (!response.ok) {
        return;
      }

      const body: unknown = await response.json();

      if (Array.isArray(body)) {
        setOrganizationPlans((current) => ({ ...current, [organizationId]: body.length > 0 }));
      }
    } catch {
      // Sin lectura el menú queda como estaba.
    }
  }, []);

  const setCatalogs = useCallback(
    (organizationId: string, list: SidebarCatalog[]) => {
      listedOrganizations.current.add(organizationId);
      setCatalogsState((current) =>
        sameCatalogs(current[organizationId], list)
          ? current
          : { ...current, [organizationId]: list }
      );
    },
    []
  );

  const refreshCatalogs = useCallback(
    async (organizationId: string) => {
      try {
        const response = await authFetch(
          `${API_URL}/catalogs?organization_id=${encodeURIComponent(organizationId)}&activo=true`
        );

        // Sin acceso ya a esa organización: sus catálogos dejan de listarse.
        if (response.status === 403 || response.status === 404) {
          setCatalogs(organizationId, []);
          return;
        }

        if (!response.ok) {
          return;
        }

        const body = (await response.json()) as {
          data?: { catalogo_id: string; nombre: string }[];
        };

        if (Array.isArray(body.data)) {
          setCatalogs(organizationId, toSidebarCatalogs(body.data));
        }
      } catch {
        // Sin lectura el submenú conserva su lista; se recupera en la siguiente carga normal.
      }
    },
    [setCatalogs]
  );

  // Al volver a comprobar la sesión se releen las listas ya mostradas: un catálogo retirado no se queda en el menú.
  const checkedUser = useRef(appUser);

  useEffect(() => {
    if (checkedUser.current === appUser) {
      return;
    }

    checkedUser.current = appUser;

    if (appUser) {
      listedOrganizations.current.forEach((organizationId) => void refreshCatalogs(organizationId));
    }
  }, [appUser, refreshCatalogs]);

  const value = useMemo(
    () => ({
      organizationNames,
      organizationColors,
      organizationLogos,
      labels,
      setLabel,
      catalogs,
      setCatalogs,
      refreshCatalogs,
      organizationPlans,
      refreshPlans,
      deletionRequestsCount,
      pageTitleSlot,
      setPageTitleSlot,
    }),
    [
      organizationNames,
      organizationColors,
      organizationLogos,
      labels,
      setLabel,
      catalogs,
      setCatalogs,
      refreshCatalogs,
      organizationPlans,
      refreshPlans,
      deletionRequestsCount,
      pageTitleSlot,
    ]
  );

  return <ShellContext.Provider value={value}>{children}</ShellContext.Provider>;
}

export function useShell() {
  return useContext(ShellContext);
}

// La página de la organización ya tiene los catálogos activos (los que el backend devuelve a este rol): los publica para el submenú del Sidebar sin pedirlos otra vez.
export function SidebarCatalogsSync({
  organizationId,
  catalogs,
}: {
  organizationId: string;
  catalogs: SidebarCatalog[];
}) {
  const { setCatalogs } = useShell();

  useEffect(() => {
    setCatalogs(organizationId, catalogs);
  }, [organizationId, catalogs, setCatalogs]);

  return null;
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

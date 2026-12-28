"use client";

import TooltipLayer from "@/components/ui/TooltipLayer";
import { X } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";

import { ConfigProvider } from "@/components/shell/ConfigDialog";
import EntryGate from "@/components/shell/EntryGate";
import RememberOrganization from "@/components/shell/RememberOrganization";
import SessionSync from "@/components/shell/SessionSync";
import Sidebar from "@/components/shell/Sidebar";
import { ShellProvider } from "@/components/shell/ShellContext";
import Topbar from "@/components/shell/Topbar";
import {
  SIDEBAR_COLLAPSED_EVENT,
  SIDEBAR_COLLAPSED_KEY,
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_EXPANDED_WIDTH,
  resolveCollapsed,
  serializeCollapsed,
} from "@/lib/sidebarMenu";

// Preferencia visual del menú (solo en este navegador; nada de backend). El snapshot del servidor es «expandido».
function subscribeCollapsed(onChange: () => void) {
  window.addEventListener("storage", onChange);
  window.addEventListener(SIDEBAR_COLLAPSED_EVENT, onChange);
  window.addEventListener("resize", onChange);                                  // sin preferencia guardada, el ancho decide (AI DS: colapsado de 1024 a 1279 px)

  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(SIDEBAR_COLLAPSED_EVENT, onChange);
    window.removeEventListener("resize", onChange);
  };
}

// Solo si el navegador bloquea el almacenamiento: el estado vive en memoria durante la sesión (null = sin elección: decide el ancho).
let memoryCollapsed: boolean | null = null;

function readCollapsed(): boolean {
  try {
    return resolveCollapsed(window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY), window.innerWidth);
  } catch {
    return memoryCollapsed ?? resolveCollapsed(null, window.innerWidth);
  }
}

export default function AppShell({ children }: { children: ReactNode }) {
  const [drawerOpen, setDrawerOpen] = useState(false);
  // El control que abrió el cajón (☰ del header): al cerrarlo el foco vuelve ahí. El cajón recibe el foco al abrirse.
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const drawerRef = useRef<HTMLElement | null>(null);
  const collapsed = useSyncExternalStore(subscribeCollapsed, readCollapsed, () => false);
  // La transición solo corre cuando la persona pulsa el control (no al cargar con el menú ya contraído).
  const [animate, setAnimate] = useState(false);

  function toggleCollapsed() {
    setAnimate(true);

    try {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, serializeCollapsed(!collapsed));
    } catch {
      memoryCollapsed = !collapsed;
    }

    window.dispatchEvent(new Event(SIDEBAR_COLLAPSED_EVENT));
  }

  function closeDrawer() {
    setDrawerOpen(false);
  }

  // Al cerrarse el cajón el foco vuelve al ☰ que lo abrió. Se hace DESPUÉS de renderizar (con el contenido ya sin `inert`): antes, el navegador rechazaría el foco.
  const wasDrawerOpen = useRef(false);

  useEffect(() => {
    if (drawerOpen) {
      wasDrawerOpen.current = true;

      return;
    }

    if (wasDrawerOpen.current) {
      wasDrawerOpen.current = false;
      menuButtonRef.current?.focus();
    }
  }, [drawerOpen]);

  // Cajón abierto: Escape cierra, Tab se queda dentro del cajón, el cuerpo no se desplaza y el foco entra al cajón. El contenido de atrás queda `inert` (no recibe clics ni foco).
  useEffect(() => {
    if (!drawerOpen) {
      return;
    }

    const root = document.documentElement;
    const drawer = drawerRef.current;

    root.classList.add("overflow-hidden");

    const focusable = () =>
      Array.from(drawer?.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])') ?? []);

    focusable()[0]?.focus();

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setDrawerOpen(false);

        return;
      }

      if (event.key !== "Tab") {
        return;
      }

      const items = focusable();

      if (items.length === 0) {
        return;
      }

      const first = items[0];
      const last = items[items.length - 1];

      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    window.addEventListener("keydown", handleKey);

    return () => {
      root.classList.remove("overflow-hidden");
      window.removeEventListener("keydown", handleKey);
    };
  }, [drawerOpen]);

  return (
    <ShellProvider>
      <ConfigProvider>
        <RememberOrganization />
        <SessionSync />

        {/* Primer elemento enfocable de la página (AI DS App Shell): aparece al recibir el foco y salta directo al contenido. */}
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:rounded-md focus:bg-primary focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-on-primary"
        >
          Saltar al contenido
        </a>

        <div className="flex min-h-screen">
          <aside
            id="app-sidebar"
            className={`sticky top-0 z-(--ai-z-sidebar) hidden h-screen shrink-0 lg:block ${
              collapsed ? SIDEBAR_COLLAPSED_WIDTH : SIDEBAR_EXPANDED_WIDTH
            } ${animate ? "transition-[width] duration-(--ai-duration-sidebar) ease-in-out" : ""}`}
          >
            <Sidebar collapsed={collapsed} />
          </aside>

          {drawerOpen && (
            <div className="fixed inset-0 z-50 lg:hidden" role="dialog" aria-modal="true" aria-label="Menú de navegación">
              <div className="absolute inset-0 bg-overlay" onClick={closeDrawer} />

              <aside ref={drawerRef} className="absolute inset-y-0 left-0 w-70 max-w-[85vw] shadow-ai-2">
                <Sidebar onNavigate={closeDrawer} />

                <button
                  type="button"
                  onClick={closeDrawer}
                  aria-label="Cerrar menú"
                  className="absolute right-3 top-4 rounded-md p-1.5 text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
                >
                  <X className="h-5 w-5" aria-hidden="true" />
                </button>
              </aside>
            </div>
          )}

          {/* Con el cajón abierto el contenido queda `inert`: no recibe clics ni foco. */}
          <div className="flex min-w-0 flex-1 flex-col" inert={drawerOpen}>
            <Topbar
              collapsed={collapsed}
              onToggleCollapsed={toggleCollapsed}
              onOpenMenu={() => setDrawerOpen(true)}
              menuButtonRef={menuButtonRef}
            />

            <main id="main-content" tabIndex={-1} className="app-content flex-1 focus:outline-none">
              <EntryGate>{children}</EntryGate>
            </main>
          </div>
        </div>

        <TooltipLayer />
      </ConfigProvider>
    </ShellProvider>
  );
}

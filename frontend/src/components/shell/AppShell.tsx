"use client";

import { X } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";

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
  const pathname = usePathname();
  const [drawerOpen, setDrawerOpen] = useState(false);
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

  useEffect(() => {
    if (!drawerOpen) {
      return;
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setDrawerOpen(false);
      }
    }

    window.addEventListener("keydown", handleKey);

    return () => window.removeEventListener("keydown", handleKey);
  }, [drawerOpen]);

  return (
    <ShellProvider needsOrganizations={pathname.startsWith("/organizations/")}>
      <div className="flex min-h-screen">
        <aside
          id="app-sidebar"
          className={`sticky top-0 z-40 hidden h-screen shrink-0 lg:block ${
            collapsed ? SIDEBAR_COLLAPSED_WIDTH : SIDEBAR_EXPANDED_WIDTH
          } ${animate ? "transition-[width] duration-200 ease-in-out" : ""}`}
        >
          <Sidebar collapsed={collapsed} onToggleCollapsed={toggleCollapsed} />
        </aside>

        {drawerOpen && (
          <div className="fixed inset-0 z-50 lg:hidden">
            <div
              className="absolute inset-0 bg-overlay"
              onClick={() => setDrawerOpen(false)}
            />

            <aside className="absolute inset-y-0 left-0 w-70 max-w-[85vw] shadow-ai-2">
              <Sidebar onNavigate={() => setDrawerOpen(false)} />

              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                aria-label="Cerrar menú"
                className="absolute right-3 top-4 rounded-md p-1.5 text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
              >
                <X className="h-5 w-5" aria-hidden="true" />
              </button>
            </aside>
          </div>
        )}

        <div className="flex min-w-0 flex-1 flex-col">
          <Topbar onOpenMenu={() => setDrawerOpen(true)} />

          <div className="app-content flex-1">{children}</div>
        </div>
      </div>
    </ShellProvider>
  );
}

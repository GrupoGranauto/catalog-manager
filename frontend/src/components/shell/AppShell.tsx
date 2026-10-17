"use client";

import { X } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import Sidebar from "@/components/shell/Sidebar";
import { ShellProvider } from "@/components/shell/ShellContext";
import Topbar from "@/components/shell/Topbar";

export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [drawerOpen, setDrawerOpen] = useState(false);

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
        <aside className="sticky top-0 hidden h-screen w-60 shrink-0 lg:block">
          <Sidebar />
        </aside>

        {drawerOpen && (
          <div className="fixed inset-0 z-50 lg:hidden">
            <div
              className="absolute inset-0 bg-ink/50"
              onClick={() => setDrawerOpen(false)}
            />

            <aside className="absolute inset-y-0 left-0 w-64 max-w-[85vw] shadow-xl">
              <Sidebar onNavigate={() => setDrawerOpen(false)} />

              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                aria-label="Cerrar menú"
                className="absolute right-3 top-4 rounded-lg p-1.5 text-white/70 hover:bg-white/10 hover:text-white"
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

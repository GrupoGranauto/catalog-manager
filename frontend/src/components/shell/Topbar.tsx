"use client";

import { Menu, PanelLeft } from "lucide-react";
import Link from "next/link";
import type { RefObject } from "react";

import { useShell } from "@/components/shell/ShellContext";
import ThemedBrandMark from "@/components/ui/ThemedBrandMark";
import UserBadge from "@/components/UserBadge";

const iconButton =
  "items-center justify-center rounded-md p-2 text-ink transition-colors duration-100 hover:bg-hover";

// Header global (AI DS Header): 64 px, superficie con borde inferior, sticky. A la izquierda el control del menú lateral (☰ abre el cajón < 1024 px; en escritorio colapsa/expande
// el menú con el icono PanelLeft, sin flechas, para no confundirlo con «regresar») y, a continuación, el hueco del ENCABEZADO COMPACTO GLOBAL: ahí el PageHeader de la página dibuja
// ruta, título, estado y descripción (PageTitleBar; actualiza la decisión de la Fase 2, que llevó las migas al contenido). El isotipo oficial solo se ve en móvil cuando la página no
// publica título. A la derecha el menú de usuario. La búsqueda global y las acciones de ayuda/notificaciones NO se muestran: DIFERIDAS POR FALTA DE FUNCIONALIDAD (decisión del Owner),
// no se simulan controles sin backend.
export default function Topbar({
  collapsed,
  onToggleCollapsed,
  onOpenMenu,
  menuButtonRef,
}: {
  collapsed: boolean;
  onToggleCollapsed: () => void;
  onOpenMenu: () => void;
  menuButtonRef: RefObject<HTMLButtonElement | null>;
}) {
  const { setPageTitleSlot } = useShell();
  const toggleLabel = collapsed ? "Expandir menú lateral" : "Colapsar menú lateral";

  return (
    <header className="group/topbar sticky top-0 z-30 flex h-(--ai-header-height) items-stretch border-b border-line bg-surface">
      {/* Tres zonas (propuesta M6-A): control del menú, contexto de la página y usuario. */}
      <div className="flex w-13 shrink-0 items-center justify-center border-r border-line lg:w-16">
        <button
          ref={menuButtonRef}
          type="button"
          onClick={onOpenMenu}
          aria-label="Abrir menú"
          aria-haspopup="dialog"
          className={`inline-flex lg:hidden ${iconButton}`}
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
        </button>

        <button
          type="button"
          onClick={onToggleCollapsed}
          aria-label={toggleLabel}
          data-tooltip={toggleLabel}
          aria-expanded={!collapsed}
          aria-controls="app-sidebar"
          className={`hidden lg:inline-flex ${iconButton}`}
        >
          <PanelLeft className="h-5 w-5" aria-hidden="true" />
        </button>
      </div>

      <div className="flex min-w-0 flex-1 items-center gap-2 pl-4 pr-3 lg:gap-3 lg:pl-8 lg:pr-10">
        <Link
          href="/"
          aria-label="Catalog Manager, ir al inicio"
          className="flex shrink-0 rounded-md lg:hidden group-has-[[data-page-title]]/topbar:hidden"
        >
          <ThemedBrandMark className="w-8" />
        </Link>

        <div ref={setPageTitleSlot} className="min-w-0 flex-1" />
      </div>

      <div className="flex shrink-0 items-center border-l border-line px-2.5 lg:pl-4 lg:pr-6">
        <UserBadge />
      </div>
    </header>
  );
}

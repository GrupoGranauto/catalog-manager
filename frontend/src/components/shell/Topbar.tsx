"use client";

import { Menu, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import Link from "next/link";
import type { RefObject } from "react";

import Breadcrumbs from "@/components/shell/Breadcrumbs";
import ThemedBrandMark from "@/components/ui/ThemedBrandMark";
import UserBadge from "@/components/UserBadge";

const iconButton =
  "items-center justify-center rounded-md p-2 text-ink transition-colors duration-100 hover:bg-hover";

// Header global (AI DS Header): 64 px, superficie con borde inferior, sticky. A la izquierda el control del menú lateral (☰ abre el cajón < 1024 px; en escritorio contrae/expande
// el menú), el isotipo oficial en móvil y las migas; a la derecha el menú de usuario. La búsqueda global y las acciones de ayuda/notificaciones NO se muestran: DIFERIDAS POR FALTA DE
// FUNCIONALIDAD (decisión del Owner), no se simulan controles sin backend.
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
  const toggleLabel = collapsed ? "Expandir menú" : "Contraer menú";
  const ToggleIcon = collapsed ? PanelLeftOpen : PanelLeftClose;

  return (
    <header className="sticky top-0 z-30 flex h-(--ai-header-height) items-center justify-between gap-4 border-b border-line bg-surface px-4 lg:px-6">
      <div className="flex min-w-0 items-center gap-2 lg:gap-3">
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
          title={toggleLabel}
          aria-expanded={!collapsed}
          aria-controls="app-sidebar"
          className={`hidden lg:inline-flex ${iconButton}`}
        >
          <ToggleIcon className="h-5 w-5" aria-hidden="true" />
        </button>

        <Link href="/" aria-label="Catalog Manager, ir al inicio" className="flex shrink-0 rounded-md lg:hidden">
          <ThemedBrandMark className="w-8" />
        </Link>

        <Breadcrumbs />
      </div>

      <UserBadge />
    </header>
  );
}

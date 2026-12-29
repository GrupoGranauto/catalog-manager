"use client";

import { signOut } from "firebase/auth";
import { KeyRound, LogOut, Settings, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { useConfig, type ConfigSection } from "@/components/shell/ConfigDialog";
import { useShell } from "@/components/shell/ShellContext";
import PendingBadge from "@/components/ui/PendingBadge";
import { useAuth } from "@/context/AuthContext";
import { canSeeAccessMenu } from "@/lib/accessAdmin";
import { badgeAriaLabel, canSeeDeletionRequests, shouldShowBadge } from "@/lib/deletionRequestsBadge";
import { auth } from "@/lib/firebase";
import { signOutSafely } from "@/lib/signOut";
import { requestLeave } from "@/lib/unsavedChanges";

const itemClass = "flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm font-medium text-ink hover:bg-hover";

// Menú de la persona (perfil del menú lateral y usuario del encabezado): Configuración, sus secciones de administración (según permiso) y Cerrar sesión. Va en un portal porque el menú lateral recorta lo que sobresale.
export default function AccountMenu({
  label,
  tooltip,
  triggerClassName,
  email,
  children,
  onNavigate,
}: {
  label: string;
  tooltip?: string;
  triggerClassName: string;
  email: string;
  // Contenido del disparador.
  children: ReactNode;
  // Solo en el menú del móvil: cierra el cajón antes de abrir Configuración.
  onNavigate?: () => void;
}) {
  const { openConfig } = useConfig();
  const { appUser } = useAuth();
  const { deletionRequestsCount } = useShell();
  const [anchor, setAnchor] = useState<DOMRect | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  // Abierto con teclado (click sin puntero): el foco entra al menú.
  const focusFirst = useRef(false);
  const open = anchor !== null;

  useEffect(() => {
    if (!open) {
      return;
    }

    const items = () => Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);

    if (focusFirst.current) {
      items()[0]?.focus();
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        // Solo cierra el menú (no el cajón del móvil que lo contiene).
        event.stopPropagation();
        setAnchor(null);
        triggerRef.current?.focus();
      } else if (event.key === "Tab") {
        setAnchor(null);
        triggerRef.current?.focus();
      } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();

        const list = items();
        const current = list.indexOf(document.activeElement as HTMLElement);
        const step = event.key === "ArrowUp" ? -1 : 1;
        const next = event.key === "Home" ? 0 : event.key === "End" ? list.length - 1 : (current + step + list.length) % list.length;

        list[next]?.focus();
      }
    }

    const dismiss = () => setAnchor(null);

    window.addEventListener("keydown", handleKey, true);
    window.addEventListener("resize", dismiss);

    return () => {
      window.removeEventListener("keydown", handleKey, true);
      window.removeEventListener("resize", dismiss);
    };
  }, [open]);

  function openSettings(section?: ConfigSection) {
    setAnchor(null);
    // El diálogo devuelve el foco a lo que lo tenía al abrirse.
    triggerRef.current?.focus();

    if (onNavigate) {
      onNavigate();
      window.setTimeout(() => openConfig(section), 0);
    } else {
      openConfig(section);
    }
  }

  // Se abre hacia arriba cuando el disparador está en la mitad inferior de la ventana.
  const upward = anchor !== null && anchor.top > window.innerHeight / 2;
  const position = anchor && {
    left: Math.max(8, Math.min(anchor.left, window.innerWidth - 248)),
    ...(upward ? { bottom: window.innerHeight - anchor.top + 8 } : { top: anchor.bottom + 8 }),
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={(event) => {
          focusFirst.current = event.detail === 0;
          setAnchor(open ? null : event.currentTarget.getBoundingClientRect());
        }}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={label}
        data-tooltip={open ? undefined : tooltip}
        data-tooltip-side="right"
        className={triggerClassName}
      >
        {children}
      </button>

      {position &&
        createPortal(
          <>
            <div className="fixed inset-0 z-50" onClick={() => setAnchor(null)} />

            <div ref={menuRef} role="menu" style={position} className="fixed z-50 w-60 rounded-lg border border-line bg-surface p-1.5 shadow-ai-2">
              <p className="truncate px-3 py-2 text-xs text-muted">{email}</p>

              <button type="button" role="menuitem" onClick={() => openSettings()} className={itemClass}>
                <Settings className="h-4 w-4 text-muted" aria-hidden="true" />
                Configuración
              </button>

              {canSeeAccessMenu(appUser) && (
                <button type="button" role="menuitem" onClick={() => openSettings("accesos")} className={itemClass}>
                  <KeyRound className="h-4 w-4 text-muted" aria-hidden="true" />
                  Accesos
                </button>
              )}

              {canSeeDeletionRequests(appUser) && (
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => openSettings("solicitudes")}
                  aria-label={shouldShowBadge(deletionRequestsCount) ? `Solicitudes de borrado. ${badgeAriaLabel(deletionRequestsCount)}` : undefined}
                  className={itemClass}
                >
                  <Trash2 className="h-4 w-4 text-muted" aria-hidden="true" />
                  Solicitudes de borrado
                  <PendingBadge count={deletionRequestsCount} className="ml-auto" />
                </button>
              )}

              <button type="button" role="menuitem" onClick={() => requestLeave(() => void signOutSafely(() => signOut(auth)))} className={itemClass}>
                <LogOut className="h-4 w-4 text-muted" aria-hidden="true" />
                Cerrar sesión
              </button>
            </div>
          </>,
          document.body
        )}
    </>
  );
}

"use client";

import { EllipsisVertical, type LucideIcon } from "lucide-react";
import Link from "next/link";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from "react";

import { btnIcon, btnIconDanger } from "@/components/ui/buttons";
import { panelKeyIntent, triggerClickIntent, triggerKeyIntent } from "@/lib/rowMenuKeys";

// Menú de acciones de una fila (AI DS Menu, versión MÍNIMA de la Fase 3): disparador ⋮ con `aria-haspopup="menu"`, `aria-expanded` y `aria-label="Acciones de <fila>"`; panel `role="menu"` con
// ítems `menuitem` de 36 px, la acción destructiva AL FINAL (separada y en `danger`). Teclado: ↑/↓/Inicio/Fin; Enter/Espacio abren y enfocan el primer ítem (con el puntero el foco queda en el disparador);
// Escape (devuelve el foco al disparador) y Tab/Shift+Tab (cierran) funcionan desde el disparador y desde los ítems; una tecla de activación mantenida no activa nada (ver `lib/rowMenuKeys`). Los ítems
// siguen MONTADOS aunque el panel esté cerrado (`hidden`): así los componentes de acción conservan su estado y sus diálogos (que van en un portal) al elegirse. Fuera de alcance, para la
// Fase 5: bottom sheet móvil, posicionamiento adaptativo global, portal genérico y unificación con los demás popovers.

// `host`: contenedor FUERA del panel (junto al disparador) donde las acciones dibujan su progreso/error con `RowMenuFeedback`; el panel se oculta al cerrarse y no puede alojarlos.
const MenuContext = createContext<{ close: (focusTrigger?: boolean) => void; host: HTMLElement | null; inline?: boolean } | null>(null);

const ITEM_SELECTOR = '[role="menuitem"]:not([disabled]):not([aria-disabled="true"])';

const itemBase =
  "flex h-9 w-full items-center gap-2 rounded px-3 text-left text-sm transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50 aria-disabled:cursor-not-allowed aria-disabled:opacity-50 focus-visible:-outline-offset-2";

function itemClass(danger: boolean): string {
  return `${itemBase} ${danger ? "text-danger hover:bg-danger-soft" : "text-ink hover:bg-hover"}`;
}

interface RowActionsMenuProps {
  // Nombre accesible del disparador: incluye la fila («Acciones de Granauto»).
  label: string;
  children: ReactNode;
  className?: string;
}

export default function RowActionsMenu({ label, children, className = "" }: RowActionsMenuProps) {
  const id = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ top: number; right: number } | null>(null);
  const [feedbackHost, setFeedbackHost] = useState<HTMLDivElement | null>(null);

  const close = useCallback((focusTrigger = false) => {
    setOpen(false);

    if (focusTrigger) {
      triggerRef.current?.focus();
    }
  }, []);

  const items = useCallback(
    () => Array.from(panelRef.current?.querySelectorAll<HTMLElement>(ITEM_SELECTOR) ?? []),
    []
  );

  const focusItem = useCallback(
    (which: "first" | "last") => {
      // El panel se muestra al renderizar con `open`; se enfoca en el siguiente cuadro.
      requestAnimationFrame(() => {
        const list = items();

        (which === "first" ? list[0] : list[list.length - 1])?.focus();
      });
    },
    [items]
  );

  function openMenu(focus?: "first" | "last") {
    const rect = triggerRef.current?.getBoundingClientRect();

    if (rect) {
      // Posición fija bajo el disparador y alineada a su borde derecho (la tabla tiene scroll/overflow: un panel absoluto quedaría recortado).
      setPosition({ top: rect.bottom + 4, right: Math.max(8, window.innerWidth - rect.right) });
    }

    setOpen(true);

    if (focus) {
      focusItem(focus);
    }
  }

  // M9-N1: si no cabe debajo (última fila), el panel se abre hacia arriba.
  useLayoutEffect(() => {
    const panel = panelRef.current;
    const rect = triggerRef.current?.getBoundingClientRect();

    if (open && panel && rect && rect.bottom + 4 + panel.offsetHeight > window.innerHeight - 8) {
      panel.style.top = `${Math.max(8, rect.top - 4 - panel.offsetHeight)}px`;
    }
  }, [open, position]);

  // Mientras está abierto: cierra al hacer clic o llevar el foco fuera (así abrir el menú de otra fila cierra este), al desplazarse o al cambiar el tamaño.
  useEffect(() => {
    if (!open) {
      return;
    }

    function handleOutside(event: Event) {
      const target = event.target as Node;

      if (!panelRef.current?.contains(target) && !triggerRef.current?.contains(target)) {
        setOpen(false);
      }
    }

    function handleDismiss() {
      setOpen(false);
    }

    document.addEventListener("pointerdown", handleOutside);
    document.addEventListener("focusin", handleOutside);
    window.addEventListener("resize", handleDismiss);
    window.addEventListener("scroll", handleDismiss, true);

    return () => {
      document.removeEventListener("pointerdown", handleOutside);
      document.removeEventListener("focusin", handleOutside);
      window.removeEventListener("resize", handleDismiss);
      window.removeEventListener("scroll", handleDismiss, true);
    };
  }, [open]);

  function handleTriggerClick(event: MouseEvent<HTMLButtonElement>) {
    const intent = triggerClickIntent(open, event.detail);

    if (intent === "dismiss") {
      close(true);
      return;
    }

    // No todos los navegadores enfocan un botón al hacer clic: sin el foco aquí, Escape y Tab no llegarían al disparador.
    triggerRef.current?.focus({ preventScroll: true });
    openMenu(intent === "open-focus-first" ? "first" : undefined);
  }

  function handleTriggerKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    switch (triggerKeyIntent(event.key, { open, repeat: event.repeat })) {
      case "open-first":
        event.preventDefault();
        openMenu("first");
        break;
      case "open-last":
        event.preventDefault();
        openMenu("last");
        break;
      case "dismiss":
        event.preventDefault();
        event.stopPropagation();
        close(true);
        break;
      case "leave":
        close();
        break;
      case "ignore-repeat":
        event.preventDefault();
        break;
      default:
    }
  }

  function handlePanelKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    // Los diálogos que abren los ítems van en un portal pero siguen siendo hijos de React del panel: sus teclas burbujean hasta aquí. Solo se atienden las que nacen DENTRO del panel
    // (si no, el menú robaría Escape, el foco y Inicio/Fin de los campos del diálogo).
    if (!panelRef.current?.contains(event.target as Node)) {
      return;
    }

    const list = items();
    const index = list.indexOf(document.activeElement as HTMLElement);

    switch (panelKeyIntent(event.key, { repeat: event.repeat })) {
      case "next":
        event.preventDefault();
        list[(index + 1) % list.length]?.focus();
        break;
      case "previous":
        event.preventDefault();
        list[(index - 1 + list.length) % list.length]?.focus();
        break;
      case "first":
        event.preventDefault();
        list[0]?.focus();
        break;
      case "last":
        event.preventDefault();
        list[list.length - 1]?.focus();
        break;
      case "dismiss":
        event.preventDefault();
        event.stopPropagation();
        close(true);
        break;
      case "leave":
        close();
        break;
      case "ignore-repeat":
        event.preventDefault();
        break;
      default:
    }
  }

  return (
    <MenuContext.Provider value={{ close, host: feedbackHost }}>
      <div className={`inline-flex flex-col items-end ${className}`.trim()}>
        <button
          ref={triggerRef}
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={id}
          aria-label={label}
          data-tooltip={label}
          onClick={handleTriggerClick}
          onKeyDown={handleTriggerKeyDown}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md border border-line-strong bg-surface text-secondary transition-colors duration-100 hover:bg-hover hover:text-ink"
        >
          <EllipsisVertical className="h-4 w-4" aria-hidden="true" />
        </button>

        <div
          ref={panelRef}
          id={id}
          role="menu"
          aria-label={label}
          hidden={!open}
          onKeyDown={handlePanelKeyDown}
          style={open && position ? { top: position.top, right: position.right } : undefined}
          className="fixed z-40 min-w-45 max-w-80 rounded-lg border border-line bg-surface p-1 shadow-ai-2"
        >
          {children}
        </div>

        {/* Progreso y error de las acciones sin diálogo: fuera del panel, visibles con el menú cerrado (ver RowMenuFeedback). */}
        <div ref={setFeedbackHost} />
      </div>
    </MenuContext.Provider>
  );
}

// Sin menú: las mismas acciones como botones sueltos de icono, visibles en la fila (cuando hay una sola opción, y en el borrado). Se usan los mismos ítems, con sus diálogos,
// turnos y retroalimentación; `RowMenuItem` se dibuja como botón cuadrado con el texto de la acción como nombre y como ayuda al pasar el cursor.
export function RowActionButtons({ label, children }: { label: string; children: ReactNode }) {
  const [feedbackHost, setFeedbackHost] = useState<HTMLDivElement | null>(null);

  return (
    <MenuContext.Provider value={{ close: () => {}, host: feedbackHost, inline: true }}>
      <div role="group" aria-label={label} className="inline-flex flex-col items-end">
        <div className="flex items-center gap-2 [&>[role=none]]:flex [&>[role=none]]:items-center [&>[role=none]]:gap-2">{children}</div>
        <div ref={setFeedbackHost} />
      </div>
    </MenuContext.Provider>
  );
}

// Contenedor de la retroalimentación (null fuera de un RowActionsMenu o antes de montar).
export function useRowMenuHost(): HTMLElement | null {
  return useContext(MenuContext)?.host ?? null;
}

function useMenu() {
  const context = useContext(MenuContext);

  if (!context) {
    throw new Error("Los ítems del menú deben ir dentro de RowActionsMenu.");
  }

  return context;
}

interface RowMenuItemProps {
  children: ReactNode;
  icon?: LucideIcon;
  // Acción destructiva: va al FINAL del menú.
  danger?: boolean;
  disabled?: boolean;
  onSelect?: () => void;
}

export function RowMenuItem({ children, icon: Icon, danger = false, disabled = false, onSelect }: RowMenuItemProps) {
  const { close, inline } = useMenu();

  if (inline && Icon) {
    const name = typeof children === "string" ? children : undefined;

    return (
      <button type="button" disabled={disabled} onClick={() => onSelect?.()} aria-label={name} data-tooltip={name} className={danger ? btnIconDanger : btnIcon}>
        <Icon className="h-4 w-4" aria-hidden="true" />
      </button>
    );
  }

  return (
    <button
      type="button"
      role="menuitem"
      tabIndex={-1}
      disabled={disabled}
      onClick={() => {
        // Primero se enfoca el disparador (el diálogo que abra la acción recordará ESE elemento al cerrarse) y después se ejecuta la acción.
        close(true);
        onSelect?.();
      }}
      className={itemClass(danger)}
    >
      {Icon && <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />}
      {children}
    </button>
  );
}

export function RowMenuLink({ href, children, icon: Icon }: { href: string; children: ReactNode; icon?: LucideIcon }) {
  const { close } = useMenu();

  return (
    <Link href={href} role="menuitem" tabIndex={-1} onClick={() => close()} className={itemClass(false)}>
      {Icon && <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />}
      {children}
    </Link>
  );
}

// Ítem informativo (sin acción): por ejemplo «Borrado pendiente de aprobación».
export function RowMenuNote({ children }: { children: ReactNode }) {
  if (useMenu().inline) {
    return <p className="max-w-48 whitespace-normal text-xs text-muted">{children}</p>;
  }

  return (
    <p role="menuitem" aria-disabled="true" tabIndex={-1} className={`${itemBase} h-auto min-h-9 py-2 text-muted`}>
      {children}
    </p>
  );
}

// Separador antes de la acción destructiva.
export function RowMenuSeparator() {
  if (useMenu().inline) {
    return null;
  }

  return <div role="separator" className="my-1 h-px bg-line" />;
}

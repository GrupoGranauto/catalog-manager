"use client";

import { useEffect, useRef } from "react";

// Tooltip común (M9-N5): sustituye a `title`, que no aparece con teclado ni en táctil. Una sola capa para toda la app: cualquier elemento con `data-tooltip` lo muestra al pasar el cursor
// (300 ms), al recibir el foco del teclado o, en táctil, al tocar un texto no interactivo. Escape lo oculta sin mover el foco y permanece mientras el cursor está encima. No contiene controles ni es la única fuente del nombre accesible:
// el elemento conserva su texto o su `aria-label`. La posición se asigna por CSSOM (sin atributo `style` en el marcado, compatible con la CSP).
const HOVER_DELAY = 300;
const LEAVE_DELAY = 100;
const GAP = 6;

export default function TooltipLayer() {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const tip = ref.current;

    if (!tip) {
      return;
    }

    const layer: HTMLDivElement = tip;
    let target: HTMLElement | null = null;
    let timer: number | undefined;

    function hide() {
      window.clearTimeout(timer);
      target = null;
      layer.hidden = true;
    }

    function show(element: HTMLElement) {
      const text = element.dataset.tooltip;

      if (!text || !element.isConnected) {
        return;
      }

      layer.textContent = text;
      layer.hidden = false;

      const rect = element.getBoundingClientRect();
      const { offsetWidth: width, offsetHeight: height } = layer;
      let top: number;
      let left: number;

      if (element.dataset.tooltipSide === "right") {
        top = rect.top + (rect.height - height) / 2;
        left = rect.right + GAP;
      } else {
        top = rect.bottom + GAP + height > window.innerHeight ? rect.top - GAP - height : rect.bottom + GAP;
        left = rect.left + (rect.width - width) / 2;
      }

      layer.style.top = `${Math.max(4, top)}px`;
      layer.style.left = `${Math.max(4, Math.min(left, window.innerWidth - width - 4))}px`;
    }

    const holder = (node: EventTarget | null) => (node instanceof Element ? node.closest<HTMLElement>("[data-tooltip]") : null);

    function onPointerOver(event: PointerEvent) {
      if (event.pointerType === "touch") {
        return;
      }

      if (layer.contains(event.target as Node)) {
        window.clearTimeout(timer);
        return;
      }

      const element = holder(event.target);

      if (element && element !== target) {
        hide();
        target = element;
        timer = window.setTimeout(() => show(element), HOVER_DELAY);
      } else if (element) {
        if (!layer.hidden) {
          window.clearTimeout(timer);
        }
      } else if (target) {
        window.clearTimeout(timer);
        timer = window.setTimeout(hide, LEAVE_DELAY);
      }
    }

    function onFocusIn(event: FocusEvent) {
      const element = holder(event.target);

      if (element && element.matches(":focus-visible")) {
        hide();
        target = element;
        show(element);
      }
    }

    // Táctil: no hay cursor ni foco de teclado. Un toque sobre un texto NO interactivo muestra su contenido completo; en enlaces y botones el toque conserva su acción.
    function onPointerUp(event: PointerEvent) {
      if (event.pointerType !== "touch" || !(event.target instanceof Element) || event.target.closest("a, button, input, select, textarea, label, summary")) {
        return;
      }

      const element = holder(event.target);

      if (element) {
        target = element;
        show(element);
      }
    }

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !layer.hidden) {
        hide();
      }
    }

    document.addEventListener("pointerover", onPointerOver);
    document.addEventListener("focusin", onFocusIn);
    document.addEventListener("focusout", hide);
    document.addEventListener("pointerdown", hide);
    document.addEventListener("pointerup", onPointerUp);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("scroll", hide, true);

    return () => {
      hide();
      document.removeEventListener("pointerover", onPointerOver);
      document.removeEventListener("focusin", onFocusIn);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("pointerdown", hide);
      document.removeEventListener("pointerup", onPointerUp);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("scroll", hide, true);
    };
  }, []);

  return (
    <div
      ref={ref}
      role="tooltip"
      hidden
      className="fixed z-[70] max-w-64 rounded-md border border-line bg-surface px-2 py-1 text-xs text-ink shadow-ai-2"
    />
  );
}

"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { mustStack } from "@/lib/buttonGroup";

// Grupo de botones de una misma zona (AI DS, regla del 04/12/2026: pie de formulario, pie de diálogo, acciones de una zona). Todos comparten ancho y alto: desde `sm` es una rejilla de
// columnas iguales tan ancha como su contenido, así que el botón más largo fija el ancho de todos y ninguno se recorta. En móvil, o si la fila no cabe, se apilan a todo el ancho.
// El orden en pantalla es SIEMPRE el del documento (Cancelar y después la principal), igual en fila que apilados, para que coincida con el recorrido por teclado y lector de pantalla.
// No fija un ancho: lo toma del contenido, por lo que tampoco cambia al pasar a «Guardando…» (LoadingButton reserva el espacio de ambos textos).
const stackedClass = "flex flex-col gap-3 [&>*]:w-full";

// `auto-cols-[1fr]` (y no `auto-cols-fr`, que es minmax(0, 1fr)): una columna nunca es más angosta que su contenido, así que el texto no se recorta.
export const buttonGroupClass = `${stackedClass} sm:grid sm:w-fit sm:grid-flow-col sm:auto-cols-[1fr]`;

interface ButtonGroupProps {
  children: ReactNode;
  // "end" (por omisión) lo alinea a la derecha de su contenedor desde `sm`.
  align?: "start" | "end";
  className?: string;
}

export default function ButtonGroup({ children, align = "end", className = "" }: ButtonGroupProps) {
  const ref = useRef<HTMLDivElement>(null);
  // Si las columnas iguales no caben en el contenedor (popover angosto, etiqueta larga), se apilan con el mismo ancho en vez de desbordarse.
  const [stacked, setStacked] = useState(false);

  useLayoutEffect(() => {
    const element = ref.current;
    const parent = element?.parentElement;

    if (!element || !parent) {
      return;
    }

    let active = true;

    const measure = () => {
      if (!active) {
        return;
      }

      const { paddingLeft, paddingRight } = getComputedStyle(parent);
      const available = parent.clientWidth - parseFloat(paddingLeft) - parseFloat(paddingRight);
      // Ancho natural de cada botón: se mide con `width: max-content` y se restaura en el mismo paso, antes de pintar.
      const widths = Array.from(element.children, (child) => {
        const button = child as HTMLElement;
        const previous = button.style.width;

        button.style.width = "max-content";
        const width = button.offsetWidth;
        button.style.width = previous;

        return width;
      });

      setStacked(mustStack(widths, parseFloat(getComputedStyle(element).columnGap) || 0, available));
    };

    measure();
    // La fuente web cambia los anchos al terminar de cargar.
    void document.fonts?.ready.then(measure);

    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);

    observer?.observe(parent);

    return () => {
      active = false;
      observer?.disconnect();
    };
  }, [children]);

  const layout = stacked ? stackedClass : `${buttonGroupClass} ${align === "end" ? "sm:ml-auto" : ""}`;

  return (
    <div ref={ref} className={`${layout} ${className}`.replace(/\s+/g, " ").trim()}>
      {children}
    </div>
  );
}

"use client";

import type { ReactNode } from "react";
import { createPortal } from "react-dom";

import { useShell } from "@/components/shell/ShellContext";

// Encabezado compacto global: ruta (migas), título (único h1), estado y descripción breve de la página actual se dibujan en la barra superior (64 px) mediante un portal al hueco que
// publica la Topbar. El portal conserva el contexto de React de la página (permisos, proveedores) y desaparece con ella: al cambiar de página nunca queda un título anterior.
// Sin hueco (fuera del App Shell, render estático de pruebas) se dibuja en el lugar, con el mismo marcado.
export default function PageTitleBar({
  title,
  status,
  description,
  breadcrumb,
}: {
  title: string;
  status?: ReactNode;
  description?: ReactNode;
  breadcrumb?: ReactNode;
}) {
  const { pageTitleSlot } = useShell();
  // Solo una descripción de texto cabe en la barra (truncada, con el texto completo en el tooltip); el resto se muestra en el contenido.
  const inlineDescription = typeof description === "string" && description ? description : null;

  const block = (
    <div data-page-title className="min-w-0">
      {breadcrumb}

      <div className="mt-0.5 flex min-w-0 items-center gap-3">
        <h1 data-tooltip={title} className="min-w-0 truncate text-lg font-semibold leading-6 tracking-[-0.01em] text-ink">
          {title}
        </h1>

        {status && <div className="hidden shrink-0 items-center gap-1.5 sm:flex">{status}</div>}

        {/* La descripción cede el espacio primero: el título solo se trunca cuando ya no cabe solo. */}
        {inlineDescription && (
          <p data-tooltip={inlineDescription} className="hidden min-w-0 shrink-[999] truncate text-sm text-secondary xl:block">
            <span aria-hidden="true" className="mr-2 text-muted">·</span>
            {inlineDescription}
          </p>
        )}
      </div>
    </div>
  );

  return pageTitleSlot ? createPortal(block, pageTitleSlot) : block;
}

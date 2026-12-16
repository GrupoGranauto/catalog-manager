"use client";

import { Info } from "lucide-react";
import { useId, useState } from "react";

// Icono de informacion junto a un campo con descripcion funcional (Auto Insights: ayuda contextual). Aparece al pasar el cursor o al enfocarlo con el teclado, y el texto queda enlazado con aria-describedby.
// Escape lo oculta sin mover el foco (contenido al pasar el cursor o enfocar: debe poder descartarse).
export default function InfoHint({ text, label = "Descripción del campo" }: { text: string; label?: string }) {
  const id = useId();
  const [dismissed, setDismissed] = useState(false);

  return (
    <span className="group relative ml-1 inline-flex align-middle" onMouseLeave={() => setDismissed(false)} onBlur={() => setDismissed(false)}>
      <button
        type="button"
        aria-label={label}
        aria-describedby={id}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            setDismissed(true);
          }
        }}
        className="inline-flex h-4 w-4 items-center justify-center rounded-full text-muted transition-colors hover:text-ink focus-visible:text-ink"
      >
        <Info className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
      </button>

      <span
        id={id}
        role="tooltip"
        className={`pointer-events-none absolute left-0 top-full z-30 mt-1 hidden w-64 max-w-[70vw] rounded-md border border-line bg-surface px-3 py-2 text-left text-xs font-normal normal-case tracking-normal text-secondary shadow-ai-2 ${dismissed ? "" : "group-focus-within:block group-hover:block"}`}
      >
        {text}
      </span>
    </span>
  );
}

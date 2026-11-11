import type { CSSProperties } from "react";

import {
  LOADER_MODULE_PATHS,
  LOADER_SIZE_CLASS,
  LOADER_VIEWBOX,
  loaderAnnouncement,
  moduleDelay,
  type LoaderSize,
} from "@/lib/autoInsightsLoader";

interface AutoInsightsLoaderProps {
  size?: LoaderSize;
  // Mensaje del proceso ("Guardando cambios..."). Se muestra junto al indicador y lo anuncia el lector de pantalla. Sin mensaje solo se anuncia el texto por defecto.
  label?: string;
  // true = solo el dibujo, sin rol ni texto: para cuando quien lo contiene (p. ej. un boton) ya comunica el estado.
  decorative?: boolean;
  className?: string;
}

// Indicador de carga institucional: el isotipo oficial de Auto Insights (seis modulos inclinados unidos en una silueta, con esquinas exteriores redondeadas; geometria medida sobre el PNG oficial; ver lib/autoInsightsLoader.ts).
// Todos los modulos son visibles en todo momento (opacidad baja) y se resaltan en secuencia: solo cambia la opacidad. La animacion vive en globals.css (`ai-loader-tile`) y con
// prefers-reduced-motion se detiene dejando el isotipo completo y fijo. Es solo el indicador: el modal, el overlay o la pantalla completa se componen con el.
export default function AutoInsightsLoader({ size = "md", label, decorative = false, className = "" }: AutoInsightsLoaderProps) {
  const mark = (
    <svg viewBox={LOADER_VIEWBOX} aria-hidden="true" focusable="false" className={`shrink-0 text-primary ${LOADER_SIZE_CLASS[size]}`} fill="currentColor">
      {LOADER_MODULE_PATHS.map((path, index) => (
        <path key={path} className="ai-loader-tile" style={{ animationDelay: moduleDelay(index) } as CSSProperties} d={path} />
      ))}
    </svg>
  );

  if (decorative) {
    return <span className={`inline-flex items-center ${className}`}>{mark}</span>;
  }

  const visibleLabel = label?.trim();

  return (
    <span role="status" aria-live="polite" className={`inline-flex items-center gap-2 ${className}`}>
      {mark}

      {visibleLabel ? <span className="text-sm text-secondary">{visibleLabel}</span> : <span className="sr-only">{loaderAnnouncement(label)}</span>}
    </span>
  );
}

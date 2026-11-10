import type { CSSProperties } from "react";

import {
  LOADER_GROUP_TRANSFORM,
  LOADER_SIZE_CLASS,
  LOADER_TILES,
  LOADER_TILE_RADIUS,
  LOADER_TILE_SIZE,
  LOADER_VIEWBOX,
  loaderAnnouncement,
  tileDelay,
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

// Indicador de carga institucional: el isotipo de Auto Insights con sus seis teselas encendiendose en secuencia (opacidad y una escala muy ligera). La animacion vive en globals.css
// (`ai-loader-tile`) y con prefers-reduced-motion se detiene dejando el isotipo fijo y visible. Es solo el indicador: el modal, el overlay o la pantalla completa se componen con el.
export default function AutoInsightsLoader({ size = "md", label, decorative = false, className = "" }: AutoInsightsLoaderProps) {
  const mark = (
    <svg viewBox={LOADER_VIEWBOX} aria-hidden="true" focusable="false" className={`shrink-0 text-primary ${LOADER_SIZE_CLASS[size]}`} fill="currentColor">
      <g transform={LOADER_GROUP_TRANSFORM}>
        {LOADER_TILES.map((tile, index) => (
          <rect
            key={`${tile.x}-${tile.y}`}
            className="ai-loader-tile"
            style={{ animationDelay: tileDelay(index) } as CSSProperties}
            x={tile.x}
            y={tile.y}
            width={LOADER_TILE_SIZE}
            height={LOADER_TILE_SIZE}
            rx={LOADER_TILE_RADIUS}
          />
        ))}
      </g>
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

"use client";

import { useLinkStatus } from "next/link";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";

interface LinkPendingHintProps {
  // Posicion dentro del enlace (el enlace es `relative`): p. ej. «absolute right-2 top-1/2 -translate-y-1/2».
  className?: string;
}

// Pista de navegacion DENTRO de un <Link> (next/link `useLinkStatus`): mientras la navegacion del enlace esta pendiente (sin prefetch todavia o con la pagina nueva aun en camino) muestra el
// loader institucional junto al enlace pulsado. Es el complemento de `app/loading.tsx` (que cubre la pagina completa una vez que llega la primera respuesta): este cubre el tramo entre el clic y
// esa respuesta. Refleja el estado REAL del enlace (sin temporizadores); si la ruta ya estaba precargada, el estado pendiente se omite y no se ve nada. El contenedor tiene tamaño fijo y
// siempre existe (no mueve el layout); el lector de pantalla recibe «Cargando…» solo mientras dura.
export default function LinkPendingHint({ className = "" }: LinkPendingHintProps) {
  const { pending } = useLinkStatus();

  return (
    <>
      <span aria-hidden="true" data-link-pending={pending ? "true" : "false"} className={`pointer-events-none inline-flex h-4 w-5 shrink-0 items-center justify-center ${className}`.trim()}>
        {pending && <AutoInsightsLoader size="sm" decorative />}
      </span>

      <span role="status" className="sr-only">
        {pending ? "Cargando…" : ""}
      </span>
    </>
  );
}

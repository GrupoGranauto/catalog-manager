"use client";

import { Plus } from "lucide-react";
import Link from "next/link";

import { btnPrimary } from "@/components/ui/buttons";
import { saveListContext, withRestore } from "@/lib/listContext";
import { newRecordHref } from "@/lib/returnTo";

// «Nuevo registro»: lleva a la pagina completa de alta (nunca a una ventana). Al salir recuerda la posicion de la lista y pide volver al catalogo, que la recupera.
export function NewRecordButton({ organizationId, catalogId }: { organizationId: string; catalogId: string }) {
  const origin = withRestore(`/organizations/${organizationId}/catalogs/${catalogId}`);

  return (
    <Link
      href={newRecordHref(organizationId, catalogId, origin)}
      className={btnPrimary}
      onClick={() => saveListContext(window.sessionStorage, catalogId, { scrollY: window.scrollY })}
    >
      <Plus className="h-4 w-4" aria-hidden="true" />
      Nuevo registro
    </Link>
  );
}

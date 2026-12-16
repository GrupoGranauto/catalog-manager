"use client";

import { Maximize2, Minimize2, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useRef, useState, type MouseEvent, type ReactNode } from "react";

import RecordCapture, { type RecordCaptureFields } from "@/components/RecordCapture";
import Modal from "@/components/ui/Modal";
import { btnPrimary } from "@/components/ui/buttons";
import { requestLeave } from "@/lib/unsavedChanges";

const QuickCaptureContext = createContext<(() => void) | null>(null);

// Captura rapida: el dialogo vive aqui, por encima de la tabla y del estado vacio, para que recargar la lista (p. ej. al guardar el primer registro) no lo desmonte ni borre lo capturado.
export function QuickCaptureProvider({ catalogName, children, ...form }: RecordCaptureFields & { catalogName: string; children: ReactNode }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const busy = useRef(false);
  const [saving, setSaving] = useState(false);

  const openCapture = useCallback(() => {
    setExpanded(false);
    setOpen(true);
  }, []);

  const onBusyChange = useCallback((value: boolean) => {
    busy.current = value;
    setSaving(value);
  }, []);

  // Ya guardado: se cierra aunque el formulario siga marcado como ocupado (lo esta hasta que desaparece).
  const finish = useCallback(() => {
    busy.current = false;
    setOpen(false);
    router.refresh();
  }, [router]);

  const close = useCallback(() => {
    // Con un guardado en curso no se cierra: su resultado debe verse.
    if (!busy.current) {
      finish();
    }
  }, [finish]);

  return (
    <QuickCaptureContext.Provider value={openCapture}>
      {children}

      <Modal
        open={open}
        title="Nuevo registro"
        description={catalogName}
        // X y Escape: con algo capturado pregunta el formulario.
        onClose={() => requestLeave(close)}
        busy={saving}
        size={expanded ? "full" : "lg"}
        closeOnOverlay={false}
        headerAction={
          <button
            type="button"
            onClick={() => setExpanded((current) => !current)}
            aria-label={expanded ? "Reducir" : "Ampliar"}
            aria-pressed={expanded}
            title={expanded ? "Reducir" : "Ampliar"}
            className="rounded-md p-1.5 text-muted transition-colors duration-100 hover:bg-hover hover:text-ink"
          >
            {expanded ? <Minimize2 className="h-5 w-5" aria-hidden="true" /> : <Maximize2 className="h-5 w-5" aria-hidden="true" />}
          </button>
        }
      >
        <div data-quick-capture>
          <RecordCapture {...form} dialog={{ stacked: !expanded, onClose: close, onSaved: finish, onBusyChange }} />
        </div>
      </Modal>
    </QuickCaptureContext.Provider>
  );
}

// «Nuevo registro»: abre la captura rapida. Sigue siendo un enlace a la pagina completa (abrir en otra pestana funciona igual).
export function NewRecordButton({ organizationId, catalogId }: { organizationId: string; catalogId: string }) {
  const openCapture = useContext(QuickCaptureContext);

  function handleClick(event: MouseEvent<HTMLAnchorElement>) {
    if (!openCapture || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }

    event.preventDefault();
    openCapture();
  }

  return (
    <Link href={`/organizations/${organizationId}/catalogs/${catalogId}/new`} className={btnPrimary} onClick={handleClick}>
      <Plus className="h-4 w-4" aria-hidden="true" />
      Nuevo registro
    </Link>
  );
}

"use client";

import { useRouter } from "next/navigation";
import { useState, type ComponentProps } from "react";

import DynamicRecordForm from "@/components/DynamicRecordForm";
import Alert from "@/components/ui/Alert";
import { announceSaved } from "@/lib/savedNotice";

export type RecordCaptureFields = Pick<
  ComponentProps<typeof DynamicRecordForm>,
  "organizationId" | "catalogId" | "fields" | "historic" | "autoStartField" | "idempotentCreate"
>;

interface RecordCaptureProps extends RecordCaptureFields {
  // Solo en el dialogo de captura rapida.
  // `onClose`: «Cancelar» (se ignora con un guardado en curso). `onSaved`: guardado y cerrar (cierra siempre).
  dialog?: { stacked: boolean; onClose: () => void; onSaved: () => void; onBusyChange: (busy: boolean) => void };
}

// Alta de registros en serie, tanto en «Nuevo registro» (pagina) como en el dialogo de captura rapida. «Guardar y agregar otro» monta un formulario NUEVO (clave `round`): nada de lo ya enviado
// (ids, imagenes subidas, clave de idempotencia) se arrastra al siguiente, asi que no puede reenviarse.
export default function RecordCapture({ dialog, ...form }: RecordCaptureProps) {
  const router = useRouter();
  const [round, setRound] = useState(0);

  function handleSaved(another: boolean) {
    if (another) {
      setRound((current) => current + 1);
      router.refresh();
      return;
    }

    announceSaved(form.catalogId, "Registro guardado.");

    if (dialog) {
      dialog.onSaved();
      return;
    }

    router.push(`/organizations/${form.organizationId}/catalogs/${form.catalogId}`);
    router.refresh();
  }

  return (
    <div className="space-y-4">
      {round > 0 && (
        <Alert tone="success" role="status" data-capture-saved>
          Registro guardado. Captura el siguiente.
        </Alert>
      )}

      <DynamicRecordForm
        key={round}
        {...form}
        onSaved={handleSaved}
        onDismiss={dialog?.onClose}
        onBusyChange={dialog?.onBusyChange}
        stacked={dialog?.stacked}
        focusOnMount={round > 0 || dialog !== undefined}
      />
    </div>
  );
}

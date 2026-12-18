"use client";

import { useRouter } from "next/navigation";
import { useState, type ComponentProps } from "react";

import DynamicRecordForm from "@/components/DynamicRecordForm";
import Alert from "@/components/ui/Alert";
import { announceSaved } from "@/lib/savedNotice";

export type RecordCaptureFields = Pick<
  ComponentProps<typeof DynamicRecordForm>,
  "organizationId" | "catalogId" | "fields" | "historic" | "autoStartField" | "idempotentCreate" | "returnTo" | "imageDeferred"
>;

// Alta de registros en serie, en «Nuevo registro» (pagina completa, la unica via de alta). «Guardar y agregar otro» monta un formulario NUEVO (clave `round`): nada de lo ya enviado
// (ids, imagenes subidas, clave de idempotencia) se arrastra al siguiente, asi que no puede reenviarse.
export default function RecordCapture(form: RecordCaptureFields) {
  const router = useRouter();
  const [round, setRound] = useState(0);

  function handleSaved(another: boolean) {
    if (another) {
      setRound((current) => current + 1);
      router.refresh();
      return;
    }

    announceSaved(form.catalogId, "Registro guardado.");

    router.push(form.returnTo ?? `/organizations/${form.organizationId}/catalogs/${form.catalogId}`);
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
        focusOnMount={round > 0}
      />
    </div>
  );
}

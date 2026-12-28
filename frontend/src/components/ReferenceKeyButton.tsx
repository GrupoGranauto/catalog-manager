"use client";

import { KeyRound } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { btnRowPrimary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { referenceFailureMessage } from "@/lib/referenceFields";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export interface KeyMessage {
  tone: "success" | "danger";
  text: string;
}

interface ReferenceKeyButtonProps {
  catalogId: string;
  campoId: string;
  // Nombre interno (para el nombre accesible) y etiqueta (para la confirmacion).
  name: string;
  label: string;
  // true: es la llave declarada (la accion la retira); false: la declara.
  declared: boolean;
  disabled?: boolean;
  onResult: (message: KeyMessage | null) => void;
}

// Llave de referencia desde la fila del campo. Se confirma antes de enviar; el servidor decide (dependencias, proteccion, unicidad) y su motivo se muestra tal cual.
export default function ReferenceKeyButton({ catalogId, campoId, name, label, declared, disabled = false, onResult }: ReferenceKeyButtonProps) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const action = declared ? "Retirar llave" : "Declarar llave";

  async function save() {
    if (busy) {
      return;
    }

    setBusy(true);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/reference-key`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ campo_id: declared ? null : campoId }),
      });
      const body = await response.json().catch(() => null);

      if (!response.ok) {
        onResult({ tone: "danger", text: referenceFailureMessage(body) });
        return;
      }

      onResult({ tone: "success", text: declared ? "La llave de referencia se retiró; sigue reservada." : "La llave de referencia quedó declarada." });
      router.refresh();
    } catch (failure) {
      onResult({ tone: "danger", text: failure instanceof Error ? failure.message : "No se pudo guardar la llave." });
    } finally {
      setBusy(false);
      setOpen(false);
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => {
          onResult(null);
          setOpen(true);
        }}
        disabled={disabled || busy}
        data-tooltip={action}
        aria-label={`${action} de ${name}`}
        aria-pressed={declared}
        className={`${btnRowPrimary} ${declared ? "!border-primary-soft-border !bg-primary-soft" : ""}`.trim()}
      >
        <KeyRound className="h-4 w-4" strokeWidth={declared ? 2.5 : 1.75} aria-hidden="true" />
      </button>

      <ConfirmDialog
        open={open}
        title={`${action} de referencia`}
        description={
          declared
            ? `«${label}» dejará de ser la llave con la que otros catálogos referencian estos registros. El campo queda reservado: solo él podrá volver a declararse.`
            : `Otros catálogos referenciarán los registros de este por «${label}». Una vez declarada, la llave queda reservada en ese campo y no se puede cambiar a otro.`
        }
        confirmLabel={action}
        confirmIcon={<KeyRound className="h-4 w-4" aria-hidden="true" />}
        tone={declared ? "danger" : "primary"}
        loading={busy}
        loadingLabel={declared ? "Retirando..." : "Declarando..."}
        onConfirm={() => void save()}
        onCancel={() => setOpen(false)}
      />
    </>
  );
}

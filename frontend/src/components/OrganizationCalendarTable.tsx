"use client";

import { Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import FormActions from "@/components/ui/FormActions";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import SectionCard from "@/components/ui/SectionCard";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { objectivePlansApi, type ObjectivePlansPort } from "@/lib/objectivePlanApi";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

// «Tabla de días» de la organización: de ella salen los periodos de los planes de objetivos. Se dibuja solo si la función existe en el entorno; el backend exige superadministrador para guardar.
export default function OrganizationCalendarTable({ organizationId, port = objectivePlansApi }: { organizationId: string; port?: ObjectivePlansPort }) {
  const [saved, setSaved] = useState<string | null>(null);
  const [table, setTable] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const unsaved = useUnsavedChanges({ dirty: saved !== null && table !== saved, busy });

  useEffect(() => {
    let live = true;

    // Planes apagados (404) o sin preparar: la sección no aparece.
    port.calendarTable(organizationId).then(
      (found) => {
        if (!live || !found.disponible) return;
        setSaved(found.tabla);
        setTable(found.tabla);
      },
      () => {},
    );

    return () => {
      live = false;
    };
  }, [port, organizationId]);

  if (saved === null) return null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const result = await port.saveCalendarTable(organizationId, table);
      setSaved(result.tabla);
      setTable(result.tabla);
      setNotice("Tabla de días guardada.");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Ocurrió un error inesperado.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate className="rounded-lg border border-line bg-surface">
      <div className="p-5 sm:p-6">
        <SectionCard title="Tabla de días" description="Calendario del que los planes de objetivos toman sus periodos.">
          <div className="space-y-3">
            <FormField label="Tabla" htmlFor="calendar-table" hint="proyecto.dataset.tabla, con las columnas mes_nissan, periodo, periodo_desde y periodo_hasta. Vacío = sin tabla.">
              <input id="calendar-table" className={inputClass} value={table} maxLength={300} spellCheck={false} onChange={(event) => setTable(event.target.value)} />
            </FormField>
            {error && <Alert tone="danger">{error}</Alert>}
            {notice && <Alert tone="success">{notice}</Alert>}
          </div>
        </SectionCard>
      </div>
      <FormActions card>
        <LoadingButton type="submit" variant="primary" loading={busy} loadingLabel="Guardando" icon={<Save className="h-4 w-4" aria-hidden="true" />} disabled={table === saved}>
          Guardar
        </LoadingButton>
      </FormActions>
      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

"use client";

import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import CatalogFieldEditor from "@/components/CatalogFieldEditor";
import CatalogFieldList from "@/components/CatalogFieldList";
import LoadingButton from "@/components/ui/LoadingButton";
import { btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { calculatedFieldsEnabled } from "@/lib/calculatedFields";
import {
  MSG_FIX_FIELDS,
  addRow,
  emptyRow,
  firstInvalidRow,
  hasProblems,
  removeRow,
  rowProblems,
  saveRows,
  updateRow,
  type FieldRow,
  type RowProblems,
} from "@/lib/fieldBuilder";
import type { CatalogField } from "@/services/catalogSchema";

interface NewCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  nextOrden: number;
  // Campos ya creados del catalogo: las formulas de un campo calculado los referencian por campo_id, asi que un calculado se agrega DESPUES de crear los normales.
  fields?: CatalogField[];
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Constructor de campos: lista a la izquierda, editor del campo seleccionado a la derecha. Todos los campos se configuran antes de crear; el guardado sigue siendo uno por campo,
// en orden, deteniendose en el primer error (la logica vive en lib/fieldBuilder.ts).
export default function NewCatalogFieldForm({
  organizationId,
  catalogId,
  nextOrden,
  fields = [],
}: NewCatalogFieldFormProps) {
  const router = useRouter();

  // Solo oculta la interfaz mientras el backend no tenga la funcion habilitada; el backend decide (con su bandera apagada responde 409/400).
  const calculatedEnabled = calculatedFieldsEnabled();

  const [rows, setRows] = useState<FieldRow[]>(() => [emptyRow(1, nextOrden)]);
  const [selectedId, setSelectedId] = useState(1);
  const [submitting, setSubmitting] = useState(false);
  const [showProblems, setShowProblems] = useState(false);
  const [generalError, setGeneralError] = useState<string | null>(null);

  const nextId = useRef(2);
  // Un segundo envio (Enter repetido, doble clic antes de que React pinte) no arranca otro guardado.
  const saving = useRef(false);

  const selected = rows.find((row) => row.id === selectedId) ?? rows[0];

  function changeRow(id: number, changes: Partial<FieldRow>) {
    setRows((current) => updateRow(current, id, changes));
  }

  function handleAdd() {
    const id = nextId.current++;
    const next = addRow({ rows, selectedId }, nextOrden, id);

    setRows(next.rows);
    setSelectedId(next.selectedId);
  }

  function handleRemove(id: number) {
    const next = removeRow({ rows, selectedId }, id);

    setRows(next.rows);
    setSelectedId(next.selectedId);
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (saving.current) {
      return;
    }

    setGeneralError(null);

    // Los campos no seleccionados no estan en pantalla: se revisan todos antes de enviar nada y se muestra el primero con problemas.
    const invalid = firstInvalidRow(rows, fields);

    if (invalid) {
      setShowProblems(true);
      setSelectedId(invalid.row.id);
      setGeneralError(MSG_FIX_FIELDS);
      return;
    }

    saving.current = true;
    setSubmitting(true);

    try {
      const result = await saveRows(
        rows,
        fields,
        (payload) =>
          authFetch(`${API_URL}/catalogs/${catalogId}/fields`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          }),
        changeRow,
      );

      if (result.outcome === "stopped") {
        setSelectedId(result.failedId);
        return;
      }

      router.push(
        `/organizations/${organizationId}/catalogs/${catalogId}/fields`
      );
      router.refresh();
    } finally {
      saving.current = false;
      setSubmitting(false);
    }
  }

  const problems: RowProblems = showProblems && selected.status !== "done" ? rowProblems(selected, fields) : {};
  // Despues de un intento de crear, la lista marca todos los campos con datos por completar (no solo el visible).
  const incompleteIds = showProblems ? rows.filter((row) => row.status !== "done" && hasProblems(rowProblems(row, fields))).map((row) => row.id) : [];

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-6">
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
        <CatalogFieldList
          rows={rows}
          fields={fields}
          selectedId={selected.id}
          onSelect={setSelectedId}
          onAdd={handleAdd}
          onRemove={handleRemove}
          disabled={submitting}
          incompleteIds={incompleteIds}
        />

        <CatalogFieldEditor
          key={selected.id}
          row={selected}
          position={rows.indexOf(selected) + 1}
          fields={fields}
          calculatedEnabled={calculatedEnabled}
          disabled={submitting}
          problems={problems}
          onChange={(changes) => changeRow(selected.id, changes)}
        />
      </div>

      {generalError && (
        <div role="alert" className="rounded-lg border border-danger/30 bg-danger-soft p-4 text-sm text-danger">
          {generalError}
        </div>
      )}

      <div className="flex justify-end gap-3">

        <button
          type="button"
          onClick={() => router.push(`/organizations/${organizationId}/catalogs/${catalogId}/fields`)}
          disabled={submitting}
          className={btnSecondary}
        >
          Cancelar
        </button>

        <LoadingButton type="submit" loading={submitting} loadingLabel="Guardando campos...">
          Crear campos
        </LoadingButton>

      </div>
    </form>
  );
}

"use client";

import { Plus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import Card from "@/components/ui/Card";
import { inputClass } from "@/components/ui/FormField";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import CalculatedFormulaEditor from "@/components/CalculatedFormulaEditor";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_CALCULATED_NOT_CAPTURED,
  buildFormula,
  calculatedFieldsEnabled,
  emptyDraft,
  resultTypeOf,
  validateDraft,
  type FormulaDraft,
} from "@/lib/calculatedFields";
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

const FIELD_TYPES = [
  "STRING",
  "INT64",
  "NUMERIC",
  "BOOL",
  "DATE",
  "DATETIME",
  "TIMESTAMP",
  "IMAGEN",
];

type RowStatus = "idle" | "saving" | "done" | "error";

interface FieldRow {
  id: number;
  // Normal (comportamiento de siempre) o calculado (solo si la funcion esta habilitada en la interfaz).
  kind: "normal" | "calculated";
  draft: FormulaDraft;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio: boolean;
  orden: number;
  status: RowStatus;
  error?: string;
}

let nextRowId = 1;

function emptyRow(orden: number): FieldRow {
  return {
    id: nextRowId++,
    kind: "normal",
    draft: emptyDraft(),
    nombre_campo: "",
    etiqueta: "",
    tipo: "STRING",
    obligatorio: false,
    orden,
    status: "idle",
  };
}

export default function NewCatalogFieldForm({
  organizationId,
  catalogId,
  nextOrden,
  fields = [],
}: NewCatalogFieldFormProps) {
  const router = useRouter();

  // Solo oculta la interfaz mientras el backend no tenga la funcion habilitada; el backend decide (con su bandera apagada responde 409/400).
  const calculatedEnabled = calculatedFieldsEnabled();

  const [rows, setRows] = useState<FieldRow[]>([
    emptyRow(nextOrden),
  ]);

  const [submitting, setSubmitting] = useState(false);
  const [generalError, setGeneralError] = useState<string | null>(
    null
  );

  function updateRow(
    id: number,
    changes: Partial<FieldRow>
  ) {
    setRows((current) =>
      current.map((row) =>
        row.id === id ? { ...row, ...changes } : row
      )
    );
  }

  function addRow() {
    const maxOrden = rows.reduce(
      (max, row) => Math.max(max, row.orden),
      nextOrden - 1
    );

    setRows((current) => [
      ...current,
      emptyRow(maxOrden + 1),
    ]);
  }

  function removeRow(id: number) {
    setRows((current) =>
      current.length > 1
        ? current.filter((row) => row.id !== id)
        : current
    );
  }

  async function handleSubmit(
    event: React.FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    setGeneralError(null);

    const pending = rows.filter(
      (row) => row.status !== "done"
    );

    if (pending.length === 0) {
      router.push(
        `/organizations/${organizationId}/catalogs/${catalogId}/fields`
      );
      router.refresh();
      return;
    }

    setSubmitting(true);

    for (const row of pending) {
      updateRow(row.id, { status: "saving", error: undefined });

      try {
        let payload: Record<string, unknown>;

        if (row.kind === "calculated") {
          // Validacion de UX (el backend vuelve a validar todo): evita un viaje con una formula incompleta.
          const problems = validateDraft(row.draft, fields);

          if (problems.length > 0) {
            updateRow(row.id, { status: "error", error: problems[0] });
            setSubmitting(false);
            return;
          }

          // Un campo calculado no manda tipo (lo decide la formula) ni es obligatorio.
          payload = {
            nombre_campo: row.nombre_campo.trim().toUpperCase(),
            etiqueta: row.etiqueta,
            obligatorio: false,
            orden: row.orden,
            calculo: buildFormula(row.draft),
          };
        } else {
          payload = {
            nombre_campo: row.nombre_campo.trim().toUpperCase(),
            etiqueta: row.etiqueta,
            tipo: row.tipo,
            obligatorio: row.obligatorio,
            orden: row.orden,
          };
        }

        const response = await authFetch(
          `${API_URL}/catalogs/${catalogId}/fields`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          }
        );

        if (!response.ok) {
          const errorData = await response.json();

          updateRow(row.id, {
            status: "error",
            error:
              errorData.detail || "No se pudo crear el campo",
          });

          setSubmitting(false);
          return;
        }

        updateRow(row.id, { status: "done" });

      } catch (err) {
        updateRow(row.id, {
          status: "error",
          error:
            err instanceof Error
              ? err.message
              : "Ocurrió un error inesperado",
        });

        setSubmitting(false);
        return;
      }
    }

    setSubmitting(false);

    router.push(
      `/organizations/${organizationId}/catalogs/${catalogId}/fields`
    );
    router.refresh();
  }

  const rowGrid =
    "sm:grid-cols-2 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1.2fr)_9rem_6rem_7rem_2rem]";

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <Card padded={false}>
        <div
          className={`hidden gap-3 border-b border-line bg-primary-soft/50 px-4 py-2.5 text-xs font-semibold uppercase tracking-wide text-muted xl:grid ${rowGrid}`}
        >
          <span>Nombre del campo</span>
          <span>Etiqueta visible</span>
          <span>Tipo</span>
          <span>Orden</span>
          <span>Obligatorio</span>
          <span />
        </div>

        <div className="divide-y divide-line">
          {rows.map((row, index) => {
            const disabled =
              row.status === "saving" || row.status === "done";

            const labelClass =
              "mb-1 block text-xs font-medium text-muted xl:sr-only";

            return (
              <div
                key={row.id}
                className={`px-4 py-3 ${
                  row.status === "done"
                    ? "bg-success-soft"
                    : row.status === "error"
                      ? "bg-danger-soft"
                      : ""
                }`}
              >
                {calculatedEnabled && (
                  <fieldset className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-2" disabled={disabled}>
                    <legend className="sr-only">Tipo de campo</legend>
                    <span className="text-xs font-medium text-muted" aria-hidden="true">
                      Tipo de campo:
                    </span>

                    <label className="flex items-center gap-2 text-sm text-ink">
                      <input
                        type="radio"
                        name={`kind-${row.id}`}
                        checked={row.kind === "normal"}
                        onChange={() => updateRow(row.id, { kind: "normal" })}
                        className="accent-primary"
                      />
                      Normal
                    </label>

                    <label className="flex items-center gap-2 text-sm text-ink">
                      <input
                        type="radio"
                        name={`kind-${row.id}`}
                        checked={row.kind === "calculated"}
                        onChange={() => updateRow(row.id, { kind: "calculated", obligatorio: false })}
                        className="accent-primary"
                      />
                      Calculado
                    </label>
                  </fieldset>
                )}

                <div className={`grid items-end gap-3 ${rowGrid}`}>
                  <div>
                    <label
                      htmlFor={`nombre-${row.id}`}
                      className={labelClass}
                    >
                      Nombre del campo *
                    </label>

                    <input
                      id={`nombre-${row.id}`}
                      type="text"
                      required
                      disabled={disabled}
                      pattern="[A-Za-z0-9_\-]+"
                      title="Solo letras, números, guion y guion bajo"
                      placeholder="NUM_EMPLEADO"
                      value={row.nombre_campo}
                      onChange={(event) =>
                        updateRow(row.id, {
                          nombre_campo: event.target.value,
                        })
                      }
                      className={inputClass}
                    />
                  </div>

                  <div>
                    <label
                      htmlFor={`etiqueta-${row.id}`}
                      className={labelClass}
                    >
                      Etiqueta visible *
                    </label>

                    <input
                      id={`etiqueta-${row.id}`}
                      type="text"
                      required
                      disabled={disabled}
                      placeholder="Num Empleado"
                      value={row.etiqueta}
                      onChange={(event) =>
                        updateRow(row.id, {
                          etiqueta: event.target.value,
                        })
                      }
                      className={inputClass}
                    />
                  </div>

                  <div>
                    <label htmlFor={`tipo-${row.id}`} className={labelClass}>
                      Tipo *
                    </label>

                    {row.kind === "calculated" ? (
                      // Solo lectura: lo determina la operacion (el backend lo vuelve a inferir y manda).
                      <input
                        id={`tipo-${row.id}`}
                        type="text"
                        readOnly
                        disabled
                        value={resultTypeOf(row.draft, fields) ?? "—"}
                        aria-label="Tipo resultante (solo lectura)"
                        className={inputClass}
                      />
                    ) : (
                      <select
                        id={`tipo-${row.id}`}
                        required
                        disabled={disabled}
                        value={row.tipo}
                        onChange={(event) =>
                          updateRow(row.id, {
                            tipo: event.target.value,
                          })
                        }
                        className={inputClass}
                      >
                        {FIELD_TYPES.map((type) => (
                          <option key={type} value={type}>
                            {type}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>

                  <div>
                    <label htmlFor={`orden-${row.id}`} className={labelClass}>
                      Orden *
                    </label>

                    <input
                      id={`orden-${row.id}`}
                      type="number"
                      required
                      min={1}
                      disabled={disabled}
                      value={row.orden}
                      onChange={(event) =>
                        updateRow(row.id, {
                          orden: Number(event.target.value),
                        })
                      }
                      className={inputClass}
                    />
                  </div>

                  <div className="flex h-[2.4rem] items-center gap-2">
                    <input
                      id={`obligatorio-${row.id}`}
                      type="checkbox"
                      disabled={disabled || row.kind === "calculated"}
                      checked={row.kind === "calculated" ? false : row.obligatorio}
                      onChange={(event) =>
                        updateRow(row.id, {
                          obligatorio: event.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-line accent-primary"
                    />

                    <label
                      htmlFor={`obligatorio-${row.id}`}
                      className="text-sm font-medium text-ink"
                    >
                      Obligatorio
                    </label>
                  </div>

                  <div className="flex h-[2.4rem] items-center justify-between gap-2 xl:justify-end">
                    <span className="text-xs font-medium text-muted xl:hidden">
                      Campo {index + 1}
                    </span>

                    {rows.length > 1 && row.status !== "done" ? (
                      <button
                        type="button"
                        onClick={() => removeRow(row.id)}
                        disabled={submitting}
                        title="Quitar este campo de la lista"
                        aria-label="Quitar este campo de la lista"
                        className="rounded-lg p-1.5 text-danger transition hover:bg-danger-soft disabled:opacity-50"
                      >
                        <X className="h-4 w-4" aria-hidden="true" />
                      </button>
                    ) : (
                      <span className="h-4 w-4" />
                    )}
                  </div>
                </div>

                {row.kind === "calculated" && (
                  <div className="mt-4 space-y-2">
                    <p className="text-xs text-muted">
                      {MSG_CALCULATED_NOT_CAPTURED} No es obligatorio. Solo puede usar campos ya creados en este catálogo.
                    </p>

                    <CalculatedFormulaEditor
                      fields={fields}
                      draft={row.draft}
                      onChange={(draft) => updateRow(row.id, { draft })}
                      disabled={disabled}
                      idPrefix={`calc-${row.id}`}
                    />
                  </div>
                )}

                {(row.status === "done" ||
                  row.status === "saving" ||
                  row.error) && (
                  <p
                    className={`mt-2 text-sm ${
                      row.status === "error"
                        ? "text-danger"
                        : "text-success"
                    }`}
                  >
                    {row.status === "done" && "Campo creado"}
                    {row.status === "saving" && "Guardando..."}
                    {row.error}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      </Card>

      <button
        type="button"
        onClick={addRow}
        disabled={submitting}
        className={btnSecondary}
      >
        <Plus className="h-4 w-4" aria-hidden="true" />
        Agregar otro campo
      </button>

      {generalError && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft p-4 text-sm text-danger">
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

        <button
          type="submit"
          disabled={submitting}
          className={btnPrimary}
        >
          {submitting
            ? "Guardando..."
            : `Crear ${rows.length > 1 ? `${rows.length} campos` : "campo"}`}
        </button>

      </div>
    </form>
  );
}

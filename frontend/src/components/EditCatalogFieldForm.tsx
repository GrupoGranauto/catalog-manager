"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import type { CatalogField } from "@/services/catalogSchema";

interface EditCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  field: CatalogField;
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

export default function EditCatalogFieldForm({
  organizationId,
  catalogId,
  field,
}: EditCatalogFieldFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    setSaving(true);
    setError(null);

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const payload = {
        etiqueta: String(formData.get("etiqueta") || ""),
        tipo: String(formData.get("tipo") || "STRING"),
        obligatorio: formData.get("obligatorio") === "on",
        orden: Number(formData.get("orden") || field.orden),
      };

      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/fields/${field.campo_id}`,
        {
          method: "PUT",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify(payload),
        }
      );

      if (!response.ok) {
        const errorData = await response.json();

        throw new Error(
          errorData.detail || "No se pudo actualizar el campo"
        );
      }

      router.push(
        `/organizations/${organizationId}/catalogs/${catalogId}/fields`
      );

      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <SectionCard title="Definición del campo">
        <div className="grid gap-5 sm:grid-cols-2">

          <FormField
            label="Nombre del campo (columna en BigQuery)"
            htmlFor="nombre_campo_actual"
            hint="No se puede cambiar: ya es el nombre de la columna física."
            className="sm:col-span-2"
          >
            <input
              id="nombre_campo_actual"
              type="text"
              value={field.nombre_campo}
              disabled
              readOnly
              className={inputClass}
            />
          </FormField>

          <FormField label="Etiqueta visible" htmlFor="etiqueta" required>
            <input
              id="etiqueta"
              name="etiqueta"
              type="text"
              required
              defaultValue={field.etiqueta}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Orden"
            htmlFor="orden"
            required
          >
            <input
              id="orden"
              name="orden"
              type="number"
              required
              min={1}
              defaultValue={field.orden}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Tipo"
            htmlFor="tipo"
            required
            hint="Si la tabla física ya existe, cambiar el tipo aquí no altera la columna ya creada."
            className="sm:col-span-2"
          >
            <select
              id="tipo"
              name="tipo"
              required
              defaultValue={field.tipo.toUpperCase()}
              className={inputClass}
            >
              {FIELD_TYPES.map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </FormField>

          <div className="flex items-center gap-2 sm:col-span-2">
            <input
              id="obligatorio"
              name="obligatorio"
              type="checkbox"
              defaultChecked={field.obligatorio}
              className="h-4 w-4 rounded border-line accent-primary"
            />

            <label
              htmlFor="obligatorio"
              className="text-sm font-medium text-ink"
            >
              Obligatorio
            </label>
          </div>

        </div>
      </SectionCard>

      {error && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft p-4 text-sm text-danger">
          {error}
        </div>
      )}

      <div className="flex justify-end gap-3">

        <button
          type="button"
          onClick={() => router.back()}
          disabled={saving}
          className={btnSecondary}
        >
          Cancelar
        </button>

        <button
          type="submit"
          disabled={saving}
          className={btnPrimary}
        >
          {saving ? "Guardando..." : "Guardar cambios"}
        </button>

      </div>
    </form>
  );
}

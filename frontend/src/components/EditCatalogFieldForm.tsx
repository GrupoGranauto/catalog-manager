"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import {
  FIELD_TYPES,
  MSG_TYPE_LOCKED,
  MSG_TYPE_REPAIR,
  typeToSend,
  typesCompatibleWith,
  type TypeLock,
} from "@/lib/fieldTypes";
import type { CatalogField } from "@/services/catalogSchema";

interface EditCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  field: CatalogField;
  // Estado del tipo segun la tabla fisica (lo calcula la pagina con table-status): free = sin columna aun; locked = ya tiene columna, solo lectura;
  // repair = la columna existe con otro tipo, solo se puede volver a uno compatible con ella (`physicalType`).
  typeLock?: TypeLock;
  physicalType?: string | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function EditCatalogFieldForm({
  organizationId,
  catalogId,
  field,
  typeLock = "free",
  physicalType = null,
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
        // Con el tipo bloqueado el select va deshabilitado (no viaja en el formulario): se envia el actual. El backend lo exige igual.
        tipo: typeToSend(typeLock, field.tipo, String(formData.get("tipo") || "")),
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
            hint={typeLock === "locked" ? MSG_TYPE_LOCKED : typeLock === "repair" ? MSG_TYPE_REPAIR : "Podrás cambiarlo mientras la tabla física no tenga esta columna."}
            className="sm:col-span-2"
          >
            <select
              id="tipo"
              name="tipo"
              required
              disabled={typeLock === "locked"}
              defaultValue={field.tipo.toUpperCase()}
              className={inputClass}
            >
              {(typeLock === "repair" && physicalType ? [...typesCompatibleWith(physicalType)] : [...FIELD_TYPES]).map((type) => (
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
          onClick={() => router.push(`/organizations/${organizationId}/catalogs/${catalogId}/fields`)}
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

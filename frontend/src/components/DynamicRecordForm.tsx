"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import UploadZone from "@/components/ui/UploadZone";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import type { CatalogField } from "@/services/catalogSchema";

interface DynamicRecordFormProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];

  mode?: "create" | "edit";

  registroId?: string;

  initialData?: Record<string, unknown>;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function DynamicRecordForm({
  organizationId,
  catalogId,
  fields,
  mode = "create",
  registroId,
  initialData = {},
}: DynamicRecordFormProps) {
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

      const payload: Record<string, unknown> = {};

      const imageFiles: {
        fieldName: string;
        file: File;
      }[] = [];

      for (const field of fields) {
        const fieldName = field.nombre_campo;
        const fieldType = field.tipo.toUpperCase();

        const value = formData.get(fieldName);

        if (fieldType === "IMAGEN") {
          if (
            value instanceof File &&
            value.size > 0
          ) {
            imageFiles.push({
              fieldName,
              file: value,
            });
          }

          // En edición no mandamos FOTO al PUT
          // si no seleccionaron una nueva imagen.
          if (mode === "create") {
            payload[fieldName] = null;
          }

          continue;
        }

        if (value === null || value === "") {
          payload[fieldName] = null;
          continue;
        }

        switch (fieldType) {
          case "INT64":
            payload[fieldName] =
              Number.parseInt(
                value.toString(),
                10
              );
            break;

          case "NUMERIC":
            payload[fieldName] =
              Number(value.toString());
            break;

          case "BOOL":
            payload[fieldName] =
              value.toString() === "true";
            break;

          default:
            payload[fieldName] =
              value.toString();
        }
      }

      let finalRegistroId = registroId;

      if (mode === "create") {
        const createResponse = await authFetch(
          `${API_URL}/catalogs/${catalogId}/records`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          }
        );

        if (!createResponse.ok) {
          const errorData =
            await createResponse.json();

          throw new Error(
            errorData.detail ||
            "No se pudo crear el registro"
          );
        }

        const created =
          await createResponse.json();

        finalRegistroId =
          created.registro_id;
      }

      if (mode === "edit") {
        if (!registroId) {
          throw new Error(
            "No se encontró registro_id"
          );
        }

        const updateResponse = await authFetch(
          `${API_URL}/catalogs/${catalogId}/records/${registroId}`,
          {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          }
        );

        if (!updateResponse.ok) {
          const errorData =
            await updateResponse.json();

          throw new Error(
            errorData.detail ||
            "No se pudo actualizar el registro"
          );
        }
      }

      if (!finalRegistroId) {
        throw new Error(
          "No se pudo determinar registro_id"
        );
      }

      // Si hay imagen nueva, subirla después
      // de crear/actualizar el registro.
      for (const image of imageFiles) {
        const imageData = new FormData();

        imageData.append(
          "field_name",
          image.fieldName
        );

        imageData.append(
          "file",
          image.file
        );

        const uploadResponse = await authFetch(
          `${API_URL}/images/catalogs/${catalogId}/records/${finalRegistroId}`,
          {
            method: "POST",
            body: imageData,
          }
        );

        if (!uploadResponse.ok) {
          const errorData =
            await uploadResponse.json();

          throw new Error(
            errorData.detail ||
            "El registro se guardó, pero no se pudo subir la imagen"
          );
        }
      }

      router.push(
        `/organizations/${organizationId}/catalogs/${catalogId}`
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

  const imageFields = fields.filter(
    (field) => field.tipo.toUpperCase() === "IMAGEN"
  );

  const dataFields = fields.filter(
    (field) => field.tipo.toUpperCase() !== "IMAGEN"
  );

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <div
        className={
          imageFields.length > 0
            ? "grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]"
            : ""
        }
      >
        <SectionCard title="Información del registro">
          <div className="grid gap-5 md:grid-cols-2">
            {dataFields.map((field) => {
              const fieldName =
                field.nombre_campo;

              const fieldType =
                field.tipo.toUpperCase();

              const initialValue =
                initialData[fieldName];

              return (
                <FormField
                  key={field.campo_id}
                  label={field.etiqueta}
                  htmlFor={fieldName}
                  required={field.obligatorio}
                >
                  {fieldType === "BOOL" ? (
                    <select
                      id={fieldName}
                      name={fieldName}
                      required={field.obligatorio}
                      defaultValue={
                        initialValue === true
                          ? "true"
                          : initialValue === false
                            ? "false"
                            : ""
                      }
                      className={inputClass}
                    >
                      <option value="">
                        Seleccionar
                      </option>

                      <option value="true">
                        Sí
                      </option>

                      <option value="false">
                        No
                      </option>
                    </select>

                  ) : (
                    <input
                      id={fieldName}
                      name={fieldName}
                      type={getInputType(
                        field.tipo
                      )}
                      required={field.obligatorio}
                      defaultValue={
                        initialValue !== null &&
                          initialValue !== undefined
                          ? String(initialValue)
                          : ""
                      }
                      step={
                        fieldType === "NUMERIC"
                          ? "any"
                          : undefined
                      }
                      className={inputClass}
                    />
                  )}
                </FormField>
              );
            })}
          </div>
        </SectionCard>

        {imageFields.length > 0 && (
          <SectionCard
            title={imageFields.length > 1 ? "Imágenes" : "Fotografía"}
          >
            <div className="space-y-5">
              {imageFields.map((field) => {
                const fieldName =
                  field.nombre_campo;

                const initialValue =
                  initialData[fieldName];

                return (
                  <FormField
                    key={field.campo_id}
                    label={field.etiqueta}
                    htmlFor={fieldName}
                    required={mode === "create" && field.obligatorio}
                  >
                    {mode === "edit" &&
                      initialValue !== null &&
                      initialValue !== undefined &&
                      String(initialValue).trim() !== "" && (
                        <p className="mb-2 break-all text-sm text-muted">
                          Archivo actual: {String(initialValue)}
                        </p>
                      )}

                    <UploadZone
                      id={fieldName}
                      name={fieldName}
                      accept="image/jpeg,image/png,image/webp"
                      required={
                        mode === "create"
                          ? field.obligatorio
                          : false
                      }
                      title="Arrastra una imagen aquí o haz clic para seleccionar"
                      hint="Formatos: JPG, PNG, WEBP"
                      preview
                    />
                  </FormField>
                );
              })}
            </div>
          </SectionCard>
        )}
      </div>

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
          {saving
            ? "Guardando..."
            : mode === "edit"
              ? "Guardar cambios"
              : "Guardar"}
        </button>

      </div>
    </form>
  );
}

function getInputType(type: string) {
  switch (type.toUpperCase()) {
    case "INT64":
    case "NUMERIC":
      return "number";

    case "DATE":
      return "date";

    case "DATETIME":
    case "TIMESTAMP":
      return "datetime-local";

    default:
      return "text";
  }
}

"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useLayoutEffect, useRef, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import UploadZone from "@/components/ui/UploadZone";
import { btnSecondary } from "@/components/ui/buttons";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import { authFetch } from "@/lib/authFetch";
import { MSG_CALCULATED_NOT_CAPTURED, MSG_CALCULATED_ON_SAVE } from "@/lib/calculatedFields";
import {
  buildCreateEntityPayload,
  effectiveDateError,
  formatBusinessDate,
  rowVigenciaText,
} from "@/lib/catalogVigencia";
import { readTemporalFailure } from "@/lib/temporalErrors";
import {
  clampInput,
  fieldInputError,
  maxLengthNotice,
  needsValidation,
  parseNumericInput,
  stringCounter,
} from "@/lib/fieldLimits";
import type { CatalogField } from "@/services/catalogSchema";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";

interface DynamicRecordFormProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];

  mode?: "create" | "edit";

  registroId?: string;

  initialData?: Record<string, unknown>;

  // Catalogo con historial por vigencia: el alta lleva una fecha efectiva EXPLICITA y la edicion es una correccion en sitio (los campos que generan nueva vigencia y la clave no se editan aqui).
  historic?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Tipos con limite de entrada (docs/validacion-campos.md): sus valores se controlan para validar al escribir, pegar o autocompletar.
const LIMITED_TYPES = ["STRING", "INT64", "NUMERIC"];

function initialText(
  fieldType: string,
  value: unknown
): string {
  if (fieldType === "BOOL") {
    return value === true ? "true" : value === false ? "false" : "";
  }

  return value !== null && value !== undefined ? String(value) : "";
}

export default function DynamicRecordForm({
  organizationId,
  catalogId,
  fields,
  mode = "create",
  registroId,
  initialData = {},
  historic = false,
}: DynamicRecordFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  // Historico: fecha efectiva del alta (sin valor por omision: se elige a proposito).
  const [effectiveDate, setEffectiveDate] = useState("");
  const [dateTouched, setDateTouched] = useState(false);

  // Campo bloqueado en una correccion historica: la clave no se modifica y un campo versionado exige «Nueva vigencia» (el backend tambien lo rechaza).
  const lockReason = (field: CatalogField): string | null => {
    if (!historic || mode !== "edit") {
      return null;
    }

    if (field.clave_negocio === true) {
      return "La clave de negocio no se puede modificar.";
    }

    return field.versionado === true ? "Este campo genera una nueva vigencia: usa «Nueva vigencia» desde el historial del registro." : null;
  };

  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      fields
        .filter((field) =>
          !field.calculado &&
          LIMITED_TYPES.includes(field.tipo.toUpperCase())
        )
        .map((field) => [
          field.nombre_campo,
          initialText(field.tipo.toUpperCase(), initialData[field.nombre_campo]),
        ])
    )
  );

  // Campos de texto cuya ultima captura se recorto al maximo (aviso discreto, no un error) y cursor pendiente de restaurar tras recortar.
  const [clampedFields, setClampedFields] = useState<Record<string, boolean>>({});
  const caretRef = useRef<{ name: string; position: number } | null>(null);

  useLayoutEffect(() => {
    const pending = caretRef.current;

    if (!pending) {
      return;
    }

    caretRef.current = null;

    const element = document.getElementById(pending.name);

    if (element instanceof HTMLInputElement) {
      element.setSelectionRange(pending.position, pending.position);
    }
  }, [values]);

  // Error de cada campo con su texto ACTUAL (derivado: funciona igual al escribir, pegar o autocompletar). En una edicion, un valor sin cambios
  // (p. ej. un dato anterior al limite) no se valida.
  function errorOf(field: CatalogField, text: string): string | null {
    const type = field.tipo.toUpperCase();

    if (!LIMITED_TYPES.includes(type)) {
      return null;
    }

    if (!needsValidation(mode, text, initialText(type, initialData[field.nombre_campo]))) {
      return null;
    }

    return fieldInputError(field.etiqueta || field.nombre_campo, type, text);
  }

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    if (historic && mode === "create") {
      setDateTouched(true);

      if (effectiveDateError(effectiveDate)) {
        return;
      }
    }

    if (!submitGuard.tryStart()) {
      return;
    }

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

      // Se valida otra vez al enviar (cubre el autocompletado y cualquier cambio que no disparara el evento).
      const problems: string[] = [];

      for (const field of fields) {
        // Un campo calculado es de solo lectura: nunca forma parte del payload (el backend tambien lo rechaza con 400).
        if (field.calculado) {
          continue;
        }

        const fieldName = field.nombre_campo;
        const fieldType = field.tipo.toUpperCase();

        // Campo bloqueado (correccion historica): nunca forma parte del cuerpo.
        if (lockReason(field)) {
          continue;
        }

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

        const text = value === null ? "" : value.toString();

        // En edición solo se envía lo que cambió: lo demás no se revalida (dato anterior al límite) ni se reconvierte (sin pérdida de precisión).
        if (
          mode === "edit" &&
          text === initialText(fieldType, initialData[fieldName])
        ) {
          continue;
        }

        if (text === "") {
          payload[fieldName] = null;
          continue;
        }

        const problem = errorOf(field, text);

        if (problem) {
          problems.push(problem);
          continue;
        }

        switch (fieldType) {
          case "INT64":
          case "NUMERIC": {
            const parsed = parseNumericInput(fieldType, text);

            if (!parsed.ok) {
              problems.push(parsed.message);
            } else {
              payload[fieldName] = parsed.value;
            }

            break;
          }

          case "BOOL":
            payload[fieldName] = text === "true";
            break;

          default:
            payload[fieldName] = text;
        }
      }

      if (problems.length > 0) {
        setError(problems[0]);
        return;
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
            body: JSON.stringify(historic ? buildCreateEntityPayload(payload, effectiveDate) : payload),
          }
        );

        if (!createResponse.ok) {
          throw new Error((await readTemporalFailure(createResponse, "No se pudo crear el registro")).message);
        }

        const created =
          await createResponse.json();

        // El alta historica crea una ENTIDAD (version 1) y no devuelve registro_id; no hay imagenes en un historico.
        finalRegistroId = historic ? "entity" : created.registro_id;
      }

      if (mode === "edit") {
        if (!registroId) {
          throw new Error(
            "No se encontró registro_id"
          );
        }

        // Sin cambios en los datos no hay PUT (el backend exige al menos un campo); una imagen nueva se sube igual.
        if (Object.keys(payload).length > 0) {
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
            throw new Error((await readTemporalFailure(updateResponse, "No se pudo actualizar el registro")).message);
          }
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
      submitGuard.finish();
      setSaving(false);
    }
  }

  const imageFields = fields.filter(
    (field) => field.tipo.toUpperCase() === "IMAGEN"
  );

  const dataFields = fields.filter(
    (field) => field.tipo.toUpperCase() !== "IMAGEN"
  );

  const hasFieldErrors = dataFields.some(
    (field) =>
      !field.calculado &&
      errorOf(field, values[field.nombre_campo] ?? "") !== null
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
        <SectionCard title={historic && mode === "edit" ? "Corrección de la versión" : "Información del registro"}>
          {historic && mode === "edit" && (
            <div role="note" data-correction-note className="mb-5 rounded-lg border border-info-border bg-info-soft p-3 text-sm text-info">
              <p>
                Estás corrigiendo la versión {String(initialData["_version"] ?? "")} (vigente desde {rowVigenciaText(initialData).desde}
                {rowVigenciaText(initialData).baja ? `, fecha de baja ${rowVigenciaText(initialData).baja}` : ""}). Una corrección no crea una nueva vigencia.
              </p>
            </div>
          )}

          {historic && mode === "create" && (
            <div className="mb-5 max-w-sm">
              <FormField
                label="Fecha efectiva"
                htmlFor="fecha_efectiva"
                required
                hint="Primer día en que el registro está vigente."
                error={dateTouched ? effectiveDateError(effectiveDate) : null}
              >
                <input
                  id="fecha_efectiva"
                  name="fecha_efectiva"
                  type="date"
                  required
                  value={effectiveDate}
                  onChange={(event) => setEffectiveDate(event.target.value)}
                  aria-invalid={dateTouched && effectiveDateError(effectiveDate) !== null}
                  className={inputClass}
                />
              </FormField>
              {effectiveDate && !effectiveDateError(effectiveDate) && (
                <p className="mt-2 text-xs text-muted">Vigente desde el {formatBusinessDate(effectiveDate)}.</p>
              )}
            </div>
          )}

          <div className="grid gap-5 md:grid-cols-2">
            {dataFields.map((field) => {
              const fieldName =
                field.nombre_campo;

              const fieldType =
                field.tipo.toUpperCase();

              const initialValue =
                initialData[fieldName];

              // Campo calculado: se muestra deshabilitado para que se entienda que existe, sin `name` (no viaja en el formulario). Su valor sale de la vista de BigQuery;
              // tras guardar se vuelve a leer el registro, nunca se calcula en el navegador.
              if (field.calculado) {
                const hasValue =
                  initialValue !== null &&
                  initialValue !== undefined &&
                  String(initialValue) !== "";

                return (
                  <FormField
                    key={field.campo_id}
                    label={field.etiqueta}
                    htmlFor={fieldName}
                    hint={MSG_CALCULATED_NOT_CAPTURED}
                  >
                    <div className="flex items-center gap-3">
                      <input
                        id={fieldName}
                        type="text"
                        readOnly
                        disabled
                        aria-readonly="true"
                        value={mode === "edit" && hasValue ? String(initialValue) : ""}
                        placeholder={mode === "edit" ? "Sin valor" : MSG_CALCULATED_ON_SAVE}
                        className={inputClass}
                      />
                      <CalculatedBadge />
                    </div>
                  </FormField>
                );
              }

              const limited = LIMITED_TYPES.includes(fieldType);
              const text = values[fieldName] ?? "";
              const fieldError = limited ? errorOf(field, text) : null;
              const locked = lockReason(field);

              return (
                <FormField
                  key={field.campo_id}
                  label={field.etiqueta}
                  htmlFor={fieldName}
                  required={field.obligatorio}
                  error={fieldError}
                  hint={
                    locked
                      ? locked
                      : fieldType === "STRING" && text.length > 0
                      ? clampedFields[fieldName]
                        ? `${stringCounter(text)} · ${maxLengthNotice()}`
                        : stringCounter(text)
                      : undefined
                  }
                >
                  {fieldType === "BOOL" ? (
                    <select
                      id={fieldName}
                      name={fieldName}
                      required={field.obligatorio && !locked}
                      disabled={locked !== null}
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

                  ) : limited ? (
                    // Controlado: el límite se aplica sobre el VALOR (escribir, pegar, autocompletar), nunca sobre teclas. Sin el atributo nativo maxLength: cuenta unidades
                    // UTF-16 y rechazaría un texto válido con emoji; clampInput mide en caracteres Unicode como el backend. Un STRING no puede quedar con más del máximo; si
                    // el valor llegara más largo por otra vía, errorOf lo muestra y el formulario no se envía.
                    <input
                      id={fieldName}
                      name={fieldName}
                      type={getInputType(
                        field.tipo
                      )}
                      required={field.obligatorio && !locked}
                      disabled={locked !== null}
                      value={text}
                      onChange={(event) => {
                        const typed = event.target.value;

                        const result =
                          fieldType === "STRING"
                            ? clampInput(typed, text, event.target.selectionStart)
                            : { value: typed, caret: 0, clamped: false };

                        if (result.clamped) {
                          caretRef.current = { name: fieldName, position: result.caret };
                        }

                        setValues((current) => ({
                          ...current,
                          [fieldName]: result.value,
                        }));

                        setClampedFields((current) => ({
                          ...current,
                          [fieldName]: result.clamped,
                        }));
                      }}
                      step={
                        fieldType === "NUMERIC"
                          ? "any"
                          : undefined
                      }
                      aria-invalid={fieldError !== null}
                      className={inputClass}
                    />
                  ) : (
                    <input
                      id={fieldName}
                      name={fieldName}
                      type={getInputType(
                        field.tipo
                      )}
                      required={field.obligatorio && !locked}
                      disabled={locked !== null}
                      defaultValue={
                        initialValue !== null &&
                          initialValue !== undefined
                          ? String(initialValue)
                          : ""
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
        <Alert tone="danger">
          {error}
        </Alert>
      )}

      <FormActions>

        <button
          type="button"
          onClick={() => router.back()}
          disabled={saving}
          className={btnSecondary}
        >
          Cancelar
        </button>

        <LoadingButton type="submit" loading={saving} loadingLabel="Guardando..." disabled={hasFieldErrors}>
          {mode === "edit" ? (historic ? "Guardar corrección" : "Guardar cambios") : "Guardar"}
        </LoadingButton>

      </FormActions>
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

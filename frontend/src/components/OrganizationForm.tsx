"use client";

import { Plus, Save, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useRef, useState } from "react";

import OrganizationAppearanceFields, { MSG_INVALID_COLOR } from "@/components/OrganizationAppearanceFields";
import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnSecondary } from "@/components/ui/buttons";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { normalizeHex, resolveIconColors } from "@/lib/orgColors";
import { ORGANIZATIONS_CHANGED_EVENT } from "@/lib/sidebarMenu";
import type { Organization } from "@/types/organization";
import { useFieldProblems } from "@/lib/useFieldProblems";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useFormDirty, useUnsavedChanges } from "@/lib/useUnsavedChanges";
import Alert from "@/components/ui/Alert";

interface OrganizationFormProps {
  organization?: Organization;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function OrganizationForm({
  organization,
}: OrganizationFormProps) {
  const router = useRouter();
  const isEdit = Boolean(organization);

  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  // Colores del icono: solo estado del formulario hasta pulsar Guardar (restablecer tampoco guarda).
  const initialColors = resolveIconColors(organization);
  const [name, setName] = useState(organization?.nombre ?? "");
  const [iconBackground, setIconBackground] = useState(initialColors.background);
  const [iconText, setIconText] = useState(initialColors.text);
  const formRef = useRef<HTMLFormElement>(null);
  const fieldProblems = useFieldProblems(formRef);
  const formDirty = useFormDirty(formRef);
  const unsaved = useUnsavedChanges({
    dirty: formDirty.dirty || iconBackground !== initialColors.background || iconText !== initialColors.text,
    busy: saving,
  });

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!fieldProblems.validate()) {
      return;
    }

    const background = normalizeHex(iconBackground);
    const text = normalizeHex(iconText);

    if (!background || !text) {
      setError(`Color del icono no válido. ${MSG_INVALID_COLOR}`);
      document.getElementById(background ? "color_icono_texto_hex" : "color_icono_fondo_hex")?.focus();
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    let completed = false;

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const payload = {
        nombre: String(formData.get("nombre") || "").trim(),
        codigo: String(formData.get("codigo") || "").toUpperCase(),
        proyecto_bigquery: String(formData.get("proyecto_bigquery") || ""),
        dataset_catalogos: String(formData.get("dataset_catalogos") || ""),
        ruta_ftp_base: String(formData.get("ruta_ftp_base") || "") || null,
        url_publica_base: String(formData.get("url_publica_base") || "") || null,
        color_icono_fondo: background,
        color_icono_texto: text,
      };

      const url = isEdit
        ? `${API_URL}/organizations/${organization!.organizacion_id}`
        : `${API_URL}/organizations`;

      const response = await authFetch(url, {
        method: isEdit ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!response.ok) {
        // Un fallo del servidor puede no traer JSON: se muestra el mensaje propio, no el error tecnico.
        const errorData: unknown = await response.json().catch(() => null);
        const fallback = isEdit ? "No se pudo actualizar la organización" : "No se pudo crear la organización";

        // El rechazo puede venir como texto o como {code, message}: en ambos casos se muestra el motivo.
        throw new Error(parseApiError(response.status, errorData, fallback).message);
      }

      // El menú lateral vuelve a leer las organizaciones para mostrar al instante los nuevos colores.
      window.dispatchEvent(new Event(ORGANIZATIONS_CHANGED_EVENT));

      completed = true;
      unsaved.leave(() => {
        router.push("/");
        router.refresh();
      });

    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      // Ya guardado, el formulario sigue bloqueado hasta salir (sin un segundo envio).
      if (!completed) {
        submitGuard.finish();
        setSaving(false);
      }
    }
  }

  return (
    <form
      ref={formRef}
      onSubmit={handleSubmit}
      onChange={(event) => {
        formDirty.check();
        fieldProblems.clear(event);
      }}
      noValidate
      className="rounded-lg border border-line bg-surface"
      data-work-surface="organization"
    >
      <div className="space-y-6 p-5 sm:p-6">
      <div className="space-y-6" inert={saving}>
      <SectionCard title="Información general">
        <div className="grid gap-5 sm:grid-cols-2">
          <FormField label="Nombre" htmlFor="nombre" required error={fieldProblems.problems.nombre}>
            <input
              id="nombre"
              name="nombre"
              type="text"
              required
              defaultValue={organization?.nombre}
              onChange={(event) => setName(event.target.value)}
              className={inputClass}
            />
          </FormField>

          <FormField label="Código" htmlFor="codigo" required error={fieldProblems.problems.codigo}>
            <input
              id="codigo"
              name="codigo"
              type="text"
              required
              pattern="[A-Za-z0-9_\-]+"
              title="Solo letras, números, guion y guion bajo"
              placeholder="HUERPEL"
              defaultValue={organization?.codigo}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Proyecto de BigQuery"
            htmlFor="proyecto_bigquery"
            required
            error={fieldProblems.problems.proyecto_bigquery}
          >
            <input
              id="proyecto_bigquery"
              name="proyecto_bigquery"
              type="text"
              required
              placeholder="base-maestra-huerpel"
              defaultValue={organization?.proyecto_bigquery}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Dataset de catálogos"
            htmlFor="dataset_catalogos"
            required
            error={fieldProblems.problems.dataset_catalogos}
          >
            <input
              id="dataset_catalogos"
              name="dataset_catalogos"
              type="text"
              required
              placeholder="raw_catalogos"
              defaultValue={organization?.dataset_catalogos}
              className={inputClass}
            />
          </FormField>
        </div>
      </SectionCard>

      <SectionCard title="Almacenamiento de imágenes">
        <div className="grid gap-5 sm:grid-cols-2">
          <FormField label="Ruta FTP base" htmlFor="ruta_ftp_base">
            <input
              id="ruta_ftp_base"
              name="ruta_ftp_base"
              type="text"
              placeholder="/public_html/Fotos/Huerpel/APV/"
              defaultValue={organization?.ruta_ftp_base || ""}
              className={inputClass}
            />
          </FormField>

          <FormField label="URL pública base" htmlFor="url_publica_base">
            <input
              id="url_publica_base"
              name="url_publica_base"
              type="text"
              defaultValue={organization?.url_publica_base || ""}
              className={inputClass}
            />
          </FormField>
        </div>
      </SectionCard>

      <OrganizationAppearanceFields
        name={name}
        background={iconBackground}
        text={iconText}
        onBackgroundChange={setIconBackground}
        onTextChange={setIconText}
      />
      </div>

      {error && (
        <Alert tone="danger">
          {error}
        </Alert>
      )}

      </div>

      <FormActions card>
        <button
          type="button"
          onClick={() => unsaved.request(() => router.push("/"))}
          disabled={saving}
          className={btnSecondary}
        >
          <X className="h-4 w-4" aria-hidden="true" />
          Cancelar
        </button>

        <LoadingButton
          type="submit"
          icon={isEdit ? <Save className="h-4 w-4" aria-hidden="true" /> : <Plus className="h-4 w-4" aria-hidden="true" />}
          loading={saving}
          loadingLabel={isEdit ? "Guardando..." : "Creando organización..."}
        >
          {isEdit ? "Guardar" : "Crear organización"}
        </LoadingButton>
      </FormActions>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

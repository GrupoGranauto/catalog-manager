"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import StatCard from "@/components/ui/StatCard";
import UploadZone from "@/components/ui/UploadZone";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { FOLDER_MAX_LENGTH, folderNameError, folderNameLiveError } from "@/lib/catalogFolder";
import { clampInput } from "@/lib/fieldLimits";

interface NewCatalogFormProps {
  organizationId: string;
}

interface ImportResult {
  catalogo_id: string;
  campos_creados: string[];
  registros_insertados: number;
  errores: string[];
}

interface PreviewField {
  nombre_campo: string;
  etiqueta_original: string;
  tipo: string;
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

export default function NewCatalogForm({
  organizationId,
}: NewCatalogFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [permiteImagenes, setPermiteImagenes] = useState(false);
  // Nombre (no ruta) de la carpeta de imagenes de ESTE catalogo; el backend arma la ruta dentro de la carpeta FTP de la organizacion.
  const [carpetaImagenes, setCarpetaImagenes] = useState("");
  const [importResult, setImportResult] = useState<ImportResult | null>(null);
  const [hasFile, setHasFile] = useState(false);
  const [previewFields, setPreviewFields] = useState<PreviewField[] | null>(null);
  const [previewTotalFilas, setPreviewTotalFilas] = useState(0);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  async function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0] || null;

    setPreviewFields(null);
    setPreviewError(null);

    if (!file) {
      setHasFile(false);
      return;
    }

    setHasFile(true);
    setPreviewLoading(true);

    try {
      const uploadData = new FormData();
      // El backend valida el permiso del usuario sobre esta organización (A-08).
      uploadData.append("organization_id", organizationId);
      uploadData.append("file", file);

      const response = await authFetch(`${API_URL}/catalogs/preview-file`, {
        method: "POST",
        body: uploadData,
      });

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo leer el archivo");
      }

      const result = await response.json();

      setPreviewFields(result.fields);
      setPreviewTotalFilas(result.total_filas);

    } catch (err) {
      setPreviewError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      setPreviewLoading(false);
    }
  }

  function updatePreviewFieldType(index: number, tipo: string) {
    setPreviewFields((current) =>
      current
        ? current.map((f, i) => (i === index ? { ...f, tipo } : f))
        : current
    );
  }

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    setSaving(true);
    setError(null);
    setImportResult(null);

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const file = formData.get("archivo") as File | null;
      const campoNombreImagen = permiteImagenes
        ? String(formData.get("campo_nombre_imagen") || "") || null
        : null;

      // Con imagenes la carpeta es obligatoria; sin imagenes no se pide ni se envia.
      const carpetaError = permiteImagenes ? folderNameError(carpetaImagenes) : null;

      if (carpetaError) {
        setError(carpetaError);

        return;
      }

      if (file && file.size > 0) {
        const uploadData = new FormData();

        uploadData.append("organization_id", organizationId);
        uploadData.append("nombre", String(formData.get("nombre") || ""));
        uploadData.append("descripcion", String(formData.get("descripcion") || ""));
        uploadData.append("tabla_bigquery", String(formData.get("tabla_bigquery") || ""));
        uploadData.append("permite_imagenes", String(permiteImagenes));
        if (campoNombreImagen) {
          uploadData.append("campo_nombre_imagen", campoNombreImagen);
        }
        if (permiteImagenes) {
          uploadData.append("carpeta_imagenes", carpetaImagenes);
        }
        if (previewFields) {
          const fieldTypes = Object.fromEntries(
            previewFields.map((f) => [f.nombre_campo, f.tipo])
          );
          uploadData.append("field_types", JSON.stringify(fieldTypes));
        }
        uploadData.append("file", file);

        const response = await authFetch(`${API_URL}/catalogs/import-file`, {
          method: "POST",
          body: uploadData,
        });

        if (!response.ok) {
          const errorData = await response.json().catch(() => null);

          throw new Error(
            parseApiError(response.status, errorData, "No se pudo importar el archivo").message
          );
        }

        const result = await response.json();

        setImportResult(result);
        router.refresh();

        return;
      }

      const payload = {
        organizacion_id: organizationId,
        nombre: String(formData.get("nombre") || ""),
        descripcion: String(formData.get("descripcion") || ""),
        tabla_bigquery: String(formData.get("tabla_bigquery") || ""),
        permite_imagenes: permiteImagenes,
        campo_nombre_imagen: campoNombreImagen,
        ...(permiteImagenes ? { carpeta_imagenes: carpetaImagenes } : {}),
      };

      const response = await authFetch(`${API_URL}/catalogs`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(
          parseApiError(response.status, errorData, "No se pudo crear el catálogo").message
        );
      }

      const created = await response.json();

      router.push(
        `/organizations/${organizationId}/catalogs/${created.catalogo_id}/fields`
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

  if (importResult) {
    return (
      <div className="space-y-6">
        <div>
          <h2 className="text-lg font-semibold text-ink">
            Catálogo importado correctamente
          </h2>

          <p className="mt-1 text-sm text-muted">
            {importResult.campos_creados.length} campos creados, {importResult.registros_insertados} registros insertados.
          </p>
        </div>

        <div className="grid grid-cols-2 gap-4">
          <StatCard
            label="Campos creados"
            value={importResult.campos_creados.length}
            tone="primary"
          />
          <StatCard
            label="Registros insertados"
            value={importResult.registros_insertados}
            tone="success"
          />
        </div>

        {importResult.errores.length > 0 && (
          <SectionCard
            title={`${importResult.errores.length} fila(s) no se pudieron insertar`}
          >
            <ul className="list-disc space-y-1 pl-5 text-sm text-ink">
              {importResult.errores.slice(0, 10).map((err, i) => (
                <li key={i}>{err}</li>
              ))}
            </ul>

            {importResult.errores.length > 10 && (
              <p className="mt-2 text-sm text-muted">
                y {importResult.errores.length - 10} más...
              </p>
            )}
          </SectionCard>
        )}

        <div className="flex justify-end">
          <button
            type="button"
            onClick={() =>
              router.push(
                `/organizations/${organizationId}/catalogs/${importResult.catalogo_id}`
              )
            }
            className={btnPrimary}
          >
            Ver catálogo
          </button>
        </div>
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <SectionCard title="Datos del catálogo">
        <div className="grid gap-5">

          <FormField label="Nombre" htmlFor="nombre" required>
            <input
              id="nombre"
              name="nombre"
              type="text"
              required
              className={inputClass}
            />
          </FormField>

          <FormField label="Descripción" htmlFor="descripcion">
            <textarea
              id="descripcion"
              name="descripcion"
              rows={3}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Nombre de tabla física"
            htmlFor="tabla_bigquery"
            required
            hint="Se crea en el proyecto y dataset de la organización, ej: catalogo_asesores."
          >
            <input
              id="tabla_bigquery"
              name="tabla_bigquery"
              type="text"
              required
              pattern="[A-Za-z0-9_\-]+"
              title="Solo letras, números, guion y guion bajo"
              placeholder="catalogo_asesores"
              className={inputClass}
            />
          </FormField>

        </div>
      </SectionCard>

      <SectionCard
        title="Generar desde archivo (opcional)"
        description="Sube un .csv o .xlsx: la primera fila se usa como nombres de campo y el resto de filas se cargan como registros automáticamente. Si no subes archivo, defines los campos manualmente después."
      >
        <label htmlFor="archivo" className="sr-only">
          Generar desde archivo (opcional)
        </label>

        <UploadZone
          id="archivo"
          name="archivo"
          accept=".csv,.xlsx"
          onChange={handleFileChange}
          title="Arrastra tu archivo aquí o haz clic para seleccionar"
          hint="Formatos aceptados: CSV, XLSX"
        />

        {previewLoading && (
          <p className="mt-3 text-sm text-muted">Leyendo archivo...</p>
        )}

        {previewError && (
          <p className="mt-3 text-sm text-danger">{previewError}</p>
        )}

        {previewFields && (
          <div className="mt-4 overflow-hidden rounded-lg border border-line">
            <div className="border-b border-line bg-primary-soft/50 px-3 py-2 text-xs text-muted">
              {previewFields.length} campos detectados, {previewTotalFilas} filas de datos. Revisa el tipo de cada campo antes de crear el catálogo.
            </div>

            <div className="max-h-80 overflow-auto">
              <table className="min-w-full divide-y divide-line text-sm">
                <thead className="sticky top-0 bg-primary-soft">
                  <tr>
                    <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-muted">
                      Campo
                    </th>
                    <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-muted">
                      Tipo
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {previewFields.map((field, index) => (
                    <tr key={field.nombre_campo}>
                      <td className="whitespace-nowrap px-3 py-2 font-medium text-ink">
                        {field.nombre_campo}
                      </td>
                      <td className="px-3 py-2">
                        <select
                          value={field.tipo}
                          onChange={(event) =>
                            updatePreviewFieldType(index, event.target.value)
                          }
                          aria-label={`Tipo de ${field.nombre_campo}`}
                          className="rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                        >
                          {FIELD_TYPES.map((type) => (
                            <option key={type} value={type}>
                              {type}
                            </option>
                          ))}
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </SectionCard>

      <SectionCard title="Imágenes">
        <div className="space-y-4">
          <div className="flex items-center gap-2">
            <input
              id="permite_imagenes"
              name="permite_imagenes"
              type="checkbox"
              checked={permiteImagenes}
              onChange={(event) =>
                setPermiteImagenes(event.target.checked)
              }
              className="h-4 w-4 rounded border-line accent-primary"
            />

            <label
              htmlFor="permite_imagenes"
              className="text-sm font-medium text-ink"
            >
              Permite imágenes
            </label>
          </div>

          {permiteImagenes && (
            <div>
              <p className="mb-3 text-xs text-muted">
                Se creará automáticamente un campo <strong>FOTO</strong> (tipo IMAGEN)
                {hasFile
                  ? " además de las columnas del archivo."
                  : ", y también el campo de texto que nombra la imagen (si escribes su nombre abajo). Podrás editarlos después."}
              </p>

              <FormField
                label="Campo usado para nombrar la imagen"
                htmlFor="campo_nombre_imagen"
                hint={
                  hasFile
                    ? "Debe coincidir exactamente con el nombre de una columna del archivo (en mayúsculas)."
                    : "Se crea automáticamente como campo de texto con este nombre (por ejemplo ASESOR_IMG)."
                }
              >
                <input
                  id="campo_nombre_imagen"
                  name="campo_nombre_imagen"
                  type="text"
                  placeholder="ASESOR_IMG"
                  className={inputClass}
                />
              </FormField>

              <div className="mt-4">
                <FormField
                  label="Nombre de la carpeta de imágenes"
                  htmlFor="carpeta_imagenes"
                  required
                  error={folderNameLiveError(carpetaImagenes)}
                  hint="Carpeta propia de este catálogo dentro de la carpeta de la organización (por ejemplo APV o Gerentes generales). Solo el nombre, no una ruta."
                >
                  <input
                    id="carpeta_imagenes"
                    name="carpeta_imagenes"
                    type="text"
                    value={carpetaImagenes}
                    // El nombre solo admite ASCII: unidades UTF-16 y caracteres coinciden, así que el atributo nativo es exacto; el estado también queda acotado.
                    maxLength={FOLDER_MAX_LENGTH}
                    onChange={(event) =>
                      setCarpetaImagenes(clampInput(event.target.value, carpetaImagenes, event.target.selectionStart, FOLDER_MAX_LENGTH).value)
                    }
                    placeholder="Gerentes generales"
                    aria-invalid={folderNameLiveError(carpetaImagenes) !== null}
                    className={inputClass}
                  />
                </FormField>
              </div>
            </div>
          )}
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
          disabled={saving || previewLoading || (hasFile && !previewFields) || (permiteImagenes && folderNameError(carpetaImagenes) !== null)}
          className={btnPrimary}
        >
          {saving ? "Creando..." : "Crear catálogo"}
        </button>

      </div>
    </form>
  );
}

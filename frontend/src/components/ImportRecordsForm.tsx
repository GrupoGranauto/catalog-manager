"use client";

import { FileSpreadsheet } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useState, type ReactNode } from "react";

import Card from "@/components/ui/Card";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import SectionCard from "@/components/ui/SectionCard";
import StatCard from "@/components/ui/StatCard";
import Stepper from "@/components/ui/Stepper";
import UploadZone from "@/components/ui/UploadZone";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { MSG_IMPORT_CALCULATED_NOTE } from "@/lib/calculatedFields";

interface KeyOption {
  nombre_campo: string;
  etiqueta: string;
}

interface ImportRecordsFormProps {
  organizationId: string;
  catalogId: string;
  keyOptions: KeyOption[];
  // Campos calculados del catalogo: no van en el archivo ni pueden ser clave de duplicados (el backend tambien lo rechaza con 400).
  calculatedFields?: KeyOption[];
  // Panel informativo (columnas esperadas) que se muestra en el paso 1.
  children?: ReactNode;
}

interface ImportResult {
  registros_insertados: number;
  registros_actualizados: number;
  duplicados_omitidos: number;
  filas_omitidas: number;
  duplicados: string[];
  errores: string[];
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ImportRecordsForm({
  organizationId,
  catalogId,
  keyOptions,
  calculatedFields = [],
  children,
}: ImportRecordsFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const [downloadingTemplate, setDownloadingTemplate] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [keyFields, setKeyFields] = useState<string[]>([]);
  const [onDuplicate, setOnDuplicate] = useState<"skip" | "update">("skip");
  const [pendingFile, setPendingFile] = useState<File | null>(null);

  const calculatedNames = new Set(calculatedFields.map((field) => field.nombre_campo));
  const selectableKeys = keyOptions.filter((option) => !calculatedNames.has(option.nombre_campo));

  function toggleKey(name: string) {
    if (calculatedNames.has(name)) {
      return;
    }

    setKeyFields((current) =>
      current.includes(name)
        ? current.filter((n) => n !== name)
        : [...current, name]
    );
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    setError(null);
    setResult(null);

    const formData = new FormData(event.currentTarget);
    const file = formData.get("archivo") as File | null;

    if (!file || file.size === 0) {
      setError("Selecciona un archivo .csv o .xlsx");
      return;
    }

    if (keyFields.length > 0 && onDuplicate === "update") {
      // La importación continúa en runImport cuando se confirma el diálogo.
      setPendingFile(file);
      return;
    }

    await runImport(file);
  }

  async function runImport(file: File) {
    setPendingFile(null);
    setSaving(true);

    try {
      const uploadData = new FormData();
      uploadData.append("file", file);

      if (keyFields.length > 0) {
        uploadData.append("key_fields", JSON.stringify(keyFields.filter((name) => !calculatedNames.has(name))));
        uploadData.append("on_duplicate", onDuplicate);
      }

      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/import-records`,
        { method: "POST", body: uploadData }
      );

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo importar el archivo");
      }

      setResult(await response.json());
      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleDownloadTemplate() {
    setDownloadingTemplate(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/import-template`
      );

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo descargar la plantilla");
      }

      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");

      link.href = url;
      link.download = "plantilla_importacion.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();

      URL.revokeObjectURL(url);

    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      setDownloadingTemplate(false);
    }
  }

  const backToCatalog = () =>
    router.push(`/organizations/${organizationId}/catalogs/${catalogId}`);

  return (
    <div className="space-y-6">
      <ConfirmDialog
        open={pendingFile !== null}
        title="Actualizar registros existentes"
        description="Los registros que ya existan se ACTUALIZARÁN con los datos del archivo y se sobrescribirá lo que hayas editado en la app. ¿Continuar?"
        confirmLabel="Actualizar y continuar"
        onConfirm={() => pendingFile && runImport(pendingFile)}
        onCancel={() => setPendingFile(null)}
      />

      <Stepper steps={["Subir archivo", "Resultado"]} current={result ? 1 : 0} />

      {!result ? (
        <>
          <Card className="flex flex-wrap items-center justify-between gap-3 bg-primary-soft/40">
            <p className="max-w-xl text-sm text-muted">
              ¿Primera vez? Descarga la plantilla: trae las cabeceras en el
              orden correcto y una hoja &quot;Guía&quot; con el formato y un
              ejemplo de cada campo.
            </p>

            <button
              type="button"
              onClick={handleDownloadTemplate}
              disabled={downloadingTemplate}
              className={btnSecondary}
            >
              <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
              {downloadingTemplate ? "Generando..." : "Descargar plantilla"}
            </button>
          </Card>

          {children}

          {calculatedFields.length > 0 && (
            <Card className="bg-info-soft/40">
              <p className="text-sm text-ink">
                {MSG_IMPORT_CALCULATED_NOTE}{" "}
                <span className="text-muted">
                  Campos calculados de este catálogo: {calculatedFields.map((field) => field.nombre_campo).join(", ")}.
                </span>
              </p>
            </Card>
          )}

          <form onSubmit={handleSubmit} className="space-y-6">
            <SectionCard title="Archivo">
              <label htmlFor="archivo" className="sr-only">
                Archivo (.csv o .xlsx)
              </label>

              <UploadZone
                id="archivo"
                name="archivo"
                accept=".csv,.xlsx"
                title="Arrastra tu archivo aquí o haz clic para seleccionar"
                hint="Formatos aceptados: CSV, XLSX"
              />
            </SectionCard>

            <SectionCard
              title="Detectar duplicados por (opcional)"
              description="Elige el campo (o varios) que identifica a un registro, por ejemplo el ID. Si no eliges ninguno, todas las filas se agregan y pueden quedar duplicadas."
            >
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                {selectableKeys.map((option) => (
                  <label
                    key={option.nombre_campo}
                    className="flex items-center gap-2 text-sm text-ink"
                  >
                    <input
                      type="checkbox"
                      checked={keyFields.includes(option.nombre_campo)}
                      onChange={() => toggleKey(option.nombre_campo)}
                      className="h-4 w-4 rounded border-line accent-primary"
                    />
                    {option.nombre_campo}
                  </label>
                ))}
              </div>

              {keyFields.length > 0 && (
                <div className="mt-5 border-t border-line pt-4">
                  <p className="text-sm font-semibold text-ink">
                    Si el registro ya existe:
                  </p>

                  <label className="mt-2 flex items-start gap-2 text-sm text-ink">
                    <input
                      type="radio"
                      name="on_duplicate"
                      checked={onDuplicate === "skip"}
                      onChange={() => setOnDuplicate("skip")}
                      className="mt-1 accent-primary"
                    />
                    <span>
                      Omitirlo y avisarme{" "}
                      <span className="text-muted">
                        (no modifica nada existente)
                      </span>
                    </span>
                  </label>

                  <label className="mt-2 flex items-start gap-2 text-sm text-ink">
                    <input
                      type="radio"
                      name="on_duplicate"
                      checked={onDuplicate === "update"}
                      onChange={() => setOnDuplicate("update")}
                      className="mt-1 accent-primary"
                    />
                    <span>
                      Actualizarlo con los datos del archivo{" "}
                      <span className="text-muted">
                        (las celdas vacías no borran datos)
                      </span>
                    </span>
                  </label>
                </div>
              )}
            </SectionCard>

            {error && (
              <div className="rounded-lg border border-danger/30 bg-danger-soft p-4 text-sm text-danger">
                {error}
              </div>
            )}

            <div className="flex justify-end gap-3">
              <button
                type="button"
                onClick={backToCatalog}
                className={btnSecondary}
              >
                Volver al catálogo
              </button>

              <button type="submit" disabled={saving} className={btnPrimary}>
                {saving ? "Importando..." : "Importar registros"}
              </button>
            </div>
          </form>
        </>
      ) : (
        <div className="space-y-6">
          <div>
            <h2 className="text-lg font-semibold text-ink">
              Importación terminada
            </h2>

            <p className="mt-1 text-sm text-muted">
              Este es el resumen de lo que se hizo con el archivo.
            </p>
          </div>

          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatCard
              label="Insertados"
              value={result.registros_insertados}
              tone="success"
            />
            <StatCard
              label="Actualizados"
              value={result.registros_actualizados}
              tone="primary"
            />
            <StatCard
              label="Omitidos"
              value={result.duplicados_omitidos}
              tone="warning"
            />
            <StatCard
              label="Errores"
              value={result.filas_omitidas}
              tone="danger"
            />
          </div>

          {result.duplicados.length > 0 && (
            <SectionCard title="Duplicados omitidos">
              <ul className="list-disc space-y-1 pl-5 text-sm text-ink">
                {result.duplicados.slice(0, 15).map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>

              {result.duplicados.length > 15 && (
                <p className="mt-2 text-sm text-muted">
                  y {result.duplicados.length - 15} más...
                </p>
              )}
            </SectionCard>
          )}

          {result.errores.length > 0 && (
            <SectionCard title="Filas con error (no se insertaron)">
              <ul className="list-disc space-y-1 pl-5 text-sm text-ink">
                {result.errores.slice(0, 15).map((err, i) => (
                  <li key={i}>{err}</li>
                ))}
              </ul>

              {result.errores.length > 15 && (
                <p className="mt-2 text-sm text-muted">
                  y {result.errores.length - 15} más...
                </p>
              )}
            </SectionCard>
          )}

          <div className="flex justify-end gap-3">
            <button
              type="button"
              onClick={() => {
                setResult(null);
                setError(null);
              }}
              className={btnSecondary}
            >
              Importar otro archivo
            </button>

            <button type="button" onClick={backToCatalog} className={btnPrimary}>
              Volver al catálogo
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

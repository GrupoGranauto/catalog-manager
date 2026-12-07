"use client";

import { Plus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useRef, useState } from "react";

import CatalogCreationBusyNotice from "@/components/CatalogCreationBusyNotice";
import CatalogDatasetSelector from "@/components/CatalogDatasetSelector";
import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import SegmentedControl from "@/components/ui/SegmentedControl";
import StatCard from "@/components/ui/StatCard";
import UploadZone from "@/components/ui/UploadZone";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { FOLDER_MAX_LENGTH, folderNameError, folderNameLiveError } from "@/lib/catalogFolder";
import {
  CATALOG_TYPES,
  CATALOG_TYPE_HELP,
  CATALOG_TYPE_LABELS,
  MSG_IMPORT_ONLY_NORMAL,
  MSG_OBJECTIVES_NO_IMAGES,
  buildCreateCatalogPayload,
  effectiveCreationType,
  imagesAllowed,
  type CatalogType,
} from "@/lib/catalogType";
import { isCatalogCreationBusy, nextBusyAttempt } from "@/lib/catalogCreationBusy";
import { appendDataset, canSubmitDataset, datasetFailure } from "@/lib/catalogDataset";
import {
  VIGENCIA_MODES,
  VIGENCIA_MODE_HELP,
  VIGENCIA_MODE_LABELS,
  effectiveVigenciaMode,
  historicUnavailableReason,
  imagesUnavailableReason,
  objectivesUnavailableReason,
  type VigenciaMode,
} from "@/lib/catalogVigencia";
import { clampInput } from "@/lib/fieldLimits";
import { parseStructureFailure } from "@/lib/structureErrors";
import { useCatalogDatasets } from "@/lib/useCatalogDatasets";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";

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

// Diseno compacto (4B): secciones apiladas separadas por un filete, pares de campos en una fila desde md (una columna en movil) y ayudas junto a su control.
const SECTION_RULE = "border-t border-line pt-4 first:border-t-0 first:pt-0";
// Desde lg las dos secciones opcionales (archivo e imagenes) comparten fila; debajo de lg se apilan.
const OPTIONAL_ROW = `${SECTION_RULE} grid gap-x-6 gap-y-4 lg:grid-cols-2`;
// Campos de imagen: dos por fila desde md; dentro de la media columna de lg, uno por fila.
const IMAGE_FIELDS = "grid gap-x-6 gap-y-4 md:grid-cols-2 lg:grid-cols-1";
const TWO_COLUMNS = "grid gap-x-6 gap-y-4 md:grid-cols-2";
const GROUP_LABEL = "mb-2 block text-[13px] font-medium text-secondary";
const HELP = "text-xs text-muted";

export default function NewCatalogForm({
  organizationId,
}: NewCatalogFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  // Contencion temporal (409 CATALOG_CREATION_BUSY): numero del intento que la produjo (0 = ninguna). Es un aviso propio, no el error general; el formulario no se desmonta y conserva sus datos.
  const [busyAttempt, setBusyAttempt] = useState(0);
  const formRef = useRef<HTMLFormElement>(null);
  const [permiteImagenes, setPermiteImagenes] = useState(false);
  // Tipo de catalogo (normal por omision). Se elige AL CREAR y no se puede cambiar despues. Con un archivo adjunto el tipo efectivo es SIEMPRE normal (crear desde archivo = normal).
  const [catalogType, setCatalogType] = useState<CatalogType>("normal");
  // Modo de vigencia (actual por omision): dimension INDEPENDIENTE del tipo. Se elige AL CREAR y no se puede cambiar despues. Histórico no admite objetivos, imagenes ni crear desde archivo.
  const [vigenciaMode, setVigenciaMode] = useState<VigenciaMode>("actual");
  // Nombre (no ruta) de la carpeta de imagenes de ESTE catalogo; el backend arma la ruta dentro de la carpeta FTP de la organizacion.
  const [carpetaImagenes, setCarpetaImagenes] = useState("");
  const [importResult, setImportResult] = useState<ImportResult | null>(null);
  const [hasFile, setHasFile] = useState(false);
  const [previewFields, setPreviewFields] = useState<PreviewField[] | null>(null);
  const [previewTotalFilas, setPreviewTotalFilas] = useState(0);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  // Destino: opciones del backend para ESTA organizacion (sin cache; al cambiar de organizacion se reinician) y rechazo del servidor sobre el dataset elegido.
  const datasets = useCatalogDatasets(organizationId);
  const [datasetError, setDatasetError] = useState<string | null>(null);
  const datasetReady = canSubmitDataset(datasets.state);

  // Tipo EFECTIVO: con un archivo el catalogo siempre es normal (el backend tambien lo exige). Un catalogo de objetivos no admite imagenes.
  const effectiveType = effectiveCreationType(catalogType, hasFile);
  const effectiveMode = effectiveVigenciaMode(vigenciaMode, { type: effectiveType, hasFile });
  const historic = effectiveMode === "historico";
  const allowImages = imagesAllowed(effectiveType) && !historic;
  const historicBlockedReason = historicUnavailableReason({ type: effectiveType, hasFile });
  const objectivesBlockedReason = objectivesUnavailableReason(effectiveMode);
  const imagesBlockedReason = imagesUnavailableReason(effectiveMode);

  function handleDatasetChange(dataset: string) {
    setDatasetError(null);
    datasets.select(dataset);
  }

  // Un rechazo del servidor por el dataset (ya no permitido / ya no disponible): se explica junto al selector, se recargan las opciones y NO se reintenta ni se elige otro dataset en silencio.
  function handleDatasetFailure(errorData: unknown): string | null {
    const failure = datasetFailure(errorData);

    if (!failure) {
      return null;
    }

    if (failure.atSelector) {
      setDatasetError(failure.message);
    }

    if (failure.reload) {
      datasets.reload(true);
    }

    return failure.atSelector ? "" : failure.message;
  }

  function handleVigenciaChange(next: VigenciaMode) {
    setVigenciaMode(next);

    // Historico no admite imagenes: se apagan y se limpia lo que se hubiera escrito antes de cambiar el modo.
    if (next === "historico") {
      setPermiteImagenes(false);
      setCarpetaImagenes("");
    }
  }

  function handleTypeChange(next: CatalogType) {
    setCatalogType(next);

    // Objetivos no admite imagenes: se apaga y se limpia lo que se hubiera escrito antes de cambiar el tipo.
    if (!imagesAllowed(next)) {
      setPermiteImagenes(false);
      setCarpetaImagenes("");
    }
  }

  async function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0] || null;

    setPreviewFields(null);
    setPreviewError(null);

    if (!file) {
      setHasFile(false);
      return;
    }

    // Crear desde archivo = catalogo normal y con vigencia actual: si estaba elegido Objetivos o Histórico vuelve a Normal / Actual (no queda un bypass desde la interfaz).
    setCatalogType("normal");
    setHasFile(true);
    setVigenciaMode("actual");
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

    if (!datasetReady) {
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);
    setDatasetError(null);
    setImportResult(null);

    // El aviso de contencion anterior sigue visible (con el reintento deshabilitado) hasta que llega la respuesta de ESTE intento; al terminar se decide de nuevo.
    let busyOutcome = false;

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const file = formData.get("archivo") as File | null;
      const imagesOn = allowImages && permiteImagenes;
      const campoNombreImagen = imagesOn
        ? String(formData.get("campo_nombre_imagen") || "") || null
        : null;

      // Con imagenes la carpeta es obligatoria; sin imagenes no se pide ni se envia.
      const carpetaError = imagesOn ? folderNameError(carpetaImagenes) : null;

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
        // Dataset elegido entre las opciones cargadas (el default cargado se envia explicito). Nunca el proyecto.
        appendDataset(uploadData, datasets.state.selected);
        uploadData.append("permite_imagenes", String(imagesOn));
        if (campoNombreImagen) {
          uploadData.append("campo_nombre_imagen", campoNombreImagen);
        }
        if (imagesOn) {
          uploadData.append("carpeta_imagenes", carpetaImagenes);
        }
        // Crear desde archivo es siempre un catalogo normal: no se envia ningun tipo (el backend rechaza `objetivos` en este flujo).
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

          if (isCatalogCreationBusy(response.status, errorData)) {
            busyOutcome = true;

            return;
          }

          const datasetMessage = handleDatasetFailure(errorData);

          if (datasetMessage !== null) {
            if (datasetMessage) {
              setError(datasetMessage);
            }

            return;
          }

          throw new Error(
            parseApiError(response.status, errorData, "No se pudo importar el archivo").message
          );
        }

        const result = await response.json();

        setImportResult(result);
        router.refresh();

        return;
      }

      // Un catalogo de objetivos se crea VACIO (sin campos automaticos): los campos se configuran despues en la pantalla de campos.
      const payload = buildCreateCatalogPayload({
        organizationId,
        nombre: String(formData.get("nombre") || ""),
        descripcion: String(formData.get("descripcion") || ""),
        tablaBigquery: String(formData.get("tabla_bigquery") || ""),
        type: effectiveType,
        modoVigencia: effectiveMode,
        permiteImagenes: imagesOn,
        campoNombreImagen,
        carpetaImagenes,
        datasetBigquery: datasets.state.selected,
      });

      const response = await authFetch(`${API_URL}/catalogs`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        if (isCatalogCreationBusy(response.status, errorData)) {
          busyOutcome = true;

          return;
        }

        const datasetMessage = handleDatasetFailure(errorData);

        if (datasetMessage !== null) {
          if (datasetMessage) {
            setError(datasetMessage);
          }

          return;
        }

        // Tipo invalido o imagenes en objetivos: no deberian ocurrir desde esta pantalla; se muestran como error general con el codigo estable.
        const failure = parseStructureFailure(response.status, errorData);

        throw new Error(
          failure.kind === "catalog-type" ? failure.message : parseApiError(response.status, errorData, "No se pudo crear el catálogo").message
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
      submitGuard.finish();
      setSaving(false);
      setBusyAttempt((attempt) => nextBusyAttempt(attempt, busyOutcome));
    }
  }

  // Reintento MANUAL: reenvia el mismo formulario por el mismo camino de siempre (validacion nativa, guarda de envio, dataset, archivo). No hay logica paralela ni temporizadores.
  function handleRetry() {
    formRef.current?.requestSubmit();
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
    <form ref={formRef} onSubmit={handleSubmit} className="space-y-4">
      <SectionCard layout="stack" className={SECTION_RULE} title="Configuración" description="El tipo y la vigencia se eligen al crear el catálogo y no se pueden cambiar después; son independientes entre sí.">
        <div className={TWO_COLUMNS}>
          <div>
            <p className={GROUP_LABEL}>Tipo de catálogo</p>

            <SegmentedControl<CatalogType>
              ariaLabel="Tipo de catálogo"
              value={effectiveType}
              onChange={handleTypeChange}
              disabled={saving || hasFile}
              options={CATALOG_TYPES.map((type) => ({ value: type, label: CATALOG_TYPE_LABELS[type], disabled: type === "objetivos" && objectivesBlockedReason !== null }))}
            />

            <div className="mt-2 space-y-1">
              <p data-catalog-type-help className={HELP}>
                {CATALOG_TYPE_HELP[effectiveType]}
              </p>

              {objectivesBlockedReason && (
                <p data-historic-no-objectives role="note" className={HELP}>
                  {objectivesBlockedReason}
                </p>
              )}

              {hasFile && (
                <p data-import-normal-only role="note" className={HELP}>
                  {MSG_IMPORT_ONLY_NORMAL}
                </p>
              )}
            </div>
          </div>

          <div>
            <p className={GROUP_LABEL}>Vigencia</p>

            <SegmentedControl<VigenciaMode>
              ariaLabel="Vigencia del catálogo"
              value={effectiveMode}
              onChange={handleVigenciaChange}
              disabled={saving}
              options={VIGENCIA_MODES.map((mode) => ({ value: mode, label: VIGENCIA_MODE_LABELS[mode], disabled: mode === "historico" && historicBlockedReason !== null }))}
            />

            <div className="mt-2 space-y-1">
              <p data-vigencia-help className={HELP}>
                {VIGENCIA_MODE_HELP[effectiveMode]}
              </p>

              {historicBlockedReason && (
                <p data-historic-blocked role="note" className={HELP}>
                  {historicBlockedReason}
                </p>
              )}

              {historic && (
                <p data-historic-next-steps role="note" className={HELP}>
                  Después de crearlo, define la clave de negocio y los campos que generan una nueva vigencia en la pantalla de campos, antes de crear la tabla física.
                </p>
              )}
            </div>
          </div>
        </div>
      </SectionCard>

      <SectionCard layout="stack" className={SECTION_RULE} title="Destino y datos" description="El proyecto lo define la organización. El dataset se elige al crear el catálogo y no se puede cambiar después.">
        <div className="space-y-4">
          <CatalogDatasetSelector
            state={datasets.state}
            onChange={handleDatasetChange}
            onRetry={() => datasets.reload()}
            disabled={saving}
            error={datasetError}
            embedded
          />

          <div className={TWO_COLUMNS}>
            <FormField label="Nombre" htmlFor="nombre" required>
              <input
                id="nombre"
                name="nombre"
                type="text"
                required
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

          <FormField label="Descripción" htmlFor="descripcion">
            <textarea
              id="descripcion"
              name="descripcion"
              rows={2}
              className={inputClass}
            />
          </FormField>
        </div>
      </SectionCard>

      <div className={OPTIONAL_ROW}>
        <SectionCard layout="stack" title="Generar desde archivo (opcional)">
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
            compact
          />

          <p data-import-help className={`mt-2 ${HELP}`}>
            Sube un .csv o .xlsx: la primera fila se usa como nombres de campo y el resto de filas se cargan como registros automáticamente. Si no subes archivo, defines los campos manualmente después.
          </p>

          {previewLoading && (
            <p className="mt-2 text-sm text-muted">Leyendo archivo...</p>
          )}

          {previewError && (
            <p className="mt-2 text-sm text-danger">{previewError}</p>
          )}

          {previewFields && (
            <div className="mt-3 overflow-hidden rounded-lg border border-line">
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

        <SectionCard layout="stack" title="Imágenes">
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <input
                id="permite_imagenes"
                name="permite_imagenes"
                type="checkbox"
                checked={allowImages && permiteImagenes}
                disabled={!allowImages}
                onChange={(event) =>
                  setPermiteImagenes(event.target.checked)
                }
                className="h-4 w-4 rounded border-line accent-primary disabled:cursor-not-allowed disabled:opacity-60"
              />

              <label
                htmlFor="permite_imagenes"
                className="text-sm font-medium text-ink"
              >
                Permite imágenes
              </label>
            </div>

            {!allowImages && (
              <p data-objectives-no-images className={HELP}>
                {imagesBlockedReason ?? MSG_OBJECTIVES_NO_IMAGES}
              </p>
            )}

            {allowImages && permiteImagenes && (
              <div>
                <p className="mb-3 text-xs text-muted">
                  Se creará automáticamente un campo <strong>FOTO</strong> (tipo IMAGEN)
                  {hasFile
                    ? " además de las columnas del archivo."
                    : ", y también el campo de texto que nombra la imagen (si escribes su nombre abajo). Podrás editarlos después."}
                </p>

                <div className={IMAGE_FIELDS}>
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
      </div>

      {busyAttempt > 0 && <CatalogCreationBusyNotice key={busyAttempt} organizationId={organizationId} retrying={saving} onRetry={handleRetry} />}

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
          <X className="h-4 w-4" aria-hidden="true" />
          Cancelar
        </button>

        <LoadingButton
          type="submit"
          icon={<Plus className="h-4 w-4" aria-hidden="true" />}
          loading={saving}
          loadingLabel="Creando catálogo..."
          disabled={!datasetReady || previewLoading || (hasFile && !previewFields) || (allowImages && permiteImagenes && folderNameError(carpetaImagenes) !== null)}
        >
          Crear
        </LoadingButton>

      </FormActions>
    </form>
  );
}

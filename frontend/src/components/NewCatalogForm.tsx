"use client";

import { Plus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useRef, useState } from "react";

import CatalogCreationBusyNotice from "@/components/CatalogCreationBusyNotice";
import CatalogDatasetSelector from "@/components/CatalogDatasetSelector";
import { ColumnsEditor, SampleTable, ValidationSummary } from "@/components/ImportPreview";
import FormField, { inputClass } from "@/components/ui/FormField";
import ImportZoneField from "@/components/ImportZoneField";
import { columnsUseInstant, isSourceZoneRequired, MSG_CHOOSE_SOURCE_ZONE } from "@/lib/importZone";
import SectionCard from "@/components/ui/SectionCard";
import SegmentedControl from "@/components/ui/SegmentedControl";
import StatCard from "@/components/ui/StatCard";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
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
  MSG_RETENTION_HELP,
  type VigenciaMode,
} from "@/lib/catalogVigencia";
import { clampInput } from "@/lib/fieldLimits";
import { plansUiEnabled } from "@/lib/objectivePlans";
import { canImport, columnSample, columnsPayload, columnsProblem, initColumns, type ImportColumn, type ImportValidation, type Sample } from "@/lib/importPreview";
import { parseStructureFailure } from "@/lib/structureErrors";
import { useCatalogDatasets } from "@/lib/useCatalogDatasets";
import { useFieldProblems } from "@/lib/useFieldProblems";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useFormDirty, useUnsavedChanges } from "@/lib/useUnsavedChanges";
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

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Diseno compacto (4B): secciones apiladas separadas por un filete, pares de campos en una fila desde md (una columna en movil) y ayudas junto a su control.
// Caja blanca del formulario (regla AI DS 18/12/2026): campos y pie de acciones dentro de una sola tarjeta sobre el fondo gris de la pagina; relleno de 16 px bajo 640 px.
const FORM_BOX = "space-y-4 rounded-lg border border-line bg-surface p-4 sm:p-6";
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
  const [fotosCompartidas, setFotosCompartidas] = useState(false);
  const [conservaBajas, setConservaBajas] = useState(false);
  // Historico automatico: nombres de los dos campos predefinidos. Ambos vacios = historico con vigencia manual.
  const [startField, setStartField] = useState("");
  const [triggerField, setTriggerField] = useState("");
  const [importResult, setImportResult] = useState<ImportResult | null>(null);
  const [hasFile, setHasFile] = useState(false);
  // Importador avanzado: columnas elegidas (orden, nombre y tipo), muestra y resultado de la revision. Cualquier cambio obliga a revisar de nuevo antes de crear.
  const [columns, setColumns] = useState<ImportColumn[] | null>(null);
  const [sample, setSample] = useState<Sample>([]);
  const [review, setReview] = useState<ImportValidation | null>(null);
  const previewRequest = useRef(0);
  const [previewTotalFilas, setPreviewTotalFilas] = useState(0);
  const [previewLoading, setPreviewLoading] = useState(false);
  // MOT-03: zona de origen de las horas sin desfase. Se pide solo cuando el servidor la necesita, acompana a la revision y a la creacion y se borra al cambiar de archivo.
  const [zoneNeeded, setZoneNeeded] = useState(false);
  const [sourceZone, setSourceZone] = useState("");
  const zoneRequired = zoneNeeded && columnsUseInstant(columns);
  const [previewError, setPreviewError] = useState<string | null>(null);
  // Destino: opciones del backend para ESTA organizacion (sin cache; al cambiar de organizacion se reinician) y rechazo del servidor sobre el dataset elegido.
  const datasets = useCatalogDatasets(organizationId);
  const [datasetError, setDatasetError] = useState<string | null>(null);
  const datasetReady = canSubmitDataset(datasets.state);
  const catalogsPath = `/organizations/${organizationId}`;

  // Tipo EFECTIVO: con un archivo el catalogo siempre es normal (el backend tambien lo exige). Un catalogo de objetivos no admite imagenes.
  const effectiveType = effectiveCreationType(catalogType, hasFile);
  const effectiveMode = effectiveVigenciaMode(vigenciaMode, { type: effectiveType, hasFile });
  const historic = effectiveMode === "historico";
  const allowImages = imagesAllowed(effectiveType) && !historic;
  const allowRetention = effectiveType === "normal" && !historic && !hasFile;
  const historicBlockedReason = historicUnavailableReason({ type: effectiveType, hasFile });
  const objectivesBlockedReason = objectivesUnavailableReason(effectiveMode);
  const imagesBlockedReason = imagesUnavailableReason(effectiveMode);

  const fieldProblems = useFieldProblems(formRef);
  const formDirty = useFormDirty(formRef);
  // Ya importado no queda nada que perder: la pantalla muestra el resultado.
  const unsaved = useUnsavedChanges({
    dirty:
      importResult === null &&
      (formDirty.dirty || hasFile || catalogType !== "normal" || vigenciaMode !== "actual" || conservaBajas || startField.trim() !== "" || triggerField.trim() !== ""),
    busy: saving,
  });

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

  // Analisis y revision usan la misma ruta (no escribe nada). Con `columns` devuelve ademas los errores por fila y campo.
  async function previewFile(file: File, chosen?: ImportColumn[], zone: string = sourceZone) {
    const uploadData = new FormData();
    // El backend valida el permiso del usuario sobre esta organización (A-08).
    uploadData.append("organization_id", organizationId);
    uploadData.append("file", file);

    if (chosen) {
      uploadData.append("columns", JSON.stringify(columnsPayload(chosen)));
    }

    if (zone) {
      uploadData.append("zona_origen", zone);
    }

    const response = await authFetch(`${API_URL}/catalogs/preview-file`, {
      method: "POST",
      body: uploadData,
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => null);

      if (isSourceZoneRequired(errorData)) {
        setZoneNeeded(true);
      }

      throw new Error(parseApiError(response.status, errorData, "No se pudo leer el archivo").message);
    }

    return response.json();
  }

  function handleColumnsChange(next: ImportColumn[]) {
    setColumns(next);
    setReview(null);
    setError(null);
  }

  async function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0] || null;
    const request = ++previewRequest.current;

    setColumns(null);
    setReview(null);
    setPreviewError(null);
    setZoneNeeded(false);
    setSourceZone("");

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
      const result = await previewFile(file, undefined, "");

      // Si mientras tanto se eligio otro archivo, esta respuesta ya no aplica.
      if (request !== previewRequest.current) return;

      setColumns(initColumns(result.fields));
      setSample(result.muestra ?? []);
      setPreviewTotalFilas(result.total_filas);

    } catch (err) {
      if (request === previewRequest.current) {
        setPreviewError(
          err instanceof Error ? err.message : "Ocurrió un error inesperado"
        );
      }
    } finally {
      if (request === previewRequest.current) {
        setPreviewLoading(false);
      }
    }
  }

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    if (!datasetReady || !fieldProblems.validate()) {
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
    let completed = false;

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
        if (!columns) {
          return;
        }

        const problem = columnsProblem(columns);

        if (problem) {
          setError(problem);

          return;
        }

        if (zoneRequired && !sourceZone) {
          setError(MSG_CHOOSE_SOURCE_ZONE);

          return;
        }

        // Primer paso: revisar con esta configuracion. La creacion se confirma con un segundo envio.
        if (!review) {
          setReview((await previewFile(file, columns)).validacion);

          return;
        }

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
        if (imagesOn && fotosCompartidas) {
          uploadData.append("fotos_compartidas", "true");
        }
        // Crear desde archivo es siempre un catalogo normal: no se envia ningun tipo (el backend rechaza `objetivos` en este flujo).
        uploadData.append("columns", JSON.stringify(columnsPayload(columns)));
        uploadData.append("file", file);
        if (sourceZone) {
          uploadData.append("zona_origen", sourceZone);
        }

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

          if (isSourceZoneRequired(errorData)) {
            setZoneNeeded(true);
          }

          throw new Error(
            parseApiError(response.status, errorData, "No se pudo importar el archivo").message
          );
        }

        const result = (await response.json().catch(() => null)) as ImportResult | null;

        if (!result) {
          // Creado, pero con una respuesta ilegible: no se ofrece crear otra vez; la lista muestra el catalogo nuevo.
          completed = true;
          unsaved.leave(() => {
            router.push(catalogsPath);
            router.refresh();
          });

          return;
        }

        setImportResult(result);
        // Primero se retira la guarda de «Atrás»: su retroceso descartaria esta recarga.
        unsaved.leave(() => router.refresh());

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
        conservaBajas: allowRetention && conservaBajas,
        historicoAuto: { campoFechaInicio: startField.trim(), campoDisparador: triggerField.trim() },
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

      const created = (await response.json().catch(() => null)) as { catalogo_id?: string } | null;

      completed = true;
      unsaved.leave(() => {
        router.push(created?.catalogo_id ? `/organizations/${organizationId}/catalogs/${created.catalogo_id}/fields` : catalogsPath);
        router.refresh();
      });

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      // Ya creado, el formulario sigue bloqueado hasta salir (sin un segundo envio).
      if (!completed) {
        submitGuard.finish();
        setSaving(false);
      }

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
    <form
      ref={formRef}
      onSubmit={handleSubmit}
      onChange={(event) => {
        formDirty.check();
        fieldProblems.clear(event);
      }}
      noValidate
      className={FORM_BOX}
    >
      <div className="space-y-4" inert={saving}>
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

              {/* D06: modalidad del tipo Objetivos; se elige al crear. «Simple» es este formulario; «Plan» tiene su propia pantalla. */}
              {plansUiEnabled() && effectiveType === "objetivos" && (
                <SegmentedControl<"simple" | "plan">
                  ariaLabel="Modalidad de objetivos"
                  value="simple"
                  onChange={(modality) => {
                    if (modality === "plan") unsaved.request(() => router.push(`/organizations/${organizationId}/objective-plans/new`));
                  }}
                  disabled={saving}
                  options={[{ value: "simple", label: "Simple" }, { value: "plan", label: "Plan de objetivos" }]}
                />
              )}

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

        {allowRetention && (
          <div data-retention-option className="mt-3">
            <div className="flex items-center gap-2">
              <input
                id="conserva_bajas"
                type="checkbox"
                checked={conservaBajas}
                disabled={saving}
                onChange={(event) => setConservaBajas(event.target.checked)}
                className="h-4 w-4 rounded border-line accent-primary"
              />
              <label htmlFor="conserva_bajas" className="text-sm font-medium text-ink">
                Conservar registros dados de baja
              </label>
            </div>
            <p className={`mt-1 ${HELP}`}>{MSG_RETENTION_HELP}</p>
          </div>
        )}

        {historic && (
          <div data-history-auto className="grid gap-x-6 gap-y-4 md:grid-cols-2">
            <FormField label="Nombre del campo de fecha inicial" htmlFor="campo_fecha_inicio" error={fieldProblems.problems.campo_fecha_inicio} required={triggerField.trim() !== ""} hint="Opcional, p. ej. fecha_alta. Junto con el siguiente, crea ambos campos y versiona automáticamente.">
              <input
                id="campo_fecha_inicio"
                type="text"
                value={startField}
                required={triggerField.trim() !== ""}
                maxLength={64}
                onChange={(event) => setStartField(event.target.value)}
                className={inputClass}
              />
            </FormField>
            <FormField label="Nombre del campo que genera versiones" htmlFor="campo_disparador" error={fieldProblems.problems.campo_disparador} required={startField.trim() !== ""} hint="Opcional, p. ej. puesto. Al cambiar su valor se crea una nueva vigencia.">
              <input
                id="campo_disparador"
                type="text"
                value={triggerField}
                required={startField.trim() !== ""}
                maxLength={64}
                onChange={(event) => setTriggerField(event.target.value)}
                className={inputClass}
              />
            </FormField>
          </div>
        )}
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
            <FormField label="Nombre" htmlFor="nombre" required error={fieldProblems.problems.nombre}>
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
              error={fieldProblems.problems.tabla_bigquery}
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
            <p role="alert" className="mt-2 text-sm text-danger">{previewError}</p>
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

                {hasFile && (
                  <div className="mt-3">
                    <div className="flex items-center gap-2">
                      <input
                        id="fotos_compartidas"
                        type="checkbox"
                        checked={fotosCompartidas}
                        onChange={(event) => setFotosCompartidas(event.target.checked)}
                        className="h-4 w-4 rounded border-line accent-primary"
                      />
                      <label htmlFor="fotos_compartidas" className="text-sm font-medium text-ink">
                        Varias filas pueden compartir la misma foto
                      </label>
                    </div>
                    <p className={`mt-1 ${HELP}`}>
                      FOTO se llena con el nombre de archivo que trae el campo que nombra la imagen (por ejemplo AUTO.png). Sube cada foto una sola vez a la carpeta del catálogo.
                    </p>
                  </div>
                )}
              </div>
            )}
          </div>
        </SectionCard>
      </div>

      {columns && (
        <div data-import-preview className={`${SECTION_RULE} space-y-3`}>
          <p className="text-sm text-secondary">
            {columns.length} columnas y {previewTotalFilas} filas de datos. Elige qué importar, ajusta nombres, tipos y orden, y revisa antes de crear.
          </p>
          {previewTotalFilas === 0 && <p className={HELP}>El archivo no tiene filas de datos: se creará el catálogo sin registros.</p>}
          <ColumnsEditor columns={columns} disabled={saving} onChange={handleColumnsChange} />
          <SampleTable {...columnSample(columns, sample)} />
          {zoneRequired && (
            <ImportZoneField
              value={sourceZone}
              disabled={saving}
              onChange={(zone) => {
                setSourceZone(zone);
                setReview(null);
                setError(null);
              }}
            />
          )}
          {review && <ValidationSummary validation={review} />}
        </div>
      )}
      </div>

      {busyAttempt > 0 && <CatalogCreationBusyNotice key={busyAttempt} organizationId={organizationId} retrying={saving} onRetry={handleRetry} />}

      {error && (
        <Alert tone="danger">
          {error}
        </Alert>
      )}

      <FormActions sticky>

        <button
          type="button"
          onClick={() => unsaved.request(() => router.push(catalogsPath))}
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
          loadingLabel={hasFile && !review ? "Revisando archivo..." : "Creando catálogo..."}
          disabled={!datasetReady || previewLoading || (hasFile && !columns) || (hasFile && review !== null && !canImport(review)) || (allowImages && permiteImagenes && folderNameError(carpetaImagenes) !== null)}
        >
          {hasFile && !review ? "Revisar archivo" : "Crear"}
        </LoadingButton>

      </FormActions>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

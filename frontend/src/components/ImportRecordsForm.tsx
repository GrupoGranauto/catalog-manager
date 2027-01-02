"use client";

import { ArrowLeft, FileSpreadsheet, UploadCloud } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useRef, useState, type ReactNode } from "react";

import { useRole } from "@/components/Can";
import { SampleTable, SyncSummary, ValidationSummary } from "@/components/ImportPreview";
import ImportZoneField from "@/components/ImportZoneField";
import { isSourceZoneRequired, mappingUsesInstant, MSG_CHOOSE_SOURCE_ZONE, zoneLabel } from "@/lib/importZone";
import { canViewCatalogAdminMetadata } from "@/lib/uiPermissions";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import SectionCard from "@/components/ui/SectionCard";
import SegmentedControl from "@/components/ui/SegmentedControl";
import StatCard from "@/components/ui/StatCard";
import Stepper from "@/components/ui/Stepper";
import UploadZone from "@/components/ui/UploadZone";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { MSG_IMPORT_CALCULATED_NOTE } from "@/lib/calculatedFields";
import { MSG_HISTORIC_IMPORT_LIMIT, MSG_HISTORIC_IMPORT_ONLY_NEW, EFFECTIVE_DATE_MAX, EFFECTIVE_DATE_MIN, formatBusinessDate, importDateError } from "@/lib/catalogVigencia";
import { canImport, confirmationTotals, mappingProblem, mappingSample, suggestLeaveColumn, type ColumnMapping, type ImportValidation, type Sample, type SyncDetail } from "@/lib/importPreview";
import { readTemporalFailure, rowsText } from "@/lib/temporalErrors";
import FormField, { inputClass } from "@/components/ui/FormField";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import Alert from "@/components/ui/Alert";

interface KeyOption {
  nombre_campo: string;
  etiqueta: string;
}

interface ImportRecordsFormProps {
  organizationId: string;
  catalogId: string;
  // Catalogo de destino (se muestra en la confirmacion).
  catalogName: string;
  keyOptions: KeyOption[];
  // Campos calculados del catalogo: no van en el archivo ni pueden ser clave de duplicados (el backend tambien lo rechaza con 400).
  calculatedFields?: KeyOption[];
  // Catalogo con historial por vigencia: importacion INICIAL (solo entidades nuevas, una fecha efectiva comun, maximo 5,000 filas); sin actualizar ni detectar duplicados.
  historic?: boolean;
  // Historico automatico: la fecha puede venir por fila en esta columna; la fecha comun es opcional.
  autoStartField?: string | null;
  // Panel informativo (columnas esperadas) que se muestra en el paso 1.
  children?: ReactNode;
}

interface ImportResult {
  registros_insertados: number;
  registros_actualizados: number;
  duplicados_omitidos: number;
  filas_omitidas: number;
  // La importacion historica no devuelve estas listas.
  duplicados?: string[];
  errores?: string[];
  fecha_efectiva?: string;
  sincronizacion?: SyncDetail;
}

interface Analysis {
  encabezados: string[];
  muestra: Sample;
  total_filas: number;
  campos: { nombre_campo: string; etiqueta: string; tipo: string; obligatorio: boolean }[];
  mapeo_sugerido: ColumnMapping;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ImportRecordsForm({
  organizationId,
  catalogId,
  catalogName,
  keyOptions,
  calculatedFields = [],
  historic = false,
  autoStartField = null,
  children,
}: ImportRecordsFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [downloadingTemplate, setDownloadingTemplate] = useState(false);
  const templateGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [keyFields, setKeyFields] = useState<string[]>([]);
  const [onDuplicate, setOnDuplicate] = useState<"skip" | "update">("skip");
  // Archivo pendiente de confirmar: mientras no es null se muestra la confirmacion (paso 3). La importacion definitiva solo empieza al confirmar ahi.
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  // Importacion historica: fecha efectiva COMUN y explicita (sin valor por omision) y detalle del rechazo (filas / errores por fila).
  const [effectiveDate, setEffectiveDate] = useState("");
  const [errorDetails, setErrorDetails] = useState<string[]>([]);
  // Historico: «Solo altas» (carga de entidades nuevas) o «Actualizar con el archivo» (altas, cambios, bajas y reingresos contra lo guardado).
  const [historicMode, setHistoricMode] = useState<"alta" | "sync">("alta");
  const historicModeRef = useRef<"alta" | "sync">("alta");
  const [leaveColumn, setLeaveColumn] = useState<number | null>(null);
  const [closeAbsent, setCloseAbsent] = useState("");
  const sync = historic && historicMode === "sync";
  // Importador avanzado: columnas del archivo, su asignacion a los campos y el resultado de la revision. Cualquier cambio obliga a revisar de nuevo antes de importar.
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [mapping, setMapping] = useState<ColumnMapping>({});
  const [review, setReview] = useState<ImportValidation | null>(null);
  const analysisRequest = useRef(0);
  // MOT-03: zona de origen de las horas sin desfase. Se pide solo cuando el servidor la necesita, acompana a vista previa, revision e importacion y se borra al cambiar de archivo.
  const [zoneNeeded, setZoneNeeded] = useState(false);
  const [sourceZone, setSourceZone] = useState("");
  const chosenFile = useRef<File | null>(null);
  const zoneRequired = zoneNeeded && mappingUsesInstant(analysis?.campos, mapping);

  // El nombre fisico de la columna solo lo ven ADMIN y SUPER_ADMIN; EDITOR trabaja con etiquetas (el backend acepta ambas en el archivo).
  const seesTechnical = canViewCatalogAdminMetadata(useRole(organizationId));
  // D1: un archivo ya leido (con su asignacion y su revision) se pierde al salir; importando no se puede salir sin ver el resultado.
  const unsaved = useUnsavedChanges({ dirty: !result && (analyzing || analysis !== null), busy: saving });
  const calculatedNames = new Set(calculatedFields.map((field) => field.nombre_campo));
  const selectableKeys = keyOptions.filter((option) => !calculatedNames.has(option.nombre_campo));

  function toggleKey(name: string) {
    if (calculatedNames.has(name)) {
      return;
    }

    setReview(null);
    setKeyFields((current) =>
      current.includes(name)
        ? current.filter((n) => n !== name)
        : [...current, name]
    );
  }

  // El archivo con la configuracion de pantalla: lo mismo para revisar (no escribe) y para importar.
  function uploadDataFor(file: File, chosen: ColumnMapping | null, zone: string = sourceZone): FormData {
    const uploadData = new FormData();
    uploadData.append("file", file);

    if (zone) {
      uploadData.append("zona_origen", zone);
    }

    if (historic) {
      uploadData.append("fecha_efectiva", effectiveDate);          // vacia = sin fecha comun (solo historico automatico)

      if (historicModeRef.current === "sync") {
        uploadData.append("on_duplicate", "sync");

        if (leaveColumn !== null) uploadData.append("columna_baja", String(leaveColumn));
        if (closeAbsent) uploadData.append("bajas_ausentes", closeAbsent);
      }
    } else if (keyFields.length > 0) {
      uploadData.append("key_fields", JSON.stringify(keyFields.filter((name) => !calculatedNames.has(name))));
      uploadData.append("on_duplicate", onDuplicate);
    }

    if (chosen) {
      uploadData.append("mapping", JSON.stringify(chosen));
    }

    return uploadData;
  }

  async function failureFrom(response: Response, fallback: string): Promise<Error> {
    if (isSourceZoneRequired(await response.clone().json().catch(() => null))) {
      setZoneNeeded(true);
    }

    const failure = await readTemporalFailure(response, fallback);
    const where = failure.rows.length > 0 ? ` (${rowsText(failure.rows)})` : "";

    setErrorDetails(failure.errors);

    return new Error(`${failure.message}${where}`);
  }

  async function previewRecords(file: File, chosen: ColumnMapping | null, zone?: string) {
    const response = await authFetch(`${API_URL}/catalogs/${catalogId}/import-preview`, { method: "POST", body: uploadDataFor(file, chosen, zone) });

    if (!response.ok) {
      throw await failureFrom(response, "No se pudo revisar el archivo");
    }

    return response.json();
  }

  function resetPreview() {
    analysisRequest.current += 1;
    setAnalysis(null);
    setAnalyzing(false);
    setMapping({});
    setReview(null);
    setZoneNeeded(false);
    setSourceZone("");
    setLeaveColumn(null);
    setCloseAbsent("");
  }

  async function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0] || null;

    resetPreview();
    setError(null);
    setErrorDetails([]);
    chosenFile.current = file;

    if (!file) return;

    await analyze(file, "");
  }

  function handleZoneChange(zone: string) {
    setSourceZone(zone);
    setReview(null);
    setPendingFile(null);
    setError(null);
    setErrorDetails([]);

    // Sin analisis, la zona faltaba para leer el archivo: se vuelve a leer con la elegida.
    if (!analysis && chosenFile.current) {
      analysisRequest.current += 1;
      void analyze(chosenFile.current, zone);
    }
  }

  async function analyze(file: File, zone: string) {
    const request = analysisRequest.current;
    setAnalyzing(true);

    try {
      const result: Analysis = await previewRecords(file, null, zone);

      // Si mientras tanto se eligio otro archivo, esta respuesta ya no aplica.
      if (request !== analysisRequest.current) return;

      setAnalysis(result);
      setMapping(result.mapeo_sugerido);
      setLeaveColumn(historicModeRef.current === "sync" ? suggestLeaveColumn(result.encabezados) : null);
    } catch (err) {
      if (request === analysisRequest.current) {
        setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
      }
    } finally {
      if (request === analysisRequest.current) {
        setAnalyzing(false);
      }
    }
  }

  function handleModeChange(mode: "alta" | "sync") {
    setHistoricMode(mode);
    historicModeRef.current = mode;
    setError(null);
    setErrorDetails([]);
    resetPreview();

    // Cambia que columnas son obligatorias: el archivo se vuelve a leer.
    if (chosenFile.current) void analyze(chosenFile.current, "");
  }

  async function runReview(file: File) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);

    try {
      const validation: ImportValidation = (await previewRecords(file, mapping)).validacion;

      setReview(validation);

      // Revision correcta y con algo que procesar: se pide la confirmacion. Con la revision bloqueada o sin nada procesable no se ofrece.
      if (canImport(validation) && confirmationTotals(validation).total > 0) {
        setPendingFile(file);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    setError(null);
    setErrorDetails([]);
    setResult(null);

    const formData = new FormData(event.currentTarget);
    const file = formData.get("archivo") as File | null;

    if (!file || file.size === 0) {
      setError("Selecciona un archivo .csv o .xlsx");
      return;
    }

    if (historic && (sync || !(autoStartField && effectiveDate === ""))) {
      const dateProblem = importDateError(effectiveDate);

      if (dateProblem) {
        setError(dateProblem);
        return;
      }
    }

    if (zoneRequired && !sourceZone) {
      setError(MSG_CHOOSE_SOURCE_ZONE);
      return;
    }

    if (!analysis) {
      setError("No se pudo leer el archivo. Selecciónalo de nuevo.");
      return;
    }

    const problem = mappingProblem(analysis.campos.filter((field) => field.obligatorio).map((field) => field.nombre_campo), mapping);

    if (problem) {
      setError(problem);
      return;
    }

    // Primer paso: revisar. La importacion se confirma con un segundo envio.
    if (!review) {
      await runReview(file);
      return;
    }

    // Revisado: el boton principal vuelve a abrir la confirmacion; la importacion definitiva solo empieza con «Confirmar importación».
    if (canImport(review) && confirmationTotals(review).total > 0) {
      setPendingFile(file);
    }
  }

  async function runImport(file: File) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/import-records`,
        { method: "POST", body: uploadDataFor(file, mapping) }
      );

      if (!response.ok) {
        if (isSourceZoneRequired(await response.clone().json().catch(() => null))) {
          setZoneNeeded(true);
        }

        const failure = await readTemporalFailure(response, "No se pudo importar el archivo");
        const where = failure.rows.length > 0 ? ` (${rowsText(failure.rows)})` : "";

        setErrorDetails(failure.errors);
        throw new Error(`${failure.message}${where}`);
      }

      setResult(await response.json());
      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      submitGuard.finish();
      setSaving(false);
      setPendingFile(null);
    }
  }

  // Una importacion en curso no se interrumpe cerrando la pestana por accidente.
  useEffect(() => {
    if (!saving) {
      return;
    }

    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };

    window.addEventListener("beforeunload", warn);

    return () => window.removeEventListener("beforeunload", warn);
  }, [saving]);

  async function handleDownloadTemplate() {
    if (!templateGuard.tryStart()) {
      return;
    }

    setDownloadingTemplate(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/import-template`
      );

      if (!response.ok) {
        throw new Error((await readTemporalFailure(response, "No se pudo descargar la plantilla")).message);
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
      templateGuard.finish();
      setDownloadingTemplate(false);
    }
  }

  const backToCatalog = () =>
    router.push(`/organizations/${organizationId}/catalogs/${catalogId}`);

  const stepper = (
    <div className="max-w-full overflow-x-auto pb-1">
      <Stepper steps={["Archivo y configuración", "Revisión", "Resultado"]} current={result ? 2 : review ? 1 : 0} />
    </div>
  );

  return (
    <div className="rounded-lg border border-line bg-surface" data-work-surface="import">
      <UnsavedChangesDialog {...unsaved.dialog} />
      <ConfirmDialog
        open={pendingFile !== null && review !== null}
        title="Confirmar importación"
        description="Revisa el resumen. Todavía puedes cancelar sin guardar cambios."
        confirmLabel="Confirmar importación"
        confirmIcon={<UploadCloud className="h-4 w-4" aria-hidden="true" />}
        tone="primary"
        wide={Boolean(review?.sincronizacion)}
        loading={saving}
        loadingLabel="Importando..."
        onConfirm={() => pendingFile && runImport(pendingFile)}
        onCancel={() => setPendingFile(null)}
      >
        {pendingFile && review && (
          <div data-import-confirmation className="space-y-4">
            <dl className="space-y-1 text-sm">
              <div className="flex flex-wrap gap-x-2">
                <dt className="text-muted">Archivo:</dt>
                <dd className="min-w-0 break-all font-medium text-ink">{pendingFile.name}</dd>
              </div>
              <div className="flex flex-wrap gap-x-2">
                <dt className="text-muted">Catálogo de destino:</dt>
                <dd className="font-medium text-ink">{catalogName}</dd>
              </div>
              {review.zona_origen && (
                <div className="flex flex-wrap gap-x-2">
                  <dt className="text-muted">Fechas y horas sin desfase:</dt>
                  <dd className="font-medium text-ink">{zoneLabel(review.zona_origen.zona)}</dd>
                </div>
              )}
            </dl>

            {review.sincronizacion ? (
              <SyncSummary detail={review.sincronizacion} />
            ) : (
            <div className="grid grid-cols-2 gap-2">
              <StatCard label="Nuevos" value={review.registros_a_insertar} tone="success" />
              <StatCard label="Por actualizar" value={review.registros_a_actualizar} tone="primary" />
              <StatCard label="Duplicados" value={review.duplicados_omitidos} tone="warning" />
              <StatCard label="Con errores" value={review.filas_omitidas} tone="danger" />
            </div>
            )}

            <Alert tone="info">
              <p>
                Se procesará{confirmationTotals(review).total === 1 ? "" : "n"} {confirmationTotals(review).total} registro{confirmationTotals(review).total === 1 ? "" : "s"}
                {review.filas_omitidas > 0 ? (review.filas_omitidas === 1 ? "; la fila con errores no se importará" : `; las ${review.filas_omitidas} filas con errores no se importarán`) : ""}.
              </p>
            </Alert>

            {!historic && onDuplicate === "update" && review.registros_a_actualizar > 0 && (
              <Alert tone="warning">
                <p>Los registros que ya existan se ACTUALIZARÁN con los datos del archivo y se sobrescribirá lo que hayas editado en la app.</p>
              </Alert>
            )}

            {saving && (
              <p role="status" className="text-sm text-muted">
                Importando registros… No cierres esta página.
              </p>
            )}
          </div>
        )}
      </ConfirmDialog>

      {!result ? (
        <>
          <div className="space-y-6 p-5 pb-0 sm:p-6 sm:pb-0">
          {stepper}

          <Alert
            tone="info"
            icon={FileSpreadsheet}
            actions={
              <LoadingButton variant="secondary" onClick={handleDownloadTemplate} loading={downloadingTemplate} loadingLabel="Preparando plantilla...">
                Descargar plantilla
              </LoadingButton>
            }
          >
            <p>
              ¿Primera vez? Descarga la plantilla: trae las cabeceras en el
              orden correcto y una hoja &quot;Guía&quot; con el formato y un
              ejemplo de cada campo.
            </p>
          </Alert>

          {children}

          {calculatedFields.length > 0 && (
            <Alert tone="info">
              <p>
                {MSG_IMPORT_CALCULATED_NOTE}{" "}
                <span className="text-secondary">
                  Campos calculados de este catálogo: {calculatedFields.map((field) => (seesTechnical ? field.nombre_campo : field.etiqueta || field.nombre_campo)).join(", ")}.
                </span>
              </p>
            </Alert>
          )}

          </div>

          <LoadingOverlay active={saving && pendingFile === null} label={!review ? "Revisando archivo…" : historic ? "Importando entidades…" : "Importando registros…"} description="Puede tardar unos segundos. No cierres esta página.">
          <form onSubmit={handleSubmit}>
            <div className="space-y-6 p-5 sm:p-6">
            {historic && (
              <SectionCard title="1. Qué hacer con el archivo" description={sync ? "Compara el archivo con lo guardado por la clave de negocio: altas, cambios, bajas y reingresos. Antes de aplicar verás cada movimiento." : MSG_HISTORIC_IMPORT_ONLY_NEW}>
                <SegmentedControl<"alta" | "sync">
                  ariaLabel="Qué hacer con el archivo"
                  value={historicMode}
                  onChange={handleModeChange}
                  disabled={saving || analyzing}
                  options={[{ value: "alta", label: "Solo altas" }, { value: "sync", label: "Actualizar con el archivo" }]}
                />
              </SectionCard>
            )}

            <SectionCard title="2. Sube el archivo" description="Acepta CSV y XLSX. Se valida al enviarlo.">
              <label htmlFor="archivo" className="sr-only">
                Archivo (.csv o .xlsx)
              </label>

              <UploadZone
                id="archivo"
                name="archivo"
                accept=".csv,.xlsx"
                title="Arrastra tu archivo aquí o haz clic para seleccionar"
                hint="Formatos aceptados: CSV, XLSX"
                onChange={handleFileChange}
              />

              {analyzing && <p className="mt-2 text-sm text-muted">Leyendo archivo...</p>}

              {zoneRequired && (
                <div className="mt-4">
                  <ImportZoneField value={sourceZone} disabled={saving || analyzing} onChange={handleZoneChange} />
                </div>
              )}

              {analysis && (
                <div data-import-mapping className="mt-4 space-y-3">
                  <p className="text-sm text-secondary">{analysis.total_filas} filas de datos. Indica qué columna del archivo va en cada campo; las que no asignes se descartan.</p>

                  <div className="grid gap-3 sm:grid-cols-2">
                    {analysis.campos.map((field) => (
                      <FormField key={field.nombre_campo} label={`${seesTechnical ? field.nombre_campo : field.etiqueta || field.nombre_campo} (${field.tipo})`} htmlFor={`map-${field.nombre_campo}`} required={field.obligatorio}>
                        <select
                          id={`map-${field.nombre_campo}`}
                          value={mapping[field.nombre_campo] ?? ""}
                          disabled={saving}
                          onChange={(event) => {
                            setReview(null);
                            setMapping((current) => ({ ...current, [field.nombre_campo]: event.target.value === "" ? null : Number(event.target.value) }));
                          }}
                          className={inputClass}
                        >
                          <option value="">No importar</option>
                          {analysis.encabezados.map((header, index) => (
                            <option key={index} value={index}>{header || `Columna ${index + 1}`}</option>
                          ))}
                        </select>
                      </FormField>
                    ))}
                  </div>

                  {sync && (
                    <div className="grid gap-3 sm:grid-cols-2">
                      <FormField label="Columna con la fecha de baja" htmlFor="columna_baja" hint="Opcional. La fecha es el último día en vigor.">
                        <select
                          id="columna_baja"
                          value={leaveColumn ?? ""}
                          disabled={saving}
                          onChange={(event) => {
                            setReview(null);
                            setLeaveColumn(event.target.value === "" ? null : Number(event.target.value));
                          }}
                          className={inputClass}
                        >
                          <option value="">No importar</option>
                          {analysis.encabezados.map((header, index) => (
                            <option key={index} value={index}>{header || `Columna ${index + 1}`}</option>
                          ))}
                        </select>
                      </FormField>

                      <FormField label="Los que no vienen en el archivo" htmlFor="bajas_ausentes" hint="Su último día en vigor es la fecha efectiva.">
                        <select
                          id="bajas_ausentes"
                          value={closeAbsent}
                          disabled={saving}
                          onChange={(event) => {
                            setReview(null);
                            setCloseAbsent(event.target.value);
                          }}
                          className={inputClass}
                        >
                          <option value="">Se quedan como están</option>
                          <option value="*">Se dan de baja todos</option>
                          {analysis.campos.map((field) => (
                            <option key={field.nombre_campo} value={field.nombre_campo}>
                              Baja solo dentro de los valores de «{field.etiqueta || field.nombre_campo}» que trae el archivo
                            </option>
                          ))}
                        </select>
                      </FormField>
                    </div>
                  )}

                  <SampleTable {...mappingSample(analysis.campos.map((field) => field.nombre_campo), mapping, analysis.muestra)} />
                </div>
              )}
            </SectionCard>

            {historic ? (
              <SectionCard title="3. Fecha efectiva" description={sync ? "Desde este día valen los cambios; también es el último día en vigor de quien se dé de baja por no venir." : autoStartField ? `Cada fila empieza en su columna «${autoStartField}». La fecha de abajo solo se usa en las filas que no la traen.` : "Primer día de vigencia de todas las entidades que se creen con este archivo."}>
                <div className="space-y-3" data-historic-import>
                  <FormField label="Fecha efectiva" htmlFor="fecha_efectiva" required={sync || !autoStartField} hint={`Entre ${EFFECTIVE_DATE_MIN} y ${EFFECTIVE_DATE_MAX}. ${sync ? "Obligatoria." : autoStartField ? "Opcional; vacía = hoy." : "Es una sola fecha para todo el archivo."}`}>
                    <input
                      id="fecha_efectiva"
                      name="fecha_efectiva"
                      type="date"
                      required={sync || !autoStartField}
                      min={EFFECTIVE_DATE_MIN}
                      max={EFFECTIVE_DATE_MAX}
                      value={effectiveDate}
                      onChange={(event) => {
                        setReview(null);
                        setEffectiveDate(event.target.value);
                      }}
                      disabled={saving}
                      className={inputClass}
                    />
                  </FormField>

                  {!sync && (
                    <p role="note" className="text-sm text-ink">
                      {MSG_HISTORIC_IMPORT_ONLY_NEW}
                    </p>
                  )}
                  <p className="text-sm text-muted">{MSG_HISTORIC_IMPORT_LIMIT}. Si algo falla no se importa nada (todo o nada).</p>
                </div>
              </SectionCard>
            ) : (
            <SectionCard
              title="3. Detectar duplicados (opcional)"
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
                    {seesTechnical ? option.nombre_campo : option.etiqueta || option.nombre_campo}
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
                      onChange={() => {
                        setReview(null);
                        setOnDuplicate("skip");
                      }}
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
                      onChange={() => {
                        setReview(null);
                        setOnDuplicate("update");
                      }}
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
            )}

            {review && <ValidationSummary validation={review} />}

            <div role="alert">
            {error && (
              <Alert tone="danger">
                {error}

                {errorDetails.length > 0 && (
                  <ul className="mt-2 list-disc space-y-1 pl-5">
                    {errorDetails.slice(0, 10).map((detail, index) => (
                      <li key={index}>{detail}</li>
                    ))}
                  </ul>
                )}
              </Alert>
            )}
            </div>
            </div>

            <FormActions card>
              <button
                type="button"
                onClick={() => unsaved.request(backToCatalog)}
                className={btnSecondary}
              >
                <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                Cancelar
              </button>

              <LoadingButton type="submit" icon={<UploadCloud className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Revisando..." disabled={analyzing || (review !== null && (!canImport(review) || confirmationTotals(review).total === 0))}>
                {!review ? "Revisar archivo" : "Confirmar importación"}
              </LoadingButton>
            </FormActions>
          </form>
          </LoadingOverlay>
        </>
      ) : (
        <>
        <div className="space-y-6 p-5 sm:p-6">
          {stepper}

          <div>
            <h2 className="text-lg font-semibold text-ink">
              Importación terminada
            </h2>

            <p className="mt-1 text-sm text-muted">
              Este es el resumen de lo que se hizo con el archivo.
            </p>
          </div>

          {result.sincronizacion && <SyncSummary detail={result.sincronizacion} />}

          {historic && result.fecha_efectiva && (
            <p className="text-sm text-ink">Fecha efectiva aplicada: {formatBusinessDate(result.fecha_efectiva)}.</p>
          )}

          <div className={historic ? "grid grid-cols-1 gap-4 sm:grid-cols-2" : "grid grid-cols-2 gap-4 lg:grid-cols-4"}>
            <StatCard
              label="Insertados"
              value={result.registros_insertados}
              tone="success"
            />
            {!historic && (
              <>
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
              </>
            )}
            <StatCard
              label="Errores"
              value={result.filas_omitidas}
              tone="danger"
            />
          </div>

          {(result.duplicados ?? []).length > 0 && (
            <SectionCard title="Duplicados omitidos">
              <ul className="list-disc space-y-1 pl-5 text-sm text-ink">
                {(result.duplicados ?? []).slice(0, 15).map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>

              {(result.duplicados ?? []).length > 15 && (
                <p className="mt-2 text-sm text-muted">
                  y {(result.duplicados ?? []).length - 15} más...
                </p>
              )}
            </SectionCard>
          )}

          {(result.errores ?? []).length > 0 && (
            <SectionCard title="Filas con error (no se insertaron)">
              <ul className="list-disc space-y-1 pl-5 text-sm text-ink">
                {(result.errores ?? []).slice(0, 15).map((err, i) => (
                  <li key={i}>{err}</li>
                ))}
              </ul>

              {(result.errores ?? []).length > 15 && (
                <p className="mt-2 text-sm text-muted">
                  y {(result.errores ?? []).length - 15} más...
                </p>
              )}
            </SectionCard>
          )}

        </div>

          <FormActions card>
            <button
              type="button"
              onClick={() => {
                setResult(null);
                setError(null);
                resetPreview();
              }}
              className={btnSecondary}
            >
              <UploadCloud className="h-4 w-4" aria-hidden="true" />
              Importar otro archivo
            </button>

            <button type="button" onClick={backToCatalog} className={btnPrimary}>
              <ArrowLeft className="h-4 w-4" aria-hidden="true" />
              Volver al catálogo
            </button>
          </FormActions>
        </>
      )}
    </div>
  );
}

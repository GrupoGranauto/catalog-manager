"use client";

import { Save, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import ReferenceSelect from "@/components/ReferenceSelect";
import UploadZone from "@/components/ui/UploadZone";
import { btnSecondary } from "@/components/ui/buttons";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";
import { MSG_CALCULATED_NOT_CAPTURED, MSG_CALCULATED_ON_SAVE } from "@/lib/calculatedFields";
import {
  buildCreateEntityPayload,
  effectiveDateError,
  formatBusinessDate,
  rowVigenciaText,
} from "@/lib/catalogVigencia";
import { referenceCellOf } from "@/lib/referenceFields";
import { readTemporalFailure } from "@/lib/temporalErrors";
import {
  MSG_CREATE_UNCONFIRMED,
  MSG_REQUIRED_IMAGE_SERVER,
  MSG_RETRY_IMAGE,
  MSG_TIMESTAMP_HINT,
  dateTimePayload,
  inputText as initialText,
  isAmbiguousStatus,
  isRequiredImageRejection,
  isUnchanged,
  requiredImageMessage,
  stepOf,
  unverifiedImageMessage,
} from "@/lib/recordIntegrity";
import {
  IDLE_VIEW,
  MSG_KEY_NOW_REQUIRED,
  createRecordOperation,
  operationNotice,
  type OperationScope,
  type OperationView,
  type RecordOperation,
} from "@/lib/recordOperation";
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
  // Historico automatico: campo de fecha inicial (la fecha de alta del registro). El resto de campos versionados crea vigencia al cambiar.
  autoStartField?: string | null;

  // El backend anuncia la idempotencia del alta normal (`capabilities.idempotent_create`). Sin ella el alta es la de siempre.
  idempotentCreate?: boolean;

  // Captura (solo alta). `onSaved`: quedo guardado por completo; `another` = se pidio «Guardar y agregar otro». Sin `onSaved` el formulario vuelve a la lista, como siempre.
  onSaved?: (another: boolean) => void;
  // Dentro de un dialogo: «Cancelar» lo cierra en lugar de navegar.
  onDismiss?: () => void;
  onBusyChange?: (busy: boolean) => void;
  // Poco ancho (dialogo sin ampliar): las imagenes van debajo de los datos.
  stacked?: boolean;
  // Enfoca el primer control al montar (captura seguida).
  focusOnMount?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Tipos con limite de entrada (docs/validacion-campos.md): sus valores se controlan para validar al escribir, pegar o autocompletar.
const LIMITED_TYPES = ["STRING", "INT64", "NUMERIC"];

export default function DynamicRecordForm({
  organizationId,
  catalogId,
  fields,
  mode = "create",
  registroId,
  initialData = {},
  historic = false,
  autoStartField = null,
  idempotentCreate = false,
  onSaved,
  onDismiss,
  onBusyChange,
  stacked = false,
  focusOnMount = false,
}: DynamicRecordFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  // Que boton guardo: el envio normal (tambien con Enter) cierra; «Guardar y agregar otro» lo marca solo mientras dura su `requestSubmit`.
  const anotherRef = useRef(false);
  const [savingAnother, setSavingAnother] = useState(false);
  const formRef = useRef<HTMLFormElement | null>(null);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  // Alta normal sin confirmacion (red caida, 5xx o respuesta ilegible): el registro pudo crearse y el servidor no admite una clave de idempotencia, asi que no se reenvia.
  const [unconfirmed, setUnconfirmed] = useState(false);
  // Lo que YA quedo guardado en este formulario; vive fuera del render porque decide que se vuelve a enviar en un reintento.
  const progress = useRef({
    createdId: undefined as string | undefined,
    unconfirmed: false,
    completed: false,
    // Texto de cada control ya aplicado en el servidor (tras un alta o un PUT): es la nueva base para saber que cambio.
    saved: {} as Record<string, string>,
    uploaded: new Set<string>(),
  });
  // Historico: fecha efectiva del alta (sin valor por omision: se elige a proposito).
  const [effectiveDate, setEffectiveDate] = useState("");
  const [dateTouched, setDateTouched] = useState(false);

  // Campo bloqueado en una correccion historica: la clave no se modifica y un campo versionado exige «Nueva vigencia» (el backend tambien lo rechaza).
  const lockReason = (field: CatalogField): string | null => {
    if (!historic || mode !== "edit") {
      return null;
    }

    if (autoStartField) {
      if (field.nombre_campo === autoStartField) {
        return "La fecha inicial del registro no se modifica.";
      }

      return field.clave_negocio === true ? "La clave de negocio no se puede modificar." : null;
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

  useEffect(() => {
    if (focusOnMount) {
      formRef.current?.querySelector<HTMLElement>("input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled])")?.focus();
    }
  }, [focusOnMount]);

  useEffect(() => {
    onBusyChange?.(saving);
  }, [saving, onBusyChange]);

  // Alta normal con Idempotency-Key (PHASE-4A / E2). La logica y sus reglas viven en lib/recordOperation.ts.
  const { appUser } = useAuth();
  const userId = appUser?.usuario_id;
  // Solo el alta normal. Sin la funcion anunciada no nace ninguna clave, pero un envio pendiente se resuelve ANTES de permitir el alta de siempre.
  const guarded = mode === "create" && !historic;
  // El servidor puede empezar a exigir la clave con el formulario abierto (428, sin escribir): desde ahi esta pantalla la usa, sin recargar ni perder lo capturado.
  const [keyRequired, setKeyRequired] = useState(false);
  const idempotent = guarded && (idempotentCreate || keyRequired);
  const operationRef = useRef<RecordOperation | null>(null);
  const [operation, setOperation] = useState<OperationView>(IDLE_VIEW);

  // Al abrir (tambien tras recargar) se consulta el alta pendiente; nunca se envia nada por si solo. Salir solo deja de esperar.
  useEffect(() => {
    if (!guarded || !userId) {
      return;
    }

    const controller = ensureOperation(operationRef, { userId, organizationId, catalogId }, idempotent, setOperation);
    const onStorage = (change: StorageEvent) => controller.onStorage(change.key, change.newValue);

    void controller.recover().catch(() => undefined);
    window.addEventListener("storage", onStorage);

    return () => {
      window.removeEventListener("storage", onStorage);
      controller.stop();
    };
  }, [guarded, idempotent, userId, organizationId, catalogId]);

  const outcome = operation.outcome;
  const savedBefore = outcome.kind === "succeeded" && outcome.recovered;
  const operationBlocked = guarded && (operation.activity !== null || savedBefore || outcome.kind === "review");
  const notice = guarded ? operationNotice(operation) : null;
  // Hay un envio sin resolver: salir lleva a la lista (recargada) y la operacion se conserva.
  const unresolved = operation.activity === null && ["pending", "mismatch", "failed", "review"].includes(outcome.kind);

  // Al enviar, el boton se deshabilita y el foco cae al documento. Cuando aparece un aviso ya sin actividad, el foco va al aviso (no es un control: Tab continua desde ahi).
  const noticeRef = useRef<HTMLDivElement | null>(null);
  const settledNotice = notice && operation.activity === null ? `${notice.title}\n${notice.text}` : null;

  useEffect(() => {
    if (settledNotice !== null && (document.activeElement === null || document.activeElement === document.body)) {
      noticeRef.current?.focus();
    }
  }, [settledNotice]);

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

    const another = anotherRef.current;

    // En el historico automatico no hay fecha efectiva que pedir: la vigencia sale del campo de fecha inicial.
    if (historic && !autoStartField && mode === "create") {
      setDateTouched(true);

      if (effectiveDateError(effectiveDate)) {
        return;
      }
    }

    // Ya guardado por completo (falta que la navegacion termine) o alta sin confirmar: nada mas se envia.
    if (progress.current.completed || progress.current.unconfirmed || (operationBlocked && progress.current.createdId === undefined)) {
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setSavingAnother(another);
    setError(null);

    // Con el registro ya creado en un intento anterior, el reintento actualiza ESE registro.
    const existingId = mode === "edit" ? registroId : progress.current.createdId;
    const updating = mode === "edit" || existingId !== undefined;
    let recordSaved = progress.current.createdId !== undefined;

    const markUnconfirmed = () => {
      progress.current.unconfirmed = true;
      setUnconfirmed(true);
      setError(MSG_CREATE_UNCONFIRMED);
    };

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      const payload: Record<string, unknown> = {};

      const imageFiles: {
        fieldName: string;
        file: File;
        key: string;
      }[] = [];

      // Textos que quedaran aplicados si el servidor acepta el alta o el PUT.
      const sentTexts: Record<string, string> = {};

      // Imagenes obligatorias sin archivo elegido.
      const missingImages: CatalogField[] = [];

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
            const key = `${fieldName}:${value.name}:${value.size}:${value.lastModified}`;

            // Una imagen que ya subio en un intento anterior no se vuelve a subir.
            if (!progress.current.uploaded.has(key)) {
              imageFiles.push({
                fieldName,
                file: value,
                key,
              });
            }
          } else if (field.obligatorio) {
            missingImages.push(field);
          }

          // En edición no mandamos FOTO al PUT
          // si no seleccionaron una nueva imagen.
          if (!updating) {
            payload[fieldName] = null;
          }

          continue;
        }

        const text = value === null ? "" : value.toString();

        // En edición solo se envía lo que cambió: lo demás no se revalida (dato anterior al límite) ni se reconvierte (sin pérdida de precisión ni de zona horaria).
        if (
          updating &&
          isUnchanged(fieldType, text, progress.current.saved[fieldName] ?? initialText(fieldType, initialData[fieldName]))
        ) {
          continue;
        }

        sentTexts[fieldName] = text;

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

          case "DATETIME":
          case "TIMESTAMP":
            payload[fieldName] = dateTimePayload(fieldType, text);
            break;

          default:
            payload[fieldName] = text;
        }
      }

      if (problems.length > 0) {
        setError(problems[0]);
        return;
      }

      // Imagen obligatoria: se comprueba ANTES de escribir nada. En una edicion vale la foto actual solo si el servidor confirma que el archivo existe.
      for (const field of missingImages) {
        const label = field.etiqueta || field.nombre_campo;

        if (mode === "create" || !registroId || String(initialData[field.nombre_campo] ?? "").trim() === "") {
          setError(requiredImageMessage(label));
          return;
        }

        const status = await currentImageStatus(catalogId, registroId, field.nombre_campo);

        if (status !== "available") {
          setError(status === "unknown" ? unverifiedImageMessage(label) : requiredImageMessage(label));
          return;
        }
      }

      let finalRegistroId = existingId;

      // Alta clasica con un envio idempotente pendiente en este navegador: primero se resuelve; no se elude.
      if (!updating && guarded && !idempotent && userId) {
        const gate = await ensureOperation(operationRef, { userId, organizationId, catalogId }, false, setOperation).submit(payload);

        if (gate.kind !== "idle") {
          return;
        }
      }

      if (!updating && idempotent) {
        if (!userId) {
          throw new Error("No pudimos identificar tu sesión. No se envió nada: recarga la página.");
        }

        const result = await ensureOperation(operationRef, { userId, organizationId, catalogId }, true, setOperation).submit(payload);

        if (result.kind === "rejected") {
          throw new Error(createFailureMessage(result.message));
        }

        // Sin confirmacion no se sigue: el aviso de la operacion explica que hacer y ninguna imagen se sube.
        if (result.kind !== "succeeded" || result.recovered) {
          return;
        }

        finalRegistroId = result.registroId;
        progress.current.createdId = finalRegistroId;
        progress.current.saved = sentTexts;
        recordSaved = true;
      } else if (!updating) {
        // El historico rechaza una clave de negocio repetida (TEMPORAL_ENTITY_EXISTS): ahi reenviar no puede duplicar y no se bloquea.
        let createResponse: Response;

        try {
          createResponse = await authFetch(
            `${API_URL}/catalogs/${catalogId}/records`,
            {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
              },
              body: JSON.stringify(historic && !autoStartField ? buildCreateEntityPayload(payload, effectiveDate) : payload),
            }
          );
        } catch (networkError) {
          if (historic) {
            throw networkError;
          }

          markUnconfirmed();
          return;
        }

        if (!createResponse.ok) {
          if (!historic && isAmbiguousStatus(createResponse.status)) {
            markUnconfirmed();
            return;
          }

          if (guarded && createResponse.status === 428) {
            setKeyRequired(true);
            throw new Error(MSG_KEY_NOW_REQUIRED);
          }

          const { message } = await readTemporalFailure(createResponse, "No se pudo crear el registro");

          throw new Error(createFailureMessage(message));
        }

        // El alta historica crea una ENTIDAD (version 1) y no devuelve registro_id; no hay imagenes en un historico.
        if (historic) {
          finalRegistroId = "entity";
        } else {
          const created = await createResponse.json().catch(() => null);

          if (typeof created?.registro_id !== "string" || !created.registro_id) {
            markUnconfirmed();
            return;
          }

          finalRegistroId = created.registro_id as string;
          progress.current.createdId = finalRegistroId;
          progress.current.saved = sentTexts;
          recordSaved = true;
        }
      } else {
        if (!finalRegistroId) {
          throw new Error(
            "No se encontró registro_id"
          );
        }

        // Sin cambios en los datos no hay PUT (el backend exige al menos un campo); una imagen nueva se sube igual.
        if (Object.keys(payload).length > 0) {
          const updateResponse = await authFetch(
            `${API_URL}/catalogs/${catalogId}/records/${finalRegistroId}`,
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

          Object.assign(progress.current.saved, sentTexts);
          recordSaved = true;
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

        try {
          const uploadResponse = await authFetch(
            `${API_URL}/images/catalogs/${catalogId}/records/${finalRegistroId}`,
            {
              method: "POST",
              body: imageData,
            }
          );

          if (!uploadResponse.ok) {
            // La respuesta puede no ser JSON (proxy, limite de tamano): se lee sin romperse.
            throw new Error((await readTemporalFailure(uploadResponse, "No se pudo subir la imagen")).message);
          }
        } catch (uploadError) {
          const detail = uploadError instanceof Error ? uploadError.message : "No se pudo subir la imagen";

          throw new Error(
            recordSaved
              ? `El registro se guardó, pero falta la imagen. ${detail} ${MSG_RETRY_IMAGE}`
              : `No se pudo subir la imagen. ${detail}`
          );
        }

        progress.current.uploaded.add(image.key);
      }

      progress.current.completed = true;
      operationRef.current?.complete();

      if (onSaved) {
        onSaved(another);
        return;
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
      // Tras el exito el boton sigue ocupado hasta que la navegacion reemplaza el formulario.
      setSaving(progress.current.completed);
    }
  }

  // Salir con algo ya guardado (o posiblemente guardado) vuelve a una lista recargada.
  function handleCancel() {
    // Solo olvida una operacion que ya termino con exito (la persona ya lo sabe).
    if (savedBefore || progress.current.createdId !== undefined) {
      operationRef.current?.complete();
    }

    // En un dialogo basta con cerrarlo (quien lo abrio recarga la lista).
    if (onDismiss) {
      onDismiss();
      return;
    }

    if (progress.current.createdId === undefined && !progress.current.unconfirmed && !savedBefore && !unresolved) {
      router.back();
      return;
    }

    router.push(`/organizations/${organizationId}/catalogs/${catalogId}`);
    router.refresh();
  }

  function createFailureMessage(message: string): string {
    const requiredImages = imageFields.filter((item) => item.obligatorio).map((item) => item.nombre_campo);

    return isRequiredImageRejection(message, requiredImages) ? MSG_REQUIRED_IMAGE_SERVER : message;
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

  const operationAlert = notice && (
    <div ref={noticeRef} tabIndex={-1} className="rounded-lg">
      <Alert tone={notice.tone} title={notice.title} data-operation-notice>
        <p>{notice.text}</p>
        {savedBefore && imageFields.length > 0 && <p>Si llevaba foto, comprueba en el registro que se haya subido; puedes agregarla al editarlo.</p>}
      </Alert>
    </div>
  );

  return (
    <form ref={formRef} onSubmit={handleSubmit} className="space-y-6">
      {savedBefore && operationAlert}

      <div
        // Con un envio sin confirmar hecho desde aqui, los datos no se editan: reintentar manda exactamente lo mismo.
        inert={operation.locked}
        data-record-fields
        className={
          imageFields.length > 0
            ? stacked
              ? "space-y-6"
              : "grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]"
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

          {autoStartField && (
            <p role="note" data-history-auto-note className="mb-5 text-sm text-muted">
              {mode === "create"
                ? `La vigencia empieza en la fecha de «${autoStartField}»; si la dejas vacía, hoy.`
                : "Cambiar el campo que genera versiones crea una nueva vigencia desde hoy; los demás datos se actualizan sin crear versión."}
            </p>
          )}

          {historic && !autoStartField && mode === "create" && (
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
                  info={field.descripcion}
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

              // CAT-LOOKUP: campo REFERENCIA. La llave viaja con el nombre del campo (control oculto); el selector solo ofrece llaves vigentes del origen y el servidor revalida al guardar.
              if (field.es_referencia) {
                const cell = referenceCellOf(initialData, fieldName);

                return (
                  <FormField
                    key={field.campo_id}
                    label={field.etiqueta}
                  info={field.descripcion}
                    htmlFor={fieldName}
                    required={field.obligatorio}
                    hint={locked ?? undefined}
                  >
                    <ReferenceSelect
                      catalogId={catalogId}
                      campoId={field.campo_id}
                      name={fieldName}
                      id={fieldName}
                      required={field.obligatorio}
                      disabled={locked !== null}
                      initialKey={initialText(fieldType, initialValue)}
                      initialLabel={cell?.presentacion ?? null}
                      initialState={cell?.estado ?? null}
                    />
                  </FormField>
                );
              }

              return (
                <FormField
                  key={field.campo_id}
                  label={field.etiqueta}
                  info={field.descripcion}
                  htmlFor={fieldName}
                  required={field.obligatorio}
                  error={fieldError}
                  hint={
                    locked
                      ? locked
                      : fieldType === "TIMESTAMP"
                      ? MSG_TIMESTAMP_HINT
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
                      defaultValue={initialText(fieldType, initialValue)}
                      step={stepOf(fieldType)}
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
                  info={field.descripcion}
                    htmlFor={fieldName}
                    required={field.obligatorio}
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

      {!savedBefore && operationAlert}

      {error && (
        <Alert tone="danger">
          {error}
        </Alert>
      )}

      <FormActions>

        <button
          type="button"
          onClick={handleCancel}
          disabled={saving}
          className={btnSecondary}
        >
          <X className="h-4 w-4" aria-hidden="true" />
          Cancelar
        </button>

        {mode === "create" && (
          <LoadingButton
            variant="secondary"
            loading={saving && savingAnother}
            loadingLabel="Guardando..."
            disabled={saving || hasFieldErrors || unconfirmed || operationBlocked}
            onClick={() => {
              anotherRef.current = true;
              formRef.current?.requestSubmit();
              anotherRef.current = false;
            }}
          >
            Guardar y agregar otro
          </LoadingButton>
        )}

        <LoadingButton type="submit" icon={<Save className="h-4 w-4" aria-hidden="true" />} loading={saving && !savingAnother} loadingLabel="Guardando..." disabled={saving || hasFieldErrors || unconfirmed || operationBlocked}>
          {mode === "edit" ? (historic ? "Guardar corrección" : "Guardar cambios") : "Guardar y cerrar"}
        </LoadingButton>

      </FormActions>
    </form>
  );
}

// Un controlador por formulario; se crea solo en el navegador (efectos y manejadores), nunca durante el render. Si cambia la capacidad se crea otro (lo pendiente vive en el almacenamiento).
function ensureOperation(ref: RefObject<RecordOperation | null>, scope: OperationScope, admitsNew: boolean, onChange: (view: OperationView) => void): RecordOperation {
  if (ref.current && ref.current.admitsNew !== admitsNew) {
    ref.current.stop();
    ref.current = null;
  }

  ref.current ??= createRecordOperation({
    scope,
    admitsNew,
    apiUrl: API_URL,
    fetch: authFetch,
    storage: browserStorage(),
    onChange,
    lock: browserLock,
  });

  return ref.current;
}

function browserStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

// Exclusion entre pestanas (Web Locks). Sin soporte se ejecuta directamente.
function browserLock<T>(name: string, task: () => Promise<T>): Promise<T> {
  const locks = typeof navigator === "undefined" ? undefined : navigator.locks;

  return locks ? (locks.request(name, task) as Promise<T>) : task();
}

// Estado del archivo de una imagen ya registrada. "unknown": no se pudo comprobar.
async function currentImageStatus(catalogId: string, registroId: string, fieldName: string): Promise<string> {
  try {
    const response = await authFetch(
      `${API_URL}/images/catalogs/${catalogId}/records/${registroId}/exists?field_name=${encodeURIComponent(fieldName)}`
    );

    if (!response.ok) {
      return "unknown";
    }

    const body = await response.json();

    return typeof body?.status === "string" ? body.status : "unknown";
  } catch {
    return "unknown";
  }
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

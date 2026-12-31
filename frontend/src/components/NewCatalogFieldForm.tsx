"use client";

import { Plus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import CatalogFieldEditor from "@/components/CatalogFieldEditor";
import CatalogFieldList from "@/components/CatalogFieldList";
import ReferenceFieldSettings, { createReferenceField, useReferenceSources } from "@/components/ReferenceFieldSettings";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import ObjectiveRequirementsStatus from "@/components/ui/ObjectiveRequirementsStatus";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { isObjectivesCatalog } from "@/lib/catalogType";
import { withDrafts } from "@/lib/objectiveRequirements";
import { calculatedFieldsEnabled } from "@/lib/calculatedFields";
import {
  MSG_FIX_FIELDS,
  addRow,
  applyChanges,
  dropRow,
  emptyRow,
  firstInvalidRow,
  moveRow,
  referenceFields,
  removeRow,
  submitBatch,
  updateRow,
  validateRows,
  viewNotice,
  type FieldRow,
  type RowProblems,
} from "@/lib/fieldBuilder";
import type { MoveDirection } from "@/lib/fieldOrder";
import { REFERENCE_TYPE, buildReferencePayload, validateReferenceDraft } from "@/lib/referenceFields";
import { useListReorder } from "@/lib/useListReorder";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import type { CatalogField } from "@/services/catalogSchema";
import Alert from "@/components/ui/Alert";

interface NewCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  // Tipo del catalogo (`normal` | `objetivos`): con objetivos se muestra el indicador de campos minimos. Solo informativo; el backend decide.
  catalogType?: string | null;
  // Campos ya creados del catalogo: un campo calculado puede usarlos, y se comparan para detectar nombres repetidos.
  fields?: CatalogField[];
  // CAT-LOOKUP habilitado en el backend: el selector de tipo ofrece «Referencia».
  references?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Control que recibe el foco tras un error: el id del elemento es `${control}-${id}`.
interface FocusRequest {
  id: number;
  control: "nombre" | "etiqueta" | "tipo" | "formula";
  token: number;
}

type Notice = { tone: "warning" | "info"; text: string; title?: string };

// Mensajes de la operacion de conflicto. Nunca hay reintento automatico: se recarga la estructura y se pide revisar.
const MSG_CONFLICT_RELOADED =
  "Otra operación modificó los campos de este catálogo mientras se creaban los nuevos, y no se creó ningún campo. Actualizamos la lista de campos existentes; revisa tus borradores y vuelve a intentarlo.";
const MSG_ORDER_RELOADED =
  "La estructura de campos cambió desde que abriste esta pantalla, y no se creó ningún campo. Actualizamos la lista de campos existentes; revisa tus borradores y vuelve a intentarlo.";
const MSG_REFERENCE_CREATED = "Usa «Actualizar tabla» para que se pueda capturar, importar y consultar.";
const MSG_REFERENCE_ALONE = "Un campo de referencia se crea solo, sin otros en la lista.";
const MSG_ATOMIC_REJECTED = "El servidor rechazó algunos campos y no se creó ninguno. Corrige los marcados y vuelve a intentarlo.";

// Constructor de campos: lista a la izquierda, editor del campo seleccionado a la derecha. Todos los campos se configuran antes de crear y se guardan JUNTOS en una sola solicitud
// (`POST /catalogs/{id}/fields/batch`, atomica: o se crean todos o ninguno; la logica vive en lib/fieldBuilder.ts). El orden de la lista es el orden de creacion y se cambia sin
// tocar el servidor. El navegador avisa de nombres invalidos, reservados y repetidos; el backend valida igual y devuelve errores por campo.
export default function NewCatalogFieldForm({
  organizationId,
  catalogId,
  catalogType,
  fields = [],
  references = false,
}: NewCatalogFieldFormProps) {
  const router = useRouter();

  // Solo oculta la interfaz mientras el backend no tenga la funcion habilitada; el backend decide (con su bandera apagada responde 409/400).
  const calculatedEnabled = calculatedFieldsEnabled();

  const [rows, setRows] = useState<FieldRow[]>(() => [emptyRow(1)]);
  const [selectedId, setSelectedId] = useState(1);
  const [submitting, setSubmitting] = useState(false);
  const [showProblems, setShowProblems] = useState(false);
  const [generalError, setGeneralError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  // Campos creados pero con la vista de campos calculados pendiente: no se navega solo, para que el aviso no se pierda.
  const [createdNotice, setCreatedNotice] = useState<Notice | null>(null);
  const [focusRequest, setFocusRequest] = useState<FocusRequest | null>(null);

  const nextId = useRef(2);
  const focusToken = useRef(0);
  // Un segundo envio (Enter repetido, doble clic antes de que React pinte) no arranca otro guardado.
  const saving = useRef(false);

  const selected = rows.find((row) => row.id === selectedId) ?? rows[0];
  const listFields = referenceFields(rows, fields);
  // Un campo REFERENCIA se guarda con el alta individual (`POST /fields`): el lote no lo admite.
  // El cruce se guarda como campo calculado: hacen falta las dos funciones.
  const referenceAvailable = references && calculatedEnabled;
  const isReference = referenceAvailable && rows.length === 1 && selected.kind === "normal" && selected.tipo === REFERENCE_TYPE;
  const { catalogs, originFields } = useReferenceSources(isReference, organizationId, catalogId, selected.origenId ?? "");
  const referenceDraft = {
    nombre_campo: selected.nombre_campo,
    etiqueta: selected.etiqueta,
    localId: selected.localId ?? "",
    origenId: selected.origenId ?? "",
    llaveId: selected.llaveId ?? "",
    valorId: selected.presentacionId ?? "",
  };
  const reorder = useListReorder<number>({
    ids: rows.map((row) => row.id),
    onMove: (id, direction) => handleMove(id, direction),
    onDrop: (from, to) => handleReorder(from, to),
    disabled: submitting || createdNotice !== null || rows.some((row) => row.status === "done"),
  });
  // Un borrador sin tocar no es un cambio.
  const unsaved = useUnsavedChanges({
    dirty: createdNotice === null && (rows.length > 1 || JSON.stringify(rows[0]) !== JSON.stringify(emptyRow(rows[0].id))),
    busy: submitting,
  });
  const fieldsPath = `/organizations/${organizationId}/catalogs/${catalogId}/fields`;

  // Lleva el foco al control con el problema una vez que el editor del campo seleccionado ya esta en pantalla.
  useEffect(() => {
    if (focusRequest) {
      // El bloque del calculo no tiene un solo control: el foco va a su primer control (la operacion), desde donde se recorre el resto.
      document.getElementById(focusRequest.control === "formula" ? `calc-${focusRequest.id}-op` : `${focusRequest.control}-${focusRequest.id}`)?.focus();
    }
  }, [focusRequest]);

  function requestFocus(id: number, control: FocusRequest["control"]) {
    focusToken.current += 1;
    setFocusRequest({ id, control, token: focusToken.current });
  }

  function changeRow(id: number, changes: Partial<FieldRow>) {
    setRows((current) => updateRow(current, id, changes));
  }

  function handleAdd() {
    const id = nextId.current++;
    const next = addRow({ rows, selectedId }, id);

    setRows(next.rows);
    setSelectedId(next.selectedId);
  }

  function handleRemove(id: number) {
    const next = removeRow({ rows, selectedId }, id);

    setRows(next.rows);
    setSelectedId(next.selectedId);
  }

  // Reordenar solo cambia el estado local: ninguna solicitud por movimiento.
  function handleMove(id: number, direction: MoveDirection) {
    setRows((current) => moveRow(current, id, direction));
  }

  function handleReorder(fromId: number, toId: number) {
    setRows((current) => dropRow(current, fromId, toId));
  }

  async function createReference() {
    const invalid = firstInvalidRow(rows, fields);
    const found = validateReferenceDraft(referenceDraft);
    const payload = originFields && buildReferencePayload(referenceDraft, originFields, fields.reduce((max, field) => Math.max(max, field.orden), 0) + 1);

    if (invalid || Object.keys(found).length > 0 || !payload) {
      setShowProblems(true);
      setGeneralError(MSG_FIX_FIELDS);

      if (invalid && invalid.control !== "formula") {
        requestFocus(invalid.row.id, invalid.control);
      } else {
        document.getElementById(found.localId ? "reference-local" : found.origenId ? "reference-origin" : found.llaveId ? "reference-key" : "reference-shown")?.focus();
      }

      return;
    }

    saving.current = true;
    setSubmitting(true);

    const failure = await createReferenceField(catalogId, payload);

    if (failure === null) {
      setCreatedNotice({ tone: "info", title: "Campo de referencia creado.", text: MSG_REFERENCE_CREATED });
    } else {
      setGeneralError(failure);
    }

    // Ya creado, `createdNotice` impide un segundo envio.
    saving.current = false;
    setSubmitting(false);
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (saving.current || createdNotice) {
      return;
    }

    setGeneralError(null);
    setNotice(null);

    if (isReference) {
      await createReference();
      return;
    }

    // Los campos no seleccionados no estan en pantalla: se revisan todos antes de enviar nada y se muestra el primero con problemas.
    const invalid = firstInvalidRow(rows, fields);

    if (invalid) {
      setShowProblems(true);
      setSelectedId(invalid.row.id);
      setGeneralError(MSG_FIX_FIELDS);

      if (invalid.control === "nombre" || invalid.control === "etiqueta" || invalid.control === "formula") {
        requestFocus(invalid.row.id, invalid.control);
      }

      return;
    }

    saving.current = true;
    setSubmitting(true);
    setRows((current) => current.map((row) => (row.status === "done" ? row : { ...row, status: "saving", error: undefined, errorField: undefined, issues: undefined })));

    let completed = false;

    try {
      const result = await submitBatch(rows, fields, (payload) =>
        authFetch(`${API_URL}/catalogs/${catalogId}/fields/batch`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify(payload),
        }),
      );

      if (result.outcome === "nothing-to-save") {
        unsaved.leave(() => router.push(fieldsPath));
        return;
      }

      if (result.outcome === "invalid") {
        setRows(result.rows.map((row) => (row.status === "saving" ? { ...row, status: "idle" } : row)));
        setShowProblems(true);
        setSelectedId(result.firstInvalidId);
        setGeneralError(MSG_FIX_FIELDS);
        return;
      }

      setRows(result.rows);

      if (result.outcome === "created") {
        const pending = viewNotice(result.view);

        if (pending) {
          setCreatedNotice(pending);
          return;
        }

        completed = true;
        unsaved.leave(() => {
          router.push(fieldsPath);
          router.refresh();
        });
        return;
      }

      const failure = result.failure;

      if (failure.kind === "structure-conflict" || failure.kind === "order-conflict") {
        // Otra operacion toco la estructura: se recargan los campos existentes (los borradores se conservan) y se pide revisar. NUNCA se reintenta solo.
        setNotice({ tone: "warning", text: failure.kind === "structure-conflict" ? MSG_CONFLICT_RELOADED : MSG_ORDER_RELOADED });
        unsaved.leave(() => router.refresh());
        return;
      }

      if (failure.kind === "issues") {
        setSelectedId(result.firstErrorId ?? selectedId);
        // Sin ningun campo asociado (limite del lote, permisos...): solo el mensaje real del servidor. Con campos marcados: el aviso de lote atomico y, aparte, los generales.
        setGeneralError(
          result.firstErrorId === null && result.general.length > 0
            ? result.general.join(" ")
            : result.general.length > 0
              ? `${MSG_ATOMIC_REJECTED} ${result.general.join(" ")}`
              : MSG_ATOMIC_REJECTED,
        );

        if (result.firstErrorId !== null && (result.firstErrorControl === "nombre" || result.firstErrorControl === "etiqueta" || result.firstErrorControl === "tipo" || result.firstErrorControl === "formula")) {
          requestFocus(result.firstErrorId, result.firstErrorControl);
        }

        return;
      }

      // Control ausente, permisos, red u otro rechazo: el detalle real, sin ocultarlo.
      setGeneralError(failure.message);
    } finally {
      // Ya creados, la pantalla sigue bloqueada hasta salir.
      if (!completed) {
        saving.current = false;
        setSubmitting(false);
      }
    }
  }

  // Problemas de todos los campos pendientes. Antes de intentar crear solo se avisa en vivo del NOMBRE (invalido, reservado o repetido) y solo cuando ya hay algo escrito;
  // despues del primer intento se muestra todo, en el editor y en la lista.
  const validation = validateRows(rows, fields);
  const hasName = (row: FieldRow) => row.nombre_campo.trim() !== "";
  const problemsOf = (row: FieldRow): RowProblems => {
    const all = validation.get(row.id) ?? {};

    if (showProblems) {
      return all;
    }

    return hasName(row) && all.nombre ? { nombre: all.nombre } : {};
  };

  const problems = problemsOf(selected);
  const invalidIds = rows.filter((row) => Object.keys(problemsOf(row)).length > 0).map((row) => row.id);
  const locked = submitting || createdNotice !== null;

  return (
    <form onSubmit={handleSubmit} noValidate className="rounded-lg border border-line bg-surface" data-work-surface="fields-new">
      <div className="space-y-6 p-5 sm:p-6">
      {/* Catalogo de objetivos: el indicador se recalcula en vivo con los campos existentes + los borradores (agregar, quitar, cambiar tipo, normal/calculado). Reordenar no lo cambia. Es una guia:
          un lote incompleto se puede guardar (D3, construccion incremental); el backend solo exige la estructura completa para crear la tabla. */}
      {isObjectivesCatalog({ tipo_catalogo: catalogType }) && <ObjectiveRequirementsStatus fields={withDrafts(fields, rows)} />}

      <LoadingOverlay active={submitting} label="Creando campos..." description="Puede tardar varios segundos. No cierres esta página.">
        <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
          <CatalogFieldList
            rows={rows}
            fields={listFields}
            selectedId={selected.id}
            onSelect={setSelectedId}
            onAdd={handleAdd}
            onRemove={handleRemove}
            reorder={reorder}
            disabled={locked}
            invalidIds={invalidIds}
            addBlockedReason={isReference ? MSG_REFERENCE_ALONE : undefined}
          />

          <CatalogFieldEditor
            key={selected.id}
            row={selected}
            position={rows.indexOf(selected) + 1}
            fields={referenceFields(rows, fields, selected.id)}
            calculatedEnabled={calculatedEnabled}
            disabled={locked}
            problems={problems}
            onChange={(changes) => changeRow(selected.id, applyChanges(selected, changes))}
            referenceAllowed={referenceAvailable && rows.length === 1}
            referenceSettings={
              isReference ? (
                <ReferenceFieldSettings
                  localFields={fields}
                  catalogs={catalogs}
                  originFields={originFields}
                  localId={referenceDraft.localId}
                  origenId={referenceDraft.origenId}
                  llaveId={referenceDraft.llaveId}
                  valorId={referenceDraft.valorId}
                  problems={showProblems ? validateReferenceDraft(referenceDraft) : {}}
                  disabled={locked}
                  onChange={(changes) => changeRow(selected.id, changes)}
                />
              ) : undefined
            }
          />
        </div>
      </LoadingOverlay>

      {notice && (
        <Alert tone={notice.tone === "warning" ? "warning" : "info"} role="alert">
          {notice.text}
        </Alert>
      )}

      {generalError && (
        <Alert tone="danger">
          {generalError}
        </Alert>
      )}

      {createdNotice && (
        <Alert
          tone={createdNotice.tone === "warning" ? "warning" : "success"}
          title={createdNotice.title ?? "Campos creados correctamente."}
          actions={
            <button
              type="button"
              onClick={() => {
                router.push(fieldsPath);
                router.refresh();
              }}
              className={btnPrimary}
            >
              Ir a los campos
            </button>
          }
        >
          <p>{createdNotice.text}</p>
        </Alert>
      )}

      </div>

      {!createdNotice && (
        <FormActions card>

          <button
            type="button"
            onClick={() => unsaved.request(() => router.push(fieldsPath))}
            disabled={submitting}
            className={btnSecondary}
          >
            <X className="h-4 w-4" aria-hidden="true" />
            Cancelar
          </button>

          <LoadingButton type="submit" icon={<Plus className="h-4 w-4" aria-hidden="true" />} loading={submitting} loadingLabel="Creando campos...">
            {isReference ? "Crear campo" : "Crear campos"}
          </LoadingButton>

        </FormActions>
      )}

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}

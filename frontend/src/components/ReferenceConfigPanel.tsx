"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import SectionCard from "@/components/ui/SectionCard";
import Switch from "@/components/ui/Switch";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_NO_KEY_IN_ORIGIN,
  buildReferencePayload,
  declaredKey,
  consumersNote,
  incomingSummary,
  type ReferenceConsumer,
  keyCandidates,
  presentationCandidates,
  referenceFailureMessage,
  reservedKey,
  validateReferenceDraft,
  type IncomingReference,
  type ReferenceFieldDraft,
} from "@/lib/referenceFields";
import type { CatalogField } from "@/services/catalogSchema";
import type { Catalog } from "@/types/catalog";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface ReferenceConfigPanelProps {
  organizationId: string;
  catalogId: string;
  // Campos activos de ESTE catalogo (con la marca de llave que solo reciben ADMIN y SUPER_ADMIN).
  fields: CatalogField[];
  // Un catalogo de objetivos no puede declarar llave; un campo REFERENCIA puede crearse en cualquier catalogo normal o historico.
  normalCatalog: boolean;
  // Catalogo historico: su llave solo puede ser su unica `clave_negocio` (el servidor lo valida); el selector ofrece solo ese campo.
  historicCatalog?: boolean;
}

type Message = { tone: "success" | "danger" | "info"; text: string } | null;

const EMPTY_DRAFT: ReferenceFieldDraft = { nombre_campo: "", etiqueta: "", obligatorio: false, origenId: "", presentacionId: "" };

// CAT-LOOKUP etapa 4: configuracion de referencias (ADMIN y SUPER_ADMIN). Dos secciones: la llave de referencia de ESTE catalogo (para que otros lo referencien) y los campos de referencia
// hacia otros catalogos. El servidor valida todo (permisos, organizacion, vigencia, ciclos); aqui solo se guian la seleccion y los mensajes.
export default function ReferenceConfigPanel({ organizationId, catalogId, fields, normalCatalog, historicCatalog = false }: ReferenceConfigPanelProps) {
  const router = useRouter();
  const declared = declaredKey(fields);
  const reserved = reservedKey(fields);

  // --- llave de referencia ---
  const [keyChoice, setKeyChoice] = useState(declared?.campo_id ?? reserved?.campo_id ?? "");
  // Llave confirmada por el servidor: la eleccion pendiente se compara con ella.
  const [storedKey, setStoredKey] = useState(keyChoice);
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyMessage, setKeyMessage] = useState<Message>(null);
  const [incoming, setIncoming] = useState<IncomingReference[] | null>(null);
  const [consumers, setConsumers] = useState<ReferenceConsumer[] | null>(null);

  // --- campo de referencia ---
  const [draft, setDraft] = useState<ReferenceFieldDraft>(EMPTY_DRAFT);
  const [catalogs, setCatalogs] = useState<Catalog[] | null>(null);
  // El esquema cargado lleva el id del origen que lo pidio: un origen distinto (o ninguno) lo invalida sin tocar el estado dentro del efecto.
  const [loaded, setLoaded] = useState<{ id: string; fields: CatalogField[] } | null>(null);
  const originFields = loaded !== null && loaded.id === draft.origenId ? loaded.fields : null;
  const [showProblems, setShowProblems] = useState(false);
  const [fieldBusy, setFieldBusy] = useState(false);
  const [fieldMessage, setFieldMessage] = useState<Message>(null);

  const unsaved = useUnsavedChanges({
    dirty: JSON.stringify(draft) !== JSON.stringify(EMPTY_DRAFT) || keyChoice !== storedKey,
    busy: keyBusy || fieldBusy,
  });

  useEffect(() => {
    let cancelled = false;

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/references`)
      .then(async (response) => (response.ok ? ((await response.json()) as { data: IncomingReference[]; consumidores?: ReferenceConsumer[] }) : null))
      .then((body) => {
        if (!cancelled) {
          setIncoming(body ? body.data : null);
          setConsumers(body?.consumidores ?? null);
        }
      })
      .catch(() => !cancelled && setIncoming(null));

    authFetch(`${API_URL}/catalogs?organization_id=${encodeURIComponent(organizationId)}&activo=true`)
      .then(async (response) => (response.ok ? ((await response.json()) as { data: Catalog[] }).data : null))
      .then((data) => !cancelled && setCatalogs((data ?? []).filter((item) => item.catalogo_id !== catalogId)))
      .catch(() => !cancelled && setCatalogs([]));

    return () => {
      cancelled = true;
    };
  }, [organizationId, catalogId]);

  // El esquema del origen se pide al elegirlo: de ahi salen su llave declarada y los campos que se pueden mostrar.
  useEffect(() => {
    if (draft.origenId === "") {
      return;
    }

    let cancelled = false;
    const id = draft.origenId;

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(id)}/schema`)
      .then(async (response) => (response.ok ? ((await response.json()) as { fields: CatalogField[] }).fields : []))
      .then((list) => !cancelled && setLoaded({ id, fields: list }))
      .catch(() => !cancelled && setLoaded({ id, fields: [] }));

    return () => {
      cancelled = true;
    };
  }, [draft.origenId]);

  async function saveKey(campoId: string | null) {
    setKeyBusy(true);
    setKeyMessage(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/reference-key`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ campo_id: campoId }),
      });
      const body = await response.json().catch(() => null);

      if (!response.ok) {
        setKeyMessage({ tone: "danger", text: referenceFailureMessage(body) });
        return;
      }

      setKeyMessage({ tone: "success", text: campoId ? "La llave de referencia quedó declarada." : "La llave de referencia se retiró; sigue reservada." });
      setStoredKey(keyChoice);
      // Primero se retira la guarda de «Atrás»: su retroceso descartaria esta recarga.
      unsaved.leave(() => router.refresh());
    } catch (failure) {
      setKeyMessage({ tone: "danger", text: failure instanceof Error ? failure.message : "No se pudo guardar la llave." });
    } finally {
      setKeyBusy(false);
    }
  }

  async function createField(event: React.FormEvent) {
    event.preventDefault();

    const problems = validateReferenceDraft(draft, originFields);

    if (Object.keys(problems).length > 0 || originFields === null) {
      setShowProblems(true);

      const ids = { nombre_campo: "reference-name", etiqueta: "reference-label", origenId: "reference-origin", presentacionId: "reference-shown" };
      const first = (Object.keys(ids) as (keyof typeof ids)[]).find((key) => problems[key] !== undefined);

      if (first) {
        document.getElementById(ids[first])?.focus();
      }

      return;
    }

    const order = fields.reduce((max, field) => Math.max(max, field.orden), 0) + 1;
    const payload = buildReferencePayload(draft, originFields, order);

    if (payload === null) {
      setShowProblems(true);
      return;
    }

    setFieldBusy(true);
    setFieldMessage(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/fields`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = await response.json().catch(() => null);

      if (!response.ok) {
        setFieldMessage({ tone: "danger", text: referenceFailureMessage(body) });
        return;
      }

      setDraft(EMPTY_DRAFT);
      setShowProblems(false);
      setFieldMessage({ tone: "info", text: "Campo de referencia creado. Usa «Actualizar tabla» para que se pueda capturar, importar y consultar." });
      unsaved.leave(() => router.refresh());
    } catch (failure) {
      setFieldMessage({ tone: "danger", text: failure instanceof Error ? failure.message : "No se pudo crear el campo." });
    } finally {
      setFieldBusy(false);
    }
  }

  const candidates = keyCandidates(fields).filter((field) => !historicCatalog || field.clave_negocio === true);
  const problems = showProblems ? validateReferenceDraft(draft, originFields) : {};
  const shown = originFields ? presentationCandidates(originFields) : [];
  const dependents = incoming ? incomingSummary(incoming, () => false) : null;
  const published = consumersNote(consumers);

  return (
    <div className="space-y-6" data-reference-config>
      {normalCatalog && (
        <SectionCard title="Llave de referencia" description="Campo único que otros catálogos usan para referenciar los registros de este catálogo." layout="stack">
          <div className="space-y-4">
            {declared && <p className="text-sm text-secondary">Llave declarada: <strong>{declared.etiqueta}</strong>.</p>}
            {!declared && reserved && <p className="text-sm text-secondary">La llave estuvo declarada y quedó reservada: <strong>{reserved.etiqueta}</strong>. Solo puede volver a declararse ese campo.</p>}
            {!declared && !reserved && <p className="text-sm text-secondary">Este catálogo todavía no tiene llave de referencia.</p>}

            <div className="max-w-sm">
              <FormField label="Campo llave" htmlFor="reference-key-field">
                <select
                  id="reference-key-field"
                  value={keyChoice}
                  disabled={keyBusy || (reserved !== null && declared === null)}
                  onChange={(event) => setKeyChoice(event.target.value)}
                  className={inputClass}
                >
                  <option value="">Seleccionar</option>
                  {candidates.map((field) => (
                    <option key={field.campo_id} value={field.campo_id}>
                      {field.etiqueta}
                    </option>
                  ))}
                </select>
              </FormField>
            </div>

            <div className="flex flex-wrap gap-3">
              <LoadingButton loading={keyBusy} loadingLabel="Guardando..." disabled={keyChoice === "" || keyChoice === declared?.campo_id} onClick={() => void saveKey(keyChoice)}>
                Guardar llave
              </LoadingButton>
              {declared && (
                <LoadingButton variant="secondary" loading={keyBusy} loadingLabel="Retirando..." onClick={() => void saveKey(null)}>
                  Retirar llave
                </LoadingButton>
              )}
            </div>

            {keyMessage && <Alert tone={keyMessage.tone}>{keyMessage.text}</Alert>}

            {dependents && incoming && (incoming.length > 0 || published !== null) && (
              <Alert tone="info" title="Catálogos que referencian a este">
                {incoming.length > 0 && (
                  <p>
                  {incoming.length === 1 ? "1 campo de otro catálogo apunta" : `${incoming.length} campos de otros catálogos apuntan`} a este catálogo
                  {dependents.named.length > 0 ? `: ${dependents.named.join(", ")}` : ""}. Mientras existan, no se pueden borrar ni cerrar los registros referenciados ni eliminar el catálogo.
                  </p>
                )}
                {published && <p>{published}</p>}
              </Alert>
            )}
          </div>
        </SectionCard>
      )}

      <SectionCard title="Campo de referencia" description="Crea un campo que apunta a registros de otro catálogo de la organización. Se captura eligiendo un registro y se muestra con su nombre." layout="stack">
        <form onSubmit={createField} noValidate className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2" inert={fieldBusy}>
            <FormField label="Nombre del campo" htmlFor="reference-name" required error={problems.nombre_campo}>
              <input id="reference-name" value={draft.nombre_campo} onChange={(event) => setDraft({ ...draft, nombre_campo: event.target.value })} aria-invalid={problems.nombre_campo !== undefined} className={inputClass} />
            </FormField>

            <FormField label="Etiqueta" htmlFor="reference-label" required error={problems.etiqueta}>
              <input id="reference-label" value={draft.etiqueta} onChange={(event) => setDraft({ ...draft, etiqueta: event.target.value })} aria-invalid={problems.etiqueta !== undefined} className={inputClass} />
            </FormField>

            <FormField label="Catálogo de origen" htmlFor="reference-origin" required error={problems.origenId}>
              <select
                id="reference-origin"
                value={draft.origenId}
                disabled={catalogs === null}
                onChange={(event) => setDraft({ ...draft, origenId: event.target.value, presentacionId: "" })}
                aria-invalid={problems.origenId !== undefined}
                className={inputClass}
              >
                <option value="">{catalogs === null ? "Cargando…" : "Seleccionar"}</option>
                {(catalogs ?? []).map((item) => (
                  <option key={item.catalogo_id} value={item.catalogo_id}>
                    {item.nombre}
                  </option>
                ))}
              </select>
            </FormField>

            <FormField label="Campo que se muestra" htmlFor="reference-shown" required error={problems.presentacionId} hint="Es el nombre que verá el usuario junto a la llave.">
              <select
                id="reference-shown"
                value={draft.presentacionId}
                disabled={originFields === null || declaredKey(originFields) === null}
                onChange={(event) => setDraft({ ...draft, presentacionId: event.target.value })}
                aria-invalid={problems.presentacionId !== undefined}
                className={inputClass}
              >
                <option value="">Seleccionar</option>
                {shown.map((field) => (
                  <option key={field.campo_id} value={field.campo_id}>
                    {field.etiqueta}
                  </option>
                ))}
              </select>
            </FormField>
          </div>

          {originFields !== null && declaredKey(originFields) === null && draft.origenId !== "" && <Alert tone="warning">{MSG_NO_KEY_IN_ORIGIN}</Alert>}

          <Switch id="reference-required" disabled={fieldBusy} checked={draft.obligatorio} onChange={(checked) => setDraft({ ...draft, obligatorio: checked })} label="Obligatorio" description="El registro no se guarda sin una referencia." />

          {fieldMessage && <Alert tone={fieldMessage.tone}>{fieldMessage.text}</Alert>}

          <LoadingButton type="submit" loading={fieldBusy} loadingLabel="Creando campo...">
            Crear campo de referencia
          </LoadingButton>
        </form>
      </SectionCard>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </div>
  );
}

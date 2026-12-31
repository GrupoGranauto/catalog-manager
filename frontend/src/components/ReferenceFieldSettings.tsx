"use client";

import { useEffect, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import { authFetch } from "@/lib/authFetch";
import { matchCandidates, referenceFailureMessage, valueCandidates, type ReferenceDraftProblems } from "@/lib/referenceFields";
import type { CatalogField } from "@/services/catalogSchema";
import type { Catalog } from "@/types/catalog";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Catalogos que se pueden elegir como origen y campos del elegido. Solo se piden cuando el tipo del campo es Referencia.
export function useReferenceSources(active: boolean, organizationId: string, catalogId: string, origenId: string) {
  const [catalogs, setCatalogs] = useState<Catalog[] | null>(null);
  // El esquema cargado lleva el id del origen que lo pidio: un origen distinto (o ninguno) lo invalida sin tocar el estado dentro del efecto.
  const [loaded, setLoaded] = useState<{ id: string; fields: CatalogField[] } | null>(null);

  useEffect(() => {
    if (!active) {
      return;
    }

    let cancelled = false;

    authFetch(`${API_URL}/catalogs?organization_id=${encodeURIComponent(organizationId)}&activo=true`)
      .then(async (response) => (response.ok ? ((await response.json()) as { data: Catalog[] }).data : null))
      .then((data) => !cancelled && setCatalogs((data ?? []).filter((item) => item.catalogo_id !== catalogId)))
      .catch(() => !cancelled && setCatalogs([]));

    return () => {
      cancelled = true;
    };
  }, [active, organizationId, catalogId]);

  // El esquema del origen se pide al elegirlo: de ahi salen su llave declarada y los campos que se pueden mostrar.
  useEffect(() => {
    if (!active || origenId === "") {
      return;
    }

    let cancelled = false;

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(origenId)}/schema`)
      .then(async (response) => (response.ok ? ((await response.json()) as { fields: CatalogField[] }).fields : []))
      .then((fields) => !cancelled && setLoaded({ id: origenId, fields }))
      .catch(() => !cancelled && setLoaded({ id: origenId, fields: [] }));

    return () => {
      cancelled = true;
    };
  }, [active, origenId]);

  return { catalogs, originFields: loaded !== null && loaded.id === origenId ? loaded.fields : null };
}

// Alta individual del campo de referencia (el lote no lo admite). Devuelve null si se creo o el motivo del rechazo.
export async function createReferenceField(catalogId: string, payload: Record<string, unknown>): Promise<string | null> {
  try {
    const response = await authFetch(`${API_URL}/catalogs/${catalogId}/fields`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    return response.ok ? null : referenceFailureMessage(await response.json().catch(() => null));
  } catch (failure) {
    return failure instanceof Error ? failure.message : "No se pudo crear el campo.";
  }
}

interface ReferenceFieldSettingsProps {
  localFields: CatalogField[];
  catalogs: Catalog[] | null;
  originFields: CatalogField[] | null;
  localId: string;
  origenId: string;
  llaveId: string;
  valorId: string;
  problems: ReferenceDraftProblems;
  disabled?: boolean;
  onChange: (changes: { localId?: string; origenId?: string; llaveId?: string; presentacionId?: string }) => void;
}

// Bloque propio de un campo de referencia en «Nuevo campo»: con que se identifica el registro, contra que se compara y que se trae.
export default function ReferenceFieldSettings({ localFields, catalogs, originFields, localId, origenId, llaveId, valorId, problems, disabled = false, onChange }: ReferenceFieldSettingsProps) {
  const originPending = disabled || originFields === null;

  const select = (id: string, label: string, value: string, error: string | undefined, options: { id: string; text: string }[], off: boolean, apply: (next: string) => void, hint?: string) => (
    <FormField label={label} htmlFor={id} required error={error} hint={hint}>
      <select id={id} value={value} disabled={off} onChange={(event) => apply(event.target.value)} aria-invalid={error !== undefined} className={inputClass}>
        <option value="">Seleccionar</option>
        {options.map((item) => (
          <option key={item.id} value={item.id}>
            {item.text}
          </option>
        ))}
      </select>
    </FormField>
  );
  const asOptions = (items: CatalogField[]) => items.map((field) => ({ id: field.campo_id, text: field.etiqueta }));

  return (
    <div className="space-y-4">
      <p className="text-xs text-muted">Trae un dato de otro catálogo cuando coincide con un campo de esta tabla. Se llena solo y no se captura.</p>

      <div className="grid gap-5 sm:grid-cols-2">
        {select("reference-local", "Campo de esta tabla", localId, problems.localId, asOptions(matchCandidates(localFields)), disabled, (next) => onChange({ localId: next }), "El que identifica cada registro.")}
        {select("reference-origin", "Catálogo de origen", origenId, problems.origenId, (catalogs ?? []).map((item) => ({ id: item.catalogo_id, text: item.nombre })), disabled || catalogs === null, (next) => onChange({ origenId: next, llaveId: "", presentacionId: "" }))}
        {select("reference-key", "Se compara con", llaveId, problems.llaveId, asOptions(matchCandidates(originFields ?? [])), originPending, (next) => onChange({ llaveId: next }), "Campo del catálogo de origen.")}
        {select("reference-shown", "Campo que se trae", valorId, problems.valorId, asOptions(valueCandidates(originFields ?? [])), originPending, (next) => onChange({ presentacionId: next }), "Lo que se mostrará cuando coincidan.")}
      </div>
    </div>
  );
}

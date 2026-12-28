"use client";

import { useEffect, useState } from "react";

import Alert from "@/components/ui/Alert";
import FormField, { inputClass } from "@/components/ui/FormField";
import { authFetch } from "@/lib/authFetch";
import { MSG_NO_KEY_IN_ORIGIN, declaredKey, presentationCandidates, referenceFailureMessage, type ReferenceDraftProblems } from "@/lib/referenceFields";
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
  catalogs: Catalog[] | null;
  originFields: CatalogField[] | null;
  origenId: string;
  presentacionId: string;
  problems: ReferenceDraftProblems;
  disabled?: boolean;
  onChange: (changes: { origenId?: string; presentacionId?: string }) => void;
}

// Bloque propio de un campo REFERENCIA en «Nuevo campo»: catalogo de origen y campo que se muestra.
export default function ReferenceFieldSettings({ catalogs, originFields, origenId, presentacionId, problems, disabled = false, onChange }: ReferenceFieldSettingsProps) {
  const shown = originFields ? presentationCandidates(originFields) : [];
  const originWithoutKey = origenId !== "" && originFields !== null && declaredKey(originFields) === null;

  return (
    <div className="space-y-4">
      <p className="text-xs text-muted">Apunta a registros de otro catálogo de la organización. Se captura eligiendo un registro y se muestra con su nombre.</p>

      <div className="grid gap-5 sm:grid-cols-2">
        <FormField label="Catálogo de origen" htmlFor="reference-origin" required error={originWithoutKey ? undefined : problems.origenId}>
          <select
            id="reference-origin"
            value={origenId}
            disabled={disabled || catalogs === null}
            onChange={(event) => onChange({ origenId: event.target.value, presentacionId: "" })}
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
            value={presentacionId}
            disabled={disabled || originFields === null || originWithoutKey}
            onChange={(event) => onChange({ presentacionId: event.target.value })}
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

      {originWithoutKey && <Alert tone="warning">{MSG_NO_KEY_IN_ORIGIN}</Alert>}
    </div>
  );
}

"use client";

import { Lock } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import SectionCard from "@/components/ui/SectionCard";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_CONFIG_IMMUTABLE,
  configurableFields,
  inFieldOrder,
  sameConfig,
  savedConfig,
  validateConfig,
  type ConfigurableField,
} from "@/lib/catalogVigencia";
import { readTemporalFailure } from "@/lib/temporalErrors";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import Alert from "@/components/ui/Alert";

interface VigenciaConfigPanelProps {
  catalogId: string;
  fields: (ConfigurableField & { etiqueta: string })[];
  // La tabla fisica ya existe: la configuracion queda de solo lectura y protegida.
  tableExists: boolean;
  // Solo quien administra campos (MANAGE_FIELDS) puede cambiarla; los demas la ven en lectura.
  canEdit: boolean;
  // Historico automatico: la fecha inicial no entra en la configuracion y exactamente UN campo genera versiones.
  autoStartField?: string | null;
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Configuracion de un catalogo HISTORICO: clave de negocio (uno o varios campos) y campos que generan una nueva vigencia (cero o mas). Editable solo antes de crear la tabla fisica;
// despues es de solo lectura (el backend la rechaza con TEMPORAL_CONFIGURATION_IMMUTABLE). PUT /catalogs/{id}/vigencia-config.
export default function VigenciaConfigPanel({ catalogId, fields, tableExists, canEdit, autoStartField = null }: VigenciaConfigPanelProps) {
  const router = useRouter();
  const options = configurableFields(fields).filter((field) => field.nombre_campo !== autoStartField);
  const saved = savedConfig(fields);

  const [keys, setKeys] = useState<string[]>(saved.clave_negocio);
  const [versioned, setVersioned] = useState<string[]>(saved.versionado);
  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const editable = canEdit && !tableExists;
  const current = { clave_negocio: keys, versionado: versioned };
  const problem = validateConfig(current, fields);
  const unchanged = sameConfig(current, saved);
  // D1: casillas marcadas sin guardar.
  const unsaved = useUnsavedChanges({ dirty: editable && !unchanged, busy: saving });

  function toggle(list: string[], setList: (next: string[]) => void, other: string[], setOther: (next: string[]) => void, name: string) {
    setNotice(null);
    setError(null);

    if (list.includes(name)) {
      setList(list.filter((item) => item !== name));

      return;
    }

    // Historico automatico: un solo campo genera versiones (marcar otro sustituye al anterior).
    setList(autoStartField && list === versioned ? [name] : [...list, name]);
    // Un campo no puede ser clave y generar nueva vigencia a la vez: marcar uno desmarca el otro.
    setOther(other.filter((item) => item !== name));
  }

  async function handleSave() {
    if (saving || problem) {
      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);
    setNotice(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/vigencia-config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clave_negocio: inFieldOrder(keys, fields), versionado: inFieldOrder(versioned, fields) }),
      });

      if (!response.ok) {
        throw new Error((await readTemporalFailure(response, "No se pudo guardar la configuración")).message);
      }

      setNotice("Configuración guardada.");
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  return (
    <SectionCard
      layout="stack"
      title="Vigencia del catálogo"
      description="Define qué identifica a cada registro y qué campos generan una nueva vigencia cuando cambian."
    >
      <UnsavedChangesDialog {...unsaved.dialog} />
      <LoadingOverlay active={saving} label="Guardando configuración…">
        <div className="space-y-4" data-vigencia-config data-editable={editable}>
          {tableExists ? (
            <Alert tone="warning" role="note" icon={Lock} data-config-locked>
              <p>{MSG_CONFIG_IMMUTABLE}</p>
            </Alert>
          ) : (
            <p className="text-sm text-muted">
              {canEdit
                ? "Elige la clave de negocio (uno o varios campos) y, si quieres, los campos que generan una nueva vigencia. Después de crear la tabla física no se podrán cambiar."
                : "La configuración se define antes de crear la tabla física."}
            </p>
          )}

          <div className="overflow-x-auto">
            <table className="w-full min-w-[20rem] text-sm">
              <caption className="sr-only">Configuración de vigencia por campo</caption>
              <thead>
                <tr className="text-left text-xs font-semibold uppercase tracking-wide text-muted">
                  <th scope="col" className="py-2 pr-3">Campo</th>
                  <th scope="col" className="px-3 py-2">Clave de negocio</th>
                  <th scope="col" className="px-3 py-2">Genera nueva vigencia</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {options.map((field) => {
                  const isKey = keys.includes(field.nombre_campo);
                  const isVersioned = versioned.includes(field.nombre_campo);

                  return (
                    <tr key={field.nombre_campo}>
                      <th scope="row" className="py-2 pr-3 text-left font-medium text-ink">
                        {field.etiqueta}
                        <span className="ml-2 text-xs font-normal text-muted">{field.nombre_campo}</span>
                      </th>
                      <td className="px-3 py-2">
                        {editable ? (
                          <input
                            type="checkbox"
                            checked={isKey}
                            onChange={() => toggle(keys, setKeys, versioned, setVersioned, field.nombre_campo)}
                            disabled={saving}
                            aria-label={`${field.etiqueta}: clave de negocio`}
                            className="h-4 w-4 rounded border-line accent-primary"
                          />
                        ) : (
                          <span>
                            {isKey ? "Sí" : "—"}
                            <span className="sr-only">{isKey ? " (clave de negocio)" : " (no es clave)"}</span>
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        {editable ? (
                          <input
                            type="checkbox"
                            checked={isVersioned}
                            onChange={() => toggle(versioned, setVersioned, keys, setKeys, field.nombre_campo)}
                            disabled={saving}
                            aria-label={`${field.etiqueta}: genera nueva vigencia`}
                            className="h-4 w-4 rounded border-line accent-primary"
                          />
                        ) : (
                          <span>
                            {isVersioned ? "Sí" : "—"}
                            <span className="sr-only">{isVersioned ? " (genera nueva vigencia)" : " (no genera nueva vigencia)"}</span>
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {options.length === 0 && <p className="text-sm text-muted">Agrega campos para poder definir la clave de negocio.</p>}

          {editable && options.length > 0 && (
            <>
              {problem && (
                <p role="alert" data-config-problem className="text-sm text-danger">
                  {problem}
                </p>
              )}

              {error && (
                <Alert tone="danger">
                  {error}
                </Alert>
              )}

              {notice && !error && (
                <p role="status" className="text-sm text-success">
                  {notice}
                </p>
              )}

              <div className="flex justify-end">
                <LoadingButton loading={saving} loadingLabel="Guardando…" disabled={problem !== null || unchanged} onClick={handleSave}>
                  Guardar configuración
                </LoadingButton>
              </div>
            </>
          )}
        </div>
      </LoadingOverlay>
    </SectionCard>
  );
}

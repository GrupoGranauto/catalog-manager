"use client";

import { Globe, Plus } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import Badge from "@/components/ui/Badge";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import { btnDanger, btnPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import {
  displayDomain,
  domainActions,
  domainError,
  normalizeEmailDomain,
  type OrganizationDomain,
  type OrganizationDomainsResponse,
} from "@/lib/emailDomains";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Sección «Dominios de correo» de una organización. Un dominio permitido NUNCA concede acceso: solo hace elegible a un correo.
// Los controles de edición aparecen únicamente si el backend responde `can_manage`; quien solo puede leer ve la lista en solo lectura.
export default function OrganizationDomains({ organizationId }: { organizationId: string }) {
  const base = `${API_URL}/organizations/${encodeURIComponent(organizationId)}/domains`;

  const [domains, setDomains] = useState<OrganizationDomain[] | null>(null);
  const [canManage, setCanManage] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  const [newDomain, setNewDomain] = useState("");
  const [newPrimary, setNewPrimary] = useState(false);
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [disabling, setDisabling] = useState<OrganizationDomain | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    authFetch(base)
      .then(async (response) => {
        const body = await response.json().catch(() => null);

        if (cancelled) return;

        if (!response.ok) {
          setLoadError(parseApiError(response.status, body, "No se pudieron cargar los dominios.").message);
          return;
        }

        const data = body as OrganizationDomainsResponse;

        setDomains(data.data);
        setCanManage(data.can_manage === true);
        setLoadError(null);
      })
      .catch(() => {
        if (!cancelled) setLoadError("No se pudieron cargar los dominios.");
      });

    return () => {
      cancelled = true;
    };
  }, [base, tick]);

  const reload = useCallback(() => setTick((value) => value + 1), []);

  async function send(url: string, method: string, body?: unknown) {
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(url, {
        method,
        headers: body === undefined ? undefined : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });

      if (!response.ok) {
        const data = await response.json().catch(() => null);

        setError(parseApiError(response.status, data, "No se pudo completar la operación.").message);
        return false;
      }

      reload();

      return true;
    } catch {
      setError("No se pudo conectar con el servidor.");

      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleAdd(event: FormEvent) {
    event.preventDefault();

    const message = domainError(newDomain);

    if (message || normalizeEmailDomain(newDomain) === "") {
      setError(message ?? "Escribe un dominio.");
      return;
    }

    if (await send(base, "POST", { dominio: normalizeEmailDomain(newDomain), principal: newPrimary })) {
      setNewDomain("");
      setNewPrimary(false);
    }
  }

  async function handleSaveEdit() {
    if (!editing) return;

    const message = domainError(editing.text);

    if (message || normalizeEmailDomain(editing.text) === "") {
      setError(message ?? "Escribe un dominio.");
      return;
    }

    if (await send(`${base}/${encodeURIComponent(editing.id)}`, "PUT", { dominio: normalizeEmailDomain(editing.text) })) {
      setEditing(null);
    }
  }

  const addError = newDomain ? domainError(newDomain) : null;

  return (
    <SectionCard
      title="Dominios de correo"
      description="Dominios de correo reconocidos para esta organización. Un dominio solo hace elegible a un correo para iniciar sesión: nunca concede acceso a Catalog Manager."
    >
      {loadError ? (
        <p role="alert" className="text-sm text-danger">{loadError}</p>
      ) : domains === null ? (
        <p className="text-sm text-muted">Cargando…</p>
      ) : (
        <div className="space-y-4">
          {domains.length === 0 ? (
            <p className="flex items-center gap-2 text-sm text-muted">
              <Globe className="h-4 w-4" aria-hidden="true" />
              Esta organización no tiene un dominio propio; usa la lista global de dominios permitidos.
            </p>
          ) : (
            <ul className="divide-y divide-line rounded-lg border border-line">
              {domains.map((domain) => (
                <li key={domain.domain_id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                  {editing?.id === domain.domain_id ? (
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                      <input
                        aria-label="Dominio"
                        value={editing.text}
                        onChange={(event) => setEditing({ id: domain.domain_id, text: event.target.value })}
                        className={`${inputClass} max-w-xs`}
                      />

                      <button type="button" disabled={busy} onClick={() => void handleSaveEdit()} className={`${btnPrimary} ${btnSmall}`}>
                        Guardar
                      </button>

                      <button type="button" onClick={() => setEditing(null)} className={`${btnSecondary} ${btnSmall}`}>
                        Cancelar
                      </button>
                    </div>
                  ) : (
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="break-all text-sm font-medium text-ink">{displayDomain(domain.dominio)}</span>
                      {domain.principal && <Badge tone="primary">Principal</Badge>}
                      {!domain.activo && <Badge tone="neutral">Inactivo</Badge>}
                    </div>
                  )}

                  {canManage && editing?.id !== domain.domain_id && (
                    <div className="flex flex-wrap gap-2">
                      {domainActions(domain).includes("edit") && (
                        <button type="button" disabled={busy} onClick={() => setEditing({ id: domain.domain_id, text: domain.dominio })} className={`${btnSecondary} ${btnSmall}`}>
                          Editar
                        </button>
                      )}

                      {domainActions(domain).includes("make-primary") && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void send(`${base}/${encodeURIComponent(domain.domain_id)}`, "PUT", { principal: true })}
                          className={`${btnSecondary} ${btnSmall}`}
                        >
                          Marcar como principal
                        </button>
                      )}

                      {domainActions(domain).includes("enable") && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void send(`${base}/${encodeURIComponent(domain.domain_id)}`, "PUT", { activo: true })}
                          className={`${btnSecondary} ${btnSmall}`}
                        >
                          Activar
                        </button>
                      )}

                      {domainActions(domain).includes("disable") && (
                        <button type="button" disabled={busy} onClick={() => setDisabling(domain)} className={`${btnDanger} ${btnSmall}`}>
                          Desactivar
                        </button>
                      )}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}

          {canManage && (
            <form onSubmit={handleAdd} className="flex flex-wrap items-end gap-3">
              <FormField label="Agregar dominio" htmlFor="new_domain" error={addError} className="min-w-[16rem] flex-1">
                <input
                  id="new_domain"
                  value={newDomain}
                  onChange={(event) => setNewDomain(event.target.value)}
                  placeholder="@empresa.mx"
                  aria-invalid={addError !== null}
                  className={inputClass}
                />
              </FormField>

              <label className="flex items-center gap-2 pb-2 text-sm text-ink">
                <input type="checkbox" checked={newPrimary} onChange={(event) => setNewPrimary(event.target.checked)} className="h-4 w-4 accent-primary" />
                Principal
              </label>

              <button type="submit" disabled={busy || normalizeEmailDomain(newDomain) === "" || addError !== null} className={btnPrimary}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                Agregar
              </button>
            </form>
          )}

          {error && <p role="alert" className="rounded-md border border-danger-border bg-danger-soft px-3 py-2 text-sm text-danger">{error}</p>}
        </div>
      )}

      <ConfirmDialog
        open={disabling !== null}
        title="Desactivar dominio"
        description={
          disabling
            ? `¿Desactivar ${displayDomain(disabling.dominio)}? Las personas con ese dominio dejarán de poder iniciar sesión (si no existe otra regla global que lo permita). No se borra ningún usuario, rol ni catálogo y puedes reactivarlo después.`
            : undefined
        }
        confirmLabel="Desactivar"
        onConfirm={() => {
          if (disabling) {
            const id = disabling.domain_id;

            setDisabling(null);
            void send(`${base}/${encodeURIComponent(id)}`, "DELETE");
          }
        }}
        onCancel={() => setDisabling(null)}
      />
    </SectionCard>
  );
}

"use client";

import { useState, type FormEvent } from "react";

import CatalogPicker from "@/components/access/CatalogPicker";
import FormField, { inputClass } from "@/components/ui/FormField";
import Modal from "@/components/ui/Modal";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import {
  ASSIGNABLE_ROLES,
  needsCatalogs,
  validateGrant,
  type AccessOptions,
  type AccessUser,
} from "@/lib/accessAdmin";
import { AccessApiError, grantOrganization } from "@/services/access";

interface GrantAccessDialogProps {
  user: Pick<AccessUser, "usuario_id" | "email"> | null;
  options: AccessOptions;
  // Organizaciones donde el usuario ya tiene acceso: no se ofrecen (se edita su rol, no se concede otra vez).
  excludeOrganizationIds: string[];
  onClose: () => void;
  onDone: () => void;
}

export default function GrantAccessDialog({ user, options, excludeOrganizationIds, onClose, onDone }: GrantAccessDialogProps) {
  const organizations = options.organizations.filter((org) => !excludeOrganizationIds.includes(org.organizacion_id));

  const [organizationId, setOrganizationId] = useState(organizations[0]?.organizacion_id ?? "");
  const [rol, setRol] = useState<string>("VIEWER");
  const [catalogIds, setCatalogIds] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const organization = organizations.find((org) => org.organizacion_id === organizationId);
  const scoped = needsCatalogs(rol);
  const problem = validateGrant({ rol, catalogIds: scoped ? catalogIds : [] });

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();

    if (!user || !organization || problem) {
      setError(problem ?? "Elige una organización.");
      return;
    }

    setSaving(true);
    setError(null);

    try {
      await grantOrganization({
        usuarioId: user.usuario_id,
        organizacionId: organization.organizacion_id,
        rol,
        catalogoIds: scoped ? catalogIds : [],
      });
      onDone();
    } catch (err) {
      setError(err instanceof AccessApiError ? err.message : "Ocurrió un error inesperado.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal open={user !== null} title="Conceder acceso" description={user ? <span className="break-all">{user.email}</span> : undefined} onClose={onClose}>
      {organizations.length === 0 ? (
        <p className="text-sm text-muted">Esta persona ya tiene acceso a todas las organizaciones que puedes administrar.</p>
      ) : (
        <form onSubmit={handleSubmit} className="space-y-4">
          <FormField label="Organización" htmlFor="grant_org" required>
            <select
              id="grant_org"
              value={organizationId}
              onChange={(event) => {
                setOrganizationId(event.target.value);
                setCatalogIds([]);
              }}
              className={inputClass}
            >
              {organizations.map((org) => (
                <option key={org.organizacion_id} value={org.organizacion_id}>
                  {org.nombre}
                </option>
              ))}
            </select>
          </FormField>

          <FormField label="Rol" htmlFor="grant_rol" required>
            <select
              id="grant_rol"
              value={rol}
              onChange={(event) => {
                setRol(event.target.value);
                setCatalogIds([]);
              }}
              className={inputClass}
            >
              {ASSIGNABLE_ROLES.map((role) => (
                <option key={role} value={role}>
                  {role}
                </option>
              ))}
            </select>
          </FormField>

          {scoped ? (
            <FormField label="Catálogos" required hint="Selecciona al menos uno. Solo verá y usará los elegidos.">
              <CatalogPicker
                idPrefix="grant-cat"
                catalogs={organization?.catalogs ?? []}
                selected={catalogIds}
                onChange={setCatalogIds}
              />
            </FormField>
          ) : (
            <p className="rounded-lg bg-primary-soft px-3 py-2 text-sm text-primary">Todos los catálogos de la organización</p>
          )}

          {error && <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">{error}</p>}

          <div className="flex justify-end gap-3 pt-2">
            <button type="button" onClick={onClose} className={btnSecondary}>
              Cancelar
            </button>

            <button type="submit" disabled={saving || problem !== null || !organization} className={btnPrimary}>
              {saving ? "Concediendo..." : "Conceder acceso"}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}

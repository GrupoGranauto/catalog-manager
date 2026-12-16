"use client";

import { Building2, Plus } from "lucide-react";
import { useState } from "react";

import EditAccessDialog from "@/components/access/EditAccessDialog";
import GrantAccessDialog from "@/components/access/GrantAccessDialog";
import Badge, { type BadgeTone } from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import { btnDanger, btnPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
import {
  MSG_NO_CATALOGS,
  organizationCount,
  organizationCountLabel,
  type AccessAssignment,
  type AccessOptions,
  type AccessUser,
} from "@/lib/accessAdmin";

const ROLE_TONES: Record<string, BadgeTone> = { ADMIN: "success", EDITOR: "primary", VIEWER: "neutral" };

interface UserOrganizationAccessListProps {
  // Siempre el usuario recien cargado del backend (la pagina lo vuelve a pedir tras cada cambio).
  user: AccessUser;
  options: AccessOptions;
  // Algo cambio (concedido, editado, revocado): la pagina debe volver a cargar al usuario.
  onChanged: () => void;
}

type Editing = { assignmentId: string; mode: "edit" | "revoke" } | null;

function CatalogsLine({ assignment }: { assignment: AccessAssignment }) {
  if (assignment.all_catalogs) {
    return <span className="text-ink">Todos</span>;
  }

  if (!assignment.effective) {
    return <Badge tone="warning">{MSG_NO_CATALOGS}</Badge>;
  }

  return (
    <ul className="mt-1 flex flex-wrap gap-1.5">
      {assignment.catalogs.map((catalog) => (
        <li key={catalog.catalogo_id} className="rounded-md bg-primary-soft px-2 py-0.5 text-xs font-medium text-primary">
          {catalog.nombre}
        </li>
      ))}
    </ul>
  );
}

// Seccion «Organizaciones» de la pagina de un usuario: crece con la pagina (sin scroll interno). Agregar una organizacion reutiliza GrantAccessDialog (multi-organizacion) y editar o revocar una
// asignacion reutiliza EditAccessDialog; ambos son dialogos acotados. Lo que se permite lo decide el backend.
export default function UserOrganizationAccessList({ user, options, onChanged }: UserOrganizationAccessListProps) {
  const [grantOpen, setGrantOpen] = useState(false);
  const [editing, setEditing] = useState<Editing>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const count = organizationCount(user);
  const assignedIds = user.assignments.map((assignment) => assignment.organizacion_id);
  const available = options.organizations.filter((org) => !assignedIds.includes(org.organizacion_id)).length;

  const editingAssignment = editing ? user.assignments.find((assignment) => assignment.usuario_organizacion_id === editing.assignmentId) : undefined;
  const organizationCatalogs = options.organizations.find((org) => org.organizacion_id === editingAssignment?.organizacion_id)?.catalogs ?? [];

  return (
    <section aria-labelledby="user-organizations">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="user-organizations" className="text-lg font-semibold text-ink">
          Organizaciones <span className="text-sm font-normal text-muted">({organizationCountLabel(count)})</span>
        </h2>

        <button
          type="button"
          onClick={() => setGrantOpen(true)}
          disabled={!user.activo || available === 0}
          title={!user.activo ? "El usuario está inactivo" : available === 0 ? "Ya tiene todas las organizaciones que puedes administrar" : undefined}
          className={btnPrimary}
        >
          <Plus className="h-5 w-5" strokeWidth={1.75} aria-hidden="true" />
          Agregar organización
        </button>
      </div>

      {notice && <p role="status" className="mt-4 rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">{notice}</p>}

      {user.assignments.length === 0 ? (
        <Card padded={false} className="mt-4">
          <EmptyState
            icon={Building2}
            title="Este usuario todavía no tiene organizaciones asignadas."
            description="Agrega una organización para que pueda entrar a Catalog Manager."
          />
        </Card>
      ) : (
        <ul className="mt-4 space-y-3">
          {user.assignments.map((assignment) => (
            <li
              key={assignment.usuario_organizacion_id}
              className="flex flex-col gap-3 rounded-lg border border-line bg-surface p-4 md:grid md:grid-cols-[minmax(0,13rem)_5.5rem_minmax(0,1fr)_auto] md:items-start md:gap-4"
            >
              <p className="font-semibold text-ink md:truncate">{assignment.organizacion_nombre}</p>

              <p className="flex items-center gap-2 text-sm">
                <span className="text-muted md:hidden">Rol:</span>
                <Badge tone={ROLE_TONES[assignment.rol] ?? "neutral"}>{assignment.rol}</Badge>
              </p>

              <div className="min-w-0 text-sm">
                <span className="text-muted">Catálogos:</span> <CatalogsLine assignment={assignment} />
              </div>

              <div className="flex flex-col gap-2 sm:flex-row md:justify-end">
                <button
                  type="button"
                  aria-label={`Editar acceso a ${assignment.organizacion_nombre}`}
                  onClick={() => setEditing({ assignmentId: assignment.usuario_organizacion_id, mode: "edit" })}
                  className={`${btnSecondary} ${btnSmall}`}
                >
                  Editar
                </button>

                {user.revocable !== false && (
                <button
                  type="button"
                  aria-label={`Revocar acceso a ${assignment.organizacion_nombre}`}
                  onClick={() => setEditing({ assignmentId: assignment.usuario_organizacion_id, mode: "revoke" })}
                  className={`${btnDanger} ${btnSmall}`}
                >
                  Revocar
                </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {grantOpen && (
        <GrantAccessDialog
          key={user.usuario_id}
          user={{ usuario_id: user.usuario_id, email: user.email }}
          options={options}
          excludeOrganizationIds={assignedIds}
          onClose={() => setGrantOpen(false)}
          onDone={(message) => {
            setGrantOpen(false);
            setNotice(message);
            onChanged();
          }}
          onPartial={onChanged}
        />
      )}

      {editing && editingAssignment && (
        <EditAccessDialog
          key={`${editingAssignment.usuario_organizacion_id}-${editing.mode}`}
          user={user}
          assignment={editingAssignment}
          organizationCatalogs={organizationCatalogs}
          otherCatalogs={Object.fromEntries(options.organizations.map((org) => [org.organizacion_id, org.catalogs]))}
          mode={editing.mode}
          onClose={() => setEditing(null)}
          onChanged={onChanged}
        />
      )}
    </section>
  );
}

"use client";

import { Trash2 } from "lucide-react";
import { useRef, useState } from "react";

import CatalogPicker from "@/components/access/CatalogPicker";
import Badge from "@/components/ui/Badge";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import ButtonGroup from "@/components/ui/ButtonGroup";
import { modalFooterClass } from "@/components/ui/FormActions";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import { btnDanger, btnSecondary, btnSmall } from "@/components/ui/buttons";
import {
  ASSIGNABLE_ROLES,
  MSG_LAST_ADMIN,
  MSG_NO_CATALOGS,
  needsCatalogs,
  roleChangeNeedsCatalogs,
  validateRoleChange,
  type AccessAssignment,
  type AccessCatalog,
  type AccessUser,
} from "@/lib/accessAdmin";
import { createActionGuard } from "@/lib/asyncAction";
import { AccessApiError, addCatalogs, changeRole, revokeCatalog, revokeOrganization } from "@/services/access";
import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

interface EditAccessDialogProps {
  user: AccessUser;
  assignment: AccessAssignment;
  // Catalogos activos de la organizacion (los que devolvio el backend en /access/options).
  organizationCatalogs: AccessCatalog[];
  // Catalogos de las demas organizaciones: el rol es global y dejar ADMIN exige elegirlos en cada una.
  otherCatalogs?: Record<string, AccessCatalog[]>;
  onClose: () => void;
  onChanged: () => void;
  // "revoke": se abre directamente la confirmacion de revocar la organizacion (desde «Revocar» en Configurar usuario); si la revocacion falla se muestra el dialogo completo con el error.
  mode?: "edit" | "revoke";
}

type Pending = { kind: "revokeCatalog"; catalog: AccessCatalog } | { kind: "revokeOrganization" } | null;

export default function EditAccessDialog({ user, assignment, organizationCatalogs, otherCatalogs = {}, onClose, onChanged, mode = "edit" }: EditAccessDialogProps) {
  const scoped = needsCatalogs(assignment.rol);
  const assignedIds = assignment.catalogs.map((catalog) => catalog.catalogo_id);

  const [newRole, setNewRole] = useState<string>(assignment.rol);
  const [roleCatalogIds, setRoleCatalogIds] = useState<string[]>([]);
  const [otherRoleCatalogIds, setOtherRoleCatalogIds] = useState<Record<string, string[]>>({});
  const [addIds, setAddIds] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  // Una sola solicitud activa: un segundo envio mientras dura se ignora. `operation` dice cual de los botones de la ventana es el que esta trabajando.
  const guard = useRef(createActionGuard());
  const [operation, setOperation] = useState<"role" | "addCatalogs" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revokeOnly, setRevokeOnly] = useState(mode === "revoke");
  const [pending, setPending] = useState<Pending>(mode === "revoke" ? { kind: "revokeOrganization" } : null);
  // SUPER_ADMIN dejando una organizacion sin administradores: segunda confirmacion explicita.
  const [lastAdminRetry, setLastAdminRetry] = useState<((confirm: boolean) => Promise<unknown>) | null>(null);

  // Rol global: las demas organizaciones cambian con esta.
  const others = user.assignments.filter((item) => item.usuario_organizacion_id !== assignment.usuario_organizacion_id);
  const othersNeedingCatalogs = roleChangeNeedsCatalogs(assignment.rol, newRole)
    ? others.filter((item) => item.rol === "ADMIN" && (otherCatalogs[item.organizacion_id]?.length ?? 0) > 0)
    : [];
  const sharedBlocked = user.editable === false;
  const missingOther = othersNeedingCatalogs.some((item) => !otherRoleCatalogIds[item.organizacion_id]?.length);
  const roleProblem =
    validateRoleChange({ from: assignment.rol, to: newRole, catalogIds: roleCatalogIds }) ??
    (missingOther ? "Selecciona al menos un catálogo en cada organización." : null);

  const unsaved = useUnsavedChanges({ dirty: newRole !== assignment.rol || addIds.length > 0, busy });

  async function run(action: (confirmLastAdmin: boolean) => Promise<unknown>, confirmLastAdmin = false) {
    if (!guard.current.tryStart()) {
      return;
    }

    setBusy(true);
    setError(null);

    try {
      await action(confirmLastAdmin);
      setPending(null);
      setLastAdminRetry(null);
      setRoleCatalogIds([]);
      setOtherRoleCatalogIds({});
      setAddIds([]);
      onChanged();

      if (revokeOnly) {
        onClose();
      }
    } catch (err) {
      setPending(null);

      if (err instanceof AccessApiError && err.code === "LAST_ADMIN" && err.requiresConfirmation) {
        setLastAdminRetry(() => action);
      } else {
        setError(err instanceof AccessApiError ? err.message : "Ocurrió un error inesperado.");
        setRevokeOnly(false);                                      // el error se muestra en el dialogo completo
      }
    } finally {
      guard.current.finish();
      setBusy(false);
    }
  }

  const doChangeRole = (confirm: boolean) =>
    changeRole({
      assignmentId: assignment.usuario_organizacion_id,
      rol: newRole,
      catalogoIds: roleChangeNeedsCatalogs(assignment.rol, newRole) ? roleCatalogIds : [],
      confirmLastAdmin: confirm,
      ...(othersNeedingCatalogs.length > 0
        ? { catalogosPorOrganizacion: Object.fromEntries(othersNeedingCatalogs.map((item) => [item.organizacion_id, otherRoleCatalogIds[item.organizacion_id] ?? []])) }
        : {}),
    });

  const doRevokeOrganization = (confirm: boolean) =>
    revokeOrganization({ assignmentId: assignment.usuario_organizacion_id, confirmLastAdmin: confirm });

  return (
    <>
      <Modal
        open={!revokeOnly}
        title={`Accesos de ${user.nombre || user.email}`}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <span className="break-all">{user.email}</span>
            <Badge tone="neutral">{assignment.organizacion_nombre}</Badge>
          </span>
        }
        busy={busy}
        onClose={() => unsaved.request(onClose)}
      >
        <div className="space-y-6">
          <section aria-labelledby="edit-role">
            <h3 id="edit-role" className="text-sm font-semibold text-ink">Rol</h3>

            <div className="mt-2 flex flex-wrap items-end gap-3">
              <FormField label="Rol de la persona" htmlFor="edit_rol" className="w-48">
                <select
                  id="edit_rol"
                  value={newRole}
                  disabled={sharedBlocked || busy}
                  onChange={(event) => {
                    setNewRole(event.target.value);
                    setRoleCatalogIds([]);
                    setOtherRoleCatalogIds({});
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

              <LoadingButton
                loading={busy && operation === "role"}
                loadingLabel="Cambiando rol..."
                disabled={busy || sharedBlocked || roleProblem !== null}
                onClick={() => {
                  setOperation("role");
                  void run(doChangeRole);
                }}
              >
                Cambiar rol
              </LoadingButton>
            </div>

            {sharedBlocked ? (
              <p className="mt-2 text-xs text-muted">Solo un SUPER_ADMIN puede cambiar el rol de un ADMIN.</p>
            ) : (
              (user.organizaciones_total ?? user.assignments.length) > 1 && (
                <Alert tone="warning" className="mt-3">
                  El rol es el mismo en todas sus organizaciones ({user.organizaciones_total ?? user.assignments.length}): el cambio aplica en todas, incluidas las que no administras.
                </Alert>
              )
            )}

            {roleChangeNeedsCatalogs(assignment.rol, newRole) && (
              <div className="mt-3" inert={busy}>
                <FormField label="Catálogos" required hint="Un ADMIN que pasa a VIEWER o EDITOR no conserva «todos»: elige al menos uno.">
                  <CatalogPicker idPrefix="role-cat" catalogs={organizationCatalogs} selected={roleCatalogIds} onChange={setRoleCatalogIds} />
                </FormField>
              </div>
            )}

            {othersNeedingCatalogs.map((item) => (
              <div key={item.organizacion_id} className="mt-3" inert={busy}>
                <FormField label={`Catálogos en ${item.organizacion_nombre}`} required>
                  <CatalogPicker
                    idPrefix={`role-cat-${item.organizacion_id}`}
                    catalogs={otherCatalogs[item.organizacion_id] ?? []}
                    selected={otherRoleCatalogIds[item.organizacion_id] ?? []}
                    onChange={(ids) => setOtherRoleCatalogIds((previous) => ({ ...previous, [item.organizacion_id]: ids }))}
                  />
                </FormField>
              </div>
            ))}

            {newRole !== assignment.rol && roleProblem && <p className="mt-2 text-xs text-muted">{roleProblem}</p>}
          </section>

          <section aria-labelledby="edit-catalogs">
            <h3 id="edit-catalogs" className="text-sm font-semibold text-ink">Catálogos</h3>

            {!scoped ? (
              <p className="mt-2 rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">Todos los catálogos de la organización</p>
            ) : (
              <div className="mt-2 space-y-3">
                {assignment.catalog_count === 0 ? (
                  <Alert tone="warning">
                    {MSG_NO_CATALOGS}. Sin al menos un catálogo no tiene acceso efectivo.
                  </Alert>
                ) : (
                  <ul className="divide-y divide-line rounded-lg border border-line">
                    {assignment.catalogs.map((catalog) => (
                      <li key={catalog.catalogo_id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                        <span className="min-w-0 truncate text-ink">{catalog.nombre}</span>

                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => setPending({ kind: "revokeCatalog", catalog })}
                          className={`${btnDanger} ${btnSmall}`}
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Quitar
                        </button>
                      </li>
                    ))}
                  </ul>
                )}

                <div inert={busy}>
                  <FormField label="Agregar catálogos">
                    <CatalogPicker
                      idPrefix="add-cat"
                      catalogs={organizationCatalogs}
                      selected={addIds}
                      disabledIds={assignedIds}
                      onChange={setAddIds}
                    />
                  </FormField>
                </div>

                <LoadingButton
                  variant="secondary"
                  loading={busy && operation === "addCatalogs"}
                  loadingLabel="Agregando catálogos..."
                  disabled={busy || addIds.length === 0}
                  onClick={() => {
                    setOperation("addCatalogs");
                    void run(() => addCatalogs({ assignmentId: assignment.usuario_organizacion_id, catalogoIds: addIds }));
                  }}
                >
                  Agregar catálogos
                </LoadingButton>
              </div>
            )}
          </section>

          {error && <Alert tone="danger">{error}</Alert>}

          <div className={modalFooterClass}>
            <ButtonGroup>
              {user.revocable !== false && (
                <button type="button" disabled={busy} onClick={() => setPending({ kind: "revokeOrganization" })} className={btnDanger}>
                  Revocar acceso a la organización
                </button>
              )}

              <button type="button" onClick={() => unsaved.request(onClose)} disabled={busy} className={btnSecondary}>
                Cerrar
              </button>
            </ButtonGroup>
          </div>
        </div>
      </Modal>

      <UnsavedChangesDialog {...unsaved.dialog} />

      <ConfirmDialog
        open={pending?.kind === "revokeCatalog"}
        title="Quitar catálogo"
        description={
          pending?.kind === "revokeCatalog" ? (
            <>
              ¿Quitar «{pending.catalog.nombre}»?
              {assignment.catalog_count <= 1 && " Es el último catálogo: la persona quedará sin acceso efectivo a esta organización (conservará su rol y podrás asignarle otro después)."}
            </>
          ) : undefined
        }
        confirmLabel="Quitar"
        loading={busy}
        loadingLabel="Quitando catálogo..."
        onConfirm={() => {
          if (pending?.kind === "revokeCatalog") {
            const { catalog } = pending;
            void run(() => revokeCatalog({ assignmentId: assignment.usuario_organizacion_id, catalogoId: catalog.catalogo_id }));
          }
        }}
        onCancel={() => setPending(null)}
      />

      <ConfirmDialog
        open={pending?.kind === "revokeOrganization"}
        title="Revocar acceso a la organización"
        description={`¿Revocar el acceso de ${user.email} a ${assignment.organizacion_nombre}? Perderá su rol y todos sus catálogos en esta organización.`}
        confirmLabel="Revocar"
        loading={busy}
        loadingLabel="Revocando acceso..."
        onConfirm={() => void run(doRevokeOrganization)}
        onCancel={() => {
          setPending(null);

          if (revokeOnly) {
            onClose();
          }
        }}
      />

      <ConfirmDialog
        open={lastAdminRetry !== null}
        title="Dejar la organización sin administradores"
        description={`${MSG_LAST_ADMIN} Como SUPER_ADMIN puedes continuar, pero la organización quedará sin administradores. ¿Confirmas?`}
        confirmLabel="Sí, continuar"
        loading={busy}
        loadingLabel="Aplicando cambio..."
        onConfirm={() => {
          if (lastAdminRetry) {
            void run(lastAdminRetry, true);
          }
        }}
        onCancel={() => {
          setLastAdminRetry(null);

          if (revokeOnly) {
            onClose();
          }
        }}
      />
    </>
  );
}

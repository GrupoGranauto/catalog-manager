"use client";

import { ShieldAlert, UserPlus, Users } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import AddUserDialog from "@/components/access/AddUserDialog";
import EditAccessDialog from "@/components/access/EditAccessDialog";
import GrantAccessDialog from "@/components/access/GrantAccessDialog";
import Badge, { type BadgeTone } from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import { inputClass } from "@/components/ui/FormField";
import Pagination from "@/components/ui/Pagination";
import SearchInput from "@/components/ui/SearchInput";
import { btnPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { tableClass, tbodyClass, tdClass, tdMutedClass, theadClass, thClass, trClass } from "@/components/ui/table";
import { useAuth } from "@/context/AuthContext";
import {
  ASSIGNABLE_ROLES,
  DEBOUNCE_MS,
  ESTADOS,
  MSG_NO_CATALOGS,
  catalogSummary,
  canSeeAccessMenu,
  initials,
  type AccessOptions,
  type AccessUser,
  type AccessUsersResponse,
} from "@/lib/accessAdmin";
import { AccessApiError, getAccessOptions, getAccessUsers } from "@/services/access";

const ROLE_TONES: Record<string, BadgeTone> = { ADMIN: "success", EDITOR: "primary", VIEWER: "neutral" };

function Denied() {
  return (
    <Card padded={false}>
      <EmptyState
        icon={ShieldAlert}
        title="Acceso denegado"
        description="No tienes permiso para administrar accesos."
      />
    </Card>
  );
}

interface Loaded {
  key: string;
  data?: AccessUsersResponse;
  error?: string;
  denied?: boolean;
}

export default function AccessManager() {
  const { appUser } = useAuth();
  const allowed = canSeeAccessMenu(appUser);

  const [options, setOptions] = useState<AccessOptions | null>(null);
  const [optionsError, setOptionsError] = useState<string | null>(null);

  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [organizationId, setOrganizationId] = useState("");
  const [rol, setRol] = useState("");
  const [estado, setEstado] = useState("");
  const [page, setPage] = useState(1);
  const [tick, setTick] = useState(0);

  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [denied, setDenied] = useState(false);

  const [addOpen, setAddOpen] = useState(false);
  const [grantFor, setGrantFor] = useState<Pick<AccessUser, "usuario_id" | "email"> | null>(null);
  const [editing, setEditing] = useState<{ usuarioId: string; assignmentId: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const key = JSON.stringify([search, organizationId, rol, estado, page, tick]);
  const loading = allowed && !denied && loaded?.key !== key;

  // Opciones (organizaciones administrables y sus catalogos): las decide el backend segun quien pregunta.
  useEffect(() => {
    if (!allowed) {
      return;
    }

    let cancelled = false;

    getAccessOptions()
      .then((result) => {
        if (!cancelled) setOptions(result);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof AccessApiError && err.status === 403) setDenied(true);
        else setOptionsError(err instanceof AccessApiError ? err.message : "No se pudieron cargar las opciones.");
      });

    return () => {
      cancelled = true;
    };
  }, [allowed]);

  // Debounce: no se consulta por cada tecla.
  useEffect(() => {
    const timer = setTimeout(() => {
      setSearch((current) => (current === searchInput.trim() ? current : searchInput.trim()));
      setPage(1);
    }, DEBOUNCE_MS);

    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!allowed || denied) {
      return;
    }

    const controller = new AbortController();

    getAccessUsers({ search, organizationId, rol, estado, page }, controller.signal)
      .then((data) => setLoaded({ key, data }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;

        if (err instanceof AccessApiError && err.status === 403) {
          setDenied(true);
          return;
        }

        setLoaded({ key, error: err instanceof AccessApiError ? err.message : "No se pudo cargar la lista de usuarios." });
      });

    return () => controller.abort();
  }, [allowed, denied, key, search, organizationId, rol, estado, page]);

  const refresh = useCallback(() => setTick((value) => value + 1), []);

  const users = useMemo(() => loaded?.data?.data ?? [], [loaded]);
  const editingUser = editing ? users.find((user) => user.usuario_id === editing.usuarioId) : undefined;
  const editingAssignment = editingUser?.assignments.find((a) => a.usuario_organizacion_id === editing?.assignmentId);
  const organizationCatalogs =
    options?.organizations.find((org) => org.organizacion_id === editingAssignment?.organizacion_id)?.catalogs ?? [];

  if (!allowed || denied) {
    return <Denied />;
  }

  return (
    <div className="space-y-4">
      {/* Barra compacta: buscador flexible + tres filtros de ancho fijo en una sola línea (en pantallas estrechas se reparte en filas) y la acción principal a la derecha. */}
      <div role="search" className="flex flex-wrap items-center gap-3">
        <SearchInput
          aria-label="Buscar por nombre o correo"
          placeholder="Buscar por nombre o correo…"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          inputClassName="h-10"
          className="order-1 max-w-none! sm:min-w-[14rem] sm:flex-1 xl:min-w-[17.5rem] xl:max-w-md!"
        />

        {/* Los tres filtros van juntos: en pantallas estrechas forman su propia fila; en escritorio (xl) se integran en la barra de una sola línea. */}
        <div className="order-3 flex w-full flex-wrap gap-3 xl:contents">
          <select
            aria-label="Filtrar por organización"
            value={organizationId}
            onChange={(event) => { setOrganizationId(event.target.value); setPage(1); }}
            className={`${inputClass} h-10 min-w-0 flex-1 basis-40 sm:w-52 sm:flex-none xl:order-2`}
          >
            <option value="">Todas las organizaciones</option>
            {options?.organizations.map((org) => (
              <option key={org.organizacion_id} value={org.organizacion_id}>{org.nombre}</option>
            ))}
          </select>
  
          <select
            aria-label="Filtrar por rol"
            value={rol}
            onChange={(event) => { setRol(event.target.value); setPage(1); }}
            className={`${inputClass} h-10 min-w-0 flex-1 basis-32 sm:w-36 sm:flex-none xl:order-2`}
          >
            <option value="">Todos los roles</option>
            {ASSIGNABLE_ROLES.map((role) => (
              <option key={role} value={role}>{role}</option>
            ))}
          </select>
  
          <select
            aria-label="Filtrar por estado"
            value={estado}
            onChange={(event) => { setEstado(event.target.value); setPage(1); }}
            className={`${inputClass} h-10 min-w-0 flex-1 basis-36 sm:w-44 sm:flex-none xl:order-2`}
          >
            <option value="">Cualquier estado</option>
            {ESTADOS.map((item) => (
              <option key={item.value} value={item.value}>{item.label}</option>
            ))}
          </select>
        </div>

        <button type="button" onClick={() => setAddOpen(true)} disabled={!options} className={`${btnPrimary} order-4 h-10 w-full sm:order-2 sm:ml-auto sm:w-auto xl:order-3`}>
          <UserPlus className="h-4 w-4" aria-hidden="true" />
          Agregar usuario
        </button>
      </div>

      {notice && <p role="status" className="rounded-lg bg-primary-soft px-3 py-2 text-sm text-primary">{notice}</p>}
      {optionsError && <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">{optionsError}</p>}

      <Card padded={false}>
        {loaded?.error ? (
          <div className="p-6 text-center">
            <p role="alert" className="text-sm text-danger">{loaded.error}</p>
            <button type="button" onClick={refresh} className={`${btnSecondary} mt-3`}>Reintentar</button>
          </div>
        ) : loading && users.length === 0 ? (
          <p className="p-6 text-center text-sm text-muted">Cargando…</p>
        ) : users.length === 0 ? (
          <EmptyState icon={Users} title="No hay usuarios que coincidan con la búsqueda." />
        ) : (
          <div className={`overflow-x-auto ${loading ? "opacity-60" : ""}`}>
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Usuario</th>
                  <th className={thClass}>Organización</th>
                  <th className={thClass}>Rol</th>
                  <th className={thClass}>Catálogos</th>
                  <th className={thClass}>Acción</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {users.flatMap((user) => {
                  const rows = user.assignments.length > 0 ? user.assignments : [null];

                  return rows.map((assignment, index) => (
                    <tr key={`${user.usuario_id}-${assignment?.usuario_organizacion_id ?? "none"}`} className={trClass}>
                      <td className={`${tdClass} align-top`}>
                        {index === 0 && (
                          <div className="flex items-start gap-3">
                            <span aria-hidden="true" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary-soft text-xs font-bold text-primary">
                              {initials(user)}
                            </span>

                            <div className="min-w-0">
                              <p className="truncate font-medium text-ink">{user.nombre}</p>
                              {user.nombre !== user.email && <p className="truncate text-xs text-muted">{user.email}</p>}

                              <div className="mt-1 flex flex-wrap gap-1">
                                {user.pendiente && <Badge tone="neutral">Pendiente</Badge>}
                                {!user.activo && <Badge tone="danger">Inactivo</Badge>}
                                {user.sin_organizacion && <Badge tone="warning">Sin organización</Badge>}
                              </div>

                              <button
                                type="button"
                                disabled={!options || !user.activo}
                                onClick={() => setGrantFor({ usuario_id: user.usuario_id, email: user.email })}
                                className="mt-1.5 text-xs font-semibold text-primary hover:underline disabled:cursor-not-allowed disabled:opacity-50"
                              >
                                Conceder acceso
                              </button>
                            </div>
                          </div>
                        )}
                      </td>

                      <td className={`${tdClass} align-top`}>{assignment?.organizacion_nombre ?? <span className="text-muted">—</span>}</td>

                      <td className={`${tdClass} align-top`}>
                        {assignment ? <Badge tone={ROLE_TONES[assignment.rol] ?? "neutral"}>{assignment.rol}</Badge> : <span className="text-muted">—</span>}
                      </td>

                      <td className={`${tdMutedClass} align-top`}>
                        {assignment ? (
                          assignment.effective ? (
                            catalogSummary(assignment)
                          ) : (
                            <Badge tone="warning">{MSG_NO_CATALOGS}</Badge>
                          )
                        ) : (
                          "—"
                        )}
                      </td>

                      <td className={`${tdClass} align-top`}>
                        {assignment && (
                          <button
                            type="button"
                            onClick={() => setEditing({ usuarioId: user.usuario_id, assignmentId: assignment.usuario_organizacion_id })}
                            className={`${btnSecondary} ${btnSmall}`}
                          >
                            Editar
                          </button>
                        )}
                      </td>
                    </tr>
                  ));
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {loaded?.data && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted">{loaded.data.total} {loaded.data.total === 1 ? "usuario" : "usuarios"}</p>

          <Pagination page={loaded.data.page} totalPages={loaded.data.total_pages} onPageChange={setPage} />
        </div>
      )}

      <AddUserDialog
        open={addOpen}
        onClose={() => setAddOpen(false)}
        onCreated={(user) => {
          setAddOpen(false);
          setNotice(
            user.domain_allowed
              ? null
              : "Aviso: el dominio de ese correo no está permitido para iniciar sesión; la persona no podrá entrar aunque le concedas acceso."
          );
          setGrantFor(user);
          refresh();
        }}
      />

      {grantFor && options && (
        <GrantAccessDialog
          key={grantFor.usuario_id}
          user={grantFor}
          options={options}
          excludeOrganizationIds={
            users.find((u) => u.usuario_id === grantFor.usuario_id)?.assignments.map((a) => a.organizacion_id) ?? []
          }
          onClose={() => setGrantFor(null)}
          onDone={(message) => {
            setGrantFor(null);
            setNotice(message);
            refresh();
          }}
          onPartial={refresh}
        />
      )}

      {editingUser && editingAssignment && (
        <EditAccessDialog
          key={editingAssignment.usuario_organizacion_id}
          user={editingUser}
          assignment={editingAssignment}
          organizationCatalogs={organizationCatalogs}
          onClose={() => setEditing(null)}
          onChanged={refresh}
        />
      )}
    </div>
  );
}

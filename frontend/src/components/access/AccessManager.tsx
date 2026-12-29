"use client";

import { Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import AccessDenied from "@/components/access/AccessDenied";
import AddUserDialog from "@/components/access/AddUserDialog";
import UserLifecycleActions from "@/components/access/UserLifecycleActions";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import { inputClass } from "@/components/ui/FormField";
import FilterBar from "@/components/ui/FilterBar";
import RowActionsMenu, { RowActionButtons } from "@/components/ui/RowActionsMenu";
import TableFooter from "@/components/ui/TableFooter";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { tableClass, tbodyClass, tdClass, tdWrapClass, theadClass, thClass, trClass } from "@/components/ui/table";
import { useAuth } from "@/context/AuthContext";
import {
  ACCESS_LIST_STATE_KEY,
  DEBOUNCE_MS,
  ESTADOS,
  canSeeAccessMenu,
  initials,
  organizationCount,
  organizationCountLabel,
  parseListState,
  userDetailHref,
  userHeadline,
  usersRangeLabel,
  type AccessListState,
  type AccessUser,
  type AccessUsersResponse,
} from "@/lib/accessAdmin";
import { ADD_USER_REQUEST_EVENT } from "@/lib/accessEvents";
import { AccessApiError, getAccessUsers } from "@/services/access";

interface Loaded {
  key: string;
  data?: AccessUsersResponse;
  error?: string;
}

// Avatar + nombre (cuando existe) + correo + estado. Un usuario «Pendiente» tiene el correo como nombre: se muestra una sola vez.
function UserIdentity({ user }: { user: AccessUser }) {
  const { name, email } = userHeadline(user);

  return (
    <div className="flex items-start gap-3">
      <span aria-hidden="true" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary-soft text-xs font-bold text-primary">
        {initials(user)}
      </span>

      <div className="min-w-0">
        <p className="truncate font-medium text-ink">{name ?? email}</p>
        {name && <p className="truncate text-xs text-muted">{email}</p>}

        {(user.pendiente || !user.activo) && (
          <div className="mt-1 flex flex-wrap gap-1">
            {user.pendiente && <Badge tone="neutral">Pendiente</Badge>}
            {!user.activo && <Badge tone="danger">Inactivo</Badge>}
            {user.eliminacion_pendiente && <Badge tone="warning">Eliminación pendiente</Badge>}
          </div>
        )}
      </div>
    </div>
  );
}

// «Configurar» lleva a la pagina del usuario (navegacion normal, sin recargar): la configuracion ya no es una ventana emergente.
function ConfigureLink({ user, className, onConfigure }: { user: AccessUser; className: string; onConfigure?: (userId: string) => void }) {
  // Dentro de Configuración se abre en la misma ventana: no se saca a la persona de su pantalla.
  if (onConfigure) {
    return (
      <button type="button" onClick={() => onConfigure(user.usuario_id)} aria-label={`Configurar a ${user.nombre || user.email}`} className={className}>
        Configurar
      </button>
    );
  }

  return (
    <Link href={userDetailHref(user.usuario_id)} aria-label={`Configurar a ${user.nombre || user.email}`} className={className}>
      Configurar
    </Link>
  );
}

// Desactivar y eliminar: en el menu ⋮ de la fila si hay varias acciones; sin ninguna permitida no se dibuja nada.
function UserRowMenu({ user, onDone }: { user: AccessUser; onDone: (message: string) => void }) {
  if (!user.puede_reactivar && !user.puede_desactivar && !user.puede_eliminar) {
    return null;
  }

  // Una sola acción va como botón visible; con dos o más, en el menú.
  const Actions = [user.puede_reactivar, user.puede_desactivar, user.puede_eliminar].filter(Boolean).length > 1 ? RowActionsMenu : RowActionButtons;

  return (
    <Actions label={`Acciones de ${user.nombre || user.email}`}>
      <UserLifecycleActions user={user} onDone={onDone} asMenuItem />
    </Actions>
  );
}

// Lo ultimo que se vio (busqueda, estado y pagina), para conservarlo al volver desde la pagina de un usuario. Nunca se confia en su contenido.
function readSavedState(requestedEstado: string): AccessListState {
  let saved: AccessListState;

  try {
    saved = parseListState(window.sessionStorage.getItem(ACCESS_LIST_STATE_KEY));
  } catch {
    saved = parseListState(null);                      // sin almacenamiento (modo privado o bloqueado): se arranca de cero
  }

  // Un indicador del resumen enlaza con `?estado=` (la pagina lo entrega ya validado): gana sobre lo recordado y vuelve a la primera pagina.
  return requestedEstado ? { ...saved, estado: requestedEstado, page: 1 } : saved;
}

const subscribeNothing = () => () => undefined;

// La lista solo se dibuja en el navegador: asi el estado recordado se lee antes de la primera consulta y sin diferencias con el HTML del servidor.
export default function AccessManager({ initialEstado = "", onConfigure }: { initialEstado?: string; onConfigure?: (userId: string) => void }) {
  const hydrated = useSyncExternalStore(subscribeNothing, () => true, () => false);

  return hydrated ? <AccessList initialEstado={initialEstado} onConfigure={onConfigure} /> : null;
}

function AccessList({ initialEstado, onConfigure }: { initialEstado: string; onConfigure?: (userId: string) => void }) {
  const { appUser } = useAuth();
  const allowed = canSeeAccessMenu(appUser);

  const [initial] = useState(() => readSavedState(initialEstado));
  const [searchInput, setSearchInput] = useState(initial.search);
  const [search, setSearch] = useState(initial.search);
  const [estado, setEstado] = useState(initial.estado);
  const [page, setPage] = useState(initial.page);
  const [tick, setTick] = useState(0);
  const committedSearch = useRef(initial.search);

  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [denied, setDenied] = useState(false);

  const [addOpen, setAddOpen] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  // «Agregar usuario» está en el PageHeader: la cabecera avisa y aquí se abre el mismo diálogo.
  useEffect(() => {
    const open = () => setAddOpen(true);

    window.addEventListener(ADD_USER_REQUEST_EVENT, open);

    return () => window.removeEventListener(ADD_USER_REQUEST_EVENT, open);
  }, []);

  const key = JSON.stringify([search, estado, page, tick]);
  const loading = allowed && !denied && loaded?.key !== key;

  useEffect(() => {
    try {
      window.sessionStorage.setItem(ACCESS_LIST_STATE_KEY, JSON.stringify({ search, estado, page }));
    } catch {
      // sin almacenamiento: solo se pierde recordar la vista
    }
  }, [search, estado, page]);

  // Debounce: no se consulta por cada tecla; la pagina solo se reinicia cuando el texto realmente cambia.
  useEffect(() => {
    const timer = setTimeout(() => {
      const next = searchInput.trim();

      if (next !== committedSearch.current) {
        committedSearch.current = next;
        setSearch(next);
        setPage(1);
      }
    }, DEBOUNCE_MS);

    return () => clearTimeout(timer);
  }, [searchInput]);

  const handleLifecycle = useCallback((message: string) => {
    setNotice(message);
    setTick((value) => value + 1);
  }, []);

  // La lista es de USUARIOS (una fila por usuario, paginada por usuario en el servidor): cada entrada trae su numero de organizaciones.
  useEffect(() => {
    if (!allowed || denied) {
      return;
    }

    const controller = new AbortController();

    getAccessUsers({ search, estado, page }, controller.signal)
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
  }, [allowed, denied, key, search, estado, page]);

  const refresh = useCallback(() => setTick((value) => value + 1), []);

  const users = useMemo(() => loaded?.data?.data ?? [], [loaded]);

  if (!allowed || denied) {
    return <AccessDenied />;
  }

  return (
    <div className="space-y-4">
      {/* Barra de filtros compartida: buscador y filtro de estado (estado real del USUARIO). Ya no hay filtros por organizacion ni rol: la lista es de usuarios. La accion principal («Agregar usuario») vive en el PageHeader. */}

      {notice && <p role="status" className="rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">{notice}</p>}

      <Card padded={false}>
        <div className="border-b border-line p-4">
          <FilterBar
            ariaLabel="Buscar y filtrar usuarios"
            search={{ value: searchInput, onChange: setSearchInput, placeholder: "Buscar por nombre o correo…", label: "Buscar por nombre o correo" }}
            filters={
              <select
                aria-label="Filtrar por estado"
                value={estado}
                onChange={(event) => { setEstado(event.target.value); setPage(1); }}
                className={`${inputClass} h-10 w-44`}
              >
                <option value="">Cualquier estado</option>
                {ESTADOS.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
            }
            chips={
              estado
                ? [{
                    id: "estado",
                    label: `Estado: ${ESTADOS.find((item) => item.value === estado)?.label ?? estado}`,
                    onRemove: () => { setEstado(""); setPage(1); },
                  }]
                : []
            }
            onClearAll={() => { setEstado(""); setPage(1); }}
          />
        </div>

        {loaded?.error ? (
          <div className="p-6 text-center">
            <p role="alert" className="text-sm text-danger">{loaded.error}</p>
            <button type="button" onClick={refresh} className={`${btnSecondary} mt-3`}>Reintentar</button>
          </div>
        ) : loading && users.length === 0 ? (
          <div className="flex justify-center p-6"><AutoInsightsLoader label="Cargando…" /></div>
        ) : users.length === 0 ? (
          <EmptyState icon={Users} title={search || estado ? "No hay usuarios que coincidan con la búsqueda." : "Todavía no hay usuarios."} />
        ) : (
          <div className={loading ? "opacity-60" : ""}>
            {/* Desde 768 px: una fila por usuario con tres columnas; la altura no crece con el numero de organizaciones. */}
            <div className="hidden overflow-x-auto md:block">
              <table className={tableClass} aria-label="Usuarios">
                <thead className={theadClass}>
                  <tr>
                    <th scope="col" className={thClass}>Usuario</th>
                    <th scope="col" className={thClass}>Organizaciones</th>
                    <th scope="col" className={thClass}>Acción</th>
                  </tr>
                </thead>

                <tbody className={tbodyClass}>
                  {users.map((user) => (
                    <tr key={user.usuario_id} className={trClass}>
                      <td className={`${tdWrapClass} w-full`}>
                        <UserIdentity user={user} />
                      </td>

                      <td className={`${tdClass} align-middle`}>{organizationCountLabel(organizationCount(user))}</td>

                      <td className={`${tdClass} align-middle`}>
                        <div className="flex items-center gap-2">
                          <ConfigureLink user={user} onConfigure={onConfigure} className={`${btnSecondary} ${btnSmall}`} />
                          <UserRowMenu user={user} onDone={handleLifecycle} />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Móvil (< 768 px): tarjetas, sin scroll horizontal (mismo patrón que el resto de las tablas). */}
            <ul className="divide-y divide-line md:hidden">
              {users.map((user) => (
                <li key={user.usuario_id} className="space-y-3 p-4">
                  <UserIdentity user={user} />

                  <p className="text-sm text-muted">{organizationCountLabel(organizationCount(user))}</p>

                  <div className="flex items-start gap-2">
                    <ConfigureLink user={user} onConfigure={onConfigure} className={`${btnSecondary} ${btnSmall} flex-1`} />
                    <UserRowMenu user={user} onDone={handleLifecycle} />
                  </div>
                </li>
              ))}
            </ul>
          </div>
        )}

        {loaded?.data && (
          <TableFooter
            page={loaded.data.page}
            pageSize={loaded.data.page_size}
            total={loaded.data.total}
            shown={users.length}
            singular="usuario"
            plural="usuarios"
            summary={usersRangeLabel({ page: loaded.data.page, pageSize: loaded.data.page_size, total: loaded.data.total, shown: users.length })}
            onPageChange={setPage}
          />
        )}
      </Card>

      <AddUserDialog
        open={addOpen}
        onClose={() => setAddOpen(false)}
        onCreated={(user) => {
          setAddOpen(false);
          // La persona queda a la vista en la lista; sin accesos (0 organizaciones) se configura desde «Configurar».
          committedSearch.current = user.email;
          setSearchInput(user.email);
          setSearch(user.email);
          setPage(1);
          const lead = user.created ? "Usuario agregado" : "Usuario ya registrado";
          const added =
            user.granted > 0
              ? `${lead}${user.created ? " con sus accesos" : ": accesos concedidos"}.`
              : `${lead}. Usa «Configurar» para asignarle organizaciones.`;

          setNotice(
            [
              user.domain_allowed
                ? added
                : `${lead}. Aviso: el dominio de ese correo no está permitido para iniciar sesión; la persona no podrá entrar aunque le concedas acceso.`,
              ...user.warnings,
            ].join(" ")
          );
          refresh();
        }}
      />
    </div>
  );
}

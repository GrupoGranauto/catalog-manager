"use client";

import { UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import AccessDenied from "@/components/access/AccessDenied";
import AddUserDialog from "@/components/access/AddUserDialog";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import { inputClass } from "@/components/ui/FormField";
import Pagination from "@/components/ui/Pagination";
import SearchInput from "@/components/ui/SearchInput";
import { btnPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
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
          </div>
        )}
      </div>
    </div>
  );
}

// «Configurar» lleva a la pagina del usuario (navegacion normal, sin recargar): la configuracion ya no es una ventana emergente.
function ConfigureLink({ user, className }: { user: AccessUser; className: string }) {
  return (
    <Link href={userDetailHref(user.usuario_id)} aria-label={`Configurar a ${user.nombre || user.email}`} className={className}>
      Configurar
    </Link>
  );
}

// Lo ultimo que se vio (busqueda, estado y pagina), para conservarlo al volver desde la pagina de un usuario. Nunca se confia en su contenido.
function readSavedState(): AccessListState {
  try {
    return parseListState(window.sessionStorage.getItem(ACCESS_LIST_STATE_KEY));
  } catch {
    return parseListState(null);                       // sin almacenamiento (modo privado o bloqueado): se arranca de cero
  }
}

const subscribeNothing = () => () => undefined;

// La lista solo se dibuja en el navegador: asi el estado recordado se lee antes de la primera consulta y sin diferencias con el HTML del servidor.
export default function AccessManager() {
  const hydrated = useSyncExternalStore(subscribeNothing, () => true, () => false);

  return hydrated ? <AccessList /> : null;
}

function AccessList() {
  const { appUser } = useAuth();
  const allowed = canSeeAccessMenu(appUser);

  const [initial] = useState(readSavedState);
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
      {/* Barra simple: buscador, filtro de estado (estado real del USUARIO) y la accion principal. Ya no hay filtros por organizacion ni rol: la lista es de usuarios. */}
      <div role="search" className="flex flex-wrap items-center gap-3">
        <SearchInput
          aria-label="Buscar por nombre o correo"
          placeholder="Buscar por nombre o correo…"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          inputClassName="h-10"
          className="order-1 max-w-none! min-w-0 flex-1 basis-56 xl:max-w-md!"
        />

        <select
          aria-label="Filtrar por estado"
          value={estado}
          onChange={(event) => { setEstado(event.target.value); setPage(1); }}
          className={`${inputClass} order-3 h-10 min-w-0 flex-1 basis-36 sm:order-2 sm:w-44 sm:flex-none`}
        >
          <option value="">Cualquier estado</option>
          {ESTADOS.map((item) => (
            <option key={item.value} value={item.value}>{item.label}</option>
          ))}
        </select>

        <button type="button" onClick={() => setAddOpen(true)} className={`${btnPrimary} order-2 h-10 sm:order-3 sm:ml-auto`}>
          <UserPlus className="h-4 w-4" aria-hidden="true" />
          Agregar usuario
        </button>
      </div>

      {notice && <p role="status" className="rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">{notice}</p>}

      <Card padded={false}>
        {loaded?.error ? (
          <div className="p-6 text-center">
            <p role="alert" className="text-sm text-danger">{loaded.error}</p>
            <button type="button" onClick={refresh} className={`${btnSecondary} mt-3`}>Reintentar</button>
          </div>
        ) : loading && users.length === 0 ? (
          <div className="flex justify-center p-6"><AutoInsightsLoader label="Cargando…" /></div>
        ) : users.length === 0 ? (
          <EmptyState icon={Users} title="No hay usuarios que coincidan con la búsqueda." />
        ) : (
          <div className={loading ? "opacity-60" : ""}>
            {/* Tablet y escritorio: una fila por usuario con tres columnas; la altura no crece con el numero de organizaciones. */}
            <div className="hidden overflow-x-auto sm:block">
              <table className={tableClass}>
                <thead className={theadClass}>
                  <tr>
                    <th className={thClass}>Usuario</th>
                    <th className={thClass}>Organizaciones</th>
                    <th className={thClass}>Acción</th>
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
                        <ConfigureLink user={user} className={`${btnSecondary} ${btnSmall}`} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Movil: tarjetas, sin scroll horizontal. */}
            <ul className="divide-y divide-line sm:hidden">
              {users.map((user) => (
                <li key={user.usuario_id} className="space-y-3 p-4">
                  <UserIdentity user={user} />

                  <p className="text-sm text-muted">{organizationCountLabel(organizationCount(user))}</p>

                  <ConfigureLink user={user} className={`${btnSecondary} ${btnSmall} w-full`} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </Card>

      {loaded?.data && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted">
            {usersRangeLabel({ page: loaded.data.page, pageSize: loaded.data.page_size, total: loaded.data.total, shown: users.length })}
          </p>

          <Pagination page={loaded.data.page} totalPages={loaded.data.total_pages} onPageChange={setPage} />
        </div>
      )}

      <AddUserDialog
        open={addOpen}
        onClose={() => setAddOpen(false)}
        onCreated={(user) => {
          setAddOpen(false);
          // Agregar solo registra a la persona (0 organizaciones): se deja a la vista en la lista y se configura desde «Configurar».
          committedSearch.current = user.email;
          setSearchInput(user.email);
          setSearch(user.email);
          setPage(1);
          setNotice(
            user.domain_allowed
              ? "Usuario agregado. Usa «Configurar» para asignarle organizaciones."
              : "Usuario agregado. Aviso: el dominio de ese correo no está permitido para iniciar sesión; la persona no podrá entrar aunque le concedas acceso."
          );
          refresh();
        }}
      />
    </div>
  );
}

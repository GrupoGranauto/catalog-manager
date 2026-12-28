"use client";

import { SearchX } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import AccessDenied from "@/components/access/AccessDenied";
import UserDataCard from "@/components/access/UserDataCard";
import UserLifecycleActions from "@/components/access/UserLifecycleActions";
import { useUserPhoto } from "@/components/access/useUserPhoto";
import UserOrganizationAccessList from "@/components/access/UserOrganizationAccessList";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import UserAvatar from "@/components/ui/UserAvatar";
import { btnSecondary } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import {
  canSeeAccessMenu,
  initials,
  organizationCount,
  organizationCountLabel,
  userHeadline,
  type AccessOptions,
  type AccessUser,
} from "@/lib/accessAdmin";
import { AccessApiError, getAccessOptions, getAccessUser } from "@/services/access";

interface Loaded {
  tick: number;
  user: AccessUser | null;
  error?: string;
}

// Pagina de UN usuario (/accesos/[userId]). El usuario se vuelve a pedir al backend en cada carga, tambien al recargar el navegador o abrir la URL directamente: no depende de lo que la lista tuviera
// seleccionado. Si el backend no lo devuelve (no existe, o un ADMIN no lo administra) se muestra «Usuario no encontrado» y nada guardado antes.
export default function UserAccessDetail({ userId, onBack }: { userId: string; onBack?: () => void }) {
  const { appUser } = useAuth();
  const allowed = canSeeAccessMenu(appUser);

  const [options, setOptions] = useState<AccessOptions | null>(null);
  const [optionsError, setOptionsError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [denied, setDenied] = useState(false);
  const [tick, setTick] = useState(0);
  const [optionsTick, setOptionsTick] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  // La fotografia solo se pide cuando el backend confirma que los perfiles existen (sin ellos devolveria 503): hasta entonces, avatar predeterminado.
  const photo = useUserPhoto(userId, tick, options?.profiles_available === true);

  // Organizaciones administrables y sus catalogos (las decide el backend): se piden una vez; solo «Reintentar» las vuelve a pedir.
  useEffect(() => {
    if (!allowed) {
      return;
    }

    let cancelled = false;

    getAccessOptions()
      .then((result) => {
        if (cancelled) return;

        setOptions(result);
        setOptionsError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;

        if (err instanceof AccessApiError && err.status === 403) setDenied(true);
        else setOptionsError(err instanceof AccessApiError ? err.message : "No se pudieron cargar las organizaciones.");
      });

    return () => {
      cancelled = true;
    };
  }, [allowed, optionsTick]);

  useEffect(() => {
    if (!allowed || denied) {
      return;
    }

    const controller = new AbortController();

    getAccessUser(userId, controller.signal)
      .then((user) => setLoaded({ tick, user }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;

        if (err instanceof AccessApiError && err.status === 403) {
          setDenied(true);
          return;
        }

        setLoaded({ tick, user: null, error: err instanceof AccessApiError ? err.message : "No se pudo cargar al usuario." });
      });

    return () => controller.abort();
  }, [allowed, denied, userId, tick]);

  const refresh = useCallback(() => setTick((value) => value + 1), []);

  if (!allowed || denied) {
    return <AccessDenied />;
  }

  if (loaded === null) {
    return <div className="flex justify-center py-10"><AutoInsightsLoader label="Cargando…" /></div>;
  }

  // Sin usuario (no existe, perdio visibilidad o fallo la carga) tampoco queda en las migas de pan el nombre visto antes.
  if (loaded.error || loaded.user === null) {
    return (
      <>
        <BreadcrumbLabel labelKey={`user:${userId}`} label="" />

        {loaded.error ? (
          <Card>
            <p role="alert" className="text-center text-sm text-danger">{loaded.error}</p>

            <div className="mt-3 flex justify-center">
              <button type="button" onClick={refresh} className={btnSecondary}>Reintentar</button>
            </div>
          </Card>
        ) : (
          <Card padded={false}>
            <EmptyState
              icon={SearchX}
              title="Usuario no encontrado"
              description="El usuario no existe o no tienes permiso para administrarlo."
              action={onBack
                ? <button type="button" onClick={onBack} className={btnSecondary}>Volver a Accesos</button>
                : <Link href="/accesos" className={btnSecondary}>Volver a Accesos</Link>}
            />
          </Card>
        )}
      </>
    );
  }

  const { user } = loaded;
  const headline = userHeadline(user);

  return (
    <div className="space-y-6">
      <BreadcrumbLabel labelKey={`user:${user.usuario_id}`} label={headline.name ?? headline.email} />

      <Card>
        <div className="flex flex-wrap items-center gap-4">
          {photo ? (
            <UserAvatar photo={photo} className="h-12 w-12" />
          ) : (
            <span aria-hidden="true" className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-primary-soft text-lg font-bold text-primary">
              {initials(user)}
            </span>
          )}

          <div className="min-w-0 flex-1">
            <p className="truncate text-lg font-semibold text-ink">{headline.name ?? headline.email}</p>
            {headline.name && <p className="truncate text-sm text-muted">{headline.email}</p>}

            <div className="mt-2 flex flex-wrap items-center gap-2">
              <Badge tone={user.activo ? "success" : "danger"}>{user.activo ? "Activo" : "Inactivo"}</Badge>
              {user.pendiente && <Badge tone="neutral">Pendiente</Badge>}
              {user.eliminacion_pendiente && <Badge tone="warning">Eliminación pendiente</Badge>}
              <span className="text-sm text-muted">{organizationCountLabel(organizationCount(user))}</span>
            </div>
          </div>

          {(user.puede_reactivar || user.puede_desactivar || user.puede_eliminar) && (
            <div className="flex flex-wrap gap-2">
              <UserLifecycleActions
                user={user}
                onDone={(message) => {
                  setNotice(message);
                  refresh();
                }}
              />
            </div>
          )}
        </div>
      </Card>

      {notice && <p role="status" className="rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">{notice}</p>}

      <UserDataCard key={`${user.usuario_id}:${user.nombre}:${user.nombre_usuario ?? ""}:${user.puesto_id ?? ""}:${user.email}:${user.telefono ?? ""}`} user={user} photo={photo} onChanged={refresh} />

      {options ? (
        <UserOrganizationAccessList user={user} options={options} onChanged={refresh} />
      ) : optionsError ? (
        <Card>
          <p role="alert" className="text-center text-sm text-danger">{optionsError}</p>

          <div className="mt-3 flex justify-center">
            <button type="button" onClick={() => setOptionsTick((value) => value + 1)} className={btnSecondary}>Reintentar</button>
          </div>
        </Card>
      ) : (
        <div className="flex justify-center py-6"><AutoInsightsLoader label="Cargando organizaciones…" /></div>
      )}
    </div>
  );
}

"use client";

import { useEffect, useState } from "react";

import DeletionRequestsList, {
  DELETION_REQUESTS_DESCRIPTION,
  DeletionRequestsHelp,
  deletionPendingLabel,
} from "@/components/access/DeletionRequestsList";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import { btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { DELETION_REQUESTS_CHANGED_EVENT } from "@/lib/deletionRequestsBadge";
import type { DeletionRequestsResponse, UserDeletionRequest } from "@/services/deletionRequests";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface Loaded {
  response: DeletionRequestsResponse | null;
  users: UserDeletionRequest[];
  usersFailed: boolean;
  forbidden: boolean;
}

async function read(signal: AbortSignal): Promise<Loaded> {
  const [catalogs, users] = await Promise.all([
    authFetch(`${API_URL}/admin/deletion-requests`, { signal }),
    // Aparte: si fallara, las solicitudes de catálogos se siguen mostrando.
    authFetch(`${API_URL}/admin/user-deletion-requests`, { signal })
      .then(async (response) => (response.ok ? ((await response.json()).data as UserDeletionRequest[]) : null))
      .catch(() => null),
  ]);

  if (catalogs.status === 403 || catalogs.status === 404) {
    return { response: null, users: [], usersFailed: false, forbidden: true };
  }

  if (!catalogs.ok) {
    throw new Error(`Error API: ${catalogs.status}`);
  }

  return { response: await catalogs.json(), users: users ?? [], usersFailed: users === null, forbidden: false };
}

// Solicitudes de borrado dentro de Configuración: la misma vista y las mismas acciones que /deletion-requests; la autorización la decide el backend en cada llamada.
export default function DeletionRequestsPanel() {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [failed, setFailed] = useState(false);
  const [tick, setTick] = useState(0);

  // Aprobar o rechazar avisa: se vuelve a leer sin vaciar lo que se ve.
  useEffect(() => {
    const reload = () => setTick((value) => value + 1);

    window.addEventListener(DELETION_REQUESTS_CHANGED_EVENT, reload);

    return () => window.removeEventListener(DELETION_REQUESTS_CHANGED_EVENT, reload);
  }, []);

  useEffect(() => {
    const controller = new AbortController();

    read(controller.signal)
      .then((data) => {
        setLoaded(data);
        setFailed(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });

    return () => controller.abort();
  }, [tick]);

  if (failed) {
    return (
      <Card>
        <p role="alert" className="text-center text-sm text-danger">No pudimos cargar las solicitudes. Intenta de nuevo.</p>

        <div className="mt-3 flex justify-center">
          <button type="button" onClick={() => { setFailed(false); setLoaded(null); setTick((value) => value + 1); }} className={btnSecondary}>Reintentar</button>
        </div>
      </Card>
    );
  }

  if (!loaded) {
    return <div className="flex justify-center py-10"><AutoInsightsLoader label="Cargando…" /></div>;
  }

  if (loaded.forbidden || !loaded.response) {
    return <p className="text-sm text-muted">No tienes permiso para ver esto. Esta vista es solo para SUPER_ADMIN.</p>;
  }

  const total = loaded.response.total + loaded.users.length;

  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <Badge tone={total > 0 ? "warning" : "neutral"}>{deletionPendingLabel(total, loaded.usersFailed)}</Badge>
        <p className="text-sm text-secondary">{DELETION_REQUESTS_DESCRIPTION}</p>
        <DeletionRequestsHelp />
      </div>

      <DeletionRequestsList response={loaded.response} users={loaded.users} usersFailed={loaded.usersFailed} />
    </div>
  );
}

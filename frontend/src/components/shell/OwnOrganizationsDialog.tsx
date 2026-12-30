"use client";

import { useCallback, useEffect, useState } from "react";

import UserOrganizationAccessList from "@/components/access/UserOrganizationAccessList";
import Alert from "@/components/ui/Alert";
import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Modal from "@/components/ui/Modal";
import type { AccessOptions, AccessUser } from "@/lib/accessAdmin";
import { AccessApiError, getAccessOptions, getAccessUser } from "@/services/access";

// Las organizaciones propias desde «Mi perfil» (SUPER_ADMIN): la misma sección que en la ficha de Accesos, con sus permisos y confirmaciones.
export default function OwnOrganizationsDialog({ userId, onClose, onChanged }: { userId: string; onClose: () => void; onChanged: () => void }) {
  const [user, setUser] = useState<AccessUser | null>(null);
  const [options, setOptions] = useState<AccessOptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();

    Promise.all([getAccessUser(userId, controller.signal), getAccessOptions()]).then(
      ([found, loaded]) => {
        if (controller.signal.aborted) return;

        setUser(found);
        setOptions(loaded);
        setError(found ? null : "No se encontró tu usuario en Accesos.");
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof AccessApiError ? err.message : "No se pudieron cargar tus organizaciones.");
      }
    );

    return () => controller.abort();
  }, [userId, tick]);

  const refresh = useCallback(() => {
    setTick((value) => value + 1);
    onChanged();
  }, [onChanged]);

  return (
    <Modal open size="lg" title="Mis organizaciones" onClose={onClose}>
      {error ? (
        <Alert tone="danger">{error}</Alert>
      ) : user && options ? (
        <UserOrganizationAccessList user={user} options={options} onChanged={refresh} />
      ) : (
        <div className="flex justify-center py-6"><AutoInsightsLoader label="Cargando organizaciones…" /></div>
      )}
    </Modal>
  );
}

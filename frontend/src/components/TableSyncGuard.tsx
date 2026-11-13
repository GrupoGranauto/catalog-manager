"use client";

import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import Modal from "@/components/ui/Modal";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import { installBackGuard } from "@/lib/backGuard";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import {
  LABEL_CANCEL,
  LABEL_CANCEL_BACK,
  LABEL_CANCEL_FIELDS_CONFIRM,
  LABEL_CANCEL_NEW_CONFIRM,
  LABEL_DIALOG_BACK,
  MSG_CANCEL_FIELDS_TITLE,
  MSG_CANCEL_NEW_BODY,
  MSG_CANCEL_NEW_TITLE,
  MSG_DIALOG_BODY,
  MSG_DIALOG_TITLE,
  MSG_PENDING_TITLE,
  MSG_SYNCED,
  TABLE_CHANGED_EVENT,
  canCancelPending,
  cancelFieldsBody,
  cancelsNewCatalog,
  isInsideFieldsSection,
  isPending,
  isPlainNavigationClick,
  needsBeforeUnload,
  parseCancelResult,
  parseTableSyncStatus,
  pendingMessage,
  shouldBlockNavigation,
  type TableSyncStatus,
} from "@/lib/tableSync";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const SYNCED_MESSAGE_MS = 6000;

// Margen para que la guarda de historial termine de retirarse (su history.back() es asincrono) antes de navegar fuera de Campos.
const GUARD_RELEASE_MS = 400;

// Envuelve la seccion Campos (lista, nuevo y editar). Lee del BACKEND si la tabla fisica esta pendiente (no existe, o le faltan columnas de la definicion actual); mientras lo este
// muestra una alerta con la accion para resolverlo y NO deja salir de Campos: enlaces internos (menu lateral, migas, volver...) y, con `beforeunload`, recargar o cerrar la pestana.
// Sin tabla pendiente no hace nada. Para quien no administra campos (403) tampoco: no hay estado que mostrar.
export default function TableSyncGuard({
  organizationId,
  catalogId,
  children,
}: {
  organizationId: string;
  catalogId: string;
  children: ReactNode;
}) {
  const pathname = usePathname();
  const router = useRouter();

  const [status, setStatus] = useState<TableSyncStatus | null>(null);
  const [justSynced, setJustSynced] = useState(false);
  const [blockedOpen, setBlockedOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const wasPending = useRef(false);

  // Contador: cada incremento vuelve a leer el estado real del backend (cambio de ruta, aviso de otro componente o tras crear/actualizar la tabla).
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((value) => value + 1), []);

  // Estado real del backend: al entrar, en cada cambio de ruta dentro de Campos (p. ej. tras guardar un campo) y cuando otro componente avisa de un cambio.
  useEffect(() => {
    let cancelled = false;

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/table-status`)
      .then(async (response) => (response.ok ? parseTableSyncStatus(await response.json()) : null))
      .then((next) => {
        if (cancelled) {
          return;
        }

        const nowPending = isPending(next);

        if (nowPending) {
          setJustSynced(false);
        } else if (wasPending.current) {
          setJustSynced(true);
        }

        wasPending.current = nowPending;
        setStatus(next);
      })
      .catch(() => {
        // Sin red: se conserva el ultimo estado conocido.
      });

    return () => {
      cancelled = true;
    };
  }, [catalogId, pathname, tick]);

  useEffect(() => {
    window.addEventListener(TABLE_CHANGED_EVENT, refresh);

    return () => window.removeEventListener(TABLE_CHANGED_EVENT, refresh);
  }, [refresh]);

  useEffect(() => {
    if (!justSynced) {
      return;
    }

    const timer = setTimeout(() => setJustSynced(false), SYNCED_MESSAGE_MS);

    return () => clearTimeout(timer);
  }, [justSynced]);

  const pending = isPending(status);

  // beforeunload: solo mientras haya estructura pendiente (el navegador muestra su aviso nativo; el texto no se personaliza).
  useEffect(() => {
    if (!needsBeforeUnload(status)) {
      return;
    }

    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };

    window.addEventListener("beforeunload", onBeforeUnload);

    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [status]);

  // Navegacion interna: un clic en cualquier enlace que saque de Campos se cancela y se avisa. Se escucha en la fase de captura del documento para actuar antes que el
  // enrutador de Next.js. El dialogo solo permite volver a Campos.
  useEffect(() => {
    if (!pending) {
      return;
    }

    const onClick = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;

      if (!anchor || !isPlainNavigationClick(event, { target: anchor.target, hasDownload: anchor.hasAttribute("download") })) {
        return;
      }

      if (
        shouldBlockNavigation({
          pending: true,
          organizationId,
          catalogId,
          currentPath: window.location.pathname,
          target: anchor.getAttribute("href") ?? "",
          origin: window.location.origin,
        })
      ) {
        event.preventDefault();
        event.stopPropagation();
        setBlockedOpen(true);
      }
    };

    document.addEventListener("click", onClick, true);

    return () => document.removeEventListener("click", onClick, true);
  }, [pending, organizationId, catalogId]);

  // Boton Atras/Adelante: mientras haya estructura pendiente, un intento de salir de Campos se cancela y se muestra el dialogo (guarda de historial; ver backGuard.ts).
  // Al sincronizarse se retira y el boton Atras vuelve a ser normal.
  useEffect(() => {
    if (!pending) {
      return;
    }

    const guard = installBackGuard(window, {
      isInsideSection: (path) => isInsideFieldsSection(path, organizationId, catalogId),
      onBlocked: () => setBlockedOpen(true),
    });

    return guard.dispose;
  }, [pending, organizationId, catalogId]);

  // Una sola operacion del BACKEND: el frontend NO borra campos ni el catalogo por su cuenta. El backend decide con el estado real de la tabla (borrador o campos pendientes).
  async function handleCancel() {
    if (!submitGuard.tryStart()) {
      return;
    }

    // El dialogo sigue abierto con el loader hasta la respuesta del backend (sin doble confirmacion); se cierra al terminar y, si fallo, el motivo real queda en la alerta.
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/cancel-pending`, { method: "POST" });
      const data = await response.json().catch(() => null);

      if (!response.ok) {
        setError(parseApiError(response.status, data, "No se pudieron cancelar los cambios pendientes.").message);
        refresh();

        return;
      }

      wasPending.current = false;                   // no se muestra "Tabla actualizada": no se sincronizo nada

      if (parseCancelResult(data)?.mode === "catalog_creation_cancelled") {
        setStatus(null);                            // el catalogo ya no existe: se retira la guarda y se vuelve a la lista de catalogos de la organizacion

        // Al retirarse, la guarda de historial hace history.back() (ver backGuard.dispose): navegar en la misma pasada lo deshacia y la pantalla se quedaba en /fields.
        // Se navega cuando la guarda ya termino. SIN router.refresh(): re-renderizaria /fields de un catalogo que ya no existe.
        window.setTimeout(() => router.push(`/organizations/${organizationId}`), GUARD_RELEASE_MS);

        return;
      }

      router.refresh();                             // campos, estado de la tabla y alerta se vuelven a leer
      refresh();
    } catch {
      setError("No se pudo conectar con el servidor.");
    } finally {
      submitGuard.finish();
      setBusy(false);
      setCancelOpen(false);
    }
  }

  const newCatalog = status ? cancelsNewCatalog(status) : false;

  return (
    <>
      {pending && status && (
        <div className="mx-auto w-full max-w-7xl px-4 pt-6 sm:px-8">
          <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-warning/30 bg-warning-soft px-4 py-3 text-sm text-warning">
            <div className="flex min-w-0 items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />

              <div>
                <p className="font-semibold">{MSG_PENDING_TITLE}</p>
                <p>{pendingMessage(status)}</p>
                {error && <p className="mt-1 font-medium text-danger">{error}</p>}
              </div>
            </div>

            {canCancelPending(status) && (
              <button type="button" onClick={() => setCancelOpen(true)} disabled={busy} className={btnSecondary}>
                {LABEL_CANCEL}
              </button>
            )}
          </div>
        </div>
      )}

      {!pending && justSynced && (
        <div className="mx-auto w-full max-w-7xl px-4 pt-6 sm:px-8">
          <div role="status" className="flex items-center gap-2 rounded-lg border border-success/30 bg-success-soft px-4 py-3 text-sm text-success">
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>
              <span aria-hidden="true">✓ </span>
              {MSG_SYNCED}
            </span>
          </div>
        </div>
      )}

      {children}

      <ConfirmDialog
        open={cancelOpen}
        title={newCatalog ? MSG_CANCEL_NEW_TITLE : MSG_CANCEL_FIELDS_TITLE}
        description={newCatalog ? MSG_CANCEL_NEW_BODY : status ? cancelFieldsBody(status) : undefined}
        confirmLabel={newCatalog ? LABEL_CANCEL_NEW_CONFIRM : LABEL_CANCEL_FIELDS_CONFIRM}
        cancelLabel={LABEL_CANCEL_BACK}
        loading={busy}
        loadingLabel="Cancelando..."
        onConfirm={() => void handleCancel()}
        onCancel={() => setCancelOpen(false)}
      />

      <Modal open={blockedOpen} title={MSG_DIALOG_TITLE} description={MSG_DIALOG_BODY} onClose={() => setBlockedOpen(false)}>
        <div className="flex justify-end">
          <button type="button" onClick={() => setBlockedOpen(false)} className={btnPrimary}>
            {LABEL_DIALOG_BACK}
          </button>
        </div>
      </Modal>
    </>
  );
}

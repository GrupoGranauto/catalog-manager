"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ComponentProps, type MouseEvent, type ReactNode } from "react";

import DynamicRecordForm from "@/components/DynamicRecordForm";
import Alert from "@/components/ui/Alert";
import Modal from "@/components/ui/Modal";
import { btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { announceSaved } from "@/lib/savedNotice";
import { requestLeave } from "@/lib/unsavedChanges";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

type FormProps = ComponentProps<typeof DynamicRecordForm>;

export type RecordEditFields = Pick<FormProps, "organizationId" | "catalogId" | "fields" | "historic" | "autoStartField">;

type OpenEdit = (registroId: string, label: string) => void;

const RecordEditContext = createContext<OpenEdit | null>(null);

type Loaded = { registroId: string; label: string; record: Record<string, unknown> | null; failed: boolean };

// Edicion de un registro en una ventana sobre la lista: la lista (filtros, busqueda, pagina y posicion) no se descarta. El registro se lee del servidor al abrir (el mismo dato que la pagina de edicion)
// y el formulario es el de siempre (calculados, imagenes, referencias, historial y proteccion de cambios). La pagina `/records/{id}/edit` sigue existiendo para los enlaces directos.
export function RecordEditProvider({ catalogName, children, ...form }: RecordEditFields & { catalogName: string; children: ReactNode }) {
  const router = useRouter();
  const [target, setTarget] = useState<Loaded | null>(null);
  const [attempt, setAttempt] = useState(0);
  const busy = useRef(false);
  const [saving, setSaving] = useState(false);

  const open = useCallback<OpenEdit>((registroId, label) => {
    busy.current = false;
    setSaving(false);
    setAttempt(0);
    setTarget({ registroId, label, record: null, failed: false });
  }, []);

  const registroId = target?.registroId;
  const loading = target !== null && target.record === null && !target.failed;

  useEffect(() => {
    if (!registroId || !loading) {
      return;
    }

    const controller = new AbortController();

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(form.catalogId)}/records/${encodeURIComponent(registroId)}`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(String(response.status));
        }

        const record = (await response.json()) as Record<string, unknown>;

        setTarget((current) => (current && current.registroId === registroId ? { ...current, record } : current));
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setTarget((current) => (current && current.registroId === registroId ? { ...current, failed: true } : current));
          void error;
        }
      });

    return () => controller.abort();
  }, [registroId, loading, attempt, form.catalogId]);

  const onBusyChange = useCallback((value: boolean) => {
    busy.current = value;
    setSaving(value);
  }, []);

  // Con un guardado en curso no se cierra: su resultado debe verse.
  const close = useCallback(() => {
    if (!busy.current) {
      setTarget(null);
    }
  }, []);

  // Guardado: se cierra, se avisa y se vuelve a pedir la lista (el registro editado se refresca; el resto de la vista no cambia).
  const saved = useCallback(() => {
    busy.current = false;
    setSaving(false);
    setTarget(null);
    announceSaved(form.catalogId, "Cambios guardados.");
    router.refresh();
  }, [form.catalogId, router]);

  // El pie fijo del formulario se pega al borde real de la ventana (su relleno de 24 px lo dejaria flotando).
  const title = form.historic ? "Corregir versión" : "Editar registro";

  return (
    <RecordEditContext.Provider value={open}>
      {children}

      <Modal
        open={target !== null}
        title={title}
        description={target ? `${catalogName} · ${target.label}` : undefined}
        onClose={() => requestLeave(close)}
        busy={saving}
        size="lg"
        closeOnOverlay={false}
      >
        <div data-record-edit className="[&_[data-sticky-actions]]:-bottom-6">
          {loading && (
            <p role="status" className="py-6 text-center text-sm text-muted">
              Cargando el registro...
            </p>
          )}

          {target?.failed && (
            <div className="space-y-4">
              <Alert tone="danger">No se pudo cargar el registro. Inténtalo de nuevo.</Alert>

              <div className="flex gap-2">
                <button
                  type="button"
                  className={btnSecondary}
                  onClick={() => {
                    setTarget({ ...target, failed: false });
                    setAttempt((current) => current + 1);
                  }}
                >
                  Reintentar
                </button>

                <button type="button" className={btnSecondary} onClick={close}>
                  Cerrar
                </button>
              </div>
            </div>
          )}

          {target?.record && (
            <DynamicRecordForm
              key={target.registroId}
              {...form}
              mode="edit"
              registroId={target.registroId}
              initialData={target.record}
              onSaved={saved}
              onDismiss={close}
              onBusyChange={onBusyChange}
              stacked
            />
          )}
        </div>
      </Modal>
    </RecordEditContext.Provider>
  );
}

// Enlace «Editar» / «Corregir» de una fila: abre la ventana; sigue siendo un enlace a la pagina completa (clic con modificador, otra pestana o sin la ventana disponible funcionan igual).
export function EditRecordLink({ href, registroId, label, ...rest }: Omit<ComponentProps<typeof Link>, "href" | "onClick"> & { href: string; registroId: string; label: string }) {
  const open = useContext(RecordEditContext);

  function handleClick(event: MouseEvent<HTMLAnchorElement>) {
    if (!open || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }

    event.preventDefault();
    open(registroId, label);
  }

  return <Link href={href} onClick={handleClick} {...rest} />;
}

// Para elementos que no son enlaces (opciones de menu): abre la ventana, o devuelve null si no hay proveedor.
export function useOpenRecordEdit(): OpenEdit | null {
  return useContext(RecordEditContext);
}
